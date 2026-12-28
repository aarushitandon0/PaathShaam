"""The whole scoring run: a recording and a page in, one child's report out.

    phone audio -> Saaras verbatim words (batch job, or chunks at pauses)
      -> one script -> alignment -> per-word status -> WCPM -> needs help

A reading longer than `batch_over_seconds` (30, the synchronous endpoint's hard
limit) goes to the Saaras Batch API in one piece, which is the normal case for a
textbook page; shorter readings go in a single synchronous request. If the batch
job fails the run falls back to splitting the reading at its pauses, so a
transcript is still produced.

Each stage lives in its own module; this one only wires them together and
decides what to tell the owner about the run.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from .align import score_alignment
from .audio import PHONE_SAMPLE_RATE, load_audio, split_for_transcription, to_phone_audio
from .config import ScoringConfig
from .fluency import assess_needs_help, reading_seconds, words_correct_per_minute
from .models import ReadingReport, SpokenWord, WordStatus
from .normalize import (
    SCRIPT_TO_LANGUAGE,
    Transliterator,
    dominant_script,
    normalize_word,
    script_for_language,
    split_words,
    to_common_script,
)
from .sarvam_client import SarvamCallFailed
from .transcribe import (
    MAX_KEYTERMS,
    choose_keyterms,
    measure_clarity,
    transcribe_chunks,
)
from .transcribe_batch import transcribe_whole_reading


def read_passage(path: str | Path) -> str:
    """Read a passage file as UTF-8, whatever the platform's default encoding."""
    return Path(path).read_text(encoding="utf-8")


def to_phone_quality(
    source: str | Path,
    work_dir: Path,
    *,
    telephone_filter: bool = False,
) -> Path:
    """Convert a recording to the 8 kHz mono WAV every later stage works on."""
    work_dir.mkdir(parents=True, exist_ok=True)
    phone_wav = work_dir / "phone_8k_mono.wav"
    to_phone_audio(source, phone_wav, telephone_filter=telephone_filter)
    return phone_wav


def transcribe_reading(
    phone_wav: Path,
    total_seconds: float,
    language_code: str,
    keyterms: list[str],
    config: ScoringConfig,
    work_path: Path,
    *,
    client: Any | None = None,
) -> tuple[list[SpokenWord], list[str]]:
    """Get the child's words, by the batch route or the synchronous one.

    A reading over `batch_over_seconds` goes to the Saaras Batch API, which
    takes the whole recording and returns one unbroken timeline. If that job
    fails, the reading is split at its pauses and sent synchronously instead,
    so a failed job costs accuracy at the cuts rather than the whole reading.
    """
    notes: list[str] = []
    use_batch = config.use_batch and total_seconds > config.batch_over_seconds

    if use_batch:
        try:
            spoken, batch_notes = transcribe_whole_reading(
                phone_wav,
                language_code,
                keyterms,
                config,
                work_path / "batch_output",
                client=client,
            )
            return spoken, batch_notes
        except SarvamCallFailed as exc:
            notes.append(
                f"{exc} - falling back to splitting the reading at its pauses"
            )

    chunks = split_for_transcription(
        phone_wav, work_path / "chunks", max_chunk_seconds=config.max_chunk_seconds
    )
    notes.append(
        f"transcribed as {len(chunks)} synchronous Saaras request(s), split at "
        "pauses"
    )
    if any(c.hard_cut_start or c.hard_cut_end for c in chunks):
        notes.append(
            "at least one chunk had to be cut without a pause; the words at "
            "those cuts are unsure, never wrong"
        )
    spoken, stt_notes = transcribe_chunks(
        chunks, language_code, keyterms, config, client=client
    )
    notes.extend(stt_notes)
    return spoken, notes


def normalise_for_alignment(
    passage_words: list[str],
    spoken_words: list[SpokenWord],
    language_code: str,
    *,
    transliterator: Transliterator | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Bring both word lists into one script, then into comparable form.

    The passage's own script wins, because that is what the child was asked to
    read. Nothing is sent to Sarvam when the scripts already agree, which is
    the normal case.

    Returns the normalised passage words, the normalised spoken words, and any
    notes about what was transliterated.
    """
    notes: list[str] = []
    spoken_text = [w.text for w in spoken_words]

    target_script = (
        dominant_script(passage_words)
        or script_for_language(language_code)
        or "Devanagari"
    )

    callable_ = transliterator.transliterate if transliterator else None
    converted_spoken, n_spoken = to_common_script(
        spoken_text, target_script, transliterate=callable_
    )
    converted_passage, n_passage = to_common_script(
        passage_words, target_script, transliterate=callable_
    )

    if n_spoken or n_passage:
        notes.append(
            f"transliterated {n_spoken + n_passage} word(s) into {target_script} "
            "before comparing"
        )
    if transliterator is not None and transliterator.failures:
        notes.append(
            f"{transliterator.failures} transliteration call(s) failed; those "
            "words were compared as they were"
        )

    return (
        [normalize_word(w) for w in converted_passage],
        [normalize_word(w) for w in converted_spoken],
        notes,
    )


def score_spoken_words(
    passage_text: str,
    spoken_words: list[SpokenWord],
    language_code: str,
    config: ScoringConfig,
    *,
    transliterator: Transliterator | None = None,
    notes: list[str] | None = None,
) -> ReadingReport:
    """Score an already-transcribed reading.

    Separated from the audio and API stages so it can be tested with hand-made
    transcripts and no API key.
    """
    notes = list(notes or [])
    passage_words = split_words(passage_text)
    if not passage_words:
        raise ValueError("the passage file has no words in it")

    norm_passage, norm_spoken, script_notes = normalise_for_alignment(
        passage_words, spoken_words, language_code, transliterator=transliterator
    )
    notes.extend(script_notes)

    word_results, extra_words = score_alignment(
        passage_words,
        spoken_words,
        config,
        normalized_passage=norm_passage,
        normalized_spoken=norm_spoken,
        notes=notes,
    )

    if not spoken_words:
        # Nothing was heard at all. That is a call problem, not a child who got
        # every word wrong, so nothing is judged.
        notes.append(
            "no words were heard on this call: nothing has been scored, and the "
            "child should be shown as not reached rather than as needing help"
        )
        for result in word_results:
            result.status = WordStatus.UNSURE
            result.reason = "nothing was heard on the call"

    wcpm = words_correct_per_minute(word_results, spoken_words)
    seconds = reading_seconds(spoken_words)
    if wcpm is None and spoken_words:
        notes.append(
            "words correct per minute could not be measured: no usable word "
            "timestamps, or the reading was under a second"
        )

    needs_help, reasons = assess_needs_help(word_results, wcpm, config)

    return ReadingReport(
        language_code=language_code,
        words=word_results,
        extra_words=extra_words,
        wcpm=wcpm,
        reading_seconds=seconds,
        needs_help=needs_help,
        needs_help_reasons=reasons,
        thresholds=config.as_dict(),
        notes=notes,
    )


def score_reading(
    audio_path: str | Path,
    passage_path: str | Path,
    language_code: str,
    config: ScoringConfig | None = None,
    *,
    work_dir: str | Path | None = None,
    telephone_filter: bool = False,
    client: Any | None = None,
    keep_transcript: list[SpokenWord] | None = None,
) -> ReadingReport:
    """Score one child's reading from a recording and the printed page.

    Needs `SARVAM_API_KEY`, because it calls Saaras. The work directory keeps
    the converted audio and the chunks; a temporary one is used and removed if
    none is given, in keeping with deleting a child's audio once it is scored.

    `keep_transcript`, when given, is filled with the words Saaras returned, so
    a caller that paid for the call can save them and re-score later for
    nothing. It holds words, never audio.
    """
    config = config or ScoringConfig.from_env()
    passage_text = read_passage(passage_path)
    passage_words = split_words(passage_text)
    if not passage_words:
        raise ValueError(f"{Path(passage_path).name} has no words in it")

    notes: list[str] = []
    temp_dir: tempfile.TemporaryDirectory[str] | None = None
    if work_dir is None:
        temp_dir = tempfile.TemporaryDirectory(prefix="paathshaam_")
        work_path = Path(temp_dir.name)
    else:
        work_path = Path(work_dir)

    try:
        phone_wav = to_phone_quality(
            audio_path, work_path, telephone_filter=telephone_filter
        )
        samples, sample_rate = load_audio(phone_wav)
        total_seconds = samples.shape[0] / sample_rate
        notes.append(f"{total_seconds:.1f}s of audio at {PHONE_SAMPLE_RATE} Hz mono")

        keyterms = choose_keyterms(passage_words) if config.use_keyterms else []
        if not config.use_keyterms:
            notes.append(
                "the page was not sent to Saaras as keyterms, so nothing in the "
                "transcript was hinted at by the printed words"
            )
        distinct = len({normalize_word(w) for w in passage_words})
        if len(keyterms) >= MAX_KEYTERMS and distinct > MAX_KEYTERMS:
            notes.append(
                f"the page has {distinct} distinct words but Saaras takes only "
                f"{MAX_KEYTERMS} keyterms, so the {MAX_KEYTERMS} most "
                "distinctive were sent"
            )

        spoken_words, stt_notes = transcribe_reading(
            phone_wav,
            total_seconds,
            language_code,
            keyterms,
            config,
            work_path,
            client=client,
        )
        notes.extend(stt_notes)

        measure_clarity(spoken_words, phone_wav)
        if keep_transcript is not None:
            keep_transcript.extend(spoken_words)

        # The transliteration API only has 11 languages, so the target is taken
        # from the passage's own script rather than from the call's language.
        target_script = (
            dominant_script(passage_words)
            or script_for_language(language_code)
            or "Devanagari"
        )
        target_language = SCRIPT_TO_LANGUAGE.get(target_script)
        transliterator = (
            Transliterator(target_language, client=client) if target_language else None
        )
        return score_spoken_words(
            passage_text,
            spoken_words,
            language_code,
            config,
            transliterator=transliterator,
            notes=notes,
        )
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()

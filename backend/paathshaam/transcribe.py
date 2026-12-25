"""Writing down exactly what the child said, with Saaras.

Verified against https://docs.sarvam.ai/api-reference/speech-to-text/transcribe
(read 25 Dec 2026). What the docs say, and what this module therefore does:

* `POST https://api.sarvam.ai/speech-to-text`, SDK
  `client.speech_to_text.transcribe(...)`, at most **30 seconds** of audio per
  request. `audio.split_for_transcription` keeps every chunk under that.
* `mode="verbatim"` is "Exact word-for-word transcription without
  normalization, preserving filler words and spoken numbers as-is" - which is
  what keeps a child's mistakes instead of correcting them away.
* `timestamp_granularity="word"` adds a `words` list of `{text, start, end}`,
  in seconds from the start of that request's audio. **Only `saaras:v4`
  supports it**, and only in transcribe, codemix, verbatim and translit modes.
* `keyterms` is a list of strings, **at most 50 terms of 64 characters each**,
  and `saaras:v4` only. A textbook page usually has more than 50 distinct
  words, so `choose_keyterms` picks the 50 most distinctive.
* The response carries **no per-word confidence** - only `text`, `start` and
  `end`. The "unsure" rule therefore uses the audio's own clarity, measured in
  `audio.clarity_db_for_span`, plus how close the words are.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable

import numpy as np

from .audio import clarity_db_for_span, frame_rms, load_audio, noise_floor_db
from .config import ScoringConfig
from .models import AudioChunk, SpokenWord
from .normalize import normalize_word
from .sarvam_client import SarvamCallFailed, build_client, describe_api_error

#: Hard limits from the Saaras API reference.
MAX_KEYTERMS = 50
MAX_KEYTERM_CHARS = 64

#: Words too common to be worth a keyterm slot; the slots should go to the
#: names and harder words a child is most likely to stumble on.
_COMMON_WORDS = {
    # Hindi / Marathi function words
    "और", "का", "की", "के", "को", "में", "है", "हैं", "था", "थी", "थे",
    "एक", "यह", "वह", "से", "पर", "ने", "भी", "कि", "हो", "ही", "तो",
    "आहे", "आणि", "तो", "ती", "ते", "हा", "ही", "हे", "मी", "त्या",
    # English
    "the", "a", "an", "and", "is", "was", "were", "to", "of", "in", "it",
}


def choose_keyterms(passage_words: Iterable[str], limit: int = MAX_KEYTERMS) -> list[str]:
    """Pick the passage words worth sending to Saaras as keyterms.

    Saaras takes at most 50, and a textbook page has more distinct words than
    that, so the longest distinctive words win: names and uncommon words are
    where recognition needs the help, while "और" does not.
    """
    seen: dict[str, str] = {}
    for word in passage_words:
        key = normalize_word(word)
        if not key or key in _COMMON_WORDS or len(key) < 2:
            continue
        if len(word) > MAX_KEYTERM_CHARS:
            continue
        seen.setdefault(key, word.strip())

    # Longest first, then alphabetical so the choice is stable run to run.
    ranked = sorted(seen.values(), key=lambda w: (-len(normalize_word(w)), w))
    return ranked[:limit]


def _words_from_response(response: Any) -> list[tuple[str, float | None, float | None]]:
    """Pull `(text, start, end)` triples out of a Saaras response.

    Falls back to splitting the plain transcript when word timestamps are
    missing, so a reading is still scored (without times) rather than lost.
    """
    words = getattr(response, "words", None)
    if words:
        out = []
        for word in words:
            text = (getattr(word, "text", "") or "").strip()
            if not text:
                continue
            out.append((text, getattr(word, "start", None), getattr(word, "end", None)))
        if out:
            return out

    transcript = (getattr(response, "transcript", "") or "").strip()
    return [(w, None, None) for w in transcript.split() if w]


def transcribe_chunk(
    chunk: AudioChunk,
    language_code: str,
    keyterms: list[str],
    config: ScoringConfig,
    *,
    client: Any | None = None,
) -> list[SpokenWord]:
    """Send one chunk to Saaras in verbatim mode and return its words.

    Timestamps come back relative to the chunk, so the chunk's offset is added
    to put them on the recording's own timeline.
    """
    client = client or build_client()

    kwargs: dict[str, Any] = {
        "model": config.stt_model,
        "mode": "verbatim",
        "language_code": language_code,
        "timestamp_granularity": "word",
    }
    # keyterms and word timestamps are saaras:v4 only; sending them to v3 is a 400.
    if keyterms and config.stt_model == "saaras:v4":
        kwargs["keyterms"] = keyterms[:MAX_KEYTERMS]

    try:
        with open(chunk.path, "rb") as audio_file:
            response = client.speech_to_text.transcribe(file=audio_file, **kwargs)
    except Exception as exc:  # noqa: BLE001 - re-raised with a safe message
        raise SarvamCallFailed(
            f"Saaras failed on chunk {chunk.index} "
            f"({chunk.offset_seconds:.1f}s): {describe_api_error(exc)}"
        ) from exc

    spoken: list[SpokenWord] = []
    for text, start, end in _words_from_response(response):
        spoken.append(
            SpokenWord(
                text=text,
                start=None if start is None else float(start) + chunk.offset_seconds,
                end=None if end is None else float(end) + chunk.offset_seconds,
                chunk_index=chunk.index,
            )
        )

    _flag_hard_cut_words(spoken, chunk)
    return spoken


def _flag_hard_cut_words(spoken: list[SpokenWord], chunk: AudioChunk) -> None:
    """Mark the words touching a cut made without a pause.

    Part of such a word may sit in the neighbouring chunk, so it must never be
    scored as wrong.
    """
    if not spoken:
        return
    if chunk.hard_cut_start:
        spoken[0].at_hard_cut = True
    if chunk.hard_cut_end:
        spoken[-1].at_hard_cut = True


def transcribe_chunks(
    chunks: list[AudioChunk],
    language_code: str,
    keyterms: list[str],
    config: ScoringConfig,
    *,
    client: Any | None = None,
) -> tuple[list[SpokenWord], list[str]]:
    """Transcribe every chunk and merge them into one word list.

    A chunk that fails is reported as a note and its words are simply missing;
    the words either side of the hole become unsure rather than wrong, because
    the chunk's neighbours are flagged as cut.

    Returns the merged words in time order, plus any notes for the teacher's
    report.
    """
    client = client or build_client()
    notes: list[str] = []
    merged: list[SpokenWord] = []

    for chunk in chunks:
        try:
            merged.extend(
                transcribe_chunk(chunk, language_code, keyterms, config, client=client)
            )
        except SarvamCallFailed as exc:
            notes.append(str(exc))
            _flag_neighbours_of_failed_chunk(merged, chunk)

    merged.sort(key=lambda w: (w.start if w.start is not None else float("inf")))
    return merged, notes


def _flag_neighbours_of_failed_chunk(
    merged: list[SpokenWord], failed: AudioChunk
) -> None:
    """Treat the last word before a failed chunk as sitting at a cut."""
    if merged:
        merged[-1].at_hard_cut = True


def measure_clarity(
    spoken_words: list[SpokenWord], phone_wav: str | Path
) -> list[SpokenWord]:
    """Fill in each word's clarity, in dB above the call's noise floor.

    This is what the "unsure" rule uses in place of the per-word confidence
    Saaras does not return. Words are modified in place and returned.
    """
    samples, sample_rate = load_audio(phone_wav)
    mono = samples.mean(axis=1)
    frame_db, frame_seconds = frame_rms(mono, sample_rate)
    floor = noise_floor_db(frame_db)

    for word in spoken_words:
        if word.start is None:
            continue
        end = word.end if word.end is not None else word.start + 0.2
        word.clarity_db = clarity_db_for_span(
            frame_db, frame_seconds, floor, word.start, end
        )
    return spoken_words


def total_audio_seconds(samples: np.ndarray, sample_rate: int) -> float:
    """Length of a recording in seconds, for reporting only."""
    return float(samples.shape[0]) / sample_rate

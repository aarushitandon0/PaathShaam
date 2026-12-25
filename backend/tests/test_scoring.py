"""The whole engine, with a fake Sarvam client. No API key needed.

These cover the parts that join the stages together: chunk-offset merging,
keyterm selection, the JSON report, and the rule that nothing heard is never
scored as a child who got everything wrong.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import spoken, spoken_sequence

from paathshaam.config import ScoringConfig
from paathshaam.models import AudioChunk, WordStatus
from paathshaam.scoring import normalise_for_alignment, score_spoken_words
from paathshaam.transcribe import (
    MAX_KEYTERMS,
    choose_keyterms,
    transcribe_chunk,
    transcribe_chunks,
)

SAMPLES = Path(__file__).resolve().parents[2] / "samples"
PASSAGE_TEXT = "हमारे गाँव में एक छोटा बाग है।"
PASSAGE_WORDS = ["हमारे", "गाँव", "में", "एक", "छोटा", "बाग", "है।"]


# --- a fake Saaras ----------------------------------------------------------


class FakeWord:
    def __init__(self, text: str, start: float | None, end: float | None) -> None:
        self.text = text
        self.start = start
        self.end = end


class FakeResponse:
    def __init__(self, words: list[FakeWord], transcript: str = "") -> None:
        self.words = words
        self.transcript = transcript or " ".join(w.text for w in words)
        self.language_code = "hi-IN"


class FakeSarvam:
    """Mimics the bits of `sarvamai.SarvamAI` the engine touches."""

    def __init__(self, per_chunk: dict[int, list[tuple[str, float, float]]]) -> None:
        self.per_chunk = per_chunk
        self.calls: list[dict] = []
        self.speech_to_text = self._Speech(self)

    class _Speech:
        def __init__(self, outer: "FakeSarvam") -> None:
            self.outer = outer

        def transcribe(self, *, file, **kwargs):
            index = int(Path(file.name).stem.split("_")[-1])
            self.outer.calls.append({"chunk": index, **kwargs})
            words = self.outer.per_chunk.get(index, [])
            return FakeResponse([FakeWord(t, s, e) for t, s, e in words])


def make_chunk(tmp_path: Path, index: int, offset: float, **flags) -> AudioChunk:
    path = tmp_path / f"chunk_{index:03d}.wav"
    path.write_bytes(b"")  # the fake client never reads the bytes
    return AudioChunk(
        index=index,
        offset_seconds=offset,
        duration_seconds=20.0,
        path=str(path),
        **flags,
    )


# --- keyterms ---------------------------------------------------------------


def test_keyterms_are_capped_at_the_api_limit():
    words = [f"शब्द{i}" for i in range(200)]
    assert len(choose_keyterms(words)) == MAX_KEYTERMS


def test_keyterms_skip_common_function_words():
    terms = choose_keyterms(["और", "का", "में", "है", "चिड़िया", "घोंसला"])
    assert "चिड़िया" in terms and "घोंसला" in terms
    assert "और" not in terms and "है" not in terms


def test_keyterms_prefer_the_longer_harder_words():
    terms = choose_keyterms(["घोंसला", "पेड़", "अमरूद"])
    assert terms[0] == "घोंसला"  # longest first: that is where help is needed


def test_keyterms_are_deduplicated_and_stable():
    first = choose_keyterms(["बाग", "बाग।", "बाग", "चिड़िया"])
    assert first == choose_keyterms(["बाग", "बाग।", "बाग", "चिड़िया"])
    assert len([t for t in first if t.startswith("बाग")]) == 1


def test_keyterms_never_exceed_the_character_limit():
    terms = choose_keyterms(["x" * 80, "घोंसला"])
    assert all(len(t) <= 64 for t in terms)


def test_the_sample_passages_fit_the_keyterm_rules():
    for sample in ("hindi_class3_baag.txt", "marathi_class3_shala.txt"):
        from paathshaam.normalize import split_words

        words = split_words((SAMPLES / sample).read_text(encoding="utf-8"))
        terms = choose_keyterms(words)
        assert 0 < len(terms) <= MAX_KEYTERMS
        assert all(len(t) <= 64 for t in terms)


# --- transcription and chunk merging ----------------------------------------


def test_one_chunk_is_sent_in_verbatim_mode_with_word_timestamps(tmp_path):
    client = FakeSarvam({0: [("बाग", 0.5, 0.9)]})
    chunk = make_chunk(tmp_path, 0, 0.0)
    words = transcribe_chunk(chunk, "hi-IN", ["बाग"], ScoringConfig(), client=client)

    sent = client.calls[0]
    assert sent["mode"] == "verbatim"  # the child's mistakes are kept
    assert sent["timestamp_granularity"] == "word"
    assert sent["model"] == "saaras:v4"  # word timestamps and keyterms need v4
    assert sent["keyterms"] == ["बाग"]
    assert [w.text for w in words] == ["बाग"]


def test_keyterms_are_not_sent_to_a_model_that_cannot_take_them(tmp_path):
    client = FakeSarvam({0: []})
    chunk = make_chunk(tmp_path, 0, 0.0)
    transcribe_chunk(
        chunk, "hi-IN", ["बाग"], ScoringConfig(stt_model="saaras:v3"), client=client
    )
    assert "keyterms" not in client.calls[0]


def test_chunk_offsets_are_added_so_times_are_on_one_timeline(tmp_path):
    """Saaras times each chunk from zero; the merge must put them back in place."""
    client = FakeSarvam(
        {
            0: [("हमारे", 0.5, 0.9), ("गाँव", 1.0, 1.4)],
            1: [("में", 0.2, 0.5), ("एक", 0.8, 1.1)],
            2: [("छोटा", 0.1, 0.5)],
        }
    )
    chunks = [
        make_chunk(tmp_path, 0, 0.0),
        make_chunk(tmp_path, 1, 28.0),
        make_chunk(tmp_path, 2, 56.0),
    ]
    words, notes = transcribe_chunks(chunks, "hi-IN", [], ScoringConfig(), client=client)

    assert notes == []
    assert [w.text for w in words] == ["हमारे", "गाँव", "में", "एक", "छोटा"]
    assert [round(w.start, 2) for w in words] == [0.5, 1.0, 28.2, 28.8, 56.1]
    assert [round(w.end, 2) for w in words] == [0.9, 1.4, 28.5, 29.1, 56.5]
    assert [w.chunk_index for w in words] == [0, 0, 1, 1, 2]


def test_merged_words_come_back_in_time_order(tmp_path):
    client = FakeSarvam({0: [("b", 5.0, 5.4)], 1: [("a", 0.1, 0.4)]})
    chunks = [make_chunk(tmp_path, 0, 10.0), make_chunk(tmp_path, 1, 0.0)]
    words, _ = transcribe_chunks(chunks, "hi-IN", [], ScoringConfig(), client=client)
    assert [w.text for w in words] == ["a", "b"]


def test_words_at_a_hard_cut_are_flagged(tmp_path):
    client = FakeSarvam({0: [("एक", 0.1, 0.4), ("छोटा", 0.5, 0.9)]})
    chunk = make_chunk(tmp_path, 0, 0.0, hard_cut_end=True)
    words = transcribe_chunk(chunk, "hi-IN", [], ScoringConfig(), client=client)
    assert words[0].at_hard_cut is False
    assert words[1].at_hard_cut is True  # the last word may be clipped


def test_a_failed_chunk_becomes_a_note_and_does_not_lose_the_rest(tmp_path):
    class HalfBroken(FakeSarvam):
        class _Speech(FakeSarvam._Speech):
            def transcribe(self, *, file, **kwargs):
                index = int(Path(file.name).stem.split("_")[-1])
                if index == 1:
                    raise RuntimeError("Saaras timed out")
                return super().transcribe(file=file, **kwargs)

    client = HalfBroken({0: [("हमारे", 0.5, 0.9)], 2: [("बाग", 0.2, 0.6)]})
    client.speech_to_text = HalfBroken._Speech(client)
    chunks = [make_chunk(tmp_path, i, i * 28.0) for i in range(3)]

    words, notes = transcribe_chunks(chunks, "hi-IN", [], ScoringConfig(), client=client)

    assert len(notes) == 1
    assert "chunk 1" in notes[0]
    assert [w.text for w in words] == ["हमारे", "बाग"]
    # The word before the hole is treated as sitting at a cut, so the words the
    # child read into the lost chunk end up unsure rather than skipped.
    assert words[0].at_hard_cut is True


def test_a_response_without_word_timestamps_still_gives_words(tmp_path):
    class NoTimes(FakeSarvam):
        class _Speech(FakeSarvam._Speech):
            def transcribe(self, *, file, **kwargs):
                return FakeResponse([], transcript="हमारे गाँव में")

    client = NoTimes({})
    client.speech_to_text = NoTimes._Speech(client)
    words = transcribe_chunk(
        make_chunk(tmp_path, 0, 0.0), "hi-IN", [], ScoringConfig(), client=client
    )
    assert [w.text for w in words] == ["हमारे", "गाँव", "में"]
    assert all(w.start is None for w in words)


# --- the report -------------------------------------------------------------


def test_a_perfect_reading_scores_clean():
    report = score_spoken_words(
        PASSAGE_TEXT,
        spoken_sequence(PASSAGE_WORDS, start=3.0, seconds_per_word=0.6),
        "hi-IN",
        ScoringConfig(wcpm_target=45.0),
    )
    assert report.counts["correct"] == 7
    assert report.counts["wrong"] == 0
    assert report.accuracy == 1.0
    assert report.wcpm is not None and report.wcpm > 45
    assert report.needs_help is False


def test_a_struggling_reading_lands_on_the_teachers_list():
    words = spoken_sequence(PASSAGE_WORDS, start=2.0, seconds_per_word=3.0)
    words[5].text = "घर"  # a clearly different word
    del words[4]  # and one skipped
    report = score_spoken_words(PASSAGE_TEXT, words, "hi-IN", ScoringConfig())

    assert report.needs_help is True
    assert report.counts["wrong"] == 1
    assert report.counts["skipped"] == 1
    assert report.needs_help_reasons


def test_nothing_heard_is_not_treated_as_a_child_who_got_everything_wrong():
    """A failed call must never look like a child who cannot read a word."""
    report = score_spoken_words(PASSAGE_TEXT, [], "hi-IN", ScoringConfig())
    assert report.counts["unsure"] == 7
    assert report.counts["wrong"] == 0
    assert report.counts["skipped"] == 0
    assert report.accuracy is None
    assert any("not reached" in note for note in report.notes)


def test_the_report_is_json_serialisable_and_has_what_the_teacher_needs():
    report = score_spoken_words(
        PASSAGE_TEXT,
        spoken_sequence(PASSAGE_WORDS, start=1.0, seconds_per_word=0.8),
        "hi-IN",
        ScoringConfig(),
    )
    payload = json.loads(json.dumps(report.to_dict(), ensure_ascii=False))

    assert payload["language_code"] == "hi-IN"
    assert set(payload) >= {
        "words",
        "counts",
        "wcpm",
        "needs_help",
        "needs_help_reasons",
        "thresholds",
        "accuracy",
    }
    assert len(payload["words"]) == 7
    first = payload["words"][0]
    assert set(first) >= {"index", "passage_word", "status", "start", "end", "reason"}
    assert payload["thresholds"]["wcpm_target"] == ScoringConfig().wcpm_target


def test_the_report_never_contains_the_api_key(monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "sk-should-never-appear")
    report = score_spoken_words(
        PASSAGE_TEXT,
        spoken_sequence(PASSAGE_WORDS),
        "hi-IN",
        ScoringConfig(),
    )
    assert "should-never-appear" not in json.dumps(report.to_dict(), ensure_ascii=False)


def test_an_empty_passage_is_rejected():
    with pytest.raises(ValueError, match="no words"):
        score_spoken_words("   ", [spoken("बाग", 0, 0.4)], "hi-IN", ScoringConfig())


def test_the_whole_hindi_sample_scores_end_to_end():
    from paathshaam.normalize import split_words

    text = (SAMPLES / "hindi_class3_baag.txt").read_text(encoding="utf-8")
    words = split_words(text)
    transcript = spoken_sequence(words, start=4.0, seconds_per_word=0.7)

    report = score_spoken_words(text, transcript, "hi-IN", ScoringConfig())
    assert report.counts["total"] == len(words)
    assert report.counts["correct"] == len(words)
    assert report.needs_help is False


def test_the_whole_marathi_sample_scores_end_to_end():
    from paathshaam.normalize import split_words

    text = (SAMPLES / "marathi_class3_shala.txt").read_text(encoding="utf-8")
    words = split_words(text)
    transcript = spoken_sequence(words, start=4.0, seconds_per_word=0.7)

    report = score_spoken_words(text, transcript, "mr-IN", ScoringConfig())
    assert report.counts["correct"] == len(words)
    assert report.language_code == "mr-IN"


# --- script normalisation inside the scorer ---------------------------------


def test_no_transliteration_is_attempted_when_the_scripts_already_agree():
    """The usual case must cost nothing: no Sarvam call at all."""

    def explode(word, source):  # pragma: no cover - must not be called
        raise AssertionError("transliteration should not have been needed")

    class Stub:
        transliterate = staticmethod(explode)
        failures = 0

    norm_passage, norm_spoken, notes = normalise_for_alignment(
        PASSAGE_WORDS,
        [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE_WORDS)],
        "hi-IN",
        transliterator=Stub(),
    )
    assert norm_passage[5] == "बाग"
    assert norm_spoken[5] == "बाग"
    assert notes == []


def test_a_romanised_transcript_is_brought_into_the_passages_script():
    """If Saaras answers in Latin, the words are transliterated before comparing."""
    mapping = {"hamare": "हमारे", "gaon": "गाँव", "baag": "बाग"}

    class Stub:
        failures = 0

        @staticmethod
        def transliterate(word, source_language_code):
            assert source_language_code == "en-IN"
            return mapping.get(word.lower(), word)

    spoken_words = [spoken("hamare", 0, 0.4), spoken("baag", 0.5, 0.9)]
    norm_passage, norm_spoken, notes = normalise_for_alignment(
        PASSAGE_WORDS, spoken_words, "hi-IN", transliterator=Stub()
    )
    assert norm_spoken == ["हमारे", "बाग"]
    assert norm_passage[0] == "हमारे"
    assert any("transliterated" in n for n in notes)


def test_failed_transliterations_are_reported_to_the_owner():
    class Stub:
        failures = 3

        @staticmethod
        def transliterate(word, source_language_code):
            return word

    _, _, notes = normalise_for_alignment(
        PASSAGE_WORDS, [spoken("phone", 0, 0.4)], "hi-IN", transliterator=Stub()
    )
    assert any("transliteration call(s) failed" in n for n in notes)

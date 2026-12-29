"""The cut between the reading and the practice at the end of the call.

Every test here runs with no API key and no real recording: the agent's channel
is built as plain numpy samples, and the span arithmetic is pure.
"""

from __future__ import annotations

import numpy as np
import pytest
import soundfile as sf

from paathshaam.audio import PHONE_SAMPLE_RATE
from paathshaam.config import ScoringConfig
from paathshaam.models import ReadingReport, WordResult, WordStatus
from paathshaam.practice import (
    ReadingCut,
    find_cut,
    practice_start_from_spans,
    practised_words_from_variables,
    speech_spans,
    words_worth_practising,
    write_reading_only,
)


# ---------------------------------------------------------------------------
# The rule, on hand-made spans.
# ---------------------------------------------------------------------------


def test_the_cut_is_where_the_agent_speaks_again_after_the_long_silence():
    """greeting, 90s of reading, then praise: the cut is the praise."""
    spans = [(0.0, 8.0), (98.0, 103.0), (104.0, 112.0)]

    cut = practice_start_from_spans(spans, min_reading_gap_seconds=20.0)

    assert cut == 98.0


def test_a_call_the_agent_never_went_quiet_on_is_not_cut():
    """No reading-shaped silence means no reading to cut off from."""
    spans = [(0.0, 8.0), (12.0, 18.0), (21.0, 30.0)]

    assert practice_start_from_spans(spans, min_reading_gap_seconds=20.0) is None


def test_one_turn_of_the_agent_cannot_be_a_cut():
    """The agent has to come back for there to be practice to cut off."""
    assert practice_start_from_spans([(0.0, 9.0)], min_reading_gap_seconds=20.0) is None
    assert practice_start_from_spans([], min_reading_gap_seconds=20.0) is None


def test_the_longest_silence_wins_when_there_is_more_than_one():
    """A page read in two halves must not cut at the shorter break."""
    spans = [(0.0, 6.0), (30.0, 32.0), (95.0, 100.0)]

    # 24s of silence after the greeting, 63s after the second turn.
    cut = practice_start_from_spans(spans, min_reading_gap_seconds=20.0)

    assert cut == 95.0


def test_a_silence_at_the_very_end_of_the_call_is_not_a_cut():
    """Nothing follows it, so there is nothing to cut away."""
    spans = [(0.0, 8.0), (10.0, 14.0)]  # then 90s of nothing, call ends

    assert practice_start_from_spans(spans, min_reading_gap_seconds=20.0) is None


# ---------------------------------------------------------------------------
# Finding the agent's turns in audio.
# ---------------------------------------------------------------------------


def _tone(seconds: float, sample_rate: int = PHONE_SAMPLE_RATE) -> np.ndarray:
    """A stretch of speech-ish audio."""
    t = np.arange(int(seconds * sample_rate)) / sample_rate
    return (0.4 * np.sin(2 * np.pi * 300.0 * t)).astype(np.float32)


def _hiss(seconds: float, sample_rate: int = PHONE_SAMPLE_RATE) -> np.ndarray:
    """A quiet phone line: never truly silent."""
    rng = np.random.default_rng(3)
    return (rng.normal(0.0, 0.0004, int(seconds * sample_rate))).astype(np.float32)


def test_the_agents_turns_are_found_over_line_noise():
    channel = np.concatenate([_tone(2.0), _hiss(30.0), _tone(3.0)])

    spans = speech_spans(channel, PHONE_SAMPLE_RATE, min_speech_seconds=0.4)

    assert len(spans) == 2
    assert spans[0][0] == pytest.approx(0.0, abs=0.1)
    assert spans[0][1] == pytest.approx(2.0, abs=0.2)
    assert spans[1][0] == pytest.approx(32.0, abs=0.3)


def test_a_click_on_the_line_is_not_a_turn():
    """40 ms of noise is not the agent speaking."""
    channel = np.concatenate([_tone(2.0), _hiss(25.0), _tone(0.04), _hiss(5.0)])

    spans = speech_spans(channel, PHONE_SAMPLE_RATE, min_speech_seconds=0.4)

    assert len(spans) == 1


# ---------------------------------------------------------------------------
# The whole cut, on a two-channel file.
# ---------------------------------------------------------------------------


def _stereo_call(path, *, reading_seconds: float = 40.0):
    """A whole call: greeting, the child reading, then praise and practice.

    Caller on the left channel, agent on the right, the way Sarvam's stitched
    recording comes back.
    """
    agent = np.concatenate([_tone(3.0), _hiss(reading_seconds), _tone(6.0)])
    caller = np.concatenate(
        [_hiss(3.0), _tone(reading_seconds), _hiss(1.0), _tone(5.0)]
    )
    length = min(agent.size, caller.size)
    stereo = np.stack([caller[:length], agent[:length]], axis=1)
    sf.write(str(path), stereo, PHONE_SAMPLE_RATE, subtype="PCM_16")
    return path


def test_the_cut_is_found_on_a_two_channel_call(tmp_path):
    config = ScoringConfig(practice_min_reading_gap_seconds=20.0)
    recording = _stereo_call(tmp_path / "call.wav")

    cut = find_cut(recording, config)

    assert cut.was_cut
    assert cut.practice_start == pytest.approx(43.0, abs=0.5)
    assert "was cut at" in cut.note


def test_only_the_reading_half_of_the_childs_channel_is_written(tmp_path):
    config = ScoringConfig(practice_min_reading_gap_seconds=20.0)
    recording = _stereo_call(tmp_path / "call.wav")
    cut = find_cut(recording, config)

    reading = write_reading_only(recording, tmp_path / "reading.wav", cut)

    samples, rate = sf.read(str(reading), always_2d=True)
    assert samples.shape[1] == 1, "the agent's channel must not be in it"
    assert samples.shape[0] / rate == pytest.approx(cut.practice_start, abs=0.05)


def test_a_mono_recording_is_scored_whole_and_says_so(tmp_path):
    """There is no agent channel to read, so nothing may be thrown away."""
    path = tmp_path / "mono.wav"
    sf.write(str(path), _tone(12.0), PHONE_SAMPLE_RATE, subtype="PCM_16")
    config = ScoringConfig()

    cut = find_cut(path, config)
    reading = write_reading_only(path, tmp_path / "reading.wav", cut)

    assert not cut.was_cut
    assert "only 1 channel" in cut.note
    samples, rate = sf.read(str(reading), always_2d=True)
    assert samples.shape[0] / rate == pytest.approx(12.0, abs=0.05)


def test_a_call_with_no_reading_in_it_keeps_the_whole_channel(tmp_path):
    """The parent said the child was out: the agent never went quiet."""
    agent = np.concatenate([_tone(3.0), _hiss(2.0), _tone(3.0)])
    caller = np.concatenate([_hiss(3.0), _tone(2.0), _hiss(3.0)])
    stereo = np.stack([caller, agent], axis=1)
    path = tmp_path / "short.wav"
    sf.write(str(path), stereo, PHONE_SAMPLE_RATE, subtype="PCM_16")

    cut = find_cut(path, ScoringConfig())
    reading = write_reading_only(path, tmp_path / "reading.wav", cut)

    assert not cut.was_cut
    assert "never went quiet" in cut.note
    samples, rate = sf.read(str(reading), always_2d=True)
    assert samples.shape[0] / rate == pytest.approx(8.0, abs=0.05)


def test_the_reading_seconds_of_a_cut_is_the_reading_not_the_call():
    cut = ReadingCut(practice_start=95.0, total_seconds=140.0)

    assert cut.reading_seconds == 95.0
    assert ReadingCut(practice_start=None, total_seconds=140.0).reading_seconds == 140.0


# ---------------------------------------------------------------------------
# Choosing the words, and reading the agent's answer.
# ---------------------------------------------------------------------------


def _report(*statuses: tuple[str, WordStatus]) -> ReadingReport:
    return ReadingReport(
        language_code="hi-IN",
        words=[
            WordResult(
                index=index,
                passage_word=word,
                normalized=word.strip("।"),
                status=status,
            )
            for index, (word, status) in enumerate(statuses)
        ],
    )


def test_the_words_worth_practising_are_the_wrong_and_skipped_ones():
    report = _report(
        ("हमारे", WordStatus.CORRECT),
        ("गाँव", WordStatus.WRONG),
        ("में", WordStatus.CORRECT),
        ("बाग", WordStatus.SKIPPED),
    )

    assert words_worth_practising(report, ScoringConfig()) == ["गाँव", "बाग"]


def test_an_unsure_word_is_never_practised():
    """The app did not judge it, so the child is not made to repeat it."""
    report = _report(
        ("चिड़िया", WordStatus.UNSURE),
        ("पेड़", WordStatus.WRONG),
    )

    assert words_worth_practising(report, ScoringConfig()) == ["पेड़"]


def test_at_most_three_words_are_practised():
    report = _report(*[(f"शब्द{i}", WordStatus.WRONG) for i in range(9)])

    words = words_worth_practising(report, ScoringConfig())

    assert len(words) == 3
    assert words == ["शब्द0", "शब्द1", "शब्द2"]


def test_the_cap_comes_from_the_config():
    report = _report(*[(f"शब्द{i}", WordStatus.WRONG) for i in range(9)])

    words = words_worth_practising(report, ScoringConfig(max_practice_on_call=1))

    assert words == ["शब्द0"]


def test_the_same_word_is_not_practised_twice():
    report = _report(
        ("बाग", WordStatus.WRONG),
        ("में", WordStatus.CORRECT),
        ("बाग।", WordStatus.WRONG),
    )

    assert words_worth_practising(report, ScoringConfig()) == ["बाग"]


def test_the_agents_practised_words_are_read_from_a_list():
    variables = {"practised_words": ["बाग", "पेड़"], "handed_to_child": "yes"}

    assert practised_words_from_variables(variables, limit=3) == ["बाग", "पेड़"]


def test_the_agents_practised_words_are_read_from_one_string_too():
    """The docs do not fix the shape a non-enum output variable comes back in."""
    assert practised_words_from_variables(
        {"practised_words": "बाग, पेड़, ऊँची"}, limit=3
    ) == ["बाग", "पेड़", "ऊँची"]
    assert practised_words_from_variables(
        {"practised_words": "बाग पेड़"}, limit=3
    ) == ["बाग", "पेड़"]


def test_a_missing_or_empty_practised_words_variable_is_no_words():
    assert practised_words_from_variables(None, limit=3) == []
    assert practised_words_from_variables({}, limit=3) == []
    assert practised_words_from_variables({"practised_words": ""}, limit=3) == []
    assert practised_words_from_variables({"practised_words": "none"}, limit=3) == []
    assert practised_words_from_variables({"practised_words": 7}, limit=3) == []


def test_the_agent_cannot_hand_back_more_words_than_it_was_asked_for():
    """A longer list is a prompt that was not followed, not a longer lesson."""
    words = practised_words_from_variables(
        {"practised_words": "a, b, c, d, e"}, limit=3
    )

    assert words == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# The reading is still cut before the practice AND before the questions.
#
# The call does more after the reading than it used to: it praises the child,
# practises up to three hard words, and then asks two questions about the page
# and waits for the answers.  A question's answer is the child's own sentence,
# not the page's, so if it were left on the end of the recording the aligner
# would mark the page against it.  These tests are the guarantee that it is not.
# ---------------------------------------------------------------------------


def test_a_long_pause_while_a_child_thinks_about_a_question_is_not_the_reading():
    """The reading is 95s; the longest thinking pause is 18s. The cut is the praise.

    This is the shape of the whole call now: greeting, the page, praise, three
    practised words, then two questions with a wait after each.
    """
    spans = [
        (0.0, 8.0),       # greeting, and "now read it to me"
        (103.0, 108.0),   # praise - the cut
        (110.0, 112.0),   # practice: word one
        (114.0, 116.0),   # word two
        (118.0, 120.0),   # word three
        (122.0, 127.0),   # the first question
        (145.0, 150.0),   # ...18s later, the second question
        (166.0, 172.0),   # goodbye
    ]

    cut = practice_start_from_spans(spans, min_reading_gap_seconds=20.0)

    assert cut == 103.0


def test_a_recall_question_before_the_reading_does_not_move_the_cut():
    """A child who read a page yesterday is asked about it first, then reads."""
    spans = [
        (0.0, 8.0),       # greeting
        (10.0, 16.0),     # "do you remember yesterday's story?"
        (24.0, 30.0),     # "very good - now read today's page"
        (125.0, 130.0),   # praise - the cut, after 95s of reading
        (132.0, 137.0),   # the questions about today's page
        (155.0, 160.0),
    ]

    cut = practice_start_from_spans(spans, min_reading_gap_seconds=20.0)

    assert cut == 125.0


def test_a_child_who_thinks_for_longer_than_the_threshold_is_still_not_the_reading():
    """Because the reading is longer still: a page takes well over a minute.

    This is the whole reason the rule is "the longest gap" and not "the first gap
    over twenty seconds".  A 25s think about a why question clears the floor, and
    loses to a 95s reading every time.
    """
    spans = [
        (0.0, 8.0),
        (103.0, 108.0),   # praise, after 95s of reading - the cut
        (110.0, 115.0),   # a question
        (140.0, 145.0),   # ...25s of thinking later, the next one
    ]

    cut = practice_start_from_spans(spans, min_reading_gap_seconds=20.0)

    assert cut == 103.0


def test_the_questions_are_outside_the_audio_that_gets_scored(tmp_path):
    """End to end on built audio: the child's answers never reach the aligner."""
    config = ScoringConfig(practice_min_reading_gap_seconds=20.0)

    # agent: greeting | silent for the reading | praise, practice, questions
    agent = np.concatenate(
        [
            _tone(3.0),
            _hiss(40.0),
            _tone(4.0),    # praise
            _hiss(1.0),
            _tone(3.0),    # practice
            _hiss(1.0),
            _tone(3.0),    # the first question
            _hiss(6.0),    # the child thinking
            _tone(3.0),    # the second question
        ]
    )
    # caller: quiet through the greeting, reads, then repeats words and answers
    caller = np.concatenate(
        [
            _hiss(3.0),
            _tone(40.0),   # the reading - the only thing that may be scored
            _hiss(4.0),
            _tone(3.0),    # repeating the practised words
            _hiss(1.0),
            _tone(3.0),
            _hiss(6.0),
            _tone(6.0),    # answering the questions
        ]
    )
    length = min(agent.size, caller.size)
    stereo = np.stack([caller[:length], agent[:length]], axis=1)
    recording = tmp_path / "call_with_questions.wav"
    sf.write(str(recording), stereo, PHONE_SAMPLE_RATE, subtype="PCM_16")

    cut = find_cut(recording, config)
    kept = write_reading_only(recording, tmp_path / "reading.wav", cut)

    # The cut is the praise, at about 43s, and nothing after it is kept.
    assert cut.practice_start == pytest.approx(43.0, abs=0.5)
    assert "the questions after that point were not scored" in cut.note
    samples, rate = sf.read(str(kept))
    assert samples.shape[0] / rate == pytest.approx(43.0, abs=0.5)


def test_a_call_with_no_reading_in_it_still_says_so_now_there_are_questions_too():
    """A child who was out, or a parent who talked the call through."""
    spans = [(0.0, 8.0), (12.0, 18.0), (21.0, 30.0), (33.0, 40.0)]

    assert practice_start_from_spans(spans, min_reading_gap_seconds=20.0) is None

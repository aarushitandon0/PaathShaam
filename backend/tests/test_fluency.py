"""Words correct per minute, from hand-made timestamps. No API key needed."""

from __future__ import annotations

import pytest
from conftest import spoken, spoken_sequence

from paathshaam.align import score_alignment
from paathshaam.config import ScoringConfig
from paathshaam.fluency import (
    assess_needs_help,
    error_rate,
    reading_seconds,
    reading_span,
    words_correct_per_minute,
)
from paathshaam.models import WordResult, WordStatus

PASSAGE = ["हमारे", "गाँव", "में", "एक", "छोटा", "बाग", "है"]


def results_with(statuses: list[WordStatus]) -> list[WordResult]:
    return [
        WordResult(index=i, passage_word=f"w{i}", normalized=f"w{i}", status=s)
        for i, s in enumerate(statuses)
    ]


# --- the reading span -------------------------------------------------------


def test_span_runs_from_the_first_word_to_the_last():
    words = [spoken("a", 12.0, 12.5), spoken("b", 13.0, 13.5), spoken("c", 14.0, 14.6)]
    assert reading_span(words) == (12.0, 14.6)
    assert reading_seconds(words) == pytest.approx(2.6)


def test_the_call_before_the_reading_does_not_count():
    """The greeting and handing over the phone must not count against the child.

    Ten seconds of call before the first word, and the child reads for five.
    """
    words = spoken_sequence(["a", "b", "c", "d", "e"], start=10.0, seconds_per_word=1.0)
    seconds = reading_seconds(words)
    # First start (10.0) to last end (14.8): the ten seconds before do not count.
    assert seconds == pytest.approx(4.8)


def test_span_ignores_words_with_no_timestamp():
    words = [spoken("a", None, None), spoken("b", 5.0, 5.5), spoken("c", 6.0, 6.5)]
    assert reading_span(words) == (5.0, 6.5)


def test_span_is_none_when_nothing_has_a_timestamp():
    assert reading_span([spoken("a", None, None)]) is None
    assert reading_seconds([]) is None


def test_a_word_with_a_start_but_no_end_still_marks_the_reach():
    words = [spoken("a", 1.0, 1.5), spoken("b", 9.0, None)]
    assert reading_span(words) == (1.0, 9.0)


# --- words correct per minute ----------------------------------------------


def test_thirty_correct_words_in_thirty_seconds_is_sixty_wcpm():
    words = spoken_sequence([f"w{i}" for i in range(30)], start=0.0, seconds_per_word=1.0)
    # The span is first start (0.0) to last end (29.8), so just under 30s.
    results = results_with([WordStatus.CORRECT] * 30)
    wcpm = words_correct_per_minute(results, words)
    assert 60.0 <= wcpm <= 61.0


def test_only_correct_words_count_towards_wcpm():
    """It is words *correct* per minute: wrong, skipped and unsure do not count."""
    words = spoken_sequence([f"w{i}" for i in range(10)], start=0.0, seconds_per_word=6.0)
    results = results_with(
        [WordStatus.CORRECT] * 5
        + [WordStatus.WRONG, WordStatus.SKIPPED, WordStatus.UNSURE]
        + [WordStatus.CORRECT] * 2
    )
    # 7 correct over the span from 0.0 to 58.8 seconds.
    wcpm = words_correct_per_minute(results, words)
    assert 7.0 <= wcpm <= 7.3


def test_wcpm_is_not_measurable_without_timestamps():
    results = results_with([WordStatus.CORRECT] * 3)
    assert words_correct_per_minute(results, [spoken("a", None, None)]) is None
    assert words_correct_per_minute(results, []) is None


def test_a_reading_under_a_second_gives_no_wcpm_rather_than_a_wild_number():
    words = [spoken("a", 1.0, 1.2), spoken("b", 1.3, 1.5)]
    results = results_with([WordStatus.CORRECT] * 2)
    assert words_correct_per_minute(results, words) is None


def test_wcpm_comes_from_the_timestamps_not_the_recording_length():
    """Same words, same reading, but twenty seconds of silence after the end."""
    words = spoken_sequence([f"w{i}" for i in range(20)], start=2.0, seconds_per_word=1.0)
    results = results_with([WordStatus.CORRECT] * 20)
    first = words_correct_per_minute(results, words)

    padded = list(words)  # the call ran on, but the child stopped reading
    assert words_correct_per_minute(results, padded) == first


def test_wcpm_through_the_real_scoring_path():
    """End to end from a transcript: five of seven words right in ten seconds."""
    config = ScoringConfig()
    words = spoken_sequence(PASSAGE, start=5.0, seconds_per_word=2.0)
    words[5].text = "घर"  # one clearly wrong word
    words = words[:4] + words[5:]  # and one word skipped: छोटा

    results, _ = score_alignment(PASSAGE, words, config)
    wcpm = words_correct_per_minute(results, words)
    seconds = reading_seconds(words)

    correct = sum(1 for r in results if r.status is WordStatus.CORRECT)
    assert correct == 5
    assert wcpm == correct * 60.0 / seconds


# --- error rate and the needs-help flag -------------------------------------


def test_error_rate_leaves_unsure_words_out_of_the_fraction():
    results = results_with(
        [WordStatus.CORRECT] * 6 + [WordStatus.WRONG, WordStatus.UNSURE, WordStatus.UNSURE]
    )
    # 1 wrong out of 7 judged words, not out of 9.
    assert error_rate(results) == 1 / 7


def test_error_rate_is_none_when_nothing_was_judged():
    assert error_rate(results_with([WordStatus.UNSURE] * 5)) is None
    assert error_rate([]) is None


def test_slow_reading_flags_the_child():
    config = ScoringConfig(wcpm_target=45.0)
    results = results_with([WordStatus.CORRECT] * 10)
    needs_help, reasons = assess_needs_help(results, 30.0, config)
    assert needs_help
    assert "below the target" in reasons[0]


def test_fast_and_accurate_reading_does_not_flag_the_child():
    config = ScoringConfig(wcpm_target=45.0, max_error_rate=0.2)
    results = results_with([WordStatus.CORRECT] * 10)
    needs_help, reasons = assess_needs_help(results, 70.0, config)
    assert not needs_help
    assert reasons == []


def test_too_many_wrong_words_flags_the_child_even_when_fast():
    config = ScoringConfig(wcpm_target=45.0, max_error_rate=0.2)
    results = results_with([WordStatus.CORRECT] * 7 + [WordStatus.WRONG] * 3)
    needs_help, reasons = assess_needs_help(results, 90.0, config)
    assert needs_help
    assert "wrong or skipped" in reasons[0]


def test_both_thresholds_can_fire_at_once():
    config = ScoringConfig(wcpm_target=45.0, max_error_rate=0.2)
    results = results_with([WordStatus.CORRECT] * 5 + [WordStatus.SKIPPED] * 5)
    needs_help, reasons = assess_needs_help(results, 20.0, config)
    assert needs_help
    assert len(reasons) == 2


def test_a_call_with_nothing_scoreable_is_flagged_with_that_reason():
    needs_help, reasons = assess_needs_help(
        results_with([WordStatus.UNSURE] * 5), None, ScoringConfig()
    )
    assert needs_help
    assert "nothing could be scored" in reasons[0]


def test_the_thresholds_really_are_configurable():
    results = results_with([WordStatus.CORRECT] * 8 + [WordStatus.WRONG] * 2)
    lenient = ScoringConfig(wcpm_target=10.0, max_error_rate=0.5)
    strict = ScoringConfig(wcpm_target=80.0, max_error_rate=0.05)
    assert assess_needs_help(results, 40.0, lenient)[0] is False
    assert assess_needs_help(results, 40.0, strict)[0] is True

"""Marking the answers, the recall schedule, and the two-evening alert.

Every test here runs with **no API key, no recording and no database** bar the
few that need one, because every rule that decides anything about a child is
pure.  The rule being protected throughout is the same one the per-word scoring
protects: *a child is never marked down on something the app could not hear*.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from paathshaam.comprehension import (
    OUT_OF_TIME_REASON,
    AnswerMark,
    QuestionMark,
    RecallPick,
    answers_from_transcript,
    choose_recall,
    evenings_not_understood,
    mark_answer,
    marks_from_variables,
    questions_fit,
    seconds_left_for_questions,
    skipped_from_variables,
    summarise,
)
from paathshaam.config import ScoringConfig
from paathshaam.questions import KIND_WHAT, KIND_WHY, PageQuestion
from paathshaam.store import (
    ASKED_TODAY,
    NOT_UNDERSTOOD,
    PARTLY,
    UNDERSTANDING_SKIPPED,
    UNDERSTANDING_UNSURE,
    UNDERSTOOD,
)


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig()


WHAT = PageQuestion(
    kind=KIND_WHAT,
    question="आरव ने बाग में क्या देखा?",
    expected_answer="आरव ने बाग में एक चिड़िया देखी।",
    key_points=["चिड़िया", "आरव", "बाग"],
)

WHY = PageQuestion(
    kind=KIND_WHY,
    question="चिड़िया आरव से डरना क्यों भूल गई?",
    expected_answer="आरव रोज़ उसके बच्चों के लिए पानी रखने लगा।",
    key_points=["पानी", "रोज़", "बच्चे"],
)


# ---------------------------------------------------------------------------
# Marking one answer.
# ---------------------------------------------------------------------------


def test_an_answer_in_the_page_s_own_words_is_understood(config):
    marked = mark_answer(WHAT, "आरव ने बाग में चिड़िया देखी", config)

    assert marked.mark == UNDERSTOOD
    assert marked.got_it is True
    assert "3 of the 3" in marked.reason


def test_an_answer_in_the_child_s_own_words_is_still_understood(config):
    """A child does not have to read the answer back off the page."""
    marked = mark_answer(WHAT, "चिड़िया थी वहाँ बाग के अंदर, आरव ने देखी", config)

    assert marked.mark == UNDERSTOOD


def test_half_an_answer_is_partly_understood(config):
    marked = mark_answer(WHY, "पानी रखा था", config)

    assert marked.mark == PARTLY
    assert marked.got_it is True


def test_an_answer_about_something_else_is_not_understood(config):
    """There was a real answer, long enough to judge, and none of it was there."""
    marked = mark_answer(WHAT, "मैंने कल मेला देखा बहुत मज़ा आया", config)

    assert marked.mark == NOT_UNDERSTOOD
    assert marked.judged is True


def test_a_child_who_says_they_do_not_know_is_marked_not(config):
    """That is an answer, and a teacher needs to see it."""
    marked = mark_answer(WHAT, "पता नहीं", config)

    assert marked.mark == NOT_UNDERSTOOD
    assert "did not know" in marked.reason


def test_no_answer_at_all_is_unsure_and_never_not(config):
    """The whole rule of this module, in one test."""
    marked = mark_answer(WHAT, "", config)

    assert marked.mark == UNDERSTANDING_UNSURE
    assert marked.judged is False
    assert "not counted either way" in marked.reason


def test_an_answer_too_short_to_judge_is_unsure_and_never_not(config):
    """A one-word grunt is not evidence that a child did not follow the story."""
    marked = mark_answer(WHAT, "हाँ", config)

    assert marked.mark == UNDERSTANDING_UNSURE
    assert "too short to judge" in marked.reason


def test_an_answer_in_a_mix_of_languages_still_counts(config):
    """Ask in the call's language, accept an answer in any of them."""
    marked = mark_answer(WHAT, "Aarav saw a चिड़िया in the बाग", config)

    assert marked.mark == UNDERSTOOD


def test_a_spelling_a_phone_line_invented_still_counts(config):
    """One letter off is what a phone line does, not what a child does."""
    marked = mark_answer(WHAT, "आरव ने बाग में चिडिया देखी", config)

    assert marked.mark == UNDERSTOOD


def test_a_question_with_no_key_points_falls_back_to_its_answer(config):
    bare = PageQuestion(
        kind=KIND_WHAT,
        question="आरव ने क्या देखा?",
        expected_answer="आरव ने चिड़िया देखी",
        key_points=[],
    )

    assert mark_answer(bare, "आरव ने चिड़िया देखी", config).mark == UNDERSTOOD


def test_the_thresholds_can_be_moved(config):
    """A state that wants a stricter bar gets one, and the rule stays the same."""
    strict = ScoringConfig(understood_share=0.99, partly_share=0.5)

    assert mark_answer(WHY, "पानी रोज़ रखा", strict).mark == PARTLY
    assert mark_answer(WHY, "पानी रोज़ रखा", config).mark == UNDERSTOOD


# ---------------------------------------------------------------------------
# Finding the answers in the call's own transcript.
# ---------------------------------------------------------------------------


def _agent(text: str) -> dict:
    return {"role": "assistant", "content": text}


def _child(text: str) -> dict:
    return {"role": "user", "content": text}


def test_each_answer_is_taken_from_after_its_own_question():
    messages = [
        _agent("अब धीरे-धीरे ज़ोर से पढ़ो, मैं सुन रही हूँ"),
        _child("हो गया"),
        _agent("शाबाश! अब बताओ, आरव ने बाग में क्या देखा?"),
        _child("आरव ने चिड़िया देखी"),
        _agent("बहुत अच्छा। और चिड़िया आरव से डरना क्यों भूल गई?"),
        _child("क्योंकि वो रोज़ पानी रखता था"),
        _agent("शाबाश, कल फिर बात होगी"),
    ]

    answers = answers_from_transcript(messages, [WHAT, WHY])

    assert "चिड़िया" in answers[0]
    assert "पानी" in answers[1]
    # The reading turn before the first question is nobody's answer.
    assert "हो गया" not in answers[0]


def test_a_question_the_agent_never_asked_comes_back_empty():
    """Which is marked unsure, which is the right answer for a question nobody put."""
    messages = [
        _agent("शाबाश! अब बताओ, आरव ने बाग में क्या देखा?"),
        _child("चिड़िया"),
        _agent("कल फिर बात होगी"),
    ]

    answers = answers_from_transcript(messages, [WHAT, WHY])

    assert answers[1] == ""


def test_an_empty_transcript_leaves_every_answer_empty():
    assert answers_from_transcript([], [WHAT, WHY]) == ["", ""]


def test_a_webhook_turn_with_en_text_instead_of_content_is_still_read():
    """The webhook payload translates; the Analytics transcript does not."""
    messages = [
        {"role": "assistant", "en_text": "Now tell me, what did Aarav see in the garden?"},
        {"role": "user", "en_text": "he saw a bird"},
    ]

    answers = answers_from_transcript(
        messages,
        [
            PageQuestion(
                kind=KIND_WHAT,
                question="what did Aarav see in the garden",
                expected_answer="Aarav saw a bird in the garden",
                key_points=["bird", "Aarav", "garden"],
            )
        ],
    )

    assert "bird" in answers[0]


def test_the_agent_role_is_spelled_both_ways():
    """The docs' own warning: transcripts say "assistant", the rest says "agent"."""
    messages = [
        {"role": "agent", "content": "आरव ने बाग में क्या देखा?"},
        {"role": "caller", "content": "चिड़िया देखी आरव ने"},
    ]

    assert "चिड़िया" in answers_from_transcript(messages, [WHAT])[0]


# ---------------------------------------------------------------------------
# Was there time for the questions at all?
# ---------------------------------------------------------------------------


def test_a_call_with_plenty_left_asks_the_questions(config):
    assert questions_fit(200.0, config) is True
    assert seconds_left_for_questions(200.0, config) == pytest.approx(220.0)


def test_a_call_with_under_ninety_seconds_left_skips_them(config):
    """Better not asked than cut off mid-sentence by a call that hangs up."""
    assert questions_fit(350.0, config) is False
    assert seconds_left_for_questions(350.0, config) == pytest.approx(70.0)


def test_exactly_ninety_seconds_is_enough(config):
    assert questions_fit(config.max_call_seconds - 90.0, config) is True


def test_a_call_of_unknown_length_is_not_written_off(config):
    """They are asked; one that did not fit comes back unanswered and unsure."""
    assert questions_fit(None, config) is True
    assert seconds_left_for_questions(None, config) is None


def test_the_agent_s_own_out_of_time_becomes_the_line_she_reads():
    assert skipped_from_variables({"questions_skipped": "out_of_time"}) == (
        OUT_OF_TIME_REASON
    )
    assert skipped_from_variables({"questions_skipped": "no"}) == ""
    assert skipped_from_variables(None) == ""
    assert "no questions" in skipped_from_variables(
        {"questions_skipped": "no_questions"}
    )


# ---------------------------------------------------------------------------
# The agent's own live marks, as a fallback.
# ---------------------------------------------------------------------------


def test_the_agent_s_enum_values_become_the_store_s_marks():
    marks = marks_from_variables(
        {"question_1_result": "understood", "question_2_result": "unclear"}
    )

    assert marks == [UNDERSTOOD, UNDERSTANDING_UNSURE]


def test_anything_the_agent_sends_that_is_not_its_own_enum_is_ignored():
    """Never guessed at: an unknown value leaves the question unmarked."""
    assert marks_from_variables({"question_1_result": "probably fine"}) == [None, None]
    assert marks_from_variables(None) == [None, None]
    assert marks_from_variables({}) == [None, None]


# ---------------------------------------------------------------------------
# The recall schedule.
# ---------------------------------------------------------------------------

TONIGHT = datetime(2026, 12, 29, 19, 0)


def _story(run_id: int, page: int, nights_ago: int) -> dict:
    when = TONIGHT.replace(day=TONIGHT.day - nights_ago)
    return {"run_id": run_id, "page": page, "call_at": when.isoformat()}


def test_last_night_s_story_is_asked_about_tonight():
    pick = choose_recall([_story(7, 115, 1)], tonight=TONIGHT)

    assert pick == RecallPick(run_id=7, page=115, days_ago=1)
    assert pick.asked_on == "recall_1"


def test_a_story_from_three_evenings_ago_is_asked_about_again():
    pick = choose_recall([_story(7, 115, 3)], tonight=TONIGHT)

    assert pick == RecallPick(run_id=7, page=115, days_ago=3)
    assert pick.asked_on == "recall_3"


def test_nothing_is_due_on_the_evenings_in_between():
    """Two and four nights ago are neither of the two recall windows."""
    assert choose_recall([_story(7, 115, 2)], tonight=TONIGHT) is None
    assert choose_recall([_story(7, 115, 4)], tonight=TONIGHT) is None


def test_a_child_with_no_earlier_story_is_asked_nothing():
    assert choose_recall([], tonight=TONIGHT) is None


def test_the_older_story_wins_when_two_are_due():
    """One recall question per call: the one closest to being forgotten."""
    pick = choose_recall(
        [_story(7, 115, 1), _story(4, 90, 3)], tonight=TONIGHT
    )

    assert pick.days_ago == 3
    assert pick.page == 90


def test_a_story_already_asked_about_on_that_evening_is_not_asked_twice():
    pick = choose_recall(
        [_story(7, 115, 1)],
        tonight=TONIGHT,
        already_asked={7: {"today", "recall_1"}},
    )

    assert pick is None


def test_being_asked_about_after_one_day_does_not_stop_the_three_day_recall():
    """They are two different questions about the same story, on purpose."""
    pick = choose_recall(
        [_story(7, 115, 3)],
        tonight=TONIGHT,
        already_asked={7: {"today", "recall_1"}},
    )

    assert pick.days_ago == 3


def test_an_unreadable_call_time_is_passed_over_rather_than_guessed_at():
    assert choose_recall(
        [{"run_id": 7, "page": 115, "call_at": "not a date"}], tonight=TONIGHT
    ) is None


def test_the_recall_days_can_be_changed():
    assert choose_recall(
        [_story(7, 115, 2)], tonight=TONIGHT, after_days=(2,)
    ).days_ago == 2


# ---------------------------------------------------------------------------
# One evening's verdict, out of its questions.
# ---------------------------------------------------------------------------


def test_every_question_understood_is_an_evening_understood():
    assert summarise([UNDERSTOOD, UNDERSTOOD]) == UNDERSTOOD


def test_one_question_missed_makes_the_evening_partly():
    assert summarise([UNDERSTOOD, NOT_UNDERSTOOD]) == PARTLY
    assert summarise([UNDERSTOOD, PARTLY]) == PARTLY


def test_every_question_missed_is_an_evening_not_understood():
    assert summarise([NOT_UNDERSTOOD, NOT_UNDERSTOOD]) == NOT_UNDERSTOOD


def test_an_unsure_question_is_passed_over_rather_than_counted():
    assert summarise([UNDERSTOOD, UNDERSTANDING_UNSURE]) == UNDERSTOOD
    assert summarise([NOT_UNDERSTOOD, UNDERSTANDING_UNSURE]) == NOT_UNDERSTOOD


def test_an_evening_with_nothing_judged_is_unsure():
    assert summarise([UNDERSTANDING_UNSURE, UNDERSTANDING_UNSURE]) == (
        UNDERSTANDING_UNSURE
    )
    assert summarise([]) == UNDERSTANDING_UNSURE


def test_an_evening_whose_questions_were_all_skipped_says_skipped():
    assert summarise([UNDERSTANDING_SKIPPED, UNDERSTANDING_SKIPPED]) == (
        UNDERSTANDING_SKIPPED
    )


# ---------------------------------------------------------------------------
# Two evenings in a row: the only thing that reaches her morning alerts.
# ---------------------------------------------------------------------------


def _answer(reading_id: int, mark: str, asked_on: str = ASKED_TODAY) -> dict:
    return {"reading_id": reading_id, "mark": mark, "asked_on": asked_on}


def test_one_bad_evening_is_not_a_run():
    """A tired child at eight in the evening is not a child who cannot follow."""
    rows = [
        _answer(1, UNDERSTOOD),
        _answer(1, UNDERSTOOD),
        _answer(2, NOT_UNDERSTOOD),
        _answer(2, NOT_UNDERSTOOD),
    ]

    assert evenings_not_understood(rows) == 1


def test_two_bad_evenings_in_a_row_are_a_run():
    rows = [
        _answer(1, NOT_UNDERSTOOD),
        _answer(2, NOT_UNDERSTOOD),
    ]

    assert evenings_not_understood(rows) == 2


def test_an_evening_that_went_well_breaks_the_run():
    rows = [
        _answer(1, NOT_UNDERSTOOD),
        _answer(2, UNDERSTOOD),
        _answer(3, NOT_UNDERSTOOD),
    ]

    assert evenings_not_understood(rows) == 1


def test_a_partly_understood_evening_breaks_the_run():
    """The alert is for a child the reading is not reaching *at all*."""
    rows = [_answer(1, NOT_UNDERSTOOD), _answer(2, PARTLY)]

    assert evenings_not_understood(rows) == 0


def test_an_unclear_evening_neither_breaks_the_run_nor_lengthens_it():
    """The unsure rule, carried into the alert: no evidence is no evidence."""
    rows = [
        _answer(1, NOT_UNDERSTOOD),
        _answer(2, UNDERSTANDING_UNSURE),
        _answer(3, NOT_UNDERSTOOD),
    ]

    assert evenings_not_understood(rows) == 2


def test_an_evening_whose_questions_were_skipped_for_time_counts_for_nothing():
    rows = [
        _answer(1, NOT_UNDERSTOOD),
        _answer(2, UNDERSTANDING_SKIPPED),
        _answer(3, NOT_UNDERSTOOD),
    ]

    assert evenings_not_understood(rows) == 2


def test_a_recall_question_says_nothing_about_tonight_s_reading():
    """It is about an older story, so it is left out of the run entirely."""
    rows = [
        _answer(1, UNDERSTOOD),
        _answer(2, NOT_UNDERSTOOD, asked_on="recall_1"),
        _answer(2, UNDERSTOOD),
    ]

    assert evenings_not_understood(rows) == 0


def test_no_questions_at_all_is_no_run():
    assert evenings_not_understood([]) == 0


# ---------------------------------------------------------------------------
# The small shapes the teacher's page is built out of.
# ---------------------------------------------------------------------------


def test_a_mark_carries_its_reason_to_the_screen():
    mark = QuestionMark(
        question=WHAT.question,
        expected_answer=WHAT.expected_answer,
        kind=KIND_WHAT,
        mark=PARTLY,
        reason="part of it came through",
    )

    payload = mark.to_dict()

    assert payload["label"] == "what happened"
    assert payload["mark"] == PARTLY
    assert payload["reason"] == "part of it came through"


def test_an_answer_mark_rounds_its_share_for_the_screen():
    assert AnswerMark(mark=PARTLY, reason="", share=1 / 3).to_dict()["share"] == 0.33
    assert AnswerMark(mark=PARTLY, reason="").to_dict()["share"] is None

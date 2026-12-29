"""Did the practice work, and when is the teacher alerted?

The alert rule is the whole of this feature's promise to the teacher: she is
told about a word only once the evening call has practised it on at least two
separate evenings and the child still cannot read it.  These tests pin that
rule, and the one it rests on - an *unsure* word is never read as still wrong.

Everything here runs with no API key: the pure rules take hand-made evenings,
and the store tests use an in-memory database.
"""

from __future__ import annotations

import pytest

from paathshaam.config import ScoringConfig
from paathshaam.followup import (
    WordHistory,
    alert_words,
    histories_from_rows,
    improved_words,
    practice_summary,
    record_practice_outcomes,
    record_practised_words,
)
from paathshaam.models import ReadingReport, WordResult, WordStatus
from paathshaam.store import (
    PRACTICE_SOURCE_AGENT,
    PRACTICE_WAITING,
    add_child,
    add_class,
    connect,
    create_run,
    practised_rows_for_child,
    save_score,
    set_consent,
    start_reading,
)


# ---------------------------------------------------------------------------
# The rule, on hand-made histories.
# ---------------------------------------------------------------------------


def history(word: str, evenings: int, *outcomes: str) -> WordHistory:
    return WordHistory(
        word=word, normalized=word, evenings=evenings, outcomes=list(outcomes)
    )


def test_a_word_still_wrong_after_two_evenings_of_practice_is_an_alert():
    words = [history("बाग", 2, "wrong", "wrong")]

    assert alert_words(words, after_evenings=2) == ["बाग"]


def test_one_evening_of_practice_is_not_enough_to_alert_the_teacher():
    """The call is still working on it; she is not interrupted yet."""
    words = [history("बाग", 1, "wrong")]

    assert alert_words(words, after_evenings=2) == []


def test_a_word_the_child_now_reads_is_not_an_alert_however_often_practised():
    words = [history("बाग", 4, "wrong", "wrong", "wrong", "correct")]

    assert alert_words(words, after_evenings=2) == []
    assert improved_words(words) == ["बाग"]


def test_an_unsure_reading_can_never_create_an_alert():
    """The fairness rule, carried into the alert: a bad phone line is not a
    child's mistake, so an unsure reading on its own is never evidence.
    """
    only_unsure = [history("चिड़िया", 2, "unsure", "unsure")]
    assert alert_words(only_unsure, after_evenings=2) == []

    # And it never undoes a word the child has been heard reading correctly.
    then_unsure = [history("चिड़िया", 2, "correct", "unsure")]
    assert alert_words(then_unsure, after_evenings=2) == []
    assert improved_words(then_unsure) == ["चिड़िया"]


def test_an_unsure_reading_does_not_wipe_out_an_earlier_wrong_one():
    """Deliberate, and the one place the rule is not simply "ignore unsure".

    Practised twice, read wrong the one time the app could judge it, and unclear
    since.  The alert fires, because the word has had its two evenings of help
    and nothing has yet shown it working; what the unsure reading does is not
    count, which is a different thing from undoing what came before it.  The
    cost of being wrong here is a teacher glancing at a word her pupil may
    already have learnt, not a child marked wrong on a bad line.
    """
    words = [history("चिड़िया", 2, "wrong", "unsure")]

    assert alert_words(words, after_evenings=2) == ["चिड़िया"]
    assert improved_words(words) == []


def test_unsure_is_passed_over_rather_than_treated_as_an_answer():
    """wrong, then unsure, then wrong again: still wrong, and still an alert."""
    words = [history("चिड़िया", 3, "wrong", "unsure", "wrong")]

    assert alert_words(words, after_evenings=2) == ["चिड़िया"]


def test_a_word_only_ever_judged_unsure_is_neither_improved_nor_an_alert():
    words = [history("चिड़िया", 3, "unsure", "unsure")]

    assert words[0].last_judged == ""
    assert alert_words(words, after_evenings=2) == []
    assert improved_words(words) == []


def test_a_word_still_waiting_for_a_reading_is_not_an_alert():
    """It has been practised but no later page has had it on it yet."""
    words = [history("बाग", 2)]

    assert alert_words(words, after_evenings=2) == []


def test_the_number_of_evenings_is_configurable():
    words = [history("बाग", 1, "wrong")]

    assert alert_words(words, after_evenings=1) == ["बाग"]
    assert alert_words(words, after_evenings=3) == []


def test_a_word_that_went_right_then_wrong_again_is_judged_on_the_latest():
    words = [history("बाग", 3, "correct", "wrong")]

    assert alert_words(words, after_evenings=2) == ["बाग"]
    assert improved_words(words) == []


def test_two_practices_of_one_word_on_one_evening_count_as_one_evening():
    """An evening is a reading, and the alert rule counts readings helped on."""
    rows = [
        {"word": "बाग", "normalized": "बाग", "run_id": 7, "outcome": "wrong"},
        {"word": "बाग", "normalized": "बाग", "run_id": 7, "outcome": "wrong"},
    ]

    [word] = histories_from_rows(rows)

    assert word.evenings == 1
    assert alert_words([word], after_evenings=2) == []


def test_histories_are_folded_per_word_and_kept_in_the_order_seen():
    rows = [
        {"word": "बाग", "normalized": "बाग", "run_id": 1, "outcome": "wrong"},
        {"word": "पेड़", "normalized": "पेड़", "run_id": 1, "outcome": "correct"},
        {"word": "बाग", "normalized": "बाग", "run_id": 2, "outcome": "wrong"},
    ]

    words = histories_from_rows(rows)

    assert [w.word for w in words] == ["बाग", "पेड़"]
    assert words[0].evenings == 2
    assert words[0].outcomes == ["wrong", "wrong"]


# ---------------------------------------------------------------------------
# Writing it down and judging it, through the store.
# ---------------------------------------------------------------------------


PASSAGE = "हमारे गाँव में एक छोटा बाग है। बाग में ऊँची पेड़ हैं।"


@pytest.fixture
def db():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def child_id(db) -> int:
    class_id = add_class(db, name="Class 3B", section="B", class_number=3)
    child = add_child(
        db, class_id=class_id, name="Aarav", parent_phone="+919990000001"
    )
    set_consent(db, child, consent=True, note="test")
    return child


def _class_of(db, child_id: int) -> int:
    return int(
        db.execute("SELECT class_id FROM children WHERE id = ?", (child_id,)).fetchone()[0]
    )


def _evening(db, child_id: int, *, page: int = 32) -> int:
    """One evening's reading row for this child."""
    run_id = create_run(
        db,
        class_id=_class_of(db, child_id),
        page=page,
        passage_text=PASSAGE,
        call_at="2026-12-27T19:00",
        # A run made straight in a test has no screen to press Confirm on.
        confirmed=True,
    )
    return start_reading(db, run_id=run_id, child_id=child_id)


def _report(**statuses: WordStatus) -> ReadingReport:
    """A scored page: every word correct unless named otherwise."""
    from paathshaam.normalize import normalize_word, split_words

    words = []
    for index, word in enumerate(split_words(PASSAGE)):
        normalized = normalize_word(word)
        words.append(
            WordResult(
                index=index,
                passage_word=word,
                normalized=normalized,
                status=statuses.get(normalized, WordStatus.CORRECT),
            )
        )
    return ReadingReport(language_code="hi-IN", words=words, wcpm=40.0)


def test_a_practised_word_starts_out_waiting_for_a_reading(db, child_id):
    reading_id = _evening(db, child_id)

    written = record_practised_words(
        db, reading_id, ["बाग", "ऊँची"], source=PRACTICE_SOURCE_AGENT
    )

    assert written == 2
    rows = practised_rows_for_child(db, child_id)
    assert [row["word"] for row in rows] == ["बाग", "ऊँची"]
    assert {row["outcome"] for row in rows} == {PRACTICE_WAITING}


def test_tonights_practice_is_not_judged_by_tonights_own_reading(db, child_id):
    """The practice happens after the page has been read, so it is about
    tomorrow's reading, not tonight's."""
    reading_id = _evening(db, child_id)
    record_practised_words(db, reading_id, ["बाग"], source=PRACTICE_SOURCE_AGENT)

    record_practice_outcomes(db, reading_id, _report())

    assert practised_rows_for_child(db, child_id)[0]["outcome"] == PRACTICE_WAITING


def test_the_next_reading_says_whether_the_practice_worked(db, child_id):
    first = _evening(db, child_id)
    record_practised_words(db, first, ["बाग"], source=PRACTICE_SOURCE_AGENT)
    second = _evening(db, child_id)

    lines = record_practice_outcomes(db, second, _report())

    [row] = practised_rows_for_child(db, child_id)
    assert row["outcome"] == "correct"
    assert row["outcome_reading_id"] == second
    assert "read it correctly" in lines[0]


def test_a_word_still_wrong_is_recorded_as_wrong(db, child_id):
    from paathshaam.normalize import normalize_word

    first = _evening(db, child_id)
    record_practised_words(db, first, ["ऊँची"], source=PRACTICE_SOURCE_AGENT)
    second = _evening(db, child_id)

    record_practice_outcomes(
        db, second, _report(**{normalize_word("ऊँची"): WordStatus.WRONG})
    )

    assert practised_rows_for_child(db, child_id)[0]["outcome"] == "wrong"


def test_a_word_left_out_of_the_next_reading_is_recorded_as_wrong(db, child_id):
    """A child who skips a word they were practised on has not learnt it."""
    from paathshaam.normalize import normalize_word

    first = _evening(db, child_id)
    record_practised_words(db, first, ["ऊँची"], source=PRACTICE_SOURCE_AGENT)
    second = _evening(db, child_id)

    record_practice_outcomes(
        db, second, _report(**{normalize_word("ऊँची"): WordStatus.SKIPPED})
    )

    assert practised_rows_for_child(db, child_id)[0]["outcome"] == "wrong"


def test_an_unsure_word_on_the_next_reading_is_recorded_as_unsure(db, child_id):
    from paathshaam.normalize import normalize_word

    first = _evening(db, child_id)
    record_practised_words(db, first, ["ऊँची"], source=PRACTICE_SOURCE_AGENT)
    second = _evening(db, child_id)

    lines = record_practice_outcomes(
        db, second, _report(**{normalize_word("ऊँची"): WordStatus.UNSURE})
    )

    assert practised_rows_for_child(db, child_id)[0]["outcome"] == "unsure"
    assert "does not count as still wrong" in lines[0]


def test_a_page_without_the_word_on_it_judges_nothing(db, child_id):
    """An absent word is not evidence either way, so the word keeps waiting."""
    first = _evening(db, child_id)
    record_practised_words(db, first, ["समुद्र"], source=PRACTICE_SOURCE_AGENT)
    second = _evening(db, child_id)

    lines = record_practice_outcomes(db, second, _report())

    assert lines == []
    assert practised_rows_for_child(db, child_id)[0]["outcome"] == PRACTICE_WAITING


def test_a_word_read_right_once_on_a_page_that_prints_it_twice_counts_as_read(
    db, child_id
):
    """"बाग" is on this page twice; getting it right once is reading it."""
    from paathshaam.normalize import normalize_word

    first = _evening(db, child_id)
    record_practised_words(db, first, ["बाग"], source=PRACTICE_SOURCE_AGENT)
    second = _evening(db, child_id)

    report = _report()
    # Mark the first "बाग" wrong, leave the second correct.
    for word in report.words:
        if word.normalized == normalize_word("बाग"):
            word.status = WordStatus.WRONG
            break

    record_practice_outcomes(db, second, report)

    assert practised_rows_for_child(db, child_id)[0]["outcome"] == "correct"


def test_rescoring_a_call_does_not_leave_two_copies_of_its_practice(db, child_id):
    reading_id = _evening(db, child_id)

    record_practised_words(db, reading_id, ["बाग"], source=PRACTICE_SOURCE_AGENT)
    record_practised_words(db, reading_id, ["बाग", "पेड़"], source=PRACTICE_SOURCE_AGENT)

    assert len(practised_rows_for_child(db, child_id)) == 2


# ---------------------------------------------------------------------------
# What the morning list is handed.
# ---------------------------------------------------------------------------


def test_the_morning_summary_shows_practised_improved_and_the_alert(db, child_id):
    """Two evenings of practice on two words; one improves, one does not."""
    from paathshaam.normalize import normalize_word

    config = ScoringConfig(practice_alert_evenings=2)
    still_wrong = {normalize_word("ऊँची"): WordStatus.WRONG}

    # Two nights ago: both words practised.
    night_one = _evening(db, child_id)
    record_practised_words(
        db, night_one, ["बाग", "ऊँची"], source=PRACTICE_SOURCE_AGENT
    )

    # Last night: "बाग" came right, "ऊँची" did not, so both are practised again.
    night_two = _evening(db, child_id)
    record_practice_outcomes(db, night_two, _report(**still_wrong))
    record_practised_words(
        db, night_two, ["बाग", "ऊँची"], source=PRACTICE_SOURCE_AGENT
    )

    # Tonight: "ऊँची" is wrong again, after two evenings of practice.
    tonight = _evening(db, child_id)
    report = _report(**still_wrong)
    save_score(db, tonight, report, source="simulated")
    record_practice_outcomes(db, tonight, report)
    record_practised_words(db, tonight, ["ऊँची"], source=PRACTICE_SOURCE_AGENT)

    summary = practice_summary(
        db, child_id=child_id, reading_id=tonight, config=config
    )

    assert summary.practised_last_night == ["ऊँची"]
    assert summary.source == PRACTICE_SOURCE_AGENT
    assert summary.improved == ["बाग"]
    assert summary.alerts == ["ऊँची"]


def test_a_child_who_was_never_practised_has_nothing_to_show(db, child_id):
    reading_id = _evening(db, child_id)

    summary = practice_summary(
        db, child_id=child_id, reading_id=reading_id, config=ScoringConfig()
    )

    assert summary.practised_last_night == []
    assert summary.improved == []
    assert summary.alerts == []
    assert summary.to_dict()["practice_history"] == []

"""The understand-and-remember step end to end, through the real store.

A real database, the real tables, the real report - and still no API key, no
recording and no phone line.  What is proved here is the part the pure tests
cannot: that a question is never written from unconfirmed text, that a mark is
filed against the right child and the right story, that the recall question
really does come back one evening and three evenings later, and that the
teacher's morning list shows "understood today" and "remembered yesterday" and
raises an alert only after two evenings in a row.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

import pytest

from paathshaam.comprehension import (
    RecallPick,
    recall_for_child,
    record_answers,
    understanding_summary,
)
from paathshaam.config import ScoringConfig
from paathshaam.questions import KIND_WHAT, KIND_WHY, PageQuestion
from paathshaam.report import morning_report
from paathshaam.store import (
    ASKED_TODAY,
    NOT_UNDERSTOOD,
    PARTLY,
    PassageNotConfirmed,
    UNDERSTANDING_SKIPPED,
    UNDERSTANDING_UNSURE,
    UNDERSTOOD,
    add_child,
    add_class,
    add_teacher,
    approve_run,
    confirm_passage,
    connect,
    create_run,
    question_results_for_child,
    question_rows,
    save_question_result,
    save_run_questions,
    save_score,
    set_consent,
    start_reading,
)

PASSAGE = (
    "हमारे गाँव में एक छोटा बाग है। उस बाग में आम और अमरूद के पेड़ हैं।\n"
    "एक दिन आरव ने बाग में एक चिड़िया देखी। चिड़िया का घोंसला ऊँची डाल पर था।\n"
    "आरव रोज़ उनके लिए पानी रखने लगा। धीरे-धीरे चिड़िया उससे डरना भूल गई।"
)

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

TONIGHT = datetime(2026, 12, 29, 19, 0)


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig()


@pytest.fixture
def db(tmp_path) -> sqlite3.Connection:
    connection = connect(tmp_path / "test.db")
    yield connection
    connection.close()


@pytest.fixture
def school(db) -> dict:
    """One teacher, one class, two children who may be called."""
    teacher_id = add_teacher(
        db, email="t@example.com", password_hash="x", name="Sunita"
    )
    class_id = add_class(
        db, name="Class 3B", class_number=3, section="B", teacher_id=teacher_id
    )
    children = {}
    for name in ("Aarav", "Diya"):
        child_id = add_child(
            db, class_id=class_id, name=name, parent_phone=f"+9199900000{len(children)}"
        )
        set_consent(db, child_id, consent=True, note="test")
        children[name] = child_id
    return {"teacher_id": teacher_id, "class_id": class_id, "children": children}


def _evening(
    db,
    school,
    *,
    page: int,
    passage: str,
    when: datetime,
    questions: list[PageQuestion] | None = None,
) -> int:
    """One confirmed evening with its questions, ready to be read."""
    run_id = create_run(
        db,
        class_id=school["class_id"],
        page=page,
        passage_text=passage,
        call_at=when.isoformat(timespec="minutes"),
        confirmed=True,
    )
    if questions:
        save_run_questions(db, run_id, questions)
    return run_id


def _read(db, run_id: int, child_id: int) -> int:
    """This child read that evening's page, and it was scored."""
    reading_id = start_reading(db, run_id=run_id, child_id=child_id)
    from paathshaam.models import ReadingReport

    save_score(db, reading_id, ReadingReport(language_code="hi-IN"), source="simulated")
    return reading_id


# ---------------------------------------------------------------------------
# The safety rule: no question is ever written from text nobody confirmed.
# ---------------------------------------------------------------------------


def test_an_unconfirmed_page_produces_no_questions(db, school):
    """The same rule approve_run keeps, kept in the same place and for the same
    reason: a question is read to a child and the child is marked on it."""
    run_id = create_run(
        db,
        class_id=school["class_id"],
        page=32,
        passage_text=PASSAGE,
        call_at=TONIGHT.isoformat(timespec="minutes"),
        # Not confirmed: nobody has read this page.
    )

    with pytest.raises(PassageNotConfirmed) as caught:
        save_run_questions(db, run_id, [WHAT, WHY])

    assert "has not been confirmed" in str(caught.value)
    assert question_rows(db, run_id) == []


def test_questions_can_be_written_the_moment_the_page_is_confirmed(db, school):
    run_id = create_run(
        db,
        class_id=school["class_id"],
        page=32,
        passage_text=PASSAGE,
        call_at=TONIGHT.isoformat(timespec="minutes"),
    )
    confirm_passage(db, run_id, passage_text=PASSAGE, teacher_id=school["teacher_id"])

    assert save_run_questions(db, run_id, [WHAT, WHY]) == 2
    rows = question_rows(db, run_id)
    assert [row["kind"] for row in rows] == [KIND_WHAT, KIND_WHY]
    assert [row["position"] for row in rows] == [0, 1]


def test_rewriting_the_questions_replaces_them_rather_than_doubling_them(db, school):
    """Correcting one on the confirm screen must not leave two evenings' worth."""
    run_id = _evening(db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT, WHY])

    hers = PageQuestion(
        kind=KIND_WHAT,
        question="आरव ने क्या देखा?",
        expected_answer="एक चिड़िया",
        key_points=["चिड़िया"],
        edited=True,
    )
    save_run_questions(db, run_id, [hers, WHY], source="teacher")

    rows = question_rows(db, run_id)
    assert len(rows) == 2
    assert rows[0]["question"] == "आरव ने क्या देखा?"
    assert rows[0]["source"] == "teacher"
    assert bool(rows[0]["edited"]) is True


def test_a_question_with_no_answer_is_not_stored_at_all(db, school):
    """A question nobody can mark is a question nobody asks."""
    run_id = _evening(db, school, page=32, passage=PASSAGE, when=TONIGHT)
    empty = PageQuestion(kind=KIND_WHY, question="क्यों?", expected_answer="")

    assert save_run_questions(db, run_id, [WHAT, empty]) == 1


# ---------------------------------------------------------------------------
# Marking a call's answers, from its own transcript.
# ---------------------------------------------------------------------------


def _transcript(*pairs: tuple[str, str]) -> list[dict]:
    return [{"role": role, "content": text} for role, text in pairs]


def test_a_call_s_answers_are_marked_and_stored(db, school, config):
    run_id = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT, WHY]
    )
    reading_id = _read(db, run_id, school["children"]["Aarav"])

    notes = record_answers(
        db,
        reading_id=reading_id,
        run_id=run_id,
        config=config,
        transcript=_transcript(
            ("assistant", "अब बताओ, आरव ने बाग में क्या देखा?"),
            ("user", "आरव ने बाग में चिड़िया देखी"),
            ("assistant", "और चिड़िया आरव से डरना क्यों भूल गई?"),
            ("user", "पता नहीं"),
        ),
        call_seconds=200.0,
    )

    summary = understanding_summary(
        db, child_id=school["children"]["Aarav"], reading_id=reading_id, config=config
    )
    assert [q.mark for q in summary.today] == [UNDERSTOOD, NOT_UNDERSTOOD]
    assert summary.understood_today == PARTLY
    assert len(notes) == 2
    assert summary.today[1].reason == "the child said they did not know"


def test_nothing_the_child_said_is_ever_written_down(db, school, config):
    """Only the mark and the one-line reason reach the database."""
    run_id = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT]
    )
    reading_id = _read(db, run_id, school["children"]["Aarav"])
    said = "मेरी दादी ने मुझे यह कहानी सुनाई थी कल रात को"

    record_answers(
        db,
        reading_id=reading_id,
        run_id=run_id,
        config=config,
        transcript=_transcript(
            ("assistant", "आरव ने बाग में क्या देखा?"), ("user", said)
        ),
        call_seconds=200.0,
    )

    every_value = " ".join(
        str(value)
        for row in db.execute("SELECT * FROM question_results").fetchall()
        for value in tuple(row)
    )
    assert "दादी" not in every_value
    assert said not in every_value


def test_a_call_with_no_transcript_leaves_every_question_unsure(db, school, config):
    """A transcript that could not be fetched costs the child nothing."""
    run_id = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT, WHY]
    )
    reading_id = _read(db, run_id, school["children"]["Diya"])

    record_answers(
        db,
        reading_id=reading_id,
        run_id=run_id,
        config=config,
        transcript=None,
        call_seconds=200.0,
    )

    summary = understanding_summary(
        db, child_id=school["children"]["Diya"], reading_id=reading_id, config=config
    )
    assert [q.mark for q in summary.today] == [
        UNDERSTANDING_UNSURE,
        UNDERSTANDING_UNSURE,
    ]
    assert summary.understood_today == UNDERSTANDING_UNSURE


def test_the_agent_s_own_mark_is_the_fallback_when_there_is_no_transcript(
    db, school, config
):
    run_id = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT, WHY]
    )
    reading_id = _read(db, run_id, school["children"]["Diya"])

    record_answers(
        db,
        reading_id=reading_id,
        run_id=run_id,
        config=config,
        transcript=None,
        agent_variables={
            "question_1_result": "understood",
            "question_2_result": "partly",
        },
        call_seconds=200.0,
    )

    summary = understanding_summary(
        db, child_id=school["children"]["Diya"], reading_id=reading_id, config=config
    )
    assert [q.mark for q in summary.today] == [UNDERSTOOD, PARTLY]
    assert all(q.source == "agent" for q in summary.today)
    assert "mid-conversation" in summary.today[0].reason


def test_a_call_that_ran_out_of_time_says_so_rather_than_marking_the_child(
    db, school, config
):
    """The one thing worse than not asking is asking and hanging up mid-answer."""
    run_id = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT, WHY]
    )
    reading_id = _read(db, run_id, school["children"]["Aarav"])

    notes = record_answers(
        db,
        reading_id=reading_id,
        run_id=run_id,
        config=config,
        transcript=None,
        # 390 of the 420 seconds gone by the time the practice finished.
        call_seconds=390.0,
    )

    summary = understanding_summary(
        db, child_id=school["children"]["Aarav"], reading_id=reading_id, config=config
    )
    assert [q.mark for q in summary.today] == [
        UNDERSTANDING_SKIPPED,
        UNDERSTANDING_SKIPPED,
    ]
    assert summary.skipped_reason == "skipped, out of time"
    assert notes == ["the questions were skipped, out of time"]


def test_an_evening_with_no_questions_marks_nothing(db, school, config):
    run_id = _evening(db, school, page=32, passage=PASSAGE, when=TONIGHT)
    reading_id = _read(db, run_id, school["children"]["Aarav"])

    assert record_answers(
        db, reading_id=reading_id, run_id=run_id, config=config, call_seconds=200.0
    ) == []


# ---------------------------------------------------------------------------
# The recall: one evening later, and three.
# ---------------------------------------------------------------------------


def test_last_nights_story_is_asked_about_on_tonights_call(db, school, config):
    aarav = school["children"]["Aarav"]
    yesterday = _evening(
        db,
        school,
        page=115,
        passage=PASSAGE,
        when=TONIGHT - timedelta(days=1),
        questions=[WHAT, WHY],
    )
    _read(db, yesterday, aarav)
    tonight = _evening(db, school, page=32, passage=PASSAGE, when=TONIGHT)

    found = recall_for_child(db, child_id=aarav, run_id=tonight, config=config)

    assert found is not None
    pick, question = found
    assert pick == RecallPick(run_id=yesterday, page=115, days_ago=1)
    # The "what happened" question is the one asked again, never the "why".
    assert question.kind == KIND_WHAT


def test_a_child_who_did_not_read_yesterday_is_asked_nothing(db, school, config):
    """A child who was not reached never heard the story."""
    diya = school["children"]["Diya"]
    yesterday = _evening(
        db,
        school,
        page=115,
        passage=PASSAGE,
        when=TONIGHT - timedelta(days=1),
        questions=[WHAT, WHY],
    )
    # Aarav read it; Diya's phone was not answered.
    _read(db, yesterday, school["children"]["Aarav"])
    start_reading(db, run_id=yesterday, child_id=diya)
    tonight = _evening(db, school, page=32, passage=PASSAGE, when=TONIGHT)

    assert recall_for_child(db, child_id=diya, run_id=tonight, config=config) is None


def test_a_story_with_no_questions_of_its_own_cannot_be_recalled(db, school, config):
    aarav = school["children"]["Aarav"]
    yesterday = _evening(
        db, school, page=115, passage=PASSAGE, when=TONIGHT - timedelta(days=1)
    )
    _read(db, yesterday, aarav)
    tonight = _evening(db, school, page=32, passage=PASSAGE, when=TONIGHT)

    assert recall_for_child(db, child_id=aarav, run_id=tonight, config=config) is None


def test_the_recall_mark_lands_on_remembered_after_one_day(db, school, config):
    aarav = school["children"]["Aarav"]
    yesterday = _evening(
        db,
        school,
        page=115,
        passage=PASSAGE,
        when=TONIGHT - timedelta(days=1),
        questions=[WHAT, WHY],
    )
    _read(db, yesterday, aarav)
    tonight = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT, WHY]
    )
    reading_id = _read(db, tonight, aarav)

    recall = recall_for_child(db, child_id=aarav, run_id=tonight, config=config)
    record_answers(
        db,
        reading_id=reading_id,
        run_id=tonight,
        config=config,
        recall=recall,
        transcript=_transcript(
            ("assistant", "कल की कहानी याद है? आरव ने बाग में क्या देखा?"),
            ("user", "आरव ने बाग में चिड़िया देखी थी"),
        ),
        call_seconds=200.0,
    )

    summary = understanding_summary(
        db, child_id=aarav, reading_id=reading_id, config=config
    )
    assert summary.remembered_after_1 == UNDERSTOOD
    assert summary.remembered_after_3 == ""
    assert summary.remembered[1].story_page == 115


def test_a_story_is_asked_about_again_three_evenings_later(db, school, config):
    """And being asked once does not use the three-day recall up."""
    aarav = school["children"]["Aarav"]
    story = _evening(
        db,
        school,
        page=115,
        passage=PASSAGE,
        when=TONIGHT - timedelta(days=3),
        questions=[WHAT, WHY],
    )
    story_reading = _read(db, story, aarav)
    # Asked about it the evening after, as the schedule says.
    save_question_result(
        db,
        reading_id=story_reading,
        question_id=int(question_rows(db, story)[0]["id"]),
        mark=UNDERSTOOD,
        asked_on="recall_1",
    )
    tonight = _evening(db, school, page=32, passage=PASSAGE, when=TONIGHT)

    found = recall_for_child(db, child_id=aarav, run_id=tonight, config=config)

    assert found is not None
    assert found[0].days_ago == 3


# ---------------------------------------------------------------------------
# The morning list.
# ---------------------------------------------------------------------------


def test_the_morning_list_shows_understood_today_and_remembered_yesterday(
    db, school, config
):
    aarav = school["children"]["Aarav"]
    yesterday = _evening(
        db,
        school,
        page=115,
        passage=PASSAGE,
        when=TONIGHT - timedelta(days=1),
        questions=[WHAT, WHY],
    )
    _read(db, yesterday, aarav)
    tonight = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT, WHY]
    )
    reading_id = _read(db, tonight, aarav)
    save_question_result(
        db,
        reading_id=reading_id,
        question_id=int(question_rows(db, tonight)[0]["id"]),
        mark=UNDERSTOOD,
        reason="the answer carried what the page says",
    )
    save_question_result(
        db,
        reading_id=reading_id,
        question_id=int(question_rows(db, yesterday)[0]["id"]),
        mark=PARTLY,
        reason="part of it came through",
        asked_on="recall_1",
    )

    report = morning_report(db, tonight, config)
    row = next(r for r in report["rows"] if r["child_id"] == aarav)

    assert row["understood_today"] == UNDERSTOOD
    assert row["remembered_after_1_day"] == PARTLY
    assert row["remembered_after_3_days"] == ""
    assert row["understanding_questions"][0]["label"] == "what happened"
    assert row["understanding_questions"][0]["reason"]


def test_two_evenings_of_not_understanding_reach_the_morning_alerts(db, school, config):
    """And one evening does not: the call is given its chances first."""
    aarav = school["children"]["Aarav"]
    evenings = []
    for nights_ago in (1, 0):
        run_id = _evening(
            db,
            school,
            page=40 + nights_ago,
            passage=PASSAGE,
            when=TONIGHT - timedelta(days=nights_ago),
            questions=[WHAT, WHY],
        )
        reading_id = _read(db, run_id, aarav)
        evenings.append((run_id, reading_id))

    first_run, first_reading = evenings[0]
    save_question_result(
        db,
        reading_id=first_reading,
        question_id=int(question_rows(db, first_run)[0]["id"]),
        mark=NOT_UNDERSTOOD,
        reason="the answer did not carry what the page says",
    )

    # One evening only: not an alert yet.
    report = morning_report(db, first_run, config)
    assert report["understanding_alerts"] == []

    last_run, last_reading = evenings[1]
    save_question_result(
        db,
        reading_id=last_reading,
        question_id=int(question_rows(db, last_run)[0]["id"]),
        mark=NOT_UNDERSTOOD,
        reason="the answer did not carry what the page says",
    )

    report = morning_report(db, last_run, config)

    assert len(report["understanding_alerts"]) == 1
    alert = report["understanding_alerts"][0]
    assert alert["child_id"] == aarav
    assert alert["evenings"] == 2
    assert alert["questions"][0]["reason"]
    assert report["understanding_alert_evenings"] == 2


def test_an_unclear_evening_in_the_middle_does_not_rescue_a_child_from_the_alert(
    db, school, config
):
    """Nor does it put one there: it is simply not evidence either way."""
    aarav = school["children"]["Aarav"]
    marks = [NOT_UNDERSTOOD, UNDERSTANDING_UNSURE, NOT_UNDERSTOOD]
    last_run = None
    for index, mark in enumerate(marks):
        run_id = _evening(
            db,
            school,
            page=50 + index,
            passage=PASSAGE,
            when=TONIGHT - timedelta(days=len(marks) - index),
            questions=[WHAT],
        )
        reading_id = _read(db, run_id, aarav)
        save_question_result(
            db,
            reading_id=reading_id,
            question_id=int(question_rows(db, run_id)[0]["id"]),
            mark=mark,
        )
        last_run = run_id

    report = morning_report(db, last_run, config)

    assert report["understanding_alerts"][0]["evenings"] == 2


def test_a_child_with_no_questions_asked_claims_no_verdict_at_all(db, school, config):
    """An evening with nothing asked says nothing, rather than "unsure".

    "Unsure" is a real answer - the app heard something and would not judge it -
    so an evening with no questions on it must not borrow the word.
    """
    tonight = _evening(db, school, page=32, passage=PASSAGE, when=TONIGHT)
    reading_id = _read(db, tonight, school["children"]["Diya"])

    report = morning_report(db, tonight, config)
    row = next(r for r in report["rows"] if r["reading_id"] == reading_id)

    assert row["understood_today"] == ""
    assert row["understanding_questions"] == []
    assert row["questions_skipped"] == ""
    assert report["understanding_alerts"] == []


def test_the_two_recalls_come_off_the_childs_history_not_one_call(db, school, config):
    """Only one recall question is ever asked per call, so they are two evenings.

    A story asked about a day later and again three evenings later was asked on
    two different calls, and the teacher wants to see both on the child's page.
    """
    aarav = school["children"]["Aarav"]
    story = _evening(
        db,
        school,
        page=115,
        passage=PASSAGE,
        when=TONIGHT - timedelta(days=3),
        questions=[WHAT, WHY],
    )
    story_reading = _read(db, story, aarav)
    question_id = int(question_rows(db, story)[0]["id"])

    # The evening after the story: asked once, and remembered.
    day_after = _evening(
        db, school, page=33, passage=PASSAGE, when=TONIGHT - timedelta(days=2)
    )
    day_after_reading = _read(db, day_after, aarav)
    save_question_result(
        db,
        reading_id=day_after_reading,
        question_id=question_id,
        mark=UNDERSTOOD,
        asked_on="recall_1",
    )

    # Tonight, three evenings on: some of it has faded.
    tonight = _evening(
        db, school, page=34, passage=PASSAGE, when=TONIGHT, questions=[WHAT]
    )
    reading_id = _read(db, tonight, aarav)
    save_question_result(
        db,
        reading_id=reading_id,
        question_id=question_id,
        mark=PARTLY,
        asked_on="recall_3",
    )

    summary = understanding_summary(
        db, child_id=aarav, reading_id=reading_id, config=config
    )

    assert summary.remembered_after_1 == UNDERSTOOD
    assert summary.remembered_after_3 == PARTLY
    assert summary.remembered[1].story_page == 115
    assert summary.remembered[3].story_page == 115


# ---------------------------------------------------------------------------
# The marks are filed against the right child and the right story.
# ---------------------------------------------------------------------------


def test_a_mark_is_filed_under_the_child_who_was_on_that_call(db, school, config):
    tonight = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT]
    )
    aarav_reading = _read(db, tonight, school["children"]["Aarav"])
    _read(db, tonight, school["children"]["Diya"])

    save_question_result(
        db,
        reading_id=aarav_reading,
        question_id=int(question_rows(db, tonight)[0]["id"]),
        mark=UNDERSTOOD,
    )

    assert len(question_results_for_child(db, school["children"]["Aarav"])) == 1
    assert question_results_for_child(db, school["children"]["Diya"]) == []


def test_rescoring_a_call_replaces_its_mark_rather_than_adding_one(db, school, config):
    tonight = _evening(
        db, school, page=32, passage=PASSAGE, when=TONIGHT, questions=[WHAT]
    )
    reading_id = _read(db, tonight, school["children"]["Aarav"])
    question_id = int(question_rows(db, tonight)[0]["id"])

    save_question_result(db, reading_id=reading_id, question_id=question_id, mark=PARTLY)
    save_question_result(
        db, reading_id=reading_id, question_id=question_id, mark=UNDERSTOOD
    )

    rows = question_results_for_child(db, school["children"]["Aarav"])
    assert len(rows) == 1
    assert rows[0]["mark"] == UNDERSTOOD

"""The morning list: needs-help first, and never a child punished for a bad line.

No API key: the reports are saved straight into the store, the way a scored call
would save them.
"""

from __future__ import annotations

import pytest

from paathshaam.config import ScoringConfig
from paathshaam.models import ReadingReport, WordResult, WordStatus
from paathshaam.report import (
    LISTEN_AGAIN,
    NEEDS_HELP,
    COULD_NOT_SCORE,
    NOT_REACHED,
    ON_TRACK,
    WAITING,
    build_rows,
    child_detail,
    headline,
    morning_report,
    practice_words,
)
from paathshaam.store import (
    add_child,
    add_class,
    connect,
    create_run,
    save_not_reached,
    save_score,
    start_reading,
    word_rows,
)

PASSAGE = "हमारे गाँव में एक छोटा बाग है उस बाग में आम के पेड़ हैं"


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig()


@pytest.fixture
def db():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def run_id(db) -> int:
    class_id = add_class(db, name="Class 3B", class_number=3, section="B")
    return create_run(
        db,
        class_id=class_id,
        page=32,
        passage_text=PASSAGE,
        call_at="2026-12-26T19:00",
        # A run made straight in a test has no screen to press Confirm on.
        confirmed=True,
    )


def _child(db, run_id, name: str) -> tuple[int, int]:
    """One consented child with a waiting reading. Returns (child id, reading id)."""
    class_id = db.execute(
        "SELECT class_id FROM runs WHERE id = ?", (run_id,)
    ).fetchone()[0]
    child_id = add_child(
        db,
        class_id=class_id,
        name=name,
        parent_phone=f"+91900000{abs(hash(name)) % 10000:04d}",
        consent=True,
    )
    reading_id = start_reading(db, run_id=run_id, child_id=child_id)
    return child_id, reading_id


def _report(
    *,
    correct: int,
    wrong: int = 0,
    skipped: int = 0,
    unsure: int = 0,
    wcpm: float | None,
    needs_help: bool = False,
    reasons: list[str] | None = None,
) -> ReadingReport:
    """A scored reading with the given shape, words in a fixed order."""
    words: list[WordResult] = []
    index = 0
    for status, count in (
        (WordStatus.CORRECT, correct),
        (WordStatus.WRONG, wrong),
        (WordStatus.SKIPPED, skipped),
        (WordStatus.UNSURE, unsure),
    ):
        for _ in range(count):
            words.append(
                WordResult(
                    index=index,
                    passage_word=f"word{index}",
                    normalized=f"word{index}",
                    status=status,
                )
            )
            index += 1
    report = ReadingReport(language_code="hi-IN", words=words, wcpm=wcpm)
    report.needs_help = needs_help
    report.needs_help_reasons = reasons or []
    return report


def test_the_slowest_child_who_needs_help_is_at_the_top(db, run_id, config):
    """The whole point of the ordering: who to sit with first."""
    _, fine = _child(db, run_id, "Diya")
    _, slow = _child(db, run_id, "Aarav")
    _, slower = _child(db, run_id, "Kabir")

    save_score(db, fine, _report(correct=20, wcpm=72.0))
    save_score(
        db, slow, _report(correct=16, wrong=4, wcpm=38.0, needs_help=True,
                          reasons=["38 words correct per minute"])
    )
    save_score(
        db, slower, _report(correct=14, wrong=6, wcpm=22.0, needs_help=True,
                            reasons=["22 words correct per minute"])
    )

    rows = build_rows(db, run_id, config)

    assert [row.name for row in rows] == ["Kabir", "Aarav", "Diya"]
    assert rows[0].wcpm == 22.0
    assert rows[0].status == NEEDS_HELP
    assert rows[-1].status == ON_TRACK


def test_the_six_statuses_sort_in_the_order_she_reads_them(db, run_id, config):
    _, needs = _child(db, run_id, "Aarav")
    _, listen = _child(db, run_id, "Bela")
    _, lost = _child(db, run_id, "Farida")
    _, quiet = _child(db, run_id, "Chetan")
    _, track = _child(db, run_id, "Diya")
    _waiting_child, _waiting = _child(db, run_id, "Esha")

    save_score(db, needs, _report(correct=10, wrong=6, wcpm=30.0, needs_help=True))
    # Over a third of the page unsure: not a verdict, whatever the speed says.
    save_score(db, listen, _report(correct=8, unsure=12, wcpm=70.0))
    save_not_reached(
        db, lost, reason="could not download the recording", call_status="connected"
    )
    save_not_reached(db, quiet, reason="nobody answered", call_status="no_answer")
    save_score(db, track, _report(correct=20, wcpm=80.0))

    rows = build_rows(db, run_id, config)

    assert [row.status for row in rows] == [
        NEEDS_HELP,
        LISTEN_AGAIN,
        COULD_NOT_SCORE,
        NOT_REACHED,
        ON_TRACK,
        WAITING,
    ]
    assert rows[-1].name == "Esha"


# ---------------------------------------------------------------------------
# A child who read is never told to have not picked up.
#
# The first real reading call: the child read the whole page, and Sarvam then
# answered the recording download with 404.  Her list said "didn't pick up",
# which would have sent her after a family who did everything asked of them.
# ---------------------------------------------------------------------------


def test_a_connected_call_that_could_not_be_scored_does_not_say_didnt_pick_up(
    db, run_id, config
):
    _, reading = _child(db, run_id, "Aarav")
    save_not_reached(
        db,
        reading,
        reason=(
            "the call connected but could not be scored: could not download "
            "the recording for interaction 20261229/84a3742c"
        ),
        call_status="connected",
    )

    row = build_rows(db, run_id, config)[0]

    assert row.status == COULD_NOT_SCORE
    assert row.status != NOT_REACHED
    assert "pick up" not in row.status
    # The honest reason still travels with it.
    assert "could not download" in row.note


def test_a_call_nobody_answered_still_says_didnt_pick_up(db, run_id, config):
    """The other half: a real no-answer must not be dressed up as our fault."""
    _, reading = _child(db, run_id, "Aarav")
    save_not_reached(db, reading, reason="nobody answered", call_status="no_answer")

    assert build_rows(db, run_id, config)[0].status == NOT_REACHED


def test_a_not_reached_call_with_no_call_status_says_didnt_pick_up(
    db, run_id, config
):
    """An outcome that never said whether it connected is not claimed as read."""
    _, reading = _child(db, run_id, "Aarav")
    save_not_reached(db, reading, reason="the call could not be placed")

    assert build_rows(db, run_id, config)[0].status == NOT_REACHED


def test_a_page_the_app_would_not_judge_is_listen_again_not_a_score(db, run_id, config):
    """A bad line must not read as a good reading."""
    _, reading = _child(db, run_id, "Aarav")
    save_score(db, reading, _report(correct=5, unsure=15, wcpm=90.0))

    row = build_rows(db, run_id, config)[0]

    assert row.status == LISTEN_AGAIN
    assert row.unsure_share > 0.35


def test_the_words_to_practise_are_the_wrong_and_skipped_ones_only(db, run_id):
    """An unsure word was never a mistake, so it is never practice."""
    _, reading = _child(db, run_id, "Aarav")
    report = ReadingReport(
        language_code="hi-IN",
        words=[
            WordResult(0, "बाग", "बाग", WordStatus.WRONG),
            WordResult(1, "गाँव", "गाँव", WordStatus.CORRECT),
            WordResult(2, "पेड़", "पेड़", WordStatus.SKIPPED),
            WordResult(3, "चिड़िया", "चिड़िया", WordStatus.UNSURE),
            WordResult(4, "बाग", "बाग", WordStatus.WRONG),
        ],
        wcpm=40.0,
    )
    save_score(db, reading, report)

    words = practice_words(word_rows(db, reading))

    # "बाग" was missed twice, so it comes first; the unsure word is absent.
    assert words == ["बाग", "पेड़"]
    assert "चिड़िया" not in words
    assert "गाँव" not in words


def test_a_child_still_being_called_is_waiting_not_missing(db, run_id, config):
    _child(db, run_id, "Aarav")

    rows = build_rows(db, run_id, config)

    assert rows[0].status == WAITING
    assert rows[0].wcpm is None


def test_the_headline_names_who_to_sit_with(db, run_id, config):
    _, needs = _child(db, run_id, "Aarav")
    _, track = _child(db, run_id, "Diya")
    save_score(db, needs, _report(correct=10, wrong=8, wcpm=30.0, needs_help=True))
    save_score(db, track, _report(correct=20, wcpm=75.0))

    rows = build_rows(db, run_id, config)

    assert headline(rows, "Class 3B") == "1 need help today: Aarav."


def test_a_class_that_is_all_fine_says_so(db, run_id, config):
    _, track = _child(db, run_id, "Diya")
    save_score(db, track, _report(correct=20, wcpm=75.0))

    rows = build_rows(db, run_id, config)

    assert "on track" in headline(rows, "Class 3B")


def test_the_morning_report_counts_each_status(db, run_id, config):
    _, needs = _child(db, run_id, "Aarav")
    _, quiet = _child(db, run_id, "Meera")
    save_score(db, needs, _report(correct=10, wrong=8, wcpm=30.0, needs_help=True))
    save_not_reached(db, quiet, reason="nobody answered")

    payload = morning_report(db, run_id, config)

    assert payload["counts"][NEEDS_HELP] == 1
    assert payload["counts"][NOT_REACHED] == 1
    assert payload["rows"][0]["name"] == "Aarav"


def test_a_child_without_consent_is_listed_as_not_called_not_as_a_score(db, run_id, config):
    class_id = db.execute(
        "SELECT class_id FROM runs WHERE id = ?", (run_id,)
    ).fetchone()[0]
    add_child(db, class_id=class_id, name="Meera", parent_phone="+919000009999")
    _, reading = _child(db, run_id, "Aarav")
    save_score(db, reading, _report(correct=20, wcpm=70.0))

    payload = morning_report(db, run_id, config)

    assert [row["name"] for row in payload["rows"]] == ["Aarav"]
    assert [c["name"] for c in payload["not_called"]] == ["Meera"]


def test_one_childs_page_comes_back_word_by_word(db, run_id, config):
    child_id, reading = _child(db, run_id, "Aarav")
    report = ReadingReport(
        language_code="hi-IN",
        words=[
            WordResult(0, "हमारे", "हमारे", WordStatus.CORRECT),
            WordResult(1, "गाँव", "गाँव", WordStatus.WRONG, heard="गाव"),
            WordResult(2, "में", "में", WordStatus.SKIPPED),
        ],
        wcpm=42.0,
    )
    save_score(db, reading, report)

    detail = child_detail(db, run_id, child_id, config)

    assert [w["word"] for w in detail["words"]] == ["हमारे", "गाँव", "में"]
    assert [w["status"] for w in detail["words"]] == ["correct", "wrong", "skipped"]
    assert detail["words"][1]["heard"] == "गाव"
    assert detail["wcpm"] == 42.0


def test_the_morning_list_shows_what_the_call_practised_and_the_alert(
    db, run_id, config
):
    """The three practice lines, end to end through the real report builder.

    Two evenings of practice on two words: one the child now reads, one they
    still do not.  Only the second reaches her as an alert, and it names the
    exact word.
    """
    from paathshaam.followup import record_practice_outcomes, record_practised_words
    from paathshaam.store import PRACTICE_SOURCE_AGENT, get_run

    child_id, reading_id = _child(db, run_id, "Aarav")
    run = get_run(db, run_id)

    # Two earlier evenings on the same page, both practising the same two words.
    for _ in range(2):
        earlier_run = create_run(
            db,
            class_id=run.class_id,
            page=32,
            passage_text=PASSAGE,
            call_at="2026-12-24T19:00",
            # A run made straight in a test has no screen to press Confirm on.
            confirmed=True,
        )
        earlier = start_reading(db, run_id=earlier_run, child_id=child_id)
        record_practised_words(
            db, earlier, ["baag", "unchi"], source=PRACTICE_SOURCE_AGENT
        )

    # Tonight: word1 is read correctly, word2 is still wrong.
    report = _report(correct=10, wrong=2, wcpm=38.0, needs_help=True)
    report.words[10].passage_word = "baag"
    report.words[10].normalized = "baag"
    report.words[10].status = WordStatus.CORRECT
    report.words[11].passage_word = "unchi"
    report.words[11].normalized = "unchi"
    report.words[11].status = WordStatus.WRONG
    save_score(db, reading_id, report, source="simulated")
    record_practice_outcomes(db, reading_id, report)
    record_practised_words(db, reading_id, ["unchi"], source=PRACTICE_SOURCE_AGENT)

    whole = morning_report(db, run_id, config)
    [row] = whole["rows"]

    assert row["practised_words"] == ["unchi"]
    assert row["improved_words"] == ["baag"]
    assert row["alert_words"] == ["unchi"]
    assert whole["alerts"] == [
        {"child_id": child_id, "name": "Aarav", "words": ["unchi"]}
    ]
    assert whole["practice_alert_evenings"] == config.practice_alert_evenings

    # And the same three lists are on the child's own page.
    detail = child_detail(db, run_id, child_id, config)
    assert detail["alert_words"] == ["unchi"]
    assert detail["improved_words"] == ["baag"]


def test_a_class_nobody_has_been_practised_in_reports_no_alerts(db, run_id, config):
    child_id, reading_id = _child(db, run_id, "Diya")
    save_score(db, reading_id, _report(correct=20, wcpm=70.0), source="simulated")

    whole = morning_report(db, run_id, config)

    assert whole["alerts"] == []
    assert whole["rows"][0]["practised_words"] == []
    assert whole["rows"][0]["alert_words"] == []


def test_a_word_to_practise_is_shown_as_printed_without_its_full_stop():
    """The aligner's normalised form is the wrong thing to show a teacher."""
    from paathshaam.report import printed_word

    # The danda comes off; the nukta and the hyphen stay, because that is how
    # the word is printed on the page the child read.
    assert printed_word("हैं।") == "हैं"
    assert printed_word("चिड़िया,") == "चिड़िया"
    assert printed_word("सुबह-सुबह") == "सुबह-सुबह"
    assert printed_word("“बाग”") == "बाग"
    # A word that is nothing but punctuation is left alone rather than emptied.
    assert printed_word("।") == "।"


# ---------------------------------------------------------------------------
# A reading scored from the transcript says so on her page.
# ---------------------------------------------------------------------------


def test_a_transcript_scored_reading_is_labelled_lower_confidence(
    db, run_id, config
):
    from paathshaam.transcript_reading import (
        TRANSCRIPT_CONFIDENCE_NOTE,
        TRANSCRIPT_SOURCE,
    )

    _, reading = _child(db, run_id, "Aarav")
    save_score(db, reading, _report(correct=20, wcpm=70.0), source=TRANSCRIPT_SOURCE)

    row = build_rows(db, run_id, config)[0]

    assert row.source == TRANSCRIPT_SOURCE
    assert row.confidence == TRANSCRIPT_CONFIDENCE_NOTE
    assert row.to_dict()["confidence"] == TRANSCRIPT_CONFIDENCE_NOTE


def test_a_recording_scored_reading_carries_no_such_warning(db, run_id, config):
    _, reading = _child(db, run_id, "Aarav")
    save_score(db, reading, _report(correct=20, wcpm=70.0), source="recording")

    row = build_rows(db, run_id, config)[0]

    assert row.confidence == ""

"""Demo mode: the whole flow with no phone, no key, and nothing pretending.

The two things a demo has to be: it must go through the same consent gate and
the same approval gate as a real run, and it must never produce a row that looks
like a real call.
"""

from __future__ import annotations

import pytest

from paathshaam.calls import schedule_tonight
from paathshaam.config import ScoringConfig
from paathshaam.demo import (
    DemoScheduler,
    recording_for,
    reader_for,
    simulate_reading,
)
from paathshaam.report import NEEDS_HELP, NOT_REACHED, ON_TRACK, build_rows
from paathshaam.store import (
    add_child,
    add_class,
    connect,
    create_run,
    get_run,
)

PASSAGE = (
    "हमारे गाँव में एक छोटा बाग है। उस बाग में आम और अमरूद के पेड़ हैं। "
    "सुबह-सुबह बच्चे वहाँ खेलने जाते हैं। एक दिन आरव ने बाग में एक चिड़िया देखी।"
)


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
def seeded(db) -> tuple[int, int]:
    """Class 3B with three consented children and one without. Returns ids."""
    class_id = add_class(
        db,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_name="Sunita madam",
        school_name="Zilla Parishad School",
    )
    for index, (name, consent) in enumerate(
        [("Aarav", True), ("Diya", True), ("Meera", True), ("Kabir", False)], start=1
    ):
        add_child(
            db,
            class_id=class_id,
            name=name,
            parent_phone=f"+91999000000{index}",
            consent=consent,
        )
    run_id = create_run(
        db,
        class_id=class_id,
        page=32,
        passage_text=PASSAGE,
        call_at="2026-12-26T19:00",
        demo=True,
        # A run made straight in a test has no screen to press Confirm on.
        confirmed=True,
    )
    return class_id, run_id


def test_a_demo_run_fills_the_whole_morning_list(db, seeded, config):
    _class_id, run_id = seeded

    result = schedule_tonight(db, run_id, DemoScheduler(config=config))

    assert result.mode == "demo"
    assert result.scheduled == 3
    rows = build_rows(db, run_id, config)
    assert len(rows) == 3
    assert {row.status for row in rows} <= {NEEDS_HELP, NOT_REACHED, ON_TRACK}


def test_demo_mode_still_obeys_consent(db, seeded, config):
    """A demo that calls a child without consent is a demo of the wrong thing."""
    _class_id, run_id = seeded

    schedule_tonight(db, run_id, DemoScheduler(config=config))

    names = [row.name for row in build_rows(db, run_id, config)]
    assert "Kabir" not in names
    assert sorted(names) == ["Aarav", "Diya", "Meera"]


def test_demo_mode_still_obeys_the_approval_gate(db, seeded, config):
    _class_id, run_id = seeded
    scheduler = DemoScheduler(config=config)
    schedule_tonight(db, run_id, scheduler)

    from paathshaam.store import StoreError

    with pytest.raises(StoreError, match="already approved"):
        schedule_tonight(db, run_id, scheduler)


def test_every_simulated_reading_says_it_is_simulated(db, seeded, config):
    """Nothing in a demo may read as a real call."""
    _class_id, run_id = seeded

    schedule_tonight(db, run_id, DemoScheduler(config=config))

    scored = db.execute(
        "SELECT source, notes_json FROM readings WHERE status = 'scored'"
    ).fetchall()
    assert scored, "the demo produced no scored readings at all"
    for row in scored:
        # A demo row is made up from the page, or is the labelled synthetic test
        # reading - never anything that could pass for a real call.
        assert row["source"] in ("simulated", "synthetic")
        assert "DEMO MODE" in row["notes_json"]
    assert get_run(db, run_id).demo is True


def test_a_demo_scheduler_can_leave_the_calls_going_out(db, seeded, config):
    """For filming the "the calls are going out now" state."""
    _class_id, run_id = seeded

    schedule_tonight(db, run_id, DemoScheduler(config=config, score_now=False))

    rows = build_rows(db, run_id, config)
    assert [row.status for row in rows] == ["still waiting"] * 3


def test_a_simulated_reading_is_the_same_every_time(config):
    """A demo recorded twice must show the same numbers."""
    first = simulate_reading(PASSAGE, "Aarav", "hi-IN", config)
    again = simulate_reading(PASSAGE, "Aarav", "hi-IN", config)

    assert first.wcpm == again.wcpm
    assert [w.status for w in first.words] == [w.status for w in again.words]


def test_the_demo_class_is_not_four_identical_children(config):
    aarav = simulate_reading(PASSAGE, "Aarav", "hi-IN", config)
    diya = simulate_reading(PASSAGE, "Diya", "hi-IN", config)

    assert aarav.needs_help is True
    assert diya.needs_help is False
    assert aarav.wcpm < config.wcpm_target < diya.wcpm


def test_a_simulated_reading_covers_the_whole_page(config):
    from paathshaam.normalize import split_words

    report = simulate_reading(PASSAGE, "Kabir", "hi-IN", config)

    assert report.counts["total"] == len(split_words(PASSAGE))
    assert report.accuracy is not None


def test_a_child_nobody_answered_for_has_no_score(db, seeded, config):
    _class_id, run_id = seeded

    schedule_tonight(db, run_id, DemoScheduler(config=config))

    meera = next(row for row in build_rows(db, run_id, config) if row.name == "Meera")
    assert meera.status == NOT_REACHED
    assert meera.wcpm is None
    assert "DEMO MODE" in meera.note


def test_a_saved_recording_is_found_by_the_childs_name(tmp_path):
    (tmp_path / "aarav.wav").write_bytes(b"not really a wav")

    assert recording_for("Aarav", tmp_path) == tmp_path / "aarav.wav"
    assert recording_for("Diya", tmp_path) is None


def test_an_unknown_child_still_gets_a_reader(config):
    reader = reader_for("Someone Not In The Table")

    assert reader.wcpm > 0
    assert reader.not_reached == ""


@pytest.mark.parametrize("name", ["Aarav", "Kabir", "Someone New"])
def test_a_simulated_page_shows_the_unsure_rule_at_least_once(name, config):
    """The fairness rule is the thing worth demonstrating, so it is always shown.

    Every reader with an ``unsure_rate`` above zero is guaranteed at least one
    unsure word.  Diya is the deliberate exception and has her own test below:
    one page in the class with no grey on it is what tells a teacher that grey
    means "not judged" rather than "normal".
    """
    from paathshaam.models import WordStatus

    report = simulate_reading(PASSAGE, name, "hi-IN", config)

    assert report.counts["unsure"] >= 1
    unsure = [w for w in report.words if w.status is WordStatus.UNSURE]
    # An unsure word is never counted against the child, either way.
    assert all(w.similarity is not None and w.similarity < 0.85 for w in unsure)


def test_the_class_as_a_whole_always_shows_the_unsure_rule(config):
    """Whatever each child's page looks like, the class demonstrates the rule."""
    pages = [
        simulate_reading(PASSAGE, name, "hi-IN", config)
        for name in ("Aarav", "Diya", "Kabir")
    ]

    assert sum(page.counts["unsure"] for page in pages) >= 1


def test_diyas_page_is_the_clean_one_with_no_unsure_words(config):
    """A good evening, so the teacher can see what one looks like.

    She reads the page cleanly, a word or two gets away from her, and the app
    judged every word on the page: green with a little red and no grey at all.
    """
    report = simulate_reading(PASSAGE, "Diya", "hi-IN", config)

    assert report.counts["unsure"] == 0
    assert report.counts["skipped"] == 0
    assert 1 <= report.counts["wrong"] <= 2
    assert not report.needs_help


def test_the_guaranteed_unsure_word_is_never_taken_from_a_real_mistake(config):
    """Promoting a wrong word to unsure would flatter the child, not protect them."""
    from paathshaam.demo import SimulatedReader, _guarantee_one_unsure
    from paathshaam.models import WordResult, WordStatus
    import random

    words = [
        WordResult(0, "बाग", "बाग", WordStatus.WRONG, heard="बग", similarity=0.4),
        WordResult(1, "चिड़िया", "चिडिया", WordStatus.CORRECT),
        WordResult(2, "है", "है", WordStatus.CORRECT),
    ]
    reader = SimulatedReader(wcpm=50, wrong_rate=0.1, skip_rate=0.0, unsure_rate=0.05)

    _guarantee_one_unsure(words, reader, random.Random(0))

    assert words[0].status is WordStatus.WRONG
    # The longest word is the one a phone line mangles, so that is the one taken.
    assert words[1].status is WordStatus.UNSURE
    assert words[2].status is WordStatus.CORRECT

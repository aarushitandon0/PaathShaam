"""The approval gate: nothing is called until she presses Approve, and never twice.

A fake scheduler stands in for Sarvam, so these run with no API key and no
network. What it records is exactly what matters: *which numbers would have been
dialled, and how many times*.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

import pytest

from paathshaam.calls import ScheduleResult, agent_variables_for, schedule_tonight
from paathshaam.store import (
    Child,
    Run,
    SchoolClass,
    StoreError,
    add_child,
    add_class,
    connect,
    create_run,
    get_run,
    start_reading,
    stop_child,
)


@dataclass
class FakeScheduler:
    """Records every number it was asked to dial, and dials nothing."""

    mode: str = "fake"
    dialled: list[str] = field(default_factory=list)
    calls: int = 0

    def schedule(
        self,
        connection: sqlite3.Connection,
        run: Run,
        school_class: SchoolClass,
        children: list[Child],
    ) -> ScheduleResult:
        self.calls += 1
        for child in children:
            self.dialled.append(child.parent_phone)
            start_reading(connection, run_id=run.id, child_id=child.id)
        return ScheduleResult(
            run_id=run.id, mode=self.mode, scheduled=len(children), notes=["fake"]
        )


@pytest.fixture
def db():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def class_id(db) -> int:
    return add_class(
        db,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_name="Sunita madam",
        school_name="Zilla Parishad School",
    )


@pytest.fixture
def run_id(db, class_id) -> int:
    return create_run(
        db,
        class_id=class_id,
        page=32,
        passage_text="हमारे गाँव में एक छोटा बाग है",
        call_at="2026-12-26T19:00",
        # A run made straight in a test has no screen to press Confirm on.
        confirmed=True,
    )


def _seed_children(db, class_id) -> tuple[int, int]:
    yes = add_child(
        db, class_id=class_id, name="Aarav", parent_phone="+919000000001", consent=True
    )
    no = add_child(
        db, class_id=class_id, name="Meera", parent_phone="+919000000002", consent=False
    )
    return yes, no


def test_a_draft_run_has_called_nobody(db, class_id, run_id):
    """Planning a page is not approving it."""
    _seed_children(db, class_id)

    run = get_run(db, run_id)

    assert run.status == "draft"
    assert run.approved is False
    assert run.approved_at is None
    assert db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0


def test_approving_schedules_one_call_per_consented_child(db, class_id, run_id):
    _seed_children(db, class_id)
    scheduler = FakeScheduler()

    result = schedule_tonight(db, run_id, scheduler)

    assert result.scheduled == 1
    assert scheduler.dialled == ["+919000000001"]
    assert "+919000000002" not in scheduler.dialled
    assert get_run(db, run_id).approved is True


def test_approving_twice_is_refused_before_a_second_call_goes_out(db, class_id, run_id):
    """The second press must not ring the same family again."""
    _seed_children(db, class_id)
    scheduler = FakeScheduler()
    schedule_tonight(db, run_id, scheduler)

    with pytest.raises(StoreError, match="already approved"):
        schedule_tonight(db, run_id, scheduler)

    assert scheduler.calls == 1
    assert scheduler.dialled == ["+919000000001"]


def test_approving_a_class_with_no_consent_calls_nobody(db, class_id, run_id):
    add_child(
        db, class_id=class_id, name="Meera", parent_phone="+919000000003", consent=False
    )
    scheduler = FakeScheduler()

    with pytest.raises(PermissionError, match="no parent has said"):
        schedule_tonight(db, run_id, scheduler)

    assert scheduler.calls == 0
    assert scheduler.dialled == []
    # And the run is left unapproved, so she can fix it and approve once.
    assert get_run(db, run_id).approved is False


def test_a_child_stopped_after_planning_is_not_called(db, class_id, run_id):
    """Consent is read at Approve, not at planning time."""
    yes, _no = _seed_children(db, class_id)
    other = add_child(
        db, class_id=class_id, name="Diya", parent_phone="+919000000004", consent=True
    )
    stop_child(db, yes)
    scheduler = FakeScheduler()

    result = schedule_tonight(db, run_id, scheduler)

    assert result.scheduled == 1
    assert scheduler.dialled == ["+919000000004"]
    assert other


def test_approving_an_unknown_run_calls_nobody(db):
    scheduler = FakeScheduler()

    with pytest.raises(StoreError):
        schedule_tonight(db, 404, scheduler)

    assert scheduler.calls == 0


def test_the_agent_hears_the_child_the_teacher_and_the_page(db, class_id, run_id):
    child = Child(
        id=1, class_id=class_id, name="Aarav", parent_phone="+919000000001", consent=True
    )
    run = get_run(db, run_id)
    school_class = SchoolClass(
        id=class_id,
        name="Class 3B",
        section="B",
        class_number=3,
        teacher_name="Sunita madam",
        school_name="Zilla Parishad School",
    )

    variables = agent_variables_for(child, run, school_class)

    assert variables == {
        "child_name": "Aarav",
        "teacher_name": "Sunita madam",
        "school_name": "Zilla Parishad School",
        "page": "32",
        "passage_id": f"run-{run.id}",
        # Tonight's page itself, so the agent can practise the hard words with
        # the child after the reading.  It is the run's own passage text, which
        # is the very same text the scoring aligns the reading against.
        "passage_text": run.passage_text,
    }
    # The family's phone number is never an agent variable: it would end up in
    # the agent's own transcript.
    assert "+919000000001" not in str(variables)

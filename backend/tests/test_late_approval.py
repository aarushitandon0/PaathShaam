"""Approving after the time the run was planned for.

A Sarvam campaign is created in ``scheduled`` status and starts itself when
``start_timestamp`` is reached; there is no documented "start now".  So
approving a 7 pm run at 7:05 must not create a campaign that has already missed
its own start and will never dial anybody.  It must ask the teacher instead.

No key, no network, no phone: the campaign scheduler is driven with the fake
httpx client, and the clock is handed in.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from paathshaam.calls import (
    CampaignScheduler,
    ScheduleResult,
    StartTimePassed,
    schedule_tonight,
)
from paathshaam.campaign import (
    inside_allowed_hours,
    soonest_start,
    start_has_passed,
)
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
    reschedule_run,
    start_reading,
)
from paathshaam.voice_agent import VoiceAgentConfig, VoiceAgentError
from tests.test_voice_agent import FakeClient, FakeResponse

# ---------------------------------------------------------------------------
# The rule itself.
# ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 26, 19, 5)


def test_a_start_that_has_gone_has_gone():
    assert start_has_passed(datetime(2026, 12, 26, 19, 0), now=NOW)


def test_a_start_too_close_to_now_counts_as_passed():
    """The create request and the cohort upload both have to finish first."""
    assert start_has_passed(NOW + timedelta(seconds=30), now=NOW)
    assert not start_has_passed(NOW + timedelta(minutes=30), now=NOW)


def test_a_start_still_ahead_is_fine():
    assert not start_has_passed(datetime(2026, 12, 26, 19, 30), now=NOW)


def test_a_naive_run_time_can_be_compared_with_an_offset_aware_clock():
    """Run times are stored naive and local; a clock may carry an offset."""
    aware = datetime.fromisoformat("2026-12-26T19:05+05:30")

    assert start_has_passed(datetime(2026, 12, 26, 19, 0), now=aware)
    assert not start_has_passed(datetime(2026, 12, 26, 20, 0), now=aware)


def test_starting_now_means_a_couple_of_minutes_from_now():
    when = soonest_start(now=NOW)

    assert when > NOW
    assert when - NOW <= timedelta(minutes=5)
    assert when.second == 0


def test_the_evening_window_is_what_a_school_may_call_in():
    assert inside_allowed_hours(datetime(2026, 12, 26, 19, 0))
    assert not inside_allowed_hours(datetime(2026, 12, 26, 15, 0))
    assert not inside_allowed_hours(datetime(2026, 12, 26, 21, 30))


# ---------------------------------------------------------------------------
# The store: a draft can be moved, an approved run cannot.
# ---------------------------------------------------------------------------


@pytest.fixture
def db():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def class_id(db) -> int:
    class_id = add_class(
        db,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_name="Sunita madam",
        school_name="Zilla Parishad School",
    )
    add_child(
        db,
        class_id=class_id,
        name="Aarav",
        parent_phone="+919000000001",
        consent=True,
    )
    return class_id


def make_run(db, class_id, call_at: str) -> int:
    return create_run(
        db,
        class_id=class_id,
        page=32,
        passage_text="आरव बाग में जाता है।",
        call_at=call_at,
        # A run made straight in a test has no screen to press Confirm on.
        confirmed=True,
    )


def test_a_draft_can_be_moved_to_a_new_time(db, class_id):
    run_id = make_run(db, class_id, "2026-12-26T19:00")

    run = reschedule_run(db, run_id, "2026-12-26T19:30")

    assert run.call_at == "2026-12-26T19:30"
    assert not run.approved


def test_an_unreadable_time_is_refused(db, class_id):
    run_id = make_run(db, class_id, "2026-12-26T19:00")

    with pytest.raises(StoreError):
        reschedule_run(db, run_id, "half past seven")


# ---------------------------------------------------------------------------
# The scheduler: nothing is created for a start that has gone.
# ---------------------------------------------------------------------------


@pytest.fixture
def call_config() -> VoiceAgentConfig:
    return VoiceAgentConfig(
        org_id="school-org",
        workspace_id="class-3b",
        app_id="paathshaam-reading-agent",
        app_version=2,
        connection_id="Sarvam-Vobiz-0f9a37e1",
        agent_phone_number="+918047168000",
    )


def test_a_campaign_is_not_created_for_a_start_that_has_passed(
    db, class_id, call_config
):
    run_id = make_run(db, class_id, "2020-01-01T19:00")
    client = FakeClient(FakeResponse(payload={"campaign_id": "camp-1"}))
    scheduler = CampaignScheduler(config=call_config, client=client)

    with pytest.raises(StartTimePassed):
        schedule_tonight(db, run_id, scheduler)

    # Nothing went to Sarvam, and the run is still a draft she can approve once
    # she has chosen a new time.
    assert client.posts == []
    assert get_run(db, run_id).status == "draft"


def test_the_same_run_schedules_once_the_time_is_moved_forward(
    db, class_id, call_config
):
    run_id = make_run(db, class_id, "2020-01-01T19:00")
    client = FakeClient(
        FakeResponse(payload={"campaign_id": "camp-1", "cohort_id": "cohort-1"})
    )
    scheduler = CampaignScheduler(config=call_config, client=client)
    reschedule_run(
        db,
        run_id,
        (datetime.now() + timedelta(minutes=20)).isoformat(timespec="minutes"),
    )

    result = schedule_tonight(db, run_id, scheduler)

    assert result.campaign_id == "camp-1"
    assert result.scheduled == 1
    assert get_run(db, run_id).status == "approved"


@dataclass
class ImmediateScheduler:
    """A scheduler that dials at once, as instant outbound and demo mode do."""

    mode: str = "instant"
    dials_at_the_planned_time: bool = False
    dialled: list[str] = field(default_factory=list)

    def schedule(
        self,
        connection: sqlite3.Connection,
        run: Run,
        school_class: SchoolClass,
        children: list[Child],
    ) -> ScheduleResult:
        for child in children:
            self.dialled.append(child.parent_phone)
            start_reading(connection, run_id=run.id, child_id=child.id)
        return ScheduleResult(run_id=run.id, mode=self.mode, scheduled=len(children))


def test_a_scheduler_that_dials_at_once_does_not_care_about_the_planned_time(
    db, class_id
):
    run_id = make_run(db, class_id, "2020-01-01T19:00")
    scheduler = ImmediateScheduler()

    result = schedule_tonight(db, run_id, scheduler)

    assert result.scheduled == 1
    assert scheduler.dialled == ["+919000000001"]


# ---------------------------------------------------------------------------
# What the teacher is actually shown.
# ---------------------------------------------------------------------------


@pytest.fixture
def api_db(tmp_path, monkeypatch):
    path = tmp_path / "late.db"
    monkeypatch.setenv("PAATHSHAAM_DB", str(path))
    monkeypatch.setenv("PAATHSHAAM_DEMO", "0")
    monkeypatch.setenv("SARVAM_API_KEY", "sk-not-a-real-key")
    monkeypatch.setenv("SARVAM_ORG_ID", "school-org")
    monkeypatch.setenv("SARVAM_WORKSPACE_ID", "class-3b")
    monkeypatch.setenv("SARVAM_AGENT_ID", "paathshaam-reading-agent")
    monkeypatch.setenv("SARVAM_AGENT_VERSION", "2")
    monkeypatch.setenv("SARVAM_CONNECTION_ID", "Sarvam-Vobiz-0f9a37e1")
    monkeypatch.setenv("SARVAM_AGENT_PHONE_NUMBER", "+918047168000")
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "test-token")
    connection = connect(path)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def teacher_id(api_db) -> int:
    """The teacher these screens belong to."""
    from conftest import make_teacher

    return make_teacher(api_db)


@pytest.fixture
def client(api_db, teacher_id) -> TestClient:
    from conftest import sign_in_client
    from paathshaam.api import app

    client = TestClient(app)
    sign_in_client(client)
    return client


def test_approving_late_comes_back_as_a_choice_not_an_error(client, api_db, teacher_id):
    class_id = add_class(
        api_db, name="Class 3B", class_number=3, section="B",
        teacher_id=teacher_id,
    )
    add_child(
        api_db,
        class_id=class_id,
        name="Aarav",
        parent_phone="+919000000001",
        consent=True,
    )
    run_id = make_run(api_db, class_id, "2020-01-01T19:00")

    response = client.post(f"/api/runs/{run_id}/approve", json={})
    detail = response.json()["detail"]

    assert response.status_code == 409
    assert detail["code"] == "start_time_passed"
    assert detail["options"]["start_now"]
    assert detail["options"]["pick_a_time"] is True
    # And nothing was scheduled, so she can still answer the question.
    assert get_run(api_db, run_id).status == "draft"


def test_a_time_she_picks_that_has_also_passed_is_refused_with_a_reason(
    client, api_db, teacher_id
):
    class_id = add_class(
        api_db, name="Class 3B", class_number=3, section="B",
        teacher_id=teacher_id,
    )
    add_child(
        api_db,
        class_id=class_id,
        name="Aarav",
        parent_phone="+919000000001",
        consent=True,
    )
    run_id = make_run(api_db, class_id, "2020-01-01T19:00")

    response = client.post(
        f"/api/runs/{run_id}/approve", json={"when": "2020-01-02T19:00"}
    )

    assert response.status_code == 422
    assert response.json()["detail"]["code"] == "bad_time"
    assert get_run(api_db, run_id).status == "draft"


@dataclass
class PlannedTimeScheduler:
    """A scheduler that dials at the run's own time, without a Sarvam behind it."""

    mode: str = "campaign"
    dials_at_the_planned_time: bool = True
    started_at: list[str] = field(default_factory=list)

    def schedule(
        self,
        connection: sqlite3.Connection,
        run: Run,
        school_class: SchoolClass,
        children: list[Child],
    ) -> ScheduleResult:
        self.started_at.append(run.call_at)
        for child in children:
            start_reading(connection, run_id=run.id, child_id=child.id)
        return ScheduleResult(run_id=run.id, mode=self.mode, scheduled=len(children))


@pytest.fixture
def fake_campaign(monkeypatch) -> PlannedTimeScheduler:
    """Answer /approve with a scheduler that records the time it was given."""
    scheduler = PlannedTimeScheduler()
    monkeypatch.setattr(
        "paathshaam.api.build_scheduler", lambda config, prefer_instant=False: (
            scheduler,
            [],
        )
    )
    return scheduler


def seed_late_run(db, teacher_id: int | None = None) -> int:
    class_id = add_class(
        db, name="Class 3B", class_number=3, section="B", teacher_id=teacher_id
    )
    add_child(
        db,
        class_id=class_id,
        name="Aarav",
        parent_phone="+919000000001",
        consent=True,
    )
    return make_run(db, class_id, "2020-01-01T19:00")


def test_start_now_schedules_tonight_a_couple_of_minutes_from_now(
    client, api_db, teacher_id, fake_campaign
):
    run_id = seed_late_run(api_db, teacher_id)

    response = client.post(f"/api/runs/{run_id}/approve", json={"when": "now"})
    body = response.json()

    assert response.status_code == 200
    assert body["scheduled"] == 1
    moved = datetime.fromisoformat(body["moved_to"])
    assert moved > datetime.now()
    assert fake_campaign.started_at == [body["moved_to"]]
    assert "moved to" in body["notes"][0]


def test_a_time_she_picks_is_the_time_the_campaign_gets(
    client, api_db, teacher_id, fake_campaign
):
    run_id = seed_late_run(api_db, teacher_id)
    when = (datetime.now() + timedelta(minutes=45)).replace(second=0, microsecond=0)

    response = client.post(
        f"/api/runs/{run_id}/approve",
        json={"when": when.strftime("%H:%M")},
    )

    assert response.status_code == 200
    assert fake_campaign.started_at == [when.isoformat(timespec="minutes")]
    assert get_run(api_db, run_id).call_at == when.isoformat(timespec="minutes")


def test_a_run_that_is_still_ahead_is_approved_without_any_question(
    client, api_db, teacher_id, fake_campaign
):
    class_id = add_class(
        api_db, name="Class 3B", class_number=3, section="B",
        teacher_id=teacher_id,
    )
    add_child(
        api_db,
        class_id=class_id,
        name="Aarav",
        parent_phone="+919000000001",
        consent=True,
    )
    ahead = (datetime.now() + timedelta(hours=1)).isoformat(timespec="minutes")
    run_id = make_run(api_db, class_id, ahead)

    response = client.post(f"/api/runs/{run_id}/approve", json={})

    assert response.status_code == 200
    assert "moved_to" not in response.json()
    assert fake_campaign.started_at == [ahead]


# ---------------------------------------------------------------------------
# A scheduler that fails leaves the run a draft.
#
# Found on the first real evening: Sarvam answered the campaign create with 401
# and then with 500, and both times the run was left marked approved with no
# campaign behind it.  Nothing would ever have called that class, and pressing
# Approve again was refused as "already approved", so the teacher was stuck
# with a run that could not be rescued from any screen.
# ---------------------------------------------------------------------------


class RefusingScheduler:
    """A scheduler that fails the way Sarvam failed: after being asked."""

    dials_at_the_planned_time = False

    def __init__(self) -> None:
        self.asked = 0

    def schedule(self, connection, run, school_class, children) -> ScheduleResult:
        self.asked += 1
        raise VoiceAgentError(
            "could not create tonight's campaign: apps.sarvam.ai returned "
            "HTTP 500"
        )


def test_a_scheduler_that_fails_leaves_the_run_a_draft(db, class_id):
    run_id = make_run(db, class_id, "2026-12-26T19:00")
    scheduler = RefusingScheduler()

    with pytest.raises(VoiceAgentError):
        schedule_tonight(db, run_id, scheduler)

    assert scheduler.asked == 1
    run = get_run(db, run_id)
    assert run.status == "draft"
    assert not run.approved
    assert run.approved_at is None


def test_the_same_run_can_be_approved_again_once_sarvam_recovers(db, class_id):
    """The point of the above: she presses Approve again and it works."""
    run_id = make_run(db, class_id, "2026-12-26T19:00")

    with pytest.raises(VoiceAgentError):
        schedule_tonight(db, run_id, RefusingScheduler())

    class WorkingScheduler:
        dials_at_the_planned_time = False

        def schedule(self, connection, run, school_class, children):
            return ScheduleResult(run_id=run.id, mode="instant", scheduled=1)

    result = schedule_tonight(db, run_id, WorkingScheduler())

    assert result.scheduled == 1
    assert get_run(db, run_id).approved

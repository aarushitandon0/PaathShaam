"""The whole flow, joined up: say the page, approve, score, read the list.

No API key and no network. Sarvam 105B is a fake that returns the fields the
real one would, and the calls are demo mode's, which place nothing.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest
from conftest import make_teacher, sign_in_client
from fastapi.testclient import TestClient

from paathshaam.calls import handle_outcome
from paathshaam.campaign import parse_campaign_webhook_payload
from paathshaam.config import ScoringConfig
from paathshaam.report import NOT_REACHED, WAITING, build_rows
from paathshaam.store import (
    add_child,
    add_class,
    connect,
    create_run,
    get_run,
    start_reading,
)
from paathshaam.tonight import PlanningFailed, plan_for_run, plan_tonight
from paathshaam.understand import TeacherRequest


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig()


@pytest.fixture
def db_file(tmp_path, monkeypatch) -> Path:
    """A database of its own, so a test never touches the owner's."""
    path = tmp_path / "test.db"
    monkeypatch.setenv("PAATHSHAAM_DB", str(path))
    return path


@pytest.fixture
def db(db_file):
    connection = connect(db_file)
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def teacher_id(db) -> int:
    """The teacher every HTTP test here signs in as."""
    return make_teacher(db)


@pytest.fixture
def class_id(db, teacher_id) -> int:
    class_id = add_class(
        db,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_name="Sunita madam",
        school_name="Zilla Parishad School",
        language_code="hi-IN",
        teacher_id=teacher_id,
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
    return class_id


def fake_understand(sentence, config, *, client=None, now=None):
    """What Sarvam 105B would make of "Class 3B, Hindi, page 32, shaam saat baje"."""
    return TeacherRequest(
        class_number=3,
        page=32,
        call_at=datetime(2026, 12, 26, 19, 0),
        section="B",
        subject="Hindi",
        language_code="hi-IN",
        transcript=sentence,
    )


# ---------------------------------------------------------------------------
# Planning.
# ---------------------------------------------------------------------------


def test_one_sentence_becomes_a_draft_that_has_called_nobody(db, class_id, config):
    plan = plan_tonight(
        db,
        sentence="Class 3B, Hindi, page 32, aaj shaam saat baje",
        config=config,
        demo=True,
        understand=fake_understand,
    )

    assert plan.request.page == 32
    assert plan.school_class.label == "Class 3B"
    assert [child.name for child in plan.to_call] == ["Aarav", "Diya", "Meera"]
    assert [child.name for child in plan.not_called] == ["Kabir"]
    assert plan.passage_text.strip()
    assert get_run(db, plan.run_id).status == "draft"
    assert db.execute("SELECT COUNT(*) FROM readings").fetchone()[0] == 0


def test_demo_mode_says_out_loud_that_a_sample_is_not_a_textbook_page(
    db, class_id, config
):
    """There is no textbook PDF on the shelf in a test, so this is the fallback."""
    plan = plan_tonight(
        db,
        sentence="Class 3B page 32",
        config=config,
        demo=True,
        understand=fake_understand,
    )

    assert plan.passage_source.startswith("sample")
    assert plan.to_dict()["passage_is_sample"] is True
    assert any("not a textbook page" in note for note in plan.notes)


def test_without_demo_mode_a_missing_textbook_stops_the_plan(db, class_id, config):
    """A real run never quietly reads a sample passage to a class."""
    with pytest.raises(PlanningFailed):
        plan_tonight(
            db,
            sentence="Class 3B page 32",
            config=config,
            demo=False,
            understand=fake_understand,
        )


def test_a_class_that_is_not_on_the_register_is_refused(db, config):
    with pytest.raises(PlanningFailed, match="no Class 3B"):
        plan_tonight(
            db,
            sentence="Class 3B page 32",
            config=config,
            demo=True,
            understand=fake_understand,
        )


def test_the_approval_screen_reloads_to_exactly_what_was_planned(db, class_id, config):
    plan = plan_tonight(
        db,
        sentence="Class 3B page 32",
        config=config,
        demo=True,
        understand=fake_understand,
    )

    reloaded = plan_for_run(db, plan.run_id)

    assert reloaded["passage_text"] == plan.passage_text
    assert [c["name"] for c in reloaded["to_call"]] == ["Aarav", "Diya", "Meera"]
    assert [c["name"] for c in reloaded["not_called"]] == ["Kabir"]
    assert reloaded["run"]["approved"] is False


# ---------------------------------------------------------------------------
# What comes back from a call.
# ---------------------------------------------------------------------------


def _run_with_one_waiting_child(db, class_id) -> tuple[int, int]:
    run_id = create_run(
        db,
        class_id=class_id,
        page=32,
        passage_text="हमारे गाँव में एक छोटा बाग है",
        call_at="2026-12-26T19:00",
        # A run made straight in a test has no screen to press Confirm on.
        confirmed=True,
    )
    child_id = db.execute(
        "SELECT id FROM children WHERE name = 'Aarav'"
    ).fetchone()[0]
    start_reading(db, run_id=run_id, child_id=child_id)
    return run_id, child_id


def test_a_retry_still_to_come_leaves_the_child_waiting(db, class_id, config):
    run_id, child_id = _run_with_one_waiting_child(db, class_id)
    outcome = parse_campaign_webhook_payload(
        {
            "attempt_id": "att-1",
            "user_identifier": str(child_id),
            "metadata": {"run_id": str(run_id)},
            "connectivity_status": "no_answer",
            "next_action_status": "retry",
        }
    )

    handle_outcome(db, outcome, call_config=None, config=config, run_id=run_id)

    row = build_rows(db, run_id, config)[0]
    assert row.status == WAITING
    assert row.note == ""


def test_the_last_unanswered_attempt_is_written_down_as_not_reached(
    db, class_id, config
):
    run_id, child_id = _run_with_one_waiting_child(db, class_id)
    outcome = parse_campaign_webhook_payload(
        {
            "attempt_id": "att-2",
            "user_identifier": str(child_id),
            "metadata": {"run_id": str(run_id)},
            "connectivity_status": "no_answer",
            "next_action_status": None,
            "retry_attempt": 2,
        }
    )

    handle_outcome(db, outcome, call_config=None, config=config, run_id=run_id)

    row = build_rows(db, run_id, config)[0]
    assert row.status == NOT_REACHED
    assert "nobody answered" in row.note


def test_a_webhook_for_a_call_we_never_placed_is_ignored(db, class_id, config):
    run_id, _child_id = _run_with_one_waiting_child(db, class_id)
    outcome = parse_campaign_webhook_payload(
        {"attempt_id": "att-from-another-app", "connectivity_status": "connected"}
    )

    message = handle_outcome(db, outcome, call_config=None, config=config)

    assert "no reading matches" in message
    assert build_rows(db, run_id, config)[0].status == WAITING


# ---------------------------------------------------------------------------
# The same flow through the HTTP API.
# ---------------------------------------------------------------------------


@pytest.fixture
def client(db_file, class_id, monkeypatch) -> TestClient:
    """The real app, with a teacher already signed in.

    Every route under ``/api/`` needs a session, so a client without one would
    only ever be able to test the 401.  That one is tested on purpose in
    ``test_login_required.py``; here the teacher is signed in, and the class
    fixture has already put Class 3B on her register.
    """
    monkeypatch.setenv("PAATHSHAAM_DEMO", "1")
    # /call-webhook refuses every request when no token is configured, so the
    # tests that post to it configure one, exactly as a real tunnel must.
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "test-token")
    from paathshaam.api import app

    client = TestClient(app)
    sign_in_client(client)
    return client


def test_the_api_says_it_is_in_demo_mode(client):
    body = client.get("/api/settings").json()

    assert body["demo_mode"] is True
    assert body["can_place_calls"] is False


def test_the_health_check_never_returns_the_key(client, monkeypatch):
    monkeypatch.setenv("SARVAM_API_KEY", "sk-not-a-real-key")

    body = client.get("/health").json()

    assert body["sarvam_key_configured"] is True
    assert "sk-not-a-real-key" not in str(body)


def test_the_api_lists_the_class_and_who_may_be_called(client, db, class_id):
    body = client.get(f"/api/classes/{class_id}/children").json()

    assert body["class"]["label"] == "Class 3B"
    assert body["will_be_called"] == 3
    assert len(body["children"]) == 4
    # A home number is never sent to the browser in full.
    assert all("9990000" not in str(child) for child in body["children"])


def test_approve_then_report_then_one_childs_page(client, db, class_id, config):
    plan = plan_tonight(
        db,
        sentence="Class 3B page 32",
        config=config,
        demo=True,
        understand=fake_understand,
    )

    approved = client.post(f"/api/runs/{plan.run_id}/approve", json={})
    assert approved.status_code == 200
    assert approved.json()["mode"] == "demo"
    assert approved.json()["scheduled"] == 3

    report = client.get(f"/api/runs/{plan.run_id}/report").json()
    assert report["demo"] is True
    assert len(report["rows"]) == 3
    # Needs-help first: the top row is one of the two the teacher must act on.
    assert report["rows"][0]["status"] in ("needs help", "unsure, listen again")

    child_id = report["rows"][0]["child_id"]
    detail = client.get(f"/api/runs/{plan.run_id}/children/{child_id}").json()
    assert detail["words"]
    assert {w["status"] for w in detail["words"]} <= {
        "correct",
        "wrong",
        "skipped",
        "unsure",
    }


def test_approving_twice_over_http_is_a_conflict_not_a_second_round_of_calls(
    client, db, class_id, config
):
    plan = plan_tonight(
        db,
        sentence="Class 3B page 32",
        config=config,
        demo=True,
        understand=fake_understand,
    )

    assert client.post(f"/api/runs/{plan.run_id}/approve", json={}).status_code == 200
    second = client.post(f"/api/runs/{plan.run_id}/approve", json={})

    assert second.status_code == 409
    assert "already approved" in second.json()["detail"]
    readings = db.execute(
        "SELECT COUNT(*) FROM readings WHERE run_id = ?", (plan.run_id,)
    ).fetchone()[0]
    assert readings == 3


def test_a_webhook_without_an_attempt_id_is_refused(client):
    assert (
        client.post(
            "/call-webhook?token=test-token", json={"status": "connected"}
        ).status_code
        == 400
    )


def test_the_landing_page_is_served_at_the_root(client):
    page = client.get("/")

    assert page.status_code == 200
    assert "Paathshaam" in page.text
    # The landing page's libraries and typefaces are kept in the repository, so
    # a slow CDN cannot take the demo down with it.
    assert "cdn.jsdelivr.net" not in page.text
    assert "fonts.googleapis.com" not in page.text
    assert 'src="vendor/gsap.min.js"' in page.text


def test_the_teachers_page_is_served_at_app(client):
    page = client.get("/app")

    assert page.status_code == 200
    assert "Tonight's page" in page.text


def test_the_demo_button_goes_to_the_demo_classs_morning_list(client, db, class_id):
    run_id = create_run(
        db,
        class_id=class_id,
        page=32,
        passage_text="हमारे गाँव में एक छोटा बाग है",
        call_at="2026-12-26T19:00",
        # A run made straight in a test has no screen to press Confirm on.
        confirmed=True,
    )

    landed = client.get("/demo", follow_redirects=False)

    assert landed.status_code == 302
    assert landed.headers["location"] == f"/report.html?run={run_id}"


def test_the_demo_button_asks_for_an_evening_when_there_is_none(client, class_id):
    landed = client.get("/demo", follow_redirects=False)

    assert landed.status_code == 302
    assert landed.headers["location"] == "/app?demo=no-run"

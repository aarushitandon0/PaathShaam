"""The webhook token: every request carries it, or it is refused.

Sarvam documents ``Sarvam-Signature`` only for *stored* webhook configs and
states that an inline ``url`` delivery is not signed, so the token in the URL we
hand Sarvam is the only check there is.  That makes these tests the whole
security story of ``/call-webhook``, which is why they are their own file.
"""

from __future__ import annotations

import pytest
from conftest import make_teacher, sign_in_client
from fastapi.testclient import TestClient

from paathshaam.store import connect
from tests.test_voice_agent import CONNECTED_PAYLOAD


@pytest.fixture
def db_file(tmp_path, monkeypatch):
    path = tmp_path / "webhook.db"
    monkeypatch.setenv("PAATHSHAAM_DB", str(path))
    monkeypatch.setenv("PAATHSHAAM_DEMO", "1")
    connection = connect(path)
    connection.close()
    return path


@pytest.fixture
def teacher_id(db_file) -> int:
    """The teacher whose class these consent routes are for."""
    connection = connect(db_file)
    try:
        return make_teacher(connection)
    finally:
        connection.close()


@pytest.fixture
def client(db_file, teacher_id) -> TestClient:
    """The real app with a teacher signed in.

    ``/call-webhook`` itself needs no session - it is Sarvam's route, guarded
    by its own token - but the consent routes below are the teacher's, and
    every one of those needs one.
    """
    from paathshaam.api import app

    client = TestClient(app)
    sign_in_client(client)
    return client


def test_with_no_token_configured_the_endpoint_accepts_nothing(
    client, monkeypatch
):
    """An open webhook on a public tunnel is a stranger writing into results."""
    monkeypatch.delenv("PAATHSHAAM_WEBHOOK_TOKEN", raising=False)
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "")

    response = client.post("/call-webhook", json=CONNECTED_PAYLOAD)

    assert response.status_code == 503
    assert "PAATHSHAAM_WEBHOOK_TOKEN" in response.json()["detail"]


def test_a_request_without_the_token_is_refused(client, monkeypatch):
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "s3cret")

    assert client.post("/call-webhook", json=CONNECTED_PAYLOAD).status_code == 403


def test_a_request_with_the_wrong_token_is_refused(client, monkeypatch):
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "s3cret")

    response = client.post("/call-webhook?token=guess", json=CONNECTED_PAYLOAD)

    assert response.status_code == 403


def test_the_right_token_in_the_url_is_accepted(client, monkeypatch):
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "s3cret")

    response = client.post("/call-webhook?token=s3cret", json=CONNECTED_PAYLOAD)

    assert response.status_code == 200
    assert response.json()["received"] == CONNECTED_PAYLOAD["attempt_id"]


def test_the_right_token_in_a_header_is_accepted_too(client, monkeypatch):
    """So the token need not sit in a proxy's access log."""
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "s3cret")

    response = client.post(
        "/call-webhook",
        json=CONNECTED_PAYLOAD,
        headers={"X-Paathshaam-Token": "s3cret"},
    )

    assert response.status_code == 200


def test_the_url_handed_to_sarvam_always_carries_the_token(monkeypatch):
    from paathshaam.api import public_webhook_url

    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_BASE", "https://abc.trycloudflare.com/")
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "s3cret")

    assert public_webhook_url() == (
        "https://abc.trycloudflare.com/call-webhook?token=s3cret"
    )


def test_no_url_is_handed_to_sarvam_without_a_token(monkeypatch):
    """A URL the endpoint would refuse is worse than no URL at all."""
    from paathshaam.api import public_webhook_url

    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_BASE", "https://abc.trycloudflare.com")
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "")

    assert public_webhook_url() is None


def test_the_settings_screen_says_the_token_is_missing(client, monkeypatch):
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_TOKEN", "")

    blockers = client.get("/api/settings").json()["blockers"]

    assert any("PAATHSHAAM_WEBHOOK_TOKEN" in line for line in blockers)


# ---------------------------------------------------------------------------
# The consent routes refuse rather than lose a parent's answer.
# ---------------------------------------------------------------------------


def test_demo_mode_never_asks_a_parent_for_consent(
    client, db_file, teacher_id, monkeypatch
):
    monkeypatch.setenv("PAATHSHAAM_DEMO", "1")
    from paathshaam.store import add_child, add_class, connect as open_db

    connection = open_db(db_file)
    class_id = add_class(
        connection,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_id=teacher_id,
    )
    child_id = add_child(
        connection, class_id=class_id, name="Aarav", parent_phone="+919000000001"
    )
    connection.close()

    response = client.post(f"/api/children/{child_id}/consent-call", json={})

    assert response.status_code == 409
    assert "demo mode" in response.json()["detail"]["error"]


def test_no_consent_call_goes_out_when_the_answer_could_not_reach_us(
    client, db_file, teacher_id, monkeypatch
):
    monkeypatch.setenv("PAATHSHAAM_DEMO", "0")
    monkeypatch.setenv("SARVAM_API_KEY", "sk-not-a-real-key")
    monkeypatch.setenv("SARVAM_ORG_ID", "school-org")
    monkeypatch.setenv("SARVAM_WORKSPACE_ID", "class-3b")
    monkeypatch.setenv("SARVAM_AGENT_ID", "reading-agent")
    monkeypatch.setenv("SARVAM_AGENT_VERSION", "2")
    monkeypatch.setenv("SARVAM_CONNECTION_ID", "conn-1")
    monkeypatch.setenv("SARVAM_AGENT_PHONE_NUMBER", "+918047168000")
    monkeypatch.setenv("SARVAM_CONSENT_AGENT_ID", "consent-agent")
    monkeypatch.setenv("SARVAM_CONSENT_AGENT_VERSION", "1")
    monkeypatch.setenv("PAATHSHAAM_WEBHOOK_BASE", "")
    from paathshaam.store import add_child, add_class, connect as open_db

    connection = open_db(db_file)
    class_id = add_class(
        connection,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_id=teacher_id,
    )
    child_id = add_child(
        connection, class_id=class_id, name="Aarav", parent_phone="+919000000001"
    )
    connection.close()

    response = client.post(f"/api/children/{child_id}/consent-call", json={})

    assert response.status_code == 503
    assert "answer would be lost" in response.json()["detail"]["error"]

"""The local endpoint Sarvam posts a finished call to.

Driven with FastAPI's test client, so nothing is dialled and no key is needed.
"""

from __future__ import annotations

import threading

from fastapi.testclient import TestClient

from paathshaam.call_webhook import WEBHOOK_PATH, WebhookInbox, build_app
from tests.test_voice_agent import CONNECTED_PAYLOAD, NO_ANSWER_PAYLOAD


def test_a_connected_call_lands_in_the_inbox_with_its_interaction_id():
    inbox = WebhookInbox()
    client = TestClient(build_app(inbox))

    response = client.post(WEBHOOK_PATH, json=CONNECTED_PAYLOAD)

    assert response.status_code == 200
    assert response.json()["status"] == "connected"
    outcome = inbox.get(CONNECTED_PAYLOAD["attempt_id"])
    assert outcome is not None
    assert outcome.interaction_id == "20261225/1ae056a30013510b66a6a0"


def test_an_unanswered_call_is_recorded_too_so_the_script_stops_waiting():
    inbox = WebhookInbox()
    client = TestClient(build_app(inbox))

    client.post(WEBHOOK_PATH, json=NO_ANSWER_PAYLOAD)

    outcome = inbox.get(NO_ANSWER_PAYLOAD["attempt_id"])
    assert outcome is not None
    assert not outcome.has_recording


def test_a_post_without_the_token_is_refused():
    inbox = WebhookInbox()
    client = TestClient(build_app(inbox, token="s3cret"))

    assert client.post(WEBHOOK_PATH, json=CONNECTED_PAYLOAD).status_code == 403
    assert (
        client.post(
            f"{WEBHOOK_PATH}?token=wrong", json=CONNECTED_PAYLOAD
        ).status_code
        == 403
    )
    assert inbox.get(CONNECTED_PAYLOAD["attempt_id"]) is None


def test_a_post_with_the_right_token_is_accepted():
    inbox = WebhookInbox()
    client = TestClient(build_app(inbox, token="s3cret"))

    response = client.post(f"{WEBHOOK_PATH}?token=s3cret", json=CONNECTED_PAYLOAD)

    assert response.status_code == 200
    assert inbox.get(CONNECTED_PAYLOAD["attempt_id"]) is not None


def test_a_body_that_is_not_json_is_refused_without_crashing():
    client = TestClient(build_app(WebhookInbox()))

    response = client.post(
        WEBHOOK_PATH, content=b"not json", headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 400


def test_a_json_body_that_is_not_an_object_is_refused():
    client = TestClient(build_app(WebhookInbox()))

    assert client.post(WEBHOOK_PATH, json=["nope"]).status_code == 400


def test_a_payload_with_no_attempt_id_is_refused():
    client = TestClient(build_app(WebhookInbox()))

    response = client.post(WEBHOOK_PATH, json=dict(CONNECTED_PAYLOAD, attempt_id=""))

    assert response.status_code == 400
    assert "attempt_id" in response.json()["detail"]


def test_the_health_check_says_where_the_webhook_is():
    client = TestClient(build_app(WebhookInbox()))

    assert client.get("/health").json() == {
        "status": "ok",
        "webhook_path": WEBHOOK_PATH,
    }


# --------------------------------------------------------------------------
# Waiting for a call to finish
# --------------------------------------------------------------------------


def test_waiting_returns_as_soon_as_the_webhook_arrives():
    inbox = WebhookInbox()
    client = TestClient(build_app(inbox))
    attempt_id = CONNECTED_PAYLOAD["attempt_id"]

    threading.Timer(
        0.05, lambda: client.post(WEBHOOK_PATH, json=CONNECTED_PAYLOAD)
    ).start()

    outcome = inbox.wait_for(attempt_id, timeout_seconds=5.0)

    assert outcome is not None
    assert outcome.attempt_id == attempt_id


def test_waiting_gives_up_rather_than_hanging_for_ever():
    inbox = WebhookInbox()

    assert inbox.wait_for("never-arrives", timeout_seconds=0.1) is None


def test_an_outcome_already_in_the_inbox_is_returned_at_once():
    inbox = WebhookInbox()
    client = TestClient(build_app(inbox))
    client.post(WEBHOOK_PATH, json=CONNECTED_PAYLOAD)

    outcome = inbox.wait_for(CONNECTED_PAYLOAD["attempt_id"], timeout_seconds=0.0)

    assert outcome is not None


def test_clearing_the_inbox_forgets_the_call():
    inbox = WebhookInbox()
    client = TestClient(build_app(inbox))
    client.post(WEBHOOK_PATH, json=CONNECTED_PAYLOAD)

    inbox.clear()

    assert inbox.get(CONNECTED_PAYLOAD["attempt_id"]) is None

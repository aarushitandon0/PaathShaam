"""The Voice Agents client: payloads in, calls out, no API key needed.

The webhook payloads here are the examples from
https://docs.sarvam.ai/api-reference/instant-outbound/webhook-payload, so a
change in what Sarvam sends shows up as a failing test rather than as a call
that scores nothing.
"""

from __future__ import annotations

import json

import pytest

from paathshaam.voice_agent import (
    MissingCallConfig,
    VoiceAgentConfig,
    VoiceAgentError,
    download_recording,
    find_interaction_for_attempt,
    interaction_id_for_attempt,
    parse_webhook_payload,
    place_reading_call,
)

CONNECTED_PAYLOAD = {
    "attempt_id": "44b4f89d-252b-4585-ad2e-0ed5842cc6c5",
    "status": "connected",
    "channel_info": {
        "channel_type": "v2v",
        "channel_provider": "exotel",
        "agent_phone_number": "+91804XXXXXXX",
    },
    "app_id": "paathshaam-reading-agent",
    "app_version": 2,
    "duration": 96.83,
    "interaction_id": "20261225/1ae056a30013510b66a6a0",
    "failure_reason": None,
    "final_agent_variables": {
        "child_name": "Aarav",
        "handed_to_child": "yes",
        "not_read_reason": "read",
    },
    "webhook_config": {
        "url": "https://abc.trycloudflare.com/call-webhook",
        "metadata": {"child_name": "Aarav", "passage_id": "hindi_class3_baag"},
    },
    "interaction_transcript": [
        {"role": "agent", "en_text": "Hello, is Aarav at home?"},
        {"role": "user", "en_text": "Yes, one moment."},
    ],
}

NO_ANSWER_PAYLOAD = {
    "attempt_id": "df5b6536-5130-4a43-bc5d-6771d1f93355",
    "status": "no_answer",
    "channel_info": {
        "channel_type": "v2v",
        "channel_provider": "exotel",
        "agent_phone_number": "+91804XXXXXXX",
    },
    "app_id": "paathshaam-reading-agent",
    "app_version": 2,
    "duration": None,
    "interaction_id": None,
    "failure_reason": None,
    "final_agent_variables": None,
    "webhook_config": {"url": "https://abc.trycloudflare.com/call-webhook", "metadata": None},
    "interaction_transcript": None,
}

FAILED_PAYLOAD = {
    "attempt_id": "951e49d8-d9a5-45a9-aed4-c42366d29129",
    "status": "failed",
    "channel_info": {
        "channel_type": "v2v",
        "channel_provider": "exotel",
        "agent_phone_number": "+91804XXXXXXX",
    },
    "app_id": "paathshaam-reading-agent",
    "app_version": 2,
    "duration": None,
    "interaction_id": None,
    "failure_reason": "exotel: Phone number is registered under TRAI NDNC",
    "final_agent_variables": None,
    "webhook_config": {"url": "https://abc.trycloudflare.com/call-webhook", "metadata": None},
    "interaction_transcript": None,
}


# --------------------------------------------------------------------------
# A stand-in for httpx, so nothing leaves the machine and no key is needed.
# --------------------------------------------------------------------------


class FakeResponse:
    def __init__(self, *, status_code: int = 200, payload=None, content: bytes = b""):
        self.status_code = status_code
        self._payload = payload
        self.content = content

    def json(self):
        if self._payload is None:
            raise ValueError("not JSON")
        return self._payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            error = RuntimeError(f"HTTP {self.status_code}")
            error.response = self  # type: ignore[attr-defined]
            raise error


class FakeClient:
    """Records what was sent and replays prepared responses."""

    def __init__(self, response: FakeResponse | None = None):
        self.response = response or FakeResponse(payload={"attempt_id": "attempt-1"})
        self.posts: list[tuple[str, dict]] = []
        self.gets: list[tuple[str, dict | None]] = []
        self.closed = False

    def post(self, url: str, json: dict | None = None) -> FakeResponse:  # noqa: A002
        self.posts.append((url, json or {}))
        return self.response

    def get(self, url: str, params: dict | None = None) -> FakeResponse:
        self.gets.append((url, params))
        return self.response

    def close(self) -> None:
        self.closed = True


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


# --------------------------------------------------------------------------
# Reading a webhook payload
# --------------------------------------------------------------------------


def test_connected_payload_carries_the_interaction_the_recording_needs():
    outcome = parse_webhook_payload(CONNECTED_PAYLOAD)

    assert outcome.attempt_id == "44b4f89d-252b-4585-ad2e-0ed5842cc6c5"
    assert outcome.connected
    assert outcome.has_recording
    assert outcome.interaction_id == "20261225/1ae056a30013510b66a6a0"
    assert outcome.duration_seconds == pytest.approx(96.83)
    assert outcome.channel_provider == "exotel"


def test_metadata_we_sent_comes_back_so_a_call_can_be_matched_to_a_child():
    outcome = parse_webhook_payload(CONNECTED_PAYLOAD)

    assert outcome.metadata == {
        "child_name": "Aarav",
        "passage_id": "hindi_class3_baag",
    }


def test_an_unanswered_call_has_no_recording_to_score():
    outcome = parse_webhook_payload(NO_ANSWER_PAYLOAD)

    assert outcome.status == "no_answer"
    assert not outcome.connected
    assert not outcome.has_recording
    assert outcome.interaction_id is None
    assert outcome.duration_seconds is None
    assert "nobody answered" in outcome.describe()


def test_a_failed_call_keeps_the_provider_reason_for_the_teachers_list():
    outcome = parse_webhook_payload(FAILED_PAYLOAD)

    assert not outcome.has_recording
    assert outcome.failure_reason is not None
    assert "NDNC" in outcome.describe()


def test_a_status_sarvam_adds_later_is_kept_rather_than_rejected():
    payload = dict(NO_ANSWER_PAYLOAD, status="voicemail")

    outcome = parse_webhook_payload(payload)

    assert outcome.status == "voicemail"
    assert not outcome.has_recording


def test_a_payload_with_no_attempt_id_is_refused():
    with pytest.raises(VoiceAgentError, match="attempt_id"):
        parse_webhook_payload(dict(CONNECTED_PAYLOAD, attempt_id=""))


def test_a_payload_with_no_status_is_refused():
    with pytest.raises(VoiceAgentError, match="status"):
        parse_webhook_payload(dict(CONNECTED_PAYLOAD, status=None))


def test_the_outcome_json_carries_no_transcript_of_the_call():
    outcome = parse_webhook_payload(CONNECTED_PAYLOAD)

    written = json.dumps(outcome.to_dict(), ensure_ascii=False)

    assert "Aarav" in written  # the metadata we sent ourselves
    assert "interaction_transcript" not in written
    assert "one moment" not in written


# --------------------------------------------------------------------------
# Placing the call
# --------------------------------------------------------------------------


def test_placing_a_call_sends_the_documented_body(call_config):
    client = FakeClient(FakeResponse(payload={"attempt_id": "attempt-9"}))

    attempt_id = place_reading_call(
        call_config,
        to_number="+919876543210",
        agent_variables={"child_name": "Aarav", "page": "32"},
        webhook_url="https://abc.trycloudflare.com/call-webhook?token=secret",
        webhook_metadata={"child_name": "Aarav"},
        client=client,
    )

    assert attempt_id == "attempt-9"
    url, body = client.posts[0]
    assert url == (
        "https://apps.sarvam.ai/api/outbounds/v1/orgs/school-org"
        "/workspaces/class-3b/outbounds"
    )
    assert body["app_config"]["app_id"] == "paathshaam-reading-agent"
    assert body["app_config"]["app_version"] == 2
    assert body["app_config"]["connection_config"] == {
        "connection_id": "Sarvam-Vobiz-0f9a37e1",
        "agent_phone_number": "+918047168000",
    }
    assert body["app_config"]["agent_variables"] == {
        "child_name": "Aarav",
        "page": "32",
    }
    assert body["user_config"] == {"user_phone_number": "+919876543210"}
    assert body["webhook_config"]["metadata"] == {"child_name": "Aarav"}


def test_a_call_without_a_webhook_url_sends_no_webhook_config(call_config):
    client = FakeClient()

    place_reading_call(
        call_config,
        to_number="+919876543210",
        agent_variables={},
        client=client,
    )

    assert "webhook_config" not in client.posts[0][1]


def test_an_http_error_becomes_a_readable_message_with_no_key_in_it(call_config):
    client = FakeClient(FakeResponse(status_code=401, payload={"detail": "nope"}))

    with pytest.raises(VoiceAgentError) as raised:
        place_reading_call(
            call_config,
            to_number="+919876543210",
            agent_variables={},
            client=client,
        )

    message = str(raised.value)
    assert "SARVAM_API_KEY" in message
    assert "401" in message


def test_a_call_sarvam_accepts_without_an_attempt_id_is_an_error(call_config):
    client = FakeClient(FakeResponse(payload={}))

    with pytest.raises(VoiceAgentError, match="attempt_id"):
        place_reading_call(
            call_config,
            to_number="+919876543210",
            agent_variables={},
            client=client,
        )


# --------------------------------------------------------------------------
# Fetching the recording
# --------------------------------------------------------------------------


def test_the_recording_is_written_as_bytes_not_parsed_as_json(call_config, tmp_path):
    client = FakeClient(FakeResponse(content=b"RIFF....WAVEfake"))

    written = download_recording(
        call_config,
        "20261225/9f1c2a7e-4b3d",
        tmp_path / "call.wav",
        client=client,
    )

    assert written.read_bytes() == b"RIFF....WAVEfake"
    url, _ = client.gets[0]
    # The slash in the interaction id must not become another path segment.
    assert url.endswith("/recordings/20261225%2F9f1c2a7e-4b3d")
    assert "/analytics/v1/school-org/class-3b/paathshaam-reading-agent/" in url


def test_an_empty_recording_is_an_error_rather_than_an_empty_score(
    call_config, tmp_path
):
    client = FakeClient(FakeResponse(content=b""))

    with pytest.raises(VoiceAgentError, match="empty"):
        download_recording(
            call_config, "20261225/abc", tmp_path / "call.wav", client=client
        )


# --------------------------------------------------------------------------
# Finding the interaction without a webhook
# --------------------------------------------------------------------------


def test_an_interaction_is_matched_to_its_attempt_by_job_id():
    payload = {
        "interactions": [
            {"interaction_id": "20261225/other", "job_id": "attempt-1"},
            {"interaction_id": "20261225/ours", "job_id": "attempt-2"},
        ]
    }

    assert interaction_id_for_attempt(payload, "attempt-2") == "20261225/ours"
    assert interaction_id_for_attempt(payload, "attempt-3") is None


@pytest.mark.parametrize("key", ["interactions", "data", "items", "results"])
def test_the_interactions_list_is_found_under_any_of_the_usual_keys(key):
    payload = {key: [{"interaction_id": "20261225/ours", "job_id": "a1"}]}

    assert interaction_id_for_attempt(payload, "a1") == "20261225/ours"


def test_a_bare_list_of_interactions_also_works():
    payload = [{"interaction_id": "20261225/ours", "job_id": "a1"}]

    assert interaction_id_for_attempt(payload, "a1") == "20261225/ours"


def test_looking_an_attempt_up_asks_for_a_recent_window(call_config):
    client = FakeClient(
        FakeResponse(payload={"interactions": [{"interaction_id": "x/y", "job_id": "a"}]})
    )

    assert find_interaction_for_attempt(call_config, "a", client=client) == "x/y"

    url, params = client.gets[0]
    assert url.endswith("/paathshaam-reading-agent/interactions")
    assert params is not None
    assert params["start_datetime"] < params["end_datetime"]


# --------------------------------------------------------------------------
# The settings the call needs
# --------------------------------------------------------------------------

_CALL_ENV = {
    "SARVAM_ORG_ID": "school-org",
    "SARVAM_WORKSPACE_ID": "class-3b",
    "SARVAM_AGENT_ID": "reading-agent",
    "SARVAM_AGENT_VERSION": "2",
    "SARVAM_CONNECTION_ID": "conn-1",
    "SARVAM_AGENT_PHONE_NUMBER": "+918047168000",
}


def test_the_call_settings_are_read_from_the_environment(monkeypatch):
    for name, value in _CALL_ENV.items():
        monkeypatch.setenv(name, value)

    config = VoiceAgentConfig.from_env()

    assert config.app_id == "reading-agent"
    assert config.app_version == 2


def test_a_missing_setting_says_which_one_and_where_it_comes_from(monkeypatch):
    for name, value in _CALL_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("SARVAM_CONNECTION_ID")

    with pytest.raises(MissingCallConfig) as raised:
        VoiceAgentConfig.from_env()

    assert "SARVAM_CONNECTION_ID" in str(raised.value)
    assert "agent/README.md" in str(raised.value)


def test_a_draft_version_number_that_is_not_a_number_is_refused(monkeypatch):
    for name, value in _CALL_ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SARVAM_AGENT_VERSION", "draft")

    with pytest.raises(MissingCallConfig, match="whole number"):
        VoiceAgentConfig.from_env()

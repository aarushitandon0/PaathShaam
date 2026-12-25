"""The campaign request bodies and the campaign webhook payload.

All pure: the bodies are built and checked without a network call, and the
payloads are the ones from
https://docs.sarvam.ai/api-reference/campaigns/webhook-payload.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from paathshaam.campaign import (
    ALLOWED_END_TIME,
    ALLOWED_START_TIME,
    MAX_COHORT_USERS,
    CampaignCall,
    build_campaign_body,
    build_cohort_body,
    clean_cohort_name,
    describe_cohort_result,
    parse_campaign_webhook_payload,
)
from paathshaam.voice_agent import VoiceAgentConfig, VoiceAgentError


@pytest.fixture
def call_config() -> VoiceAgentConfig:
    return VoiceAgentConfig(
        org_id="org-1",
        workspace_id="ws-1",
        app_id="agent-abc",
        app_version=3,
        connection_id="conn-xyz",
        agent_phone_number="+918041234567",
    )


def test_the_campaign_body_carries_the_agent_the_time_and_the_retries(call_config):
    body = build_campaign_body(
        call_config,
        name="Paathshaam Class 3B page 32",
        start_at=datetime(2026, 12, 26, 19, 0),
        webhook_url="https://abc.trycloudflare.com/call-webhook?token=t",
    )

    app_config = body["app_config"]
    assert app_config["app_id"] == "agent-abc"
    assert app_config["app_version"] == 3
    assert body["start_timestamp"] == "2026-12-26T19:00:00"
    assert app_config["retry_config"]["retry_on"]["busy"]["enabled"] is True
    assert app_config["retry_config"]["retry_on"]["no_answer"]["enabled"] is True
    assert app_config["webhook_config"]["url"].endswith("token=t")


def test_a_campaign_ends_after_it_starts_and_inside_the_evening(call_config):
    """The window that keeps a call from ever going out at midnight."""
    body = build_campaign_body(
        call_config, name="n", start_at=datetime(2026, 12, 26, 19, 0)
    )

    start = datetime.fromisoformat(body["start_timestamp"])
    end = datetime.fromisoformat(body["end_timestamp"])
    assert (end - start).total_seconds() >= 120
    assert body["allowed_schedule"]["allowed_start_time"] == ALLOWED_START_TIME
    assert body["allowed_schedule"]["allowed_end_time"] == ALLOWED_END_TIME
    assert body["allowed_schedule"]["timezone"] == "Asia/Kolkata"


def test_a_campaign_that_would_end_too_soon_is_refused(call_config):
    with pytest.raises(ValueError, match="120 seconds"):
        build_campaign_body(
            call_config, name="n", start_at=datetime(2026, 12, 26, 19, 0), hours=0.01
        )


def test_a_cohort_carries_one_record_per_child_with_their_own_variables():
    calls = [
        CampaignCall(
            phone="+919876543210",
            user_identifier="7",
            app_variables={"child_name": "Aarav", "page": "32"},
            app_overrides={"initial_language_name": "Hindi"},
        )
    ]

    body = build_cohort_body("Class 3B page 32", calls)

    assert body["name"] == "Class 3B page 32"
    record = body["users"][0]
    assert record["user_phone_number"] == "+919876543210"
    # Ours, echoed back on every webhook: the child's id, not their name.
    assert record["user_identifier"] == "7"
    # The docs call this app_variables on a cohort, not agent_variables.
    assert record["app_variables"]["child_name"] == "Aarav"
    assert record["app_overrides"]["initial_language_name"] == "Hindi"


def test_an_empty_or_oversized_cohort_is_refused():
    with pytest.raises(ValueError, match="at least one"):
        build_cohort_body("x", [])

    too_many = [
        CampaignCall(phone="+91987654321", user_identifier=str(i), app_variables={})
        for i in range(MAX_COHORT_USERS + 1)
    ]
    with pytest.raises(ValueError, match="at most"):
        build_cohort_body("x", too_many)


def test_a_cohort_name_is_folded_to_what_the_api_accepts():
    assert clean_cohort_name("Class 3B · page 32!") == "Class 3B - page 32"
    assert clean_cohort_name("") == "cohort"
    assert len(clean_cohort_name("x" * 90)) == 50


# ---------------------------------------------------------------------------
# The webhook payload.
# ---------------------------------------------------------------------------


def test_a_connected_campaign_call_carries_the_interaction_to_score():
    outcome = parse_campaign_webhook_payload(
        {
            "attempt_id": "att-1",
            "campaign_id": "cmp-1",
            "cohort_id": "coh-1",
            "user_identifier": "7",
            "connectivity_status": "connected",
            "completion_status": "completed",
            "next_action_status": None,
            "interaction_id": "20261226/9f1c2a7e",
            "duration": 83,
            "retry_attempt": 0,
        }
    )

    assert outcome.connected is True
    assert outcome.has_recording is True
    assert outcome.interaction_id == "20261226/9f1c2a7e"
    assert outcome.user_identifier == "7"
    assert outcome.will_retry is False
    assert "83s" in outcome.describe()


def test_a_campaign_payload_with_a_retry_to_come_is_not_a_final_answer():
    """The teacher must not read "nobody answered" for a call that rings at 7:30."""
    outcome = parse_campaign_webhook_payload(
        {
            "attempt_id": "att-2",
            "campaign_id": "cmp-1",
            "user_identifier": "7",
            "connectivity_status": "no_answer",
            "completion_status": "failed",
            "next_action_status": "retry",
            "retry_attempt": 0,
        }
    )

    assert outcome.connected is False
    assert outcome.will_retry is True
    assert "try again" in outcome.describe()


def test_a_last_failed_attempt_is_a_final_answer():
    outcome = parse_campaign_webhook_payload(
        {
            "attempt_id": "att-3",
            "user_identifier": "7",
            "connectivity_status": "busy",
            "next_action_status": None,
            "retry_attempt": 2,
        }
    )

    assert outcome.will_retry is False
    assert "the line was busy" in outcome.describe()
    assert "try 3" in outcome.describe()


def test_a_payload_without_an_attempt_id_is_refused():
    with pytest.raises(VoiceAgentError, match="attempt_id"):
        parse_campaign_webhook_payload({"connectivity_status": "connected"})


def test_an_unknown_status_still_reaches_the_teachers_list():
    outcome = parse_campaign_webhook_payload(
        {"attempt_id": "att-4", "connectivity_status": "something_new"}
    )

    assert outcome.connectivity_status == "something_new"
    assert outcome.has_recording is False


def test_the_cohort_result_is_said_in_words():
    assert describe_cohort_result(
        {"status": "completed", "result": {"total_records": 4, "valid_records": 4}}
    ) == "4 of 4 numbers accepted by Sarvam"
    assert "1 rejected" in describe_cohort_result(
        {
            "status": "completed",
            "result": {"total_records": 4, "valid_records": 3, "rejected_records": 1},
        }
    )

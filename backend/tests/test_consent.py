"""The consent call, and the one rule it exists to keep.

    **Only an explicit yes is consent, and "stop" removes it for good.**

Everything here runs with no API key, no network and no phone: the webhook
payloads are the shapes from Sarvam's own docs, and the consent call is placed
through the same fake httpx client the Voice Agents tests use.
"""

from __future__ import annotations

import pytest

from paathshaam.consent import (
    CONSENT_NO,
    CONSENT_STOP,
    CONSENT_UNCLEAR,
    CONSENT_YES,
    asked_to_stop,
    normalise_answer,
    parent_turns,
    read_consent_answer,
)
from paathshaam.consent_call import (
    CONSENT_PURPOSE,
    consent_variables,
    handle_consent_outcome,
    is_consent_payload,
    request_consent,
    request_consent_for_class,
)
from paathshaam.store import (
    ConsentMissing,
    add_child,
    add_class,
    children_needing_consent,
    children_to_call,
    connect,
    consent_states,
    get_child,
    latest_consent_call,
    record_consent_answer,
    start_consent_call,
)
from paathshaam.voice_agent import VoiceAgentConfig, VoiceAgentError, parse_webhook_payload
from tests.test_voice_agent import FakeClient, FakeResponse

# ---------------------------------------------------------------------------
# The payloads, as the docs publish them.
# ---------------------------------------------------------------------------


def consent_payload(
    *,
    status: str = "connected",
    consent: str | None = "yes",
    transcript: list[dict] | None = None,
    attempt_id: str = "attempt-consent-1",
    child_id: str = "1",
) -> dict:
    """One instant-outbound webhook body for a consent call.

    ``final_agent_variables`` is where an agent's output variables arrive on
    this shape, and ``webhook_config.metadata`` is our own, echoed back.
    """
    variables = None
    if consent is not None:
        variables = {"consent": consent}
    return {
        "attempt_id": attempt_id,
        "status": status,
        "app_id": "paathshaam-consent-agent",
        "app_version": 1,
        "duration": 41.2 if status == "connected" else None,
        "interaction_id": "20261226/ab12cd" if status == "connected" else None,
        "failure_reason": None,
        "final_agent_variables": variables,
        "webhook_config": {
            "url": "https://abc.trycloudflare.com/call-webhook",
            "metadata": {
                "purpose": CONSENT_PURPOSE,
                "child_id": child_id,
                "consent_call_id": "1",
            },
        },
        "interaction_transcript": transcript,
    }


def answer_for(payload: dict):
    """Read a payload the way the webhook handler does."""
    outcome = parse_webhook_payload(payload)
    return read_consent_answer(
        payload, connected=outcome.connected, outcome_line=outcome.describe()
    )


# ---------------------------------------------------------------------------
# Only an explicit yes.
# ---------------------------------------------------------------------------


def test_an_explicit_yes_is_the_only_thing_that_is_consent():
    answer = answer_for(consent_payload(consent="yes"))

    assert answer.decision == CONSENT_YES
    assert answer.is_yes
    assert answer.source == "variable"


@pytest.mark.parametrize("value", ["no", "unclear", "maybe later", "", "NA"])
def test_anything_that_is_not_a_yes_leaves_consent_false(value):
    answer = answer_for(consent_payload(consent=value))

    assert not answer.is_yes
    assert answer.decision in (CONSENT_NO, CONSENT_UNCLEAR)


def test_a_call_nobody_answered_is_not_an_answer():
    answer = answer_for(consent_payload(status="no_answer", consent=None))

    assert answer.decision == CONSENT_UNCLEAR
    assert answer.source == "not_connected"
    assert "nobody answered" in answer.note


def test_a_connected_call_with_no_answer_at_all_is_unclear_not_yes():
    answer = answer_for(consent_payload(consent=None, transcript=None))

    assert answer.decision == CONSENT_UNCLEAR
    assert answer.source == "no_answer_given"


def test_the_agents_own_question_is_never_read_as_the_parents_answer():
    """The agent says "please say yes or no". That is not a yes."""
    payload = consent_payload(
        consent=None,
        transcript=[
            {"role": "agent", "en_text": "May we call? Please say yes or no."},
            {"role": "user", "en_text": "Hmm."},
        ],
    )

    assert answer_for(payload).decision == CONSENT_UNCLEAR


def test_a_clear_yes_in_the_transcript_stands_in_for_a_missing_variable():
    payload = consent_payload(
        consent=None,
        transcript=[
            {"role": "agent", "en_text": "May we call Aarav at seven?"},
            {"role": "user", "en_text": "Yes, that is fine."},
        ],
    )
    answer = answer_for(payload)

    assert answer.decision == CONSENT_YES
    assert answer.source == "transcript"


def test_a_no_beats_a_yes_in_the_same_turn():
    """"No, I don't want that" holds both words; the safe reading wins."""
    payload = consent_payload(
        consent=None,
        transcript=[{"role": "user", "en_text": "No, yes I mean no, not interested."}],
    )

    assert answer_for(payload).decision == CONSENT_NO


def test_the_variable_is_believed_over_the_transcript():
    payload = consent_payload(
        consent="no",
        transcript=[{"role": "user", "en_text": "Yes."}],
    )

    assert answer_for(payload).decision == CONSENT_NO


@pytest.mark.parametrize(
    "spelling", ["yes", "YES", "Haan", "हाँ", "true", "agreed"]
)
def test_the_obvious_spellings_of_yes_are_read_as_yes(spelling):
    assert normalise_answer(spelling) == CONSENT_YES


def test_a_value_that_says_nothing_is_not_an_answer():
    assert normalise_answer(None) is None
    assert normalise_answer("   ") is None
    assert normalise_answer("call_step: IDENTITY VERIFIED") is None


def test_only_the_parents_turns_are_read():
    transcript = [
        {"role": "agent", "en_text": "Yes?"},
        {"role": "user", "en_text": "Who is this?"},
    ]

    assert parent_turns(transcript) == ["who is this?"]
    assert parent_turns(None) == []


# ---------------------------------------------------------------------------
# Stop.
# ---------------------------------------------------------------------------


def test_stop_said_on_a_consent_call_is_a_stop_not_a_no():
    payload = consent_payload(
        consent=None,
        transcript=[{"role": "user", "en_text": "Please do not call us again."}],
    )

    assert answer_for(payload).decision == CONSENT_STOP


def test_stop_in_an_output_variable_is_a_stop():
    assert answer_for(consent_payload(consent="stop")).decision == CONSENT_STOP


def test_stop_is_read_on_a_reading_call_too():
    """A family can say it on any call, not only a consent call."""
    assert asked_to_stop(
        [{"role": "user", "en_text": "Stop calling, remove my number."}]
    )
    assert not asked_to_stop([{"role": "user", "en_text": "He has finished."}])


def test_a_stop_wins_even_when_the_agent_recorded_a_yes():
    payload = consent_payload(
        consent="yes",
        transcript=[{"role": "user", "en_text": "Actually, stop calling us."}],
    )

    assert answer_for(payload).decision == CONSENT_STOP


# ---------------------------------------------------------------------------
# What the store does with an answer.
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
    return add_class(
        db,
        name="Class 3B",
        class_number=3,
        section="B",
        teacher_name="Sunita madam",
        school_name="Zilla Parishad School",
    )


@pytest.fixture
def child_id(db, class_id) -> int:
    return add_child(
        db, class_id=class_id, name="Aarav", parent_phone="+919000000001"
    )


def test_a_yes_sets_the_flag_with_the_time_it_was_given(db, child_id, class_id):
    record_consent_answer(
        db, child_id, decision="yes", source="variable", note="the parent said yes"
    )
    child = get_child(db, child_id)

    assert child.consent
    assert child.consent_at  # the date and time are stored
    assert child.consent_note == "the parent said yes"
    assert [c.id for c in children_to_call(db, class_id)] == [child_id]


@pytest.mark.parametrize("decision", ["no", "unclear"])
def test_anything_but_a_yes_leaves_the_child_off_every_call_list(
    db, child_id, class_id, decision
):
    record_consent_answer(db, child_id, decision=decision, source="variable")

    assert not get_child(db, child_id).consent
    assert children_to_call(db, class_id) == []


def test_an_unclear_answer_does_not_take_an_older_yes_away(db, child_id):
    record_consent_answer(db, child_id, decision="yes")
    record_consent_answer(db, child_id, decision="unclear", note="a bad line")

    assert get_child(db, child_id).consent


def test_an_explicit_no_does_take_an_older_yes_away(db, child_id):
    record_consent_answer(db, child_id, decision="yes")
    record_consent_answer(db, child_id, decision="no", note="the parent said no")

    assert not get_child(db, child_id).consent


def test_stop_removes_consent_from_every_child_on_that_number(db, class_id):
    shared = "+919000000009"
    first = add_child(
        db, class_id=class_id, name="Aarav", parent_phone=shared, consent=True
    )
    second = add_child(
        db, class_id=class_id, name="Anita", parent_phone=shared, consent=True
    )

    record_consent_answer(db, first, decision="stop", note="they asked us to stop")

    assert not get_child(db, first).consent
    assert not get_child(db, second).consent
    assert get_child(db, second).stopped
    assert children_to_call(db, class_id) == []


def test_a_stopped_family_is_never_asked_again(db, child_id):
    record_consent_answer(db, child_id, decision="stop")

    with pytest.raises(ConsentMissing):
        start_consent_call(db, child_id)


def test_only_the_unanswered_are_asked_again(db, class_id):
    said_yes = add_child(
        db, class_id=class_id, name="Diya", parent_phone="+919000000002", consent=True
    )
    never_asked = add_child(
        db, class_id=class_id, name="Kabir", parent_phone="+919000000003"
    )
    said_stop = add_child(
        db, class_id=class_id, name="Meera", parent_phone="+919000000004"
    )
    record_consent_answer(db, said_stop, decision="stop")

    to_ask = [child.id for child in children_needing_consent(db, class_id)]

    assert never_asked in to_ask
    assert said_yes not in to_ask
    assert said_stop not in to_ask


def test_the_class_list_can_say_asked_and_waiting(db, child_id, class_id):
    start_consent_call(db, child_id, attempt_id="attempt-1")

    states = consent_states(db, class_id)

    assert states[child_id]["answer"] == "asked"
    assert states[child_id]["answered_at"] is None


# ---------------------------------------------------------------------------
# Placing the call.
# ---------------------------------------------------------------------------


@pytest.fixture
def consent_config() -> VoiceAgentConfig:
    """The shared settings with the **consent** agent in place of the reader."""
    return VoiceAgentConfig(
        org_id="school-org",
        workspace_id="class-3b",
        app_id="paathshaam-consent-agent",
        app_version=1,
        connection_id="Sarvam-Vobiz-0f9a37e1",
        agent_phone_number="+918047168000",
    )


def test_a_consent_call_says_who_is_calling_and_when_the_child_is_called(
    db, child_id, class_id
):
    from paathshaam.store import get_class

    variables = consent_variables(
        get_child(db, child_id), get_class(db, class_id), call_time="19:00"
    )

    assert variables == {
        "child_name": "Aarav",
        "teacher_name": "Sunita madam",
        "school_name": "Zilla Parishad School",
        "call_time": "19:00",
    }


def test_placing_a_consent_call_sends_the_consent_agent_and_our_own_metadata(
    db, child_id, consent_config
):
    client = FakeClient(FakeResponse(payload={"attempt_id": "attempt-consent-1"}))

    placed = request_consent(
        db,
        child_id,
        config=consent_config,
        webhook_url="https://abc.trycloudflare.com/call-webhook?token=s3cret",
        call_time="19:00",
        client=client,
    )

    url, body = client.posts[0]
    assert "/outbounds" in url
    assert body["app_config"]["app_id"] == "paathshaam-consent-agent"
    assert body["app_config"]["app_version"] == 1
    assert body["app_config"]["agent_variables"]["child_name"] == "Aarav"
    assert body["webhook_config"]["metadata"]["purpose"] == CONSENT_PURPOSE
    assert body["webhook_config"]["metadata"]["child_id"] == str(child_id)
    assert placed.attempt_id == "attempt-consent-1"
    # Placed, but nothing is recorded: the flag waits for the parent's answer.
    assert not get_child(db, child_id).consent
    assert latest_consent_call(db, child_id)["answer"] == "asked"


def test_a_consent_call_that_could_not_be_placed_does_not_sit_there_as_asked(
    db, child_id, consent_config
):
    client = FakeClient(FakeResponse(status_code=502))

    with pytest.raises(VoiceAgentError):
        request_consent(
            db, child_id, config=consent_config, webhook_url="https://x/", client=client
        )

    assert latest_consent_call(db, child_id)["answer"] == "unclear"


def test_asking_the_whole_class_skips_everyone_who_has_answered(
    db, class_id, child_id, consent_config
):
    add_child(
        db, class_id=class_id, name="Diya", parent_phone="+919000000002", consent=True
    )
    client = FakeClient(FakeResponse(payload={"attempt_id": "attempt-consent-1"}))

    placed, problems = request_consent_for_class(
        db, class_id, config=consent_config, webhook_url="https://x/", client=client
    )

    assert [call.child_name for call in placed] == ["Aarav"]
    assert problems == []


# ---------------------------------------------------------------------------
# From the webhook to the flag.
# ---------------------------------------------------------------------------


def test_a_consent_webhook_is_told_apart_from_a_reading_one():
    from tests.test_voice_agent import CONNECTED_PAYLOAD

    assert is_consent_payload(consent_payload())
    assert not is_consent_payload(CONNECTED_PAYLOAD)


def test_a_yes_arriving_at_the_webhook_puts_the_child_on_the_call_list(
    db, child_id, class_id
):
    start_consent_call(db, child_id, attempt_id="attempt-consent-1")
    payload = consent_payload(consent="yes", child_id=str(child_id))

    line = handle_consent_outcome(db, payload, parse_webhook_payload(payload))

    assert "yes" in line
    assert get_child(db, child_id).consent
    assert [c.id for c in children_to_call(db, class_id)] == [child_id]


def test_an_unclear_answer_arriving_at_the_webhook_calls_nobody(
    db, child_id, class_id
):
    start_consent_call(db, child_id, attempt_id="attempt-consent-1")
    payload = consent_payload(consent="unclear", child_id=str(child_id))

    handle_consent_outcome(db, payload, parse_webhook_payload(payload))

    assert not get_child(db, child_id).consent
    assert children_to_call(db, class_id) == []
    assert latest_consent_call(db, child_id)["answer"] == "unclear"


def test_a_stop_arriving_at_the_webhook_stops_the_family_for_good(db, child_id):
    record_consent_answer(db, child_id, decision="yes")
    payload = consent_payload(
        consent=None,
        child_id=str(child_id),
        transcript=[{"role": "user", "en_text": "Do not call us again."}],
    )

    handle_consent_outcome(db, payload, parse_webhook_payload(payload))
    child = get_child(db, child_id)

    assert child.stopped
    assert not child.consent


def test_a_consent_webhook_for_nobody_is_ignored_rather_than_guessed(db):
    payload = consent_payload(child_id="404")

    line = handle_consent_outcome(db, payload, parse_webhook_payload(payload))

    assert "ignored" in line

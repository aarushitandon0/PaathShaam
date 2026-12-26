"""The consent call: one short call that asks a parent for a yes or a no.

This is the call that has to happen before Paathshaam may ring a family at all,
and it is deliberately a **separate agent** from the reading agent: a different
script, a different set of variables, and one job only.  ``agent/consent_agent.yaml``
is what it says; ``agent/README.md`` says how to put it into the dashboard.

What the agent says, in the family's own language, in this order:

1. Who is calling - the teacher's name and the school's name.
2. Two short sentences: their child will get a call at 7 in the evening to read
   one page of their textbook aloud, and the recording is scored and then
   deleted.
3. One question: may we call?  A clear yes or a clear no.

How the answer comes back, from the docs read on 26 Dec 2026:

* https://docs.sarvam.ai/voice-agents/build/variables-personalization - an agent
  declares **output variables** with a data type and an extraction prompt, and
  they are filled in by the LLM after the call from the conversation.  The
  consent agent declares one Enum output variable, ``consent``, whose allowed
  values are ``yes``, ``no`` and ``unclear``.
* https://docs.sarvam.ai/api-reference/instant-outbound/webhook-payload - the
  webhook for the attempt carries ``final_agent_variables``, which is where that
  variable arrives, plus ``interaction_transcript`` as the fallback.
* https://docs.sarvam.ai/api-reference/analytics/interactions - the same
  variables are on the interaction as ``agent_variables``, which is how an
  answer can still be recovered when the webhook never arrived.

Consent calls go out as **instant outbound**, not as a campaign: there are a
handful of them, the teacher presses the button and wants the phone to ring, and
each call's webhook carries the ``child_id`` we put in its metadata.  Nothing
about a consent call is retried automatically - a family that did not pick up is
simply still unasked, and the teacher can ask again.

:mod:`paathshaam.consent` holds the rule itself, and nothing in this module
decides anything: it places calls, and it writes down what that module read.
Nothing from the conversation is stored.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from dataclasses import dataclass, replace
from typing import Any

from .consent import ConsentAnswer, read_consent_answer
from .config import ScoringConfig, load_env
from .normalize import call_language_name
from .store import (
    Child,
    SchoolClass,
    StoreError,
    children_needing_consent,
    consent_call_for_attempt,
    get_child,
    get_class,
    record_consent_answer,
    set_consent_attempt,
    start_consent_call,
)
from .voice_agent import (
    CallOutcome,
    MissingCallConfig,
    VoiceAgentConfig,
    VoiceAgentError,
    place_instant_call,
)

#: What goes in ``webhook_config.metadata`` so an arriving payload is known to
#: be a consent call and not a reading.
CONSENT_PURPOSE = "consent"

#: The variables the consent agent's prompt reads.  These are the names the
#: agent config in ``agent/consent_agent.yaml`` must declare as input variables.
CONSENT_VARIABLES = (
    "child_name",
    "teacher_name",
    "school_name",
    "call_time",
)


@dataclass(frozen=True)
class ConsentCallPlaced:
    """One consent call that is now ringing."""

    child_id: int
    child_name: str
    attempt_id: str
    consent_call_id: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "child_id": self.child_id,
            "child_name": self.child_name,
            "attempt_id": self.attempt_id,
            "consent_call_id": self.consent_call_id,
        }


def consent_agent_config(base: VoiceAgentConfig | None = None) -> VoiceAgentConfig:
    """The Voice Agents settings with the **consent** agent in place of the reader.

    The org, the workspace, the telephony connection and the number the family
    sees are the school's own and are shared; only the agent and its committed
    version differ, so they have their own two settings in ``.env``.
    """
    load_env()
    base = base or VoiceAgentConfig.from_env()
    agent_id = os.environ.get("SARVAM_CONSENT_AGENT_ID", "").strip()
    raw_version = os.environ.get("SARVAM_CONSENT_AGENT_VERSION", "").strip()
    if not agent_id or not raw_version:
        missing = [
            name
            for name, value in {
                "SARVAM_CONSENT_AGENT_ID": agent_id,
                "SARVAM_CONSENT_AGENT_VERSION": raw_version,
            }.items()
            if not value
        ]
        raise MissingCallConfig(
            "these are not set in .env: "
            + ", ".join(missing)
            + ". The consent call runs on its own agent, built from "
            "agent/consent_agent.yaml; agent/README.md says how to create it "
            "and commit a version."
        )
    try:
        version = int(raw_version)
    except ValueError as exc:
        raise MissingCallConfig(
            f"SARVAM_CONSENT_AGENT_VERSION must be a whole number, got "
            f"{raw_version!r}"
        ) from exc
    return replace(base, app_id=agent_id, app_version=version)


def consent_variables(
    child: Child,
    school_class: SchoolClass,
    *,
    call_time: str = "",
) -> dict[str, str]:
    """What this family's consent call says about itself.

    ``call_time`` is the hour the evening calls go out, said as the agent will
    say it, so a school that calls at half past six is not promised seven.
    """
    return {
        "child_name": child.name,
        "teacher_name": school_class.teacher_name or "your teacher",
        "school_name": school_class.school_name or "the school",
        "call_time": call_time or ScoringConfig.from_env().default_call_time,
    }


def language_name(language_code: str) -> str | None:
    """The language name ``app_overrides.initial_language_name`` wants.

    The override takes a name such as "Hindi", not a BCP-47 code.  The ten
    Indian languages plus English Paathshaam can run in are in
    :data:`paathshaam.normalize.CALL_LANGUAGE_NAMES`.
    """
    return call_language_name(language_code)


def request_consent(
    connection: sqlite3.Connection,
    child_id: int,
    *,
    config: VoiceAgentConfig,
    webhook_url: str | None = None,
    call_time: str = "",
    client: Any | None = None,
) -> ConsentCallPlaced:
    """Call one parent and ask for consent.  Returns the attempt.

    The consent-call row is opened **before** the call is placed, so a webhook
    that arrives while this function is still returning still finds its child.
    A family that has asked us to stop is refused here, as everywhere else.
    """
    child = get_child(connection, child_id)
    school_class = get_class(connection, child.class_id)
    consent_call_id = start_consent_call(connection, child_id)

    try:
        attempt_id = place_instant_call(
            config,
            to_number=child.parent_phone,
            agent_variables=consent_variables(
                child, school_class, call_time=call_time
            ),
            webhook_url=webhook_url,
            webhook_metadata={
                "purpose": CONSENT_PURPOSE,
                "child_id": str(child.id),
                "consent_call_id": str(consent_call_id),
            },
            initial_language_name=language_name(child.language_code),
            client=client,
        )
    except VoiceAgentError:
        # The call never went out, so the row must not sit there saying "asked".
        record_consent_answer(
            connection,
            child_id,
            decision="unclear",
            source="not_connected",
            note="the consent call could not be placed at all",
        )
        raise

    set_consent_attempt(connection, consent_call_id, attempt_id)
    return ConsentCallPlaced(
        child_id=child.id,
        child_name=child.name,
        attempt_id=attempt_id,
        consent_call_id=consent_call_id,
    )


def request_consent_for_class(
    connection: sqlite3.Connection,
    class_id: int,
    *,
    config: VoiceAgentConfig,
    webhook_url: str | None = None,
    call_time: str = "",
    client: Any | None = None,
) -> tuple[list[ConsentCallPlaced], list[str]]:
    """Ask everyone in the class who has not answered yet.

    Returns the calls placed and one line per family that could not be called,
    so one bad number does not stop the other thirty-nine.
    """
    placed: list[ConsentCallPlaced] = []
    problems: list[str] = []
    for child in children_needing_consent(connection, class_id):
        try:
            placed.append(
                request_consent(
                    connection,
                    child.id,
                    config=config,
                    webhook_url=webhook_url,
                    call_time=call_time,
                    client=client,
                )
            )
        except (VoiceAgentError, StoreError) as exc:
            problems.append(f"{child.name}: {exc}")
    return placed, problems


def is_consent_payload(payload: dict[str, Any]) -> bool:
    """Whether this webhook is a consent call rather than a reading.

    Read from the metadata we handed Sarvam ourselves, which both payload
    shapes echo back - the instant-outbound one under ``webhook_config``, the
    campaign one flat.
    """
    for metadata in (
        (payload.get("webhook_config") or {}).get("metadata"),
        payload.get("metadata"),
    ):
        if isinstance(metadata, dict) and metadata.get("purpose") == CONSENT_PURPOSE:
            return True
    return False


def handle_consent_outcome(
    connection: sqlite3.Connection,
    payload: dict[str, Any],
    outcome: CallOutcome,
) -> str:
    """One finished consent call, from webhook to a flag in the store.

    Returns a line for the log.  The decision itself is
    :func:`paathshaam.consent.read_consent_answer`'s; this only finds the child
    and writes down what it said.
    """
    child_id = _child_for_outcome(connection, payload, outcome)
    if child_id is None:
        return (
            f"no consent call matches attempt {outcome.attempt_id}; it was "
            "ignored"
        )

    answer: ConsentAnswer = read_consent_answer(
        payload,
        connected=outcome.connected,
        outcome_line=outcome.describe(),
    )
    record_consent_answer(
        connection,
        child_id,
        decision=answer.decision,
        source=answer.source,
        note=answer.note,
        attempt_id=outcome.attempt_id,
        call_status=outcome.status,
    )
    return f"child {child_id}: consent {answer.decision} - {answer.note}"


def _child_for_outcome(
    connection: sqlite3.Connection,
    payload: dict[str, Any],
    outcome: CallOutcome,
) -> int | None:
    """Which child this consent webhook is about: our metadata, then the attempt."""
    metadata = outcome.metadata or {}
    raw = str(metadata.get("child_id") or "")
    if raw.isdigit():
        try:
            return get_child(connection, int(raw)).id
        except StoreError:
            # A payload naming a child this register has never heard of is
            # ignored, not guessed at: it is not ours.
            pass
    row = consent_call_for_attempt(connection, outcome.attempt_id)
    return None if row is None else int(row["child_id"])


# ---------------------------------------------------------------------------
# The command line, for asking one family without the teacher's page.
# ---------------------------------------------------------------------------


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m paathshaam.consent_call",
        description=(
            "Ask one parent, or everyone in a class who has not answered, for "
            "consent to call their child in the evening."
        ),
    )
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--child", type=int, help="one child's id")
    target.add_argument(
        "--class-id", type=int, help="every child in this class who has not answered"
    )
    parser.add_argument(
        "--webhook-url",
        default="",
        help=(
            "the public address of the server running paathshaam.api, including "
            "/call-webhook and its token; without it the answer cannot reach us"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="list who would be called and place no call at all",
    )
    args = parser.parse_args(argv)

    from .store import connect, list_children  # local: keeps import cost off tests

    connection = connect()
    try:
        if args.dry_run:
            if args.child:
                child = get_child(connection, args.child)
                print(f"would ask {child.name}")
            else:
                for child in children_needing_consent(connection, args.class_id):
                    print(f"would ask {child.name}")
                asked = [
                    c for c in list_children(connection, args.class_id) if c.consent
                ]
                print(f"{len(asked)} have already said yes")
            return 0

        if not args.webhook_url:
            print(
                "no --webhook-url: the call would go out but the parent's "
                "answer could not reach us, so nothing would be recorded. "
                "Start a tunnel and pass its /call-webhook address with the "
                "token, as agent/README.md shows.",
                file=sys.stderr,
            )
            return 2

        config = consent_agent_config()
        if args.child:
            placed = [
                request_consent(
                    connection,
                    args.child,
                    config=config,
                    webhook_url=args.webhook_url,
                )
            ]
            problems: list[str] = []
        else:
            placed, problems = request_consent_for_class(
                connection,
                args.class_id,
                config=config,
                webhook_url=args.webhook_url,
            )
        for call in placed:
            print(f"calling {call.child_name} (attempt {call.attempt_id})")
        for problem in problems:
            print(f"not called - {problem}", file=sys.stderr)
        print(
            f"\n{len(placed)} consent call(s) placed. Each answer arrives at the "
            "webhook; nothing is recorded until it does."
        )
        return 0
    except (MissingCallConfig, StoreError, VoiceAgentError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        connection.close()


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(_main())


__all__ = [
    "CONSENT_PURPOSE",
    "CONSENT_VARIABLES",
    "ConsentCallPlaced",
    "consent_agent_config",
    "consent_variables",
    "handle_consent_outcome",
    "is_consent_payload",
    "request_consent",
    "request_consent_for_class",
]

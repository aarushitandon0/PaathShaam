"""Sarvam Voice Agents campaigns: one campaign for a whole class's evening.

One campaign per class per evening, with one cohort holding that class's
consented children, is a much better fit for Paathshaam than a loop of instant
outbound calls: the retries for a busy or unanswered line are Sarvam's job
rather than ours, the dialling rate is capped so a four-child class and a
forty-child class behave the same, and the allowed-hours window keeps a call
from ever going out at midnight because a server was late.

Verified against the Sarvam docs read on 26 Dec 2026:

* https://docs.sarvam.ai/voice-agents/api/introduction - every Voice Agents
  service authenticates with an **``X-API-Key``** header, and campaigns and
  cohorts live under ``https://apps.sarvam.ai/api/scheduling`` with paths of the
  form ``/v1/orgs/{org_id}/workspaces/{workspace_id}/...``.
* https://docs.sarvam.ai/api-reference/campaigns/create -
  ``POST /scheduling/v1/orgs/{org_id}/workspaces/{workspace_id}/campaigns``
  takes ``name``, ``app_config``, ``start_timestamp``, ``end_timestamp`` (which
  must be between 120 seconds and 400 days after the start) and
  ``allowed_schedule``, and returns ``{"campaign_id", "status", ...}``.  The
  campaign is created in ``scheduled`` status and **starts by itself when
  ``start_timestamp`` is reached**; there is no documented "start now" call.
  ``app_config`` carries ``app_id``, ``app_version``, ``attempts_per_second``,
  ``connection_configs``, ``retry_config`` and an optional ``webhook_config``.
* https://docs.sarvam.ai/api-reference/campaigns/cohorts/stream -
  ``POST .../campaigns/{campaign_id}/cohorts/stream`` takes ``name`` and up to
  **1000** ``users``, each ``{user_phone_number, user_identifier,
  app_variables, app_overrides}``.  Note the name: a cohort's per-contact
  variables are ``app_variables``, where an instant outbound call's are
  ``agent_variables``.  The upload is processed asynchronously, so the cohort's
  status has to be polled until it is ``completed`` or ``failed``.
* https://docs.sarvam.ai/api-reference/campaigns/webhook-payload - a campaign's
  webhook payload is **not** the instant-outbound one.  It has no single
  ``status``: a call's outcome is ``connectivity_status`` (``connected``,
  ``busy``, ``no_answer``, ``failed`` or null), with ``completion_status``,
  ``retry_attempt``, ``next_action_status``, ``campaign_id``, ``cohort_id``,
  ``user_identifier`` and a flat ``metadata``.  ``next_action_status`` says
  whether Sarvam will try this family again, which is what keeps the teacher's
  list from saying "nobody answered" while a retry is still to come.
  An inline ``webhook_config.url`` delivery is **not signed**; only a stored
  webhook config is, with ``Sarvam-Signature`` and ``Sarvam-Timestamp``.

One thing the docs did not settle: the create-campaign page types each entry of
``connection_configs`` as ``{connection_id, agent_phone_number}`` in its field
table, but its own worked example sends ``{connection_id, phone_numbers: [...],
weight}``.  Both are sent here - the keys are additive and a field table and a
worked example disagreeing is the API's problem, not the teacher's - and
``agent/README.md`` records it so the owner can drop whichever half turns out
to be ignored.

Nothing here logs or returns the API key.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from .voice_agent import (
    VoiceAgentConfig,
    VoiceAgentError,
    _client,
    _describe_http_error,
)

#: Campaigns and cohorts, per the Voice Agents API introduction.
SCHEDULING_BASE_URL = "https://apps.sarvam.ai/api/scheduling"

#: Dials per second.  A class is tens of children, not thousands, and a whole
#: village answering at once is worse than a minute's wait, so this is slow on
#: purpose: four children go out over about eight seconds.
DEFAULT_ATTEMPTS_PER_SECOND = 0.5

#: Sarvam retries a busy or unanswered line itself.  PROJECT.md asks for 7:30
#: and 8 pm after a 7 pm call, which is two retries thirty minutes apart.
DEFAULT_MAX_RETRIES = 2
DEFAULT_RETRY_INTERVAL_MINUTES = 30

#: A reading call that lasted under this long did not contain a reading, so it
#: is worth another try: the phone was picked up and put down, or handed over
#: and lost.
SHORT_CALL_SECONDS = 25

#: The window a school may call a family in.  Nothing goes out before the
#: evening meal or after a child's bedtime, whatever a server thinks the time is.
ALLOWED_START_TIME = "18:00"
ALLOWED_END_TIME = "20:30"
ALLOWED_DAYS = (
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
    "Sunday",
)
TIMEZONE = "Asia/Kolkata"

#: The campaign must end at least 120 seconds after it starts, and tonight's
#: calling is over long before this.
DEFAULT_CAMPAIGN_HOURS = 3.0

#: A cohort takes at most 1000 contacts per request.
MAX_COHORT_USERS = 1000

#: Cohort upload statuses.
COHORT_COMPLETED = "completed"
COHORT_FAILED = "failed"


@dataclass(frozen=True)
class CampaignCall:
    """One family's place in tonight's cohort."""

    phone: str
    #: Ours, echoed back on every webhook, so an outcome finds its child again.
    #: The child's database id, as a string - not their name.
    user_identifier: str
    #: The per-call detail the agent's prompt reads out.
    app_variables: dict[str, str]
    #: ``initial_language_name`` and friends, when a family's language differs
    #: from the agent's default.
    app_overrides: dict[str, str] | None = None

    def to_user_record(self) -> dict[str, Any]:
        record: dict[str, Any] = {
            "user_phone_number": self.phone,
            "user_identifier": self.user_identifier,
            "app_variables": {k: str(v) for k, v in self.app_variables.items()},
        }
        if self.app_overrides:
            record["app_overrides"] = self.app_overrides
        return record


@dataclass(frozen=True)
class CampaignOutcome:
    """What a campaign webhook said about one attempt for one family.

    The campaign payload's shape, not the instant-outbound one: the outcome of
    the call is ``connectivity_status``, and ``next_action_status`` says whether
    Sarvam is going to try this family again.
    """

    attempt_id: str
    campaign_id: str | None
    cohort_id: str | None
    #: Ours: the child's id as a string.
    user_identifier: str | None
    connectivity_status: str | None
    completion_status: str | None
    next_action_status: str | None
    interaction_id: str | None = None
    duration_seconds: float | None = None
    failure_reason: str | None = None
    retry_attempt: int = 0
    metadata: dict[str, Any] | None = None

    @property
    def connected(self) -> bool:
        return self.connectivity_status == "connected"

    @property
    def has_recording(self) -> bool:
        return self.connected and bool(self.interaction_id)

    @property
    def will_retry(self) -> bool:
        """Whether Sarvam is going to call this family again tonight.

        While this is true the teacher's list must not say the child was not
        reached: the evening is not over for them yet.
        """
        return bool(self.next_action_status)

    def describe(self) -> str:
        """One line a teacher can read."""
        if self.connected:
            length = (
                "unknown length"
                if self.duration_seconds is None
                else f"{self.duration_seconds:.0f}s"
            )
            text = f"the call connected and lasted {length}"
        else:
            reasons = {
                "no_answer": "nobody answered",
                "busy": "the line was busy",
                "failed": "the call could not be placed",
                None: "the call did not connect",
            }
            text = reasons.get(
                self.connectivity_status,
                f"the call ended as {self.connectivity_status!r}",
            )
            if self.failure_reason:
                text += f" ({self.failure_reason})"
        if self.retry_attempt:
            text += f", on try {self.retry_attempt + 1}"
        if self.will_retry:
            text += "; Sarvam will try again"
        return text

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "campaign_id": self.campaign_id,
            "cohort_id": self.cohort_id,
            "user_identifier": self.user_identifier,
            "connectivity_status": self.connectivity_status,
            "completion_status": self.completion_status,
            "next_action_status": self.next_action_status,
            "interaction_id": self.interaction_id,
            "duration_seconds": self.duration_seconds,
            "failure_reason": self.failure_reason,
            "retry_attempt": self.retry_attempt,
            "will_retry": self.will_retry,
        }


def parse_campaign_webhook_payload(payload: dict[str, Any]) -> CampaignOutcome:
    """Read a campaign webhook payload. Pure, so it is unit tested with no key.

    An unknown ``connectivity_status`` is kept as it is rather than rejected, so
    a status Sarvam adds later still reaches the teacher's list.
    """
    attempt_id = str(payload.get("attempt_id") or "").strip()
    if not attempt_id:
        raise VoiceAgentError("the campaign webhook payload has no attempt_id")

    duration = payload.get("duration")
    retry_attempt = payload.get("retry_attempt") or 0
    metadata = payload.get("metadata")

    return CampaignOutcome(
        attempt_id=attempt_id,
        campaign_id=(payload.get("campaign_id") or None),
        cohort_id=(payload.get("cohort_id") or None),
        user_identifier=(payload.get("user_identifier") or None),
        connectivity_status=(payload.get("connectivity_status") or None),
        completion_status=(payload.get("completion_status") or None),
        next_action_status=(payload.get("next_action_status") or None),
        interaction_id=(payload.get("interaction_id") or None),
        duration_seconds=None if duration is None else float(duration),
        failure_reason=(payload.get("failure_reason") or None),
        retry_attempt=int(retry_attempt),
        metadata=metadata if isinstance(metadata, dict) else None,
    )


def build_campaign_body(
    config: VoiceAgentConfig,
    *,
    name: str,
    start_at: datetime,
    webhook_url: str | None = None,
    webhook_metadata: dict[str, Any] | None = None,
    attempts_per_second: float = DEFAULT_ATTEMPTS_PER_SECOND,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_interval_minutes: int = DEFAULT_RETRY_INTERVAL_MINUTES,
    hours: float = DEFAULT_CAMPAIGN_HOURS,
    description: str = "",
) -> dict[str, Any]:
    """The create-campaign request body. Pure, so the shape is unit tested.

    ``start_at`` is when the first call goes out. It is sent as given, with its
    offset if it has one, since the campaign's own ``allowed_schedule`` is in
    ``Asia/Kolkata``.
    """
    if not 0.1 <= attempts_per_second <= 500:
        raise ValueError("attempts_per_second must be between 0.1 and 500")
    if not 0 <= max_retries <= 20:
        raise ValueError("max_retries must be between 0 and 20")
    if hours * 3600 < 120:
        raise ValueError(
            "a campaign must end at least 120 seconds after it starts"
        )

    end_at = start_at + timedelta(hours=hours)
    app_config: dict[str, Any] = {
        "app_id": config.app_id,
        "app_type": "agent",
        "app_version": config.app_version,
        "attempts_per_second": attempts_per_second,
        "connection_configs": [
            {
                "connection_id": config.connection_id,
                # The field table and the worked example on the create-campaign
                # page disagree about this entry's shape, so both spellings of
                # the number go out; see this module's docstring.
                "agent_phone_number": config.agent_phone_number,
                "phone_numbers": [config.agent_phone_number],
                "weight": 1,
            }
        ],
        "retry_config": {
            "max_retries": max_retries,
            "retry_interval_minutes": retry_interval_minutes,
            "retry_on": {
                "busy": {"enabled": True},
                "no_answer": {"enabled": True},
                # A ten-second call is a phone picked up and put down, not a
                # child reading a page.
                "short_duration": {
                    "enabled": True,
                    "threshold_seconds": SHORT_CALL_SECONDS,
                },
                # A line that failed is usually the network, not a refusal.
                "failed": {"enabled": True},
            },
        },
    }
    if webhook_url:
        app_config["webhook_config"] = {"url": webhook_url}
        if webhook_metadata:
            app_config["webhook_config"]["metadata"] = webhook_metadata

    body: dict[str, Any] = {
        "name": name[:100],
        "app_config": app_config,
        "start_timestamp": start_at.isoformat(),
        "end_timestamp": end_at.isoformat(),
        "allowed_schedule": {
            "allowed_start_time": ALLOWED_START_TIME,
            "allowed_end_time": ALLOWED_END_TIME,
            "allowed_days": list(ALLOWED_DAYS),
            "timezone": TIMEZONE,
        },
    }
    if description:
        body["description"] = description[:150]
    return body


def build_cohort_body(name: str, calls: list[CampaignCall]) -> dict[str, Any]:
    """The stream-cohort request body. Pure, so it is unit tested.

    The cohort name is folded to what the docs allow - letters, numbers, spaces,
    underscores and hyphens, 1 to 50 characters - because a class label and a
    date are easy to build a name from and easy to build an invalid one from.
    """
    if not calls:
        raise ValueError("a cohort needs at least one contact")
    if len(calls) > MAX_COHORT_USERS:
        raise ValueError(
            f"a cohort takes at most {MAX_COHORT_USERS} contacts per request, "
            f"got {len(calls)}"
        )
    return {
        "name": clean_cohort_name(name),
        "users": [call.to_user_record() for call in calls],
    }


def clean_cohort_name(name: str) -> str:
    """Fold a name to the letters, digits, spaces, ``_`` and ``-`` a cohort allows."""
    kept = [ch if (ch.isalnum() or ch in " _-") else "-" for ch in name.strip()]
    cleaned = "".join(kept).strip(" -_")[:50]
    return cleaned or "cohort"


def _campaigns_url(config: VoiceAgentConfig) -> str:
    return (
        f"{SCHEDULING_BASE_URL}/v1/orgs/{config.org_id}"
        f"/workspaces/{config.workspace_id}/campaigns"
    )


def create_campaign(
    config: VoiceAgentConfig,
    *,
    name: str,
    start_at: datetime,
    webhook_url: str | None = None,
    webhook_metadata: dict[str, Any] | None = None,
    description: str = "",
    attempts_per_second: float = DEFAULT_ATTEMPTS_PER_SECOND,
    max_retries: int = DEFAULT_MAX_RETRIES,
    retry_interval_minutes: int = DEFAULT_RETRY_INTERVAL_MINUTES,
    timeout_seconds: float = 30.0,
    client: Any | None = None,
) -> str:
    """Create tonight's campaign. Returns its ``campaign_id``.

    The campaign is created in ``scheduled`` status and starts itself when
    ``start_at`` is reached, so this can be called the moment the teacher
    presses Approve, hours before the calls go out.
    """
    body = build_campaign_body(
        config,
        name=name,
        start_at=start_at,
        webhook_url=webhook_url,
        webhook_metadata=webhook_metadata,
        attempts_per_second=attempts_per_second,
        max_retries=max_retries,
        retry_interval_minutes=retry_interval_minutes,
        description=description,
    )

    owns_client = client is None
    http = client or _client(timeout_seconds)
    try:
        response = http.post(_campaigns_url(config), json=body)
        response.raise_for_status()
        campaign_id = str(response.json().get("campaign_id") or "").strip()
    except Exception as exc:  # noqa: BLE001 - re-raised with a safe message
        raise VoiceAgentError(
            f"could not create tonight's campaign: {_describe_http_error(exc)}"
        ) from exc
    finally:
        if owns_client:
            http.close()

    if not campaign_id:
        raise VoiceAgentError(
            "Sarvam accepted the campaign but returned no campaign_id"
        )
    return campaign_id


def add_cohort(
    config: VoiceAgentConfig,
    campaign_id: str,
    *,
    name: str,
    calls: list[CampaignCall],
    timeout_seconds: float = 60.0,
    client: Any | None = None,
) -> dict[str, Any]:
    """Put tonight's consented children into the campaign as one cohort.

    Returns the upload record, which carries a ``cohort_id``, a ``status`` that
    may still be ``processing``, and a ``result`` counting valid and rejected
    records.  The caller polls :func:`get_cohort` until it settles.
    """
    body = build_cohort_body(name, calls)
    url = f"{_campaigns_url(config)}/{campaign_id}/cohorts/stream"

    owns_client = client is None
    http = client or _client(timeout_seconds)
    try:
        response = http.post(url, json=body)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise VoiceAgentError(
            f"could not add tonight's children to campaign {campaign_id}: "
            f"{_describe_http_error(exc)}"
        ) from exc
    finally:
        if owns_client:
            http.close()

    if not isinstance(payload, dict):
        raise VoiceAgentError("the cohort upload returned something that is not JSON")
    return payload


def get_cohort(
    config: VoiceAgentConfig,
    campaign_id: str,
    cohort_id: str,
    *,
    timeout_seconds: float = 30.0,
    client: Any | None = None,
) -> dict[str, Any]:
    """One cohort's current state, for polling an upload to ``completed``."""
    url = f"{_campaigns_url(config)}/{campaign_id}/cohorts/{cohort_id}"

    owns_client = client is None
    http = client or _client(timeout_seconds)
    try:
        response = http.get(url)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise VoiceAgentError(
            f"could not read cohort {cohort_id}: {_describe_http_error(exc)}"
        ) from exc
    finally:
        if owns_client:
            http.close()
    return payload if isinstance(payload, dict) else {}


def describe_cohort_result(payload: dict[str, Any]) -> str:
    """"4 of 4 numbers accepted", for the teacher's screen. Pure, so it is tested."""
    result = payload.get("result") or {}
    total = result.get("total_records")
    valid = result.get("valid_records")
    rejected = result.get("rejected_records")
    if total is None or valid is None:
        return f"the cohort upload is {payload.get('status') or 'unknown'}"
    text = f"{valid} of {total} numbers accepted by Sarvam"
    if rejected:
        text += f", {rejected} rejected"
    return text

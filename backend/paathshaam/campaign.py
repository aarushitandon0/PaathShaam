"""Sarvam Voice Agents campaigns: one campaign for a whole class's evening.

One campaign per class per evening, with one cohort holding that class's
consented children, is a much better fit for Paathshaam than a loop of instant
outbound calls: the retries for a busy or unanswered line are Sarvam's job
rather than ours, the dialling rate is capped so a four-child class and a
forty-child class behave the same, and the allowed-hours window keeps a call
from ever going out at midnight because a server was late.

Verified against the Sarvam docs read on 26 Dec 2026:

* https://docs.sarvam.ai/voice-agents/api/introduction - every Voice Agents
  service authenticates with an **``X-API-Key``** header carrying
  ``SARVAM_VOICE_AGENTS_API_KEY`` (its own key, not the model APIs'
  ``SARVAM_API_KEY``), and campaigns and cohorts live under
  ``https://apps.sarvam.ai/api/scheduling`` with paths of the form
  ``/v1/orgs/{org_id}/workspaces/{workspace_id}/...``.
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
to be ignored.  :func:`create_campaign` also **logs which shape the API
accepted** - and, if the combined body is refused with a 422, tries each
spelling on its own and logs the one that worked - so the first real campaign
settles the question instead of leaving it open for ever.

Nothing here logs or returns the API key.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta
from typing import Any

from .voice_agent import (
    VoiceAgentConfig,
    VoiceAgentError,
    _client,
    _describe_http_error,
)

#: Campaigns and cohorts, per the Voice Agents API introduction.
SCHEDULING_BASE_URL = "https://apps.sarvam.ai/api/scheduling"

#: Everything this module wants the owner to see after the first real campaign
#: goes out - above all which ``connection_configs`` shape Sarvam accepted.
logger = logging.getLogger("paathshaam.campaign")

#: The three ways the connection can be spelled.  ``both`` is what goes out
#: first, since the keys are additive and the docs disagree with themselves; the
#: other two exist so that a 422 can be answered with one half at a time instead
#: of with a guess.
SHAPE_BOTH = "both"
SHAPE_PHONE_NUMBERS = "phone_numbers"
SHAPE_AGENT_PHONE_NUMBER = "agent_phone_number"
CONNECTION_SHAPES = (SHAPE_BOTH, SHAPE_PHONE_NUMBERS, SHAPE_AGENT_PHONE_NUMBER)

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

#: A campaign has no documented "start now": it is created in ``scheduled``
#: status and starts itself when ``start_timestamp`` is reached.  So a start
#: time must be a little way ahead, far enough for the create request and the
#: cohort upload to both be finished before the first call goes out.  Anything
#: closer than this counts as a start that has passed.
MIN_START_LEAD_MINUTES = 2
#: What "start now" actually means: comfortably past the minimum above, so that
#: a campaign created from the teacher's own "start now" is never itself
#: rejected as too close.
START_NOW_MINUTES = 5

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
    #: The agent's output variables, filled in by the model after the call.  A
    #: campaign payload carries them as ``output_agent_variables`` *and*
    #: ``final_agent_variables`` (agent/README.md); both are merged into this
    #: one dict, so a caller does not have to know which spelling arrived.
    final_agent_variables: dict[str, Any] | None = None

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

    variables: dict[str, Any] = {}
    for key in ("output_agent_variables", "final_agent_variables"):
        value = payload.get(key)
        if isinstance(value, dict):
            variables.update(value)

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
        final_agent_variables=variables or None,
    )


# ---------------------------------------------------------------------------
# Approving after the planned start time.
# ---------------------------------------------------------------------------


def _comparable(start_at: datetime, now: datetime) -> tuple[datetime, datetime]:
    """Make two datetimes comparable when only one of them carries an offset.

    Run times are stored naive and local (``2026-12-26T19:00``), but a start
    time handed in from elsewhere may carry an offset, and comparing the two
    raises.  The naive one is read as being in the other's zone, which is what
    a school in one town means by seven in the evening.
    """
    if (start_at.tzinfo is None) == (now.tzinfo is None):
        return start_at, now
    if start_at.tzinfo is None:
        return start_at.replace(tzinfo=now.tzinfo), now
    return start_at, now.replace(tzinfo=start_at.tzinfo)


def start_has_passed(
    start_at: datetime,
    *,
    now: datetime | None = None,
    lead_minutes: int = MIN_START_LEAD_MINUTES,
) -> bool:
    """Whether this start time is too close or already gone.

    A campaign created with a ``start_timestamp`` in the past has missed its own
    start, so the teacher has to be asked what she wants instead of being handed
    a campaign that will never dial.  Pure, so it is unit tested.
    """
    start_at, now = _comparable(start_at, now or datetime.now())
    return start_at <= now + timedelta(minutes=lead_minutes)


def soonest_start(
    *,
    now: datetime | None = None,
    lead_minutes: int = START_NOW_MINUTES,
) -> datetime:
    """What "start now" means: the soonest start a campaign can really be given.

    Comfortably past :data:`MIN_START_LEAD_MINUTES`, so that the time this hands
    back is never itself refused by :func:`start_has_passed` a moment later.
    """
    return (now or datetime.now()).replace(second=0, microsecond=0) + timedelta(
        minutes=lead_minutes
    )


def inside_allowed_hours(when: datetime) -> bool:
    """Whether a start falls inside the evening window the campaign allows.

    ``allowed_schedule`` is 18:00-20:30 ``Asia/Kolkata``, and Sarvam holds a
    call outside it rather than placing it, so a "start now" at four in the
    afternoon is a campaign that waits two hours.  The teacher is told, not
    refused: waiting until six is the right behaviour, it just must not be a
    surprise.
    """
    start = time.fromisoformat(ALLOWED_START_TIME)
    end = time.fromisoformat(ALLOWED_END_TIME)
    return start <= when.time() <= end


def build_connection_configs(
    config: VoiceAgentConfig, shape: str = SHAPE_BOTH
) -> list[dict[str, Any]]:
    """One ``connection_configs`` entry, in whichever spelling is asked for.

    The create-campaign page's field table types the entry as
    ``{connection_id, agent_phone_number}``; its own worked example, and the
    ``phone_rotation`` description on the same page, use
    ``{connection_id, phone_numbers: [...], weight}``.  Until one real campaign
    settles it, ``both`` goes out and :func:`create_campaign` logs what happened.
    """
    if shape not in CONNECTION_SHAPES:
        raise ValueError(
            f"connection shape must be one of {CONNECTION_SHAPES}, got {shape!r}"
        )
    entry: dict[str, Any] = {"connection_id": config.connection_id}
    if shape in (SHAPE_BOTH, SHAPE_AGENT_PHONE_NUMBER):
        entry["agent_phone_number"] = config.agent_phone_number
    if shape in (SHAPE_BOTH, SHAPE_PHONE_NUMBERS):
        entry["phone_numbers"] = [config.agent_phone_number]
        entry["weight"] = 1
    return [entry]


def describe_connection_shape(shape: str) -> str:
    """One line for the run's notes and the owner's log, naming what was sent."""
    if shape == SHAPE_BOTH:
        return (
            "Sarvam accepted connection_configs with BOTH spellings "
            "(agent_phone_number and phone_numbers+weight), so it has not said "
            "which one it reads; check the dashboard that the campaign dialled "
            "out on the right number, then drop the other half"
        )
    if shape == SHAPE_PHONE_NUMBERS:
        return (
            "Sarvam rejected the combined connection_configs and accepted "
            "{connection_id, phone_numbers, weight} - the worked example's "
            "shape. Drop agent_phone_number from campaign.py"
        )
    return (
        "Sarvam rejected the combined connection_configs and accepted "
        "{connection_id, agent_phone_number} - the field table's shape. Drop "
        "phone_numbers and weight from campaign.py"
    )


def build_campaign_body(
    config: VoiceAgentConfig,
    *,
    name: str,
    start_at: datetime,
    connection_shape: str = SHAPE_BOTH,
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
        # The field table and the worked example on the create-campaign page
        # disagree about this entry's shape, so by default both spellings of the
        # number go out; see this module's docstring.
        "connection_configs": build_connection_configs(config, connection_shape),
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


@dataclass(frozen=True)
class CreatedCampaign:
    """Tonight's campaign at Sarvam, and which request body it took.

    ``connection_shape`` is the point of this type: it is the first hard
    evidence about which ``connection_configs`` spelling the live API reads, so
    it goes into the log, into the run's notes and onto the teacher's screen
    until the owner can drop the other half.
    """

    campaign_id: str
    connection_shape: str = SHAPE_BOTH
    #: Shapes the API refused with a 422 before this one was accepted.
    rejected_shapes: list[str] = field(default_factory=list)

    @property
    def note(self) -> str:
        return describe_connection_shape(self.connection_shape)


def _status_code(exc: Exception) -> int | None:
    """The HTTP status behind an httpx error, if there is one."""
    response = getattr(exc, "response", None)
    return getattr(response, "status_code", None)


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
    connection_shapes: tuple[str, ...] = CONNECTION_SHAPES,
    timeout_seconds: float = 30.0,
    client: Any | None = None,
) -> CreatedCampaign:
    """Create tonight's campaign. Returns it, with the shape Sarvam accepted.

    The campaign is created in ``scheduled`` status and starts itself when
    ``start_at`` is reached, so this can be called the moment the teacher
    presses Approve, hours before the calls go out.

    Both ``connection_configs`` spellings go out in the first request.  If
    Sarvam answers **422** - the only error the create-campaign page documents,
    and what a rejected body looks like - each spelling is then tried on its
    own, and whichever is accepted is logged and returned.  Any other status is
    raised at once: a 401 is not a reason to send the request again.
    """
    owns_client = client is None
    http = client or _client(timeout_seconds)
    rejected: list[str] = []
    try:
        for index, shape in enumerate(connection_shapes):
            body = build_campaign_body(
                config,
                name=name,
                start_at=start_at,
                connection_shape=shape,
                webhook_url=webhook_url,
                webhook_metadata=webhook_metadata,
                attempts_per_second=attempts_per_second,
                max_retries=max_retries,
                retry_interval_minutes=retry_interval_minutes,
                description=description,
            )
            try:
                response = http.post(_campaigns_url(config), json=body)
                response.raise_for_status()
                payload = response.json()
            except Exception as exc:  # noqa: BLE001 - re-raised with a safe message
                last = index == len(connection_shapes) - 1
                if _status_code(exc) == 422 and not last:
                    rejected.append(shape)
                    logger.warning(
                        "campaign create refused connection_configs shape %r "
                        "(HTTP 422); trying %r next",
                        shape,
                        connection_shapes[index + 1],
                    )
                    continue
                raise VoiceAgentError(
                    f"could not create tonight's campaign: "
                    f"{_describe_http_error(exc)}"
                ) from exc

            campaign_id = str((payload or {}).get("campaign_id") or "").strip()
            if not campaign_id:
                raise VoiceAgentError(
                    "Sarvam accepted the campaign but returned no campaign_id"
                )
            created = CreatedCampaign(
                campaign_id=campaign_id,
                connection_shape=shape,
                rejected_shapes=rejected,
            )
            # The line the owner is waiting for after the first real campaign.
            logger.info(
                "campaign %s created with connection_configs shape %r. %s",
                campaign_id,
                shape,
                created.note,
            )
            return created
    finally:
        if owns_client:
            http.close()

    raise VoiceAgentError(  # pragma: no cover - the loop either returns or raises
        "could not create tonight's campaign: no connection_configs shape was "
        "accepted"
    )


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

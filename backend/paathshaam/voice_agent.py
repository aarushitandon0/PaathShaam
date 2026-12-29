"""Sarvam Voice Agents: place one reading call and fetch its recording.

Verified against the Sarvam docs read on 25 Dec 2026:

* https://docs.sarvam.ai/voice-agents/api/introduction - the Voice Agents APIs
  live under ``https://apps.sarvam.ai/api/...`` and authenticate with an
  **``X-API-Key``** header, not the ``api-subscription-key`` header the model
  APIs use. ``org_id`` and ``workspace_id`` come from the dashboard URL or
  Settings; there is no API that discovers them.

  The key is a different key too, not only a different header:
  ``SARVAM_VOICE_AGENTS_API_KEY``, not the ``SARVAM_API_KEY`` that Saaras,
  Bulbul, Mayura, Document AI and 105B take. Proven on the first real call -
  the model key is answered with ``401 {"details": "Invalid API key format."}``
  here, before the org is looked at at all.
* https://docs.sarvam.ai/voice-agents/api/instant-outbound/create -
  ``POST /outbounds/v1/orgs/{org_id}/workspaces/{workspace_id}/outbounds`` with
  ``app_config`` (``app_id``, ``app_version``, ``connection_config`` of
  ``connection_id`` and ``agent_phone_number``, optional ``agent_variables`` and
  ``app_overrides``), ``user_config`` (``user_phone_number``) and an optional
  ``webhook_config`` (``url``, ``metadata``). It returns ``{"attempt_id": ...}``.
* https://docs.sarvam.ai/api-reference/instant-outbound/webhook-payload - after
  every attempt Sarvam POSTs the outcome to ``webhook_config.url``. ``status``
  is one of ``connected``, ``no_answer``, ``busy``, ``failed``, and only a
  connected call carries an ``interaction_id``, which is what the recording is
  fetched by. The payload has **no recording URL**.
* https://docs.sarvam.ai/api-reference/analytics/recordings - the recording is
  ``GET /analytics/v1/{org_id}/{workspace_id}/{app_id}/recordings/
  {interaction_id}`` and comes back as a **WAV body**, not JSON. ``app_id`` is
  the agent ID. The ``interaction_id`` is of the form ``<YYYYMMDD>/<id>`` and
  the slash may be sent as-is or percent-encoded.
* https://docs.sarvam.ai/api-reference/analytics/interactions - each interaction
  carries ``job_id``, which is the ``attempt_id`` of the attempt that produced
  it. That is how an attempt is matched to its interaction when the webhook
  cannot reach us.
* https://docs.sarvam.ai/voice-agents/monitor/call-recordings - every connected
  call is recorded as one stitched **stereo** WAV, caller on the left channel
  and agent on the right. ``enable_stitched_audio`` is on by default, so there
  is nothing to switch on for the recording itself.

Nothing here logs or returns the API key.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from .config import get_voice_agents_api_key, load_env

#: Base URLs, per the Voice Agents API introduction.
OUTBOUNDS_BASE_URL = "https://apps.sarvam.ai/api/outbounds"
logger = logging.getLogger(__name__)

ANALYTICS_BASE_URL = "https://apps.sarvam.ai/api/analytics"

#: Seconds to wait on a Voice Agents call before giving up.
DEFAULT_TIMEOUT_SECONDS = 30.0
#: Downloading a recording of a minute-long call needs longer.
RECORDING_TIMEOUT_SECONDS = 120.0

#: The statuses the instant-outbound webhook can report.
CONNECTED = "connected"
CALL_STATUSES = (CONNECTED, "no_answer", "busy", "failed")

#: The agent variables one reading call fills in. These are the names the agent
#: config in /agent must declare; the prompt refers to them by the same names.
#:
#: ``passage_text`` is tonight's page itself, and it is the same text the
#: scoring uses, read off the run.  The agent needs it to practise the words the
#: child found hard at the end of the call: it is the only thing on the call
#: that says what the child was *supposed* to say.
READING_VARIABLES = (
    "child_name",
    "teacher_name",
    "school_name",
    "page",
    "passage_id",
    "passage_text",
)

#: The output variables the reading agent fills in after the call.  The first
#: two are enums; ``practised_words`` is the list of words the call practised,
#: and :func:`paathshaam.practice.practised_words_from_variables` reads it.
READING_OUTPUT_VARIABLES = (
    "handed_to_child",
    "not_read_reason",
    "practised_words",
)


class VoiceAgentError(RuntimeError):
    """A Voice Agents call failed. The message never contains the API key."""


class MissingCallConfig(RuntimeError):
    """A setting the call needs is not in ``.env``."""


@dataclass(frozen=True)
class VoiceAgentConfig:
    """Everything needed to dial one family, all of it from ``.env``.

    Every one of these is created in the Sarvam dashboard; see
    ``agent/README.md`` for which screen each comes from. None of them is a
    secret in the way the API key is, but they identify a real school's agent,
    so they live in ``.env`` rather than in the repository.
    """

    org_id: str
    workspace_id: str
    #: The agent's ID, which is both ``app_id`` on the outbound call and the
    #: ``app_id`` path segment of the recordings endpoint.
    app_id: str
    #: The committed agent version to run. A draft cannot be called.
    app_version: int
    #: The telephony connection the call goes out over.
    connection_id: str
    #: The number the family sees calling, in E.164 form.
    agent_phone_number: str

    @classmethod
    def from_env(cls) -> "VoiceAgentConfig":
        """Build the call settings from the environment, or say what is missing."""
        load_env()
        values = {
            "org_id": os.environ.get("SARVAM_ORG_ID", "").strip(),
            "workspace_id": os.environ.get("SARVAM_WORKSPACE_ID", "").strip(),
            "app_id": os.environ.get("SARVAM_AGENT_ID", "").strip(),
            "connection_id": os.environ.get("SARVAM_CONNECTION_ID", "").strip(),
            "agent_phone_number": os.environ.get(
                "SARVAM_AGENT_PHONE_NUMBER", ""
            ).strip(),
        }
        missing = [
            name
            for name, value in {
                "SARVAM_ORG_ID": values["org_id"],
                "SARVAM_WORKSPACE_ID": values["workspace_id"],
                "SARVAM_AGENT_ID": values["app_id"],
                "SARVAM_CONNECTION_ID": values["connection_id"],
                "SARVAM_AGENT_PHONE_NUMBER": values["agent_phone_number"],
            }.items()
            if not value
        ]
        if missing:
            raise MissingCallConfig(
                "these are not set in .env: "
                + ", ".join(missing)
                + ". See agent/README.md for where each one comes from in the "
                "Sarvam dashboard."
            )

        raw_version = os.environ.get("SARVAM_AGENT_VERSION", "").strip()
        if not raw_version:
            raise MissingCallConfig(
                "SARVAM_AGENT_VERSION is not set in .env. It is the committed "
                "version number of the agent, shown in the version selector on "
                "the agent's page; a draft cannot be called."
            )
        try:
            version = int(raw_version)
        except ValueError as exc:
            raise MissingCallConfig(
                f"SARVAM_AGENT_VERSION must be a whole number, got {raw_version!r}"
            ) from exc

        return cls(app_version=version, **values)


@dataclass(frozen=True)
class CallOutcome:
    """What Sarvam told us about one attempt, from the webhook payload."""

    attempt_id: str
    status: str
    #: Only a connected call has one. It is what fetches the recording.
    interaction_id: str | None = None
    duration_seconds: float | None = None
    failure_reason: str | None = None
    #: Whatever we sent in ``webhook_config.metadata``, echoed back, which is how
    #: a payload is matched to the child it was for.
    metadata: dict[str, Any] | None = None
    final_agent_variables: dict[str, Any] | None = None
    app_id: str | None = None
    app_version: int | None = None
    channel_provider: str | None = None

    @property
    def connected(self) -> bool:
        return self.status == CONNECTED

    @property
    def has_recording(self) -> bool:
        return self.connected and bool(self.interaction_id)

    def describe(self) -> str:
        """One line a person can read, for the console and the teacher's list."""
        if self.connected:
            length = (
                "unknown length"
                if self.duration_seconds is None
                else f"{self.duration_seconds:.0f}s"
            )
            return f"the call connected and lasted {length}"
        reasons = {
            "no_answer": "nobody answered",
            "busy": "the line was busy",
            "failed": "the call could not be placed",
        }
        text = reasons.get(self.status, f"the call ended as {self.status!r}")
        if self.failure_reason:
            text += f" ({self.failure_reason})"
        return text

    def to_dict(self) -> dict[str, Any]:
        return {
            "attempt_id": self.attempt_id,
            "status": self.status,
            "interaction_id": self.interaction_id,
            "duration_seconds": self.duration_seconds,
            "failure_reason": self.failure_reason,
            "metadata": self.metadata,
            "channel_provider": self.channel_provider,
        }


def parse_webhook_payload(payload: dict[str, Any]) -> CallOutcome:
    """Read an instant-outbound webhook payload into a `CallOutcome`.

    Pure, so the webhook handling is unit-tested with the payloads from the
    docs and no API key. Unknown statuses are kept as they are rather than
    rejected, so a status Sarvam adds later still reaches the teacher's list
    instead of crashing the call.
    """
    attempt_id = str(payload.get("attempt_id") or "").strip()
    if not attempt_id:
        raise VoiceAgentError("the webhook payload has no attempt_id")

    status = str(payload.get("status") or "").strip()
    if not status:
        raise VoiceAgentError(f"the webhook payload for {attempt_id} has no status")

    duration = payload.get("duration")
    webhook_config = payload.get("webhook_config") or {}
    channel_info = payload.get("channel_info") or {}
    version = payload.get("app_version")

    return CallOutcome(
        attempt_id=attempt_id,
        status=status,
        interaction_id=(payload.get("interaction_id") or None),
        duration_seconds=None if duration is None else float(duration),
        failure_reason=(payload.get("failure_reason") or None),
        metadata=(webhook_config.get("metadata") or None),
        final_agent_variables=(payload.get("final_agent_variables") or None),
        app_id=(payload.get("app_id") or None),
        app_version=None if version is None else int(version),
        channel_provider=(channel_info.get("channel_provider") or None),
    )


def _client(timeout_seconds: float) -> Any:
    """An httpx client carrying the Voice Agents key and a timeout."""
    try:
        import httpx
    except ImportError as exc:  # pragma: no cover - requirements.txt installs it
        raise VoiceAgentError(
            "httpx is not installed: pip install -r backend/requirements.txt"
        ) from exc
    return httpx.Client(
        headers={
            "X-API-Key": get_voice_agents_api_key(),
            "Content-Type": "application/json",
        },
        timeout=timeout_seconds,
    )


def _describe_http_error(exc: Exception) -> str:
    """A short, safe description of an apps.sarvam.ai failure, with no key in it."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    hints = {
        401: "the Voice Agents key was rejected, or it does not belong to this "
        "org: check SARVAM_VOICE_AGENTS_API_KEY and SARVAM_ORG_ID in .env. "
        "Voice Agents has its own key; SARVAM_API_KEY is the model-API one and "
        'is answered with "Invalid API key format." here',
        403: "the Voice Agents key is not allowed to use this org or workspace",
        404: "not found: check SARVAM_AGENT_ID and the interaction id",
        422: "Sarvam rejected the request body",
        429: "Sarvam rate limit hit: wait and try again",
    }
    detail = ""
    if response is not None:
        try:
            body = response.json()
            detail = f" - {body.get('detail') or body}"
        except Exception:  # noqa: BLE001 - a WAV body or an empty one
            detail = ""
    if status in hints:
        return f"{hints[status]} (HTTP {status}){detail}"
    if status is not None:
        return f"apps.sarvam.ai returned HTTP {status}{detail}"
    return f"{type(exc).__name__}: {exc}"


def place_reading_call(
    config: VoiceAgentConfig,
    *,
    to_number: str,
    agent_variables: dict[str, Any],
    webhook_url: str | None = None,
    webhook_metadata: dict[str, Any] | None = None,
    initial_language_name: str | None = None,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    client: Any | None = None,
) -> str:
    """Place one instant outbound reading call. Returns the attempt id.

    `agent_variables` is the per-call detail the agent's prompt reads: the
    child's name, the teacher's and school's names, the page, and the passage
    id. `webhook_metadata` is echoed back to us in the webhook, which is how an
    attempt is matched to the child it was for.
    """
    body: dict[str, Any] = {
        "app_config": {
            "app_id": config.app_id,
            "app_version": config.app_version,
            "connection_config": {
                "connection_id": config.connection_id,
                "agent_phone_number": config.agent_phone_number,
            },
            "agent_variables": agent_variables,
        },
        "user_config": {"user_phone_number": to_number},
    }
    if initial_language_name:
        body["app_config"]["app_overrides"] = {
            "initial_language_name": initial_language_name
        }
    if webhook_url:
        body["webhook_config"] = {"url": webhook_url}
        if webhook_metadata:
            body["webhook_config"]["metadata"] = webhook_metadata

    url = (
        f"{OUTBOUNDS_BASE_URL}/v1/orgs/{config.org_id}"
        f"/workspaces/{config.workspace_id}/outbounds"
    )

    owns_client = client is None
    http = client or _client(timeout_seconds)
    try:
        response = http.post(url, json=body)
        response.raise_for_status()
        attempt_id = str(response.json().get("attempt_id") or "").strip()
    except Exception as exc:  # noqa: BLE001 - re-raised with a safe message
        raise VoiceAgentError(
            f"could not place the call: {_describe_http_error(exc)}"
        ) from exc
    finally:
        if owns_client:
            http.close()

    if not attempt_id:
        raise VoiceAgentError("Sarvam accepted the call but returned no attempt_id")
    return attempt_id


#: The same function under the name that fits a consent call: one instant
#: outbound attempt, whichever agent is on our end of it.  ``consent_call`` uses
#: this spelling so that nothing there reads as though a child were reading.
place_instant_call = place_reading_call


def download_recording(
    config: VoiceAgentConfig,
    interaction_id: str,
    destination: str | Path,
    *,
    timeout_seconds: float = RECORDING_TIMEOUT_SECONDS,
    client: Any | None = None,
) -> Path:
    """Download one call's stitched stereo recording as a WAV file.

    The response body is WAV, not JSON. The caller is expected to take the
    caller's channel out of it and then delete the file, as CLAUDE.md requires.
    """
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)

    # The id is "<YYYYMMDD>/<id>"; the docs accept the slash encoded, which
    # keeps it from being read as another path segment.
    encoded = quote(interaction_id, safe="")
    url = (
        f"{ANALYTICS_BASE_URL}/v1/{config.org_id}/{config.workspace_id}"
        f"/{config.app_id}/recordings/{encoded}"
    )

    owns_client = client is None
    http = client or _client(timeout_seconds)
    try:
        response = http.get(url)
        response.raise_for_status()
        audio = response.content
    except Exception as exc:  # noqa: BLE001
        raise VoiceAgentError(
            f"could not download the recording for interaction {interaction_id}: "
            f"{_describe_http_error(exc)}"
        ) from exc
    finally:
        if owns_client:
            http.close()

    if not audio:
        raise VoiceAgentError(
            f"the recording for interaction {interaction_id} came back empty"
        )
    destination.write_bytes(audio)
    return destination


def fetch_transcript(
    config: VoiceAgentConfig,
    interaction_id: str,
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    client: Any | None = None,
) -> list[dict[str, Any]]:
    """The turn-by-turn transcript of one call, **in the call's own language**.

        GET /api/analytics/v1/{org_id}/{workspace_id}/{app_id}
            /transcripts/{interaction_id}

    https://docs.sarvam.ai/voice-agents/api/analytics/transcripts

    The response is ``{"interaction_id", "messages": [{turn_id, role, content,
    language_name}]}``, and ``content`` is what was actually said rather than a
    translation of it.  That matters: the webhook payload's own
    ``interaction_transcript`` carries ``en_text``, an English translation, and
    an answer in English cannot be compared with an expected answer in Hindi.
    This endpoint is the one place the original words are published, which is
    what :mod:`paathshaam.comprehension` marks the answers against.

    The docs warn that this endpoint spells the agent's role ``assistant``
    where the rest of the API spells it ``agent``; both are handled downstream.

    A failure comes back as an empty list rather than an exception: a transcript
    that could not be fetched must never stop a reading being scored, and an
    unmarked question is *unsure*, which costs the child nothing.
    """
    encoded = quote(interaction_id, safe="")
    url = (
        f"{ANALYTICS_BASE_URL}/v1/{config.org_id}/{config.workspace_id}"
        f"/{config.app_id}/transcripts/{encoded}"
    )

    owns_client = client is None
    http = client or _client(timeout_seconds)
    try:
        response = http.get(url)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 - never fail a scoring over this
        logger.info(
            "could not fetch the transcript for interaction %s: %s",
            interaction_id,
            _describe_http_error(exc),
        )
        return []
    finally:
        if owns_client:
            http.close()

    messages = payload.get("messages") if isinstance(payload, dict) else None
    if not isinstance(messages, list):
        return []
    return [message for message in messages if isinstance(message, dict)]


def find_interaction_for_attempt(
    config: VoiceAgentConfig,
    attempt_id: str,
    *,
    within_hours: float = 6.0,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    client: Any | None = None,
) -> str | None:
    """Look up an attempt's ``interaction_id`` without the webhook.

    The fallback for when the tunnel is down or the webhook never arrives: an
    interaction's ``job_id`` is the ``attempt_id`` of the attempt that produced
    it, so the recent interactions are searched for a match.

    Returns None when no interaction has been recorded for this attempt yet,
    which is also what an unanswered call looks like.
    """
    now = datetime.now(timezone.utc)
    params = {
        "start_datetime": (now - timedelta(hours=within_hours)).isoformat(),
        "end_datetime": (now + timedelta(minutes=5)).isoformat(),
        "limit": 100,
        "sort_by": "attempted_at",
        "sort_order": "desc",
    }
    url = (
        f"{ANALYTICS_BASE_URL}/v1/{config.org_id}/{config.workspace_id}"
        f"/{config.app_id}/interactions"
    )

    owns_client = client is None
    http = client or _client(timeout_seconds)
    try:
        response = http.get(url, params=params)
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001
        raise VoiceAgentError(
            f"could not list interactions: {_describe_http_error(exc)}"
        ) from exc
    finally:
        if owns_client:
            http.close()

    return interaction_id_for_attempt(payload, attempt_id)


def interaction_id_for_attempt(
    payload: Any, attempt_id: str
) -> str | None:
    """Find the interaction whose ``job_id`` is this attempt. Pure, so tested.

    The docs do not fix the name of the list the interactions come back in, so
    the common wrappers are tried and then the payload itself.
    """
    rows: list[dict[str, Any]] = []
    if isinstance(payload, list):
        rows = [row for row in payload if isinstance(row, dict)]
    elif isinstance(payload, dict):
        for key in ("interactions", "data", "items", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                rows = [row for row in value if isinstance(row, dict)]
                break

    for row in rows:
        if str(row.get("job_id") or "") == attempt_id:
            interaction_id = str(row.get("interaction_id") or "").strip()
            return interaction_id or None
    return None

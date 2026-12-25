"""The local endpoint Sarvam posts a finished call to.

Sarvam POSTs the outcome of every instant outbound attempt to the
``webhook_config.url`` given when the call was placed, whether or not it
connected (https://docs.sarvam.ai/api-reference/instant-outbound/webhook-payload,
read 25 Dec 2026). The payload is the only place the ``interaction_id`` appears,
and that is what the recording is fetched by, so this has to be running before
the call is placed.

The docs do **not** say that an inline instant-outbound webhook is signed -
``Sarvam-Signature`` is documented only for the saved webhooks used by campaigns
and inbound lines - so a payload cannot be verified. Instead the URL we hand
Sarvam carries a one-off ``token`` query parameter, and anything arriving without
it is refused. That keeps a stray POST to a public tunnel out of the results.

Run it on its own with:

    uvicorn paathshaam.call_webhook:app --port 8787

``python -m paathshaam.call_one`` starts the same app in a background thread, so
one test call needs only a tunnel, not a second terminal.
"""

from __future__ import annotations

import threading
import time
from typing import Any

from fastapi import APIRouter, FastAPI, HTTPException, Request

from . import __version__
from .voice_agent import CallOutcome, VoiceAgentError, parse_webhook_payload

#: Where Sarvam should POST. The token goes on as a query parameter.
WEBHOOK_PATH = "/call-webhook"


class WebhookInbox:
    """Finished calls, kept in memory until the script that placed them reads it.

    Only the outcome is kept - a status, an interaction id and the metadata we
    sent ourselves. The transcript Sarvam includes is deliberately not stored:
    it is an English translation of the whole call, it would hold the child's
    words, and nothing in Paathshaam uses it.
    """

    def __init__(self) -> None:
        self._outcomes: dict[str, CallOutcome] = {}
        self._arrived = threading.Condition()

    def record(self, outcome: CallOutcome) -> None:
        """Store one outcome and wake anyone waiting for it."""
        with self._arrived:
            self._outcomes[outcome.attempt_id] = outcome
            self._arrived.notify_all()

    def get(self, attempt_id: str) -> CallOutcome | None:
        with self._arrived:
            return self._outcomes.get(attempt_id)

    def wait_for(self, attempt_id: str, timeout_seconds: float) -> CallOutcome | None:
        """Block until this attempt's webhook arrives, or the timeout passes."""
        with self._arrived:
            remaining = timeout_seconds
            while attempt_id not in self._outcomes and remaining > 0:
                before = time.monotonic()
                # Wake up at least once a second so a Ctrl-C is not swallowed.
                self._arrived.wait(min(remaining, 1.0))
                remaining -= time.monotonic() - before
            return self._outcomes.get(attempt_id)

    def clear(self) -> None:
        with self._arrived:
            self._outcomes.clear()


#: The inbox the module-level app writes into, for `uvicorn paathshaam.call_webhook:app`.
inbox = WebhookInbox()


def build_router(
    target: WebhookInbox,
    *,
    token: str | None = None,
    path: str = WEBHOOK_PATH,
) -> APIRouter:
    """A router that writes finished calls into `target`.

    When `token` is set, a request without a matching ``?token=`` is refused
    with 403, so only the URL we gave Sarvam is accepted.
    """
    router = APIRouter()

    @router.post(path)
    async def receive_call_webhook(request: Request) -> dict[str, Any]:
        """Take one finished call attempt from Sarvam."""
        if token is not None and request.query_params.get("token") != token:
            raise HTTPException(status_code=403, detail="bad or missing token")

        try:
            payload = await request.json()
        except Exception as exc:  # noqa: BLE001 - anything unparseable
            raise HTTPException(
                status_code=400, detail="the body is not JSON"
            ) from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=400, detail="the body is not an object")

        try:
            outcome = parse_webhook_payload(payload)
        except VoiceAgentError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        target.record(outcome)
        # Sarvam expects a prompt 200; the scoring happens in the script that
        # placed the call, not in here.
        return {"received": outcome.attempt_id, "status": outcome.status}

    return router


def build_app(
    target: WebhookInbox | None = None,
    *,
    token: str | None = None,
    path: str = WEBHOOK_PATH,
) -> FastAPI:
    """A small FastAPI app with just the webhook and a health check."""
    app = FastAPI(
        title="Paathshaam call webhook",
        version=__version__,
        description="Receives the outcome of one reading call from Sarvam.",
    )
    app.include_router(build_router(target if target is not None else inbox,
                                   token=token, path=path))

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "webhook_path": path}

    return app


#: For `uvicorn paathshaam.call_webhook:app`, with no token.
app = build_app(inbox)

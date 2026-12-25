"""The one backend the teacher's page talks to.

    uvicorn paathshaam.api:app --reload --port 8000

Four screens and one webhook, in the order a teacher meets them:

* ``GET  /``                          her page (served from /frontend)
* ``POST /api/plan``                  she says or types "Class 3B, page 32"
* ``GET  /api/runs/{id}``             the approval screen: page, time, children
* ``POST /api/runs/{id}/approve``     **the only thing that places a call**
* ``GET  /api/runs/{id}/report``      the morning list, needs-help first
* ``GET  /api/runs/{id}/children/{child_id}``  one child's page, word by word
* ``POST /call-webhook``              Sarvam posts each finished call here

Two rules this module exists to keep:

* Nothing is called until ``/approve``, and ``/approve`` refuses a run that was
  already approved.
* Every number comes from :func:`paathshaam.store.children_to_call`, so a child
  without consent is not callable through any route here.

In demo mode (``PAATHSHAAM_DEMO=1``) ``/approve`` places no call at all and
fills the report in from saved recordings or a simulated reading.  Every
response carries ``demo: true`` so the page can say so on its face.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any, Iterator

from fastapi import (
    BackgroundTasks,
    Body,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
)
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .calls import (
    CampaignScheduler,
    InstantScheduler,
    ScheduleResult,
    handle_outcome,
    schedule_tonight,
)
from .campaign import parse_campaign_webhook_payload
from .config import REPO_ROOT, MissingAPIKey, ScoringConfig, load_env
from .demo import DemoScheduler, demo_mode_on
from .report import child_detail, morning_report
from .sarvam_client import SarvamCallFailed, build_client
from .store import (
    StoreError,
    connect,
    get_class,
    list_children,
    list_classes,
    list_runs,
    stop_child,
)
from .tonight import PlanningFailed, plan_for_run, plan_tonight
from .understand import CouldNotUnderstand, transcribe_teacher
from .voice_agent import (
    MissingCallConfig,
    VoiceAgentConfig,
    VoiceAgentError,
    parse_webhook_payload,
)

#: The teacher's page.
FRONTEND_DIR = REPO_ROOT / "frontend"

#: The token Sarvam's webhook URL must carry, when one is set. Without it the
#: endpoint takes any POST, which is fine on localhost and not fine behind a
#: public tunnel.
WEBHOOK_TOKEN_ENV = "PAATHSHAAM_WEBHOOK_TOKEN"

app = FastAPI(
    title="Paathshaam",
    version=__version__,
    description="Every child reads tonight's page aloud on an ordinary phone call.",
)


# ---------------------------------------------------------------------------
# Dependencies.
# ---------------------------------------------------------------------------


def get_db() -> Iterator[sqlite3.Connection]:
    """One SQLite connection per request."""
    connection = connect()
    try:
        yield connection
    finally:
        connection.close()


def scoring_config() -> ScoringConfig:
    return ScoringConfig.from_env()


def call_config_or_none() -> VoiceAgentConfig | None:
    """The Voice Agents settings, or ``None`` when ``.env`` has not got them yet."""
    try:
        return VoiceAgentConfig.from_env()
    except (MissingCallConfig, MissingAPIKey):
        return None


def public_webhook_url() -> str | None:
    """The address Sarvam should post finished calls to, from ``.env``.

    ``PAATHSHAAM_WEBHOOK_BASE`` is the public base of this server, for example
    a cloudflared tunnel's ``https://abc.trycloudflare.com``.  Without it the
    calls still go out, but nothing tells us when they finish.
    """
    load_env()
    base = os.environ.get("PAATHSHAAM_WEBHOOK_BASE", "").strip().rstrip("/")
    if not base:
        return None
    token = os.environ.get(WEBHOOK_TOKEN_ENV, "").strip()
    return f"{base}/call-webhook" + (f"?token={token}" if token else "")


# ---------------------------------------------------------------------------
# Health and settings.
# ---------------------------------------------------------------------------


@app.get("/health")
def health() -> dict[str, Any]:
    """Is the service up, and what is it able to do right now?

    Reports only whether each key is *present*, never its value.
    """
    load_env()
    config = ScoringConfig.from_env()
    call_config = call_config_or_none()
    return {
        "status": "ok",
        "version": __version__,
        "demo_mode": demo_mode_on(),
        "sarvam_key_configured": bool(os.environ.get("SARVAM_API_KEY", "").strip()),
        "calls_configured": call_config is not None,
        "webhook_configured": public_webhook_url() is not None,
        "thresholds": config.as_dict(),
    }


@app.get("/api/settings")
def settings() -> dict[str, Any]:
    """What the page needs to know before it shows anything.

    The page uses ``demo_mode`` to label itself, and ``can_place_calls`` to
    decide whether Approve would really ring a phone.
    """
    load_env()
    config = ScoringConfig.from_env()
    call_config = call_config_or_none()
    demo = demo_mode_on()
    blockers: list[str] = []
    if not os.environ.get("SARVAM_API_KEY", "").strip():
        blockers.append("SARVAM_API_KEY is not set in .env")
    if call_config is None:
        blockers.append(
            "the six SARVAM_* Voice Agents settings are not all in .env "
            "(see agent/README.md)"
        )
    if public_webhook_url() is None:
        blockers.append(
            "PAATHSHAAM_WEBHOOK_BASE is not set, so Sarvam cannot tell us when "
            "a call finishes"
        )
    return {
        "demo_mode": demo,
        "can_place_calls": call_config is not None and not demo,
        "blockers": blockers,
        "wcpm_target": config.wcpm_target,
        "default_call_time": config.default_call_time,
    }


# ---------------------------------------------------------------------------
# The class list.
# ---------------------------------------------------------------------------


@app.get("/api/classes")
def classes(db: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    """Every class on the register, with how many children may be called."""
    out = []
    for school_class in list_classes(db):
        children = list_children(db, school_class.id)
        out.append(
            {
                **school_class.to_dict(),
                "children": len(children),
                "consented": sum(1 for c in children if c.may_be_called),
            }
        )
    return {"classes": out}


@app.get("/api/classes/{class_id}/children")
def children(
    class_id: int, db: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    """One class's children, with the consent flag that decides who is called."""
    try:
        school_class = get_class(db, class_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    kids = list_children(db, class_id)
    return {
        "class": school_class.to_dict(),
        "children": [child.to_dict() for child in kids],
        "will_be_called": sum(1 for c in kids if c.may_be_called),
    }


@app.post("/api/children/{child_id}/stop")
def stop(child_id: int, db: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    """Someone said "stop". This child is never called again.

    There is no route that undoes this: putting a family back on the list is a
    new consent call, not a button.
    """
    try:
        stop_child(db, child_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"stopped": child_id}


# ---------------------------------------------------------------------------
# Planning tonight.
# ---------------------------------------------------------------------------


def _plan(
    db: sqlite3.Connection, sentence: str, config: ScoringConfig
) -> dict[str, Any]:
    """Shared by the typed and the spoken route."""
    demo = demo_mode_on()
    try:
        client = build_client()
    except (MissingAPIKey, SarvamCallFailed) as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error": str(exc),
                "hint": "Put your Sarvam key in .env as SARVAM_API_KEY.",
            },
        ) from exc
    try:
        plan = plan_tonight(db, sentence=sentence, config=config, client=client, demo=demo)
    except PlanningFailed as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "error": str(exc),
                "heard": exc.transcript or sentence,
                "hint": exc.hint,
            },
        ) from exc
    return plan.to_dict()


@app.post("/api/plan")
def plan_typed(
    payload: dict[str, Any] = Body(...),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She typed the sentence. Returns a **draft** run; nothing is called."""
    sentence = str(payload.get("sentence") or "").strip()
    if not sentence:
        raise HTTPException(status_code=422, detail="say or type a sentence first")
    return _plan(db, sentence, config)


@app.post("/api/plan/voice")
async def plan_spoken(
    audio: UploadFile = File(...),
    language: str = Form("unknown"),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She pressed the microphone and said it.

    Saaras writes the sentence down, then the typed route's own path runs.  The
    uploaded audio is the teacher's own voice, not a child's, and it is deleted
    as soon as it has been transcribed.
    """
    try:
        client = build_client()
    except (MissingAPIKey, SarvamCallFailed) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    suffix = Path(audio.filename or "note.wav").suffix or ".wav"
    handle, temp_name = tempfile.mkstemp(prefix="paathshaam_note_", suffix=suffix)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(await audio.read())
        sentence = transcribe_teacher(
            temp_path, config, client=client, language_code=language
        )
    except (SarvamCallFailed, CouldNotUnderstand) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        temp_path.unlink(missing_ok=True)

    return _plan(db, sentence, config)


@app.get("/api/runs")
def runs(db: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    """The last few evenings, newest first, for the page's own history list."""
    labels: dict[int, str] = {c.id: c.label for c in list_classes(db)}
    return {
        "runs": [
            {**run.to_dict(), "class_label": labels.get(run.class_id, "")}
            for run in list_runs(db)
        ]
    }


@app.get("/api/runs/{run_id}")
def run_detail(run_id: int, db: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    """The approval screen: the page, the time, and exactly who will be called."""
    try:
        return plan_for_run(db, run_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Approve: the only route that places a call.
# ---------------------------------------------------------------------------


def build_scheduler(
    config: ScoringConfig, *, prefer_instant: bool = False
) -> tuple[Any, list[str]]:
    """Pick how tonight's calls go out, and say what the owner still has to do.

    Demo mode always wins: if ``PAATHSHAAM_DEMO`` is set, no telephone is
    involved whatever else is configured.
    """
    if demo_mode_on():
        return DemoScheduler(config=config), []

    call_config = call_config_or_none()
    if call_config is None:
        return None, [
            "Put the six Voice Agents settings in .env - SARVAM_ORG_ID, "
            "SARVAM_WORKSPACE_ID, SARVAM_AGENT_ID, SARVAM_AGENT_VERSION, "
            "SARVAM_CONNECTION_ID and SARVAM_AGENT_PHONE_NUMBER. "
            "agent/README.md says which dashboard screen each one is on.",
        ]

    webhook_url = public_webhook_url()
    steps: list[str] = []
    if webhook_url is None:
        steps.append(
            "Set PAATHSHAAM_WEBHOOK_BASE in .env to this server's public "
            "address (a cloudflared or ngrok tunnel), or no finished call can "
            "reach us and every reading stays waiting.",
        )
    if prefer_instant:
        return InstantScheduler(config=call_config, webhook_url=webhook_url), steps
    return CampaignScheduler(config=call_config, webhook_url=webhook_url), steps


@app.post("/api/runs/{run_id}/approve")
def approve(
    run_id: int,
    payload: dict[str, Any] = Body(default={}),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """The Approve button. One call per consented child, and not before now.

    ``{"mode": "instant"}`` forces the instant-outbound loop instead of a
    campaign, for a workspace where campaigns are not enabled.
    """
    prefer_instant = str(payload.get("mode") or "").lower() == "instant"
    scheduler, steps = build_scheduler(config, prefer_instant=prefer_instant)
    if scheduler is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": "this server cannot place calls yet",
                "dashboard_steps": steps,
            },
        )

    try:
        result: ScheduleResult = schedule_tonight(db, run_id, scheduler)
    except StoreError as exc:
        # Already approved, or no such run. Not an error the teacher caused.
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except VoiceAgentError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    out = result.to_dict()
    out["dashboard_steps"] = [*steps, *result.dashboard_steps]
    out["demo"] = demo_mode_on()
    return out


# ---------------------------------------------------------------------------
# The morning list.
# ---------------------------------------------------------------------------


@app.get("/api/runs/{run_id}/report")
def report(
    run_id: int,
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """One row per child, the ones who need help first."""
    try:
        return morning_report(db, run_id, config)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/runs/{run_id}/children/{child_id}")
def one_child(
    run_id: int,
    child_id: int,
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """Tonight's page for one child, every word marked as the engine marked it."""
    try:
        return child_detail(db, run_id, child_id, config)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# The webhook Sarvam posts each finished call to.
# ---------------------------------------------------------------------------


def _score_in_background(payload: dict[str, Any]) -> None:
    """Download, score, save and delete, off the request thread.

    Sarvam wants a prompt 200, and scoring a minute of audio through the Saaras
    batch API takes much longer than that, so the work happens here with its own
    connection.
    """
    connection = connect()
    try:
        outcome: Any
        if "connectivity_status" in payload or "campaign_id" in payload:
            outcome = parse_campaign_webhook_payload(payload)
        else:
            outcome = parse_webhook_payload(payload)
        handle_outcome(
            connection,
            outcome,
            call_config=call_config_or_none(),
            config=ScoringConfig.from_env(),
        )
    except Exception as exc:  # noqa: BLE001 - a webhook must never take the app down
        print(f"[call-webhook] could not handle a finished call: {exc}")
    finally:
        connection.close()


@app.post("/call-webhook")
async def call_webhook(
    request: Request, background: BackgroundTasks
) -> dict[str, Any]:
    """Take one finished call from Sarvam, campaign or instant outbound.

    A campaign payload is told apart from an instant-outbound one by its
    ``connectivity_status``/``campaign_id``; the two have genuinely different
    shapes (see :mod:`paathshaam.campaign`).

    The docs do not document a signature on an inline-URL delivery, so the
    only check available is the one-off token in the URL we handed Sarvam.
    """
    load_env()
    token = os.environ.get(WEBHOOK_TOKEN_ENV, "").strip()
    if token and request.query_params.get("token") != token:
        raise HTTPException(status_code=403, detail="bad or missing token")

    try:
        payload = await request.json()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=400, detail="the body is not JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="the body is not an object")

    attempt_id = payload.get("attempt_id")
    if not attempt_id:
        raise HTTPException(status_code=400, detail="the payload has no attempt_id")

    background.add_task(_score_in_background, payload)
    return {"received": attempt_id}


# ---------------------------------------------------------------------------
# The teacher's page itself.
# ---------------------------------------------------------------------------

if FRONTEND_DIR.exists():

    @app.get("/", include_in_schema=False)
    def home() -> FileResponse:
        return FileResponse(FRONTEND_DIR / "index.html")

    app.mount(
        "/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend"
    )

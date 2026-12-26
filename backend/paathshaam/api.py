"""The one backend the teacher's page talks to.

    uvicorn paathshaam.api:app --reload --port 8000

Four screens and one webhook, in the order a teacher meets them:

* ``GET  /``                          the landing page (served from /frontend)
* ``GET  /app``                       her own page, where she says tonight's page
* ``GET  /demo``                      a shortcut to the demo class's morning list
* ``POST /api/classes/{id}/register`` she photographs the class register page
* ``POST /api/plan``                  she says or types "Class 3B, page 32"
* ``POST /api/children/{id}/consent-call``     one consent call to one parent
* ``POST /api/classes/{id}/consent-calls``    everyone who has not answered yet
* ``GET  /api/runs/{id}``             the approval screen: page, time, children
* ``POST /api/runs/{id}/approve``     **the only thing that places a call**
* ``GET  /api/runs/{id}/report``      the morning list, needs-help first
* ``GET  /api/runs/{id}/children/{child_id}``  one child's page, word by word
* ``POST /call-webhook``              Sarvam posts each finished call here

Four rules this module exists to keep:

* Nothing is called until ``/approve``, and ``/approve`` refuses a run that was
  already approved.
* Every number comes from :func:`paathshaam.store.children_to_call`, so a child
  without consent is not callable through any route here.
* A consent flag is set only by a parent's own answer on a consent call, and
  only when that answer is an explicit yes.  Demo mode may not ask at all.
  A child added from a register photo therefore starts uncallable, and stays
  uncallable until their own parent says yes.
* A register photo is deleted the moment Document AI has read it, in a
  ``finally`` block, so it goes even when the read fails.
* ``/call-webhook`` refuses every request that does not carry
  ``PAATHSHAAM_WEBHOOK_TOKEN``, and refuses everything when it is not set.

In demo mode (``PAATHSHAAM_DEMO=1``) ``/approve`` places no call at all and
fills the report in from saved recordings or a simulated reading.  Every
response carries ``demo: true`` so the page can say so on its face.
"""

from __future__ import annotations

import os
import secrets
import sqlite3
import tempfile
from datetime import datetime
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
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .calls import (
    CampaignScheduler,
    InstantScheduler,
    ScheduleResult,
    StartTimePassed,
    handle_outcome,
    schedule_tonight,
    stop_if_asked,
)
from .campaign import (
    ALLOWED_END_TIME,
    ALLOWED_START_TIME,
    inside_allowed_hours,
    parse_campaign_webhook_payload,
    soonest_start,
    start_has_passed,
)
from .consent_call import (
    consent_agent_config,
    handle_consent_outcome,
    is_consent_payload,
    request_consent,
    request_consent_for_class,
)
from .config import REPO_ROOT, MissingAPIKey, ScoringConfig, load_env
from .demo import DemoScheduler, demo_mode_on
from .register import RegisterError, check_row, read_register_photo
from .register_fix import (
    CouldNotUnderstandFix,
    apply_fix,
    forget_fixes_for,
    propose_fix,
    propose_fix_from_audio,
    remember_fix,
    take_fix,
)
from .report import child_detail, morning_report
from .sarvam_client import SarvamCallFailed, build_client
from .seed import DEMO_CLASS_NUMBER, DEMO_SECTION
from .store import (
    ConsentMissing,
    StoreError,
    add_register_upload,
    connect,
    call_time_label,
    consent_states,
    discard_register_upload,
    find_register_row,
    get_class,
    get_run,
    latest_register_upload,
    list_children,
    list_classes,
    list_runs,
    register_row_to_dict,
    register_upload_detail,
    reschedule_run,
    save_register_upload,
    stop_child,
    update_register_row,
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

#: The token Sarvam's webhook URL must carry.  Every request to
#: ``/call-webhook`` is checked against it, and with no token set the endpoint
#: accepts nothing at all: it is the only check Sarvam's inline webhooks allow.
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


def webhook_token() -> str:
    """The secret that every webhook request has to carry, from ``.env``.

    Empty when it has not been set, which is a configuration error rather than
    a mode: ``/call-webhook`` refuses every request until it is set, because an
    open endpoint on a public tunnel is a stranger's POST writing into a
    child's results.
    """
    load_env()
    return os.environ.get(WEBHOOK_TOKEN_ENV, "").strip()


def public_webhook_url() -> str | None:
    """The address Sarvam should post finished calls to, from ``.env``.

    ``PAATHSHAAM_WEBHOOK_BASE`` is the public base of this server, for example
    a cloudflared tunnel's ``https://abc.trycloudflare.com``.  Without it, or
    without ``PAATHSHAAM_WEBHOOK_TOKEN``, the calls still go out but nothing
    tells us when they finish: a URL is never handed to Sarvam without the
    token, since the endpoint would refuse the delivery anyway.
    """
    load_env()
    base = os.environ.get("PAATHSHAAM_WEBHOOK_BASE", "").strip().rstrip("/")
    token = webhook_token()
    if not base or not token:
        return None
    return f"{base}/call-webhook?token={token}"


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
    if not os.environ.get("PAATHSHAAM_WEBHOOK_BASE", "").strip():
        blockers.append(
            "PAATHSHAAM_WEBHOOK_BASE is not set, so Sarvam cannot tell us when "
            "a call finishes"
        )
    if not webhook_token():
        blockers.append(
            "PAATHSHAAM_WEBHOOK_TOKEN is not set. /call-webhook refuses every "
            "request without it, so no finished call can reach us at all."
        )
    consent_blocker = ""
    try:
        consent_agent_config(call_config) if call_config else None
    except (MissingCallConfig, MissingAPIKey) as exc:
        consent_blocker = str(exc)
    if consent_blocker:
        blockers.append(consent_blocker)

    return {
        "demo_mode": demo,
        "can_place_calls": call_config is not None and not demo,
        # The consent call needs its own agent and a reachable webhook: a
        # parent's answer that cannot get back to us is worse than not asking.
        "can_ask_for_consent": (
            not demo
            and call_config is not None
            and not consent_blocker
            and public_webhook_url() is not None
        ),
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
    states = consent_states(db, class_id)
    return {
        "class": school_class.to_dict(),
        "children": [
            {**child.to_dict(), "consent_call": states.get(child.id)} for child in kids
        ],
        "will_be_called": sum(1 for c in kids if c.may_be_called),
        "needing_consent": sum(
            1 for c in kids if not c.consent and not c.stopped
        ),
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
# The consent call: the only way a parent's yes gets into the store.
# ---------------------------------------------------------------------------


def consent_call_config() -> VoiceAgentConfig:
    """The consent agent's settings, or a readable refusal.

    Demo mode is refused outright rather than simulated.  A pretend yes is not
    consent, and the one thing in this app that may never be faked for a demo
    video is a parent agreeing to have their child called.
    """
    if demo_mode_on():
        raise HTTPException(
            status_code=409,
            detail={
                "error": "consent is never asked for in demo mode",
                "hint": (
                    "A simulated yes is not a parent's consent. Turn "
                    "PAATHSHAAM_DEMO off and place the consent call for real, "
                    "or set the flag by hand for a number whose owner has "
                    "agreed in person."
                ),
            },
        )
    try:
        return consent_agent_config()
    except (MissingCallConfig, MissingAPIKey) as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error": str(exc),
                "hint": "agent/README.md says how to create the consent agent.",
            },
        ) from exc


def consent_webhook_url() -> str:
    """Where the parent's answer comes back to, or a refusal to call at all.

    A consent call with nowhere to report to would ask a parent a question and
    then throw the answer away, which would mean asking them again.  Better not
    to ring them.
    """
    url = public_webhook_url()
    if url is None:
        raise HTTPException(
            status_code=503,
            detail={
                "error": (
                    "a consent call cannot be placed without a reachable "
                    "webhook: the parent's answer would be lost"
                ),
                "hint": (
                    "Set PAATHSHAAM_WEBHOOK_BASE to this server's public "
                    "address (a cloudflared or ngrok tunnel) and "
                    f"{WEBHOOK_TOKEN_ENV} to a secret of your own, then try "
                    "again."
                ),
            },
        )
    return url


@app.post("/api/children/{child_id}/consent-call")
def ask_one_for_consent(
    child_id: int,
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """Ask one parent for consent. The phone rings now.

    Nothing is recorded here: the flag is set only when the parent's own answer
    comes back to ``/call-webhook``.
    """
    call_config = consent_call_config()
    webhook_url = consent_webhook_url()
    try:
        placed = request_consent(
            db,
            child_id,
            config=call_config,
            webhook_url=webhook_url,
            call_time=config.default_call_time,
        )
    except ConsentMissing as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except VoiceAgentError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        "asked": [placed.to_dict()],
        "problems": [],
        "note": (
            "nothing is recorded until the parent's answer comes back; only an "
            "explicit yes sets consent"
        ),
    }


@app.post("/api/classes/{class_id}/consent-calls")
def ask_class_for_consent(
    class_id: int,
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """Ask everyone in the class who has not answered yet.

    A family who already said yes is not asked again, and a family who said stop
    is never asked again at all.
    """
    try:
        get_class(db, class_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    call_config = consent_call_config()
    webhook_url = consent_webhook_url()
    placed, problems = request_consent_for_class(
        db,
        class_id,
        config=call_config,
        webhook_url=webhook_url,
        call_time=config.default_call_time,
    )
    return {
        "asked": [call.to_dict() for call in placed],
        "problems": problems,
        "note": (
            "nothing is recorded until each parent's answer comes back; only an "
            "explicit yes sets consent"
        ),
    }


# ---------------------------------------------------------------------------
# The class register photo: Document AI reads it, she checks it, then it saves.
# ---------------------------------------------------------------------------


def _register_row_or_404(
    db: sqlite3.Connection, upload_id: int, row_index: int
) -> Any:
    try:
        return find_register_row(db, upload_id, row_index=row_index)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/classes/{class_id}/register")
async def upload_register(
    class_id: int,
    photo: UploadFile = File(...),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She photographed one page of her class register.

    Document AI Extract reads the rows, **the photo is deleted**, and the rows
    come back as a draft for her to check.  Not one of them is a child yet:
    ``POST /api/register/{id}/save`` is the only route that writes to the
    ``children`` table, and every row it writes starts with no consent.
    """
    try:
        school_class = get_class(db, class_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    try:
        client = build_client(timeout_seconds=config.doc_ai_timeout_seconds)
    except (MissingAPIKey, SarvamCallFailed) as exc:
        raise HTTPException(
            status_code=503,
            detail={
                "error": str(exc),
                "hint": "Put your Sarvam key in .env as SARVAM_API_KEY.",
            },
        ) from exc

    suffix = Path(photo.filename or "register.jpg").suffix or ".jpg"
    handle, temp_name = tempfile.mkstemp(prefix="paathshaam_register_", suffix=suffix)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(await photo.read())
        rows, notes = read_register_photo(
            temp_path, school_class.language_code, config, client=client
        )
    except RegisterError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SarvamCallFailed as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        # The photo of a class register holds every child's name and every
        # parent's number. It is deleted here, whether the read worked or not,
        # and no copy of it is written anywhere else.
        temp_path.unlink(missing_ok=True)

    upload_id = add_register_upload(
        db,
        class_id=class_id,
        filename=Path(photo.filename or "register.jpg").name,
        rows=rows,
        notes=notes,
    )
    return {
        **register_upload_detail(db, upload_id),
        "class": school_class.to_dict(),
        "photo_deleted": True,
        "note": (
            "nothing is saved yet. Check the rows, fix anything marked, then "
            "press Save - and every child saved starts with no consent."
        ),
    }


@app.get("/api/classes/{class_id}/register")
def current_register(
    class_id: int, db: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    """The register page she is part way through checking, if there is one."""
    try:
        get_class(db, class_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    upload = latest_register_upload(db, class_id)
    if upload is None:
        return {"upload_id": None, "rows": [], "counts": {"rows": 0}}
    return register_upload_detail(db, int(upload["id"]))


@app.get("/api/register/{upload_id}")
def register_detail(
    upload_id: int, db: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    """One read register page and its rows, marked as they were checked."""
    try:
        return register_upload_detail(db, upload_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/register/{upload_id}/rows/{row_index}")
def fix_register_row_typed(
    upload_id: int,
    row_index: int,
    payload: dict[str, Any] = Body(...),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """Correct one row by typing it, for a laptop with a keyboard to hand.

    The spoken route is the one the teacher uses; this is its plain twin, and
    it runs the same checks, so a typed number that is not ten digits stays
    marked just as a misheard one does.
    """
    from .register import RegisterRow

    stored = _register_row_or_404(db, upload_id, row_index)
    row = RegisterRow(
        row_index=stored["row_index"],
        roll_number=stored["roll_number"],
        child_name=stored["child_name"],
        parent_name=stored["parent_name"],
        parent_phone=stored["parent_phone"],
        phone_as_read=stored["phone_as_read"],
        name_confidence=stored["name_confidence"],
        phone_confidence=stored["phone_confidence"],
    )

    changes: dict[str, Any] = {}
    if "child_name" in payload:
        row.child_name = str(payload["child_name"]).strip()
        row.name_confidence = None
        changes.update({"child_name": row.child_name, "name_confidence": None})
    if "parent_name" in payload:
        row.parent_name = str(payload["parent_name"]).strip()
        changes["parent_name"] = row.parent_name
    if "roll_number" in payload:
        try:
            row.roll_number = int(payload["roll_number"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(
                status_code=422, detail="a roll number has to be a number"
            ) from exc
        changes["roll_number"] = row.roll_number
    if "parent_phone" in payload:
        row.phone_as_read = str(payload["parent_phone"]).strip()
        row.phone_confidence = None
        changes.update(
            {"phone_as_read": row.phone_as_read, "phone_confidence": None}
        )
    if not changes:
        raise HTTPException(
            status_code=422,
            detail="say which field to change: child_name, parent_name, "
            "parent_phone or roll_number",
        )

    check_row(row, config)
    if "parent_phone" in payload:
        changes["parent_phone"] = row.parent_phone
    try:
        updated = update_register_row(db, upload_id, row_index, changes, row.problems)
    except StoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"row": register_row_to_dict(updated)}


def _fix_refused(exc: CouldNotUnderstandFix) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={
            "error": str(exc),
            "heard": exc.transcript,
            "missing": exc.missing,
        },
    )


@app.post("/api/register/{upload_id}/fix/voice")
async def fix_register_row_spoken(
    upload_id: int,
    audio: UploadFile = File(...),
    language: str = Form("unknown"),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She said "roll 12, number 98765 43210". **Nothing is changed yet.**

    Saaras writes the sentence down and Sarvam 105B turns it into a row, a
    column and a value.  What comes back is a proposal with one line describing
    it, and a token; the change is written only when she posts that token to
    ``/confirm``.  Her audio is deleted as soon as it is transcribed.
    """
    try:
        client = build_client()
    except (MissingAPIKey, SarvamCallFailed) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc

    suffix = Path(audio.filename or "fix.wav").suffix or ".wav"
    handle, temp_name = tempfile.mkstemp(prefix="paathshaam_fix_", suffix=suffix)
    temp_path = Path(temp_name)
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(await audio.read())
        fix = propose_fix_from_audio(
            temp_path, db, upload_id, config, client=client, language_code=language
        )
    except CouldNotUnderstandFix as exc:
        raise _fix_refused(exc) from exc
    except SarvamCallFailed as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    finally:
        temp_path.unlink(missing_ok=True)

    return {
        **fix.to_dict(),
        "token": remember_fix(fix),
        "note": "nothing has changed yet - press Confirm to make this change",
    }


@app.post("/api/register/{upload_id}/fix/text")
def fix_register_row_said(
    upload_id: int,
    payload: dict[str, Any] = Body(...),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """The spoken route with the sentence already written down.

    This is how the spoken correction is tried without a microphone, and it is
    the route the tests drive.
    """
    sentence = str(payload.get("sentence") or "").strip()
    if not sentence:
        raise HTTPException(status_code=422, detail="say or type a correction first")
    try:
        client = build_client()
    except (MissingAPIKey, SarvamCallFailed) as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    try:
        fix = propose_fix(sentence, db, upload_id, config, client=client)
    except CouldNotUnderstandFix as exc:
        raise _fix_refused(exc) from exc
    except SarvamCallFailed as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {
        **fix.to_dict(),
        "token": remember_fix(fix),
        "note": "nothing has changed yet - press Confirm to make this change",
    }


@app.post("/api/register/{upload_id}/fix/confirm")
def confirm_register_fix(
    upload_id: int,
    payload: dict[str, Any] = Body(...),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She pressed Confirm. Now the row changes.

    The token is spent on use, so a double press cannot apply the same
    correction twice.
    """
    try:
        fix = take_fix(str(payload.get("token") or ""))
    except StoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if fix.upload_id != upload_id:
        raise HTTPException(
            status_code=409, detail="that correction belongs to another register page"
        )
    try:
        return apply_fix(db, fix, config)
    except StoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/register/{upload_id}/save")
def save_register(
    upload_id: int,
    payload: dict[str, Any] = Body(default={}),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """She checked the rows. Save them as children, **with no consent**.

    A row that still has a problem is refused rather than saved, so a number
    that is not ten digits never becomes a child at all.  ``{"skip_unfixed":
    true}`` saves the good rows and leaves the rest in the draft for her to come
    back to.
    """
    try:
        result = save_register_upload(
            db, upload_id, skip_unfixed=bool(payload.get("skip_unfixed"))
        )
    except StoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    forget_fixes_for(upload_id)
    return {**result, **register_upload_detail(db, upload_id)}


@app.delete("/api/register/{upload_id}")
def discard_register(
    upload_id: int, db: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    """Throw the reading away: a bad photo, or the wrong page."""
    try:
        discard_register_upload(db, upload_id)
    except StoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    forget_fixes_for(upload_id)
    return {"discarded": upload_id}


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


def parse_new_call_time(raw: str, *, now: datetime | None = None) -> datetime:
    """Read the time the teacher picked on the late-approval screen.

    Accepts ``"now"``, a bare ``"19:30"`` - meaning tonight - and a full
    ``"2026-12-26T19:30"``.  Raises :class:`ValueError` with a line she can read.
    """
    now = now or datetime.now()
    text = raw.strip()
    if text.lower() == "now":
        return soonest_start(now=now)
    try:
        if len(text) <= 5 and ":" in text:
            hour, minute = (int(part) for part in text.split(":", 1))
            when = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        else:
            when = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(
            f"{raw!r} is not a time this app can read; say it as 19:30"
        ) from exc
    if start_has_passed(when, now=now):
        raise ValueError(
            f"{when.strftime('%H:%M')} has passed too; pick a time that is "
            "still ahead, or start now"
        )
    return when


def late_approval_choice(run: Any, *, now: datetime | None = None) -> dict[str, Any]:
    """What the screen offers when Approve is pressed after the planned time.

    A choice, not an error: start now, or move tonight to a time she picks.
    Nothing has been scheduled when this is returned.
    """
    now = now or datetime.now()
    start_now = soonest_start(now=now)
    return {
        "error": (
            f"tonight's calls were planned for {call_time_label(run.call_at)}, "
            "which has "
            "passed. Nothing has been scheduled."
        ),
        "code": "start_time_passed",
        "hint": (
            "A Sarvam campaign starts itself at the time it was given and "
            "cannot be given one in the past. Approve again with "
            '{"when": "now"} or {"when": "19:30"}.'
        ),
        "planned_for": run.call_at,
        "options": {
            "start_now": start_now.isoformat(timespec="minutes"),
            "start_now_label": start_now.strftime("%H:%M"),
            "pick_a_time": True,
            "allowed_hours": f"{ALLOWED_START_TIME}-{ALLOWED_END_TIME}",
            "start_now_is_inside_allowed_hours": inside_allowed_hours(start_now),
        },
    }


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

    ``{"when": "now"}`` or ``{"when": "19:30"}`` answers the late-approval
    question: a campaign cannot be given a start time that has already gone, so
    approving a 7 pm run at 7:05 comes back as a **409 with a choice** until one
    of those is sent.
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

    moved_to: str | None = None
    if getattr(scheduler, "dials_at_the_planned_time", False):
        try:
            run = get_run(db, run_id)
        except StoreError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        if start_has_passed(datetime.fromisoformat(run.call_at)):
            chosen = str(payload.get("when") or "").strip()
            if not chosen:
                # Nothing is scheduled and the run stays a draft, so she can
                # approve it again the moment she has picked a time.
                raise HTTPException(
                    status_code=409, detail=late_approval_choice(run)
                )
            try:
                when = parse_new_call_time(chosen)
                run = reschedule_run(
                    db, run_id, when.isoformat(timespec="minutes")
                )
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail={"error": str(exc), "code": "bad_time"},
                ) from exc
            except StoreError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            moved_to = run.call_at

    try:
        result: ScheduleResult = schedule_tonight(db, run_id, scheduler)
    except StartTimePassed as exc:
        raise HTTPException(
            status_code=409, detail=late_approval_choice(get_run(db, run_id))
        ) from exc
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
    if moved_to:
        out["moved_to"] = moved_to
        out["notes"] = [
            f"approved after the planned time, so tonight's calls were moved to "
            f"{datetime.fromisoformat(moved_to).strftime('%H:%M')}",
            *out["notes"],
        ]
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

    Three kinds of payload arrive at the one endpoint: a consent call, a
    campaign reading call and an instant-outbound reading call.  A consent call
    is told apart by the ``purpose`` we put in its own metadata, and the two
    reading shapes by ``connectivity_status``/``campaign_id``.
    """
    connection = connect()
    try:
        outcome: Any
        if is_consent_payload(payload):
            print(
                "[call-webhook] "
                + handle_consent_outcome(
                    connection, payload, parse_webhook_payload(payload)
                )
            )
            return

        if "connectivity_status" in payload or "campaign_id" in payload:
            outcome = parse_campaign_webhook_payload(payload)
        else:
            outcome = parse_webhook_payload(payload)

        # Before anything else: a family can ask us to stop on any call.
        stopped = stop_if_asked(connection, payload, outcome)
        if stopped:
            print(f"[call-webhook] {stopped}")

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
    **Every** request is checked against it, and if no token is configured at
    all the endpoint refuses everything rather than accepting anything: this URL
    lives on a public tunnel, and what it writes into is children's results.
    """
    token = webhook_token()
    if not token:
        raise HTTPException(
            status_code=503,
            detail=(
                f"{WEBHOOK_TOKEN_ENV} is not set, so this endpoint accepts "
                "nothing. Put a secret of your own in .env and use the URL "
                "/api/settings reports."
            ),
        )
    given = request.query_params.get("token") or request.headers.get(
        "X-Paathshaam-Token", ""
    )
    if not secrets.compare_digest(str(given), token):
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


def _demo_class_id(db: sqlite3.Connection) -> int | None:
    """Class 3B, the one :mod:`paathshaam.seed` makes, if it is on the register.

    ``None`` when nothing matches, which means "any class will do": a register
    read off a photograph has real classes in it and no demo class at all.
    """
    for school_class in list_classes(db):
        if (
            school_class.class_number == DEMO_CLASS_NUMBER
            and school_class.section == DEMO_SECTION
        ):
            return school_class.id
    return None


# ---------------------------------------------------------------------------
# The teacher's page itself.
# ---------------------------------------------------------------------------

if FRONTEND_DIR.exists():

    @app.get("/", include_in_schema=False)
    def landing() -> FileResponse:
        """The landing page: what Paathshaam is, for somebody who just arrived."""
        return FileResponse(FRONTEND_DIR / "landing.html")

    @app.get("/app", include_in_schema=False)
    def home() -> FileResponse:
        """The teacher's own page, where she says tonight's page."""
        return FileResponse(FRONTEND_DIR / "app.html")

    @app.get("/demo", include_in_schema=False)
    def demo_report(db: sqlite3.Connection = Depends(get_db)) -> RedirectResponse:
        """The landing page's "See the demo class" button.

        The demo class's newest evening, so the button can stay a plain link
        with no run number baked into the markup.  Before any evening has been
        planned there is no morning list to show yet, so she lands on her own
        page instead, which is where one is made.
        """
        class_id = _demo_class_id(db)
        for run in list_runs(db):
            if class_id is None or run.class_id == class_id:
                return RedirectResponse(f"/report.html?run={run.id}", status_code=302)
        return RedirectResponse("/app?demo=no-run", status_code=302)

    app.mount(
        "/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend"
    )

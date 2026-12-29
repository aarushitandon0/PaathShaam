"""The one backend the teacher's page talks to.

    uvicorn paathshaam.api:app --reload --port 8000

The screens and the webhook, in the order a teacher meets them:

* ``GET  /``                          the landing page (served from /frontend)
* ``GET  /login``                     sign in, or sign up
* ``POST /api/auth/signup``           a new teacher's account
* ``POST /api/auth/signin``           sign in; sets the session cookie
* ``POST /api/auth/signout``          sign out; the session row is deleted
* ``GET  /api/auth/me``               who is signed in, and her profile
* ``POST /api/teacher/profile``       her name, school, classes, language, time
* ``GET  /app``                       her own page, where she sets tonight's page
* ``GET  /demo``                      a shortcut to the demo class's morning list
* ``POST /api/classes/{id}/register`` she photographs the class register page
* ``POST /api/classes/{id}/books``    she uploads the class's textbook PDF, or a
                                      photograph of one page
* ``GET  /api/classes/{id}/books``    that class's shelf
* ``GET  /api/books/{id}/page-view``  the page itself, to show beside the text
* ``POST /api/understand``            she says or types "Class 3B, page 32"; this
                                      only **fills in the form** for her to check
* ``POST /api/reading``               the form: this class, this book, this page
* ``GET  /api/runs/{id}``             the confirm and approve screens
* ``POST /api/runs/{id}/confirm``     she has read the page: **the safety step**
                                      and the two questions are written from it
* ``POST /api/runs/{id}/questions``   her corrections to those two questions
* ``POST /api/runs/{id}/approve``     **the only thing that places a call**
* ``GET  /api/runs/{id}/report``      the morning list, needs-help first
* ``GET  /api/runs/{id}/children/{child_id}``  one child's page, word by word
* ``POST /call-webhook``              Sarvam posts each finished call here

The rules this module exists to keep:

* **Every** route under ``/api/`` needs a signed-in teacher, and a teacher only
  ever sees her own classes and children: each one depends on
  :func:`current_teacher` and reaches its data through a class checked against
  her id.  ``test_login_required.py`` walks this module's own route table and
  fails if a new route is ever added without it.  The two exceptions are the
  four ``/api/auth/`` routes, which are how one signs in, and ``/call-webhook``,
  which is Sarvam's and is guarded by its own token instead.
* Nothing is called until ``/approve``; ``/approve`` refuses a run that was
  already approved, and refuses a page **no teacher has confirmed**.
* The two questions the call asks are written **only from confirmed text**, and
  only inside ``/confirm``, after the text has been saved.
  :func:`paathshaam.store.save_run_questions` refuses an unconfirmed run, so
  there is no route or script that can write a question from a page nobody read.
* Every number comes from :func:`paathshaam.store.children_to_call`, so a child
  without consent is not callable through any route here.
* A consent flag is set only by a parent's own answer on a consent call, and
  only when that answer is an explicit yes.  Demo mode may not ask at all.
  A child added from a register photo therefore starts uncallable, and stays
  uncallable until their own parent says yes.
* A register photo is deleted the moment Document AI has read it, in a
  ``finally`` block, so it goes even when the read fails.
* ``/call-webhook`` refuses every request that does not carry
  ``PAATHSHAAM_WEBHOOK_TOKEN``, and refuses everything when it is not set.  It
  carries no cookie and needs none: it is the one route a teacher never visits.

In demo mode (``PAATHSHAAM_DEMO=1``) ``/approve`` places no call at all and
fills the report in from saved recordings or a simulated reading.  Every
response carries ``demo: true`` so the page can say so on its face.
"""

from __future__ import annotations

import os
import re
import secrets
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from fastapi import (
    BackgroundTasks,
    Body,
    Cookie,
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, RedirectResponse
from starlette.background import BackgroundTask
from fastapi.staticfiles import StaticFiles

from . import __version__
from .auth import (
    SESSION_COOKIE,
    AuthError,
    BadCredentials,
    WeakPassword,
    clear_session_cookie,
    close_session,
    open_session,
    require_teacher,
    set_session_cookie,
    sign_in,
    sign_up,
    teacher_for_token,
)
from .bookshelf import (
    BookshelfError,
    PassageRefused,
    check_passage,
    file_for,
    forget_cached_pages,
    save_uploaded_book,
)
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
from .questions import PageQuestion, QuestionsRefused, write_questions
from .demo import DemoScheduler, demo_mode_on
from .doc_ai import PdfError, slice_one_page
from .normalize import CALL_LANGUAGE_NAMES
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
from .seed import DEMO_CLASS_NUMBER, DEMO_EMAIL, DEMO_SECTION
from .store import (
    ConsentMissing,
    EmailAlreadyUsed,
    NotYourClass,
    PageNotInBook,
    PassageNotConfirmed,
    StoreError,
    Teacher,
    add_register_upload,
    add_run_note,
    confirm_passage,
    connect,
    call_time_label,
    consent_states,
    delete_textbook_upload,
    discard_register_upload,
    find_class,
    find_register_row,
    find_teacher_by_email,
    get_child,
    get_register_upload,
    get_class,
    get_run,
    get_textbook_upload,
    latest_register_upload,
    list_children,
    list_classes,
    list_runs,
    list_textbook_uploads,
    QUESTIONS_SOURCE_MODEL,
    QUESTIONS_SOURCE_TEACHER,
    question_row_to_dict,
    question_rows,
    register_row_to_dict,
    register_upload_detail,
    save_run_questions,
    reschedule_run,
    save_register_upload,
    stop_child,
    update_register_row,
    update_teacher_profile,
)
from .tonight import PlanningFailed, plan_for_run, plan_from_form
from .understand import CouldNotUnderstand, transcribe_teacher, understand_text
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


def current_teacher(
    session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
    db: sqlite3.Connection = Depends(get_db),
) -> Teacher:
    """The signed-in teacher, or a 401 before the route's body runs at all.

    This is the single dependency every data route hangs off.  FastAPI caches
    ``Depends(get_db)`` within one request, so this shares the route's own
    connection rather than opening a second one.
    """
    return require_teacher(db, session)


def signed_in_or_none(
    session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
    db: sqlite3.Connection = Depends(get_db),
) -> Teacher | None:
    """Who is signed in, if anybody.  For the screens that redirect instead."""
    return teacher_for_token(db, session)


def owned_class(
    db: sqlite3.Connection, class_id: int, teacher: Teacher) -> Any:
    """One of her own classes, or a 404.

    A class that is not hers is answered as "there is no such class", never as
    "that is not yours": the second wording would tell her that somebody else
    has a Class 3B.
    """
    try:
        return get_class(db, class_id, teacher.id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def owned_register_upload(
    db: sqlite3.Connection, upload_id: int, teacher: Teacher
) -> Any:
    """One read register page, but only if its class is on her register.

    The register routes are addressed by upload id rather than by class, so
    this is where they are tied back to a teacher.  As everywhere else, a page
    that is not hers is answered "there is no such page".
    """
    try:
        upload = get_register_upload(db, upload_id)
        get_class(db, int(upload["class_id"]), teacher.id)
    except StoreError as exc:
        raise HTTPException(
            status_code=404, detail=f"there is no register page {upload_id}"
        ) from exc
    return upload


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
# Signing in.  The four routes that do not themselves need a session, because
# they are how one is got.
# ---------------------------------------------------------------------------


@app.post("/api/auth/signup")
def signup(
    response: Response,
    payload: dict[str, Any] = Body(...),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Make one teacher's account and sign her straight in.

    The password is hashed before it is stored and is not written anywhere
    else - not to a log, not into this response, not into the database.
    """
    try:
        teacher = sign_up(
            db,
            email=str(payload.get("email") or ""),
            password=str(payload.get("password") or ""),
            name=str(payload.get("name") or ""),
            school_name=str(payload.get("school_name") or ""),
            classes_taught=str(payload.get("classes_taught") or ""),
            language_code=str(payload.get("language_code") or "hi-IN"),
            default_call_time=str(payload.get("default_call_time") or "19:00"),
        )
    except WeakPassword as exc:
        raise HTTPException(
            status_code=422, detail={"error": str(exc), "code": "weak_password"}
        ) from exc
    except EmailAlreadyUsed as exc:
        raise HTTPException(
            status_code=409, detail={"error": str(exc), "code": "email_in_use"}
        ) from exc
    except AuthError as exc:
        raise HTTPException(status_code=422, detail={"error": str(exc)}) from exc

    token, expires = open_session(db, teacher)
    set_session_cookie(response, token, expires)
    return {"teacher": teacher.to_dict(), "signed_in": True}


@app.post("/api/auth/signin")
def signin(
    response: Response,
    payload: dict[str, Any] = Body(...),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Sign in.  A wrong address and a wrong password give the same answer."""
    try:
        teacher = sign_in(
            db,
            email=str(payload.get("email") or ""),
            password=str(payload.get("password") or ""),
        )
    except BadCredentials as exc:
        raise HTTPException(
            status_code=401,
            detail={"error": str(exc), "code": "bad_credentials"},
        ) from exc

    token, expires = open_session(db, teacher)
    set_session_cookie(response, token, expires)
    return {"teacher": teacher.to_dict(), "signed_in": True}


@app.post("/api/auth/signout")
def signout(
    response: Response,
    session: str | None = Cookie(default=None, alias=SESSION_COOKIE),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Sign out.  The session row goes, so the cookie stops meaning anything."""
    close_session(db, session)
    clear_session_cookie(response)
    return {"signed_in": False}


@app.get("/api/auth/me")
def whoami(
    teacher: Teacher | None = Depends(signed_in_or_none),
) -> dict[str, Any]:
    """Who is signed in.  Answers 200 with ``signed_in: false`` when nobody is.

    This one route does not refuse an anonymous caller, because every screen
    asks it first in order to find out whether to show itself or send her to
    the sign-in page.  It returns nothing about anybody who is not signed in.
    """
    if teacher is None:
        return {"signed_in": False, "teacher": None}
    return {"signed_in": True, "teacher": teacher.to_dict()}


@app.get("/api/auth/demo-account")
def demo_account_exists(db: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    """Whether this build has the judges' demo account on it.

    The sign-in page asks this so that it offers a "fill in the demo login"
    button on the hackathon build and **not** on a real school's, where such a
    button would be nothing but confusing.  It is open to anybody signed out,
    because the sign-in page is the only thing that asks it and a signed-out
    visitor is exactly who it is for.  All it returns is one boolean: no
    address, no password, nothing about any other account, and nothing at all
    about any class, child or teacher.
    """
    return {"exists": find_teacher_by_email(db, DEMO_EMAIL) is not None}


# ---------------------------------------------------------------------------
# Her profile.  Her name and her school are the greeting the call says out
# loud, so this is not decoration: `update_teacher_profile` writes them onto
# her classes, which is where `calls.agent_variables_for` reads them from.
# ---------------------------------------------------------------------------


@app.get("/api/teacher/profile")
def read_profile(teacher: Teacher = Depends(current_teacher)) -> dict[str, Any]:
    """Her profile, as the top of her page shows it."""
    return {"teacher": teacher.to_dict()}


@app.post("/api/teacher/profile")
def save_profile(
    payload: dict[str, Any] = Body(...),
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Save her profile.  Returns it as it now is.

    The call time is checked here rather than at the point a call goes out,
    because "7 in the evening" typed wrongly is something she can see and fix
    now, and an unreadable time found at dialling time is an evening lost.
    """
    call_time = str(payload.get("default_call_time") or teacher.default_call_time)
    if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", call_time.strip()):
        raise HTTPException(
            status_code=422,
            detail={
                "error": f"{call_time!r} is not a time this app can read",
                "hint": "Say it as a 24-hour time, for example 19:00.",
            },
        )
    language = str(payload.get("language_code") or teacher.language_code).strip()
    if language and language not in CALL_LANGUAGE_NAMES:
        raise HTTPException(
            status_code=422,
            detail={
                "error": f"Paathshaam cannot run a call in {language!r}",
                "hint": (
                    "A call needs a Bulbul voice, so the languages are: "
                    + ", ".join(sorted(CALL_LANGUAGE_NAMES))
                ),
            },
        )
    updated = update_teacher_profile(
        db,
        teacher.id,
        name=str(payload.get("name") or "").strip(),
        school_name=str(payload.get("school_name") or "").strip(),
        classes_taught=str(payload.get("classes_taught") or "").strip(),
        language_code=language or "hi-IN",
        default_call_time=call_time.strip(),
    )
    return {"teacher": updated.to_dict(), "saved": True}


# ---------------------------------------------------------------------------
# The class's bookshelf: the textbook she uploaded.
# ---------------------------------------------------------------------------


@app.get("/api/classes/{class_id}/books")
def class_books(
    class_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Every textbook on one of her classes' shelves, newest first."""
    school_class = owned_class(db, class_id, teacher)
    return {
        "class": school_class.to_dict(),
        "books": [book.to_dict() for book in list_textbook_uploads(db, class_id)],
    }


@app.post("/api/classes/{class_id}/books")
async def upload_book(
    class_id: int,
    book: UploadFile = File(...),
    book_name: str = Form(""),
    subject: str = Form(""),
    first_printed_page: int = Form(1),
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """She uploaded the class's textbook: the whole PDF, or one photographed page.

    Nothing is read off it here and no Document AI page is paid for: the file
    is checked, its length counted, and put on the shelf.  A page is read only
    when she asks for one, by ``POST /api/reading``.

    ``first_printed_page`` is the number printed on the PDF's *first* page.  A
    chapter downloaded from ncert.nic.in often starts at printed page 28, and
    setting this is what makes "page 32" mean the page she and the child see.
    """
    school_class = owned_class(db, class_id, teacher)
    try:
        saved = save_uploaded_book(
            db,
            class_id=class_id,
            teacher_id=teacher.id,
            filename=book.filename or "textbook.pdf",
            source=await book.read(),
            book_name=book_name,
            subject=subject,
            language_code=school_class.language_code,
            first_printed_page=first_printed_page,
        )
    except BookshelfError as exc:
        raise HTTPException(status_code=422, detail={"error": str(exc)}) from exc
    except StoreError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    return {
        "book": saved.to_dict(),
        "class": school_class.to_dict(),
        "note": (
            "nothing has been read off it yet. Pick a page to set tonight's "
            "reading, and check the text before you confirm it."
        ),
    }


@app.delete("/api/books/{upload_id}")
def remove_book(
    upload_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Take a book off the shelf, and delete the file with it.

    An evening already planned from this book keeps its confirmed text - that
    is what the children were read - and only loses the page image.
    """
    try:
        get_textbook_upload(db, upload_id, teacher.id)
        path = delete_textbook_upload(db, upload_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    Path(path).unlink(missing_ok=True)
    forget_cached_pages(upload_id)
    return {"removed": upload_id}


@app.get("/api/books/{upload_id}/page-view")
def book_page_view(
    upload_id: int,
    page: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> FileResponse:
    """The page itself, so the confirm screen can put it beside the text.

    A photographed page comes back as the photograph.  A page of a PDF comes
    back as that **one page** cut out of it, never the whole book: what she is
    checking is one page, and a browser renders a one-page PDF on its own.
    """
    try:
        upload = get_textbook_upload(db, upload_id, teacher.id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    try:
        path = file_for(upload)
        if upload.is_page_photo:
            return FileResponse(
                path, media_type=upload.media_type, filename=upload.filename
            )
        pdf_page = upload.pdf_page_for(page)
    except PageNotInBook as exc:
        raise HTTPException(
            status_code=404, detail={"error": str(exc), "code": "page_not_in_book"}
        ) from exc
    except BookshelfError as exc:
        raise HTTPException(status_code=410, detail={"error": str(exc)}) from exc

    # Cut into a temporary file that is deleted after the response is sent.
    # This is a printed textbook page, so there is nothing private in it; it is
    # cleaned up because leaving one file per page view behind is untidy.
    handle, temp_name = tempfile.mkstemp(prefix="paathshaam_page_", suffix=".pdf")
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        slice_one_page(path, pdf_page, temp_path)
    except PdfError as exc:
        temp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=404, detail={"error": str(exc)}) from exc
    return FileResponse(
        temp_path,
        media_type="application/pdf",
        filename=f"page-{page}.pdf",
        background=BackgroundTask(temp_path.unlink, missing_ok=True),
    )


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
def settings(teacher: Teacher = Depends(current_teacher)) -> dict[str, Any]:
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
        # Her own usual time, which is what the form fills in, falling back to
        # the server's default for a teacher who has not set one.
        "default_call_time": teacher.default_call_time or config.default_call_time,
        "teacher": teacher.to_dict(),
    }


# ---------------------------------------------------------------------------
# The class list.
# ---------------------------------------------------------------------------


@app.get("/api/classes")
def classes(
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """**Her** classes, with how many children of each may be called.

    Only hers: :func:`paathshaam.store.list_classes` is given her id, so
    another teacher's Class 3B is not in this list and cannot be reached from
    it.
    """
    out = []
    for school_class in list_classes(db, teacher.id):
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
    class_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """One of her classes' children, with the consent flag that decides who is called."""
    school_class = owned_class(db, class_id, teacher)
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


def owned_child(db: sqlite3.Connection, child_id: int, teacher: Teacher) -> Any:
    """One child, but only one of hers."""
    try:
        child = get_child(db, child_id)
        get_class(db, child.class_id, teacher.id)
    except StoreError as exc:
        raise HTTPException(
            status_code=404, detail=f"there is no child {child_id} in your classes"
        ) from exc
    return child


@app.post("/api/children/{child_id}/stop")
def stop(
    child_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Someone said "stop". This child is never called again.

    There is no route that undoes this: putting a family back on the list is a
    new consent call, not a button.
    """
    owned_child(db, child_id, teacher)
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
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """Ask one parent for consent. The phone rings now.

    Nothing is recorded here: the flag is set only when the parent's own answer
    comes back to ``/call-webhook``.
    """
    owned_child(db, child_id, teacher)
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
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """Ask everyone in the class who has not answered yet.

    A family who already said yes is not asked again, and a family who said stop
    is never asked again at all.
    """
    owned_class(db, class_id, teacher)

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
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She photographed one page of her class register.

    Document AI Extract reads the rows, **the photo is deleted**, and the rows
    come back as a draft for her to check.  Not one of them is a child yet:
    ``POST /api/register/{id}/save`` is the only route that writes to the
    ``children`` table, and every row it writes starts with no consent.
    """
    school_class = owned_class(db, class_id, teacher)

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
    class_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """The register page she is part way through checking, if there is one."""
    owned_class(db, class_id, teacher)
    upload = latest_register_upload(db, class_id)
    if upload is None:
        return {"upload_id": None, "rows": [], "counts": {"rows": 0}}
    return register_upload_detail(db, int(upload["id"]))


@app.get("/api/register/{upload_id}")
def register_detail(
    upload_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """One read register page and its rows, marked as they were checked."""
    owned_register_upload(db, upload_id, teacher)
    try:
        return register_upload_detail(db, upload_id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/register/{upload_id}/rows/{row_index}")
def fix_register_row_typed(
    upload_id: int,
    row_index: int,
    payload: dict[str, Any] = Body(...),
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """Correct one row by typing it, for a laptop with a keyboard to hand.

    The spoken route is the one the teacher uses; this is its plain twin, and
    it runs the same checks, so a typed number that is not ten digits stays
    marked just as a misheard one does.
    """
    from .register import RegisterRow

    owned_register_upload(db, upload_id, teacher)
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
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She said "roll 12, number 98765 43210". **Nothing is changed yet.**

    Saaras writes the sentence down and Sarvam 105B turns it into a row, a
    column and a value.  What comes back is a proposal with one line describing
    it, and a token; the change is written only when she posts that token to
    ``/confirm``.  Her audio is deleted as soon as it is transcribed.
    """
    owned_register_upload(db, upload_id, teacher)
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
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """The spoken route with the sentence already written down.

    This is how the spoken correction is tried without a microphone, and it is
    the route the tests drive.
    """
    owned_register_upload(db, upload_id, teacher)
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
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She pressed Confirm. Now the row changes.

    The token is spent on use, so a double press cannot apply the same
    correction twice.
    """
    owned_register_upload(db, upload_id, teacher)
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
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """She checked the rows. Save them as children, **with no consent**.

    A row that still has a problem is refused rather than saved, so a number
    that is not ten digits never becomes a child at all.  ``{"skip_unfixed":
    true}`` saves the good rows and leaves the rest in the draft for her to come
    back to.
    """
    owned_register_upload(db, upload_id, teacher)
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
    upload_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Throw the reading away: a bad photo, or the wrong page."""
    owned_register_upload(db, upload_id, teacher)
    try:
        discard_register_upload(db, upload_id)
    except StoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    forget_fixes_for(upload_id)
    return {"discarded": upload_id}


# ---------------------------------------------------------------------------
# Planning tonight.
# ---------------------------------------------------------------------------


def _understand(
    db: sqlite3.Connection,
    sentence: str,
    config: ScoringConfig,
    teacher: Teacher,
) -> dict[str, Any]:
    """Turn her sentence into the fields of the form, and nothing more.

    This reads **no page** and spends no Document AI credit.  It is deliberately
    only a form-filler: she says "Class 3B, page 32", the form comes back filled
    in with the class, the book and the page, and she checks it and presses the
    button herself.  Nothing is saved and nothing is called.
    """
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
        request = understand_text(sentence, config, client=client)
    except CouldNotUnderstand as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "error": str(exc),
                "heard": getattr(exc, "transcript", sentence),
                "hint": 'Try saying the class and the page: "Class 3B, page 32".',
            },
        ) from exc
    except SarvamCallFailed as exc:
        raise HTTPException(
            status_code=502,
            detail={
                "error": f"Sarvam 105B could not read that sentence: {exc}",
                "heard": sentence,
            },
        ) from exc

    # Which of her own classes she meant, if it is one of them.  Not found is
    # not an error here: the form simply comes back with the class unfilled.
    school_class = find_class(
        db,
        class_number=request.class_number,
        section=request.section,
        teacher_id=teacher.id,
    )
    books = (
        [b.to_dict() for b in list_textbook_uploads(db, school_class.id)]
        if school_class
        else []
    )
    # The book whose subject she named, when exactly one of them matches.
    suggested = [
        b
        for b in books
        if request.subject
        and b["subject"].strip().lower() == request.subject.strip().lower()
    ]
    return {
        "heard": request.transcript or sentence,
        "form": {
            "class_id": school_class.id if school_class else None,
            "class_label": school_class.label if school_class else "",
            "page": request.page,
            "subject": request.subject or "",
            "call_at": request.call_at.isoformat(timespec="minutes"),
            "upload_id": (
                suggested[0]["id"]
                if len(suggested) == 1
                else (books[0]["id"] if len(books) == 1 else None)
            ),
        },
        "books": books,
        "notes": request.notes,
        "note": (
            "nothing has been read or saved yet. Check the form and press the "
            "button to read that page."
        ),
    }


@app.post("/api/understand")
def understand_typed(
    payload: dict[str, Any] = Body(...),
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She typed the sentence.  Fills in the form; reads no page."""
    sentence = str(payload.get("sentence") or "").strip()
    if not sentence:
        raise HTTPException(status_code=422, detail="say or type a sentence first")
    return _understand(db, sentence, config, teacher)


@app.post("/api/understand/voice")
async def understand_spoken(
    audio: UploadFile = File(...),
    language: str = Form("unknown"),
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """She pressed the microphone and said it.  Fills in the same form.

    Saaras writes the sentence down and then the typed route's own path runs.
    The uploaded audio is the teacher's own voice, never a child's, and it is
    deleted as soon as it has been transcribed.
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

    return _understand(db, sentence, config, teacher)


@app.post("/api/reading")
def set_tonights_reading(
    payload: dict[str, Any] = Body(...),
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """The form: this class, this book, this page.  Reads the page and stops.

    Document AI reads that one page and the result is saved as an
    **unconfirmed** draft.  She is sent to the confirm screen next, where the
    page itself is shown beside the text; until she has pressed Confirm there,
    ``/approve`` will not schedule a thing.
    """
    try:
        class_id = int(payload.get("class_id") or 0)
        upload_id = int(payload.get("upload_id") or 0)
        page = int(payload.get("page") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422,
            detail={"error": "the class, the book and the page must be numbers"},
        ) from exc
    if not class_id or not upload_id:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "pick the class and the book first",
                "hint": "Upload the class's textbook if there is none on its shelf.",
            },
        )

    call_at = str(payload.get("call_at") or "").strip()
    if not call_at:
        call_at = _tonight_at(teacher.default_call_time)
    try:
        datetime.fromisoformat(call_at)
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail={
                "error": f"{call_at!r} is not a time this app can read",
                "hint": "Pick the time on the form, or leave it as it is.",
            },
        ) from exc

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

    try:
        plan = plan_from_form(
            db,
            teacher_id=teacher.id,
            class_id=class_id,
            upload_id=upload_id,
            page=page,
            call_at=call_at,
            config=config,
            client=client,
            subject=str(payload.get("subject") or ""),
            transcript=str(payload.get("heard") or ""),
            demo=demo_mode_on(),
            refresh=bool(payload.get("refresh")),
        )
    except NotYourClass as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlanningFailed as exc:
        # Everything the teacher asked to be blocked on arrives here: a page
        # that is not in the book, a page that came back empty or far too
        # short, and a page in the wrong language for the class.  Nothing has
        # been saved, so her history does not fill up with evenings that
        # cannot happen.
        raise HTTPException(
            status_code=422, detail={"error": str(exc), "hint": exc.hint}
        ) from exc
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    out = plan.to_dict()
    out["next"] = "confirm"
    return out


def _tonight_at(call_time: str) -> str:
    """Her usual call time, on today's date, as an ISO string."""
    hour, minute = (int(part) for part in call_time.split(":", 1))
    return (
        datetime.now()
        .replace(hour=hour, minute=minute, second=0, microsecond=0)
        .isoformat(timespec="minutes")
    )


# ---------------------------------------------------------------------------
# Confirm: the step between reading a page and calling a class.
# ---------------------------------------------------------------------------


@app.post("/api/runs/{run_id}/confirm")
def confirm(
    run_id: int,
    payload: dict[str, Any] = Body(...),
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """She has read the page beside the text, fixed any word, and pressed Confirm.

    The text she sends is what is saved, and from here on it is what the call
    reads out, what the child is scored against and what her morning list
    shows.  What Document AI first read stays in ``extracted_text``, so the two
    can always be compared.

    The same three checks that blocked the page when it was read run again on
    the text she edited, because an edit can empty a page as easily as a bad
    scan can.  Who confirmed it, and when, are stored.
    """
    try:
        run = get_run(db, run_id, teacher.id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    text = str(payload.get("passage_text") or "").strip()
    if not text:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "there is no text to confirm",
                "hint": "Type the words on the page, or read the page again.",
            },
        )

    school_class = get_class(db, run.class_id, teacher.id)
    try:
        notes = check_passage(
            text,
            language_code=run.language_code or school_class.language_code,
            printed_page=run.page,
            book_name=f'"{run.book_name}"' if run.book_name else "the book",
            subject=run.subject,
        )
    except PassageRefused as exc:
        raise HTTPException(status_code=422, detail=exc.to_dict()) from exc

    try:
        confirmed = confirm_passage(
            db, run_id, passage_text=text, teacher_id=teacher.id
        )
    except StoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    changed = text != (run.extracted_text or "").strip()
    if changed:
        add_run_note(
            db,
            run_id,
            f"{teacher.display_name} corrected the text Document AI read "
            f"before confirming it",
        )

    questions, question_notes = _write_questions(db, confirmed, school_class)

    return {
        "run": confirmed.to_dict(),
        "confirmed": True,
        "confirmed_by": teacher.display_name,
        "edited": changed,
        "word_count": len(confirmed.passage_text.split()),
        "notes": notes,
        # The two questions the call will ask about this page, for her to read
        # and correct on this same screen before she approves anything.
        "questions": questions,
        "question_notes": question_notes,
    }


def _write_questions(
    db: sqlite3.Connection, run: Any, school_class: Any
) -> tuple[list[dict[str, Any]], list[str]]:
    """Ask Sarvam 105B for this page's two questions, and store them.

    Called from ``/confirm`` and from nowhere else, **after** the text has been
    saved, so a question can only ever come from text a teacher has read: the
    store refuses an unconfirmed run outright, and this is the only caller.

    A failure here never fails the confirmation.  The page is confirmed, the
    calls can still go out, and the evening simply has no questions on it - the
    reading and the practice are the core loop and the questions are the new
    half, so a model that is down or a page no fair question can be asked about
    costs the class its questions and nothing else.  The reason is handed back
    for the screen to show in plain words.
    """
    language = run.language_code or school_class.language_code
    try:
        written = write_questions(
            run.passage_text,
            scoring_config(),
            language_name=CALL_LANGUAGE_NAMES.get(language, ""),
        )
    except QuestionsRefused as exc:
        add_run_note(db, run.id, f"no questions for this page: {exc}")
        return [], [str(exc), *exc.problems]
    except (SarvamCallFailed, MissingAPIKey) as exc:
        add_run_note(db, run.id, f"no questions for this page: {exc}")
        return [], [
            "The two questions could not be written for this page, so tonight's "
            "calls will read the page and practise the hard words without "
            f"asking about it: {exc}"
        ]

    save_run_questions(db, run.id, written, source=QUESTIONS_SOURCE_MODEL)
    add_run_note(
        db,
        run.id,
        f"Sarvam 105B wrote {len(written)} questions about page {run.page} "
        "from the text that was confirmed",
    )
    return [
        question_row_to_dict(row) for row in question_rows(db, run.id)
    ], []


@app.post("/api/runs/{run_id}/questions")
def save_questions(
    run_id: int,
    payload: dict[str, Any] = Body(...),
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """Her corrections to the two questions, from the confirm screen.

    What she sends is what the call asks and what each answer is marked against,
    exactly as the passage she confirms is what the child is scored against.
    Every question she touches is stored as hers, so the morning list never
    claims Sarvam 105B wrote her words.

    An empty list is a real answer and is saved as one: a teacher who deletes
    both questions has said "do not ask my class anything tonight", and the call
    then reads the page and practises the hard words and nothing else.
    """
    try:
        run = get_run(db, run_id, teacher.id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if run.approved:
        raise HTTPException(
            status_code=409,
            detail=(
                f"run {run_id} was approved at {run.approved_at}, so its "
                "questions can no longer be changed: the calls have gone out "
                "with the questions that were saved then."
            ),
        )

    raw = payload.get("questions")
    if not isinstance(raw, list):
        raise HTTPException(
            status_code=422,
            detail={
                "error": "questions must be a list",
                "hint": "Send the two questions as they appear on the screen.",
            },
        )

    before = {
        int(row["position"]): (row["question"], row["expected_answer"])
        for row in question_rows(db, run_id)
    }

    questions: list[PageQuestion] = []
    for position, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        question = PageQuestion.from_dict(item)
        if not question.question.strip() or not question.expected_answer.strip():
            raise HTTPException(
                status_code=422,
                detail={
                    "error": f"question {position + 1} is missing its question "
                    "or its answer",
                    "hint": (
                        "A question with no answer cannot be marked, so it is "
                        "not asked. Fill both in, or delete the question."
                    ),
                },
            )
        was = before.get(position)
        question.edited = was is None or (
            question.question.strip() != was[0]
            or question.expected_answer.strip() != was[1]
        )
        questions.append(question)

    try:
        saved = save_run_questions(
            db, run_id, questions, source=QUESTIONS_SOURCE_TEACHER
        )
    except PassageNotConfirmed as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except StoreError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    edited = [q for q in questions if q.edited]
    if edited:
        add_run_note(
            db,
            run_id,
            f"{teacher.display_name} corrected "
            f"{len(edited)} of tonight's {saved} questions",
        )
    if not saved:
        add_run_note(
            db,
            run_id,
            f"{teacher.display_name} removed tonight's questions, so the call "
            "will read the page and practise the hard words without asking "
            "about it",
        )

    return {
        "run_id": run_id,
        "saved": saved,
        "edited": len(edited),
        "questions": [question_row_to_dict(row) for row in question_rows(db, run_id)],
    }


@app.get("/api/runs/{run_id}/page-view")
def run_page_view(
    run_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> Any:
    """The page image for one evening's run, for the confirm screen.

    Hands straight off to the book's own page view, so the confirm screen does
    not have to know whether the page came off a PDF or a photograph.
    """
    try:
        run = get_run(db, run_id, teacher.id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not run.upload_id:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "this page did not come from an uploaded book",
                "code": "no_page_image",
                "hint": (
                    "It was read off a textbook in textbooks.json, which has no "
                    "page image to show. Check the text itself."
                ),
            },
        )
    return book_page_view(run.upload_id, run.page, teacher, db)


@app.get("/api/runs")
def runs(
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """**Her** last few evenings, newest first, for her page's history list."""
    labels: dict[int, str] = {c.id: c.label for c in list_classes(db, teacher.id)}
    return {
        "runs": [
            {**run.to_dict(), "class_label": labels.get(run.class_id, "")}
            for run in list_runs(db, teacher_id=teacher.id)
        ]
    }


@app.get("/api/runs/{run_id}")
def run_detail(
    run_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """The confirm and approve screens: the page, the time, and who will be called."""
    try:
        return plan_for_run(db, run_id, teacher.id)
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
    teacher: Teacher = Depends(current_teacher),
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
    # Hers, and confirmed.  Both are checked again deeper down - get_run with
    # her id, and approve_run on the confirmation - but a teacher who has not
    # confirmed the page is owed the answer before any scheduler is built.
    try:
        this_run = get_run(db, run_id, teacher.id)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not this_run.confirmed:
        raise HTTPException(
            status_code=409,
            detail={
                "error": (
                    f"page {this_run.page} has not been confirmed yet, so "
                    f"nothing has been scheduled."
                ),
                "code": "not_confirmed",
                "hint": (
                    "Open the page, check the text against the page image, fix "
                    "any word that was read wrongly, and press Confirm."
                ),
                "run_id": run_id,
            },
        )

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
    except PassageNotConfirmed as exc:
        raise HTTPException(
            status_code=409,
            detail={"error": str(exc), "code": "not_confirmed", "run_id": run_id},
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
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """One row per child, the ones who need help first.  Her classes only."""
    try:
        get_run(db, run_id, teacher.id)
        return morning_report(db, run_id, config)
    except StoreError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/runs/{run_id}/children/{child_id}")
def one_child(
    run_id: int,
    child_id: int,
    teacher: Teacher = Depends(current_teacher),
    db: sqlite3.Connection = Depends(get_db),
    config: ScoringConfig = Depends(scoring_config),
) -> dict[str, Any]:
    """Tonight's page for one child, every word marked as the engine marked it."""
    try:
        get_run(db, run_id, teacher.id)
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

#: The screens that show a teacher's own data.  Each one is served by a route
#: of its own, **before** the static mount, so that a browser asking for it
#: without a session is sent to the sign-in page rather than handed the markup.
#: The markup holds no data - every screen fetches its own - but a teacher who
#: is not signed in should see a sign-in page, not an empty table of somebody's
#: class.
TEACHER_PAGES = (
    "app.html",
    "class.html",
    "confirm.html",
    "approve.html",
    "report.html",
)

#: The pages anybody may see: what the app is, and how to sign in.
OPEN_PAGES = ("landing.html", "login.html")


if FRONTEND_DIR.exists():

    def _page(name: str) -> FileResponse:
        return FileResponse(FRONTEND_DIR / name)

    def _to_login(wanted: str) -> RedirectResponse:
        """Send her to sign in, remembering the page she was after."""
        return RedirectResponse(f"/login?next={wanted}", status_code=302)

    @app.get("/", include_in_schema=False)
    def landing() -> FileResponse:
        """The landing page: what Paathshaam is, for somebody who just arrived."""
        return _page("landing.html")

    @app.get("/login", include_in_schema=False)
    def login_page() -> FileResponse:
        """Sign in, or make an account.  The one teacher page with no session."""
        return _page("login.html")

    @app.get("/app", include_in_schema=False)
    def home(
        teacher: Teacher | None = Depends(signed_in_or_none),
    ) -> Any:
        """The teacher's own page, where she sets tonight's page."""
        if teacher is None:
            return _to_login("/app")
        return _page("app.html")

    def _guard_page(name: str) -> None:
        """Serve one teacher screen, behind the sign-in, at its own path.

        Built in a loop rather than written out five times, so a screen added
        to :data:`TEACHER_PAGES` is guarded by the act of listing it there.
        """

        async def screen(
            teacher: Teacher | None = Depends(signed_in_or_none),
        ) -> Any:
            if teacher is None:
                return _to_login(f"/{name}")
            return _page(name)

        screen.__name__ = f"screen_{name.replace('.', '_')}"
        screen.__doc__ = f"The {name} screen, for the signed-in teacher."
        app.get(f"/{name}", include_in_schema=False)(screen)

    for _name in TEACHER_PAGES:
        _guard_page(_name)

    @app.get("/demo", include_in_schema=False)
    def demo_report(
        teacher: Teacher | None = Depends(signed_in_or_none),
        db: sqlite3.Connection = Depends(get_db),
    ) -> RedirectResponse:
        """The landing page's "See the demo class" button.

        The demo class's newest evening, so the button can stay a plain link
        with no run number baked into the markup.  Before any evening has been
        planned there is no morning list to show yet, so she lands on her own
        page instead, which is where one is made.
        """
        if teacher is None:
            return _to_login("/demo")
        class_id = _demo_class_id(db)
        for run in list_runs(db, teacher_id=teacher.id):
            if class_id is None or run.class_id == class_id:
                return RedirectResponse(f"/report.html?run={run.id}", status_code=302)
        return RedirectResponse("/app?demo=no-run", status_code=302)

    # Everything else - the stylesheet, app.js, the fonts - is static and holds
    # no data.  The mount is last, so every route above wins over it.
    app.mount(
        "/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend"
    )

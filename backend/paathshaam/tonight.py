"""From the teacher's one sentence to a draft run, ready for her to approve.

This is the first half of the teacher's page.  She says or types

    "Class 3B, Hindi, page 32, aaj shaam saat baje"

and this turns it into a row in :mod:`paathshaam.store`:

1. **Saaras** writes the sentence down, if she spoke it.
2. **Sarvam 105B** turns it into a class, a section, a subject, a page and a
   time (:mod:`paathshaam.understand`).
3. The class is looked up in the store, so the children are real children.
4. ``textbooks.json`` finds the book, and **Document AI** reads that page
   (:mod:`paathshaam.passage`).
5. The result is saved as a **draft**.  A draft has never called anybody.

Nothing here places a call.  That is :mod:`paathshaam.calls`, and it only
happens after :func:`paathshaam.store.approve_run`.

When the real page cannot be read - no textbook PDF on the shelf yet, no API
key, a Document AI job that failed - and the app is in demo mode, a sample
passage in the class's language is used instead and the run says so on its face,
in ``passage_source``, so the screen and the demo video can never pass a sample
off as a textbook page.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import REPO_ROOT, MissingAPIKey, ScoringConfig
from .doc_ai import PdfError
from .passage import extract_passage
from .sarvam_client import SarvamCallFailed
from .bookshelf import PassageRefused, check_passage, read_page
from .store import (
    PageNotInBook,
    SchoolClass,
    StoreError,
    children_to_call,
    create_run,
    find_class,
    get_class,
    get_run,
    get_textbook_upload,
    list_children,
    question_row_to_dict,
    question_rows,
)
from .textbooks import (
    DEFAULT_TEXTBOOKS_DIR,
    TextbookError,
    find_book,
    load_books,
)
from .understand import CouldNotUnderstand, TeacherRequest, understand_text

#: The sample passages, used only in demo mode when the real page cannot be read.
SAMPLES_DIR = REPO_ROOT / "samples"
DEMO_PASSAGES = {
    "hi-IN": SAMPLES_DIR / "hindi_class3_baag.txt",
    "mr-IN": SAMPLES_DIR / "marathi_class3_shala.txt",
}

#: What ``run.passage_source`` can say, so a screen never has to guess.
SOURCE_TEXTBOOK = "textbook"
SOURCE_SAMPLE = "sample"


class PlanningFailed(RuntimeError):
    """The teacher's sentence could not be turned into tonight's page."""

    def __init__(self, message: str, *, transcript: str = "", hint: str = ""):
        super().__init__(message)
        self.transcript = transcript
        self.hint = hint


@dataclass
class Plan:
    """A draft run, with everything the approval screen shows."""

    run_id: int
    school_class: SchoolClass
    request: TeacherRequest
    passage_text: str
    passage_source: str
    #: Children who will be called, and children who will not, with the reason.
    to_call: list[Any]
    not_called: list[Any]
    notes: list[str]
    demo: bool
    #: The book the page was read out of, as she will see it named.
    book_name: str = ""
    #: Her own uploaded book, when the page came off her shelf rather than the
    #: owner's.  ``None`` for a book from ``textbooks.json``.
    upload_id: int | None = None
    #: Whether a teacher has already read this page and confirmed it.  A plan
    #: made from her own screen is never confirmed: that is the next screen.
    confirmed: bool = True

    @property
    def word_count(self) -> int:
        return len(self.passage_text.split())

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "demo": self.demo,
            "class": self.school_class.to_dict(),
            "teacher_request": self.request.to_dict(),
            "passage_text": self.passage_text,
            "passage_source": self.passage_source,
            "passage_is_sample": self.passage_source.startswith(SOURCE_SAMPLE),
            "book_name": self.book_name,
            "upload_id": self.upload_id,
            "confirmed": self.confirmed,
            "word_count": self.word_count,
            "to_call": [child.to_dict() for child in self.to_call],
            "not_called": [child.to_dict() for child in self.not_called],
            "notes": self.notes,
        }


def _resolve_class(
    connection: sqlite3.Connection,
    request: TeacherRequest,
    teacher_id: int | None = None,
) -> SchoolClass:
    """The class she named, or a readable error naming what is on the register.

    With ``teacher_id`` the search stays inside her own register, so one
    teacher saying "Class 3B" can never reach another teacher's Class 3B.
    """
    school_class = find_class(
        connection,
        class_number=request.class_number,
        section=request.section,
        teacher_id=teacher_id,
    )
    if school_class is not None:
        return school_class
    raise PlanningFailed(
        f"there is no {request.class_label} in the register",
        transcript=request.transcript,
        hint=(
            "Add the class with python -m paathshaam.seed, or say a class that "
            "is already there."
        ),
    )


def _read_textbook_page(
    school_class: SchoolClass,
    request: TeacherRequest,
    config: ScoringConfig,
    *,
    textbooks_dir: Path,
    client: Any | None,
) -> tuple[str, str, str, list[str]]:
    """Read the printed page.

    Returns the passage, the book id, the language and any notes.  Raises
    :class:`PlanningFailed` with a readable reason when the page cannot be read,
    so the caller can decide whether demo mode may fall back to a sample.
    """
    try:
        books = load_books(textbooks_dir)
        book = find_book(
            books,
            class_number=request.class_number,
            subject=request.subject or school_class.language_code,
        )
    except TextbookError as exc:
        raise PlanningFailed(
            str(exc),
            transcript=request.transcript,
            hint=(
                "Add the book to textbooks/textbooks.json and put its PDF in "
                "textbooks/, or say the subject in the sentence."
            ),
        ) from exc

    try:
        result = extract_passage(
            book, request.page, config, client=client, textbooks_dir=textbooks_dir
        )
    except (TextbookError, PdfError, MissingAPIKey) as exc:
        raise PlanningFailed(
            str(exc), transcript=request.transcript, hint=""
        ) from exc
    except SarvamCallFailed as exc:
        raise PlanningFailed(
            f"Document AI could not read page {request.page}: {exc}",
            transcript=request.transcript,
        ) from exc

    notes = []
    if result.from_cache:
        notes.append("this page was already parsed, so Document AI was not called again")
    return (
        result.passage.text,
        book.id,
        book.language_code,
        notes,
    )


def _sample_passage(language_code: str) -> tuple[str, Path]:
    """A sample passage in this language, for demo mode only."""
    path = DEMO_PASSAGES.get(language_code) or DEMO_PASSAGES["hi-IN"]
    if not path.exists():
        raise PlanningFailed(
            f"demo mode has no sample passage at {path}",
            hint="samples/ should hold the two sample passages.",
        )
    return path.read_text(encoding="utf-8").strip(), path


def plan_tonight(
    connection: sqlite3.Connection,
    *,
    sentence: str,
    config: ScoringConfig | None = None,
    client: Any | None = None,
    now: datetime | None = None,
    textbooks_dir: Path = DEFAULT_TEXTBOOKS_DIR,
    demo: bool = False,
    understand: Any = understand_text,
    teacher_id: int | None = None,
    confirmed: bool = True,
) -> Plan:
    """Turn one sentence into a draft run. Places no calls.

    `understand` is injectable so the whole flow can be tested with a fake
    Sarvam 105B and no API key.

    This is the **shelf** route: the page comes from a PDF the owner dropped in
    ``/textbooks``, which is how the command line tools and the demo export
    plan an evening.  ``confirmed`` defaults to true here because those callers
    have no screen to press Confirm on; the teacher's own screen goes through
    :func:`plan_from_form`, which leaves the draft unconfirmed until she has
    read the page.
    """
    config = config or ScoringConfig.from_env()
    notes: list[str] = []

    try:
        request = understand(sentence, config, client=client, now=now)
    except CouldNotUnderstand as exc:
        raise PlanningFailed(
            str(exc),
            transcript=getattr(exc, "transcript", sentence),
            hint='Try saying the class and the page: "Class 3B, page 32".',
        ) from exc
    except SarvamCallFailed as exc:
        raise PlanningFailed(
            f"Sarvam 105B could not read that sentence: {exc}", transcript=sentence
        ) from exc

    school_class = _resolve_class(connection, request, teacher_id)
    notes.extend(request.notes)
    if request.defaults_used:
        notes.append("filled in by the app: " + "; ".join(request.defaults_used))

    language_code = school_class.language_code
    book_id = ""
    try:
        passage_text, book_id, language_code, page_notes = _read_textbook_page(
            school_class,
            request,
            config,
            textbooks_dir=textbooks_dir,
            client=client,
        )
        passage_source = SOURCE_TEXTBOOK
        notes.extend(page_notes)
    except PlanningFailed as exc:
        if not demo:
            raise
        passage_text, sample_path = _sample_passage(school_class.language_code)
        passage_source = f"{SOURCE_SAMPLE}:{sample_path.name}"
        notes.append(
            f"DEMO MODE: the printed page could not be read ({exc}), so the "
            f"sample passage {sample_path.name} is standing in for page "
            f"{request.page}. This is not a textbook page."
        )

    if not passage_text.strip():
        raise PlanningFailed(
            f"page {request.page} came back with no words on it",
            transcript=request.transcript,
            hint="Check the page number, or try --digital-text on that book.",
        )

    run_id = create_run(
        connection,
        class_id=school_class.id,
        page=request.page,
        passage_text=passage_text,
        call_at=request.call_at.isoformat(timespec="minutes"),
        subject=request.subject or "",
        book_id=book_id,
        language_code=language_code,
        passage_source=passage_source,
        extracted_text=passage_text,
        transcript=request.transcript,
        demo=demo,
        confirmed=confirmed,
        notes=notes,
    )

    to_call = children_to_call(connection, school_class.id)
    everyone = list_children(connection, school_class.id)
    calling_ids = {child.id for child in to_call}
    not_called = [child for child in everyone if child.id not in calling_ids]

    return Plan(
        run_id=run_id,
        school_class=school_class,
        request=request,
        passage_text=passage_text,
        passage_source=passage_source,
        to_call=to_call,
        not_called=not_called,
        notes=notes,
        demo=demo,
    )


def plan_for_run(
    connection: sqlite3.Connection, run_id: int, teacher_id: int | None = None
) -> dict[str, Any]:
    """The approval screen's data for a run that was planned earlier.

    The same shape :meth:`Plan.to_dict` produces, rebuilt from the store, so a
    reloaded page shows exactly what was planned - including who will not be
    called and why.
    """
    run = get_run(connection, run_id, teacher_id)
    school_class = get_class(connection, run.class_id, teacher_id)
    to_call = children_to_call(connection, run.class_id)
    everyone = list_children(connection, run.class_id)
    calling_ids = {child.id for child in to_call}

    try:
        when = datetime.fromisoformat(run.call_at)
        call_date = when.strftime("%d %b %Y")
    except ValueError:
        call_date = run.call_at

    return {
        "run": run.to_dict(),
        "run_id": run.id,
        "demo": run.demo,
        "class": school_class.to_dict(),
        "passage_text": run.passage_text,
        "extracted_text": run.extracted_text,
        "passage_source": run.passage_source,
        "passage_is_sample": run.passage_source.startswith(SOURCE_SAMPLE),
        "book_name": run.book_name,
        "upload_id": run.upload_id,
        "confirmed": run.confirmed,
        "confirmed_at": run.confirmed_at,
        "word_count": len(run.passage_text.split()),
        "call_date": call_date,
        "to_call": [child.to_dict() for child in to_call],
        "not_called": [
            child.to_dict() for child in everyone if child.id not in calling_ids
        ],
        "notes": run.notes,
        # The two questions the call will ask about this page, as they stand.
        # Empty until the page is confirmed, because that is the only text a
        # question is ever written from.
        "questions": [question_row_to_dict(row) for row in question_rows(connection, run_id)],
    }


#: What ``run.passage_source`` says for a page off the teacher's own shelf.
SOURCE_UPLOAD = "upload"


def plan_from_form(
    connection: sqlite3.Connection,
    *,
    teacher_id: int,
    class_id: int,
    upload_id: int,
    page: int,
    call_at: str,
    config: ScoringConfig | None = None,
    client: Any | None = None,
    subject: str = "",
    transcript: str = "",
    demo: bool = False,
    refresh: bool = False,
) -> Plan:
    """Set tonight's reading from the form: this class, this book, this page.

    This is the route the teacher's own screen takes.  It does four things in
    order, and stops at the first one that will not do:

    1. The class has to be **hers**, which :func:`paathshaam.store.get_class`
       checks, and the book has to be on **that class's** shelf.
    2. The page number has to be **in the book**, which is checked against the
       PDF's own length before anything is uploaded, so a wrong page number
       never costs a page of Document AI.
    3. **Document AI Parse** reads that one page.
    4. :func:`paathshaam.bookshelf.check_passage` refuses a page that is empty,
       far too short, or in the wrong language for this class.

    What it returns is an **unconfirmed** draft.  No call can be scheduled for
    it until she has read the page beside the text and pressed Confirm:
    :func:`paathshaam.store.approve_run` refuses an unconfirmed run outright.
    """
    config = config or ScoringConfig.from_env()
    school_class = get_class(connection, class_id, teacher_id)
    upload = get_textbook_upload(connection, upload_id, teacher_id)
    if upload.class_id != school_class.id:
        raise PlanningFailed(
            f'"{upload.book_name}" is not on {school_class.label}\'s shelf',
            hint="Upload the book for this class, or pick one of its own books.",
        )
    if page < 1:
        raise PlanningFailed(
            f"{page} is not a page number",
            hint="Type the number printed on the page, for example 32.",
        )

    try:
        read = read_page(
            connection, upload, page, config, client=client, refresh=refresh
        )
    except PageNotInBook as exc:
        raise PlanningFailed(
            str(exc),
            hint=(
                "Type a page number that is in this book, or upload the right "
                "book for this class."
            ),
        ) from exc
    except (PdfError, MissingAPIKey) as exc:
        raise PlanningFailed(str(exc)) from exc
    except SarvamCallFailed as exc:
        raise PlanningFailed(
            f"Document AI could not read page {page}: {exc}"
        ) from exc

    try:
        notes = check_passage(
            read.text,
            language_code=upload.language_code or school_class.language_code,
            printed_page=page,
            book_name=f'"{upload.book_name}"',
            subject=subject or upload.subject,
        )
    except PassageRefused as exc:
        # Refused, and deliberately not saved: a page that cannot be read to a
        # class should not sit in her history looking like an evening.
        raise PlanningFailed(str(exc), hint=exc.hint) from exc

    notes.extend(read.notes)
    run_id = create_run(
        connection,
        class_id=school_class.id,
        page=page,
        passage_text=read.text,
        extracted_text=read.text,
        call_at=call_at,
        subject=subject or upload.subject,
        book_name=upload.book_name,
        upload_id=upload.id,
        language_code=upload.language_code or school_class.language_code,
        passage_source=SOURCE_UPLOAD,
        transcript=transcript,
        demo=demo,
        confirmed=False,
        notes=notes,
    )

    to_call = children_to_call(connection, school_class.id)
    everyone = list_children(connection, school_class.id)
    calling_ids = {child.id for child in to_call}

    return Plan(
        run_id=run_id,
        school_class=school_class,
        request=TeacherRequest(
            class_number=school_class.class_number,
            page=page,
            call_at=datetime.fromisoformat(call_at),
            section=school_class.section,
            subject=subject or upload.subject,
            language_code=upload.language_code or school_class.language_code,
            transcript=transcript,
        ),
        passage_text=read.text,
        passage_source=SOURCE_UPLOAD,
        to_call=to_call,
        not_called=[c for c in everyone if c.id not in calling_ids],
        notes=notes,
        demo=demo,
        book_name=upload.book_name,
        upload_id=upload.id,
        confirmed=False,
    )


__all__ = [
    "Plan",
    "PlanningFailed",
    "SOURCE_UPLOAD",
    "plan_from_form",
    "SOURCE_SAMPLE",
    "SOURCE_TEXTBOOK",
    "plan_for_run",
    "plan_tonight",
    "StoreError",
]

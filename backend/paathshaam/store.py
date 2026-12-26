"""The small SQLite store behind the teacher's page.

Six tables, and one rule that matters more than the rest of them:

    Only a child whose ``consent`` flag is true and who has not been stopped is
    ever returned by :func:`children_to_call`.

Every call the app places goes through that one function, so a number without
consent cannot be dialled by any code path.  :func:`stop_child` and
:func:`stop_number` are the "stop" anyone can ask for on a call, and a stopped
number stays stopped even if consent is set again.

What is kept, and what is not:

* kept - a class, a child's name, the parent's number, the language, the consent
  flag and what each consent call decided, tonight's page, and each reading's
  scores and word results.
* never kept - a recording, any audio, or anything either side said on a call.
  A consent call stores its decision and one line about how it was decided,
  never the conversation.  A reading's recording is deleted as soon as it is
  scored, as ``call_one`` already does, and only the word results reach this
  file.
"""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from .config import REPO_ROOT, load_env

#: Where the database lives unless ``PAATHSHAAM_DB`` says otherwise.
DEFAULT_DB_PATH = REPO_ROOT / "paathshaam.db"

#: A run that has been planned but not approved.  Nothing is called in this state.
RUN_DRAFT = "draft"
#: The teacher pressed Approve and the calls are scheduled.
RUN_APPROVED = "approved"
#: Every child's call has come back, one way or another.
RUN_DONE = "done"
RUN_STATUSES = (RUN_DRAFT, RUN_APPROVED, RUN_DONE)

#: A reading's own state.
READING_WAITING = "waiting"
READING_SCORED = "scored"
READING_NOT_REACHED = "not_reached"

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS classes (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL,
    section       TEXT NOT NULL DEFAULT '',
    class_number  INTEGER NOT NULL,
    teacher_name  TEXT NOT NULL DEFAULT '',
    school_name   TEXT NOT NULL DEFAULT '',
    language_code TEXT NOT NULL DEFAULT 'hi-IN',
    created_at    TEXT NOT NULL,
    UNIQUE (class_number, section)
);

CREATE TABLE IF NOT EXISTS children (
    id            INTEGER PRIMARY KEY,
    class_id      INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    parent_phone  TEXT NOT NULL,
    language_code TEXT NOT NULL DEFAULT 'hi-IN',
    -- 1 only after a parent said yes on the consent call.  Nothing is dialled
    -- without it.
    consent       INTEGER NOT NULL DEFAULT 0,
    consent_at    TEXT,
    consent_note  TEXT NOT NULL DEFAULT '',
    -- Set when anyone on the call says "stop".  It is never cleared by code.
    stopped       INTEGER NOT NULL DEFAULT 0,
    stopped_at    TEXT,
    created_at    TEXT NOT NULL,
    UNIQUE (class_id, name, parent_phone)
);

-- One row per consent call placed, so an arriving webhook finds the child it
-- was for, and so the teacher's screen can say "asked, waiting for an answer"
-- rather than asking the same family twice.  Nothing from the conversation is
-- kept here: only the decision and one line saying how it was decided.
CREATE TABLE IF NOT EXISTS consent_calls (
    id          INTEGER PRIMARY KEY,
    child_id    INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    attempt_id  TEXT,
    -- 'asked' until the call comes back, then 'yes', 'no', 'stop' or 'unclear'.
    answer      TEXT NOT NULL DEFAULT 'asked',
    -- How the answer was decided: 'variable', 'transcript', 'not_connected'...
    source      TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    call_status TEXT,
    created_at  TEXT NOT NULL,
    answered_at TEXT
);

CREATE TABLE IF NOT EXISTS runs (
    id             INTEGER PRIMARY KEY,
    class_id       INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'draft',
    page           INTEGER NOT NULL,
    subject        TEXT NOT NULL DEFAULT '',
    book_id        TEXT NOT NULL DEFAULT '',
    language_code  TEXT NOT NULL DEFAULT 'hi-IN',
    passage_text   TEXT NOT NULL,
    passage_source TEXT NOT NULL DEFAULT '',
    call_at        TEXT NOT NULL,
    transcript     TEXT NOT NULL DEFAULT '',
    -- 1 when this run was planned and called in demo mode.
    demo           INTEGER NOT NULL DEFAULT 0,
    campaign_id    TEXT,
    notes_json     TEXT NOT NULL DEFAULT '[]',
    created_at     TEXT NOT NULL,
    approved_at    TEXT
);

CREATE TABLE IF NOT EXISTS readings (
    id                  INTEGER PRIMARY KEY,
    run_id              INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    child_id            INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    status              TEXT NOT NULL DEFAULT 'waiting',
    attempt_id          TEXT,
    interaction_id      TEXT,
    call_status         TEXT,
    not_reached_reason  TEXT,
    wcpm                REAL,
    accuracy            REAL,
    reading_seconds     REAL,
    counts_json         TEXT NOT NULL DEFAULT '{}',
    needs_help          INTEGER NOT NULL DEFAULT 0,
    reasons_json        TEXT NOT NULL DEFAULT '[]',
    notes_json          TEXT NOT NULL DEFAULT '[]',
    -- 'recording' for a scored recording, 'simulated' for demo mode's stand-in.
    source              TEXT NOT NULL DEFAULT 'recording',
    created_at          TEXT NOT NULL,
    scored_at           TEXT,
    UNIQUE (run_id, child_id)
);

CREATE TABLE IF NOT EXISTS word_results (
    id           INTEGER PRIMARY KEY,
    reading_id   INTEGER NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
    word_index   INTEGER NOT NULL,
    passage_word TEXT NOT NULL,
    status       TEXT NOT NULL,
    heard        TEXT,
    similarity   REAL,
    reason       TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_children_class ON children(class_id);
CREATE INDEX IF NOT EXISTS idx_consent_child ON consent_calls(child_id);
CREATE INDEX IF NOT EXISTS idx_consent_attempt ON consent_calls(attempt_id);
CREATE INDEX IF NOT EXISTS idx_readings_run ON readings(run_id);
CREATE INDEX IF NOT EXISTS idx_words_reading ON word_results(reading_id, word_index);
"""


class StoreError(RuntimeError):
    """Something was asked of the store that it will not do."""


class ConsentMissing(StoreError):
    """A call was asked for on a number that has no consent, or was stopped.

    This is deliberately an error and not a silent skip: a caller that asks for
    one specific child by id should hear about it, while the class-wide
    :func:`children_to_call` filters quietly because a class normally contains
    children who have not consented yet.
    """


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def db_path() -> Path:
    """Where the database is, honouring ``PAATHSHAAM_DB``."""
    load_env()
    raw = os.environ.get("PAATHSHAAM_DB", "").strip()
    return Path(raw) if raw else DEFAULT_DB_PATH


# ---------------------------------------------------------------------------
# Rows, as small readable objects rather than raw tuples.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SchoolClass:
    """One class, as the register has it."""

    id: int
    name: str
    section: str
    class_number: int
    teacher_name: str = ""
    school_name: str = ""
    language_code: str = "hi-IN"

    @property
    def label(self) -> str:
        """"Class 3B", the way the teacher says it."""
        return f"Class {self.class_number}{self.section}" if self.section else self.name

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "section": self.section,
            "class_number": self.class_number,
            "label": self.label,
            "teacher_name": self.teacher_name,
            "school_name": self.school_name,
            "language_code": self.language_code,
        }


@dataclass(frozen=True)
class Child:
    """One child and the number their family answers on."""

    id: int
    class_id: int
    name: str
    parent_phone: str
    language_code: str = "hi-IN"
    consent: bool = False
    consent_at: str | None = None
    consent_note: str = ""
    stopped: bool = False

    @property
    def may_be_called(self) -> bool:
        """The whole consent rule, in one place.

        A parent said yes on the consent call, and nobody has since said stop.
        """
        return bool(self.consent) and not self.stopped

    def why_not_called(self) -> str:
        """Why this child is not on tonight's list, for the teacher to read."""
        if self.stopped:
            return "the family asked us to stop calling"
        if not self.consent:
            return "no consent call yet, or the parent said no"
        return ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "class_id": self.class_id,
            "name": self.name,
            # The number is shown to the teacher, who already has the register,
            # but only ever as its last four digits.
            "parent_phone_masked": mask_phone(self.parent_phone),
            "language_code": self.language_code,
            "consent": self.consent,
            "consent_at": self.consent_at,
            "consent_note": self.consent_note,
            "stopped": self.stopped,
            "may_be_called": self.may_be_called,
            "why_not_called": self.why_not_called(),
        }


@dataclass
class Run:
    """One evening's reading: a page, a time, and the children it is for."""

    id: int
    class_id: int
    status: str
    page: int
    passage_text: str
    call_at: str
    subject: str = ""
    book_id: str = ""
    language_code: str = "hi-IN"
    passage_source: str = ""
    transcript: str = ""
    demo: bool = False
    campaign_id: str | None = None
    notes: list[str] = field(default_factory=list)
    created_at: str = ""
    approved_at: str | None = None

    @property
    def approved(self) -> bool:
        return self.status in (RUN_APPROVED, RUN_DONE)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "class_id": self.class_id,
            "status": self.status,
            "approved": self.approved,
            "page": self.page,
            "subject": self.subject,
            "book_id": self.book_id,
            "language_code": self.language_code,
            "passage_text": self.passage_text,
            "passage_source": self.passage_source,
            "call_at": self.call_at,
            "call_time_label": call_time_label(self.call_at),
            "transcript": self.transcript,
            "demo": self.demo,
            "campaign_id": self.campaign_id,
            "notes": self.notes,
            "created_at": self.created_at,
            "approved_at": self.approved_at,
        }


def mask_phone(phone: str) -> str:
    """"+9198xxxxxx10" - enough for the teacher to recognise, not enough to dial.

    The teacher already has every number in her register, so this is not a
    secret kept from her; it keeps a child's home number out of screenshots,
    logs and the demo video.
    """
    digits = "".join(ch for ch in phone if ch.isdigit())
    if len(digits) < 4:
        return "·" * len(digits)
    return f"···{digits[-4:]}"


def call_time_label(call_at: str) -> str:
    """"7:00 pm", the way a teacher reads a time."""
    try:
        when = datetime.fromisoformat(call_at)
    except ValueError:
        return call_at
    hour_12 = when.hour % 12 or 12
    suffix = "am" if when.hour < 12 else "pm"
    return f"{hour_12}:{when.minute:02d} {suffix}"


# ---------------------------------------------------------------------------
# Opening the database.
# ---------------------------------------------------------------------------


def connect(path: str | Path | None = None) -> sqlite3.Connection:
    """Open the database, creating the tables if this is the first run."""
    target = Path(path) if path is not None else db_path()
    if str(target) != ":memory:":
        target.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(target))
    connection.row_factory = sqlite3.Row
    connection.executescript(SCHEMA)
    connection.commit()
    return connection


@contextmanager
def opened(path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """A connection that closes itself."""
    connection = connect(path)
    try:
        yield connection
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Classes and children.
# ---------------------------------------------------------------------------


def add_class(
    connection: sqlite3.Connection,
    *,
    name: str,
    class_number: int,
    section: str = "",
    teacher_name: str = "",
    school_name: str = "",
    language_code: str = "hi-IN",
) -> int:
    """Add a class, or return the id of the one already there."""
    cursor = connection.execute(
        """
        INSERT INTO classes
            (name, section, class_number, teacher_name, school_name,
             language_code, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (class_number, section) DO UPDATE SET
            name = excluded.name,
            teacher_name = excluded.teacher_name,
            school_name = excluded.school_name,
            language_code = excluded.language_code
        RETURNING id
        """,
        (
            name,
            section.upper(),
            class_number,
            teacher_name,
            school_name,
            language_code,
            _now(),
        ),
    )
    class_id = int(cursor.fetchone()[0])
    connection.commit()
    return class_id


def _class_from_row(row: sqlite3.Row) -> SchoolClass:
    return SchoolClass(
        id=row["id"],
        name=row["name"],
        section=row["section"],
        class_number=row["class_number"],
        teacher_name=row["teacher_name"],
        school_name=row["school_name"],
        language_code=row["language_code"],
    )


def list_classes(connection: sqlite3.Connection) -> list[SchoolClass]:
    rows = connection.execute(
        "SELECT * FROM classes ORDER BY class_number, section"
    ).fetchall()
    return [_class_from_row(row) for row in rows]


def get_class(connection: sqlite3.Connection, class_id: int) -> SchoolClass:
    row = connection.execute(
        "SELECT * FROM classes WHERE id = ?", (class_id,)
    ).fetchone()
    if row is None:
        raise StoreError(f"there is no class {class_id}")
    return _class_from_row(row)


def find_class(
    connection: sqlite3.Connection, *, class_number: int, section: str | None
) -> SchoolClass | None:
    """The class the teacher named, matching on the section only if she said one."""
    if section:
        row = connection.execute(
            "SELECT * FROM classes WHERE class_number = ? AND section = ?",
            (class_number, section.upper()),
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT * FROM classes WHERE class_number = ? ORDER BY section LIMIT 1",
            (class_number,),
        ).fetchone()
    return _class_from_row(row) if row else None


def add_child(
    connection: sqlite3.Connection,
    *,
    class_id: int,
    name: str,
    parent_phone: str,
    language_code: str = "hi-IN",
    consent: bool = False,
    consent_note: str = "",
) -> int:
    """Add one child to a class, or update the one already there."""
    cursor = connection.execute(
        """
        INSERT INTO children
            (class_id, name, parent_phone, language_code, consent, consent_at,
             consent_note, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (class_id, name, parent_phone) DO UPDATE SET
            language_code = excluded.language_code
        RETURNING id
        """,
        (
            class_id,
            name,
            parent_phone,
            language_code,
            1 if consent else 0,
            _now() if consent else None,
            consent_note,
            _now(),
        ),
    )
    child_id = int(cursor.fetchone()[0])
    connection.commit()
    return child_id


def _child_from_row(row: sqlite3.Row) -> Child:
    return Child(
        id=row["id"],
        class_id=row["class_id"],
        name=row["name"],
        parent_phone=row["parent_phone"],
        language_code=row["language_code"],
        consent=bool(row["consent"]),
        consent_at=row["consent_at"],
        consent_note=row["consent_note"],
        stopped=bool(row["stopped"]),
    )


def list_children(connection: sqlite3.Connection, class_id: int) -> list[Child]:
    """Every child in the class, consented or not, in register order."""
    rows = connection.execute(
        "SELECT * FROM children WHERE class_id = ? ORDER BY name", (class_id,)
    ).fetchall()
    return [_child_from_row(row) for row in rows]


def get_child(connection: sqlite3.Connection, child_id: int) -> Child:
    row = connection.execute(
        "SELECT * FROM children WHERE id = ?", (child_id,)
    ).fetchone()
    if row is None:
        raise StoreError(f"there is no child {child_id}")
    return _child_from_row(row)


def children_to_call(connection: sqlite3.Connection, class_id: int) -> list[Child]:
    """The only list any call may be placed from.

    Consent is checked in SQL *and* again in Python through
    :attr:`Child.may_be_called`, so a change to one of them cannot quietly open
    the gate on its own.
    """
    rows = connection.execute(
        """
        SELECT * FROM children
        WHERE class_id = ? AND consent = 1 AND stopped = 0
        ORDER BY name
        """,
        (class_id,),
    ).fetchall()
    children = [_child_from_row(row) for row in rows]
    return [child for child in children if child.may_be_called]


def set_consent(
    connection: sqlite3.Connection,
    child_id: int,
    *,
    consent: bool,
    note: str = "",
) -> None:
    """Record what the parent said on the consent call.

    Consent cannot un-stop a family: once someone has said stop, the number
    stays stopped, and setting the flag on a stopped child is refused outright
    rather than quietly written and then filtered out later.
    """
    if consent:
        child = get_child(connection, child_id)
        if child.stopped:
            raise StoreError(
                f"{child.name}'s family asked us to stop calling, so consent "
                "cannot be set again from here: that needs a new consent call "
                "and the stop lifted by hand"
            )
    connection.execute(
        """
        UPDATE children
        SET consent = ?, consent_at = ?, consent_note = ?
        WHERE id = ?
        """,
        (1 if consent else 0, _now() if consent else None, note, child_id),
    )
    connection.commit()


def stop_child(connection: sqlite3.Connection, child_id: int) -> None:
    """Someone said "stop". This child is never called again."""
    connection.execute(
        "UPDATE children SET stopped = 1, stopped_at = ?, consent = 0 WHERE id = ?",
        (_now(), child_id),
    )
    connection.commit()


def stop_number(connection: sqlite3.Connection, parent_phone: str) -> int:
    """Stop every child on this number, whichever class they are in.

    One family often has more than one child in the school, and "stop calling
    us" means the number, not one row.
    """
    cursor = connection.execute(
        """
        UPDATE children SET stopped = 1, stopped_at = ?, consent = 0
        WHERE parent_phone = ?
        """,
        (_now(), parent_phone),
    )
    connection.commit()
    return cursor.rowcount


# ---------------------------------------------------------------------------
# The consent call itself: who has been asked, and what they said.
# ---------------------------------------------------------------------------

#: A consent call that has been placed but has not come back yet.
CONSENT_ASKED = "asked"


def children_needing_consent(
    connection: sqlite3.Connection, class_id: int
) -> list[Child]:
    """Children who have not answered a consent call yet.

    A child who said yes is left out because they already answered, and a
    stopped family is left out because they are never called again.  Everybody
    else - never asked, said no, or answered something the agent could not read
    - may be asked once more.
    """
    return [
        child
        for child in list_children(connection, class_id)
        if not child.consent and not child.stopped
    ]


def start_consent_call(
    connection: sqlite3.Connection,
    child_id: int,
    *,
    attempt_id: str | None = None,
) -> int:
    """Open a consent-call row for one child.  Returns its id.

    Refuses a stopped family: a stop is not undone by asking again.
    """
    child = get_child(connection, child_id)
    if child.stopped:
        raise ConsentMissing(
            f"{child.name}'s family asked us to stop calling, so no consent "
            "call may be placed to them"
        )
    cursor = connection.execute(
        """
        INSERT INTO consent_calls (child_id, attempt_id, answer, created_at)
        VALUES (?, ?, ?, ?)
        RETURNING id
        """,
        (child_id, attempt_id, CONSENT_ASKED, _now()),
    )
    consent_call_id = int(cursor.fetchone()[0])
    connection.commit()
    return consent_call_id


def set_consent_attempt(
    connection: sqlite3.Connection, consent_call_id: int, attempt_id: str
) -> None:
    """Put Sarvam's attempt id on a consent call, once the call is placed."""
    connection.execute(
        "UPDATE consent_calls SET attempt_id = ? WHERE id = ?",
        (attempt_id, consent_call_id),
    )
    connection.commit()


def consent_call_for_attempt(
    connection: sqlite3.Connection, attempt_id: str
) -> sqlite3.Row | None:
    """The consent call Sarvam is telling us about, found by its attempt id."""
    return connection.execute(
        """
        SELECT * FROM consent_calls
        WHERE attempt_id = ? ORDER BY id DESC LIMIT 1
        """,
        (attempt_id,),
    ).fetchone()


def latest_consent_call(
    connection: sqlite3.Connection, child_id: int
) -> sqlite3.Row | None:
    """The most recent consent call for one child, if there has been one."""
    return connection.execute(
        "SELECT * FROM consent_calls WHERE child_id = ? ORDER BY id DESC LIMIT 1",
        (child_id,),
    ).fetchone()


def consent_states(
    connection: sqlite3.Connection, class_id: int
) -> dict[int, dict[str, Any]]:
    """One line per child about their consent call, for the class list.

    ``{child_id: {"answer": "asked", "note": ..., "asked_at": ...}}``, with no
    entry for a child who has never been called.
    """
    rows = connection.execute(
        """
        SELECT c.id AS child_id, cc.answer, cc.note, cc.created_at, cc.answered_at
        FROM children c
        JOIN consent_calls cc ON cc.child_id = c.id
        WHERE c.class_id = ?
          AND cc.id = (SELECT MAX(id) FROM consent_calls WHERE child_id = c.id)
        """,
        (class_id,),
    ).fetchall()
    return {
        int(row["child_id"]): {
            "answer": row["answer"],
            "note": row["note"],
            "asked_at": row["created_at"],
            "answered_at": row["answered_at"],
        }
        for row in rows
    }


def record_consent_answer(
    connection: sqlite3.Connection,
    child_id: int,
    *,
    decision: str,
    source: str = "",
    note: str = "",
    attempt_id: str | None = None,
    call_status: str | None = None,
) -> None:
    """Write down what one consent call decided, and act on it.

    The whole consent rule in one place:

    * ``yes`` - and only ``yes`` - sets the flag, with the time it was given.
    * ``no`` clears it: an explicit refusal is an answer, and it overrides an
      older yes.
    * ``stop`` stops every child on that number, for good.
    * anything else - ``unclear``, an unanswered call, a failed call - changes
      nothing at all.  A child who had consent keeps it; a child who did not
      still does not.
    """
    child = get_child(connection, child_id)
    answer = decision.strip().lower()

    if answer == "stop":
        stop_number(connection, child.parent_phone)
    elif answer == "yes":
        set_consent(connection, child_id, consent=True, note=note)
    elif answer == "no":
        set_consent(connection, child_id, consent=False, note=note)

    row = latest_consent_call(connection, child_id)
    if row is not None and (
        row["answer"] == CONSENT_ASKED
        or (attempt_id and row["attempt_id"] == attempt_id)
    ):
        connection.execute(
            """
            UPDATE consent_calls
            SET answer = ?, source = ?, note = ?, call_status = ?,
                answered_at = ?, attempt_id = COALESCE(attempt_id, ?)
            WHERE id = ?
            """,
            (answer, source, note, call_status, _now(), attempt_id, row["id"]),
        )
    else:
        connection.execute(
            """
            INSERT INTO consent_calls
                (child_id, attempt_id, answer, source, note, call_status,
                 created_at, answered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                child_id,
                attempt_id,
                answer,
                source,
                note,
                call_status,
                _now(),
                _now(),
            ),
        )
    connection.commit()


def assert_may_be_called(connection: sqlite3.Connection, child_id: int) -> Child:
    """Fetch a child, refusing to hand back one who may not be called.

    The last gate before a number is handed to Voice Agents.
    """
    child = get_child(connection, child_id)
    if not child.may_be_called:
        raise ConsentMissing(
            f"{child.name} may not be called: {child.why_not_called()}"
        )
    return child


# ---------------------------------------------------------------------------
# Runs: tonight's page.
# ---------------------------------------------------------------------------


def create_run(
    connection: sqlite3.Connection,
    *,
    class_id: int,
    page: int,
    passage_text: str,
    call_at: str,
    subject: str = "",
    book_id: str = "",
    language_code: str = "hi-IN",
    passage_source: str = "",
    transcript: str = "",
    demo: bool = False,
    notes: list[str] | None = None,
) -> int:
    """Save a planned page as a draft. Nothing is called until it is approved."""
    cursor = connection.execute(
        """
        INSERT INTO runs
            (class_id, status, page, subject, book_id, language_code,
             passage_text, passage_source, call_at, transcript, demo,
             notes_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            class_id,
            RUN_DRAFT,
            page,
            subject,
            book_id,
            language_code,
            passage_text,
            passage_source,
            call_at,
            transcript,
            1 if demo else 0,
            json.dumps(notes or [], ensure_ascii=False),
            _now(),
        ),
    )
    run_id = int(cursor.fetchone()[0])
    connection.commit()
    return run_id


def _run_from_row(row: sqlite3.Row) -> Run:
    return Run(
        id=row["id"],
        class_id=row["class_id"],
        status=row["status"],
        page=row["page"],
        passage_text=row["passage_text"],
        call_at=row["call_at"],
        subject=row["subject"],
        book_id=row["book_id"],
        language_code=row["language_code"],
        passage_source=row["passage_source"],
        transcript=row["transcript"],
        demo=bool(row["demo"]),
        campaign_id=row["campaign_id"],
        notes=json.loads(row["notes_json"] or "[]"),
        created_at=row["created_at"],
        approved_at=row["approved_at"],
    )


def get_run(connection: sqlite3.Connection, run_id: int) -> Run:
    row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise StoreError(f"there is no run {run_id}")
    return _run_from_row(row)


def list_runs(connection: sqlite3.Connection, limit: int = 20) -> list[Run]:
    rows = connection.execute(
        "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
    ).fetchall()
    return [_run_from_row(row) for row in rows]


def approve_run(
    connection: sqlite3.Connection, run_id: int, *, campaign_id: str | None = None
) -> Run:
    """Mark a run approved. Returns the run as it now is.

    Approving twice is refused rather than ignored: the second press would
    place a second round of calls to the same families.
    """
    run = get_run(connection, run_id)
    if run.approved:
        raise StoreError(
            f"run {run_id} was already approved at {run.approved_at}; the calls "
            "for tonight have been scheduled once already"
        )
    connection.execute(
        "UPDATE runs SET status = ?, approved_at = ?, campaign_id = ? WHERE id = ?",
        (RUN_APPROVED, _now(), campaign_id, run_id),
    )
    connection.commit()
    return get_run(connection, run_id)


def reschedule_run(
    connection: sqlite3.Connection, run_id: int, call_at: str
) -> Run:
    """Move a draft run's call time.  Returns the run as it now is.

    This is the late-approval case: the teacher planned a 7 pm run and pressed
    Approve at 7:05, so the time she approves is not the time she planned.  An
    approved run cannot be moved - its campaign already exists at Sarvam - so
    this refuses rather than leaving the screen and the campaign disagreeing.
    """
    run = get_run(connection, run_id)
    if run.approved:
        raise StoreError(
            f"run {run_id} was already approved at {run.approved_at}, so its "
            "call time cannot be moved; plan tonight's page again instead"
        )
    try:
        datetime.fromisoformat(call_at)
    except ValueError as exc:
        raise StoreError(
            f"{call_at!r} is not a time this app can read; it wants "
            "YYYY-MM-DDTHH:MM"
        ) from exc
    connection.execute(
        "UPDATE runs SET call_at = ? WHERE id = ?", (call_at, run_id)
    )
    connection.commit()
    return get_run(connection, run_id)


def set_run_campaign(
    connection: sqlite3.Connection, run_id: int, campaign_id: str
) -> None:
    connection.execute(
        "UPDATE runs SET campaign_id = ? WHERE id = ?", (campaign_id, run_id)
    )
    connection.commit()


def add_run_note(connection: sqlite3.Connection, run_id: int, note: str) -> None:
    """Add one line the teacher or the owner should know about this run."""
    run = get_run(connection, run_id)
    notes = [*run.notes, note]
    connection.execute(
        "UPDATE runs SET notes_json = ? WHERE id = ?",
        (json.dumps(notes, ensure_ascii=False), run_id),
    )
    connection.commit()


def finish_run_if_complete(connection: sqlite3.Connection, run_id: int) -> bool:
    """Mark the run done once no reading is still waiting."""
    waiting = connection.execute(
        "SELECT COUNT(*) FROM readings WHERE run_id = ? AND status = ?",
        (run_id, READING_WAITING),
    ).fetchone()[0]
    if waiting:
        return False
    connection.execute(
        "UPDATE runs SET status = ? WHERE id = ? AND status = ?",
        (RUN_DONE, run_id, RUN_APPROVED),
    )
    connection.commit()
    return True


# ---------------------------------------------------------------------------
# Readings: one per child per run.
# ---------------------------------------------------------------------------


def start_reading(
    connection: sqlite3.Connection,
    *,
    run_id: int,
    child_id: int,
    attempt_id: str | None = None,
) -> int:
    """Open a waiting reading for one child, after the consent gate has passed.

    The gate is applied here too, so no caller can create a reading - and
    therefore a call - for a child who may not be called.
    """
    assert_may_be_called(connection, child_id)
    cursor = connection.execute(
        """
        INSERT INTO readings (run_id, child_id, status, attempt_id, created_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (run_id, child_id) DO UPDATE SET
            attempt_id = excluded.attempt_id
        RETURNING id
        """,
        (run_id, child_id, READING_WAITING, attempt_id, _now()),
    )
    reading_id = int(cursor.fetchone()[0])
    connection.commit()
    return reading_id


def reading_id_for_attempt(
    connection: sqlite3.Connection, attempt_id: str
) -> int | None:
    """Which reading an arriving webhook belongs to."""
    row = connection.execute(
        "SELECT id FROM readings WHERE attempt_id = ? ORDER BY id DESC LIMIT 1",
        (attempt_id,),
    ).fetchone()
    return int(row[0]) if row else None


def save_score(
    connection: sqlite3.Connection,
    reading_id: int,
    report: Any,
    *,
    interaction_id: str | None = None,
    call_status: str | None = None,
    source: str = "recording",
) -> None:
    """Store one scored reading: the numbers and the per-word verdicts.

    `report` is a :class:`~paathshaam.models.ReadingReport`.  No audio and no
    transcript text reaches this table - only the passage's own words and what
    was heard in each one's place, which is what the teacher's list shows.
    """
    connection.execute(
        """
        UPDATE readings SET
            status = ?, interaction_id = ?, call_status = ?,
            wcpm = ?, accuracy = ?, reading_seconds = ?,
            counts_json = ?, needs_help = ?, reasons_json = ?, notes_json = ?,
            source = ?, scored_at = ?, not_reached_reason = NULL
        WHERE id = ?
        """,
        (
            READING_SCORED,
            interaction_id,
            call_status,
            report.wcpm,
            report.accuracy,
            report.reading_seconds,
            json.dumps(report.counts),
            1 if report.needs_help else 0,
            json.dumps(report.needs_help_reasons, ensure_ascii=False),
            json.dumps(report.notes, ensure_ascii=False),
            source,
            _now(),
            reading_id,
        ),
    )
    connection.execute("DELETE FROM word_results WHERE reading_id = ?", (reading_id,))
    connection.executemany(
        """
        INSERT INTO word_results
            (reading_id, word_index, passage_word, status, heard, similarity, reason)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                reading_id,
                word.index,
                word.passage_word,
                word.status.value,
                word.heard,
                word.similarity,
                word.reason,
            )
            for word in report.words
        ],
    )
    connection.commit()


def save_not_reached(
    connection: sqlite3.Connection,
    reading_id: int,
    *,
    reason: str,
    call_status: str | None = None,
    attempt_id: str | None = None,
) -> None:
    """Record that there is no reading to score, and why."""
    connection.execute(
        """
        UPDATE readings SET
            status = ?, not_reached_reason = ?, call_status = ?,
            attempt_id = COALESCE(?, attempt_id), scored_at = ?
        WHERE id = ?
        """,
        (
            READING_NOT_REACHED,
            reason,
            call_status,
            attempt_id,
            _now(),
            reading_id,
        ),
    )
    connection.commit()


def reading_rows(connection: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """Every reading of one run, with the child's name joined on."""
    return connection.execute(
        """
        SELECT r.*, c.name AS child_name, c.language_code AS child_language
        FROM readings r
        JOIN children c ON c.id = r.child_id
        WHERE r.run_id = ?
        ORDER BY c.name
        """,
        (run_id,),
    ).fetchall()


def word_rows(connection: sqlite3.Connection, reading_id: int) -> list[sqlite3.Row]:
    """One reading's per-word verdicts, in the order they are printed."""
    return connection.execute(
        """
        SELECT * FROM word_results WHERE reading_id = ? ORDER BY word_index
        """,
        (reading_id,),
    ).fetchall()


def reading_for_child(
    connection: sqlite3.Connection, run_id: int, child_id: int
) -> sqlite3.Row | None:
    return connection.execute(
        """
        SELECT r.*, c.name AS child_name
        FROM readings r JOIN children c ON c.id = r.child_id
        WHERE r.run_id = ? AND r.child_id = ?
        """,
        (run_id, child_id),
    ).fetchone()

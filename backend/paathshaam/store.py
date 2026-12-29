"""The small SQLite store behind the teacher's page.

Eight tables, and one rule that matters more than the rest of them:

    Only a child whose ``consent`` flag is true and who has not been stopped is
    ever returned by :func:`children_to_call`.

Every call the app places goes through that one function, so a number without
consent cannot be dialled by any code path.  :func:`stop_child` and
:func:`stop_number` are the "stop" anyone can ask for on a call, and a stopped
number stays stopped even if consent is set again.

What is kept, and what is not:

* kept - a class, a child's name, the parent's number, the language, the consent
  flag and what each consent call decided, tonight's page, each reading's scores
  and word results, and a photographed register page's rows for as long as it
  takes the teacher to check and save them.
* never kept - the register photo itself.  It is deleted as soon as Document AI
  Extract has read it, and no row in ``register_rows`` points back to an image.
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

-- One teacher's sign-in.  The password itself is never stored: only a bcrypt
-- hash of it, which is what `auth.verify_password` checks a typed password
-- against.  Nothing else in the app ever reads `password_hash`.
CREATE TABLE IF NOT EXISTS teachers (
    id                INTEGER PRIMARY KEY,
    -- Folded to lower case before it is written, so one address is one teacher
    -- however she capitalises it when she signs in.
    email             TEXT NOT NULL UNIQUE,
    password_hash     TEXT NOT NULL,
    name              TEXT NOT NULL DEFAULT '',
    school_name       TEXT NOT NULL DEFAULT '',
    -- What she types in "the classes you teach": free text, her own words.
    classes_taught    TEXT NOT NULL DEFAULT '',
    language_code     TEXT NOT NULL DEFAULT 'hi-IN',
    default_call_time TEXT NOT NULL DEFAULT '19:00',
    -- 1 for the one account the judges are given.  It is an ordinary teacher in
    -- every other way; the flag only lets a screen label itself.
    is_demo           INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT NOT NULL
);

-- One signed-in browser.  The cookie's own value is never stored: the primary
-- key is a SHA-256 of it, so a stolen copy of this table cannot be used to sign
-- in as anybody.  Signing out deletes the row, which is what makes it a real
-- sign-out rather than a forgotten cookie.
CREATE TABLE IF NOT EXISTS teacher_sessions (
    token_hash TEXT PRIMARY KEY,
    teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS classes (
    id            INTEGER PRIMARY KEY,
    -- Whose class this is.  Every route that returns children, runs or
    -- readings reaches them through a class, so this one column is what keeps
    -- one teacher out of another teacher's register.
    teacher_id    INTEGER REFERENCES teachers(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,
    section       TEXT NOT NULL DEFAULT '',
    class_number  INTEGER NOT NULL,
    teacher_name  TEXT NOT NULL DEFAULT '',
    school_name   TEXT NOT NULL DEFAULT '',
    language_code TEXT NOT NULL DEFAULT 'hi-IN',
    created_at    TEXT NOT NULL,
    -- Two teachers may each have a Class 3B, so the section is only unique
    -- within one teacher's own register.
    UNIQUE (teacher_id, class_number, section)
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
    -- What she confirmed, and what is read to the children.  Only
    -- `confirm_passage` writes it, and only after she has checked the page.
    passage_text   TEXT NOT NULL,
    -- What Document AI actually read off the page, before any correction of
    -- hers.  Kept beside the confirmed text so the two can be compared and so
    -- the confirm screen can show her what it started as.
    extracted_text TEXT NOT NULL DEFAULT '',
    passage_source TEXT NOT NULL DEFAULT '',
    -- Who pressed Confirm on this page, and when.  Until both are set the run
    -- is unconfirmed, and `approve_run` refuses an unconfirmed run outright:
    -- no child is ever read a page a teacher has not looked at.
    confirmed_by   INTEGER REFERENCES teachers(id),
    confirmed_at   TEXT,
    -- The uploaded book this page came out of, so the confirm screen can put
    -- the page itself next to the text.  Empty for a page read off the shelf
    -- in textbooks.json.
    upload_id      INTEGER REFERENCES textbook_uploads(id) ON DELETE SET NULL,
    book_name      TEXT NOT NULL DEFAULT '',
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

-- The words the call itself practised with one child, and whether the practice
-- worked.  One row per word per evening it was practised on.
--
-- This is the only place a word the *agent* chose is written down.  It holds no
-- audio and nothing either side said: the word is one of the printed passage's
-- own words, and `outcome` is what a later reading of a page containing that
-- word made of it.  `outcome` is 'waiting' until such a reading comes in, then
-- 'correct', 'wrong' or 'unsure' - and 'unsure' is never read as still wrong,
-- the same rule the per-word scoring follows.
CREATE TABLE IF NOT EXISTS practised_words (
    id                 INTEGER PRIMARY KEY,
    reading_id         INTEGER NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
    run_id             INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    child_id           INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    -- The word as printed on the page, which is what the teacher reads.
    word               TEXT NOT NULL,
    -- The same word in the aligner's normalised form, which is what one
    -- evening's word is matched to another evening's by.
    normalized         TEXT NOT NULL,
    -- Where the list came from: 'agent' for the agent's own practised_words
    -- output variable, 'simulated' for demo mode, 'synthetic' for the labelled
    -- synthetic test reading.  Never shown as anything it is not.
    source             TEXT NOT NULL DEFAULT 'agent',
    outcome            TEXT NOT NULL DEFAULT 'waiting',
    outcome_reading_id INTEGER REFERENCES readings(id) ON DELETE SET NULL,
    created_at         TEXT NOT NULL,
    outcome_at         TEXT,
    UNIQUE (reading_id, normalized)
);

-- The two questions one evening's page is asked about, written by Sarvam 105B
-- from the text the teacher confirmed and then corrected by her on the confirm
-- screen.  One row per question per run, in the order the call asks them.
--
-- These are never written from unconfirmed text: `save_run_questions` refuses a
-- run no teacher has confirmed, for the same reason `approve_run` does.  A
-- question is read to a child and marked, so it is held to the same rule the
-- passage is.
--
-- Nothing a child said is here.  `expected_answer` and `key_points` are the
-- page's own words.
CREATE TABLE IF NOT EXISTS run_questions (
    id              INTEGER PRIMARY KEY,
    run_id          INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    -- 0 for the first question asked, 1 for the second.
    position        INTEGER NOT NULL,
    -- 'what_happened' or 'why'.
    kind            TEXT NOT NULL,
    question        TEXT NOT NULL,
    expected_answer TEXT NOT NULL,
    -- The few words the answer turns on, as a JSON list of the page's own words.
    key_points_json TEXT NOT NULL DEFAULT '[]',
    -- 'model' for what Sarvam 105B wrote, 'teacher' once she has corrected it,
    -- 'demo' for the static demo's own example. Never shown as anything it is not.
    source          TEXT NOT NULL DEFAULT 'model',
    edited          INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL,
    UNIQUE (run_id, position)
);

-- What one child made of one question on one call: understood, partly, not,
-- unsure, or skipped - and one line the teacher can read saying why.
--
-- `asked_on` says which evening's question this was.  'today' is a question
-- about the page the child has just read; 'recall_1' and 'recall_3' are the
-- same story asked about again one and three evenings later, which is how the
-- teacher sees whether it stuck after a few days rather than only overnight.
--
-- **What the child actually said is not stored, here or anywhere.**  The
-- answer is compared with the expected answer while the call is being scored
-- and then dropped with the rest of the audio; only the mark and the one-line
-- reason are kept, which is the same rule the reading follows.
CREATE TABLE IF NOT EXISTS question_results (
    id           INTEGER PRIMARY KEY,
    -- The reading - that is, the call - this answer was given on.
    reading_id   INTEGER NOT NULL REFERENCES readings(id) ON DELETE CASCADE,
    run_id       INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    child_id     INTEGER NOT NULL REFERENCES children(id) ON DELETE CASCADE,
    -- The question that was asked, which may belong to an earlier run than the
    -- call it was asked on: that is what a recall question is.
    question_id  INTEGER NOT NULL REFERENCES run_questions(id) ON DELETE CASCADE,
    -- The run the question came off, kept so "remembered after 3 days" can be
    -- worked out without walking back through the questions.
    story_run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    -- 'today', 'recall_1' or 'recall_3'.
    asked_on     TEXT NOT NULL DEFAULT 'today',
    -- 'understood', 'partly', 'not', 'unsure' or 'skipped'.
    mark         TEXT NOT NULL,
    -- One line, in English, that the teacher can read. Never the child's words.
    reason       TEXT NOT NULL DEFAULT '',
    -- 'transcript' for the after-call marking, 'agent' for the agent's own live
    -- mark, 'simulated' or 'demo' for a made-up one.
    source       TEXT NOT NULL DEFAULT 'transcript',
    created_at   TEXT NOT NULL,
    UNIQUE (reading_id, question_id)
);

-- One photographed register page, read by Document AI Extract and waiting for
-- the teacher to check it.  Nothing here has reached `children` yet, so
-- nothing here can be dialled by any code path: `children_to_call` only ever
-- looks at `children`, and a row saved from here starts with consent 0.
--
-- The photo itself is never stored, here or anywhere: it is deleted the moment
-- Extract has read it.  What is kept is the same four fields the register
-- already holds on paper, for as long as it takes her to press Save.
CREATE TABLE IF NOT EXISTS register_uploads (
    id         INTEGER PRIMARY KEY,
    class_id   INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    -- 'draft' until she saves it, then 'saved'; 'discarded' if she throws it away.
    status     TEXT NOT NULL DEFAULT 'draft',
    filename   TEXT NOT NULL DEFAULT '',
    notes_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL,
    saved_at   TEXT
);

CREATE TABLE IF NOT EXISTS register_rows (
    id              INTEGER PRIMARY KEY,
    upload_id       INTEGER NOT NULL REFERENCES register_uploads(id) ON DELETE CASCADE,
    row_index       INTEGER NOT NULL,
    roll_number     INTEGER,
    child_name      TEXT NOT NULL DEFAULT '',
    parent_name     TEXT NOT NULL DEFAULT '',
    -- '+91XXXXXXXXXX' once it checks out, empty while it does not.
    parent_phone    TEXT NOT NULL DEFAULT '',
    -- What Extract actually read, so she can see what needs correcting.
    phone_as_read   TEXT NOT NULL DEFAULT '',
    name_confidence  REAL,
    phone_confidence REAL,
    problems_json   TEXT NOT NULL DEFAULT '[]',
    edited          INTEGER NOT NULL DEFAULT 0,
    -- Set to the child's id once this row has been saved into `children`.
    child_id        INTEGER,
    UNIQUE (upload_id, row_index)
);

-- One textbook the teacher uploaded for one class: the whole PDF once, or a
-- photograph of a single page.  The file is kept, unlike a register photo,
-- because the page has to be shown back to her on the confirm screen and
-- because tomorrow's page comes out of the same book.  It holds no child's
-- name and no number - it is a printed schoolbook page.
CREATE TABLE IF NOT EXISTS textbook_uploads (
    id                 INTEGER PRIMARY KEY,
    class_id           INTEGER NOT NULL REFERENCES classes(id) ON DELETE CASCADE,
    teacher_id         INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
    -- 'pdf' for a whole book, 'page_photo' for a photograph of one page.
    kind               TEXT NOT NULL DEFAULT 'pdf',
    book_name          TEXT NOT NULL,
    subject            TEXT NOT NULL DEFAULT '',
    language_code      TEXT NOT NULL DEFAULT 'hi-IN',
    filename           TEXT NOT NULL DEFAULT '',
    -- Where the file is on this server's disk.  Never sent to a browser as a
    -- path: the page is served by id, through a route that checks the session.
    stored_path        TEXT NOT NULL DEFAULT '',
    media_type         TEXT NOT NULL DEFAULT 'application/pdf',
    page_count         INTEGER,
    -- The page number printed on the PDF's first page, as textbooks.json's
    -- own `first_printed_page` means it.
    first_printed_page INTEGER NOT NULL DEFAULT 1,
    created_at         TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_classes_teacher ON classes(teacher_id);
CREATE INDEX IF NOT EXISTS idx_sessions_teacher ON teacher_sessions(teacher_id);
CREATE INDEX IF NOT EXISTS idx_uploads_class ON textbook_uploads(class_id, id);
CREATE INDEX IF NOT EXISTS idx_children_class ON children(class_id);
CREATE INDEX IF NOT EXISTS idx_consent_child ON consent_calls(child_id);
CREATE INDEX IF NOT EXISTS idx_consent_attempt ON consent_calls(attempt_id);
CREATE INDEX IF NOT EXISTS idx_readings_run ON readings(run_id);
CREATE INDEX IF NOT EXISTS idx_words_reading ON word_results(reading_id, word_index);
CREATE INDEX IF NOT EXISTS idx_practised_child ON practised_words(child_id, id);
CREATE INDEX IF NOT EXISTS idx_practised_reading ON practised_words(reading_id);
CREATE INDEX IF NOT EXISTS idx_run_questions ON run_questions(run_id, position);
CREATE INDEX IF NOT EXISTS idx_question_results_child ON question_results(child_id, id);
CREATE INDEX IF NOT EXISTS idx_question_results_reading ON question_results(reading_id);
CREATE INDEX IF NOT EXISTS idx_register_rows ON register_rows(upload_id, row_index);
CREATE INDEX IF NOT EXISTS idx_register_uploads_class ON register_uploads(class_id);
"""


class StoreError(RuntimeError):
    """Something was asked of the store that it will not do."""


class PassageNotConfirmed(StoreError):
    """A run was asked to be approved before a teacher confirmed its page.

    Like :class:`ConsentMissing` this is an error and not a silent skip: the
    teacher pressed Approve, so she is owed a sentence saying what is missing.
    """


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
    #: Whose register this class is on.  ``None`` for a class nobody owns.
    teacher_id: int | None = None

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
            "teacher_id": self.teacher_id,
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
    extracted_text: str = ""
    confirmed_by: int | None = None
    confirmed_at: str | None = None
    upload_id: int | None = None
    book_name: str = ""
    transcript: str = ""
    demo: bool = False
    campaign_id: str | None = None
    notes: list[str] = field(default_factory=list)
    created_at: str = ""
    approved_at: str | None = None

    @property
    def approved(self) -> bool:
        return self.status in (RUN_APPROVED, RUN_DONE)

    @property
    def confirmed(self) -> bool:
        """Whether a teacher has read this page and pressed Confirm.

        This is the gate on :func:`approve_run`: an unconfirmed page is never
        read to a child, however it was planned.
        """
        return bool(self.confirmed_at)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "class_id": self.class_id,
            "status": self.status,
            "approved": self.approved,
            "page": self.page,
            "subject": self.subject,
            "book_id": self.book_id,
            "book_name": self.book_name,
            "upload_id": self.upload_id,
            "language_code": self.language_code,
            "passage_text": self.passage_text,
            "extracted_text": self.extracted_text,
            "passage_source": self.passage_source,
            "confirmed": self.confirmed,
            "confirmed_by": self.confirmed_by,
            "confirmed_at": self.confirmed_at,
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
    # check_same_thread=False, because FastAPI runs a sync dependency like
    # ``api.get_db`` in a worker thread and then hands what it yielded to an
    # ``async def`` route running on the event loop - two different threads for
    # one connection, which sqlite3 otherwise refuses outright.  It is safe
    # here: every request opens and closes its own connection, so no two
    # threads ever hold the same one at the same time.
    connection = sqlite3.connect(str(target), check_same_thread=False)
    connection.row_factory = sqlite3.Row
    migrate(connection)
    connection.executescript(SCHEMA)
    connection.commit()
    return connection


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    """The column names a table already has, or an empty set if it has none."""
    rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
    return {str(row["name"]) for row in rows}


def migrate(connection: sqlite3.Connection) -> list[str]:
    """Bring a database written by an earlier version up to today's schema.

    ``CREATE TABLE IF NOT EXISTS`` adds a missing *table* but never a missing
    *column*, so a file that already holds a term's readings would otherwise
    break the moment sign-in was added.  Each step here is skipped when it has
    already been done, so this is safe to run on every connection, and it runs
    before :data:`SCHEMA` so the new tables land on a shape that fits them.

    Returns the steps it actually took, for the owner to read.
    """
    done: list[str] = []
    tables = {
        str(row["name"])
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    }

    if "classes" in tables and "teacher_id" not in _columns(connection, "classes"):
        # `classes` was created with UNIQUE (class_number, section), which says
        # that one Class 3B exists in the whole world.  With more than one
        # teacher signed in that is wrong, and a UNIQUE declared inside CREATE
        # TABLE cannot be dropped, so the table is rebuilt.  Ids are carried
        # over unchanged, which is what keeps every children/runs row pointing
        # at the class it always pointed at.
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.executescript(
            """
            BEGIN;
            CREATE TABLE classes_migrated (
                id            INTEGER PRIMARY KEY,
                teacher_id    INTEGER,
                name          TEXT NOT NULL,
                section       TEXT NOT NULL DEFAULT '',
                class_number  INTEGER NOT NULL,
                teacher_name  TEXT NOT NULL DEFAULT '',
                school_name   TEXT NOT NULL DEFAULT '',
                language_code TEXT NOT NULL DEFAULT 'hi-IN',
                created_at    TEXT NOT NULL,
                UNIQUE (teacher_id, class_number, section)
            );
            INSERT INTO classes_migrated
                (id, teacher_id, name, section, class_number, teacher_name,
                 school_name, language_code, created_at)
            SELECT id, NULL, name, section, class_number, teacher_name,
                   school_name, language_code, created_at
            FROM classes;
            DROP TABLE classes;
            ALTER TABLE classes_migrated RENAME TO classes;
            COMMIT;
            """
        )
        connection.execute("PRAGMA foreign_keys = ON")
        done.append(
            "classes rebuilt so a class belongs to one teacher; every existing "
            "class is unassigned until a teacher claims it"
        )

    if "runs" in tables:
        existing = _columns(connection, "runs")
        for column, ddl in (
            ("extracted_text", "TEXT NOT NULL DEFAULT ''"),
            ("confirmed_by", "INTEGER"),
            ("confirmed_at", "TEXT"),
            ("upload_id", "INTEGER"),
            ("book_name", "TEXT NOT NULL DEFAULT ''"),
        ):
            if column not in existing:
                connection.execute(f"ALTER TABLE runs ADD COLUMN {column} {ddl}")
                done.append(f"runs.{column} added")

    if done:
        connection.commit()
    return done


@contextmanager
def opened(path: str | Path | None = None) -> Iterator[sqlite3.Connection]:
    """A connection that closes itself."""
    connection = connect(path)
    try:
        yield connection
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Teachers, and the sessions that sign them in.
#
# No plain password is written here or anywhere else.  `password_hash` holds
# what :mod:`paathshaam.auth` produced, and `teacher_sessions` holds a hash of
# the cookie rather than the cookie, so neither column can be replayed.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Teacher:
    """One signed-in teacher, and the profile her calls are greeted with."""

    id: int
    email: str
    name: str = ""
    school_name: str = ""
    classes_taught: str = ""
    language_code: str = "hi-IN"
    default_call_time: str = "19:00"
    is_demo: bool = False
    created_at: str = ""

    @property
    def display_name(self) -> str:
        """What a screen and a call greeting call her."""
        return self.name or self.email.split("@", 1)[0]

    def to_dict(self) -> dict[str, Any]:
        """Her profile, as the page shows it.

        The password hash is not in here, and no route returns it.
        """
        return {
            "id": self.id,
            "email": self.email,
            "name": self.name,
            "display_name": self.display_name,
            "school_name": self.school_name,
            "classes_taught": self.classes_taught,
            "language_code": self.language_code,
            "default_call_time": self.default_call_time,
            "is_demo": self.is_demo,
        }


class EmailAlreadyUsed(StoreError):
    """Somebody has already signed up with this address."""


def normalize_email(email: str) -> str:
    """One address, one spelling: trimmed and folded to lower case."""
    return email.strip().lower()


def _teacher_from_row(row: sqlite3.Row) -> Teacher:
    return Teacher(
        id=row["id"],
        email=row["email"],
        name=row["name"],
        school_name=row["school_name"],
        classes_taught=row["classes_taught"],
        language_code=row["language_code"],
        default_call_time=row["default_call_time"],
        is_demo=bool(row["is_demo"]),
        created_at=row["created_at"],
    )


def add_teacher(
    connection: sqlite3.Connection,
    *,
    email: str,
    password_hash: str,
    name: str = "",
    school_name: str = "",
    classes_taught: str = "",
    language_code: str = "hi-IN",
    default_call_time: str = "19:00",
    is_demo: bool = False,
) -> int:
    """Create one teacher.  ``password_hash`` is already hashed; this never hashes.

    Raises :class:`EmailAlreadyUsed` rather than overwriting, so a second
    sign-up on an address can never take over the first teacher's register.
    """
    try:
        cursor = connection.execute(
            """
            INSERT INTO teachers
                (email, password_hash, name, school_name, classes_taught,
                 language_code, default_call_time, is_demo, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                normalize_email(email),
                password_hash,
                name,
                school_name,
                classes_taught,
                language_code,
                default_call_time,
                1 if is_demo else 0,
                _now(),
            ),
        )
    except sqlite3.IntegrityError as exc:
        raise EmailAlreadyUsed(
            f"{normalize_email(email)} already has an account. Sign in instead."
        ) from exc
    teacher_id = int(cursor.fetchone()[0])
    connection.commit()
    return teacher_id


def get_teacher(connection: sqlite3.Connection, teacher_id: int) -> Teacher:
    row = connection.execute(
        "SELECT * FROM teachers WHERE id = ?", (teacher_id,)
    ).fetchone()
    if row is None:
        raise StoreError(f"there is no teacher {teacher_id}")
    return _teacher_from_row(row)


def list_teachers(connection: sqlite3.Connection) -> list[Teacher]:
    """Every teacher, for the seed script to report on.  No hashes."""
    rows = connection.execute("SELECT * FROM teachers ORDER BY id").fetchall()
    return [_teacher_from_row(row) for row in rows]


def find_teacher_by_email(
    connection: sqlite3.Connection, email: str
) -> Teacher | None:
    """The teacher with this address, or ``None``."""
    row = connection.execute(
        "SELECT * FROM teachers WHERE email = ?", (normalize_email(email),)
    ).fetchone()
    return None if row is None else _teacher_from_row(row)


def password_hash_for(connection: sqlite3.Connection, email: str) -> str | None:
    """The stored hash for one address, for :mod:`paathshaam.auth` to check.

    This is the only function that returns the hash, and no route puts what it
    returns into a response.
    """
    row = connection.execute(
        "SELECT password_hash FROM teachers WHERE email = ?",
        (normalize_email(email),),
    ).fetchone()
    return None if row is None else str(row["password_hash"])


def set_password_hash(
    connection: sqlite3.Connection, teacher_id: int, password_hash: str
) -> None:
    """Replace one teacher's stored hash."""
    connection.execute(
        "UPDATE teachers SET password_hash = ? WHERE id = ?",
        (password_hash, teacher_id),
    )
    connection.commit()


def update_teacher_profile(
    connection: sqlite3.Connection,
    teacher_id: int,
    *,
    name: str,
    school_name: str,
    classes_taught: str,
    language_code: str,
    default_call_time: str,
) -> Teacher:
    """Save her profile.  Her name and school reach the calls through this.

    Every class of hers that has no teacher name or school name on it takes
    hers, because those two are the greeting variables the agent says out loud
    - "Sunita madam", "Zilla Parishad School" - and they are read off the
    class by :func:`paathshaam.calls.agent_variables_for`.  A class she has
    deliberately given a different name keeps it.
    """
    connection.execute(
        """
        UPDATE teachers
           SET name = ?, school_name = ?, classes_taught = ?,
               language_code = ?, default_call_time = ?
         WHERE id = ?
        """,
        (
            name,
            school_name,
            classes_taught,
            language_code,
            default_call_time,
            teacher_id,
        ),
    )
    if name:
        connection.execute(
            "UPDATE classes SET teacher_name = ? "
            "WHERE teacher_id = ? AND teacher_name = ''",
            (name, teacher_id),
        )
    if school_name:
        connection.execute(
            "UPDATE classes SET school_name = ? "
            "WHERE teacher_id = ? AND school_name = ''",
            (school_name, teacher_id),
        )
    connection.commit()
    return get_teacher(connection, teacher_id)


def start_session(
    connection: sqlite3.Connection,
    *,
    teacher_id: int,
    token_hash: str,
    expires_at: str,
) -> None:
    """Remember one signed-in browser, by the hash of its cookie."""
    connection.execute(
        """
        INSERT OR REPLACE INTO teacher_sessions
            (token_hash, teacher_id, created_at, expires_at)
        VALUES (?, ?, ?, ?)
        """,
        (token_hash, teacher_id, _now(), expires_at),
    )
    connection.commit()


def teacher_for_session(
    connection: sqlite3.Connection, token_hash: str, *, now: str | None = None
) -> Teacher | None:
    """Whose session this is, or ``None`` if it is unknown or has run out.

    An expired row is deleted on the way past, so a stale cookie cleans up
    after itself instead of sitting in the table for a term.
    """
    row = connection.execute(
        "SELECT * FROM teacher_sessions WHERE token_hash = ?", (token_hash,)
    ).fetchone()
    if row is None:
        return None
    if str(row["expires_at"]) <= (now or _now()):
        end_session(connection, token_hash)
        return None
    try:
        return get_teacher(connection, int(row["teacher_id"]))
    except StoreError:
        return None


def end_session(connection: sqlite3.Connection, token_hash: str) -> None:
    """Sign out: the row goes, so the cookie stops meaning anything."""
    connection.execute(
        "DELETE FROM teacher_sessions WHERE token_hash = ?", (token_hash,)
    )
    connection.commit()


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
    teacher_id: int | None = None,
) -> int:
    """Add a class, or return the id of the one already there.

    ``teacher_id`` is whose register the class is on.  A class with no owner is
    reachable by no signed-in teacher, which is deliberate: it is what a class
    left behind by an older database looks like until somebody claims it.
    """
    cursor = connection.execute(
        """
        INSERT INTO classes
            (teacher_id, name, section, class_number, teacher_name, school_name,
             language_code, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (teacher_id, class_number, section) DO UPDATE SET
            name = excluded.name,
            teacher_name = excluded.teacher_name,
            school_name = excluded.school_name,
            language_code = excluded.language_code
        RETURNING id
        """,
        (
            teacher_id,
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
        teacher_id=row["teacher_id"],
    )


class NotYourClass(StoreError):
    """A teacher asked for a class that is not on her register.

    Deliberately worded, and answered, as "there is no such class": a teacher
    should not be able to learn from the error that somebody else has a Class
    3B.  The API turns this into a 404, never a 403.
    """


def list_classes(
    connection: sqlite3.Connection, teacher_id: int | None = None
) -> list[SchoolClass]:
    """Every class, or - given a teacher - only the ones on her own register."""
    if teacher_id is None:
        rows = connection.execute(
            "SELECT * FROM classes ORDER BY class_number, section"
        ).fetchall()
    else:
        rows = connection.execute(
            "SELECT * FROM classes WHERE teacher_id = ? "
            "ORDER BY class_number, section",
            (teacher_id,),
        ).fetchall()
    return [_class_from_row(row) for row in rows]


def get_class(
    connection: sqlite3.Connection,
    class_id: int,
    teacher_id: int | None = None,
) -> SchoolClass:
    """One class.  With ``teacher_id``, only if it is hers.

    Every route that reaches a child, a run or a reading comes through here
    with the signed-in teacher's id, which is what keeps one teacher out of
    another's register.
    """
    row = connection.execute(
        "SELECT * FROM classes WHERE id = ?", (class_id,)
    ).fetchone()
    if row is None:
        raise StoreError(f"there is no class {class_id}")
    school_class = _class_from_row(row)
    if teacher_id is not None and school_class.teacher_id != teacher_id:
        raise NotYourClass(f"there is no class {class_id} on your register")
    return school_class


def claim_class(
    connection: sqlite3.Connection, class_id: int, teacher_id: int
) -> SchoolClass:
    """Put a class that has no owner on this teacher's register.

    A class that already belongs to somebody is never taken from them: this
    refuses rather than reassigning.
    """
    school_class = get_class(connection, class_id)
    if school_class.teacher_id not in (None, teacher_id):
        raise NotYourClass(f"class {class_id} is already on another register")
    connection.execute(
        "UPDATE classes SET teacher_id = ? WHERE id = ?", (teacher_id, class_id)
    )
    connection.commit()
    return get_class(connection, class_id)


def find_class(
    connection: sqlite3.Connection,
    *,
    class_number: int,
    section: str | None,
    teacher_id: int | None = None,
) -> SchoolClass | None:
    """The class the teacher named, matching on the section only if she said one.

    With ``teacher_id`` the search stays inside her own register, so "Class 3B"
    spoken by one teacher can never find another teacher's Class 3B.
    """
    scope = "" if teacher_id is None else " AND teacher_id = ?"
    owner: tuple[Any, ...] = () if teacher_id is None else (teacher_id,)
    if section:
        row = connection.execute(
            "SELECT * FROM classes WHERE class_number = ? AND section = ?" + scope,
            (class_number, section.upper(), *owner),
        ).fetchone()
    else:
        row = connection.execute(
            "SELECT * FROM classes WHERE class_number = ?" + scope
            + " ORDER BY section LIMIT 1",
            (class_number, *owner),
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
    book_name: str = "",
    upload_id: int | None = None,
    language_code: str = "hi-IN",
    passage_source: str = "",
    extracted_text: str = "",
    transcript: str = "",
    demo: bool = False,
    confirmed: bool = False,
    confirmed_by: int | None = None,
    notes: list[str] | None = None,
) -> int:
    """Save a planned page as a draft. Nothing is called until it is approved.

    The draft starts **unconfirmed**, and :func:`approve_run` refuses an
    unconfirmed run, so a page nobody has read cannot reach a child.  Pass
    ``confirmed=True`` only where there is no screen to press Confirm on - the
    command line tools and the demo export - and it is recorded as a
    confirmation with no teacher's name against it.
    """
    confirmed_at = _now() if (confirmed or confirmed_by is not None) else None
    cursor = connection.execute(
        """
        INSERT INTO runs
            (class_id, status, page, subject, book_id, book_name, upload_id,
             language_code, passage_text, extracted_text, passage_source,
             confirmed_by, confirmed_at, call_at, transcript, demo,
             notes_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            class_id,
            RUN_DRAFT,
            page,
            subject,
            book_id,
            book_name,
            upload_id,
            language_code,
            passage_text,
            extracted_text or passage_text,
            passage_source,
            confirmed_by,
            confirmed_at,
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
        extracted_text=row["extracted_text"],
        confirmed_by=row["confirmed_by"],
        confirmed_at=row["confirmed_at"],
        upload_id=row["upload_id"],
        book_name=row["book_name"],
        transcript=row["transcript"],
        demo=bool(row["demo"]),
        campaign_id=row["campaign_id"],
        notes=json.loads(row["notes_json"] or "[]"),
        created_at=row["created_at"],
        approved_at=row["approved_at"],
    )


def get_run(
    connection: sqlite3.Connection, run_id: int, teacher_id: int | None = None
) -> Run:
    """One evening's run.  With ``teacher_id``, only if its class is hers."""
    row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise StoreError(f"there is no run {run_id}")
    run = _run_from_row(row)
    if teacher_id is not None:
        # Raises NotYourClass, which the API answers as a 404, so a run number
        # typed into the address bar tells a teacher nothing about anybody
        # else's evening.
        get_class(connection, run.class_id, teacher_id)
    return run


def list_runs(
    connection: sqlite3.Connection,
    limit: int = 20,
    teacher_id: int | None = None,
) -> list[Run]:
    """The last few evenings, newest first; hers alone when a teacher is given."""
    if teacher_id is None:
        rows = connection.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    else:
        rows = connection.execute(
            """
            SELECT runs.* FROM runs
              JOIN classes ON classes.id = runs.class_id
             WHERE classes.teacher_id = ?
             ORDER BY runs.id DESC LIMIT ?
            """,
            (teacher_id, limit),
        ).fetchall()
    return [_run_from_row(row) for row in rows]


def confirm_passage(
    connection: sqlite3.Connection,
    run_id: int,
    *,
    passage_text: str,
    teacher_id: int | None = None,
) -> Run:
    """She has read the page and pressed Confirm.  Returns the run as it now is.

    ``passage_text`` is the text as she corrected it, and it replaces whatever
    Document AI read: from here on it is what the call reads out, what the
    child is scored against and what the teacher's morning list shows.  What
    Document AI originally read stays in ``extracted_text``.

    Confirming an already-approved run is refused: its calls have gone out
    against the text that was confirmed then, and changing the passage
    afterwards would score a child against a page they were never read.
    """
    run = get_run(connection, run_id, teacher_id)
    if run.approved:
        raise StoreError(
            f"run {run_id} was approved at {run.approved_at}, so its page can "
            f"no longer be changed. Plan tonight's page again instead."
        )
    text = passage_text.strip()
    if not text:
        raise StoreError("a confirmed passage cannot be empty")
    connection.execute(
        "UPDATE runs SET passage_text = ?, confirmed_by = ?, confirmed_at = ? "
        "WHERE id = ?",
        (text, teacher_id, _now(), run_id),
    )
    connection.commit()
    return get_run(connection, run_id)


def unconfirm_passage(connection: sqlite3.Connection, run_id: int) -> None:
    """Take a confirmation back off a draft, so it has to be checked again."""
    connection.execute(
        "UPDATE runs SET confirmed_by = NULL, confirmed_at = NULL "
        "WHERE id = ? AND approved_at IS NULL",
        (run_id,),
    )
    connection.commit()


def check_run_approvable(connection: sqlite3.Connection, run_id: int) -> Run:
    """Raise unless this run may be approved. Returns the run, unchanged.

    The two refusals of :func:`approve_run` without its write, so a caller can
    check them *before* placing any call and still leave the run a draft.
    :func:`paathshaam.calls.schedule_tonight` needs that: a scheduler that
    fails must not leave behind a run marked approved that nothing will ever
    call, and which a second press is then refused for.
    """
    run = get_run(connection, run_id)
    if run.approved:
        raise StoreError(
            f"run {run_id} was already approved at {run.approved_at}; the calls "
            "for tonight have been scheduled once already"
        )
    if not run.confirmed:
        # The other rule that lives in this file, beside consent: a page a
        # teacher has not read and confirmed is never read to a child.  It is
        # checked here rather than in the API so that no code path - a route, a
        # command line tool, a background task - can get round it.
        raise PassageNotConfirmed(
            f"page {run.page} has not been confirmed yet, so tonight's calls "
            f"cannot be scheduled. Open the page, check the text against the "
            f"page image, and press Confirm."
        )
    return run


def approve_run(
    connection: sqlite3.Connection, run_id: int, *, campaign_id: str | None = None
) -> Run:
    """Mark a run approved. Returns the run as it now is.

    Approving twice is refused rather than ignored: the second press would
    place a second round of calls to the same families.
    """
    check_run_approvable(connection, run_id)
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


# ---------------------------------------------------------------------------
# The words the call practised, and whether the practice worked.
# ---------------------------------------------------------------------------

#: No later reading has covered this word yet.
PRACTICE_WAITING = "waiting"
#: A later reading of a page with this word on it marked it correct.
PRACTICE_CORRECT = "correct"
#: A later reading marked it wrong.  The only outcome an alert is built on.
PRACTICE_WRONG = "wrong"
#: A later reading would not judge it.  Never read as still wrong.
PRACTICE_UNSURE = "unsure"
PRACTICE_OUTCOMES = (
    PRACTICE_WAITING,
    PRACTICE_CORRECT,
    PRACTICE_WRONG,
    PRACTICE_UNSURE,
)

#: What filled a row in.  See the table comment in SCHEMA.
PRACTICE_SOURCE_AGENT = "agent"
PRACTICE_SOURCE_SIMULATED = "simulated"
PRACTICE_SOURCE_SYNTHETIC = "synthetic"


def save_practised_words(
    connection: sqlite3.Connection,
    reading_id: int,
    words: list[tuple[str, str]],
    *,
    source: str = PRACTICE_SOURCE_AGENT,
) -> int:
    """Store the words one call practised.  Returns how many rows were written.

    ``words`` is ``(printed word, normalised word)`` pairs, in the order the
    call practised them.  The run and the child are read off the reading, so a
    practised word can never be filed under a child who was not on that call.

    Replaces whatever was stored for this reading before, so re-scoring a call
    does not leave two copies of the same evening's practice.
    """
    row = connection.execute(
        "SELECT run_id, child_id FROM readings WHERE id = ?", (reading_id,)
    ).fetchone()
    if row is None:
        raise StoreError(f"there is no reading {reading_id}")

    connection.execute(
        "DELETE FROM practised_words WHERE reading_id = ?", (reading_id,)
    )
    written = 0
    for word, normalized in words:
        if not (normalized or "").strip():
            continue
        connection.execute(
            """
            INSERT INTO practised_words
                (reading_id, run_id, child_id, word, normalized, source,
                 outcome, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (reading_id, normalized) DO NOTHING
            """,
            (
                reading_id,
                int(row["run_id"]),
                int(row["child_id"]),
                word,
                normalized,
                source,
                PRACTICE_WAITING,
                _now(),
            ),
        )
        written += 1
    connection.commit()
    return written


def practised_rows_for_reading(
    connection: sqlite3.Connection, reading_id: int
) -> list[sqlite3.Row]:
    """The words one call practised, in the order it practised them."""
    return connection.execute(
        "SELECT * FROM practised_words WHERE reading_id = ? ORDER BY id",
        (reading_id,),
    ).fetchall()


def practised_rows_for_child(
    connection: sqlite3.Connection, child_id: int
) -> list[sqlite3.Row]:
    """Every word ever practised with one child, oldest first."""
    return connection.execute(
        "SELECT * FROM practised_words WHERE child_id = ? ORDER BY id",
        (child_id,),
    ).fetchall()


def waiting_practised_rows(
    connection: sqlite3.Connection, child_id: int, *, before_reading_id: int
) -> list[sqlite3.Row]:
    """This child's practised words that no later reading has judged yet.

    ``before_reading_id`` is the reading about to judge them, and only practice
    from an **earlier evening** is returned.  That keeps a reading from
    answering its own practice: the words practised at the end of tonight's call
    come after the page has been read, so they are about tomorrow's reading, not
    tonight's.

    "Earlier" is the run's own call time, not the order rows happen to have been
    written in, because an evening that was scored late - a retry at eight, a
    recording scored by hand the next day - is still the evening it was.  Two
    runs at the very same minute fall back to the row order.
    """
    return connection.execute(
        """
        SELECT p.* FROM practised_words p
        JOIN runs pr ON pr.id = p.run_id
        JOIN readings me ON me.id = ?
        JOIN runs mine ON mine.id = me.run_id
        WHERE p.child_id = ?
          AND p.outcome = ?
          AND p.reading_id != me.id
          AND (pr.call_at < mine.call_at
               OR (pr.call_at = mine.call_at AND p.reading_id < me.id))
        ORDER BY pr.call_at, p.id
        """,
        (before_reading_id, child_id, PRACTICE_WAITING),
    ).fetchall()


def set_practice_outcome(
    connection: sqlite3.Connection,
    practised_id: int,
    *,
    outcome: str,
    outcome_reading_id: int,
) -> None:
    """Record what a later reading made of one practised word."""
    if outcome not in PRACTICE_OUTCOMES:
        raise StoreError(
            f"{outcome!r} is not one of {', '.join(PRACTICE_OUTCOMES)}"
        )
    connection.execute(
        """
        UPDATE practised_words
        SET outcome = ?, outcome_reading_id = ?, outcome_at = ?
        WHERE id = ?
        """,
        (outcome, outcome_reading_id, _now(), practised_id),
    )
    connection.commit()


# ---------------------------------------------------------------------------
# The questions about one evening's page, and what each child made of them.
# ---------------------------------------------------------------------------

#: Where a run's questions came from.
QUESTIONS_SOURCE_MODEL = "model"
QUESTIONS_SOURCE_TEACHER = "teacher"
QUESTIONS_SOURCE_DEMO = "demo"

#: The child answered, and the answer carried what the page says.
UNDERSTOOD = "understood"
#: Part of it came through: some of what the answer turns on, not all.
PARTLY = "partly"
#: The child answered, and the answer did not carry what the page says.
NOT_UNDERSTOOD = "not"
#: The app will not judge this answer.  The same fairness valve the per-word
#: scoring has: an answer that did not reach the transcript clearly is never
#: read as a child not understanding.
UNDERSTANDING_UNSURE = "unsure"
#: The question was not asked at all - the call ran out of its seven minutes, or
#: the child had already gone.
UNDERSTANDING_SKIPPED = "skipped"

UNDERSTANDING_MARKS = (
    UNDERSTOOD,
    PARTLY,
    NOT_UNDERSTOOD,
    UNDERSTANDING_UNSURE,
    UNDERSTANDING_SKIPPED,
)

#: Which evening a question was asked on.  ``today`` is the page just read;
#: ``recall_1`` and ``recall_3`` are the same story one and three evenings on.
ASKED_TODAY = "today"
ASKED_RECALL_1 = "recall_1"
ASKED_RECALL_3 = "recall_3"
ASKED_ON = (ASKED_TODAY, ASKED_RECALL_1, ASKED_RECALL_3)

#: How a mark was arrived at.
MARK_SOURCE_TRANSCRIPT = "transcript"
MARK_SOURCE_AGENT = "agent"
MARK_SOURCE_SIMULATED = "simulated"
MARK_SOURCE_DEMO = "demo"


def recall_key(days: int) -> str:
    """``recall_1`` for a story asked about again a day later, and so on."""
    return f"recall_{int(days)}"


def save_run_questions(
    connection: sqlite3.Connection,
    run_id: int,
    questions: list[Any],
    *,
    source: str = QUESTIONS_SOURCE_MODEL,
) -> int:
    """Store one evening's questions.  Returns how many rows were written.

    ``questions`` are :class:`paathshaam.questions.PageQuestion` objects, or
    anything with the same four attributes, in the order the call asks them.

    **The run has to be confirmed.**  A question is read to a child and the
    child is marked on it, so it is held to exactly the rule the passage is held
    to by :func:`approve_run`: a page no teacher has read with her own eyes
    produces no questions.  The check lives here rather than in the API so that
    no route, script or background task can get round it.

    Replaces whatever was stored for this run before, so correcting a question
    on the confirm screen does not leave two copies of the evening's questions.
    """
    run = get_run(connection, run_id)
    if not run.confirmed:
        raise PassageNotConfirmed(
            f"page {run.page} has not been confirmed yet, so no questions may "
            f"be written from it. A question is read to a child and marked, so "
            f"it is only ever written from text a teacher has read."
        )

    connection.execute("DELETE FROM run_questions WHERE run_id = ?", (run_id,))
    written = 0
    for position, question in enumerate(questions):
        text = str(getattr(question, "question", "") or "").strip()
        answer = str(getattr(question, "expected_answer", "") or "").strip()
        if not text or not answer:
            continue
        connection.execute(
            """
            INSERT INTO run_questions
                (run_id, position, kind, question, expected_answer,
                 key_points_json, source, edited, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                position,
                str(getattr(question, "kind", "") or "what_happened"),
                text,
                answer,
                json.dumps(
                    list(getattr(question, "key_points", []) or []),
                    ensure_ascii=False,
                ),
                source,
                1 if getattr(question, "edited", False) else 0,
                _now(),
            ),
        )
        written += 1
    connection.commit()
    return written


def question_rows(connection: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """One evening's questions, in the order the call asks them."""
    return connection.execute(
        "SELECT * FROM run_questions WHERE run_id = ? ORDER BY position",
        (run_id,),
    ).fetchall()


def question_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """One question as the teacher's screen sees it."""
    return {
        "id": int(row["id"]),
        "run_id": int(row["run_id"]),
        "position": int(row["position"]),
        "kind": row["kind"],
        "question": row["question"],
        "expected_answer": row["expected_answer"],
        "key_points": json.loads(row["key_points_json"] or "[]"),
        "source": row["source"],
        "edited": bool(row["edited"]),
    }


def save_question_result(
    connection: sqlite3.Connection,
    *,
    reading_id: int,
    question_id: int,
    mark: str,
    reason: str = "",
    asked_on: str = ASKED_TODAY,
    source: str = MARK_SOURCE_TRANSCRIPT,
) -> int:
    """Record what one child made of one question.  Returns the row's id.

    The run and the child are read off the reading, and the story's run off the
    question, so a mark can never be filed under a child who was not on that
    call or against a story that was never read.

    Nothing the child said is written: ``reason`` is one line in English about
    the mark, and it is the caller's job - :mod:`paathshaam.comprehension` - to
    keep the child's own words out of it.
    """
    if mark not in UNDERSTANDING_MARKS:
        raise StoreError(
            f"{mark!r} is not one of {', '.join(UNDERSTANDING_MARKS)}"
        )
    if asked_on not in ASKED_ON and not asked_on.startswith("recall_"):
        raise StoreError(f"{asked_on!r} is not an evening a question is asked on")

    reading = connection.execute(
        "SELECT run_id, child_id FROM readings WHERE id = ?", (reading_id,)
    ).fetchone()
    if reading is None:
        raise StoreError(f"there is no reading {reading_id}")
    question = connection.execute(
        "SELECT run_id FROM run_questions WHERE id = ?", (question_id,)
    ).fetchone()
    if question is None:
        raise StoreError(f"there is no question {question_id}")

    cursor = connection.execute(
        """
        INSERT INTO question_results
            (reading_id, run_id, child_id, question_id, story_run_id,
             asked_on, mark, reason, source, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (reading_id, question_id) DO UPDATE SET
            mark = excluded.mark,
            reason = excluded.reason,
            asked_on = excluded.asked_on,
            source = excluded.source,
            created_at = excluded.created_at
        RETURNING id
        """,
        (
            reading_id,
            int(reading["run_id"]),
            int(reading["child_id"]),
            question_id,
            int(question["run_id"]),
            asked_on,
            mark,
            reason,
            source,
            _now(),
        ),
    )
    row_id = int(cursor.fetchone()[0])
    connection.commit()
    return row_id


def question_results_for_reading(
    connection: sqlite3.Connection, reading_id: int
) -> list[sqlite3.Row]:
    """What one call made of every question it asked, in the order it asked them."""
    return connection.execute(
        """
        SELECT qr.*, q.question, q.expected_answer, q.kind, q.position,
               r.page AS story_page
        FROM question_results qr
          JOIN run_questions q ON q.id = qr.question_id
          JOIN runs r ON r.id = qr.story_run_id
        WHERE qr.reading_id = ?
        ORDER BY qr.asked_on != 'today', q.position, qr.id
        """,
        (reading_id,),
    ).fetchall()


def question_results_for_child(
    connection: sqlite3.Connection, child_id: int
) -> list[sqlite3.Row]:
    """Every question ever asked of one child, oldest evening first.

    Ordered by the *call's* own time rather than by row order, so an evening
    scored late is still the evening it was - the same rule
    :func:`waiting_practised_rows` follows.
    """
    return connection.execute(
        """
        SELECT qr.*, q.question, q.expected_answer, q.kind, q.position,
               mine.call_at AS asked_at, story.page AS story_page,
               story.call_at AS story_call_at
        FROM question_results qr
          JOIN run_questions q ON q.id = qr.question_id
          JOIN runs mine ON mine.id = qr.run_id
          JOIN runs story ON story.id = qr.story_run_id
        WHERE qr.child_id = ?
        ORDER BY mine.call_at, q.position, qr.id
        """,
        (child_id,),
    ).fetchall()


def questions_already_asked(
    connection: sqlite3.Connection, child_id: int, story_run_id: int
) -> set[str]:
    """Which evenings this child has already been asked about one story.

    So a recall question is never asked twice: ``{"today", "recall_1"}`` means
    the story was asked about on the night it was read and again the next
    evening, and only the three-day recall is still to come.
    """
    rows = connection.execute(
        """
        SELECT DISTINCT asked_on FROM question_results
        WHERE child_id = ? AND story_run_id = ?
        """,
        (child_id, story_run_id),
    ).fetchall()
    return {str(row["asked_on"]) for row in rows}


def stories_read_by(
    connection: sqlite3.Connection,
    child_id: int,
    *,
    before_run_id: int,
) -> list[sqlite3.Row]:
    """The pages this child has actually read on an earlier evening, with questions.

    Only a reading that was **scored** counts: a child who was not reached never
    heard the story, so there is nothing of theirs to recall.  Only runs that
    have questions of their own are returned, because a recall question has to
    come from somewhere.  Newest evening first.
    """
    return connection.execute(
        """
        SELECT DISTINCT r.id AS run_id, r.page, r.call_at, r.language_code
        FROM runs r
          JOIN readings rd ON rd.run_id = r.id
          JOIN run_questions q ON q.run_id = r.id
          JOIN runs mine ON mine.id = ?
        WHERE rd.child_id = ?
          AND rd.status = ?
          AND r.id != mine.id
          AND r.call_at < mine.call_at
        ORDER BY r.call_at DESC
        """,
        (before_run_id, child_id, READING_SCORED),
    ).fetchall()


# ---------------------------------------------------------------------------
# The photographed register, between Document AI reading it and the teacher
# saving it.
# ---------------------------------------------------------------------------

#: A register page read but not yet checked and saved.
REGISTER_DRAFT = "draft"
#: She pressed Save and the rows became children.
REGISTER_SAVED = "saved"
#: She threw the reading away without saving any of it.
REGISTER_DISCARDED = "discarded"


def register_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """One draft row as the teacher's screen sees it: never the full number."""
    return {
        "row_index": row["row_index"],
        "roll_number": row["roll_number"],
        "child_name": row["child_name"],
        "parent_name": row["parent_name"],
        "parent_phone_masked": mask_phone(
            row["parent_phone"] or row["phone_as_read"]
        ),
        "phone_as_read": row["phone_as_read"],
        "name_confidence": row["name_confidence"],
        "phone_confidence": row["phone_confidence"],
        "problems": json.loads(row["problems_json"] or "[]"),
        "ready": not json.loads(row["problems_json"] or "[]"),
        "edited": bool(row["edited"]),
        "child_id": row["child_id"],
    }


def add_register_upload(
    connection: sqlite3.Connection,
    *,
    class_id: int,
    filename: str,
    rows: list[Any],
    notes: list[str] | None = None,
) -> int:
    """Save a freshly read register page as a **draft**, and return its id.

    ``rows`` are :class:`paathshaam.register.RegisterRow` objects.  Nothing here
    reaches ``children``: :func:`save_register_upload` is the only thing that
    does, and it is the only thing the teacher's Save button calls.
    """
    cursor = connection.execute(
        """
        INSERT INTO register_uploads
            (class_id, status, filename, notes_json, created_at)
        VALUES (?, ?, ?, ?, ?)
        RETURNING id
        """,
        (class_id, REGISTER_DRAFT, filename, json.dumps(notes or []), _now()),
    )
    upload_id = int(cursor.fetchone()[0])
    connection.executemany(
        """
        INSERT INTO register_rows
            (upload_id, row_index, roll_number, child_name, parent_name,
             parent_phone, phone_as_read, name_confidence, phone_confidence,
             problems_json, edited)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
        """,
        [
            (
                upload_id,
                row.row_index,
                row.roll_number,
                row.child_name,
                row.parent_name,
                row.parent_phone,
                row.phone_as_read,
                row.name_confidence,
                row.phone_confidence,
                json.dumps(row.problems, ensure_ascii=False),
            )
            for row in rows
        ],
    )
    connection.commit()
    return upload_id


def get_register_upload(connection: sqlite3.Connection, upload_id: int) -> sqlite3.Row:
    """One register upload, or a refusal naming the id that is not there."""
    row = connection.execute(
        "SELECT * FROM register_uploads WHERE id = ?", (upload_id,)
    ).fetchone()
    if row is None:
        raise StoreError(f"there is no register upload {upload_id}")
    return row


def latest_register_upload(
    connection: sqlite3.Connection, class_id: int
) -> sqlite3.Row | None:
    """The newest draft for this class, so a reload finds her work again."""
    return connection.execute(
        """
        SELECT * FROM register_uploads
        WHERE class_id = ? AND status = ?
        ORDER BY id DESC LIMIT 1
        """,
        (class_id, REGISTER_DRAFT),
    ).fetchone()


def register_rows(connection: sqlite3.Connection, upload_id: int) -> list[sqlite3.Row]:
    """Every row of a read register page, in the order it is printed."""
    return connection.execute(
        "SELECT * FROM register_rows WHERE upload_id = ? ORDER BY row_index",
        (upload_id,),
    ).fetchall()


def register_upload_detail(
    connection: sqlite3.Connection, upload_id: int
) -> dict[str, Any]:
    """One register upload and its rows, as the screen shows them."""
    upload = get_register_upload(connection, upload_id)
    rows = [register_row_to_dict(r) for r in register_rows(connection, upload_id)]
    return {
        "upload_id": upload["id"],
        "class_id": upload["class_id"],
        "status": upload["status"],
        "created_at": upload["created_at"],
        "saved_at": upload["saved_at"],
        "notes": json.loads(upload["notes_json"] or "[]"),
        "rows": rows,
        "counts": {
            "rows": len(rows),
            "ready": sum(1 for r in rows if r["ready"]),
            "needs_fixing": sum(1 for r in rows if not r["ready"]),
        },
        # The photo is never kept: it is deleted as soon as Extract has read it.
        "photo_kept": False,
    }


def find_register_row(
    connection: sqlite3.Connection,
    upload_id: int,
    *,
    roll_number: int | None = None,
    row_index: int | None = None,
) -> sqlite3.Row:
    """The one row she means, by roll number or by position on the page.

    A roll number printed on two rows is a refusal rather than a guess: she is
    about to change a child's phone number, and the wrong row would send an
    evening call to the wrong family.
    """
    if row_index is not None:
        row = connection.execute(
            "SELECT * FROM register_rows WHERE upload_id = ? AND row_index = ?",
            (upload_id, row_index),
        ).fetchone()
        if row is None:
            raise StoreError(f"this register page has no row {row_index + 1}")
        return row

    if roll_number is None:
        raise StoreError("say which row: a roll number or a row number")

    matches = connection.execute(
        "SELECT * FROM register_rows WHERE upload_id = ? AND roll_number = ?",
        (upload_id, roll_number),
    ).fetchall()
    if not matches:
        raise StoreError(f"no row on this register page has roll number {roll_number}")
    if len(matches) > 1:
        raise StoreError(
            f"roll number {roll_number} is on {len(matches)} rows of this page, "
            f"so I cannot tell which one you mean"
        )
    return matches[0]


def update_register_row(
    connection: sqlite3.Connection,
    upload_id: int,
    row_index: int,
    changes: dict[str, Any],
    problems: list[str],
) -> sqlite3.Row:
    """Write one corrected row back into the draft, and return it.

    ``problems`` comes from :func:`paathshaam.register.check_row`, so a row the
    teacher has fixed stops being marked and a fix that does not help stays
    marked.
    """
    upload = get_register_upload(connection, upload_id)
    if upload["status"] != REGISTER_DRAFT:
        raise StoreError(
            f"register upload {upload_id} is {upload['status']}, not a draft, "
            f"so its rows cannot be changed"
        )
    if not changes:
        raise StoreError("nothing was asked to be changed on this row")
    allowed = {
        "roll_number",
        "child_name",
        "parent_name",
        "parent_phone",
        "phone_as_read",
        "name_confidence",
        "phone_confidence",
    }
    unknown = set(changes) - allowed
    if unknown:
        raise StoreError(f"a register row has no field {sorted(unknown)[0]!r}")

    assignments = ", ".join(f"{name} = ?" for name in changes)
    connection.execute(
        f"""
        UPDATE register_rows
        SET {assignments}, problems_json = ?, edited = 1
        WHERE upload_id = ? AND row_index = ?
        """,
        (
            *changes.values(),
            json.dumps(problems, ensure_ascii=False),
            upload_id,
            row_index,
        ),
    )
    connection.commit()
    return find_register_row(connection, upload_id, row_index=row_index)


def discard_register_upload(connection: sqlite3.Connection, upload_id: int) -> None:
    """She threw the reading away. The rows go with it."""
    upload = get_register_upload(connection, upload_id)
    if upload["status"] == REGISTER_SAVED:
        raise StoreError(
            f"register upload {upload_id} has already been saved, so it cannot "
            f"be thrown away: take the children off the class list instead"
        )
    connection.execute("DELETE FROM register_rows WHERE upload_id = ?", (upload_id,))
    connection.execute(
        "UPDATE register_uploads SET status = ? WHERE id = ?",
        (REGISTER_DISCARDED, upload_id),
    )
    connection.commit()


def save_register_upload(
    connection: sqlite3.Connection,
    upload_id: int,
    *,
    skip_unfixed: bool = False,
) -> dict[str, Any]:
    """Turn the checked rows into children, **with no consent**.

    Every child added here starts with ``consent = 0``, so not one of them can
    be dialled until their own parent says yes on a consent call.  That is not a
    convention kept by hand: :func:`children_to_call` filters on the flag, and
    the flag is only ever set by :func:`record_consent_answer` from a parent's
    own answer on a call.

    A row that still has a problem is refused rather than saved, unless
    ``skip_unfixed`` says to save the good rows and leave the rest in the draft.
    """
    upload = get_register_upload(connection, upload_id)
    if upload["status"] != REGISTER_DRAFT:
        raise StoreError(f"register upload {upload_id} is already {upload['status']}")
    school_class = get_class(connection, upload["class_id"])
    rows = register_rows(connection, upload_id)

    unfixed = [r for r in rows if json.loads(r["problems_json"] or "[]")]
    if unfixed and not skip_unfixed:
        raise StoreError(
            f"{len(unfixed)} row{'' if len(unfixed) == 1 else 's'} still "
            f"need fixing before this register page can be saved"
        )

    added: list[dict[str, Any]] = []
    for row in rows:
        if json.loads(row["problems_json"] or "[]"):
            continue
        child_id = add_child(
            connection,
            class_id=school_class.id,
            name=row["child_name"],
            parent_phone=row["parent_phone"],
            language_code=school_class.language_code,
            consent=False,
            consent_note="added from the class register photo; not yet asked",
        )
        connection.execute(
            "UPDATE register_rows SET child_id = ? WHERE id = ?",
            (child_id, row["id"]),
        )
        added.append(
            {
                "child_id": child_id,
                "name": row["child_name"],
                "roll_number": row["roll_number"],
                "parent_phone_masked": mask_phone(row["parent_phone"]),
            }
        )

    # The draft is only finished when nothing is left in it to fix.
    if not unfixed:
        connection.execute(
            "UPDATE register_uploads SET status = ?, saved_at = ? WHERE id = ?",
            (REGISTER_SAVED, _now(), upload_id),
        )
    connection.commit()
    return {
        "saved": added,
        "left_to_fix": [register_row_to_dict(r) for r in unfixed],
        "consent": (
            "every child was added with no consent, so none of them can be "
            "called until their parent says yes on a consent call"
        ),
    }


# ---------------------------------------------------------------------------
# The teacher's own bookshelf: the textbooks she uploaded.
#
# Unlike a register photo, an uploaded textbook *is* kept.  It is a printed
# schoolbook page: it holds no child's name, no parent's number and nothing
# anybody said.  It has to stay because the confirm screen shows her the page
# beside the text it read, and because tomorrow's page is in the same book.
# ---------------------------------------------------------------------------

#: A whole textbook PDF.
UPLOAD_PDF = "pdf"
#: A photograph of one page, for a book she has no PDF of.
UPLOAD_PAGE_PHOTO = "page_photo"
UPLOAD_KINDS = (UPLOAD_PDF, UPLOAD_PAGE_PHOTO)


@dataclass(frozen=True)
class TextbookUpload:
    """One book on one class's shelf."""

    id: int
    class_id: int
    teacher_id: int
    kind: str
    book_name: str
    subject: str = ""
    language_code: str = "hi-IN"
    filename: str = ""
    stored_path: str = ""
    media_type: str = "application/pdf"
    page_count: int | None = None
    first_printed_page: int = 1
    created_at: str = ""

    @property
    def is_page_photo(self) -> bool:
        """A photograph of a single page has one page and no page numbering."""
        return self.kind == UPLOAD_PAGE_PHOTO

    @property
    def last_printed_page(self) -> int | None:
        """The highest page number printed in this PDF, if we know its length."""
        if self.page_count is None:
            return None
        return self.page_count + self.first_printed_page - 1

    def pdf_page_for(self, printed_page: int) -> int:
        """The PDF's own page number for the number printed on the paper.

        The same conversion :class:`paathshaam.textbooks.TextBook` does for a
        book on the shelf, so a page the teacher asks for means the same thing
        whichever shelf the book came from.
        """
        if self.is_page_photo:
            return 1
        if printed_page < 1:
            raise PageNotInBook(f"page {printed_page} is not a page number")
        pdf_page = printed_page - self.first_printed_page + 1
        if pdf_page < 1:
            raise PageNotInBook(
                f"{self.book_name}: page {printed_page} is before this PDF, "
                f"which starts at printed page {self.first_printed_page}"
            )
        if self.page_count is not None and pdf_page > self.page_count:
            raise PageNotInBook(
                f"{self.book_name}: page {printed_page} is not in this PDF, "
                f"which runs from page {self.first_printed_page} to page "
                f"{self.last_printed_page}"
            )
        return pdf_page

    def to_dict(self) -> dict[str, Any]:
        """The book as the page shows it.

        ``stored_path`` is left out on purpose: where the file sits on the
        server is nothing a browser needs, and the page itself is served by id
        through a route that checks the session.
        """
        return {
            "id": self.id,
            "class_id": self.class_id,
            "kind": self.kind,
            "is_page_photo": self.is_page_photo,
            "book_name": self.book_name,
            "subject": self.subject,
            "language_code": self.language_code,
            "filename": self.filename,
            "page_count": self.page_count,
            "first_printed_page": self.first_printed_page,
            "last_printed_page": self.last_printed_page,
            "created_at": self.created_at,
        }


class PageNotInBook(StoreError):
    """The page number the teacher asked for is not in this book."""


def _upload_from_row(row: sqlite3.Row) -> TextbookUpload:
    return TextbookUpload(
        id=row["id"],
        class_id=row["class_id"],
        teacher_id=row["teacher_id"],
        kind=row["kind"],
        book_name=row["book_name"],
        subject=row["subject"],
        language_code=row["language_code"],
        filename=row["filename"],
        stored_path=row["stored_path"],
        media_type=row["media_type"],
        page_count=row["page_count"],
        first_printed_page=row["first_printed_page"],
        created_at=row["created_at"],
    )


def add_textbook_upload(
    connection: sqlite3.Connection,
    *,
    class_id: int,
    teacher_id: int,
    kind: str,
    book_name: str,
    stored_path: str,
    filename: str = "",
    subject: str = "",
    language_code: str = "hi-IN",
    media_type: str = "application/pdf",
    page_count: int | None = None,
    first_printed_page: int = 1,
) -> int:
    """Put one uploaded book on a class's shelf.  Returns its id."""
    if kind not in UPLOAD_KINDS:
        raise StoreError(f"a textbook upload is {' or '.join(UPLOAD_KINDS)}, not {kind!r}")
    cursor = connection.execute(
        """
        INSERT INTO textbook_uploads
            (class_id, teacher_id, kind, book_name, subject, language_code,
             filename, stored_path, media_type, page_count,
             first_printed_page, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        RETURNING id
        """,
        (
            class_id,
            teacher_id,
            kind,
            book_name,
            subject,
            language_code,
            filename,
            stored_path,
            media_type,
            page_count,
            first_printed_page,
            _now(),
        ),
    )
    upload_id = int(cursor.fetchone()[0])
    connection.commit()
    return upload_id


def list_textbook_uploads(
    connection: sqlite3.Connection, class_id: int
) -> list[TextbookUpload]:
    """One class's shelf, newest first."""
    rows = connection.execute(
        "SELECT * FROM textbook_uploads WHERE class_id = ? ORDER BY id DESC",
        (class_id,),
    ).fetchall()
    return [_upload_from_row(row) for row in rows]


def get_textbook_upload(
    connection: sqlite3.Connection,
    upload_id: int,
    teacher_id: int | None = None,
) -> TextbookUpload:
    """One uploaded book.  With ``teacher_id``, only if it is hers."""
    row = connection.execute(
        "SELECT * FROM textbook_uploads WHERE id = ?", (upload_id,)
    ).fetchone()
    if row is None:
        raise StoreError(f"there is no uploaded book {upload_id}")
    upload = _upload_from_row(row)
    if teacher_id is not None and upload.teacher_id != teacher_id:
        raise NotYourClass(f"there is no uploaded book {upload_id} on your shelf")
    return upload


def delete_textbook_upload(connection: sqlite3.Connection, upload_id: int) -> str:
    """Forget an uploaded book and return the file's path, for the caller to unlink.

    The row goes first so a file that cannot be deleted leaves nothing pointing
    at it.  Any run that was planned from this book keeps its confirmed text -
    that is what the children read - and simply loses the page image.
    """
    row = connection.execute(
        "SELECT stored_path FROM textbook_uploads WHERE id = ?", (upload_id,)
    ).fetchone()
    if row is None:
        raise StoreError(f"there is no uploaded book {upload_id}")
    path = str(row["stored_path"] or "")
    connection.execute("DELETE FROM textbook_uploads WHERE id = ?", (upload_id,))
    connection.commit()
    return path

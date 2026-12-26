"""Reading one page of the class register from a photo, with the Extract API.

The teacher photographs the register page she already keeps by hand.  Document
AI's **Extract** reads each row into four fields - roll number, child's name,
parent's name, parent's phone number - and the teacher checks them on her own
screen before a single row is saved.

Verified against the Extract docs (read 26 Dec 2026):

* https://docs.sarvam.ai/doc-ai/extract/overview
* https://docs.sarvam.ai/doc-ai/extract/configuration
* https://docs.sarvam.ai/doc-ai/extract/response-format
* https://docs.sarvam.ai/api-reference/doc-ai/job/extract

What the docs say, and what this module therefore does:

* Extract is a **job**, not a synchronous call: ``POST /doc-ai/v1/job/extract``
  (SDK ``client.doc_ai.extract``) returns a ``job_id``, ``get_status`` is polled
  until ``completed``, ``partially_completed``, ``failed`` or ``rejected``, and
  only then may ``get_results`` be fetched.  Parse works the same way, so the
  polling is :func:`paathshaam.doc_ai.wait_for_job`, shared between them.
* The fields are asked for with **``schema``**, a JSON Schema passed as a
  **JSON string, not a dict** - the docs say so in as many words.  A request
  carries exactly one of ``schema`` and ``config_id``; sending both is a 400.
* **JPEG and PNG are accepted**, not only PDF: the formats table lists PDF,
  JPEG, PNG, TIFF, ``.docx`` and ZIP, at up to 100 MiB and 500 pages a request.
  So a photo straight off the teacher's phone can be posted as it is.
* ``mode`` is ``basic`` or ``advanced``.  The docs put "Indic-script docs" and
  "forms" squarely in ``basic``, and ``advanced``'s extra pass exists to resolve
  cross-page context, which a single register page has none of.  So Paathshaam
  uses ``basic``: it is the mode the docs recommend for this document, and it
  is also the cheaper one.
* ``auto_orient`` defaults to **true**, which is left alone: a photo of a
  register is often held sideways.
* ``language`` defaults to ``indic``, but the docs advise always passing the
  document's language, so the class's own language code is sent.
* ``instructions`` are capped at **8,000 characters** and are combined with the
  schema.  :data:`INSTRUCTIONS` is well inside that.
* The results carry ``result`` **and ``annotations``**, where every value in
  ``result`` has a matching ``{confidence, sources}`` object - a real
  **per-field confidence from 0 to 1**.  Extract has what Saaras does not, and
  this module uses it: a name that came back under
  ``register_min_confidence`` is marked *unclear* for the teacher to check,
  never silently accepted.
* A field that is not on the document comes back ``null`` with ``confidence``
  of 0 and no ``sources``, which is reported as "not on the photo" rather than
  guessed at.

**The photo is never kept.**  :func:`read_register_photo` is handed a path, and
the caller deletes the file the moment it returns; ``api.upload_register``
writes the upload to a temporary file and unlinks it in a ``finally`` block, so
it goes even when Extract fails.  Nothing in the database holds the image, and
no row here holds a bounding box back to it.

The API key is never logged and never appears in an exception message.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .config import ScoringConfig
from .doc_ai import USABLE_STATES, wait_for_job
from .sarvam_client import SarvamCallFailed, build_client, describe_api_error

#: The four things a class register row holds, as a JSON Schema.  Sent as a
#: JSON string in ``schema``; ``description`` on every field is what the docs
#: call the main way to steer the model.
REGISTER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "rows": {
            "type": "array",
            "description": (
                "One entry per pupil row in the register, top to bottom, "
                "skipping the header row and any blank rows."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "roll_number": {
                        "type": "integer",
                        "description": (
                            "The roll or serial number printed at the start of "
                            "the row. 0 if the row has none."
                        ),
                    },
                    "child_name": {
                        "type": "string",
                        "description": (
                            "The pupil's name exactly as written, in the "
                            "register's own script. Empty string if unreadable."
                        ),
                    },
                    "parent_name": {
                        "type": "string",
                        "description": (
                            "The parent's or guardian's name as written. Empty "
                            "string if the row has none."
                        ),
                    },
                    "parent_phone": {
                        "type": "string",
                        "description": (
                            "The parent's mobile number as digits only, with no "
                            "spaces, dashes or country code. An Indian mobile "
                            "number is 10 digits. Empty string if unreadable."
                        ),
                    },
                },
            },
        }
    },
}

#: Plain-language rules sent alongside the schema (``instructions``, 8,000 char
#: limit).  They say what a register page looks like and, above all, that a
#: half-read number must come back short rather than padded out to ten digits.
INSTRUCTIONS = """\
This is one page of an Indian government-school class register, photographed by \
the teacher. Each pupil is one row, usually in a ruled table, with the roll \
number first.

Read the rows top to bottom. Skip the header row, the column titles, any totals \
row and any blank rows.

Names may be in Devanagari or in Latin letters. Keep the script they are written \
in and do not translate or transliterate them.

Phone numbers: return digits only, with no spaces, dashes, brackets, "+91" or \
leading zero. An Indian mobile number is exactly ten digits. If you cannot read \
every digit, return only the digits you can actually read - never guess a digit \
and never pad the number out to ten. A number that comes back short is correct \
behaviour: the teacher will be asked to read it out.

If a cell is empty or you cannot read it at all, return an empty string for a \
text field and 0 for the roll number. Do not invent a value.\
"""

#: Image and document types the Extract formats table accepts, with the media
#: type each is posted as.  (The docs name the formats but spell out only
#: ``application/pdf`` in example code, so the rest are the standard types.)
ACCEPTED_SUFFIXES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}

#: Extract's own per-file size cap: 100 MiB.  A phone photo is a few MB, so
#: this is only here to refuse something that is not a photo at all.
MAX_FILE_BYTES = 100 * 1024 * 1024

#: An Indian mobile number is ten digits and starts 6, 7, 8 or 9 (TRAI's mobile
#: series).  Voice Agents has to be able to dial it.
MOBILE_RE = re.compile(r"^[6-9]\d{9}$")

#: A name has to contain at least one letter.  "---" and "12" are not names.
_HAS_LETTER_RE = re.compile(r"[^\W\d_]", re.UNICODE)

#: The fields a teacher can correct by speaking, and how each is described back
#: to her.
FIXABLE_FIELDS: dict[str, str] = {
    "child_name": "the child's name",
    "parent_name": "the parent's name",
    "parent_phone": "the parent's number",
    "roll_number": "the roll number",
}


class RegisterError(RuntimeError):
    """The register photo could not be used."""


def normalise_phone(raw: str) -> tuple[str, list[str]]:
    """Fold a written number to ``+91XXXXXXXXXX``, and say what is wrong with it.

    Returns the number in the ``+91`` form the store and Voice Agents use, or
    an empty string when there is nothing usable, together with a list of
    problems in the teacher's own words.  Runs with no key and no network.
    """
    digits = "".join(ch for ch in (raw or "") if ch.isdigit())
    if not digits:
        return "", ["no number on this row"]

    # "+91 98765 43210", "09876543210" and "9876543210" are one number.
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]

    problems: list[str] = []
    if len(digits) != 10:
        problems.append(
            f"the number has {len(digits)} digit{'' if len(digits) == 1 else 's'}, "
            f"not 10"
        )
        return "", problems
    if not MOBILE_RE.match(digits):
        problems.append(
            f"{digits} does not look like a mobile number (one starts 6, 7, 8 or 9)"
        )
        return "", problems
    return f"+91{digits}", problems


def _name_problems(name: str, confidence: float | None, minimum: float) -> list[str]:
    """What is wrong with a name as it came off the photo."""
    text = (name or "").strip()
    if not text:
        return ["the name did not come off the photo"]
    if not _HAS_LETTER_RE.search(text):
        return [f'"{text}" has no letters in it']
    if len(text) < 2:
        return [f'"{text}" is a single letter']
    if confidence is not None and confidence < minimum:
        return [f'"{text}" came out unclear ({int(round(confidence * 100))}% sure)']
    return []


@dataclass
class RegisterRow:
    """One row of the register, as read and as checked.

    ``problems`` is empty when the row is ready to save.  Anything in it is
    phrased for the teacher to read and act on, not for a log.
    """

    row_index: int
    roll_number: int | None = None
    child_name: str = ""
    parent_name: str = ""
    #: The number in ``+91XXXXXXXXXX`` form, or empty when it is not usable.
    parent_phone: str = ""
    #: Exactly what Extract read, kept so the teacher can see what to correct.
    phone_as_read: str = ""
    name_confidence: float | None = None
    phone_confidence: float | None = None
    problems: list[str] = field(default_factory=list)
    #: True once the teacher has changed something on this row.
    edited: bool = False

    @property
    def ready(self) -> bool:
        """Whether this row can be saved as a child."""
        return not self.problems

    def to_dict(self) -> dict[str, Any]:
        return {
            "row_index": self.row_index,
            "roll_number": self.roll_number,
            "child_name": self.child_name,
            "parent_name": self.parent_name,
            # Her own register already has every number; the screen shows only
            # the last four digits, as every other screen does.
            "parent_phone_masked": mask(self.parent_phone or self.phone_as_read),
            "phone_as_read": self.phone_as_read,
            "name_confidence": self.name_confidence,
            "phone_confidence": self.phone_confidence,
            "problems": list(self.problems),
            "ready": self.ready,
            "edited": self.edited,
        }


def mask(phone: str) -> str:
    """The last four digits only, the way every other screen shows a number."""
    from .store import mask_phone

    return mask_phone(phone)


def check_row(row: RegisterRow, config: ScoringConfig) -> RegisterRow:
    """Fill in ``parent_phone`` and ``problems`` from what was read.

    This is the whole "mark the rows she has to fix" rule and it runs with no
    key: a number that is not ten digits, and a name that came out unclear or
    not at all, are both problems she sees before anything is saved.
    """
    phone, phone_problems = normalise_phone(row.phone_as_read)
    row.parent_phone = phone
    problems = list(phone_problems)
    problems += _name_problems(
        row.child_name, row.name_confidence, config.register_min_confidence
    )
    if (
        phone
        and row.phone_confidence is not None
        and row.phone_confidence < config.register_min_confidence
    ):
        problems.append(
            f"the number came out unclear "
            f"({int(round(row.phone_confidence * 100))}% sure) - read it back"
        )
    row.problems = problems
    return row


# ---------------------------------------------------------------------------
# Reading the Extract results.  No network, no key: all of this is unit tested
# against the shapes in the response-format docs.
# ---------------------------------------------------------------------------


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field off either an SDK model or a plain dict."""
    if isinstance(obj, dict):
        value = obj.get(name, default)
    else:
        value = getattr(obj, name, default)
    return default if value is None else value


def _confidence_of(annotation: Any) -> float | None:
    """The ``confidence`` out of one annotation object, if it has one."""
    if annotation is None:
        return None
    value = _field(annotation, "confidence")
    try:
        return None if value is None else float(value)
    except (TypeError, ValueError):
        return None


def _row_annotations(annotations: Any, index: int) -> dict[str, Any]:
    """The annotations for row ``index``, whatever shape they arrive in.

    The response-format docs show ``annotations`` mirroring ``result`` for a
    flat schema and say it has "the same shape as ``result``", but they do not
    show the array case.  Both plausible mirrors are therefore accepted - a
    list under ``rows``, or an object keyed by index - and a shape we do not
    recognise simply leaves the confidences as ``None``, which costs the
    teacher a confidence figure and nothing else.
    """
    rows = _field(annotations, "rows")
    if isinstance(rows, list):
        if 0 <= index < len(rows):
            item = rows[index]
            return item if isinstance(item, dict) else {}
        return {}
    if isinstance(rows, dict):
        item = rows.get(str(index), rows.get(index))
        return item if isinstance(item, dict) else {}
    return {}


def rows_from_results(
    results: Any, config: ScoringConfig
) -> tuple[list[RegisterRow], list[str]]:
    """Turn a finished Extract job's results into checked rows.

    Returns the rows and any notes about the job as a whole (a page Extract
    could not finish, a row it returned empty).
    """
    notes: list[str] = []

    usage = _field(results, "usage", {}) or {}
    failed = int(_field(usage, "pages_failed", 0) or 0)
    if failed:
        notes.append(
            f"Document AI could not read {failed} of "
            f"{int(_field(usage, 'pages_total', 0) or 0)} pages of the photo."
        )

    result = _field(results, "result", {}) or {}
    annotations = _field(results, "annotations", {}) or {}
    raw_rows = _field(result, "rows", []) or []
    if not isinstance(raw_rows, list):
        raise SarvamCallFailed(
            f"Document AI returned rows as a {type(raw_rows).__name__}, not a list"
        )

    rows: list[RegisterRow] = []
    for index, raw in enumerate(raw_rows):
        note = _row_annotations(annotations, index)
        roll_raw = _field(raw, "roll_number")
        try:
            roll = int(roll_raw) if roll_raw not in (None, "", 0) else None
        except (TypeError, ValueError):
            roll = None

        row = RegisterRow(
            row_index=index,
            roll_number=roll,
            child_name=str(_field(raw, "child_name", "") or "").strip(),
            parent_name=str(_field(raw, "parent_name", "") or "").strip(),
            phone_as_read=str(_field(raw, "parent_phone", "") or "").strip(),
            name_confidence=_confidence_of(note.get("child_name")),
            phone_confidence=_confidence_of(note.get("parent_phone")),
        )
        if not row.child_name and not row.phone_as_read:
            # An entirely empty row is a blank line on the page, not a pupil.
            notes.append(f"row {index + 1} on the photo came back empty and was left out")
            continue
        rows.append(check_row(row, config))

    # Renumber so row_index is dense after blank rows are dropped: the teacher
    # corrects rows by roll number, but the store keys them by index.
    for position, row in enumerate(rows):
        row.row_index = position

    if not rows:
        raise SarvamCallFailed(
            "Document AI read the photo but found no pupil rows on it. Check "
            "that the register page is in frame and the light is even, and try "
            "again."
        )
    return rows, notes


# ---------------------------------------------------------------------------
# The Extract call itself.
# ---------------------------------------------------------------------------


def media_type_for(path: Path) -> str:
    """The media type to post this file as, or a refusal naming the formats."""
    suffix = path.suffix.lower()
    if suffix not in ACCEPTED_SUFFIXES:
        raise RegisterError(
            f"{path.name} is not a kind of file Document AI reads. Extract "
            f"takes PDF, JPEG, PNG and TIFF; a photo straight off a phone is "
            f"usually .jpg."
        )
    return ACCEPTED_SUFFIXES[suffix]


def read_register_photo(
    photo_path: Path | str,
    language_code: str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    sleep: Any | None = None,
) -> tuple[list[RegisterRow], list[str]]:
    """Have Extract read one register photo into checked rows.

    The caller owns the file and **must delete it as soon as this returns**:
    nothing here keeps the image, and the only thing that leaves is the four
    fields per row.

    Raises :class:`RegisterError` for a file that cannot be sent and
    :class:`~paathshaam.sarvam_client.SarvamCallFailed` for anything Document
    AI refuses.  Neither message ever contains the API key.
    """
    import time as _time

    path = Path(photo_path)
    if not path.exists():
        raise RegisterError(f"no register photo at {path}")
    size = path.stat().st_size
    if size == 0:
        raise RegisterError(f"{path.name} is empty")
    if size > MAX_FILE_BYTES:
        raise RegisterError(
            f"{path.name} is {size / 1024 / 1024:.0f} MB. Extract takes at most "
            f"100 MB a file."
        )
    media_type = media_type_for(path)

    client = client or build_client(timeout_seconds=config.doc_ai_timeout_seconds)

    try:
        with open(path, "rb") as handle:
            job = client.doc_ai.extract(
                file=[(path.name, handle, media_type)],
                # The docs are explicit: a JSON string, not a dict.
                schema=json.dumps(REGISTER_SCHEMA, ensure_ascii=False),
                instructions=INSTRUCTIONS,
                language=language_code,
                output_format="json",
                # "basic" is the mode the docs put Indic-script forms in, and
                # one page has no cross-page context for "advanced" to resolve.
                mode=config.register_mode,
                model=config.doc_ai_model,
            )
    except Exception as exc:  # noqa: BLE001 - every SDK error is reported the same way
        raise SarvamCallFailed(
            f"Document AI would not take the register photo: "
            f"{describe_api_error(exc)}"
        ) from exc

    job_id = _field(job, "job_id")
    if not job_id:
        raise SarvamCallFailed("Document AI did not return a job id")

    status = wait_for_job(
        client, str(job_id), config, sleep=sleep or _time.sleep
    )
    if status not in USABLE_STATES:
        raise SarvamCallFailed(
            f"Document AI job {job_id} finished as {status!r}. "
            f"See https://docs.sarvam.ai/doc-ai/resources/troubleshooting"
        )

    try:
        results = client.doc_ai.get_results(job_id=str(job_id))
    except Exception as exc:  # noqa: BLE001
        raise SarvamCallFailed(
            f"Document AI read the photo but its results could not be fetched: "
            f"{describe_api_error(exc)}"
        ) from exc

    rows, notes = rows_from_results(results, config)
    if status == "partially_completed":
        notes.append(
            "Document AI finished only part of the photo, so rows may be "
            "missing from the bottom of the page."
        )
    return rows, notes


def summarise(rows: Iterable[RegisterRow]) -> dict[str, Any]:
    """Counts for the line above the table: how many rows still need a fix."""
    rows = list(rows)
    return {
        "rows": len(rows),
        "ready": sum(1 for row in rows if row.ready),
        "needs_fixing": sum(1 for row in rows if not row.ready),
    }

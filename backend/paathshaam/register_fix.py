"""Fixing one register row by saying it out loud.

A teacher with 38 children is not going to type a phone number on a laptop.  She
presses the microphone and says:

* "roll 12, number 98765 43210"
* "रोल नंबर बारह, नंबर नौ आठ सात छह पाँच चार तीन दो एक शून्य"
* "roll number seven, the name is Aarav Patil"

Two Sarvam products, the same pair that already read her "Class 3B, page 32":

* **Saaras** writes the sentence down (``transcribe`` mode, ``language_code
  ="unknown"`` so she may speak any language), reusing
  :func:`paathshaam.understand.transcribe_teacher`.
* **Sarvam 105B** turns it into three fields - which row, which column, the new
  value - with ``response_format={"type": "json_schema", ..., "strict": True}``,
  exactly as :mod:`paathshaam.understand` does.

Nothing here writes to the draft.  :func:`propose_fix` returns a
:class:`ProposedFix` that says, in one line, what would change from what to
what; the teacher presses Confirm, and only then does ``api`` call
:func:`apply_fix`.  A spoken digit misheard is a child called on a stranger's
number, so the confirmation step is not a nicety.

Everything that checks the model's answer runs here, in plain Python, with no
key: the digits are counted, the row is looked up, and a change that would not
actually fix the row is refused with a reason instead of being offered.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ScoringConfig
from .register import FIXABLE_FIELDS, RegisterRow, check_row, normalise_phone
from .sarvam_client import SarvamCallFailed, build_client, describe_api_error
from .store import (
    StoreError,
    find_register_row,
    mask_phone,
    update_register_row,
)
from .understand import fields_from_completion, transcribe_teacher

#: ``json_schema.name``: letters, digits, underscores and dashes only.
SCHEMA_NAME = "paathshaam_register_fix"

#: What the model is asked to fill in.  Nothing is nullable: "not said" is 0 or
#: an empty string, so the "she did not say which row" case has one code path.
FIX_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "roll_number": {
            "type": "integer",
            "description": (
                "The roll number of the row she is correcting, as a number. "
                'Spoken numbers count: "twelve" and "बारह" are 12. 0 if she '
                "did not say which row."
            ),
        },
        "field": {
            "type": "string",
            "enum": [
                "parent_phone",
                "child_name",
                "parent_name",
                "roll_number",
                "unknown",
            ],
            "description": (
                'Which column she is correcting. A phone number, "number", '
                '"mobile", "फ़ोन" or "नंबर" is parent_phone. The pupil\'s own '
                "name is child_name; the mother's or father's name is "
                'parent_name. "unknown" if she did not say.'
            ),
        },
        "value": {
            "type": "string",
            "description": (
                "The corrected value, as she said it. For a phone number give "
                "the digits only, with no spaces or country code, and write "
                "out spoken digits as digits. For a name, write the name in "
                "the script she said it in. Empty string if she gave no value."
            ),
        },
    },
    "required": ["roll_number", "field", "value"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """\
You read one short spoken correction from an Indian government-school teacher \
who is checking a class register the app has just read from a photo, and you \
turn it into three fields: which row, which column, and the new value.

She may speak Hindi, Marathi, English or a mix, and she may say numbers as \
words.

Rules:
- Only report what she actually said. Never invent a roll number, a name or a \
digit.
- Spoken digits are digits: "nine eight seven six five four three two one zero" \
and "नौ आठ सात छह पाँच चार तीन दो एक शून्य" are both "9876543210".
- A number she says in groups - "98765 43210", "988 777 6655" - is one number \
with the spaces taken out.
- Drop "+91", "91" and a leading zero from a phone number: an Indian mobile \
number is the last ten digits.
- "roll 12", "roll number twelve", "रोल नंबर बारह" and "बारावा" all mean \
roll_number 12.
- If she did not say which row, use 0. If she did not say which column, use \
"unknown". If she gave no new value, use an empty string. That is not a \
failure: the app asks her again.
"""

#: Digits spoken as words, when Saaras writes them out instead of as figures.
#: Only the ten digits, and only in the three languages the app speaks.
_SPOKEN_DIGITS: dict[str, str] = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "शून्य": "0", "एक": "1", "दो": "2", "तीन": "3", "चार": "4",
    "पाँच": "5", "पांच": "5", "छह": "6", "छः": "6", "सात": "7",
    "आठ": "8", "नौ": "9",
    "दोन": "2", "चारी": "4", "पाच": "5", "सहा": "6", "नऊ": "9",
}

_WORD_RE = re.compile(r"[^\s]+", re.UNICODE)


class CouldNotUnderstandFix(RuntimeError):
    """The spoken correction did not carry a row, a column and a value."""

    def __init__(self, message: str, *, transcript: str, missing: list[str]):
        super().__init__(message)
        self.transcript = transcript
        self.missing = missing


def digits_from_words(text: str) -> str:
    """Pull a run of digits out of a value that may be half spelled out.

    Sarvam 105B is asked to write spoken digits as figures, and usually does.
    This is the belt to that braces: a value that came back as "nine eight
    seven ..." still turns into digits here rather than being shown to the
    teacher as nonsense.  No key and no network.
    """
    out: list[str] = []
    for token in _WORD_RE.findall(text or ""):
        stripped = token.strip(".,-–—()[]")
        if stripped.isdigit():
            out.append(stripped)
            continue
        word = _SPOKEN_DIGITS.get(stripped.lower())
        if word is not None:
            out.append(word)
    return "".join(out)


@dataclass(frozen=True)
class ProposedFix:
    """One change, described for the teacher, and not yet applied."""

    upload_id: int
    row_index: int
    roll_number: int | None
    child_name: str
    field: str
    #: What the row says now, masked if it is a phone number.
    old_display: str
    #: What it would say, masked if it is a phone number.
    new_display: str
    #: The value actually written if she confirms.  Never shown in full.
    new_value: str
    transcript: str = ""

    @property
    def sentence(self) -> str:
        """The one line she reads before pressing Confirm."""
        who = self.child_name or f"row {self.row_index + 1}"
        roll = f"roll {self.roll_number}, " if self.roll_number else ""
        return (
            f"{roll}{who}: change {FIXABLE_FIELDS.get(self.field, self.field)} "
            f"from {self.old_display or 'nothing'} to {self.new_display}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "upload_id": self.upload_id,
            "row_index": self.row_index,
            "roll_number": self.roll_number,
            "child_name": self.child_name,
            "field": self.field,
            "field_label": FIXABLE_FIELDS.get(self.field, self.field),
            "old": self.old_display,
            "new": self.new_display,
            "sentence": self.sentence,
            "heard": self.transcript,
            "applied": False,
        }


def _row_as_register_row(row: sqlite3.Row) -> RegisterRow:
    """A stored draft row back as the dataclass the checks work on."""
    return RegisterRow(
        row_index=row["row_index"],
        roll_number=row["roll_number"],
        child_name=row["child_name"],
        parent_name=row["parent_name"],
        parent_phone=row["parent_phone"],
        phone_as_read=row["phone_as_read"],
        name_confidence=row["name_confidence"],
        phone_confidence=row["phone_confidence"],
    )


def build_fix(
    fields: dict[str, Any],
    connection: sqlite3.Connection,
    upload_id: int,
    *,
    transcript: str = "",
) -> ProposedFix:
    """Check the model's three fields against the draft, or say what is missing.

    This is the whole validation and it runs without a Sarvam key: which row she
    meant, which column, and whether the value she gave is actually usable in
    it.
    """
    missing: list[str] = []
    try:
        roll_number = int(fields.get("roll_number") or 0)
    except (TypeError, ValueError):
        roll_number = 0
    field_name = str(fields.get("field") or "unknown").strip()
    value = str(fields.get("value") or "").strip()

    if roll_number < 1:
        missing.append("which row")
    if field_name not in FIXABLE_FIELDS:
        missing.append("which column")
    if not value:
        missing.append("what to change it to")
    if missing:
        raise CouldNotUnderstandFix(
            f'I could not tell {" or ".join(missing)} from '
            f'"{transcript.strip()}". Please say it like '
            f'"roll 12, number 98765 43210".',
            transcript=transcript,
            missing=missing,
        )

    try:
        row = find_register_row(connection, upload_id, roll_number=roll_number)
    except StoreError as exc:
        raise CouldNotUnderstandFix(
            str(exc), transcript=transcript, missing=["which row"]
        ) from exc

    if field_name == "parent_phone":
        digits = digits_from_words(value)
        phone, problems = normalise_phone(digits)
        if problems:
            raise CouldNotUnderstandFix(
                f'I heard the number as "{digits or value}", and '
                f"{problems[0]}. Please say the ten digits again.",
                transcript=transcript,
                missing=["a ten-digit number"],
            )
        old_display = mask_phone(row["parent_phone"] or row["phone_as_read"])
        return ProposedFix(
            upload_id=upload_id,
            row_index=row["row_index"],
            roll_number=row["roll_number"],
            child_name=row["child_name"],
            field=field_name,
            old_display=old_display,
            new_display=mask_phone(phone),
            new_value=phone,
            transcript=transcript,
        )

    if field_name == "roll_number":
        digits = digits_from_words(value)
        if not digits:
            raise CouldNotUnderstandFix(
                f'I could not hear a new roll number in "{value}".',
                transcript=transcript,
                missing=["the new roll number"],
            )
        return ProposedFix(
            upload_id=upload_id,
            row_index=row["row_index"],
            roll_number=row["roll_number"],
            child_name=row["child_name"],
            field=field_name,
            old_display=str(row["roll_number"] or ""),
            new_display=digits,
            new_value=digits,
            transcript=transcript,
        )

    # A name: shown in full, because a name is what she is checking.
    return ProposedFix(
        upload_id=upload_id,
        row_index=row["row_index"],
        roll_number=row["roll_number"],
        child_name=row["child_name"],
        field=field_name,
        old_display=str(row[field_name] or ""),
        new_display=value,
        new_value=value,
        transcript=transcript,
    )


def apply_fix(
    connection: sqlite3.Connection,
    fix: ProposedFix,
    config: ScoringConfig,
) -> dict[str, Any]:
    """Write a confirmed fix into the draft row and re-check that row.

    The confidence Extract gave the field is cleared when the teacher replaces
    it: her own reading is not a model's guess, and a row she has corrected
    should not stay marked "unclear".
    """
    row = find_register_row(connection, fix.upload_id, row_index=fix.row_index)
    updated = _row_as_register_row(row)

    changes: dict[str, Any] = {}
    if fix.field == "parent_phone":
        updated.phone_as_read = fix.new_value
        updated.phone_confidence = None
        changes = {"phone_as_read": fix.new_value, "phone_confidence": None}
    elif fix.field == "roll_number":
        updated.roll_number = int(fix.new_value)
        changes = {"roll_number": int(fix.new_value)}
    elif fix.field == "child_name":
        updated.child_name = fix.new_value
        updated.name_confidence = None
        changes = {"child_name": fix.new_value, "name_confidence": None}
    elif fix.field == "parent_name":
        updated.parent_name = fix.new_value
        changes = {"parent_name": fix.new_value}
    else:  # pragma: no cover - build_fix only ever produces the four above
        raise StoreError(f"a register row cannot be fixed on {fix.field!r}")

    check_row(updated, config)
    if fix.field == "parent_phone":
        changes["parent_phone"] = updated.parent_phone

    stored = update_register_row(
        connection, fix.upload_id, fix.row_index, changes, updated.problems
    )
    from .store import register_row_to_dict

    return {
        **fix.to_dict(),
        "applied": True,
        "row": register_row_to_dict(stored),
    }


# ---------------------------------------------------------------------------
# Holding a proposed fix between "here is what I heard" and "yes, do it".
# ---------------------------------------------------------------------------
#
# The corrected number is deliberately **not** sent to the browser: every screen
# in Paathshaam shows a phone number as its last four digits only, and a
# confirmation screen is no reason to break that.  So the proposal is held here,
# in this process, under a one-use token, and the browser sends back only the
# token.  A restart loses any unconfirmed proposal, which costs the teacher one
# repeated sentence; keeping children's numbers out of a page's JSON is worth
# more than that.

#: Proposals waiting for a Confirm, by token.  Small on purpose.
_PENDING: dict[str, ProposedFix] = {}

#: How many proposals may wait at once.  One teacher corrects one row at a time;
#: the cap is only here so a forgotten tab cannot grow this without end.
MAX_PENDING = 32


def remember_fix(fix: ProposedFix) -> str:
    """Hold a proposed fix and return the token that confirms it."""
    import secrets

    if len(_PENDING) >= MAX_PENDING:
        # Oldest first: dicts keep insertion order.
        for stale in list(_PENDING)[: len(_PENDING) - MAX_PENDING + 1]:
            _PENDING.pop(stale, None)
    token = secrets.token_urlsafe(16)
    _PENDING[token] = fix
    return token


def take_fix(token: str) -> ProposedFix:
    """Take a proposed fix back out, once. A second Confirm finds nothing.

    That is the point: the token is spent on use, so a double-pressed button
    cannot write the same correction twice.
    """
    fix = _PENDING.pop(str(token or ""), None)
    if fix is None:
        raise StoreError(
            "that correction is no longer waiting to be confirmed - say it "
            "again. (A correction is forgotten once it is applied, and when "
            "the server restarts.)"
        )
    return fix


def forget_fixes_for(upload_id: int) -> None:
    """Drop every proposal against one register page, when it is saved or binned."""
    for token, fix in list(_PENDING.items()):
        if fix.upload_id == upload_id:
            _PENDING.pop(token, None)


# ---------------------------------------------------------------------------
# The two Sarvam calls.
# ---------------------------------------------------------------------------


def ask_the_model(
    transcript: str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
) -> dict[str, Any]:
    """Send the correction to Sarvam 105B and get the three fields back."""
    client = client or build_client()
    try:
        response = client.chat.completions_v2(
            model=config.chat_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": f"The teacher said: {transcript.strip()}"},
            ],
            temperature=0.0,
            max_tokens=config.chat_max_tokens,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": SCHEMA_NAME,
                    "strict": True,
                    "description": (
                        "One spoken correction to one row of a class register."
                    ),
                    "schema": FIX_SCHEMA,
                },
            },
        )
    except Exception as exc:  # noqa: BLE001
        raise SarvamCallFailed(
            f"Sarvam 105B could not read the correction: {describe_api_error(exc)}"
        ) from exc
    return fields_from_completion(response)


def propose_fix(
    transcript: str,
    connection: sqlite3.Connection,
    upload_id: int,
    config: ScoringConfig,
    *,
    client: Any | None = None,
) -> ProposedFix:
    """One written-down correction into a checked, not-yet-applied change."""
    if not transcript.strip():
        raise CouldNotUnderstandFix(
            "there is nothing to read: the correction came through empty",
            transcript=transcript,
            missing=["anything at all"],
        )
    fields = ask_the_model(transcript, config, client=client)
    return build_fix(fields, connection, upload_id, transcript=transcript)


def propose_fix_from_audio(
    audio_path: Path | str,
    connection: sqlite3.Connection,
    upload_id: int,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    language_code: str = "unknown",
) -> ProposedFix:
    """Saaras then Sarvam 105B: one spoken correction into a change to confirm.

    The audio is the teacher's own voice, not a child's, and the caller deletes
    it as soon as this returns.
    """
    client = client or build_client()
    transcript = transcribe_teacher(
        audio_path, config, client=client, language_code=language_code
    )
    return propose_fix(transcript, connection, upload_id, config, client=client)

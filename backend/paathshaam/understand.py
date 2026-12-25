"""Understanding the one sentence the teacher says.

She presses the microphone and says something like:

* "Class 3B, Hindi, page 32, aaj shaam saat baje"
* "कक्षा तीन बी, हिंदी, पाठ्यपुस्तक पृष्ठ बत्तीस, आज शाम सात बजे"
* "इयत्ता तिसरी ब, मराठी, पान बत्तीस, आज संध्याकाळी सात वाजता"

Two Sarvam products do the work:

* **Saaras** writes the sentence down.  This one is short, so it goes to the
  synchronous endpoint in ``transcribe`` mode (not ``verbatim``: here we want
  the tidy reading, not the teacher's own stumbles) with ``language_code
  ="unknown"`` so she can speak whichever language she likes.
* **Sarvam 105B** turns that sentence into fields.  It is asked with
  ``response_format={"type": "json_schema", ..., "strict": True}``, which the
  docs describe as constraining the output to the schema, and the reply arrives
  as a JSON **string** in ``message.content``.
  https://docs.sarvam.ai/api/token-factory/chat-completions#structured-outputs-json

Everything the model returns is then checked here, in plain Python, against what
a class and a page can actually be - the docs' own advice is to validate the
parsed JSON even with Structured Outputs.  That validation, the defaults (7 pm,
today) and the "I could not tell which page" error are all unit tested with a
fake client and no API key.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from .config import ScoringConfig
from .sarvam_client import SarvamCallFailed, build_client, describe_api_error

#: Name of the structured-output schema, as `json_schema.name`.  The docs allow
#: letters, digits, underscores and dashes only.
SCHEMA_NAME = "paathshaam_tonight"

#: Largest page number a school textbook plausibly has, so a mishearing like
#: "page 3200" is caught here rather than in Document AI.
MAX_PAGE = 600

#: What the model is asked to fill in.  Every field is required and nothing is
#: nullable: the model says "not said" with 0 or an empty string.  That keeps
#: the schema inside what strict mode accepts everywhere, and keeps the
#: "she did not say a page" case on one code path.
RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "class_number": {
            "type": "integer",
            "description": "The class, as a number: 3 for Class 3. 0 if not said.",
        },
        "section": {
            "type": "string",
            "description": (
                "The section letter, such as B, in Latin letters and uppercase. "
                'Empty string if not said. "ब" and "b" are both B.'
            ),
        },
        "subject": {
            "type": "string",
            "description": (
                "The subject in English: Hindi, Marathi, English, Maths. "
                "Empty string if not said."
            ),
        },
        "page": {
            "type": "integer",
            "description": (
                "The page number printed in the textbook, as a number. Spoken "
                'numbers count: "battis" and "बत्तीस" are 32. 0 if not said.'
            ),
        },
        "call_time": {
            "type": "string",
            "description": (
                'The time the calls should go out, as 24-hour "HH:MM". '
                '"shaam saat baje" and "सात बजे" in the evening are "19:00". '
                "Empty string if no time was said."
            ),
        },
        "call_day": {
            "type": "string",
            "enum": ["today", "tomorrow", "unknown"],
            "description": (
                '"today" for aaj / आज / आज, "tomorrow" for kal / कल / उद्या, '
                '"unknown" if no day was said.'
            ),
        },
        "language_code": {
            "type": "string",
            "description": (
                "The language the teacher spoke, as a BCP-47 code such as "
                "hi-IN, mr-IN or en-IN. Empty string if unclear."
            ),
        },
    },
    "required": [
        "class_number",
        "section",
        "subject",
        "page",
        "call_time",
        "call_day",
        "language_code",
    ],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """\
You read one spoken sentence from an Indian government-school teacher and turn \
it into fields. She may speak Hindi, Marathi, English or a mix of them, and \
she may use spoken numbers.

Rules:
- Only report what she actually said. Never invent a class, a page or a time.
- Numbers may be spoken: "battis", "बत्तीस" and "thirty two" are all 32.
- "Class 3B", "kaksha teen bee", "कक्षा तीन बी" and "इयत्ता तिसरी ब" are \
class_number 3 with section B. Marathi ordinals count: "तिसरी" is 3, "चौथी" is 4.
- A page may be called page, pej, पृष्ठ, पेज, पान or पाठ. A chapter ("paath", \
"धडा") is not a page: if she named a chapter and not a page, leave page at 0.
- Times are in the evening unless she says otherwise: "saat baje", "सात बजे" \
and "सात वाजता" with "shaam", "शाम" or "संध्याकाळी" mean 19:00. A bare \
"saat baje" from a teacher planning evening calls also means 19:00.
- If something was not said, use 0 for a number, "" for a string and "unknown" \
for the day. That is not a failure: the app fills in its own defaults.
"""


class CouldNotUnderstand(RuntimeError):
    """The teacher's sentence did not carry what a reading call needs."""

    def __init__(self, message: str, *, transcript: str, missing: list[str]):
        super().__init__(message)
        self.transcript = transcript
        self.missing = missing


@dataclass(frozen=True)
class TeacherRequest:
    """What the teacher asked for, after defaults are filled in."""

    class_number: int
    page: int
    call_at: datetime
    section: str | None = None
    subject: str | None = None
    language_code: str | None = None
    transcript: str = ""
    #: Which fields the app filled in because she did not say them.
    defaults_used: tuple[str, ...] = ()
    #: Anything the owner or the teacher should notice about this request.
    notes: tuple[str, ...] = ()

    @property
    def class_label(self) -> str:
        """"Class 3B", or "Class 3" when she did not name a section."""
        return f"Class {self.class_number}{self.section or ''}"

    @property
    def call_time_label(self) -> str:
        """"7:00 pm", the way a teacher reads a time."""
        hour_12 = self.call_at.hour % 12 or 12
        suffix = "am" if self.call_at.hour < 12 else "pm"
        return f"{hour_12}:{self.call_at.minute:02d} {suffix}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "class_number": self.class_number,
            "section": self.section,
            "class_label": self.class_label,
            "subject": self.subject,
            "page": self.page,
            "call_at": self.call_at.isoformat(timespec="minutes"),
            "call_time_label": self.call_time_label,
            "language_code": self.language_code,
            "transcript": self.transcript,
            "defaults_used": list(self.defaults_used),
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# Checking what the model said.  No network, no key.
# ---------------------------------------------------------------------------

_TIME_RE = re.compile(r"^\s*(\d{1,2})\s*[:.]\s*(\d{2})\s*$")
_SECTION_RE = re.compile(r"^[A-Za-z]$")

#: Devanagari section letters a teacher might say, mapped to the Latin letter a
#: register is written with.
_SECTION_TRANSLITERATION = {
    "अ": "A",
    "ब": "B",
    "क": "C",
    "ड": "D",
    "अ‍": "A",
}


def parse_clock_time(raw: str) -> time | None:
    """Read a 24-hour ``HH:MM`` string, or return ``None`` if it is not one."""
    match = _TIME_RE.match(raw or "")
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return time(hour=hour, minute=minute)


def clean_section(raw: str) -> str | None:
    """Fold a section to the single uppercase letter a class register uses."""
    text = (raw or "").strip().strip(".").upper()
    if not text:
        return None
    if text in _SECTION_TRANSLITERATION:
        return _SECTION_TRANSLITERATION[text]
    if _SECTION_RE.match(text):
        return text
    if len(text) <= 3 and text.isalnum():
        return text
    return None


def build_request(
    fields: dict[str, Any],
    *,
    transcript: str,
    config: ScoringConfig,
    now: datetime | None = None,
) -> TeacherRequest:
    """Check the model's fields and fill in the defaults, or say what is missing.

    This is the whole of the "sensible defaults and a clear error" rule, and it
    runs without a Sarvam key.
    """
    now = now or datetime.now()
    defaults: list[str] = []
    notes: list[str] = []
    missing: list[str] = []

    try:
        class_number = int(fields.get("class_number") or 0)
    except (TypeError, ValueError):
        class_number = 0
    try:
        page = int(fields.get("page") or 0)
    except (TypeError, ValueError):
        page = 0

    if class_number < 1 or class_number > 12:
        missing.append("which class")
    if page < 1:
        missing.append("which page")
    elif page > MAX_PAGE:
        missing.append(f"which page (page {page} is past any school textbook)")

    if missing:
        raise CouldNotUnderstand(
            f'I could not tell {" or ".join(missing)} from "{transcript.strip()}". '
            'Please say it like "Class 3B, Hindi, page 32, aaj shaam saat baje".',
            transcript=transcript,
            missing=missing,
        )

    section = clean_section(str(fields.get("section") or ""))
    subject = str(fields.get("subject") or "").strip() or None
    language_code = str(fields.get("language_code") or "").strip() or None

    if section is None:
        defaults.append("section (she named no section)")
    if subject is None:
        defaults.append("subject (taken from the class's only book)")

    clock = parse_clock_time(str(fields.get("call_time") or ""))
    if clock is None:
        # ScoringConfig checks default_call_time when it is built, so this
        # always parses.
        clock = parse_clock_time(config.default_call_time) or time(19, 0)
        defaults.append(f"call time ({config.default_call_time})")

    day_word = str(fields.get("call_day") or "unknown").strip().lower()
    call_day: date = now.date()
    if day_word == "tomorrow":
        call_day = now.date() + timedelta(days=1)
    elif day_word != "today":
        defaults.append("day (today)")

    call_at = datetime.combine(call_day, clock)
    if call_at <= now:
        notes.append(
            f"{call_at.strftime('%d %b %H:%M')} has already passed; the calls "
            f"would go out as soon as the run starts."
        )

    return TeacherRequest(
        class_number=class_number,
        page=page,
        call_at=call_at,
        section=section,
        subject=subject,
        language_code=language_code,
        transcript=transcript.strip(),
        defaults_used=tuple(defaults),
        notes=tuple(notes),
    )


def fields_from_completion(response: Any) -> dict[str, Any]:
    """Pull the JSON object out of a chat completion, or explain what came back.

    The structured reply arrives as a JSON string in ``message.content``.  When
    thinking mode eats the whole token budget, ``content`` is empty and only
    ``reasoning_content`` is filled, and the fix is a bigger ``max_tokens`` -
    so that case gets its own message instead of a JSON error.
    """
    choices = getattr(response, "choices", None) or (
        response.get("choices") if isinstance(response, dict) else None
    )
    if not choices:
        raise SarvamCallFailed("Sarvam 105B returned no reply at all")

    choice = choices[0]
    message = (
        choice.get("message") if isinstance(choice, dict) else getattr(choice, "message", None)
    )
    finish_reason = (
        choice.get("finish_reason")
        if isinstance(choice, dict)
        else getattr(choice, "finish_reason", None)
    )
    content = (
        message.get("content")
        if isinstance(message, dict)
        else getattr(message, "content", None)
    ) or ""
    reasoning = (
        message.get("reasoning_content")
        if isinstance(message, dict)
        else getattr(message, "reasoning_content", None)
    ) or ""

    content = content.strip()
    if not content:
        if reasoning or finish_reason == "length":
            raise SarvamCallFailed(
                "Sarvam 105B spent its whole token budget thinking and sent no "
                "answer. Raise PAATHSHAAM_CHAT_MAX_TOKENS."
            )
        raise SarvamCallFailed("Sarvam 105B sent an empty reply")

    # Strict mode should not fence the JSON, but a fence costs nothing to undo.
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", content).strip()

    try:
        fields = json.loads(content)
    except json.JSONDecodeError as exc:
        raise SarvamCallFailed(
            f"Sarvam 105B's reply was not the JSON the schema asked for: {exc}"
        ) from exc
    if not isinstance(fields, dict):
        raise SarvamCallFailed(
            f"Sarvam 105B returned a {type(fields).__name__}, not an object"
        )
    return fields


# ---------------------------------------------------------------------------
# The two Sarvam calls
# ---------------------------------------------------------------------------


def transcribe_teacher(
    audio_path: Path | str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    language_code: str = "unknown",
) -> str:
    """Write down the teacher's sentence with Saaras.

    One sentence fits inside the synchronous endpoint's 30-second limit, so no
    chunking is needed here; the long reading calls are what
    :mod:`paathshaam.transcribe_batch` is for.
    """
    path = Path(audio_path)
    if not path.exists():
        raise SarvamCallFailed(f"no audio file at {path}")

    client = client or build_client()
    try:
        with open(path, "rb") as handle:
            response = client.speech_to_text.transcribe(
                file=(path.name, handle, "audio/wav"),
                model=config.stt_model,
                mode="transcribe",
                language_code=language_code,
            )
    except Exception as exc:  # noqa: BLE001
        raise SarvamCallFailed(
            f"Saaras could not write down the teacher's sentence: "
            f"{describe_api_error(exc)}"
        ) from exc

    transcript = (getattr(response, "transcript", "") or "").strip()
    if not transcript:
        raise SarvamCallFailed(
            f"Saaras heard nothing in {path.name}. Check that the microphone "
            f"recorded, and that the file is not silence."
        )
    return transcript


def ask_the_model(
    transcript: str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    today: date | None = None,
) -> dict[str, Any]:
    """Send the sentence to Sarvam 105B and get the fields back."""
    client = client or build_client()
    today = today or date.today()

    try:
        response = client.chat.completions_v2(
            model=config.chat_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"Today is {today.isoformat()}.\n"
                        f"The teacher said: {transcript.strip()}"
                    ),
                },
            ],
            temperature=0.0,
            max_tokens=config.chat_max_tokens,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": SCHEMA_NAME,
                    "strict": True,
                    "description": (
                        "One evening reading call: which class, which page, when."
                    ),
                    "schema": RESPONSE_SCHEMA,
                },
            },
        )
    except Exception as exc:  # noqa: BLE001
        raise SarvamCallFailed(
            f"Sarvam 105B could not read the teacher's sentence: "
            f"{describe_api_error(exc)}"
        ) from exc

    return fields_from_completion(response)


def understand_text(
    transcript: str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    now: datetime | None = None,
) -> TeacherRequest:
    """Turn a written-down sentence into a checked :class:`TeacherRequest`."""
    if not transcript.strip():
        raise CouldNotUnderstand(
            "there is nothing to read: the sentence came through empty",
            transcript=transcript,
            missing=["anything at all"],
        )
    now = now or datetime.now()
    fields = ask_the_model(transcript, config, client=client, today=now.date())
    return build_request(fields, transcript=transcript, config=config, now=now)


def understand_audio(
    audio_path: Path | str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    now: datetime | None = None,
    language_code: str = "unknown",
) -> TeacherRequest:
    """Saaras then Sarvam 105B: one spoken sentence into a checked request."""
    client = client or build_client()
    transcript = transcribe_teacher(
        audio_path, config, client=client, language_code=language_code
    )
    return understand_text(transcript, config, client=client, now=now)

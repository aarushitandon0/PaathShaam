"""Configuration: the Sarvam key and every scoring threshold.

The API key is read from the environment (``.env`` is loaded if present) and is
never written to a log, an error message or the JSON output.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any

try:  # python-dotenv is in requirements.txt but the engine must not need it.
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - only hit when dotenv is absent
    load_dotenv = None  # type: ignore[assignment]

#: Where we look for a ``.env`` file: the repository root, one level above /backend.
REPO_ROOT = Path(__file__).resolve().parents[2]

#: The backend package's own directory's parent, i.e. /backend.
BACKEND_ROOT = Path(__file__).resolve().parents[1]

#: Both places a ``.env`` may live, in the order they are tried.  The repo root
#: comes first so a key there wins, and ``backend/.env`` is accepted too because
#: that is where the key is easiest to keep next to the code that uses it.
#: Both paths are covered by ``.gitignore`` and ``.vercelignore``.
DOTENV_PATHS = (REPO_ROOT / ".env", BACKEND_ROOT / ".env")


def load_env(dotenv_path: Path | None = None) -> None:
    """Load ``.env`` into the process environment, if python-dotenv is installed.

    Existing environment variables always win, so an exported key or a CI secret
    is not overwritten by a stale file.  With no path given, both the repository
    root and ``backend/.env`` are loaded, the first one found winning.
    """
    if load_dotenv is None:
        return
    paths = (dotenv_path,) if dotenv_path is not None else DOTENV_PATHS
    for path in paths:
        if path is not None and path.exists():
            load_dotenv(path, override=False)


class MissingAPIKey(RuntimeError):
    """Raised when a Sarvam call is attempted without ``SARVAM_API_KEY`` set."""


def get_api_key() -> str:
    """Return the Sarvam **model** API key, or raise with instructions.

    This is the key for Saaras, Bulbul, Mayura, Document AI and Sarvam 105B,
    which authenticate with an ``api-subscription-key`` header.  Voice Agents
    is a different service with a different key: see
    :func:`get_voice_agents_api_key`.

    The key itself is never included in any exception message or log line.
    """
    load_env()
    key = os.environ.get("SARVAM_API_KEY", "").strip()
    if not key:
        raise MissingAPIKey(
            "SARVAM_API_KEY is not set. Copy .env.example to .env and put your "
            "key from https://dashboard.sarvam.ai in it. "
            "(Alignment and WCPM unit tests run without a key.)"
        )
    return key


def get_voice_agents_api_key() -> str:
    """Return the Voice Agents API key, or raise with instructions.

    **Voice Agents is a separate service with its own key.**  The model APIs
    take an ``api-subscription-key`` header and a key that the dashboard issues
    under Settings → API Key; Voice Agents takes an ``X-API-Key`` header and a
    key of its own, and the two are not interchangeable.  Sending a model key
    to ``apps.sarvam.ai`` is answered with ``401 "Invalid API key format."``
    before the org is even looked at, which is a confusing way to find this out.

    ``SARVAM_API_KEY`` is still accepted as a fallback, for a workspace whose
    one key happens to work for both, but ``SARVAM_VOICE_AGENTS_API_KEY`` wins
    when it is set.

    The key itself is never included in any exception message or log line.
    """
    load_env()
    key = os.environ.get("SARVAM_VOICE_AGENTS_API_KEY", "").strip()
    if key:
        return key
    fallback = os.environ.get("SARVAM_API_KEY", "").strip()
    if fallback:
        return fallback
    raise MissingAPIKey(
        "SARVAM_VOICE_AGENTS_API_KEY is not set. Copy .env.example to .env and "
        "put your Voice Agents key in it - it is a different key from "
        "SARVAM_API_KEY, which is for Saaras, Bulbul, Mayura, Document AI and "
        "105B. (Alignment and WCPM unit tests run without either.)"
    )


def _env_bool(name: str, default: bool) -> bool:
    """Read a yes/no setting from the environment."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    lowered = raw.strip().lower()
    if lowered in {"1", "true", "yes", "on"}:
        return True
    if lowered in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{name} must be true or false, got {raw!r}")


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


@dataclass(frozen=True)
class ScoringConfig:
    """Every number the scorer can be tuned with.

    The two similarity thresholds carry the fairness rule from METHODOLOGY.md:
    a passage word is only marked *wrong* when the child clearly said something
    else.  Anything in between, and anything said over unclear audio, is
    *unsure* and shown to the teacher in grey.
    """

    #: At or above this word similarity (0..1) the word is correct.
    correct_similarity: float = 0.85
    #: Between ``unsure_similarity`` and ``correct_similarity`` the word is unsure.
    unsure_similarity: float = 0.60
    #: A word this many letters away from the printed word is unsure whatever
    #: the similarity says.  A short word like "ने" heard as "ना" is only 50%
    #: alike, but one letter is exactly what a phone line invents, so it must
    #: not be marked wrong.
    unsure_max_edit_distance: int = 1
    #: A word whose audio sits fewer than this many dB above the call's noise
    #: floor is unsure rather than wrong or skipped.
    min_clarity_db: float = 6.0
    #: When the first word Saaras timed starts this many seconds or more into
    #: the recording, the start of the reading was not transcribed at all, so
    #: the passage words before that first word are *unsure* rather than
    #: *skipped*: the app may simply have missed them.
    late_start_seconds: float = 1.0
    #: How many adjacent transcript words may be joined back into one printed
    #: word.  A hyphenated word like "सुबह-सुबह" comes back as two, and a
    #: compound like "देखकर" can come back as "देख" + "कर"; three covers both
    #: with room for one more part, and never joins a whole phrase.
    max_merge_parts: int = 3
    #: The longest silence, in seconds, that may sit between two parts being
    #: joined back into one printed word.  In the synthetic reading the two
    #: halves of "सुबह-सुबह" and "धीरे-धीरे" were 0.000s and 0.004s apart, while
    #: "देख" and "कर" were 2.032s apart - the planted hesitation, which is a
    #: thing the teacher needs to see and must not be joined over.  A quarter of
    #: a second is far above a split and far below any pause worth reporting.
    max_merge_gap_seconds: float = 0.25
    #: Words correct per minute below which the teacher sees "needs help".
    #: 60 is NIPUN Bharat's Class 3 goal: the mission's Lakshya for the end of
    #: Class 3 is reading a grade-level text aloud at 60 words per minute with
    #: comprehension, so that is the default a Class 3 teacher is measured
    #: against.  A teacher whose state uses a different target changes it with
    #: PAATHSHAAM_WCPM_TARGET or --wcpm-target.
    wcpm_target: float = 60.0
    #: Share of (wrong + skipped) passage words above which the child needs help.
    max_error_rate: float = 0.20
    #: Saaras model.  Word timestamps and keyterms need saaras:v4.
    stt_model: str = "saaras:v4"
    #: Whether tonight's page is sent to Saaras as keyterms.  Keyterms help it
    #: recognise names and uncommon words, and the worry was that a keyterm is
    #: also a hint that could pull a misread word back to the printed one.  On
    #: the synthetic reading that turned out not to happen: scored again with
    #: this off, the transcript came back the same word for word and to the
    #: millisecond bar one token, and the planted misread was missed either way
    #: (see README, "Testing on a planted-mistake reading").  Left on.
    use_keyterms: bool = True
    #: Seconds of audio per synchronous Saaras request.  The API's hard limit is 30.
    max_chunk_seconds: float = 28.0
    #: Readings longer than this go to the Saaras Batch API instead of being cut
    #: into synchronous requests.  30 is the synchronous endpoint's hard limit,
    #: so in practice every real reading of a textbook page takes the batch
    #: route and keeps one unbroken timeline of word timestamps.
    batch_over_seconds: float = 30.0
    #: Set false to force the synchronous, split-at-pauses route even for a long
    #: reading (useful when a batch job is queued behind others).
    use_batch: bool = True
    #: Seconds between polls of a batch job's status.
    batch_poll_seconds: float = 5.0
    #: Seconds to wait for a batch job before giving up on it.
    batch_timeout_seconds: float = 900.0
    #: Document AI's Parse model.  The docs accept only ``sarvam-vision-v1`` or
    #: no model at all; anything else, "sarvam-vision" included, is a 400.
    doc_ai_model: str = "sarvam-vision-v1"
    #: Seconds between polls of a Document AI Parse job.
    doc_ai_poll_seconds: float = 3.0
    #: Seconds to wait for a Parse job before giving up on it.  One page is
    #: usually read in well under a minute.
    doc_ai_timeout_seconds: float = 180.0
    #: Extract's reading mode for the class register.  The docs put
    #: Indic-script documents and forms in ``basic``, and ``advanced``'s second
    #: pass exists to resolve context across pages, which one register page has
    #: none of.  ``basic`` is also the cheaper of the two per page.
    register_mode: str = "basic"
    #: Below this per-field confidence, a name or number read off the register
    #: photo is marked *unclear* for the teacher to check rather than accepted.
    #: Extract really does return a confidence per field - the one place in
    #: Paathshaam where a Sarvam product does.
    register_min_confidence: float = 0.80
    #: The model that turns the teacher's sentence into a class and a page.
    chat_model: str = "sarvam-105b"
    #: Token budget for that reply.  Thinking mode is on by default on
    #: sarvam-105b and its tokens count against this, so it is not tight.
    chat_max_tokens: int = 1024
    #: When the evening calls go out if the teacher does not say a time.
    default_call_time: str = "19:00"

    # ---- The practice at the end of the call, and the teacher's alert -------
    #: How many of tonight's hard words the agent practises with the child
    #: before saying goodbye.  Three is the whole budget: one repeat each, on a
    #: call that already has a page read into it, is about as much as a tired
    #: child at eight in the evening will take.
    max_practice_on_call: int = 3
    #: How many separate evenings a word must have been practised on before the
    #: teacher is alerted about it.  The point of the alert is "the call tried
    #: and it did not work", so one evening is too soon: a child who read a word
    #: wrong once and right the next night needed the practice, not the teacher.
    practice_alert_evenings: int = 2
    #: The shortest silence on the *agent's* channel that is taken to be the
    #: child reading the page.  A textbook page takes well over a minute and the
    #: agent is told to stay silent through all of it, so a gap this long can
    #: only be the reading itself, never a pause in the conversation.
    practice_min_reading_gap_seconds: float = 20.0
    #: The shortest stretch of agent audio counted as the agent speaking.
    #: Shorter than this is a click on the line or a word of the child's
    #: bleeding across the channels, not a turn.
    practice_min_agent_speech_seconds: float = 0.4

    # ---- Did the child understand it, and do they still remember it? -------
    #: How many questions the call asks about tonight's page.  Two: one "what
    #: happened" and one "why", which is as much as fits in the minute and a
    #: half left at the end of a call a child has already read a page into.
    questions_per_page: int = 2
    #: The longest a question may be, in words.  A Class 3 child cannot hold a
    #: long question in their head while thinking about the answer.
    max_question_words: int = 14
    #: The longest an expected answer may be, in words.  It is one line for the
    #: teacher to read and for the marker to compare against, not a paragraph.
    max_answer_words: int = 20
    #: Share of the expected answer's content words that have to turn up in what
    #: the child said for the answer to be marked *understood*.
    understood_share: float = 0.60
    #: Share above which the answer is *partly* understood rather than *not*.
    #: Below it, and only when there was something to judge, the mark is "not".
    partly_share: float = 0.25
    #: The fewest content words an answer must have before "not" is even
    #: possible.  A one-word grunt is not evidence that a child did not follow
    #: the story, so it is *unsure* - the same rule the per-word scoring uses.
    min_answer_words_to_judge: int = 2
    #: How long the whole call may run, in seconds.  Seven minutes, the same
    #: number ``agent/reading_agent.yaml`` sets as the maximum call length.
    max_call_seconds: float = 420.0
    #: The questions are skipped when fewer than this many seconds of the call
    #: are left after the practice.  Ninety seconds is two questions asked
    #: kindly, with a wait for each answer and room to say the answer warmly if
    #: the child does not know it.  Less than that is a question the child is
    #: cut off in the middle of, which is worse than no question.
    min_question_seconds: float = 90.0
    #: The evenings a story is asked about again, counted from the evening it
    #: was read.  One day to see whether it stuck overnight, three to see
    #: whether it stuck at all.
    recall_after_days: tuple[int, ...] = (1, 3)
    #: How many evenings in a row a child must fail to understand before the
    #: morning list says so.  Two: one evening is a tired child, two is a story
    #: the reading is not reaching.
    understanding_alert_evenings: int = 2

    @classmethod
    def from_env(cls) -> "ScoringConfig":
        """Build a config, letting ``PAATHSHAAM_*`` environment variables override."""
        load_env()
        return cls(
            correct_similarity=_env_float(
                "PAATHSHAAM_CORRECT_SIMILARITY", cls.correct_similarity
            ),
            unsure_similarity=_env_float(
                "PAATHSHAAM_UNSURE_SIMILARITY", cls.unsure_similarity
            ),
            unsure_max_edit_distance=int(
                _env_float(
                    "PAATHSHAAM_UNSURE_MAX_EDIT_DISTANCE", cls.unsure_max_edit_distance
                )
            ),
            min_clarity_db=_env_float("PAATHSHAAM_MIN_CLARITY_DB", cls.min_clarity_db),
            late_start_seconds=_env_float(
                "PAATHSHAAM_LATE_START_SECONDS", cls.late_start_seconds
            ),
            max_merge_parts=int(
                _env_float("PAATHSHAAM_MAX_MERGE_PARTS", cls.max_merge_parts)
            ),
            max_merge_gap_seconds=_env_float(
                "PAATHSHAAM_MAX_MERGE_GAP_SECONDS", cls.max_merge_gap_seconds
            ),
            wcpm_target=_env_float("PAATHSHAAM_WCPM_TARGET", cls.wcpm_target),
            max_error_rate=_env_float("PAATHSHAAM_MAX_ERROR_RATE", cls.max_error_rate),
            stt_model=os.environ.get("PAATHSHAAM_STT_MODEL", cls.stt_model).strip()
            or cls.stt_model,
            max_chunk_seconds=_env_float(
                "PAATHSHAAM_MAX_CHUNK_SECONDS", cls.max_chunk_seconds
            ),
            batch_over_seconds=_env_float(
                "PAATHSHAAM_BATCH_OVER_SECONDS", cls.batch_over_seconds
            ),
            use_batch=_env_bool("PAATHSHAAM_USE_BATCH", cls.use_batch),
            use_keyterms=_env_bool("PAATHSHAAM_USE_KEYTERMS", cls.use_keyterms),
            batch_poll_seconds=_env_float(
                "PAATHSHAAM_BATCH_POLL_SECONDS", cls.batch_poll_seconds
            ),
            batch_timeout_seconds=_env_float(
                "PAATHSHAAM_BATCH_TIMEOUT_SECONDS", cls.batch_timeout_seconds
            ),
            doc_ai_model=os.environ.get(
                "PAATHSHAAM_DOC_AI_MODEL", cls.doc_ai_model
            ).strip()
            or cls.doc_ai_model,
            doc_ai_poll_seconds=_env_float(
                "PAATHSHAAM_DOC_AI_POLL_SECONDS", cls.doc_ai_poll_seconds
            ),
            doc_ai_timeout_seconds=_env_float(
                "PAATHSHAAM_DOC_AI_TIMEOUT_SECONDS", cls.doc_ai_timeout_seconds
            ),
            register_mode=os.environ.get(
                "PAATHSHAAM_REGISTER_MODE", cls.register_mode
            ).strip()
            or cls.register_mode,
            register_min_confidence=_env_float(
                "PAATHSHAAM_REGISTER_MIN_CONFIDENCE", cls.register_min_confidence
            ),
            chat_model=os.environ.get("PAATHSHAAM_CHAT_MODEL", cls.chat_model).strip()
            or cls.chat_model,
            chat_max_tokens=int(
                _env_float("PAATHSHAAM_CHAT_MAX_TOKENS", cls.chat_max_tokens)
            ),
            default_call_time=os.environ.get(
                "PAATHSHAAM_DEFAULT_CALL_TIME", cls.default_call_time
            ).strip()
            or cls.default_call_time,
            max_practice_on_call=int(
                _env_float("PAATHSHAAM_MAX_PRACTICE_ON_CALL", cls.max_practice_on_call)
            ),
            practice_alert_evenings=int(
                _env_float(
                    "PAATHSHAAM_PRACTICE_ALERT_EVENINGS", cls.practice_alert_evenings
                )
            ),
            practice_min_reading_gap_seconds=_env_float(
                "PAATHSHAAM_PRACTICE_MIN_READING_GAP_SECONDS",
                cls.practice_min_reading_gap_seconds,
            ),
            practice_min_agent_speech_seconds=_env_float(
                "PAATHSHAAM_PRACTICE_MIN_AGENT_SPEECH_SECONDS",
                cls.practice_min_agent_speech_seconds,
            ),
            understood_share=_env_float(
                "PAATHSHAAM_UNDERSTOOD_SHARE", cls.understood_share
            ),
            partly_share=_env_float("PAATHSHAAM_PARTLY_SHARE", cls.partly_share),
            min_question_seconds=_env_float(
                "PAATHSHAAM_MIN_QUESTION_SECONDS", cls.min_question_seconds
            ),
            max_call_seconds=_env_float(
                "PAATHSHAAM_MAX_CALL_SECONDS", cls.max_call_seconds
            ),
            understanding_alert_evenings=int(
                _env_float(
                    "PAATHSHAAM_UNDERSTANDING_ALERT_EVENINGS",
                    cls.understanding_alert_evenings,
                )
            ),
        )

    def __post_init__(self) -> None:
        if not 0.0 <= self.unsure_similarity <= self.correct_similarity <= 1.0:
            raise ValueError(
                "thresholds must satisfy 0 <= unsure_similarity "
                "<= correct_similarity <= 1"
            )
        if self.max_chunk_seconds <= 0 or self.max_chunk_seconds > 30:
            raise ValueError(
                "max_chunk_seconds must be in (0, 30]: Saaras accepts at most "
                "30 seconds per synchronous request"
            )
        if self.batch_over_seconds <= 0:
            raise ValueError("batch_over_seconds must be greater than 0")
        if self.max_merge_gap_seconds < 0:
            raise ValueError("max_merge_gap_seconds cannot be negative")
        if self.late_start_seconds < 0:
            raise ValueError("late_start_seconds cannot be negative")
        if self.max_merge_parts < 2:
            raise ValueError(
                "max_merge_parts must be at least 2: joining fewer than two "
                "transcript words is not a join"
            )
        if self.batch_poll_seconds <= 0 or self.batch_timeout_seconds <= 0:
            raise ValueError("the batch poll and timeout must be greater than 0")
        if self.doc_ai_poll_seconds <= 0 or self.doc_ai_timeout_seconds <= 0:
            raise ValueError("the Document AI poll and timeout must be greater than 0")
        if self.register_mode not in ("basic", "advanced"):
            raise ValueError(
                f"register_mode must be 'basic' or 'advanced' - the only two "
                f"modes Extract documents - got {self.register_mode!r}"
            )
        if not 0.0 <= self.register_min_confidence <= 1.0:
            raise ValueError("register_min_confidence must be between 0 and 1")
        if self.chat_max_tokens <= 0:
            raise ValueError("chat_max_tokens must be greater than 0")
        if self.max_practice_on_call < 0:
            raise ValueError("max_practice_on_call cannot be negative")
        if self.practice_alert_evenings < 1:
            raise ValueError(
                "practice_alert_evenings must be at least 1: a word that has "
                "never been practised cannot have failed to improve"
            )
        if self.practice_min_reading_gap_seconds <= 0:
            raise ValueError("practice_min_reading_gap_seconds must be above 0")
        if self.practice_min_agent_speech_seconds <= 0:
            raise ValueError("practice_min_agent_speech_seconds must be above 0")
        if not 0.0 <= self.partly_share <= self.understood_share <= 1.0:
            raise ValueError(
                "shares must satisfy 0 <= partly_share <= understood_share <= 1"
            )
        if self.questions_per_page < 0:
            raise ValueError("questions_per_page cannot be negative")
        if self.max_question_words < 3 or self.max_answer_words < 1:
            raise ValueError(
                "a question needs at least three words and an answer at least one"
            )
        if self.min_answer_words_to_judge < 1:
            raise ValueError(
                "min_answer_words_to_judge must be at least 1: an empty answer "
                "is never evidence that a child did not understand"
            )
        if self.min_question_seconds <= 0 or self.max_call_seconds <= 0:
            raise ValueError("the call and question budgets must be above 0")
        if self.min_question_seconds >= self.max_call_seconds:
            raise ValueError(
                "min_question_seconds must leave room inside max_call_seconds"
            )
        if not self.recall_after_days or any(d < 1 for d in self.recall_after_days):
            raise ValueError("recall_after_days must be whole days of 1 or more")
        if self.understanding_alert_evenings < 1:
            raise ValueError(
                "understanding_alert_evenings must be at least 1: a child who "
                "has never been asked cannot have failed to understand"
            )
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", self.default_call_time):
            raise ValueError(
                f"default_call_time must be a 24-hour HH:MM time, got "
                f"{self.default_call_time!r}"
            )

    def as_dict(self) -> dict[str, Any]:
        """Thresholds as plain JSON-safe values, for the report."""
        return asdict(self)

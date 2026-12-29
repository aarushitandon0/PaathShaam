"""Scoring a reading from the call's transcript, when there is no recording.

The main path is the recording: the child's channel of the stitched WAV goes to
Saaras in verbatim mode, which returns every word with its own timestamp, and
the alignment engine scores that.  This module is the fallback for when the
recording cannot be had at all.

**Why it exists.**  On the first real reading call the child read the whole page
and Sarvam answered the recording download with
``404 No audio source found for interaction {interaction_id}`` - its own error,
with its own placeholder left unformatted - and ``audio_url`` was ``null`` on
every interaction of that evening.  Nothing was wrong with the reading, and the
teacher's morning list had nothing on it.  The call's own transcript, in the
call's own language, was there the whole time.

**Why it is second best, and labelled so everywhere.**  Four reasons, and none
of them is small:

1. The transcript is Sarvam's conversational ASR, not Saaras in verbatim mode.
   It is free to tidy what it heard - and tidying is exactly what a reading
   check must not do, because a child's stumble is the thing being measured.
2. There are no per-word timestamps, only one span per turn, so a word's time
   is interpolated across its turn rather than measured.
3. There is no per-word clarity, so the "unsure" rule loses the evidence it
   leans on most: a word read over a bad line cannot be told from a word read
   wrong.  :attr:`SpokenWord.clarity_db` is left ``None``, which the aligner
   treats as "not known" rather than "clear", so nothing is marked unsure *for*
   clarity and nothing is marked clear either.
4. The turn spans themselves can be wrong.  On that first call the longest turn
   claimed 3.7 seconds for fifty words, so words-per-minute is computed from the
   whole reading's span rather than by summing turns, and is still the least
   trustworthy number here.

So every report this module produces carries
:data:`TRANSCRIPT_CONFIDENCE_NOTE` in its notes and ``source="transcript"`` on
the reading, and the teacher's page shows that wording rather than a bare score.
A child is never marked *wrong* more readily here than on the recording path:
the same thresholds apply, and the missing clarity evidence can only move a word
towards *unsure*.
"""

from __future__ import annotations

from typing import Any

from .comprehension import CHILD_ROLES
from .config import ScoringConfig
from .models import ReadingReport, SpokenWord
from .normalize import split_words
from .scoring import score_spoken_words

#: Goes into the notes of every report scored this way, and is what the
#: teacher's page shows beside the numbers.
TRANSCRIPT_CONFIDENCE_NOTE = "scored from the transcript, lower confidence"

#: ``readings.source`` for a reading scored this way.  The recording path writes
#: "recording" and demo mode writes "simulated".
TRANSCRIPT_SOURCE = "transcript"


def _turn(message: Any) -> tuple[str, str, float | None, float | None]:
    """One transcript turn as ``(role, text, start, end)``.

    Accepts the Analytics transcript's shape and the webhook payload's, the
    same way :func:`paathshaam.comprehension.answers_from_transcript` does.
    """
    if isinstance(message, dict):
        role = str(message.get("role") or "").strip().lower()
        text = message.get("content")
        if text is None:
            text = message.get("text") or message.get("en_text") or ""
        start = message.get("audio_start_time")
        end = message.get("audio_end_time")
    else:
        role = str(getattr(message, "role", "") or "").strip().lower()
        text = getattr(message, "content", "") or ""
        start = getattr(message, "audio_start_time", None)
        end = getattr(message, "audio_end_time", None)
    return (
        role,
        str(text),
        _number(start),
        _number(end),
    )


def _number(value: Any) -> float | None:
    """A float, or ``None`` for anything that is not one."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def is_stage_direction(text: str) -> bool:
    """Is this agent turn entirely a bracketed instruction, not speech?

    Version 2 of the reading agent spoke its own stage directions: three turns
    of ``(चुप रहकर सुनना)`` - "(listening silently)" - with real audio
    timestamps, in the middle of the child's reading.  Version 3 of the prompt
    stops that happening again, but a transcript from before it, or any future
    relapse, must not be read as the agent having interrupted: a turn like that
    is treated as the agent *not* speaking, so the reading either side of it is
    still one reading.
    """
    stripped = text.strip()
    if not stripped:
        return True
    pairs = (("(", ")"), ("（", "）"), ("[", "]"), ("<", ">"), ("*", "*"))
    return any(
        stripped.startswith(opener) and stripped.endswith(closer)
        for opener, closer in pairs
    )


def reading_turns(messages: list[Any]) -> list[tuple[str, float | None, float | None]]:
    """The child's turns that are the reading itself, in order.

    The child speaks three times on a call: the handover, the reading, and the
    answers to the questions.  Only the middle one is the printed page, and the
    answers must never be scored as reading - they are the child's own
    sentences, which is the whole reason the recording path cuts the audio
    before the practice.

    Without timestamps to cut on, the reading is found by the one thing that is
    reliably true of it: **it is much the longest thing the child says.**  So
    the block returned is the run of consecutive child turns containing the
    longest child turn, where an agent turn only breaks the run if it is real
    speech - :func:`is_stage_direction` decides that.

    Returns ``(text, start, end)`` per turn.  Empty when there is no child turn
    at all.
    """
    turns = [_turn(m) for m in messages]

    # Index the child turns into runs, ignoring agent turns that said nothing.
    runs: list[list[int]] = []
    current: list[int] = []
    for index, (role, text, _start, _end) in enumerate(turns):
        if role in CHILD_ROLES:
            current.append(index)
            continue
        if is_stage_direction(text):
            continue  # the agent did not actually speak
        if current:
            runs.append(current)
            current = []
    if current:
        runs.append(current)
    if not runs:
        return []

    def words_in(index: int) -> int:
        return len(split_words(turns[index][1]))

    longest = max(
        (index for run in runs for index in run),
        key=words_in,
        default=None,
    )
    if longest is None:
        return []
    block = next(run for run in runs if longest in run)
    return [(turns[i][1], turns[i][2], turns[i][3]) for i in block]


def spoken_words_from_turns(
    turns: list[tuple[str, float | None, float | None]],
) -> list[SpokenWord]:
    """Turn the reading's turns into words the aligner can score.

    A turn carries one span for all of its words, so each word is given an even
    slice of it.  That is an interpolation and not a measurement, which is one
    of the reasons this whole path is labelled lower confidence.  A turn with no
    usable span contributes words with no times at all rather than invented
    ones; ``clarity_db`` is always ``None``, because nothing here heard the
    audio.
    """
    words: list[SpokenWord] = []
    for text, start, end in turns:
        pieces = split_words(text)
        if not pieces:
            continue
        usable = (
            start is not None and end is not None and end > start
        )
        for position, piece in enumerate(pieces):
            if usable:
                assert start is not None and end is not None  # for type checkers
                step = (end - start) / len(pieces)
                word_start: float | None = start + position * step
                word_end: float | None = start + (position + 1) * step
            else:
                word_start = None
                word_end = None
            words.append(
                SpokenWord(
                    text=piece,
                    start=word_start,
                    end=word_end,
                    clarity_db=None,
                )
            )
    return words


def reading_span_seconds(
    turns: list[tuple[str, float | None, float | None]],
) -> float | None:
    """How long the reading took, from its first word to its last.

    Measured across the whole reading rather than by summing the turns: on the
    first real call one turn claimed 3.7 seconds for fifty words, and summing
    that would have reported a child reading at eight hundred words a minute.
    The span from the first turn's start to the last turn's end is the more
    honest of the two, and it is still only as good as Sarvam's stamps.
    """
    starts = [start for _text, start, _end in turns if start is not None]
    ends = [end for _text, _start, end in turns if end is not None]
    if not starts or not ends:
        return None
    span = max(ends) - min(starts)
    return span if span > 0 else None


def score_from_transcript(
    messages: list[Any],
    passage_text: str,
    language_code: str,
    config: ScoringConfig,
    *,
    transliterator: Any | None = None,
) -> ReadingReport | None:
    """Score a reading from the call's transcript. ``None`` if there is none.

    The same alignment engine, the same thresholds and the same "unsure" rule as
    the recording path - only the words and the times come from somewhere worse,
    which is what :data:`TRANSCRIPT_CONFIDENCE_NOTE` says on every report.
    """
    turns = reading_turns(messages)
    if not turns:
        return None
    spoken = spoken_words_from_turns(turns)
    if not spoken:
        return None

    report = score_spoken_words(
        passage_text,
        spoken,
        language_code,
        config,
        transliterator=transliterator,
        notes=[TRANSCRIPT_CONFIDENCE_NOTE],
    )

    # Words per minute, from the reading's whole span rather than the engine's
    # per-word timing, which here is interpolated.
    span = reading_span_seconds(turns)
    if span:
        correct = sum(1 for word in report.words if word.status.value == "correct")
        report.wcpm = round(correct / (span / 60.0), 1)
        report.reading_seconds = round(span, 2)
    else:
        # No usable stamps at all: the words are known and the speed is not.
        report.wcpm = None
        report.reading_seconds = None
        report.notes.append(
            "the transcript carried no usable timings, so there is no "
            "words-per-minute for this reading"
        )
    return report

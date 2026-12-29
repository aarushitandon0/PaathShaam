"""Cutting the reading off the practice, and choosing the words to practise.

A reading call does not end when the child says "हो गया".  The agent praises the
child, practises up to three of the words they found hard, then asks two short
questions about the page to see whether any of it reached them, and only then
says goodbye.  So one recording holds several different things, in this order:

    [recall question] [the child reads the page] [praise] [practice]
    [two questions about the page] [goodbye]

Only the reading is a reading, and only the reading may be scored.  If what
follows it were left on the end of the recording, every practised word would
reach Saaras twice and the child would be marked on words the *agent* had just
read to them, which is the one thing the scoring engine must never do - and the
answers to the questions, which are the child's own sentences and not the
page's, would be aligned against the page as though they were a misread of it.

Since the call started asking whether the child understood the page, there is
more after the cut than there used to be: the praise, the practice, two
questions and their answers, and - when the child read a page on an earlier
evening - one recall question *before* the reading.  None of that changes where
the cut is.  The reading is still the longest silence on the agent's channel,
and it still cannot be anything else: a page takes well over a minute to read
aloud, while the agent speaks between every question and a child thinking about
one is quiet for seconds.  ``test_practice.py`` proves this on a built channel
that has the whole new shape of the call in it.

**How the cut is found.**  The agent's prompt makes it stay silent for the whole
reading, and a textbook page takes well over a minute, so on the agent's own
channel of the stereo recording the reading is a silence longer than anything
else on the call.  The cut is therefore:

1. find the stretches where the *agent* is speaking, on the agent's channel;
2. find the longest silence between two of them that is at least
   ``practice_min_reading_gap_seconds`` long - that gap is the reading;
3. the cut is where the agent next starts speaking, which is the praise.

The child's channel is then kept up to that point and scored exactly as before.
Nothing downstream of the cut changes: the same alignment, the same "unsure"
rule, the same words correct per minute.

A recording with no such gap - a child who never read, a call the agent talked
through - is scored whole, with a note saying so, because a missing cut must
never silently throw a reading away.

The channel split itself is :func:`paathshaam.audio.extract_caller_channel`;
this module only decides *where* to cut and hands back the trimmed audio.  The
span arithmetic is pure, so it is unit tested with hand-made spans and no audio
and no API key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from .audio import (
    AGENT_CHANNEL,
    CALLER_CHANNEL,
    frame_rms,
    load_audio,
    noise_floor_db,
)
from .config import ScoringConfig
from .models import WordStatus

#: How far above the call's own noise floor a frame has to sit to count as
#: somebody speaking.  The same 4 dB :func:`paathshaam.audio.find_silences`
#: uses, so "quiet" means the same thing on both channels.
SPEECH_DB_ABOVE_FLOOR = 4.0


@dataclass(frozen=True)
class ReadingCut:
    """Where one recording stops being a reading and starts being practice."""

    #: Second the agent began speaking again after the reading, or ``None``
    #: when no reading-shaped silence was found at all.
    practice_start: float | None
    #: How long the whole recording is.
    total_seconds: float
    #: The agent's speaking turns, as (start, end) second pairs.  Kept for the
    #: note on the teacher's report, not for anything the child is marked on.
    agent_spans: list[tuple[float, float]] = field(default_factory=list)
    #: One line for the report saying what was cut and why.
    note: str = ""

    @property
    def reading_seconds(self) -> float:
        """How much of the recording is the reading."""
        return self.total_seconds if self.practice_start is None else self.practice_start

    @property
    def was_cut(self) -> bool:
        return self.practice_start is not None


def speech_spans(
    samples: np.ndarray,
    sample_rate: int,
    *,
    min_speech_seconds: float,
) -> list[tuple[float, float]]:
    """The stretches where this channel is carrying speech, in seconds.

    Loud means "above this channel's own noise floor", not absolute: a phone
    line is never silent, and the agent's channel carries line noise too.  Runs
    shorter than ``min_speech_seconds`` are dropped, so a click on the line or a
    word of the child's bleeding across the channels is not read as a turn.
    """
    frame_db, frame_seconds = frame_rms(samples, sample_rate)
    if frame_db.size == 0:
        return []
    threshold = noise_floor_db(frame_db) + SPEECH_DB_ABOVE_FLOOR
    loud = frame_db > threshold

    spans: list[tuple[float, float]] = []
    run_start: int | None = None
    for index, is_loud in enumerate(loud):
        if is_loud and run_start is None:
            run_start = index
        elif not is_loud and run_start is not None:
            _append_span(spans, run_start, index, frame_seconds, min_speech_seconds)
            run_start = None
    if run_start is not None:
        _append_span(spans, run_start, loud.size, frame_seconds, min_speech_seconds)
    return spans


def _append_span(
    spans: list[tuple[float, float]],
    start_frame: int,
    end_frame: int,
    frame_seconds: float,
    min_speech_seconds: float,
) -> None:
    if (end_frame - start_frame) * frame_seconds >= min_speech_seconds:
        spans.append((start_frame * frame_seconds, end_frame * frame_seconds))


def practice_start_from_spans(
    agent_spans: list[tuple[float, float]],
    *,
    min_reading_gap_seconds: float,
) -> float | None:
    """When the agent started speaking again after the child's reading.

    Pure, so the whole rule is unit tested with hand-made spans.  The reading
    is the longest silence on the agent's channel that is at least
    ``min_reading_gap_seconds`` long; the cut is where the agent next speaks.

    Returns ``None`` when the agent never went quiet for that long, which means
    there is no reading-shaped gap to cut at and the recording must be scored
    whole.  A silence at the very end of the call is not a reading either: the
    agent has to come *back* for there to be practice to cut off.

    Two gaps of exactly the same length are broken in favour of the **earlier**
    one, because the reading always comes before the praise, the practice and
    the questions: on a tie the earlier gap is the one that can be the reading.
    """
    if len(agent_spans) < 2:
        return None

    best_gap = 0.0
    cut: float | None = None
    for before, after in zip(agent_spans, agent_spans[1:]):
        gap = after[0] - before[1]
        if gap >= min_reading_gap_seconds and gap > best_gap:
            best_gap = gap
            cut = after[0]
    return cut


def find_cut(
    recording: str | Path,
    config: ScoringConfig,
    *,
    agent_channel: int = AGENT_CHANNEL,
) -> ReadingCut:
    """Read a stereo call recording and decide where the reading ends.

    A mono recording has no agent channel to read, so nothing is cut and the
    note says so: the agent's praise and the practice are then inside the audio
    that gets scored, and the teacher is told.
    """
    samples, sample_rate = load_audio(recording)
    total_seconds = samples.shape[0] / sample_rate
    channels = samples.shape[1]

    if channels <= agent_channel:
        return ReadingCut(
            practice_start=None,
            total_seconds=total_seconds,
            note=(
                f"the recording has only {channels} channel(s), so the agent's "
                "voice could not be found and the reading could not be cut off "
                "from the practice and the questions at the end of the call; "
                "the whole recording was scored"
            ),
        )

    spans = speech_spans(
        samples[:, agent_channel],
        sample_rate,
        min_speech_seconds=config.practice_min_agent_speech_seconds,
    )
    start = practice_start_from_spans(
        spans, min_reading_gap_seconds=config.practice_min_reading_gap_seconds
    )

    if start is None:
        note = (
            "the agent never went quiet for "
            f"{config.practice_min_reading_gap_seconds:.0f}s on its own channel, "
            "so no reading was found to cut the practice and the questions "
            "off from; the whole "
            "recording was scored"
        )
    else:
        note = (
            f"the reading was cut at {start:.1f}s, where the agent starts "
            "speaking again after the page; the praise, the practice and the "
            "questions after that point were not scored as reading"
        )

    return ReadingCut(
        practice_start=start,
        total_seconds=total_seconds,
        agent_spans=spans,
        note=note,
    )


def write_reading_only(
    recording: str | Path,
    destination: str | Path,
    cut: ReadingCut,
    *,
    channel: int = CALLER_CHANNEL,
) -> Path:
    """Write the child's channel, up to the cut, as a mono WAV.

    This is the only audio the scoring engine ever sees from a call with
    practice on the end of it.  With no cut found the whole channel is written,
    unchanged, so a recording the cut could not read is still scored.
    """
    samples, sample_rate = load_audio(recording)
    if samples.shape[1] <= channel:
        picked = samples[:, 0]
    else:
        picked = samples[:, channel]

    if cut.practice_start is not None:
        last = min(int(round(cut.practice_start * sample_rate)), picked.size)
        picked = picked[:last]

    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(destination), picked.astype(np.float32), sample_rate, subtype="PCM_16")
    return destination


# ---------------------------------------------------------------------------
# Which words the call practises, and what the agent said it practised.
# ---------------------------------------------------------------------------


def words_worth_practising(
    report: Any,
    config: ScoringConfig,
    *,
    limit: int | None = None,
) -> list[str]:
    """The words a call would practise, from a scored reading of the same page.

    The wrong and skipped words, in the order they appear on the page, capped
    at ``max_practice_on_call``.  **Unsure words are never in this list**, for
    the same reason they are never in the teacher's: the app did not judge them,
    so practising one would be punishing a child for a bad phone line.

    This is not what the live agent uses - the agent compares what it hears
    against ``passage_text`` on the call itself, long before any of this runs -
    but it is what demo mode practises, and it is what the agent's list is
    compared against when both exist.
    """
    from .report import printed_word

    cap = config.max_practice_on_call if limit is None else limit
    out: list[str] = []
    seen: set[str] = set()
    for word in getattr(report, "words", []):
        if word.status not in (WordStatus.WRONG, WordStatus.SKIPPED):
            continue
        printed = printed_word(word.passage_word)
        if not printed or printed in seen:
            continue
        seen.add(printed)
        out.append(printed)
        if len(out) >= cap:
            break
    return out


def practised_words_from_variables(
    variables: dict[str, Any] | None,
    *,
    limit: int,
) -> list[str]:
    """Read the agent's ``practised_words`` output variable off a webhook.

    Sarvam fills an output variable after the call and posts it back as
    ``final_agent_variables`` (instant outbound) or ``output_agent_variables``
    (campaign); see ``agent/README.md``.  The docs do not fix what shape a
    non-enum output variable comes back in, so both a list and one comma- or
    space-separated string are accepted, and anything else is ignored rather
    than guessed at.

    The cap is applied here too: a reply longer than the agent was asked for is
    a reply the prompt was not followed on, and the teacher's page is not the
    place to find that out.
    """
    if not isinstance(variables, dict):
        return []
    raw = variables.get("practised_words")

    items: list[str]
    if isinstance(raw, (list, tuple)):
        items = [str(item) for item in raw]
    elif isinstance(raw, str):
        items = [piece for piece in raw.replace("\n", ",").split(",")]
        if len(items) == 1:
            items = items[0].split()
    else:
        return []

    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        word = item.strip().strip('"“”\'')
        if not word or word.lower() in {"none", "null", "-"}:
            continue
        if word in seen:
            continue
        seen.add(word)
        out.append(word)
        if len(out) >= limit:
            break
    return out

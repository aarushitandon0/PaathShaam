"""Words correct per minute, the measure NIPUN Bharat and PARAKH use.

Counted from the word timestamps, from the first spoken word to the last, so
the greeting and the handing over of the phone do not count against the child
(METHODOLOGY.md step 5).

Pure Python: the unit tests cover this directly with hand-made timestamps.
"""

from __future__ import annotations

from .config import ScoringConfig
from .models import SpokenWord, WordResult, WordStatus


def reading_span(spoken_words: list[SpokenWord]) -> tuple[float, float] | None:
    """The first spoken word's start and the last one's end, in seconds.

    Words without a timestamp are ignored. Returns None when no word has one.
    """
    starts = [w.start for w in spoken_words if w.start is not None]
    ends = [w.end for w in spoken_words if w.end is not None]
    if not starts:
        return None
    first = min(starts)
    # A word with a start but no end still marks where the reading reached, so
    # the last start counts as well as the last end.
    last = max(ends + starts) if ends else max(starts)
    return first, max(last, first)


def reading_seconds(spoken_words: list[SpokenWord]) -> float | None:
    """How long the child actually read for, not how long the call lasted."""
    span = reading_span(spoken_words)
    if span is None:
        return None
    return span[1] - span[0]


def words_correct_per_minute(
    word_results: list[WordResult],
    spoken_words: list[SpokenWord],
) -> float | None:
    """Words correct per minute over the child's reading time.

    Returns None when the reading is too short to measure, rather than a wild
    number from dividing by a fraction of a second.
    """
    seconds = reading_seconds(spoken_words)
    if seconds is None or seconds < 1.0:
        return None
    correct = sum(1 for w in word_results if w.status is WordStatus.CORRECT)
    return correct * 60.0 / seconds


def error_rate(word_results: list[WordResult]) -> float | None:
    """Share of judged words that were wrong or skipped.

    Unsure words are excluded from both halves: the app did not judge them, so
    they neither help nor hurt the child.
    """
    judged = [
        w
        for w in word_results
        if w.status in (WordStatus.CORRECT, WordStatus.WRONG, WordStatus.SKIPPED)
    ]
    if not judged:
        return None
    bad = sum(
        1 for w in judged if w.status in (WordStatus.WRONG, WordStatus.SKIPPED)
    )
    return bad / len(judged)


def assess_needs_help(
    word_results: list[WordResult],
    wcpm: float | None,
    config: ScoringConfig,
) -> tuple[bool, list[str]]:
    """Decide whether this child goes on tomorrow's list, and say why.

    Either reason is enough: reading too slowly, or getting too many words
    wrong. Both thresholds are configurable (METHODOLOGY.md step 6).
    """
    reasons: list[str] = []

    if wcpm is not None and wcpm < config.wcpm_target:
        reasons.append(
            f"{wcpm:.0f} words correct per minute, below the target of "
            f"{config.wcpm_target:.0f}"
        )

    rate = error_rate(word_results)
    if rate is not None and rate > config.max_error_rate:
        reasons.append(
            f"{rate:.0%} of words wrong or skipped, above the limit of "
            f"{config.max_error_rate:.0%}"
        )

    if wcpm is None and rate is None:
        reasons.append("nothing could be scored from this call")
        return True, reasons

    return bool(reasons), reasons

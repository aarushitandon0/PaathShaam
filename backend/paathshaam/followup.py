"""Did the practice work, and when does the teacher need to know?

The call now practises up to three hard words with the child at the end of each
evening (:mod:`paathshaam.practice`).  This module is the other half of that:
it watches what happens to a practised word on the child's *next* reading that
contains it, and it decides the one thing the teacher is told.

Three rules, and they are the whole of it:

1. **A practised word is judged by the next reading that contains it.**  Not by
   the same call - the practice happens after the page has been read, so
   tonight's practice is about tomorrow's reading - and not by a page the word
   is not printed on, which says nothing either way.
2. **Unsure never counts as still wrong.**  This is the same rule the per-word
   scoring follows (METHODOLOGY.md step 4).  A word the app would not judge is
   recorded as ``unsure`` and then skipped when deciding whether the practice
   worked, so a bad phone line can never put a child's word on the teacher's
   alert list.
3. **The teacher is alerted only when the help has had its chances.**  A word
   has to have been practised on at least ``practice_alert_evenings`` separate
   evenings (2 by default, configurable in ``config.py``) *and* still be marked
   wrong on the latest reading that judged it.  Below that, the call is still
   working on it and the teacher is not interrupted: that is what makes this a
   second teacher rather than one more thing on her list.

Everything that decides anything here is pure and takes plain data, so the
alert rule is unit tested with hand-made evenings, no database and no API key.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from typing import Any

from .config import ScoringConfig
from .models import WordStatus
from .normalize import normalize_word
from .store import (
    PRACTICE_CORRECT,
    PRACTICE_UNSURE,
    PRACTICE_WRONG,
    practised_rows_for_child,
    practised_rows_for_reading,
    save_practised_words,
    set_practice_outcome,
    waiting_practised_rows,
)

#: Which outcome a word result turns into.  A skipped word on a later reading is
#: the child leaving out a word they were practised on, which is the same thing
#: as getting it wrong for this purpose; unsure stays unsure.
OUTCOME_FOR_STATUS: dict[WordStatus, str] = {
    WordStatus.CORRECT: PRACTICE_CORRECT,
    WordStatus.WRONG: PRACTICE_WRONG,
    WordStatus.SKIPPED: PRACTICE_WRONG,
    WordStatus.UNSURE: PRACTICE_UNSURE,
}

#: The outcomes that are evidence.  ``unsure`` is deliberately not one of them.
JUDGED_OUTCOMES = (PRACTICE_CORRECT, PRACTICE_WRONG)


# ---------------------------------------------------------------------------
# The pure rules.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class WordHistory:
    """One word's whole story with one child, as the rules need to see it."""

    #: The word as printed on the page.
    word: str
    #: Its normalised form, which is what one evening is matched to another by.
    normalized: str
    #: How many separate evenings the call has practised it on.
    evenings: int
    #: What the readings after each practice made of it, oldest first.  Only
    #: ``correct``, ``wrong`` and ``unsure`` appear; a word still waiting for a
    #: reading contributes nothing.
    outcomes: list[str] = field(default_factory=list)

    @property
    def last_judged(self) -> str:
        """The most recent outcome that was evidence, or ``""`` when there is none.

        ``unsure`` is passed over rather than treated as an answer, which is
        rule 2: a word the app would not judge says nothing about whether the
        practice worked.
        """
        for outcome in reversed(self.outcomes):
            if outcome in JUDGED_OUTCOMES:
                return outcome
        return ""

    @property
    def improved(self) -> bool:
        """Whether the latest reading that judged this word got it right."""
        return self.last_judged == PRACTICE_CORRECT

    @property
    def still_wrong(self) -> bool:
        """Whether the latest reading that judged this word still got it wrong."""
        return self.last_judged == PRACTICE_WRONG

    def needs_alert(self, *, after_evenings: int) -> bool:
        """Rule 3: practised enough evenings, and still wrong on the last one."""
        return self.evenings >= after_evenings and self.still_wrong

    def to_dict(self) -> dict[str, Any]:
        return {
            "word": self.word,
            "evenings": self.evenings,
            "outcomes": self.outcomes,
            "last_judged": self.last_judged,
            "improved": self.improved,
            "still_wrong": self.still_wrong,
        }


def histories_from_rows(rows: list[Any]) -> list[WordHistory]:
    """Fold one child's practised-word rows into one history per word.

    ``rows`` are anything with ``normalized``, ``word``, ``run_id`` and
    ``outcome`` - the store's rows, or plain dicts in a test.  Two practices of
    the same word on the same evening count as one evening, because an evening
    is a reading and the alert rule counts readings the help was given on.
    """
    order: list[str] = []
    words: dict[str, str] = {}
    runs: dict[str, set[Any]] = {}
    outcomes: dict[str, list[str]] = {}

    for row in rows:
        normalized = str(_field(row, "normalized") or "").strip()
        if not normalized:
            continue
        if normalized not in words:
            order.append(normalized)
            words[normalized] = str(_field(row, "word") or normalized)
            runs[normalized] = set()
            outcomes[normalized] = []
        runs[normalized].add(_field(row, "run_id"))
        outcome = str(_field(row, "outcome") or "")
        if outcome in JUDGED_OUTCOMES or outcome == PRACTICE_UNSURE:
            outcomes[normalized].append(outcome)

    return [
        WordHistory(
            word=words[key],
            normalized=key,
            evenings=len(runs[key]),
            outcomes=outcomes[key],
        )
        for key in order
    ]


def alert_words(
    histories: list[WordHistory], *, after_evenings: int
) -> list[str]:
    """The exact words the teacher is alerted about, in page order."""
    return [h.word for h in histories if h.needs_alert(after_evenings=after_evenings)]


def improved_words(histories: list[WordHistory]) -> list[str]:
    """The words the practice has worked on so far."""
    return [h.word for h in histories if h.improved]


# ---------------------------------------------------------------------------
# Writing it down, and reading it back for the morning list.
# ---------------------------------------------------------------------------


def record_practised_words(
    connection: sqlite3.Connection,
    reading_id: int,
    words: list[str],
    *,
    source: str,
) -> int:
    """Store what one call practised, normalised for later matching."""
    pairs = [(word, normalize_word(word)) for word in words]
    return save_practised_words(connection, reading_id, pairs, source=source)


def record_practice_outcomes(
    connection: sqlite3.Connection,
    reading_id: int,
    report: Any,
) -> list[str]:
    """Judge this child's outstanding practised words against this reading.

    Called once, right after a reading is scored.  For every word this child
    was practised on that no later reading has covered yet, if tonight's page
    has that word on it, the word's status becomes the practice's outcome.
    A word that is not on tonight's page is left waiting, because an absent word
    is not evidence.

    Returns one line per word judged, for the run's notes.
    """
    row = connection.execute(
        "SELECT child_id FROM readings WHERE id = ?", (reading_id,)
    ).fetchone()
    if row is None:
        return []
    child_id = int(row["child_id"])

    # The best status this page gave each normalised word.  A word printed twice
    # is one word to the child, and reading it right once is reading it.
    best: dict[str, WordStatus] = {}
    rank = {
        WordStatus.CORRECT: 3,
        WordStatus.UNSURE: 2,
        WordStatus.WRONG: 1,
        WordStatus.SKIPPED: 0,
    }
    for word in getattr(report, "words", []):
        key = word.normalized or normalize_word(word.passage_word)
        if not key:
            continue
        current = best.get(key)
        if current is None or rank[word.status] > rank[current]:
            best[key] = word.status

    lines: list[str] = []
    for practised in waiting_practised_rows(
        connection, child_id, before_reading_id=reading_id
    ):
        status = best.get(practised["normalized"])
        if status is None:
            continue
        outcome = OUTCOME_FOR_STATUS[status]
        set_practice_outcome(
            connection,
            int(practised["id"]),
            outcome=outcome,
            outcome_reading_id=reading_id,
        )
        said = {
            PRACTICE_CORRECT: "read it correctly this time",
            PRACTICE_WRONG: "still did not read it",
            PRACTICE_UNSURE: "read it too unclearly to judge, so it does not "
            "count as still wrong",
        }[outcome]
        lines.append(f"practised “{practised['word']}”: {said}")
    return lines


@dataclass(frozen=True)
class PracticeSummary:
    """What the morning list shows about one child's practice."""

    #: The words last night's call practised, in the order it practised them.
    practised_last_night: list[str] = field(default_factory=list)
    #: Where last night's list came from: "agent", "simulated", "synthetic".
    source: str = ""
    #: Words the practice has worked on.
    improved: list[str] = field(default_factory=list)
    #: Words still wrong after enough evenings of practice.  The alert badge.
    alerts: list[str] = field(default_factory=list)
    #: Every word's story, for the child's own page.
    history: list[WordHistory] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "practised_words": self.practised_last_night,
            "practice_source": self.source,
            "improved_words": self.improved,
            "alert_words": self.alerts,
            "practice_history": [h.to_dict() for h in self.history],
        }


def practice_summary(
    connection: sqlite3.Connection,
    *,
    child_id: int,
    reading_id: int | None,
    config: ScoringConfig | None = None,
) -> PracticeSummary:
    """Everything the teacher's page says about one child's practice.

    ``reading_id`` is tonight's reading, which is the call that did last night's
    practising from the teacher's point of view: she reads the list in the
    morning, so "practised last night" is the practice on the call she is
    reading the results of.
    """
    config = config or ScoringConfig.from_env()

    tonight = (
        practised_rows_for_reading(connection, reading_id)
        if reading_id is not None
        else []
    )
    history = histories_from_rows(practised_rows_for_child(connection, child_id))

    return PracticeSummary(
        practised_last_night=[row["word"] for row in tonight],
        source=(tonight[0]["source"] if tonight else ""),
        improved=improved_words(history),
        alerts=alert_words(history, after_evenings=config.practice_alert_evenings),
        history=history,
    )


def _field(row: Any, name: str) -> Any:
    """Read one field off a sqlite row, a dict, or a small object."""
    if isinstance(row, dict):
        return row.get(name)
    try:
        return row[name]
    except (TypeError, KeyError, IndexError):
        return getattr(row, name, None)

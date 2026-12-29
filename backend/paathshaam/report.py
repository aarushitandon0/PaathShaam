"""The morning list: one row per child, worst first.

The teacher gets about five minutes with this page before the first bell, so it
answers one question - *who do I sit with today, and on which words* - and
orders itself to answer it from the top down.

Six statuses, and the order they sort in:

1. ``needs help`` - read, and below the target or over the error share.  The
   children she came to this page for.  Slowest reader first, because that is
   the child furthest behind.
2. ``unsure, listen again`` - read, but the app would not judge enough of the
   page to be fair about it: a bad line, a quiet child.  Not a result, and not
   nothing either, so it sits above the children who are fine.
3. ``read, but could not be scored`` - the call connected and the child read,
   and the reading was lost on our side afterwards: the recording would not
   download, the transcript would not come back.  Nothing to teach from either,
   but it is **not** the family's doing and she must not be told it was.
4. ``didn't pick up`` - nobody answered, so there was no reading tonight.
   Nothing to teach from, but she may want to send a note home.
5. ``on track`` - read at or above the target.  Nothing to do.
6. ``still waiting`` - the evening is not over for this child yet, usually
   because Sarvam has a retry still to come.

The words to practise are the wrong and skipped words, most often missed first.
A word the app was *unsure* about is never in that list: it was never a mistake.

Since the call started practising hard words with the child at the end of each
evening, every row carries three more things, and they are the point of the
whole feature:

* **practised last night** - the words the call itself said and had the child
  repeat.  Nothing for the teacher to do; it is there so she knows what the
  child has already been helped with.
* **improved after practice** - the practised words a later reading got right.
  This is the call doing her job for her.
* **an alert, with the exact word** - a word still read wrong after the call has
  practised it on at least ``practice_alert_evenings`` separate evenings.  This
  is the only one that asks anything of her, and it only appears once the help
  has had its chances (:mod:`paathshaam.followup`).

And since the call started asking whether any of the page reached the child,
every row carries two more, which are the other half of reading more and
remembering it:

* **understood today** - what the child made of the two questions the call asked
  about tonight's page: understood, partly, not, unsure, or skipped for time.
* **remembered yesterday** - what they made of the same story asked about again
  a day later, and again three evenings later, so she can see whether it stuck
  after a few days rather than only overnight.

Both are *unsure* rather than *not* whenever the app could not hear the answer,
which is the same rule every other number on this page follows, and both reach
her morning alerts only after **two evenings in a row** she could actually judge
(:mod:`paathshaam.comprehension`).
"""

from __future__ import annotations

import json
import sqlite3
import unicodedata
from dataclasses import dataclass, field
from typing import Any

from .comprehension import UnderstandingSummary, understanding_summary
from .config import ScoringConfig
from .followup import PracticeSummary, practice_summary
from .store import (
    READING_NOT_REACHED,
    READING_SCORED,
    READING_WAITING,
    Run,
    get_class,
    get_run,
    list_children,
    reading_for_child,
    reading_rows,
    word_rows,
)
from .transcript_reading import TRANSCRIPT_CONFIDENCE_NOTE, TRANSCRIPT_SOURCE

#: The six statuses, in the order they sort in.
NEEDS_HELP = "needs help"
LISTEN_AGAIN = "unsure, listen again"
COULD_NOT_SCORE = "read, but could not be scored"
NOT_REACHED = "didn't pick up"
ON_TRACK = "on track"
WAITING = "still waiting"

STATUS_ORDER = (
    NEEDS_HELP,
    LISTEN_AGAIN,
    COULD_NOT_SCORE,
    NOT_REACHED,
    ON_TRACK,
    WAITING,
)

#: Over this share of the page left unsure, the reading is not judged at all and
#: the teacher is asked to listen again rather than shown a number to trust.
MAX_UNSURE_SHARE = 0.35

#: How many words to practise to show.  More than this is not a list, it is a
#: lesson plan, and the page has to be readable in a minute.
MAX_PRACTICE_WORDS = 8


@dataclass
class ChildRow:
    """One line of the morning list."""

    child_id: int
    name: str
    status: str
    wcpm: float | None = None
    target: float = 60.0
    accuracy: float | None = None
    counts: dict[str, int] = field(default_factory=dict)
    practice_words: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    note: str = ""
    #: "recording" for a scored call, "transcript" for one scored from the
    #: call's transcript because no recording could be had, "simulated" for demo
    #: mode's stand-in.
    source: str = ""
    #: Set when the numbers on this row are less trustworthy than usual, with
    #: the reason in the teacher's own words.  A reading scored from the
    #: transcript rather than the recording always carries it.
    confidence: str = ""
    reading_id: int | None = None
    #: What the call practised with this child, and whether it worked.
    practice: PracticeSummary = field(default_factory=PracticeSummary)
    #: What the child made of the questions, tonight's and the recalls.
    understanding: UnderstandingSummary = field(
        default_factory=UnderstandingSummary
    )

    @property
    def unsure_share(self) -> float:
        total = self.counts.get("total") or 0
        return (self.counts.get("unsure") or 0) / total if total else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "child_id": self.child_id,
            "name": self.name,
            "status": self.status,
            "wcpm": None if self.wcpm is None else round(self.wcpm, 1),
            "target": self.target,
            "accuracy": None if self.accuracy is None else round(self.accuracy, 3),
            "counts": self.counts,
            "practice_words": self.practice_words,
            "reasons": self.reasons,
            "note": self.note,
            "source": self.source,
            "confidence": self.confidence,
            "reading_id": self.reading_id,
            "needs_help_first": self.status in (NEEDS_HELP, LISTEN_AGAIN),
            **self.practice.to_dict(),
            **self.understanding.to_dict(),
        }


def printed_word(word: str) -> str:
    """One word to put in front of a teacher: as printed, without the full stop.

    Not :func:`~paathshaam.normalize.normalize_word`, which is for the aligner:
    that one folds a nukta away and joins a hyphenated word, which is right for
    comparing and wrong for reading.  Here only the punctuation hanging off
    either end comes off, so "हैं।" is shown as "हैं" and "चिड़िया" keeps its
    nukta.
    """
    stripped = word.strip()
    while stripped and unicodedata.category(stripped[0]).startswith("P"):
        stripped = stripped[1:]
    while stripped and unicodedata.category(stripped[-1]).startswith("P"):
        stripped = stripped[:-1]
    return stripped or word.strip()


def practice_words(rows: list[sqlite3.Row], limit: int = MAX_PRACTICE_WORDS) -> list[str]:
    """The wrong and skipped words, most often missed first.

    Unsure words are deliberately absent: the app did not judge them, so asking
    a child to practise one would be punishing them for a bad phone line.
    Ties are broken by where the word first appears on the page, so the list is
    the same every time it is built.
    """
    counts: dict[str, int] = {}
    first_seen: dict[str, int] = {}
    for row in rows:
        if row["status"] not in ("wrong", "skipped"):
            continue
        word = printed_word(row["passage_word"])
        counts[word] = counts.get(word, 0) + 1
        first_seen.setdefault(word, row["word_index"])
    ordered = sorted(counts, key=lambda w: (-counts[w], first_seen[w]))
    return ordered[:limit]


def status_for(row: sqlite3.Row, counts: dict[str, int], config: ScoringConfig) -> str:
    """Which of the five statuses this reading is. Pure, so it is unit tested."""
    if row["status"] == READING_WAITING:
        return WAITING
    if row["status"] == READING_NOT_REACHED:
        # A call that connected is not a call nobody answered.  The child may
        # have picked up, handed the phone over and read the whole page, and
        # the reading been lost afterwards - the recording not downloadable,
        # the transcript not fetchable.  Telling the teacher "didn't pick up"
        # for that sends her after a family who did everything right, so the
        # two are different rows on her list.  Proven on the first real reading
        # call: the child read the page to the end and Sarvam then answered the
        # recording download with 404.
        if row["call_status"] == "connected":
            return COULD_NOT_SCORE
        return NOT_REACHED

    total = counts.get("total") or 0
    unsure = counts.get("unsure") or 0
    judged = (
        (counts.get("correct") or 0)
        + (counts.get("wrong") or 0)
        + (counts.get("skipped") or 0)
    )
    # Too much of the page unsure, or nothing judged at all: there is no fair
    # verdict here, so the app does not pretend to one.
    if total and (unsure / total > MAX_UNSURE_SHARE or judged == 0):
        return LISTEN_AGAIN
    if row["wcpm"] is None:
        # Scored, but no timing: the words are known and the speed is not.
        return LISTEN_AGAIN if row["needs_help"] else ON_TRACK
    return NEEDS_HELP if row["needs_help"] else ON_TRACK


def sort_key(row: ChildRow) -> tuple[int, float, str]:
    """"Needs help first": the slowest reader who needs help, at the top.

    Within a status, the lower the words correct per minute the higher the row,
    and a child with no number at all sorts above one with a number, because an
    unread page is less knowable than a slow one.  The name breaks ties, so the
    list never shuffles between two loads of the page.
    """
    rank = STATUS_ORDER.index(row.status) if row.status in STATUS_ORDER else 99
    speed = float("-inf") if row.wcpm is None else row.wcpm
    return (rank, speed, row.name.lower())


def build_rows(
    connection: sqlite3.Connection, run_id: int, config: ScoringConfig | None = None
) -> list[ChildRow]:
    """Every child of the run, as rows, needs-help first."""
    config = config or ScoringConfig.from_env()
    rows: list[ChildRow] = []

    for row in reading_rows(connection, run_id):
        counts = json.loads(row["counts_json"] or "{}")
        reading_id = int(row["id"])
        status = status_for(row, counts, config)
        words = (
            practice_words(word_rows(connection, reading_id))
            if row["status"] == READING_SCORED
            else []
        )
        rows.append(
            ChildRow(
                understanding=understanding_summary(
                    connection,
                    child_id=int(row["child_id"]),
                    reading_id=reading_id,
                    config=config,
                ),
                practice=practice_summary(
                    connection,
                    child_id=int(row["child_id"]),
                    reading_id=reading_id,
                    config=config,
                ),
                child_id=int(row["child_id"]),
                name=row["child_name"],
                status=status,
                wcpm=row["wcpm"],
                target=config.wcpm_target,
                accuracy=row["accuracy"],
                counts=counts,
                practice_words=words,
                reasons=json.loads(row["reasons_json"] or "[]"),
                note=row["not_reached_reason"] or "",
                source=row["source"],
                confidence=(
                    TRANSCRIPT_CONFIDENCE_NOTE
                    if row["source"] == TRANSCRIPT_SOURCE
                    else ""
                ),
                reading_id=reading_id,
            )
        )

    rows.sort(key=sort_key)
    return rows


def morning_report(
    connection: sqlite3.Connection, run_id: int, config: ScoringConfig | None = None
) -> dict[str, Any]:
    """The whole morning page for one run."""
    config = config or ScoringConfig.from_env()
    run = get_run(connection, run_id)
    school_class = get_class(connection, run.class_id)
    rows = build_rows(connection, run_id, config)

    counted = {status: 0 for status in STATUS_ORDER}
    for row in rows:
        counted[row.status] = counted.get(row.status, 0) + 1

    everyone = list_children(connection, run.class_id)
    on_list = {row.child_id for row in rows}
    not_called = [c.to_dict() for c in everyone if c.id not in on_list]

    return {
        "run": run.to_dict(),
        "class": school_class.to_dict(),
        "demo": run.demo,
        "target": config.wcpm_target,
        "rows": [row.to_dict() for row in rows],
        "counts": counted,
        "headline": headline(rows, school_class.label),
        "not_called": not_called,
        "notes": run.notes,
        # The children the evening practice has not worked for yet, with the
        # exact words.  The one thing on this page that asks her to do
        # something she would not otherwise have known to do.
        "alerts": [
            {"child_id": row.child_id, "name": row.name, "words": row.practice.alerts}
            for row in rows
            if row.practice.alerts
        ],
        "practice_alert_evenings": config.practice_alert_evenings,
        # The children the reading itself is not reaching: two evenings in a row
        # where the app could judge the answers and the story did not land. The
        # second thing on this page that asks her to do something, and like the
        # first it waits until the call has had its chances.
        "understanding_alerts": [
            {
                "child_id": row.child_id,
                "name": row.name,
                "evenings": row.understanding.not_understood_in_a_row,
                "questions": [
                    question.to_dict()
                    for question in row.understanding.today
                    if question.mark == "not"
                ],
            }
            for row in rows
            if row.understanding.alert
        ],
        "understanding_alert_evenings": config.understanding_alert_evenings,
    }


def headline(rows: list[ChildRow], class_label: str) -> str:
    """The one sentence at the top of the page."""
    if not rows:
        return f"No readings for {class_label} yet."
    needs = [r for r in rows if r.status == NEEDS_HELP]
    listen = [r for r in rows if r.status == LISTEN_AGAIN]
    waiting = [r for r in rows if r.status == WAITING]

    if waiting and not needs and not listen:
        return f"{len(waiting)} of {len(rows)} children are still being called."
    if not needs and not listen:
        return f"Every child who read is on track. Nothing to do for {class_label}."

    parts = []
    if needs:
        names = ", ".join(r.name for r in needs[:3])
        more = f" and {len(needs) - 3} more" if len(needs) > 3 else ""
        parts.append(f"{len(needs)} need help today: {names}{more}")
    if listen:
        parts.append(f"{len(listen)} to listen to again")
    if waiting:
        parts.append(f"{len(waiting)} still being called")
    return ". ".join(parts) + "."


def child_detail(
    connection: sqlite3.Connection,
    run_id: int,
    child_id: int,
    config: ScoringConfig | None = None,
) -> dict[str, Any]:
    """Tonight's page for one child, every word marked.

    The words come back in printed order with the status the scoring engine gave
    each one, which is what the page colours green, red, grey or strikes
    through.
    """
    config = config or ScoringConfig.from_env()
    run: Run = get_run(connection, run_id)
    row = reading_for_child(connection, run_id, child_id)
    if row is None:
        raise KeyError(f"child {child_id} has no reading in run {run_id}")

    counts = json.loads(row["counts_json"] or "{}")
    reading_id = int(row["id"])
    words = [
        {
            "index": word["word_index"],
            "word": word["passage_word"],
            "status": word["status"],
            "heard": word["heard"],
            "similarity": (
                None if word["similarity"] is None else round(word["similarity"], 2)
            ),
            "reason": word["reason"],
        }
        for word in word_rows(connection, reading_id)
    ]

    return {
        "run": run.to_dict(),
        "child": {"id": child_id, "name": row["child_name"]},
        "status": status_for(row, counts, config),
        "wcpm": row["wcpm"],
        "target": config.wcpm_target,
        "accuracy": row["accuracy"],
        "reading_seconds": row["reading_seconds"],
        "counts": counts,
        "reasons": json.loads(row["reasons_json"] or "[]"),
        "notes": json.loads(row["notes_json"] or "[]"),
        "note": row["not_reached_reason"] or "",
        "source": row["source"],
        "demo": run.demo,
        "words": words,
        "practice_words": practice_words(word_rows(connection, reading_id)),
        **practice_summary(
            connection, child_id=child_id, reading_id=reading_id, config=config
        ).to_dict(),
        **understanding_summary(
            connection, child_id=child_id, reading_id=reading_id, config=config
        ).to_dict(),
    }

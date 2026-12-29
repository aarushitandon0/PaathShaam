"""Demo mode: the whole flow with nobody's phone ringing.

Turned on with ``PAATHSHAAM_DEMO=1`` in ``.env``, or the ``--demo`` flag.  It
exists for one reason: the demo video has to be recordable before a real phone
number is approved for outbound calls, and a hackathon deadline does not wait
for a telecom approval.

A demo run goes through exactly the same code as a real one - the same consent
filter, the same approval gate, the same store, the same screens.  Only the two
things that touch the outside world are swapped:

* **No call is placed.**  :class:`DemoScheduler` never builds a Voice Agents
  request at all, so there is no number to get wrong.
* **The reading comes from a file, not a phone.**  If
  ``recordings/demo/<child>.wav`` exists, it is scored by the real engine, which
  is the honest demo: real Saaras, real alignment, real words correct per
  minute, over a recording of a real child reading.  If it does not, a
  **simulated** reading is produced from the passage itself, so the screens have
  something to show with no API key at all.

Every demo reading is stored with its ``source`` - ``recording`` or
``simulated`` - the run carries ``demo = 1``, and both are shown on the screens
in plain words.  Nothing in this module can produce a row that looks like a real
call, which is the only way a demo is worth anything.
"""

from __future__ import annotations

import os
import random
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .comprehension import recall_for_child
from .config import REPO_ROOT, ScoringConfig, load_env
from .followup import record_practice_outcomes, record_practised_words
from .models import ReadingReport, WordResult, WordStatus
from .normalize import normalize_word, split_words
from .practice import words_worth_practising
from .store import (
    ASKED_TODAY,
    MARK_SOURCE_SIMULATED,
    NOT_UNDERSTOOD,
    PARTLY,
    PRACTICE_SOURCE_SIMULATED,
    PRACTICE_SOURCE_SYNTHETIC,
    UNDERSTANDING_UNSURE,
    UNDERSTOOD,
    Child,
    Run,
    SchoolClass,
    finish_run_if_complete,
    question_rows,
    save_not_reached,
    save_question_result,
    save_score,
    start_reading,
)

#: Where a saved reading goes, so demo mode can score a real recording.
#: ``recordings/`` is git-ignored: a child's voice is never committed.
DEMO_RECORDINGS_DIR = REPO_ROOT / "recordings" / "demo"

#: The sources a demo reading can have.  ``synthetic`` is the labelled test
#: reading in :mod:`paathshaam.synthetic` - Bulbul reading a corrupted copy of
#: the page with four mistakes planted in it - scored by the real engine and
#: never shown as a real child.
SOURCE_RECORDING = "recording"
SOURCE_SIMULATED = "simulated"


def demo_mode_on() -> bool:
    """Whether ``PAATHSHAAM_DEMO`` is set."""
    load_env()
    return os.environ.get("PAATHSHAAM_DEMO", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def recording_for(child_name: str, directory: Path = DEMO_RECORDINGS_DIR) -> Path | None:
    """A saved recording of this child reading, if there is one.

    ``Aarav`` matches ``aarav.wav``, ``aarav.mp3`` and so on, so the owner can
    drop a recording in without renaming anything.
    """
    slug = child_name.strip().lower().replace(" ", "_")
    if not slug:
        return None
    for suffix in (".wav", ".mp3", ".flac", ".ogg", ".opus", ".m4a"):
        candidate = directory / f"{slug}{suffix}"
        if candidate.exists():
            return candidate
    return None


# ---------------------------------------------------------------------------
# The simulated reading, for when there is no recording and no key.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SimulatedReader:
    """How one made-up child reads, so a demo class is not four identical rows."""

    #: Words correct per minute this child reads at.
    wcpm: float
    #: Share of the page they get wrong, skip, or that the app will not judge.
    wrong_rate: float
    skip_rate: float
    unsure_rate: float
    #: Set when this child's phone is not answered at all.
    not_reached: str = ""


#: A class the teacher would recognise: two children on track, one who needs
#: help, and one nobody answered.  The names are the seeded demo class's.
SIMULATED_READERS: dict[str, SimulatedReader] = {
    "aarav": SimulatedReader(wcpm=38.0, wrong_rate=0.11, skip_rate=0.05, unsure_rate=0.06),
    # The child who shows what a good evening looks like: she reads the page
    # cleanly, a word or two gets away from her, and the app judged every word
    # on the page.  Her ``unsure_rate`` is deliberately zero - the fairness rule
    # is shown on Aarav's and Kabir's pages instead, and one page with no grey
    # on it is what tells a teacher that grey means "not judged" rather than
    # "normal".
    "diya": SimulatedReader(wcpm=72.0, wrong_rate=0.055, skip_rate=0.0, unsure_rate=0.0),
    "kabir": SimulatedReader(wcpm=64.0, wrong_rate=0.05, skip_rate=0.02, unsure_rate=0.05),
    "meera": SimulatedReader(
        wcpm=0.0, wrong_rate=0.0, skip_rate=0.0, unsure_rate=0.0,
        not_reached="nobody answered",
    ),
}

#: Any child not in that table reads like this.
DEFAULT_READER = SimulatedReader(
    wcpm=55.0, wrong_rate=0.06, skip_rate=0.02, unsure_rate=0.05
)


def reader_for(child_name: str) -> SimulatedReader:
    return SIMULATED_READERS.get(child_name.strip().lower(), DEFAULT_READER)


def practise_after_demo_reading(
    connection: sqlite3.Connection,
    reading_id: int,
    report: ReadingReport,
    config: ScoringConfig,
    *,
    source: str = PRACTICE_SOURCE_SIMULATED,
) -> list[str]:
    """Stand in for the practice at the end of a demo call.

    On a real call the agent chooses the words itself, live, from
    ``passage_text``, and posts them back as the ``practised_words`` output
    variable.  There is no agent in demo mode, so the words are taken from the
    reading that has just been scored - the wrong and skipped ones, never the
    unsure ones, capped at ``max_practice_on_call`` - which is the closest a
    demo can honestly get.  Every row is stored as ``simulated`` (or
    ``synthetic``) and is never shown as something an agent said.

    The earlier evenings' practised words are judged against this reading first,
    exactly as they are after a real call.
    """
    notes = record_practice_outcomes(connection, reading_id, report)
    words = words_worth_practising(report, config)
    if words:
        record_practised_words(connection, reading_id, words, source=source)
        notes.append(
            "the call practised " + ", ".join(f"“{w}”" for w in words)
        )
    return notes


#: How each made-up child answers the questions, when there is no call and no
#: child to answer them.  One for each simulated reader, chosen to show the
#: teacher's page doing all four things at once: a child who followed the story,
#: one who got half of it, one the app would not judge, and - on two evenings
#: running - one the reading is not reaching at all.
#:
#: Every row these produce is stored with the mark source ``simulated`` and is
#: labelled on every screen it appears on.  No child answered any of them.
SIMULATED_ANSWERS: dict[str, tuple[str, ...]] = {
    # The child the morning list exists for. He reads slowly *and* the story is
    # not reaching him, two evenings running, which is the one thing on that
    # page that asks the teacher to do something she would not otherwise know
    # to do.
    "aarav": (NOT_UNDERSTOOD, NOT_UNDERSTOOD),
    "diya": (UNDERSTOOD, UNDERSTOOD),
    # One understood and one the app would not judge, which is understood: an
    # unsure answer is passed over, never counted against a child.
    "kabir": (UNDERSTOOD, UNDERSTANDING_UNSURE),
    "meera": (),
}

#: Anybody not in that table answers like this.
DEFAULT_ANSWERS = (UNDERSTOOD, PARTLY)

#: The one line the teacher reads under each simulated mark.  Nothing a child
#: said, because no child said anything: these say what the mark means.
SIMULATED_REASONS = {
    UNDERSTOOD: "simulated: the answer carried what the page says",
    PARTLY: "simulated: part of the answer came through",
    NOT_UNDERSTOOD: "simulated: the answer did not carry what the page says",
    UNDERSTANDING_UNSURE: (
        "simulated: the answer was too unclear to judge, so it is not counted "
        "as a wrong answer"
    ),
}


def answers_for(child_name: str) -> tuple[str, ...]:
    return SIMULATED_ANSWERS.get(child_name.strip().lower(), DEFAULT_ANSWERS)


def answer_after_demo_reading(
    connection: sqlite3.Connection,
    reading_id: int,
    run: Run,
    child: Child,
    config: ScoringConfig,
) -> list[str]:
    """Stand in for the questions at the end of a demo call.

    On a real call the agent asks tonight's two questions, the child answers, and
    the answers are marked after the call against the transcript.  There is no
    agent and no child in demo mode, so the marks are made up per child from
    :data:`SIMULATED_ANSWERS` - and every one of them is stored as
    ``simulated``, so no screen can show a made-up mark as something a child
    answered.

    The recall question is included exactly as a real call would include it: if
    this child read a page with questions on it one or three evenings ago, the
    demo opens by asking about that story too, and the mark goes on the same
    row the teacher's page reads "remembered yesterday" off.
    """
    rows = question_rows(connection, run.id)
    if not rows:
        return []

    marks = answers_for(child.name)
    if not marks:
        return []

    notes: list[str] = []
    for position, row in enumerate(rows):
        mark = marks[position % len(marks)]
        save_question_result(
            connection,
            reading_id=reading_id,
            question_id=int(row["id"]),
            mark=mark,
            reason=SIMULATED_REASONS[mark],
            asked_on=ASKED_TODAY,
            source=MARK_SOURCE_SIMULATED,
        )
    notes.append(
        "the call asked "
        f"{len(rows)} questions about page {run.page}: "
        + ", ".join(marks[position % len(marks)] for position in range(len(rows)))
    )

    recall = recall_for_child(
        connection, child_id=child.id, run_id=run.id, config=config
    )
    if recall is not None:
        pick, _question = recall
        recall_rows = question_rows(connection, pick.run_id)
        if recall_rows:
            # A story is remembered a shade less well than it was understood on
            # the night, which is what a demo of spaced recall has to be able to
            # show: the point of asking again is that some of it fades.
            faded = {
                UNDERSTOOD: UNDERSTOOD if pick.days_ago == 1 else PARTLY,
                PARTLY: PARTLY if pick.days_ago == 1 else NOT_UNDERSTOOD,
                NOT_UNDERSTOOD: NOT_UNDERSTOOD,
                UNDERSTANDING_UNSURE: UNDERSTANDING_UNSURE,
            }[marks[0]]
            save_question_result(
                connection,
                reading_id=reading_id,
                question_id=int(recall_rows[0]["id"]),
                mark=faded,
                reason=SIMULATED_REASONS[faded],
                asked_on=pick.asked_on,
                source=MARK_SOURCE_SIMULATED,
            )
            notes.append(
                f"the call opened by asking about page {pick.page}, read "
                f"{pick.days_ago} evening(s) ago: {faded}"
            )
    return notes


def _misheard(word: str, rng: random.Random) -> str:
    """A plausible mishearing: one letter changed, the way a phone line does it."""
    if len(word) < 2:
        return word
    index = rng.randrange(len(word))
    swaps = "ािीुूेैोौंअआइईउऊएऐओऔ"
    return word[:index] + rng.choice(swaps) + word[index + 1 :]


def _guarantee_one_unsure(
    results: list[WordResult], reader: SimulatedReader, spelling: random.Random
) -> None:
    """Make sure a simulated page shows the unsure rule at least once.

    The "unsure" verdict is the fairness rule this whole app turns on - a child
    is never marked wrong on a word the app may have misheard - so a demo that
    happened to roll no unsure words would hide the one thing worth showing.
    The longest word on the page is the one a phone line is most likely to
    mangle, so that is the one promoted, and only ever from *correct*: this
    never takes a mistake off a child's page and calls it a bad line.
    """
    if reader.unsure_rate <= 0:
        return
    if any(r.status is WordStatus.UNSURE for r in results):
        return
    candidates = [r for r in results if r.status is WordStatus.CORRECT]
    if not candidates:
        return
    chosen = max(candidates, key=lambda r: (len(r.normalized), -r.index))
    chosen.status = WordStatus.UNSURE
    chosen.heard = _misheard(chosen.normalized, spelling)
    chosen.similarity = 0.72
    chosen.reason = "simulated: too close to call, so never marked wrong"


def simulate_reading(
    passage_text: str,
    child_name: str,
    language_code: str,
    config: ScoringConfig,
    *,
    variation: str = "",
) -> ReadingReport:
    """Make up one child's reading of this page, the same way every time.

    Seeded on the child's name and the page, so a demo recorded twice shows the
    same numbers and the teacher's list does not shuffle between takes.

    ``variation`` is added to the seed when the same child reads the same page
    on more than one evening, which is what the demo's earlier evenings are:
    without it every evening would come out word for word identical and no word
    could ever be shown improving.  Tonight's reading is built with no variation
    at all, so the figures on the demo's morning list are the ones they have
    always been.
    """
    words = split_words(passage_text)
    if not words:
        raise ValueError("the passage has no words in it")

    reader = reader_for(child_name)
    seed = f"{child_name.lower()}|{len(words)}|{passage_text[:40]}"
    if variation:
        seed = f"{seed}|{variation}"
    # Two streams, not one: if the mishearings drew from the same generator as
    # the statuses, spelling a wrong word would shift every later word's roll,
    # and one child's page could come out with no unsure words at all.
    rng = random.Random(seed)
    spelling = random.Random(f"{seed}|spelling")

    results: list[WordResult] = []
    for index, word in enumerate(words):
        roll = rng.random()
        normalized = normalize_word(word)
        if roll < reader.wrong_rate:
            heard = _misheard(normalized, spelling)
            results.append(
                WordResult(
                    index=index,
                    passage_word=word,
                    normalized=normalized,
                    status=WordStatus.WRONG,
                    heard=heard,
                    similarity=0.45,
                    reason="simulated: the child said a different word",
                )
            )
        elif roll < reader.wrong_rate + reader.skip_rate:
            results.append(
                WordResult(
                    index=index,
                    passage_word=word,
                    normalized=normalized,
                    status=WordStatus.SKIPPED,
                    reason="simulated: the child left this word out",
                )
            )
        elif roll < reader.wrong_rate + reader.skip_rate + reader.unsure_rate:
            results.append(
                WordResult(
                    index=index,
                    passage_word=word,
                    normalized=normalized,
                    status=WordStatus.UNSURE,
                    heard=_misheard(normalized, spelling),
                    similarity=0.72,
                    reason="simulated: too close to call, so never marked wrong",
                )
            )
        else:
            results.append(
                WordResult(
                    index=index,
                    passage_word=word,
                    normalized=normalized,
                    status=WordStatus.CORRECT,
                    heard=normalized,
                    similarity=1.0,
                    reason="simulated: the child said this word",
                )
            )

    _guarantee_one_unsure(results, reader, spelling)

    correct = sum(1 for r in results if r.status is WordStatus.CORRECT)
    seconds = (correct / reader.wcpm) * 60.0 if reader.wcpm > 0 else None

    report = ReadingReport(
        language_code=language_code,
        words=results,
        wcpm=reader.wcpm or None,
        reading_seconds=seconds,
        thresholds=config.as_dict(),
        notes=[
            "DEMO MODE: this reading was not spoken by a child. It is made up "
            "from the page itself so the screens have something to show, and it "
            "is marked 'simulated' everywhere it appears.",
        ],
    )
    _apply_needs_help(report, config)
    return report


def _apply_needs_help(report: ReadingReport, config: ScoringConfig) -> None:
    """The same two rules the real scorer uses: speed, and share of errors."""
    reasons: list[str] = []
    if report.wcpm is not None and report.wcpm < config.wcpm_target:
        reasons.append(
            f"{report.wcpm:.0f} words correct per minute, below the target of "
            f"{config.wcpm_target:.0f}"
        )
    counts = report.counts
    judged = counts["correct"] + counts["wrong"] + counts["skipped"]
    if judged:
        error_rate = (counts["wrong"] + counts["skipped"]) / judged
        if error_rate > config.max_error_rate:
            reasons.append(
                f"{error_rate:.0%} of the words judged were wrong or skipped, "
                f"above {config.max_error_rate:.0%}"
            )
    report.needs_help_reasons = reasons
    report.needs_help = bool(reasons)


# ---------------------------------------------------------------------------
# The scheduler.
# ---------------------------------------------------------------------------


@dataclass
class DemoScheduler:
    """Schedules tonight's "calls" without a telephone anywhere near it.

    It opens the same reading rows a real run does - through the same consent
    gate - and then scores each child straight away, so the morning report is
    ready while the demo is still being recorded.
    """

    config: ScoringConfig
    recordings_dir: Path = DEMO_RECORDINGS_DIR
    #: Set false to leave the readings waiting, to film the "calls are going
    #: out" state before filling the report in.
    score_now: bool = True
    client: Any | None = None
    mode: str = "demo"
    #: Demo mode rings nothing and waits for nothing, so a planned time that has
    #: already passed does not stop it.
    dials_at_the_planned_time: bool = False
    #: Set when this run is one of the demo's *earlier* evenings, so the same
    #: child reading the same page does not read it identically every night.
    #: Empty for tonight, which keeps tonight's numbers exactly as they were.
    variation: str = ""
    notes: list[str] = field(default_factory=list)

    def schedule(
        self,
        connection: sqlite3.Connection,
        run: Run,
        school_class: SchoolClass,
        children: list[Child],
    ) -> Any:
        from .calls import ScheduleResult  # avoids a cycle at import time

        notes = [
            "DEMO MODE: no call was placed and no number was dialled. "
            f"{len(children)} children were scheduled exactly as a real run "
            "would schedule them.",
        ]
        for child in children:
            start_reading(connection, run_id=run.id, child_id=child.id)
        if self.score_now:
            for child in children:
                notes.append(self.fill_in(connection, run, child))
        finish_run_if_complete(connection, run.id)

        return ScheduleResult(
            run_id=run.id,
            mode=self.mode,
            scheduled=len(children),
            notes=notes,
        )

    def fill_in(
        self, connection: sqlite3.Connection, run: Run, child: Child
    ) -> str:
        """Produce one child's reading: from a saved recording, or simulated."""
        row = connection.execute(
            "SELECT id FROM readings WHERE run_id = ? AND child_id = ?",
            (run.id, child.id),
        ).fetchone()
        if row is None:
            return f"{child.name}: no reading row to fill in"
        reading_id = int(row["id"])

        synthetic = self._synthetic_reading(connection, run, child, reading_id)
        if synthetic is not None:
            return synthetic

        recording = recording_for(child.name, self.recordings_dir)
        if recording is not None:
            return self._score_saved_recording(
                connection, run, child, reading_id, recording
            )

        reader = reader_for(child.name)
        if reader.not_reached:
            save_not_reached(
                connection,
                reading_id,
                reason=f"DEMO MODE: {reader.not_reached}",
                call_status="no_answer",
            )
            return f"{child.name}: demo - {reader.not_reached}"

        report = simulate_reading(
            run.passage_text,
            child.name,
            run.language_code,
            self.config,
            variation=self.variation,
        )
        save_score(
            connection,
            reading_id,
            report,
            call_status="connected",
            source=SOURCE_SIMULATED,
        )
        practised = practise_after_demo_reading(
            connection, reading_id, report, self.config
        )
        asked = answer_after_demo_reading(
            connection, reading_id, run, child, self.config
        )
        said = f"{child.name}: simulated at {report.wcpm:.0f} wcpm"
        extra = [*practised, *asked]
        return "; ".join([said, *extra]) if extra else said

    def _synthetic_reading(
        self, connection: sqlite3.Connection, run: Run, child: Child, reading_id: int
    ) -> str | None:
        """Put the labelled synthetic test reading on one child's row.

        The reading was scored once by the real engine, by
        ``scripts/make_synthetic_reading.py``, and the score was saved beside
        the audio.  That saved score is what is read here, so rebuilding the
        demo needs no API key and costs nothing - and so the figures on the
        screens are the ones that were actually measured, not a fresh run that
        might disagree with the marking in ``synthetic_check.json``.

        Returns ``None`` when this is not the synthetic child, or when the
        audio or its score is missing, so the child falls through to a
        simulated reading as before.
        """
        from .synthetic import (
            SOURCE_SYNTHETIC,
            SYNTHETIC_LABEL,
            SYNTHETIC_FOR_CHILD,
            SYNTHETIC_PASSAGE,
            SYNTHETIC_WAV,
            load_cached_report,
        )

        if child.name.strip().lower() != SYNTHETIC_FOR_CHILD:
            return None
        if not SYNTHETIC_WAV.exists():
            return None
        # It is a reading of one particular page, word for word. On a run of any
        # other page its words would sit under the wrong heading and the morning
        # list would be showing a reading of a page nobody read, so this child
        # falls through to a simulated reading of tonight's own page instead.
        if SYNTHETIC_PASSAGE.exists():
            printed = SYNTHETIC_PASSAGE.read_text(encoding="utf-8").strip()
            if normalize_word(printed[:40]) != normalize_word(
                run.passage_text.strip()[:40]
            ):
                return None
        payload = load_cached_report()
        if payload is None:
            return None

        report = ReadingReport.from_dict(payload)
        report.notes.append(
            f"DEMO MODE: this row is the {SYNTHETIC_LABEL}. No child read it: "
            "it is Bulbul reading a deliberately corrupted copy of the page, "
            "and it is on the list to show what the engine does with mistakes "
            "that were written down before the audio was made."
        )
        save_score(
            connection,
            reading_id,
            report,
            call_status="connected",
            source=SOURCE_SYNTHETIC,
        )
        # The synthetic reading is audio, not an agent, so there is no
        # practised_words variable to read: the words are taken from what the
        # engine marked, and stored as "synthetic" so nothing claims an agent
        # said them.
        practise_after_demo_reading(
            connection,
            reading_id,
            report,
            self.config,
            source=PRACTICE_SOURCE_SYNTHETIC,
        )
        answer_after_demo_reading(connection, reading_id, run, child, self.config)
        wcpm = "no timing" if report.wcpm is None else f"{report.wcpm:.0f} wcpm"
        return f"{child.name}: {SYNTHETIC_LABEL}, {wcpm}"

    def _score_saved_recording(
        self,
        connection: sqlite3.Connection,
        run: Run,
        child: Child,
        reading_id: int,
        recording: Path,
    ) -> str:
        """Score a real recording with the real engine. Needs SARVAM_API_KEY."""
        import shutil
        import tempfile

        from .calls import score_recording

        work_dir = Path(tempfile.mkdtemp(prefix="paathshaam_demo_"))
        try:
            report, _channels = score_recording(
                recording,
                run.passage_text,
                run.language_code,
                self.config,
                work_dir,
                client=self.client,
            )
            report.notes.append(
                f"DEMO MODE: scored from the saved recording {recording.name}, "
                "not from a call placed tonight."
            )
            save_score(
                connection,
                reading_id,
                report,
                call_status="connected",
                source=SOURCE_RECORDING,
            )
            practise_after_demo_reading(
                connection, reading_id, report, self.config
            )
            answer_after_demo_reading(
                connection, reading_id, run, child, self.config
            )
            wcpm = "no timing" if report.wcpm is None else f"{report.wcpm:.0f} wcpm"
            return f"{child.name}: scored from {recording.name}, {wcpm}"
        except Exception as exc:  # noqa: BLE001 - a demo must not die on one child
            save_not_reached(
                connection,
                reading_id,
                reason=(
                    f"DEMO MODE: {recording.name} could not be scored ({exc}). "
                    "A saved recording needs SARVAM_API_KEY, because it is "
                    "scored by the real engine."
                ),
                call_status="connected",
            )
            return f"{child.name}: {recording.name} could not be scored ({exc})"
        finally:
            # The work directory holds copies of the child's voice; the owner's
            # own file in recordings/demo/ is theirs and is left alone.
            shutil.rmtree(work_dir, ignore_errors=True)

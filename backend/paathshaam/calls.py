"""Tonight's calls: the approval gate, the scheduling, and scoring what comes back.

The gate is the whole point of this module, and it is two locks, not one:

1. **Nothing is scheduled until the teacher approves.**  :func:`schedule_tonight`
   calls :func:`paathshaam.store.check_run_approvable`, which refuses a run that
   is already approved, so the button cannot place two rounds of calls to the
   same families.  The approval itself is written only once the scheduler has
   succeeded: a run whose campaign Sarvam refused stays a draft she can approve
   again, rather than sitting there marked approved with nothing behind it.
2. **Only consented children are ever dialled.**  The list of numbers comes from
   :func:`paathshaam.store.children_to_call`, and every reading is opened
   through :func:`paathshaam.store.start_reading`, which checks consent again.
3. **Anyone who says "stop" is never called again.**  :func:`stop_if_asked`
   reads every finished call for it, consent call or reading, and stops the
   whole number.

Two ways to place the calls, chosen by what the workspace actually has:

* :class:`CampaignScheduler` - one Sarvam campaign for the class, with one
  cohort of consented children.  Sarvam handles the dialling rate and the
  retries for a busy or unanswered line, and starts the campaign itself when the
  teacher's time arrives.  This is the right shape for a class of forty.
* :class:`InstantScheduler` - a loop of instant outbound calls, which go out
  immediately rather than at the teacher's time, with no retries.  The fallback
  for a workspace where campaigns are not enabled, and the honest answer when
  the owner asks what a four-child demo did.

Both end the same way: a webhook arrives, the child's channel of the recording
is scored by the existing engine, the scores and word results are saved, and
**the audio is deleted**.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from .audio import AudioError
from .campaign import (
    ALLOWED_END_TIME,
    ALLOWED_START_TIME,
    CampaignCall,
    CampaignOutcome,
    add_cohort,
    create_campaign,
    describe_cohort_result,
    inside_allowed_hours,
    start_has_passed,
)
from .comprehension import record_answers, recall_for_child
from .config import ScoringConfig
from .consent import asked_to_stop
from .followup import record_practice_outcomes, record_practised_words
from .models import ReadingReport
from .normalize import call_language_name
from .practice import (
    find_cut,
    practised_words_from_variables,
    write_reading_only,
)
from .store import (
    PRACTICE_SOURCE_AGENT,
    question_rows,
    Child,
    Run,
    SchoolClass,
    add_run_note,
    approve_run,
    check_run_approvable,
    children_to_call,
    finish_run_if_complete,
    get_child,
    get_class,
    get_run,
    reading_for_child,
    save_not_reached,
    save_score,
    start_reading,
    stop_number,
)
from .transcript_reading import TRANSCRIPT_SOURCE, score_from_transcript
from .voice_agent import (
    CallOutcome,
    VoiceAgentConfig,
    VoiceAgentError,
    download_recording,
    fetch_transcript,
    place_reading_call,
)


class StartTimePassed(RuntimeError):
    """Approve was pressed after the time the run was planned to call at.

    A campaign is created in ``scheduled`` status and starts itself when
    ``start_timestamp`` is reached; there is no documented "start now".  So
    approving a 7 pm run at 7:05 would create a campaign that has already missed
    its own start and will never dial anybody.

    Nothing is created when this is raised.  The teacher is asked instead: start
    now, or move tonight to a time she picks.
    """

    def __init__(self, planned_for: datetime):
        super().__init__(
            f"tonight's calls were planned for "
            f"{planned_for.strftime('%H:%M on %d %b %Y')}, which has passed. "
            "A Sarvam campaign starts itself at the time it was given and "
            "cannot be given one in the past, so nothing was scheduled: start "
            "now, or pick a new time."
        )
        self.planned_for = planned_for


@dataclass
class ScheduleResult:
    """What approving a run actually did."""

    run_id: int
    #: "campaign", "instant" or "demo".
    mode: str
    #: How many children were scheduled. Only consented children are counted,
    #: because only consented children are ever in the list.
    scheduled: int
    campaign_id: str | None = None
    cohort_id: str | None = None
    #: Which child got which attempt, when the mode produces one per child.
    attempts: dict[int, str] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    #: Anything the owner has to do in the Sarvam dashboard by hand before this
    #: works for real.  Non-empty means "this stopped here on purpose".
    dashboard_steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "mode": self.mode,
            "scheduled": self.scheduled,
            "campaign_id": self.campaign_id,
            "cohort_id": self.cohort_id,
            "notes": self.notes,
            "dashboard_steps": self.dashboard_steps,
        }


#: The agent's input variables for tonight's questions, in the order the call
#: asks them: ``(the question, the answer the page gives)``.  These names are
#: the ones in ``agent/reading_agent.yaml`` and have to match it exactly.
QUESTION_VARIABLES = (
    ("question_1", "question_1_answer"),
    ("question_2", "question_2_answer"),
)

#: The variables that are left out of a call entirely when they are empty, so
#: the agent skips that part of the conversation rather than asking a child a
#: blank question.  Everything else always goes, as it always did.
OPTIONAL_VARIABLES = frozenset(
    {name for pair in QUESTION_VARIABLES for name in pair}
    | {"recall_question", "recall_answer", "recall_page"}
)


def agent_variables_for(
    child: Child,
    run: Run,
    school_class: SchoolClass,
    *,
    questions: list[Any] | None = None,
    recall: Any | None = None,
) -> dict[str, str]:
    """The per-call detail the agent's prompt reads out to this family.

    The same variable names ``call_one`` uses, so one agent config serves both a
    single test call and a whole class.

    ``passage_text`` is tonight's page itself, straight off the run, which is the
    very same text the scoring engine later aligns the child's reading against.
    The agent needs it to practise the hard words at the end of the call: it is
    the only thing on the call that knows what the child was meant to say.  It
    is the printed page and nothing else - no score, no history, nothing another
    child said.

    ``questions`` are tonight's two questions and the answers the page gives,
    which the agent asks after the practice to find out whether any of the page
    reached the child.  ``recall`` is one question about a story this child read
    on an earlier evening, which the call opens with *before* tonight's reading,
    so the teacher can see whether a story stuck after a day and after three.

    Both are left out of the call entirely when there is nothing to send, rather
    than sent empty, so the agent skips that part of the conversation instead of
    asking a child a blank question.  Neither carries anything any child ever
    said: a question and its expected answer are written from the printed page.
    """
    variables = {
        "child_name": child.name,
        "teacher_name": school_class.teacher_name or "your teacher",
        "school_name": school_class.school_name or "the school",
        "page": str(run.page),
        "passage_id": f"run-{run.id}",
        "passage_text": run.passage_text,
    }

    for index, question in enumerate(questions or []):
        if index >= len(QUESTION_VARIABLES):
            break
        asked, answer = QUESTION_VARIABLES[index]
        variables[asked] = str(getattr(question, "question", "") or "")
        variables[answer] = str(getattr(question, "expected_answer", "") or "")

    if recall is not None:
        pick, recall_question = recall
        variables["recall_question"] = str(
            getattr(recall_question, "question", "") or ""
        )
        variables["recall_answer"] = str(
            getattr(recall_question, "expected_answer", "") or ""
        )
        variables["recall_page"] = str(pick.page)

    return {
        name: value
        for name, value in variables.items()
        if value != "" or name not in OPTIONAL_VARIABLES
    }


def questions_for_run(connection: sqlite3.Connection, run_id: int) -> list[Any]:
    """Tonight's questions, as the agent's variables need them.

    Empty when there are none - a page nobody confirmed, a run planned before
    this feature existed, or a page Sarvam 105B would not write a fair question
    about - and the call then reads the page and practises the hard words,
    exactly as it did before.
    """
    from .questions import PageQuestion

    return [
        PageQuestion.from_dict(
            {
                "kind": row["kind"],
                "question": row["question"],
                "expected_answer": row["expected_answer"],
                "key_points": json.loads(row["key_points_json"] or "[]"),
            }
        )
        for row in question_rows(connection, run_id)
    ]


def call_questions(
    connection: sqlite3.Connection,
    run: Run,
    children: list[Child],
    config: ScoringConfig | None = None,
) -> tuple[list[Any], dict[int, Any]]:
    """Tonight's two questions, and one recall question per child.

    Worked out once per run rather than once per child, because the two
    questions are the same for the whole class and only the recall differs: one
    child read last night's page and another did not, so only some of them are
    opened with "do you remember yesterday's story".
    """
    config = config or ScoringConfig.from_env()
    questions = questions_for_run(connection, run.id)
    recalls = {
        child.id: recall_for_child(
            connection, child_id=child.id, run_id=run.id, config=config
        )
        for child in children
    }
    return questions, recalls


class Scheduler(Protocol):
    """How a run's calls get placed. One of these per mode."""

    mode: str
    #: True when this scheduler places the calls at the run's own ``call_at``
    #: rather than immediately, which is what makes a missed start matter.
    dials_at_the_planned_time: bool

    def schedule(
        self,
        connection: sqlite3.Connection,
        run: Run,
        school_class: SchoolClass,
        children: list[Child],
    ) -> ScheduleResult:
        """Place or schedule one call per child. Returns what it did."""
        ...


@dataclass
class CampaignScheduler:
    """One Sarvam campaign for the class, with one cohort of its children."""

    config: VoiceAgentConfig
    webhook_url: str | None = None
    client: Any | None = None
    mode: str = "campaign"
    #: A campaign dials at the run's own ``call_at``, so approving after that
    #: time has to be settled with the teacher first.  Instant outbound and demo
    #: mode dial at once, so neither cares.
    dials_at_the_planned_time: bool = True

    def schedule(
        self,
        connection: sqlite3.Connection,
        run: Run,
        school_class: SchoolClass,
        children: list[Child],
    ) -> ScheduleResult:
        try:
            start_at = datetime.fromisoformat(run.call_at)
        except ValueError as exc:
            raise VoiceAgentError(
                f"run {run.id} has an unreadable call time: {run.call_at!r}"
            ) from exc

        if start_has_passed(start_at):
            # Nothing is created: a campaign cannot be given a start it has
            # already missed, and the teacher is the one who decides whether
            # tonight's calls go out now or at a time she picks.
            raise StartTimePassed(start_at)

        notes: list[str] = []
        if not inside_allowed_hours(start_at):
            notes.append(
                f"this run starts at {start_at.strftime('%H:%M')}, outside the "
                f"{ALLOWED_START_TIME}-{ALLOWED_END_TIME} window a school may "
                "call a family in, so Sarvam will hold the calls until the "
                "window opens"
            )
        if self.webhook_url is None:
            notes.append(
                "no webhook URL was given, so Sarvam has nowhere to post each "
                "finished call; the readings will stay waiting until one is "
                "scored by hand with --interaction-id"
            )

        questions, recalls = call_questions(connection, run, children)
        if questions:
            notes.append(
                f"each call will also ask {len(questions)} short questions "
                "about this page after the practice"
            )
        due = sum(1 for pick in recalls.values() if pick is not None)
        if due:
            notes.append(
                f"{due} of these calls will open by asking about a story the "
                "child read on an earlier evening"
            )

        created = create_campaign(
            self.config,
            name=f"Paathshaam {school_class.label} page {run.page}",
            start_at=start_at,
            webhook_url=self.webhook_url,
            webhook_metadata={"run_id": str(run.id), "class": school_class.label},
            description=(
                f"{school_class.label} reads page {run.page} aloud, "
                f"{len(children)} children"
            ),
            client=self.client,
        )

        calls = [
            CampaignCall(
                phone=child.parent_phone,
                # Ours, echoed back on every webhook. The child's id, not their
                # name: a name in a third party's logs is a name we gave away.
                user_identifier=str(child.id),
                app_variables=agent_variables_for(
                    child,
                    run,
                    school_class,
                    questions=questions,
                    recall=recalls.get(child.id),
                ),
                app_overrides=_language_override(child.language_code),
            )
            for child in children
        ]
        # Which connection_configs spelling the live API took. Worth a note on
        # the run until the owner can drop the other half of campaign.py's body.
        notes.append(created.note)

        upload = add_cohort(
            self.config,
            created.campaign_id,
            name=f"{school_class.label} page {run.page}",
            calls=calls,
            client=self.client,
        )
        notes.append(describe_cohort_result(upload))

        # The reading rows are opened now, with no attempt id: a campaign gives
        # one per attempt, not one per contact, and the webhook finds the child
        # again through user_identifier.
        for child in children:
            start_reading(connection, run_id=run.id, child_id=child.id)

        return ScheduleResult(
            run_id=run.id,
            mode=self.mode,
            scheduled=len(children),
            campaign_id=created.campaign_id,
            cohort_id=str(upload.get("cohort_id") or "") or None,
            notes=notes,
        )


def _language_override(language_code: str) -> dict[str, str] | None:
    """A family's own language, as the name the agent's config uses.

    The docs' ``app_overrides.initial_language_name`` takes a language name,
    such as "Hindi", not a BCP-47 code.  The ten Indian languages plus English
    Paathshaam can run in are in :data:`paathshaam.normalize.CALL_LANGUAGE_NAMES`.
    """
    name = call_language_name(language_code)
    return {"initial_language_name": name} if name else None


@dataclass
class InstantScheduler:
    """A loop of instant outbound calls: no retries, and they go out now.

    Only for a workspace without campaigns, and for a handful of children.
    """

    config: VoiceAgentConfig
    webhook_url: str | None = None
    client: Any | None = None
    mode: str = "instant"
    #: Instant outbound goes out the moment it is placed, so a planned time that
    #: has passed changes nothing about it.
    dials_at_the_planned_time: bool = False

    def schedule(
        self,
        connection: sqlite3.Connection,
        run: Run,
        school_class: SchoolClass,
        children: list[Child],
    ) -> ScheduleResult:
        notes = [
            "instant outbound: these calls go out now, not at "
            f"{run.call_at}, and a busy or unanswered line is not retried",
        ]
        questions, recalls = call_questions(connection, run, children)
        attempts: dict[int, str] = {}
        for child in children:
            attempt_id = place_reading_call(
                self.config,
                to_number=child.parent_phone,
                agent_variables=agent_variables_for(
                    child,
                    run,
                    school_class,
                    questions=questions,
                    recall=recalls.get(child.id),
                ),
                webhook_url=self.webhook_url,
                webhook_metadata={"run_id": str(run.id), "child_id": str(child.id)},
                initial_language_name=(
                    (_language_override(child.language_code) or {}).get(
                        "initial_language_name"
                    )
                ),
                client=self.client,
            )
            attempts[child.id] = attempt_id
            start_reading(
                connection, run_id=run.id, child_id=child.id, attempt_id=attempt_id
            )
        return ScheduleResult(
            run_id=run.id,
            mode=self.mode,
            scheduled=len(children),
            attempts=attempts,
            notes=notes,
        )


def schedule_tonight(
    connection: sqlite3.Connection,
    run_id: int,
    scheduler: Scheduler,
) -> ScheduleResult:
    """The Approve button. Both locks, in one place.

    Raises :class:`~paathshaam.store.StoreError` when the run was already
    approved, so pressing Approve twice cannot call a family twice.
    """
    run = get_run(connection, run_id)
    school_class = get_class(connection, run.class_id)
    children = children_to_call(connection, run.class_id)

    # Before anything is marked approved: a scheduler that dials at the run's
    # own time cannot be handed a time that has gone.  Checked here rather than
    # only inside the scheduler, so a refused run is still a draft she can
    # approve again once she has chosen a new time.
    if getattr(scheduler, "dials_at_the_planned_time", False):
        try:
            planned_for = datetime.fromisoformat(run.call_at)
        except ValueError as exc:
            raise VoiceAgentError(
                f"run {run.id} has an unreadable call time: {run.call_at!r}"
            ) from exc
        if start_has_passed(planned_for):
            raise StartTimePassed(planned_for)

    if not children:
        raise PermissionError(
            f"nobody in {school_class.label} may be called: no parent has said "
            "yes on a consent call yet. Nothing was scheduled."
        )

    # Refuses a second approval, and an unconfirmed page. Checked before any
    # call is placed, but **not** written yet: a scheduler that fails - Sarvam
    # answering 401 or 500, the campaign never created - would otherwise leave
    # a run marked approved with no campaign behind it, which nothing will ever
    # call and which a second press is refused for. Proven on the first real
    # evening: two failed approvals, two stuck runs cleared by hand.
    run = check_run_approvable(connection, run_id)

    result = scheduler.schedule(connection, run, school_class, children)

    # Only now has tonight really been scheduled.
    run = approve_run(connection, run_id)
    if result.campaign_id:
        from .store import set_run_campaign

        set_run_campaign(connection, run_id, result.campaign_id)
    for note in result.notes:
        add_run_note(connection, run_id, note)
    return result


# ---------------------------------------------------------------------------
# What comes back.
# ---------------------------------------------------------------------------


def reading_for_outcome(
    connection: sqlite3.Connection,
    outcome: CampaignOutcome | CallOutcome,
    *,
    run_id: int | None = None,
) -> tuple[int, int] | None:
    """Find the (reading id, child id) an arriving webhook belongs to.

    A campaign payload carries our own ``user_identifier``, which is the child's
    id; an instant-outbound payload carries the ``attempt_id`` the call was
    placed with, and its metadata.  Both are matched here so one webhook
    endpoint can take either.
    """
    child_id: int | None = None
    resolved_run = run_id

    if isinstance(outcome, CampaignOutcome):
        if outcome.user_identifier and outcome.user_identifier.isdigit():
            child_id = int(outcome.user_identifier)
        metadata = outcome.metadata or {}
        if resolved_run is None and str(metadata.get("run_id", "")).isdigit():
            resolved_run = int(metadata["run_id"])
    else:
        metadata = outcome.metadata or {}
        if str(metadata.get("child_id", "")).isdigit():
            child_id = int(metadata["child_id"])
        if resolved_run is None and str(metadata.get("run_id", "")).isdigit():
            resolved_run = int(metadata["run_id"])

    if child_id is not None and resolved_run is not None:
        row = reading_for_child(connection, resolved_run, child_id)
        if row is not None:
            return int(row["id"]), child_id

    # Instant outbound, or a campaign payload whose metadata did not survive:
    # the attempt id is the other way in.
    row = connection.execute(
        """
        SELECT id, child_id FROM readings
        WHERE attempt_id = ? ORDER BY id DESC LIMIT 1
        """,
        (outcome.attempt_id,),
    ).fetchone()
    if row is not None:
        return int(row["id"]), int(row["child_id"])
    return None


def stop_if_asked(
    connection: sqlite3.Connection,
    payload: dict[str, Any],
    outcome: CampaignOutcome | CallOutcome,
) -> str | None:
    """CLAUDE.md's rule, checked on every finished call: "stop" means stop.

    A family can say it on any call, not only a consent call, so every webhook
    is read for it before anything else is done with the payload.  The whole
    number is stopped, not one child: one family often has two children in the
    school, and "stop calling us" means the phone.

    Returns a line for the log, or ``None`` when nobody asked.
    """
    variables: dict[str, Any] = {}
    for key in ("final_agent_variables", "output_agent_variables"):
        value = payload.get(key)
        if isinstance(value, dict):
            variables.update(value)
    if not asked_to_stop(payload.get("interaction_transcript"), variables):
        return None

    found = reading_for_outcome(connection, outcome)
    if found is None:
        return "someone asked us to stop, but the call could not be matched to a child"
    _reading_id, child_id = found
    child = get_child(connection, child_id)
    stopped = stop_number(connection, child.parent_phone)
    return (
        f"child {child_id}: the family asked us to stop, so {stopped} child(ren) "
        "on that number will never be called again"
    )


def record_not_reached(
    connection: sqlite3.Connection,
    reading_id: int,
    outcome: CampaignOutcome | CallOutcome,
) -> None:
    """Record a call with no reading in it, unless a retry is still to come.

    A campaign that is going to ring this family again has not finished with
    them, so the reading is left waiting rather than written off: the teacher
    must not read "nobody answered" at 7:05 for a call that connects at 7:30.
    """
    if isinstance(outcome, CampaignOutcome) and outcome.will_retry:
        return
    status = (
        outcome.connectivity_status
        if isinstance(outcome, CampaignOutcome)
        else outcome.status
    )
    save_not_reached(
        connection,
        reading_id,
        reason=outcome.describe(),
        call_status=status,
        attempt_id=outcome.attempt_id,
    )


def score_recording(
    recording: Path,
    passage_text: str,
    language_code: str,
    config: ScoringConfig,
    work_dir: Path,
    *,
    client: Any | None = None,
) -> tuple[ReadingReport, int]:
    """Keep the reading half of the caller's channel, and score that.

    Two cuts are made, and they are different things:

    1. **The caller's channel**, so the agent's voice is not in the audio at
       all.  A child must never be marked on words the agent said.
    2. **Everything before the practice**, because the call no longer ends when
       the child finishes the page: the agent praises them and then practises up
       to three hard words, and the child repeats each one.  The cut is found on
       the agent's own channel, at the point it starts speaking again after the
       long silence the reading leaves there
       (:func:`paathshaam.practice.find_cut`).  Without it every practised word
       would be read twice into the transcript, after the agent had just said it
       out loud, which is the one thing the scoring must never do.

    Returns the report and how many channels the recording had, so the result
    can say whether the agent really was on its own channel.
    """
    from .scoring import score_reading  # late: audio deps are heavy

    passage_path = work_dir / "passage.txt"
    passage_path.parent.mkdir(parents=True, exist_ok=True)
    passage_path.write_text(passage_text, encoding="utf-8")

    from .audio import load_audio

    channels = load_audio(recording)[0].shape[1]
    cut = find_cut(recording, config)
    reading_wav = write_reading_only(
        recording, work_dir / "caller_channel.wav", cut
    )
    report = score_reading(
        reading_wav,
        passage_path,
        language_code,
        config,
        work_dir=work_dir / "scoring",
        client=client,
    )
    if channels == 1:
        report.notes.append(
            "the recording had only one channel, so the agent's voice could not "
            "be separated from the child's"
        )
    else:
        report.notes.append(
            f"kept the caller's channel of a {channels}-channel recording; the "
            "agent's voice was not scored"
        )
    report.notes.append(cut.note)
    return report, channels


def record_practice(
    connection: sqlite3.Connection,
    *,
    reading_id: int,
    run_id: int,
    report: ReadingReport,
    agent_variables: dict[str, Any] | None,
    config: ScoringConfig,
) -> list[str]:
    """Write down what the call practised, and judge the earlier evenings.

    Two separate things, in the order they have to happen:

    1. **Tonight's reading answers the practice that came before it.**  Every
       word this child was practised on an earlier evening that is printed on
       tonight's page gets an outcome: correct, still wrong, or unsure - and
       unsure is never read as still wrong.
    2. **Tonight's practice is written down**, from the agent's own
       ``practised_words`` output variable, for a later evening to answer.  It
       is stored on its own, next to the scores, and is never scored as reading.

    Returns lines for the run's notes.  An agent that filled nothing in leaves
    no rows and no note: a missing output variable is a thing to see on the
    first real call, not a thing to guess at.
    """
    notes = record_practice_outcomes(connection, reading_id, report)

    practised = practised_words_from_variables(
        agent_variables, limit=config.max_practice_on_call
    )
    if practised:
        record_practised_words(
            connection,
            reading_id,
            practised,
            source=PRACTICE_SOURCE_AGENT,
        )
        notes.append(
            "the call practised " + ", ".join(f"“{w}”" for w in practised)
        )
    for note in notes:
        add_run_note(connection, run_id, note)
    return notes


def record_understanding(
    connection: sqlite3.Connection,
    *,
    reading_id: int,
    run: Run,
    child_id: int,
    config: ScoringConfig,
    transcript: list[Any] | None,
    agent_variables: dict[str, Any] | None,
    call_seconds: float | None,
    client: Any | None = None,
) -> list[str]:
    """Mark the questions this call asked, and write the marks down.

    The marking itself is :func:`paathshaam.comprehension.record_answers`; this
    is the plumbing round it - finding which recall question the call opened
    with, and putting each line on the run's notes.

    Two things it deliberately does **not** do.  It does not store what the child
    said: the transcript is read here, compared, and dropped with the recording.
    And it does not fail a scoring: a transcript that could not be fetched leaves
    every question *unsure*, which costs the child nothing, rather than leaving a
    reading unscored.
    """
    recall = recall_for_child(
        connection, child_id=child_id, run_id=run.id, config=config
    )
    try:
        notes = record_answers(
            connection,
            reading_id=reading_id,
            run_id=run.id,
            config=config,
            transcript=transcript,
            agent_variables=agent_variables,
            recall=recall,
            call_seconds=call_seconds,
            client=client,
        )
    except Exception as exc:  # noqa: BLE001 - never lose a reading over a mark
        notes = [f"the questions on this call could not be marked ({exc})"]
    for note in notes:
        add_run_note(connection, run.id, note)
    return notes


def score_and_save(
    connection: sqlite3.Connection,
    *,
    reading_id: int,
    run: Run,
    interaction_id: str,
    call_config: VoiceAgentConfig,
    config: ScoringConfig | None = None,
    call_status: str | None = None,
    client: Any | None = None,
    agent_variables: dict[str, Any] | None = None,
    child_id: int | None = None,
    call_seconds: float | None = None,
) -> ReadingReport:
    """Download one call's recording, score it, save the result, delete the audio.

    The work directory holds every copy of the child's voice this makes - the
    stereo download, the caller's channel, the 8 kHz copy - and is removed in
    the ``finally``, so no audio outlives the scoring even when it fails.
    """
    config = config or ScoringConfig.from_env()
    work_dir = Path(tempfile.mkdtemp(prefix="paathshaam_reading_"))
    try:
        source = "recording"
        try:
            recording = download_recording(
                call_config, interaction_id, work_dir / "call_stereo.wav"
            )
            report, _channels = score_recording(
                recording,
                run.passage_text,
                run.language_code,
                config,
                work_dir,
                client=client,
            )
        except (VoiceAgentError, AudioError) as exc:
            # No recording to be had.  The child may well have read the whole
            # page - on the first real reading call they did, and Sarvam
            # answered the download with 404 "No audio source found" - so the
            # call's own transcript is scored instead rather than the evening
            # being thrown away.  It is second best and labelled as such
            # everywhere: see :mod:`paathshaam.transcript_reading`.
            fallback = score_from_transcript(
                fetch_transcript(call_config, interaction_id, client=client),
                run.passage_text,
                run.language_code,
                config,
            )
            if fallback is None:
                raise
            report = fallback
            source = TRANSCRIPT_SOURCE
            report.notes.append(
                f"there was no recording to score, so this reading was scored "
                f"from the call's own transcript ({exc})"
            )
        save_score(
            connection,
            reading_id,
            report,
            interaction_id=interaction_id,
            call_status=call_status,
            source=source,
        )
        record_practice(
            connection,
            reading_id=reading_id,
            run_id=run.id,
            report=report,
            agent_variables=agent_variables,
            config=config,
        )
        # The questions at the end of the call. The transcript is fetched from
        # the Analytics transcripts endpoint rather than read off the webhook,
        # because the webhook's own `interaction_transcript` carries `en_text`,
        # an English translation, and an answer translated into English cannot
        # be compared with an answer the page gives in Hindi. It is read here,
        # marked, and never written down.
        if child_id is None:
            row = connection.execute(
                "SELECT child_id FROM readings WHERE id = ?", (reading_id,)
            ).fetchone()
            child_id = None if row is None else int(row["child_id"])
        if child_id is not None:
            transcript = fetch_transcript(
                call_config, interaction_id, client=client
            )
            record_understanding(
                connection,
                reading_id=reading_id,
                run=run,
                child_id=child_id,
                config=config,
                transcript=transcript,
                agent_variables=agent_variables,
                call_seconds=call_seconds,
                client=client,
            )
        finish_run_if_complete(connection, run.id)
        return report
    finally:
        # CLAUDE.md: a child's audio is never kept longer than it takes to score
        # it, and only scores and word results are kept.
        shutil.rmtree(work_dir, ignore_errors=True)


def handle_outcome(
    connection: sqlite3.Connection,
    outcome: CampaignOutcome | CallOutcome,
    *,
    call_config: VoiceAgentConfig | None = None,
    config: ScoringConfig | None = None,
    run_id: int | None = None,
    client: Any | None = None,
) -> str:
    """One finished call, from webhook to saved result. Returns what happened.

    This is what the webhook endpoint does in the background: find the reading,
    and either score the recording or record why there is nothing to score.
    """
    found = reading_for_outcome(connection, outcome, run_id=run_id)
    if found is None:
        return (
            f"no reading matches attempt {outcome.attempt_id}; it was ignored"
        )
    reading_id, child_id = found

    row = connection.execute(
        "SELECT run_id FROM readings WHERE id = ?", (reading_id,)
    ).fetchone()
    run = get_run(connection, int(row["run_id"]))

    if not outcome.has_recording:
        record_not_reached(connection, reading_id, outcome)
        finish_run_if_complete(connection, run.id)
        return f"child {child_id}: {outcome.describe()}"

    if call_config is None:
        return (
            f"child {child_id}: the call connected but there is no Voice Agents "
            "configuration to download the recording with"
        )

    assert outcome.interaction_id is not None
    status = (
        outcome.connectivity_status
        if isinstance(outcome, CampaignOutcome)
        else outcome.status
    )
    try:
        report = score_and_save(
            connection,
            reading_id=reading_id,
            run=run,
            interaction_id=outcome.interaction_id,
            call_config=call_config,
            config=config,
            call_status=status,
            client=client,
            agent_variables=outcome.final_agent_variables,
            child_id=child_id,
            call_seconds=outcome.duration_seconds,
        )
    except (VoiceAgentError, AudioError, ValueError, OSError) as exc:
        save_not_reached(
            connection,
            reading_id,
            reason=f"the call connected but could not be scored: {exc}",
            call_status=status,
            attempt_id=outcome.attempt_id,
        )
        finish_run_if_complete(connection, run.id)
        return f"child {child_id}: could not be scored ({exc})"

    wcpm = "no timing" if report.wcpm is None else f"{report.wcpm:.0f} wcpm"
    return f"child {child_id}: scored, {wcpm}"

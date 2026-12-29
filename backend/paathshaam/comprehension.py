"""Did the child understand it, and do they still remember it?

The reading engine answers *can this child say the words on the page*.  This
module answers the other half of the hackathon's question - *did anything on the
page reach them, and is it still there a few days later* - and it answers it the
same way the reading is answered: carefully, and never to the child's cost.

What happens, in the order it happens:

1. At the end of the call, after the practice, the agent asks the two questions
   :mod:`paathshaam.questions` wrote for tonight's page, one at a time, kindly.
   If the child is silent it asks once more in simpler words, then says the
   answer warmly and moves on.  It never says an answer was wrong.
2. **If the child read a page on an earlier evening, the call opens with one
   recall question about that story** before tonight's reading - once the next
   evening, and once more three evenings later.  :func:`choose_recall` picks it.
3. After the call, each answer is compared with the expected answer and marked
   **understood**, **partly**, **not** or **unsure**, with one line the teacher
   can read saying why.

Four rules, and they are the whole of it:

* **A child is never marked "not" on an answer the app could not hear.**  This
  is the per-word scoring's *unsure* rule carried into comprehension: an answer
  that did not reach the transcript, or that is too short to be evidence, is
  marked ``unsure`` and counts as nothing either way.  It never reaches the
  teacher's alert.
* **Any language, including a mix.**  The questions are asked in the language
  the call is in; an answer may come back in Hindi, in the home language, or in
  both.  The comparison is on the *content words the answer shares with the
  page*, after transliteration into one script, so a child who answers in a
  different script has still answered.
* **Nothing the child said is kept.**  The answer is compared while the call is
  being scored, and then it goes with the audio.  Only the mark and the one-line
  reason reach the database, which is the same rule the reading follows.
* **We cannot tell whether a parent helped, so we do not guess.**  What was said
  is marked as what was said, and the teacher is told nothing that is not known.

Everything that decides anything here is pure and takes plain data - the
expected answer, the words of the answer, a list of evenings - so the whole
marking rule, the recall schedule and the two-evening alert are unit tested with
no database, no recording and no API key.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Iterable

from .config import ScoringConfig
from .normalize import Transliterator, script_for_language, to_common_script
from .questions import KIND_LABELS, PageQuestion, content_words
from .store import (
    ASKED_TODAY,
    MARK_SOURCE_AGENT,
    MARK_SOURCE_TRANSCRIPT,
    NOT_UNDERSTOOD,
    PARTLY,
    UNDERSTANDING_MARKS,
    UNDERSTANDING_SKIPPED,
    UNDERSTANDING_UNSURE,
    UNDERSTOOD,
    questions_already_asked,
    question_results_for_child,
    question_results_for_reading,
    question_rows,
    recall_key,
    save_question_result,
    stories_read_by,
)

#: The marks that are evidence about a child.  ``unsure`` and ``skipped``
#: deliberately are not: one is a line the app could not hear and the other is a
#: question that was never asked.
JUDGED_MARKS = (UNDERSTOOD, PARTLY, NOT_UNDERSTOOD)

#: The marks that count as the story having reached the child.  *Partly* counts:
#: a child who got half of it has understood something, and the alert exists for
#: children the reading is not reaching at all.
GOT_IT_MARKS = (UNDERSTOOD, PARTLY)

#: How close two words have to be, after normalising, to count as the same word.
#: The same idea as the aligner's ``correct_similarity``, applied to one word of
#: an answer rather than one word of a page.
SAME_WORD_SIMILARITY = 0.85

#: Things a child says instead of answering.  A child who says one of these has
#: told us they do not know, which is an answer - "not" - and not an unclear
#: line.  Everything else short and contentless is *unsure*.
DONT_KNOW = {
    "पता नहीं", "नहीं पता", "नहीं आता", "मालूम नहीं", "याद नहीं",
    "माहीत नाही", "आठवत नाही",
    "dont know", "don't know", "i dont know", "i don't know", "no idea",
    "forgot", "i forgot",
}


# ---------------------------------------------------------------------------
# Marking one answer.  Pure.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AnswerMark:
    """What one answer was marked, and the one line the teacher reads."""

    mark: str
    reason: str
    #: Share of the answer's key points that turned up in what the child said,
    #: for the owner's eyes.  ``None`` when there was nothing to measure.
    share: float | None = None

    @property
    def got_it(self) -> bool:
        return self.mark in GOT_IT_MARKS

    @property
    def judged(self) -> bool:
        return self.mark in JUDGED_MARKS

    def to_dict(self) -> dict[str, Any]:
        return {
            "mark": self.mark,
            "reason": self.reason,
            "share": None if self.share is None else round(self.share, 2),
        }


def _same_word(one: str, other: str) -> bool:
    """Whether two normalised words are near enough to be the same word."""
    if one == other:
        return True
    if min(len(one), len(other)) < 3:
        return False
    return SequenceMatcher(None, one, other).ratio() >= SAME_WORD_SIMILARITY


def _said_dont_know(answer: str) -> bool:
    """Whether the child said, in so many words, that they do not know."""
    folded = " ".join(answer.lower().split())
    stripped = "".join(ch for ch in folded if ch.isalnum() or ch.isspace()).strip()
    return any(phrase in stripped or phrase in folded for phrase in DONT_KNOW)


def mark_answer(
    question: PageQuestion,
    answer: str,
    config: ScoringConfig,
    *,
    language_code: str = "",
    transliterate: bool = False,
    client: Any | None = None,
) -> AnswerMark:
    """Compare one answer with what the page says, and mark it.

    The comparison is on **content words**: the key points the question turns on
    first, and then the content words of the expected answer, so a child who
    says the right thing in their own words is still understood.  Function words
    are dropped on both sides, so "क्योंकि" and "the" never earn a mark.

    The four marks, and when each one happens:

    * **understood** - at least ``understood_share`` of what the answer turns on
      is in what the child said.
    * **partly** - at least ``partly_share`` of it is.
    * **not** - there was a real answer, long enough to judge, and almost none of
      it was there; or the child said in so many words that they did not know.
    * **unsure** - there is nothing to judge: no answer reached the transcript,
      or what reached it is too short to be evidence.  **Never "not".**

    ``transliterate`` sends both sides through Mayura first, for an answer that
    came back in a different script from the page.  It costs a Sarvam call, so
    it is off by default and the offline comparison - which already folds
    scripts' own spellings together - is what the tests and the demo use.
    """
    expected = question.expected_answer
    points = [p for p in question.key_points if p.strip()] or [expected]

    said = (answer or "").strip()
    if not said:
        return AnswerMark(
            mark=UNDERSTANDING_UNSURE,
            reason=(
                "no answer reached the transcript, so this is not counted "
                "either way"
            ),
        )

    expected_side = " ".join(points)
    said_side = said
    if transliterate and language_code:
        expected_side, said_side = _one_script(
            expected_side, said_side, language_code, client
        )

    wanted = _unique(content_words(expected_side))
    heard = content_words(said_side)

    if not wanted:
        return AnswerMark(
            mark=UNDERSTANDING_UNSURE,
            reason=(
                "the expected answer has no words to compare against, so this "
                "answer was not judged"
            ),
        )

    hit = [word for word in wanted if any(_same_word(word, h) for h in heard)]
    share = len(hit) / len(wanted)

    if share >= config.understood_share:
        return AnswerMark(
            mark=UNDERSTOOD,
            reason=(
                f"the answer carried {len(hit)} of the {len(wanted)} things "
                f"this question turns on"
            ),
            share=share,
        )
    if share >= config.partly_share:
        missing = [w for w in wanted if w not in hit]
        return AnswerMark(
            mark=PARTLY,
            reason=(
                f"part of it came through: {len(hit)} of {len(wanted)}, with "
                f"nothing about “{missing[0]}”"
                if missing
                else f"part of it came through: {len(hit)} of {len(wanted)}"
            ),
            share=share,
        )

    if _said_dont_know(said):
        return AnswerMark(
            mark=NOT_UNDERSTOOD,
            reason="the child said they did not know",
            share=share,
        )
    if len(heard) < config.min_answer_words_to_judge:
        return AnswerMark(
            mark=UNDERSTANDING_UNSURE,
            reason=(
                "what came back was too short to judge, so it is not counted "
                "as a wrong answer"
            ),
            share=share,
        )
    return AnswerMark(
        mark=NOT_UNDERSTOOD,
        reason=(
            f"the answer did not carry what the page says: none of "
            f"“{wanted[0]}” came through"
            if len(hit) == 0
            else f"the answer carried only {len(hit)} of {len(wanted)}"
        ),
        share=share,
    )


def _unique(words: Iterable[str]) -> list[str]:
    """The words, in order, without repeats."""
    out: list[str] = []
    for word in words:
        if word not in out:
            out.append(word)
    return out


def _one_script(
    expected: str, said: str, language_code: str, client: Any | None
) -> tuple[str, str]:
    """Put both sides in one script with Mayura, or leave them as they are.

    A failure here is not a reason to mark a child, so it falls back to the raw
    text: the offline comparison already folds the common spellings together,
    and the worst case is a share that reads low, which ends as *unsure* rather
    than as *not*.
    """
    script = script_for_language(language_code)
    if script is None:
        return expected, said
    try:
        mayura = Transliterator(language_code, client=client)
        return (
            " ".join(
                to_common_script(
                    expected.split(), script, transliterate=mayura.transliterate
                )[0]
            ),
            " ".join(
                to_common_script(
                    said.split(), script, transliterate=mayura.transliterate
                )[0]
            ),
        )
    except Exception:  # noqa: BLE001 - never let this decide a child's mark
        return expected, said


# ---------------------------------------------------------------------------
# Finding each answer in the call's own transcript.  Pure.
# ---------------------------------------------------------------------------

#: The role the caller - the child - has in the Analytics transcript.  The docs
#: warn that the transcript endpoint spells the agent ``assistant`` where the
#: rest of the API spells it ``agent``, so both are treated as the agent.
CHILD_ROLES = {"user", "caller", "customer", "child"}
AGENT_ROLES = {"assistant", "agent", "bot", "ai"}


def answers_from_transcript(
    messages: list[Any],
    questions: list[PageQuestion],
) -> list[str]:
    """Pull out what the child said after each question, in question order.

    ``messages`` are the Analytics transcript's turns - ``{role, content}`` -
    which come back in the **call's own language** rather than translated
    (``GET /api/analytics/v1/{org}/{ws}/{app}/transcripts/{interaction_id}``).

    Each question is found by looking for the agent turn that most resembles it,
    and the answer is every child turn after that one up to the next agent turn
    the run has matched to a question.  A question the agent never asked comes
    back as an empty string, which :func:`mark_answer` reads as *unsure* - the
    right answer for a question nobody put.

    Pure, so the whole of this is unit tested on hand-written turns.
    """
    turns = [_turn(m) for m in messages]
    turns = [t for t in turns if t[1].strip()]

    found: list[int | None] = []
    used: set[int] = set()
    for question in questions:
        best_index: int | None = None
        best_score = 0.45  # below this the agent did not ask this question
        wanted = set(content_words(question.question))
        for index, (role, text) in enumerate(turns):
            if role not in AGENT_ROLES or index in used:
                continue
            if index > 0 and found and found[-1] is not None and index <= found[-1]:
                continue
            score = _overlap(wanted, set(content_words(text)))
            if score > best_score:
                best_score = score
                best_index = index
        if best_index is not None:
            used.add(best_index)
        found.append(best_index)

    answers: list[str] = []
    for position, index in enumerate(found):
        if index is None:
            answers.append("")
            continue
        later = [i for i in found[position + 1 :] if i is not None]
        stop = min(later) if later else len(turns)
        said = [
            text
            for role, text in turns[index + 1 : stop]
            if role in CHILD_ROLES
        ]
        answers.append(" ".join(said).strip())
    return answers


def _turn(message: Any) -> tuple[str, str]:
    """One transcript turn as ``(role, text)``, whatever shape it arrived in.

    The Analytics transcript carries ``content``; the webhook payload carries
    ``en_text``, which is an English translation.  Both are read, ``content``
    first, because the original language is what the page is in.
    """
    if isinstance(message, dict):
        role = str(message.get("role") or "").strip().lower()
        text = message.get("content")
        if text is None:
            text = message.get("en_text") or message.get("text") or ""
        return role, str(text)
    role = str(getattr(message, "role", "") or "").strip().lower()
    text = getattr(message, "content", None)
    if text is None:
        text = getattr(message, "en_text", "") or ""
    return role, str(text)


def _overlap(wanted: set[str], heard: set[str]) -> float:
    """Share of one set of content words present in the other."""
    if not wanted:
        return 0.0
    return len(wanted & heard) / len(wanted)


# ---------------------------------------------------------------------------
# Was there time for the questions at all?  Pure.
# ---------------------------------------------------------------------------


def seconds_left_for_questions(
    call_seconds: float | None, config: ScoringConfig
) -> float | None:
    """How much of the seven minutes was left when the practice finished.

    ``call_seconds`` is how long the call had already run by then.  ``None``
    when the call's length is not known, and then the questions are neither
    promised nor written off: they are asked, and a question that did not fit
    comes back unanswered and is marked *unsure*.
    """
    if call_seconds is None:
        return None
    return max(0.0, config.max_call_seconds - call_seconds)


def questions_fit(call_seconds: float | None, config: ScoringConfig) -> bool:
    """Whether there is room to ask the questions kindly, or none at all.

    Ninety seconds by default: two questions, a wait for each answer, and room
    to say the answer warmly if the child does not know it.  Less than that is a
    child cut off mid-sentence by a call that hangs up, which is worse than not
    being asked - so the questions are skipped and the teacher is told they were
    skipped for time, not that the child did not understand.
    """
    left = seconds_left_for_questions(call_seconds, config)
    if left is None:
        return True
    return left >= config.min_question_seconds


#: What the teacher is told when the call ran out of its seven minutes.
OUT_OF_TIME_REASON = "skipped, out of time"


# ---------------------------------------------------------------------------
# The recall schedule.  Pure.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RecallPick:
    """The story tonight's call opens by asking about, and how long ago it was."""

    run_id: int
    page: int
    #: 1 for last night's story, 3 for the one three evenings ago.
    days_ago: int

    @property
    def asked_on(self) -> str:
        return recall_key(self.days_ago)


def choose_recall(
    stories: list[dict[str, Any]],
    *,
    tonight: datetime,
    after_days: tuple[int, ...] = (1, 3),
    already_asked: dict[int, set[str]] | None = None,
) -> RecallPick | None:
    """Which story to open tonight's call with, if any.

    ``stories`` are the pages this child has read on an earlier evening, each
    ``{"run_id", "page", "call_at"}``, and a story is due for recall when it was
    read exactly one of ``after_days`` evenings ago and has not been asked about
    on that evening yet.  **One question only**: a child who has two stories due
    is asked about the older one, because that is the one about to be forgotten.

    Returns ``None`` when nothing is due, which is the ordinary case on a child's
    first evening and on the evenings between the two recalls.  Pure, so the
    whole schedule is unit tested with hand-written dates.
    """
    already_asked = already_asked or {}
    due: list[RecallPick] = []

    for story in stories:
        when = story.get("call_at")
        if isinstance(when, str):
            try:
                when = datetime.fromisoformat(when)
            except ValueError:
                continue
        if not isinstance(when, datetime):
            continue
        days = (tonight.date() - when.date()).days
        if days not in after_days:
            continue
        run_id = int(story["run_id"])
        if recall_key(days) in already_asked.get(run_id, set()):
            continue
        due.append(RecallPick(run_id=run_id, page=int(story["page"]), days_ago=days))

    if not due:
        return None
    # The oldest story due is the one closest to being forgotten.
    return max(due, key=lambda pick: pick.days_ago)


def recall_for_child(
    connection: sqlite3.Connection,
    *,
    child_id: int,
    run_id: int,
    config: ScoringConfig,
    tonight: datetime | None = None,
) -> tuple[RecallPick, PageQuestion] | None:
    """The one recall question tonight's call opens with, read off the store.

    The *what happened* question is the one asked again: a child who remembers
    what happened in a story remembers the story, and a "why" question three
    evenings later is asking a seven-year-old to reason about something they may
    only half recall.
    """
    from .store import get_run

    run = get_run(connection, run_id)
    when = tonight or _parsed(run.call_at) or datetime.now()

    stories = [
        {"run_id": int(row["run_id"]), "page": int(row["page"]), "call_at": row["call_at"]}
        for row in stories_read_by(connection, child_id, before_run_id=run_id)
    ]
    pick = choose_recall(
        stories,
        tonight=when,
        after_days=tuple(config.recall_after_days),
        already_asked={
            story["run_id"]: questions_already_asked(
                connection, child_id, story["run_id"]
            )
            for story in stories
        },
    )
    if pick is None:
        return None

    rows = question_rows(connection, pick.run_id)
    if not rows:
        return None
    return pick, PageQuestion.from_dict(
        {
            "kind": rows[0]["kind"],
            "question": rows[0]["question"],
            "expected_answer": rows[0]["expected_answer"],
            "key_points": json.loads(rows[0]["key_points_json"] or "[]"),
        }
    )


def _parsed(when: str) -> datetime | None:
    try:
        return datetime.fromisoformat(when)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# The agent's own live marks, as a fallback.
# ---------------------------------------------------------------------------

#: What the agent's enum values mean here.  The agent says ``unclear``; the
#: store says ``unsure``, and they are the same thing.
AGENT_MARKS = {
    "understood": UNDERSTOOD,
    "partly": PARTLY,
    "not": NOT_UNDERSTOOD,
    "unclear": UNDERSTANDING_UNSURE,
    "unsure": UNDERSTANDING_UNSURE,
    "skipped": UNDERSTANDING_SKIPPED,
    "not_asked": UNDERSTANDING_SKIPPED,
}

#: The output variables the agent fills in, in the order the call asks them.
AGENT_RESULT_VARIABLES = ("question_1_result", "question_2_result")
#: The one for the recall question at the start of the call.
AGENT_RECALL_VARIABLE = "recall_result"
#: Set by the agent when it did not get to the questions at all.
AGENT_SKIPPED_VARIABLE = "questions_skipped"


def marks_from_variables(
    variables: dict[str, Any] | None,
    *,
    names: tuple[str, ...] = AGENT_RESULT_VARIABLES,
) -> list[str | None]:
    """Read the agent's own live marks off a webhook.

    Used only where the transcript could not be fetched, because the agent marks
    an answer mid-call with no transcript and no comparison behind it, exactly as
    it chooses practice words mid-call: rougher than the after-call marking, and
    never allowed to overrule it.  Anything the agent sends that is not one of
    its own enum values is ignored rather than guessed at.
    """
    if not isinstance(variables, dict):
        return [None for _ in names]
    out: list[str | None] = []
    for name in names:
        raw = str(variables.get(name) or "").strip().lower()
        out.append(AGENT_MARKS.get(raw))
    return out


def skipped_from_variables(variables: dict[str, Any] | None) -> str:
    """Why the agent says it did not ask the questions, or ``""``.

    The agent's own ``questions_skipped`` enum.  ``out_of_time`` becomes the
    line the teacher reads, so a call that ran to its seven minutes says so
    rather than leaving a child looking like one who did not answer.
    """
    if not isinstance(variables, dict):
        return ""
    raw = str(variables.get(AGENT_SKIPPED_VARIABLE) or "").strip().lower()
    return {
        "out_of_time": OUT_OF_TIME_REASON,
        "no_questions": "skipped, there were no questions for this page",
        "child_left": "skipped, the child had left the phone",
        "no": "",
        "": "",
    }.get(raw, f"skipped ({raw})")


# ---------------------------------------------------------------------------
# Writing it down, after the call.
# ---------------------------------------------------------------------------


def record_answers(
    connection: sqlite3.Connection,
    *,
    reading_id: int,
    run_id: int,
    config: ScoringConfig,
    transcript: list[Any] | None = None,
    agent_variables: dict[str, Any] | None = None,
    recall: tuple[RecallPick, PageQuestion] | None = None,
    call_seconds: float | None = None,
    client: Any | None = None,
    source: str | None = None,
) -> list[str]:
    """Mark every question this call asked, and store the marks.

    The after-call comparison against the transcript is what decides a mark
    wherever there is a transcript to compare against; the agent's own live mark
    is a fallback for a call whose transcript could not be fetched, and it is
    labelled as the agent's wherever it is shown.

    Returns one line per question for the run's notes.  Nothing the child said
    goes into a line or into the database.
    """
    rows = question_rows(connection, run_id)
    questions = [
        PageQuestion.from_dict(
            {
                "kind": row["kind"],
                "question": row["question"],
                "expected_answer": row["expected_answer"],
                "key_points": json.loads(row["key_points_json"] or "[]"),
            }
        )
        for row in rows
    ]

    asked: list[tuple[int, PageQuestion, str]] = [
        (int(row["id"]), question, ASKED_TODAY)
        for row, question in zip(rows, questions)
    ]
    if recall is not None:
        pick, recall_question = recall
        recall_rows = question_rows(connection, pick.run_id)
        if recall_rows:
            asked.insert(
                0, (int(recall_rows[0]["id"]), recall_question, pick.asked_on)
            )

    if not asked:
        return []

    skipped = skipped_from_variables(agent_variables)
    if not skipped and not questions_fit(call_seconds, config):
        skipped = OUT_OF_TIME_REASON

    notes: list[str] = []

    if skipped:
        for question_id, question, asked_on in asked:
            save_question_result(
                connection,
                reading_id=reading_id,
                question_id=question_id,
                mark=UNDERSTANDING_SKIPPED,
                reason=skipped,
                asked_on=asked_on,
                source=source or MARK_SOURCE_AGENT,
            )
        notes.append(f"the questions were {skipped}")
        return notes

    only_questions = [question for _, question, _ in asked]
    answers = (
        answers_from_transcript(transcript, only_questions)
        if transcript
        else ["" for _ in asked]
    )
    agent_marks = marks_from_variables(
        agent_variables,
        names=(
            (AGENT_RECALL_VARIABLE, *AGENT_RESULT_VARIABLES)
            if recall is not None
            else AGENT_RESULT_VARIABLES
        ),
    )

    for position, (question_id, question, asked_on) in enumerate(asked):
        answer = answers[position] if position < len(answers) else ""
        if answer:
            marked = mark_answer(
                question, answer, config, client=client
            )
            mark, reason = marked.mark, marked.reason
            mark_source = source or MARK_SOURCE_TRANSCRIPT
        else:
            agent_said = agent_marks[position] if position < len(agent_marks) else None
            if agent_said is None:
                mark = UNDERSTANDING_UNSURE
                reason = (
                    "neither the transcript nor the call reported an answer to "
                    "this question, so it is not counted either way"
                )
                mark_source = source or MARK_SOURCE_TRANSCRIPT
            else:
                mark = agent_said
                reason = (
                    "marked by the call itself, mid-conversation, because the "
                    "transcript of this call could not be read"
                )
                mark_source = source or MARK_SOURCE_AGENT

        save_question_result(
            connection,
            reading_id=reading_id,
            question_id=question_id,
            mark=mark,
            reason=reason,
            asked_on=asked_on,
            source=mark_source,
        )
        where = (
            "about tonight's page"
            if asked_on == ASKED_TODAY
            else f"about the story from {asked_on.split('_')[-1]} evening(s) ago"
        )
        notes.append(f"{KIND_LABELS.get(question.kind, question.kind)} question {where}: {mark}")

    return notes


# ---------------------------------------------------------------------------
# What the teacher's page says.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class QuestionMark:
    """One question and what this child made of it, for the teacher's page."""

    question: str
    expected_answer: str
    kind: str
    mark: str
    reason: str
    asked_on: str = ASKED_TODAY
    source: str = ""
    story_page: int | None = None

    @property
    def label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "expected_answer": self.expected_answer,
            "kind": self.kind,
            "label": self.label,
            "mark": self.mark,
            "reason": self.reason,
            "asked_on": self.asked_on,
            "source": self.source,
            "story_page": self.story_page,
        }


def summarise(marks: list[str]) -> str:
    """"understood", "partly", "not", "unsure" or "skipped" for a set of answers.

    The whole evening is only *understood* when every question that was judged
    was understood; one *not* among them makes it *partly*, and all *not* makes
    it *not*.  With nothing judged at all it is *unsure* - or *skipped*, when
    that is why there was nothing.
    """
    judged = [mark for mark in marks if mark in JUDGED_MARKS]
    if not judged:
        if marks and all(mark == UNDERSTANDING_SKIPPED for mark in marks):
            return UNDERSTANDING_SKIPPED
        return UNDERSTANDING_UNSURE
    if all(mark == UNDERSTOOD for mark in judged):
        return UNDERSTOOD
    if all(mark == NOT_UNDERSTOOD for mark in judged):
        return NOT_UNDERSTOOD
    return PARTLY


@dataclass(frozen=True)
class UnderstandingSummary:
    """What the morning list says about one child understanding and remembering."""

    #: Tonight's page: one mark for the evening, and the questions behind it.
    understood_today: str = ""
    today: list[QuestionMark] = field(default_factory=list)
    #: The recall questions, by how many days later they were asked.  These come
    #: off the child's whole history rather than off tonight's call alone,
    #: because only one recall question is ever asked per call: a story is asked
    #: about one evening later and again three evenings later, which is two
    #: different calls.  Each entry is the most recent answer at that distance.
    remembered: dict[int, QuestionMark] = field(default_factory=dict)
    #: True when the call did not get to the questions at all.
    skipped_reason: str = ""
    #: How many evenings in a row this child has not understood, which is what
    #: the morning alert is built on.
    not_understood_in_a_row: int = 0
    #: Set when that run has reached the alert threshold.
    alert: bool = False

    @property
    def remembered_after_1(self) -> str:
        pick = self.remembered.get(1)
        return pick.mark if pick else ""

    @property
    def remembered_after_3(self) -> str:
        pick = self.remembered.get(3)
        return pick.mark if pick else ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "understood_today": self.understood_today,
            "understanding_questions": [q.to_dict() for q in self.today],
            "remembered_after_1_day": self.remembered_after_1,
            "remembered_after_3_days": self.remembered_after_3,
            "recall_questions": {
                str(days): mark.to_dict() for days, mark in sorted(self.remembered.items())
            },
            "questions_skipped": self.skipped_reason,
            "not_understood_in_a_row": self.not_understood_in_a_row,
            "understanding_alert": self.alert,
        }


def evenings_not_understood(rows: list[Any]) -> int:
    """How many evenings in a row, up to the latest, the story did not land.

    One evening is one call, however many questions it asked: an evening counts
    as *not understood* when :func:`summarise` makes *not* of its questions about
    **tonight's own page**.  A recall question is about an older story and says
    nothing about whether tonight's reading reached the child, so it is left out.

    An evening with nothing judged - a bad line, or questions skipped for time -
    **breaks nothing and counts for nothing**: it is passed over, exactly as an
    unsure word is passed over in the practice alert, so a run of two is two
    evenings the app could actually judge.
    """
    by_evening: dict[Any, list[str]] = {}
    order: list[Any] = []
    for row in rows:
        if str(_field(row, "asked_on") or ASKED_TODAY) != ASKED_TODAY:
            continue
        key = _field(row, "reading_id")
        if key not in by_evening:
            by_evening[key] = []
            order.append(key)
        by_evening[key].append(str(_field(row, "mark") or ""))

    run = 0
    for key in reversed(order):
        verdict = summarise(by_evening[key])
        if verdict == NOT_UNDERSTOOD:
            run += 1
            continue
        if verdict in (UNDERSTOOD, PARTLY):
            break
        # unsure or skipped: no evidence either way, so it neither breaks the
        # run nor lengthens it.
    return run


def understanding_summary(
    connection: sqlite3.Connection,
    *,
    child_id: int,
    reading_id: int | None,
    config: ScoringConfig | None = None,
) -> UnderstandingSummary:
    """Everything the teacher's page says about one child's understanding."""
    config = config or ScoringConfig.from_env()
    if reading_id is None:
        return UnderstandingSummary()

    today: list[QuestionMark] = []
    skipped = ""

    for row in question_results_for_reading(connection, reading_id):
        if str(row["asked_on"]) != ASKED_TODAY:
            continue
        pick = _mark_from_row(row)
        today.append(pick)
        if pick.mark == UNDERSTANDING_SKIPPED and pick.reason:
            skipped = pick.reason

    # Every question ever asked of this child, oldest evening first, so the two
    # recall answers are the latest at each distance and the run of evenings is
    # counted over the evenings the app could actually judge.
    history = question_results_for_child(connection, child_id)
    remembered: dict[int, QuestionMark] = {}
    for row in history:
        asked_on = str(row["asked_on"])
        if asked_on == ASKED_TODAY:
            continue
        try:
            days = int(asked_on.split("_")[-1])
        except ValueError:
            continue
        remembered[days] = _mark_from_row(row)

    in_a_row = evenings_not_understood(history)

    return UnderstandingSummary(
        # An evening nothing was asked on claims no verdict at all, rather than
        # the "unsure" a set of no questions would otherwise fold down to.
        understood_today=summarise([q.mark for q in today]) if today else "",
        today=today,
        remembered=remembered,
        skipped_reason=skipped,
        not_understood_in_a_row=in_a_row,
        alert=in_a_row >= config.understanding_alert_evenings,
    )


def _mark_from_row(row: Any) -> QuestionMark:
    """One stored mark as the teacher's page needs it."""
    return QuestionMark(
        question=row["question"],
        expected_answer=row["expected_answer"],
        kind=row["kind"],
        mark=row["mark"],
        reason=row["reason"],
        asked_on=row["asked_on"],
        source=row["source"],
        story_page=row["story_page"],
    )


def _field(row: Any, name: str) -> Any:
    """Read one field off a sqlite row, a dict, or a small object."""
    if isinstance(row, dict):
        return row.get(name)
    try:
        return row[name]
    except (TypeError, KeyError, IndexError):
        return getattr(row, name, None)

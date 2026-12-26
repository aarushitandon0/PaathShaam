"""What the parent actually said on the consent call.

This module holds the rule and nothing else: it is pure, so every case in it is
unit tested with the payloads from Sarvam's own docs and no API key.

    **Only an explicit yes is consent.**  Anything unclear, any call nobody
    answered, any call that failed, and any answer the app is not sure of leaves
    the flag false.  "Stop" removes consent for good.

How the answer gets back to us, from the docs read on 26 Dec 2026:

* https://docs.sarvam.ai/voice-agents/build/variables-personalization - an agent
  has **output variables**, each with a data type (String or Enum with its
  allowed values) and an **extraction prompt**.  They are filled in by the LLM
  *after the call ends*, from the conversation.  So the consent agent declares
  one Enum output variable, ``consent``, with the values ``yes``, ``no`` and
  ``unclear``, and that is the structured answer this module reads.
* https://docs.sarvam.ai/api-reference/instant-outbound/webhook-payload - the
  instant-outbound webhook carries ``final_agent_variables``, "variables at the
  end of the conversation, including data extracted during the call".  It is
  ``null`` for a call that did not connect.
* https://docs.sarvam.ai/api-reference/campaigns/webhook-payload - a campaign's
  webhook carries three: ``initial_agent_variables`` (what we sent),
  ``final_agent_variables`` and ``output_agent_variables`` (the ones the agent
  collected).  ``output_agent_variables`` is the narrowest, so it is preferred.
* Both webhooks also carry ``interaction_transcript``: a list of
  ``{role, en_text}`` turns, where ``role`` is ``agent`` or ``user`` and
  ``en_text`` is **an English translation** of the turn.  It is the fallback for
  when the extraction variable is missing, and only ever for finding a clear
  yes, a clear no, or a "stop": a translated sentence is not good enough to
  guess from.

Two things the docs settle that this project's plan assumed otherwise:

* **There is no "press 1".**  https://docs.sarvam.ai/voice-agents/build/run-time
  says DTMF (keypad) input "is planned", and no webhook field reports a
  keypress.  So PROJECT.md's "says yes or no, or presses 1" is, for now, "says
  yes or no".
* **A transcript is English, not the parent's own words.**  The original-language
  transcript exists, but only on the Analytics interactions API
  (``original_transcript``), not in the webhook.

Nothing from a transcript is ever stored.  The only things that reach the
database are the decision, and one short line saying how it was decided.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

#: The agent's Enum output variable, and the values it may take.  The consent
#: agent in ``agent/consent_agent.yaml`` declares exactly these.
CONSENT_VARIABLE = "consent"
CONSENT_YES = "yes"
CONSENT_NO = "no"
CONSENT_STOP = "stop"
CONSENT_UNCLEAR = "unclear"
CONSENT_VALUES = (CONSENT_YES, CONSENT_NO, CONSENT_STOP, CONSENT_UNCLEAR)

#: Variable values that mean yes.  A parent answers in their own language and
#: the agent's extraction prompt is asked for one of ``CONSENT_VALUES``, but a
#: model given an enum still sometimes answers "haan" or "agreed", so the
#: obvious spellings are accepted rather than thrown away as unclear.
_YES_VALUES = {
    "yes",
    "y",
    "true",
    "1",
    "agreed",
    "accept",
    "accepted",
    "consent",
    "consented",
    "consent_given",
    "haan",
    "haan ji",
    "han",
    "ha",
    "हाँ",
    "हां",
    "होय",
}
_NO_VALUES = {
    "no",
    "n",
    "false",
    "0",
    "refused",
    "declined",
    "decline",
    "rejected",
    "no_consent",
    "nahi",
    "nahin",
    "नहीं",
    "नाही",
}
_STOP_VALUES = {"stop", "stopped", "do_not_call", "dnc", "unsubscribe", "remove"}

#: What a parent's *translated* turn has to contain for the fallback to read it
#: as a yes.  Deliberately short and explicit: this is the path that runs when
#: the structured answer is missing, so it must not be clever.
_YES_PHRASES = (
    r"\byes\b",
    r"\bokay\b",
    r"\bok\b",
    r"\bi agree\b",
    r"\bagreed\b",
    r"\bno problem\b",
    r"\bthat is fine\b",
    r"\bthat's fine\b",
    r"\bgo ahead\b",
    r"\bहाँ\b",
    r"\bहां\b",
    r"\bहोय\b",
)
_NO_PHRASES = (
    r"\bno\b",
    r"\bnot interested\b",
    r"\bi do not agree\b",
    r"\bi don't agree\b",
    r"\bdisagree\b",
    r"\brefuse\b",
    r"\bनहीं\b",
    r"\bनाही\b",
)
#: "Stop" wins over everything else, in any call, consent or reading.
_STOP_PHRASES = (
    r"\bstop calling\b",
    r"\bstop the calls?\b",
    r"\bdo not call\b",
    r"\bdon'?t call\b",
    r"\bnever call\b",
    r"\bremove (?:us|me|my number)\b",
    r"\btake (?:us|me|my number) off\b",
    r"\bunsubscribe\b",
    r"\bबंद करो\b",
    r"\bबंद करा\b",
)


@dataclass(frozen=True)
class ConsentAnswer:
    """What one consent call decided, and how.

    ``note`` is the only thing besides the decision that is stored, so it has to
    read as a sentence a teacher or an auditor can understand a year later.
    """

    #: One of :data:`CONSENT_VALUES`.
    decision: str
    #: "variable", "transcript", "not_connected" or "no_answer_given" - how the
    #: decision was reached, for the note and for the tests.
    source: str
    note: str

    @property
    def is_yes(self) -> bool:
        """The only thing that sets the consent flag."""
        return self.decision == CONSENT_YES

    @property
    def is_stop(self) -> bool:
        return self.decision == CONSENT_STOP

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision": self.decision,
            "source": self.source,
            "note": self.note,
            "consent": self.is_yes,
        }


def normalise_answer(value: Any) -> str | None:
    """Read one output-variable value as yes, no, stop - or nothing at all.

    Returns ``None`` when the value says nothing either way, which is not the
    same as ``CONSENT_UNCLEAR``: a missing variable means "fall back to the
    transcript", an explicit ``unclear`` means "the agent asked and could not
    tell".
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return CONSENT_YES if value else CONSENT_NO
    text = str(value).strip().lower()
    if not text:
        return None
    if text in _STOP_VALUES:
        return CONSENT_STOP
    if text in _YES_VALUES:
        return CONSENT_YES
    if text in _NO_VALUES:
        return CONSENT_NO
    if text in {CONSENT_UNCLEAR, "unsure", "unknown", "na", "n/a", "none"}:
        return CONSENT_UNCLEAR
    return None


def _matches(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text) for pattern in patterns)


def parent_turns(transcript: Any) -> list[str]:
    """Just the parent's side of ``interaction_transcript``, lowercased.

    The agent's own turns are dropped: the agent says the word "yes" in its own
    question, and a question must never be read as an answer.
    """
    if not isinstance(transcript, list):
        return []
    turns = []
    for entry in transcript:
        if not isinstance(entry, dict):
            continue
        if str(entry.get("role") or "").strip().lower() not in {"user", "caller"}:
            continue
        text = str(entry.get("en_text") or entry.get("text") or "").strip().lower()
        if text:
            turns.append(text)
    return turns


def asked_to_stop(transcript: Any, variables: dict[str, Any] | None = None) -> bool:
    """Whether anyone on this call asked us to stop calling.

    Checked on **every** call, consent or reading, because CLAUDE.md's rule is
    that a family who says stop is never called again, and they can say it on
    any call.
    """
    if variables:
        for value in variables.values():
            if normalise_answer(value) == CONSENT_STOP:
                return True
    return any(_matches(turn, _STOP_PHRASES) for turn in parent_turns(transcript))


def read_consent_answer(
    payload: dict[str, Any],
    *,
    connected: bool = True,
    outcome_line: str = "",
) -> ConsentAnswer:
    """Decide what one finished consent call means.

    `payload` is the webhook body as Sarvam posted it, of either shape.
    `connected` and `outcome_line` come from the parsed outcome, so this does
    not have to know the difference between ``status`` and
    ``connectivity_status``.

    The order is: a stop anywhere wins; then the agent's own output variable;
    then an explicit yes or no in the parent's translated words; then unclear.
    """
    output_vars = payload.get("output_agent_variables")
    final_vars = payload.get("final_agent_variables")
    variables: dict[str, Any] = {}
    for candidate in (final_vars, output_vars):  # output wins on a clash
        if isinstance(candidate, dict):
            variables.update(candidate)
    transcript = payload.get("interaction_transcript")

    if asked_to_stop(transcript, variables):
        return ConsentAnswer(
            decision=CONSENT_STOP,
            source="transcript" if not variables else "variable",
            note="the family asked us to stop calling, so this number is stopped",
        )

    if not connected:
        return ConsentAnswer(
            decision=CONSENT_UNCLEAR,
            source="not_connected",
            note=(
                f"no consent: {outcome_line or 'the consent call did not connect'}"
            ),
        )

    answer = normalise_answer(variables.get(CONSENT_VARIABLE))
    if answer == CONSENT_YES:
        return ConsentAnswer(
            decision=CONSENT_YES,
            source="variable",
            note="the parent said yes on the consent call",
        )
    if answer == CONSENT_NO:
        return ConsentAnswer(
            decision=CONSENT_NO,
            source="variable",
            note="the parent said no on the consent call",
        )
    if answer == CONSENT_UNCLEAR:
        return ConsentAnswer(
            decision=CONSENT_UNCLEAR,
            source="variable",
            note=(
                "the agent could not tell whether the parent agreed, so no "
                "consent was recorded"
            ),
        )

    turns = parent_turns(transcript)
    if turns:
        # A clear no is read before a clear yes: "no, I don't want that" holds
        # both words, and the cautious reading is the one that does not call a
        # child.
        if any(_matches(turn, _NO_PHRASES) for turn in turns):
            return ConsentAnswer(
                decision=CONSENT_NO,
                source="transcript",
                note=(
                    "the agent recorded no answer, and the parent said no in "
                    "the call"
                ),
            )
        if any(_matches(turn, _YES_PHRASES) for turn in turns):
            return ConsentAnswer(
                decision=CONSENT_YES,
                source="transcript",
                note=(
                    "the agent recorded no answer, and the parent said yes in "
                    "the call"
                ),
            )

    return ConsentAnswer(
        decision=CONSENT_UNCLEAR,
        source="no_answer_given",
        note=(
            "the consent call connected but no clear yes was given, so nothing "
            "was recorded"
        ),
    )


__all__ = [
    "CONSENT_NO",
    "CONSENT_STOP",
    "CONSENT_UNCLEAR",
    "CONSENT_VALUES",
    "CONSENT_VARIABLE",
    "CONSENT_YES",
    "ConsentAnswer",
    "asked_to_stop",
    "normalise_answer",
    "parent_turns",
    "read_consent_answer",
]

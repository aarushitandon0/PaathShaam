"""The two questions the call asks about tonight's page.

Reading a page aloud shows that a child can *say* the words.  It does not show
that anything on the page reached them.  So from this version on, when the
teacher confirms a passage, **Sarvam 105B writes two short questions** a Class 3
child could answer from that page, each with the answer it expects, in the
class's own language - and the call asks them kindly at the end of the evening.

Two questions, and deliberately these two:

* one **what happened** question, whose answer is a fact printed on the page;
* one **why** question, whose answer is also printed on the page - a reason the
  story itself gives, not an opinion.

No opinion questions.  "Did you like the story?" cannot be marked fairly, and a
child who answers it honestly would be marked down for it, which is the one
thing Paathshaam must never do.  Everything asked here is answerable from the
page alone, and :func:`check_questions` refuses a question whose expected answer
does not actually come off the page.

**Questions are never written from unconfirmed text.**  The whole safety rule of
the confirm screen is that a child is only ever read, and only ever scored
against, a page a teacher has read with her own eyes.  A question is the same
thing in a different shape: it is read to the child and it is marked.  So
:func:`paathshaam.store.save_run_questions` refuses a run that no teacher has
confirmed, in the store rather than in the API, so no route, script or
background task can get round it - the same place and for the same reason
``approve_run`` refuses to call a class on an unconfirmed page.

One Sarvam product does the writing:

* **Sarvam 105B**, asked with ``response_format={"type": "json_schema", ...,
  "strict": True}`` exactly as :mod:`paathshaam.understand` asks it, with the
  reply arriving as a JSON **string** in ``message.content``.
  https://docs.sarvam.ai/api/token-factory/chat-completions#structured-outputs-json

Everything the model sends back is then checked here, in plain Python, against
what a Class 3 question can actually be.  That validation is pure and is unit
tested with a fake client and no API key.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import ScoringConfig
from .normalize import normalize_word, split_words
from .sarvam_client import SarvamCallFailed, build_client, describe_api_error
from .understand import fields_from_completion

#: Name of the structured-output schema, as ``json_schema.name``.  Letters,
#: digits, underscores and dashes only, which is what the docs allow.
SCHEMA_NAME = "paathshaam_page_questions"

#: The two kinds of question, in the order they are asked.
KIND_WHAT = "what_happened"
KIND_WHY = "why"
QUESTION_KINDS = (KIND_WHAT, KIND_WHY)

#: What each kind is called on the teacher's screen.
KIND_LABELS = {
    KIND_WHAT: "what happened",
    KIND_WHY: "why",
}

#: Share of an expected answer's content words that must appear on the page for
#: the question to count as answerable from the page alone.  Not all of them: an
#: answer is a sentence, and a sentence needs a word or two of its own to hold
#: together ("because", "so", a pronoun the normaliser does not recognise).
MIN_ANSWER_ON_PAGE = 0.5

#: Words that carry no content and are never counted when an answer is compared
#: with the page or with what a child said.  Kept small and obvious on purpose:
#: a longer list starts throwing away words a Class 3 answer is actually made of.
#: Hindi, Marathi and English, because those are the three a Class 3 answer in
#: this app comes back in most often, and a word that is not here simply counts,
#: which only ever makes the marking stricter about shared *content*.
STOP_WORDS = {
    # Hindi / Marathi
    "और", "का", "के", "की", "को", "में", "से", "पर", "है", "हैं", "था", "थी",
    "थे", "यह", "वह", "ने", "भी", "ही", "तो", "कि", "एक", "हो", "गया", "गई",
    "गए", "कर", "रहा", "रही", "रहे", "लिए", "आहे", "आहेत", "होता", "होती",
    "होते", "ते", "तो", "ती", "आणि", "मध्ये", "वर", "ला", "चा", "ची", "चे",
    "एक", "पण", "हा", "ही", "हे", "नाही", "मग", "क्योंकि", "कारण",
    "म्हणून", "इसलिए", "अब", "फिर", "जब", "तब", "अपनी", "अपना", "अपने",
    # English
    "a", "an", "the", "is", "are", "was", "were", "and", "or", "but", "of",
    "to", "in", "on", "at", "for", "with", "it", "its", "he", "she", "they",
    "them", "his", "her", "their", "that", "this", "these", "those", "then",
    "so", "because", "did", "do", "does", "had", "has", "have", "be", "been",
}


class QuestionsRefused(RuntimeError):
    """The model's questions were not something a Class 3 child can be asked.

    Carries the reasons, so the owner sees what was wrong rather than a bare
    failure, and so the confirm screen can say "no questions tonight" honestly
    instead of showing a bad one.
    """

    def __init__(self, message: str, *, problems: list[str] | None = None):
        super().__init__(message)
        self.problems = problems or []


# ---------------------------------------------------------------------------
# What a question is.
# ---------------------------------------------------------------------------


@dataclass
class PageQuestion:
    """One question, its expected answer, and what the answer turns on."""

    #: ``what_happened`` or ``why``.
    kind: str
    #: The question, in the class's language, as it is asked on the call.
    question: str
    #: The answer the page gives, in one short line the teacher can read.
    expected_answer: str
    #: The few words the answer really turns on.  Written by the model and
    #: checked here; this is what :mod:`paathshaam.comprehension` compares what
    #: the child said against, so a child who says the right thing in different
    #: words is still understood.
    key_points: list[str] = field(default_factory=list)
    #: Set when the teacher changed this question or its answer on the confirm
    #: screen, so the morning list never claims the model wrote her words.
    edited: bool = False

    @property
    def label(self) -> str:
        return KIND_LABELS.get(self.kind, self.kind)

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "label": self.label,
            "question": self.question,
            "expected_answer": self.expected_answer,
            "key_points": list(self.key_points),
            "edited": self.edited,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "PageQuestion":
        return cls(
            kind=str(payload.get("kind") or KIND_WHAT),
            question=str(payload.get("question") or "").strip(),
            expected_answer=str(payload.get("expected_answer") or "").strip(),
            key_points=[str(p).strip() for p in (payload.get("key_points") or []) if str(p).strip()],
            edited=bool(payload.get("edited", False)),
        )


def content_words(text: str) -> list[str]:
    """The words of a line that carry meaning, normalised for comparing.

    Normalised the aligner's way (:func:`~paathshaam.normalize.normalize_word`),
    so "चिड़िया" and "चिडिया" are one word, and with the stop words and the
    one-letter leftovers dropped.  Order is kept and repeats are kept, because
    a child who says the same word twice has still said it.
    """
    out: list[str] = []
    for word in split_words(text):
        normalized = normalize_word(word)
        if len(normalized) < 2 or normalized in STOP_WORDS:
            continue
        out.append(normalized)
    return out


# ---------------------------------------------------------------------------
# Asking the model.
# ---------------------------------------------------------------------------

#: What the model is asked to fill in.  Every field is required and nothing is
#: nullable, which keeps the schema inside what strict mode accepts everywhere.
RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "questions": {
            "type": "array",
            "description": (
                "Exactly two questions: the first a 'what happened' question, "
                "the second a 'why' question."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "kind": {
                        "type": "string",
                        "enum": list(QUESTION_KINDS),
                        "description": (
                            "what_happened for a question about a fact in the "
                            "passage; why for a question about a reason the "
                            "passage itself gives."
                        ),
                    },
                    "question": {
                        "type": "string",
                        "description": (
                            "The question, in the same language and script as "
                            "the passage, in at most 14 short words. It must be "
                            "answerable from this passage alone."
                        ),
                    },
                    "expected_answer": {
                        "type": "string",
                        "description": (
                            "The answer the passage gives, in one short line in "
                            "the same language as the passage."
                        ),
                    },
                    "key_points": {
                        "type": "array",
                        "description": (
                            "The two to four words the answer really turns on, "
                            "as they appear in the passage. A child who says "
                            "these has answered, whatever else they say."
                        ),
                        "items": {"type": "string"},
                    },
                },
                "required": ["kind", "question", "expected_answer", "key_points"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["questions"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = """\
You write questions for Class 3 children in an Indian government school, about \
one page of their own textbook that they have just read aloud on a phone call.

Write exactly two questions:
1. a "what happened" question, whose answer is a fact stated on the page;
2. a "why" question, whose answer is a reason the page itself gives.

Rules, and they matter more than being interesting:
- Both questions must be answerable from this page alone. Never ask about \
anything the page does not say, and never ask about the rest of the book.
- Never ask for an opinion, a feeling or a guess. Nothing like "did you like \
it", "what would you do", "was he right". Those cannot be marked fairly.
- Write in the same language and the same script as the passage.
- Short and plain. At most 14 easy words per question. One idea per question. \
A seven-year-old has to hold the question in their head while they think.
- The expected answer is one short line, in the same language, in the words the \
page itself uses.
- key_points are the two to four words the answer really turns on, written as \
they appear on the page. They are what a child's answer is compared against, so \
they must be words off this page, not words you chose yourself.
- Never ask the child to read anything, spell anything, or count words.
"""


def ask_the_model(
    passage_text: str,
    config: ScoringConfig,
    *,
    language_name: str = "",
    client: Any | None = None,
) -> dict[str, Any]:
    """Send the confirmed page to Sarvam 105B and get the two questions back."""
    client = client or build_client()
    said_language = (
        f"The class's language is {language_name}. " if language_name else ""
    )
    try:
        response = client.chat.completions_v2(
            model=config.chat_model,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        f"{said_language}Here is the page the child has just "
                        f"read aloud. Write the two questions about it.\n\n"
                        f"{passage_text.strip()}"
                    ),
                },
            ],
            temperature=0.0,
            max_tokens=config.chat_max_tokens,
            response_format={
                "type": "json_schema",
                "json_schema": {
                    "name": SCHEMA_NAME,
                    "strict": True,
                    "description": (
                        "Two questions a Class 3 child can answer from one "
                        "textbook page."
                    ),
                    "schema": RESPONSE_SCHEMA,
                },
            },
        )
    except Exception as exc:  # noqa: BLE001
        raise SarvamCallFailed(
            f"Sarvam 105B could not write questions for this page: "
            f"{describe_api_error(exc)}"
        ) from exc

    return fields_from_completion(response)


# ---------------------------------------------------------------------------
# Checking what it wrote.  Pure: no network, no key.
# ---------------------------------------------------------------------------


def check_questions(
    fields: dict[str, Any],
    passage_text: str,
    config: ScoringConfig,
) -> list[PageQuestion]:
    """Turn the model's reply into questions, or refuse it and say why.

    Six checks, and every one of them is a way the questions could be unfair to
    a child rather than merely untidy:

    1. there are exactly ``questions_per_page`` of them;
    2. one is a *what happened* and one is a *why*, in that order;
    3. neither the question nor the answer is empty;
    4. neither is longer than a Class 3 child can hold in their head;
    5. every key point is a word that is actually printed on the page;
    6. enough of the expected answer comes off the page for the question to be
       answerable from the page alone.

    Anything that fails is refused outright rather than patched up, because a
    patched-up question is a question nobody wrote.
    """
    raw = fields.get("questions")
    if not isinstance(raw, list):
        raise QuestionsRefused(
            "Sarvam 105B did not send a list of questions back",
            problems=[f"'questions' came back as {type(raw).__name__}"],
        )

    wanted = config.questions_per_page
    if len(raw) != wanted:
        raise QuestionsRefused(
            f"Sarvam 105B sent {len(raw)} questions, not {wanted}",
            problems=[f"expected exactly {wanted} questions"],
        )

    on_page = set(content_words(passage_text))
    if not on_page:
        raise QuestionsRefused(
            "there are no words on this page to ask a question about",
            problems=["the confirmed passage has no content words in it"],
        )

    problems: list[str] = []
    questions: list[PageQuestion] = []

    for index, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            problems.append(f"question {index} is not an object")
            continue
        question = PageQuestion.from_dict(item)
        expected_kind = QUESTION_KINDS[index - 1] if index <= len(QUESTION_KINDS) else None

        if expected_kind and question.kind != expected_kind:
            problems.append(
                f"question {index} is a {question.kind!r} question, and the "
                f"{'first' if index == 1 else 'second'} one has to be "
                f"{expected_kind!r}"
            )
        if not question.question:
            problems.append(f"question {index} is empty")
        if not question.expected_answer:
            problems.append(f"question {index} has no expected answer")
        if len(split_words(question.question)) > config.max_question_words:
            problems.append(
                f"question {index} is longer than {config.max_question_words} "
                "words, which is more than a Class 3 child can hold in their head"
            )
        if len(split_words(question.expected_answer)) > config.max_answer_words:
            problems.append(
                f"question {index}'s answer is longer than "
                f"{config.max_answer_words} words; it has to be one line"
            )

        points = [p for p in question.key_points if content_words(p)]
        off_page = [
            point
            for point in points
            if not set(content_words(point)) & on_page
        ]
        if not points:
            problems.append(f"question {index} has no key points to mark against")
        elif off_page:
            problems.append(
                f"question {index}'s key point(s) "
                + ", ".join(f"“{p}”" for p in off_page)
                + " are not printed on this page, so the question is not "
                "answerable from the page alone"
            )
        question.key_points = points

        answer_words = content_words(question.expected_answer)
        if answer_words:
            share = sum(1 for w in answer_words if w in on_page) / len(answer_words)
            if share < MIN_ANSWER_ON_PAGE:
                problems.append(
                    f"only {share:.0%} of question {index}'s answer is on the "
                    "page, so it is not answerable from the page alone"
                )

        questions.append(question)

    if problems:
        raise QuestionsRefused(
            "Sarvam 105B's questions were not something a Class 3 child can be "
            "asked from this page",
            problems=problems,
        )
    return questions


def write_questions(
    passage_text: str,
    config: ScoringConfig,
    *,
    language_name: str = "",
    client: Any | None = None,
) -> list[PageQuestion]:
    """Ask Sarvam 105B for the two questions, and check what it says.

    One model call.  This is the only paid call the whole understand-and-remember
    feature makes: everything after it - asking on the call, marking the answers,
    the recall, the teacher's list - runs with no key at all.
    """
    if not passage_text.strip():
        raise QuestionsRefused(
            "there is no page to ask a question about",
            problems=["the passage is empty"],
        )
    fields = ask_the_model(
        passage_text, config, language_name=language_name, client=client
    )
    return check_questions(fields, passage_text, config)

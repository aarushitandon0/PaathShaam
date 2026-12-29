"""The two questions Sarvam 105B writes about a confirmed page.

Every test here runs with **no API key**: the model is a fake client that hands
back whatever JSON the test wants, and the validator - which is the part that
has to be right, because it is what stands between a child and an unfair
question - is pure.
"""

from __future__ import annotations

import json

import pytest

from paathshaam.config import ScoringConfig
from paathshaam.normalize import normalize_word
from paathshaam.questions import (
    KIND_WHAT,
    KIND_WHY,
    PageQuestion,
    QuestionsRefused,
    check_questions,
    content_words,
    write_questions,
)
from paathshaam.sarvam_client import SarvamCallFailed

PASSAGE = (
    "हमारे गाँव में एक छोटा बाग है। उस बाग में आम और अमरूद के पेड़ हैं।\n"
    "सुबह-सुबह बच्चे वहाँ खेलने जाते हैं। एक दिन आरव ने बाग में एक चिड़िया देखी।\n"
    "चिड़िया का घोंसला पेड़ की ऊँची डाल पर था। उसमें तीन छोटे बच्चे थे।\n"
    "आरव रोज़ उनके लिए पानी रखने लगा। धीरे-धीरे चिड़िया उससे डरना भूल गई।"
)

GOOD = [
    {
        "kind": KIND_WHAT,
        "question": "आरव ने बाग में क्या देखा?",
        "expected_answer": "आरव ने बाग में एक चिड़िया देखी।",
        "key_points": ["चिड़िया", "आरव", "बाग"],
    },
    {
        "kind": KIND_WHY,
        "question": "चिड़िया आरव से डरना क्यों भूल गई?",
        "expected_answer": "आरव रोज़ उसके बच्चों के लिए पानी रखने लगा।",
        "key_points": ["पानी", "रोज़", "बच्चे"],
    },
]


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig()


# ---------------------------------------------------------------------------
# The words a question and an answer are compared on.
# ---------------------------------------------------------------------------


def test_content_words_drop_the_words_that_carry_nothing():
    """"और", "के", "है" never earn a mark: everybody says them."""
    words = content_words("चिड़िया का घोंसला पेड़ की डाल पर था और वह ऊँची है")

    # Normalised the aligner's way, so the nukta is already folded away.
    assert normalize_word("चिड़िया") in words
    assert "घोंसला" in words
    for carries_nothing in ("का", "की", "पर", "था", "और", "है"):
        assert carries_nothing not in words


def test_content_words_fold_one_spelling_into_another():
    """The aligner's own normalising, so a nukta is not a different word."""
    assert content_words("चिड़िया") == content_words("चिडिया")


# ---------------------------------------------------------------------------
# The validator: six ways a question can be unfair, and all six refused.
# ---------------------------------------------------------------------------


def test_two_good_questions_are_accepted(config):
    questions = check_questions({"questions": GOOD}, PASSAGE, config)

    assert [q.kind for q in questions] == [KIND_WHAT, KIND_WHY]
    assert questions[0].question.endswith("?")
    assert "चिड़िया" in questions[0].key_points
    assert questions[0].label == "what happened"
    assert questions[1].label == "why"


def test_the_wrong_number_of_questions_is_refused(config):
    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": GOOD[:1]}, PASSAGE, config)

    assert "1 questions" in str(caught.value)


def test_the_first_question_has_to_be_what_happened(config):
    """One "what happened" and one "why", in that order, or neither."""
    swapped = [dict(GOOD[1]), dict(GOOD[0])]

    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": swapped}, PASSAGE, config)

    assert any("has to be" in problem for problem in caught.value.problems)


def test_an_empty_question_is_refused(config):
    bad = [dict(GOOD[0], question="   "), dict(GOOD[1])]

    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": bad}, PASSAGE, config)

    assert any("is empty" in problem for problem in caught.value.problems)


def test_a_question_with_no_answer_is_refused(config):
    """A question nobody can mark is a question nobody should ask."""
    bad = [dict(GOOD[0], expected_answer=""), dict(GOOD[1])]

    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": bad}, PASSAGE, config)

    assert any("no expected answer" in problem for problem in caught.value.problems)


def test_a_question_too_long_for_a_class_3_child_is_refused(config):
    long_one = " ".join(["शब्द"] * (config.max_question_words + 2)) + "?"
    bad = [dict(GOOD[0], question=long_one), dict(GOOD[1])]

    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": bad}, PASSAGE, config)

    assert any("hold in their head" in problem for problem in caught.value.problems)


def test_a_key_point_not_printed_on_the_page_is_refused(config):
    """This is the "answerable from the page alone" rule, in its sharpest form.

    A child cannot answer from the page about a dog that is not on the page, and
    marking them down for not knowing about it would be the app's fault, not
    theirs.
    """
    bad = [dict(GOOD[0], key_points=["कुत्ता"]), dict(GOOD[1])]

    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": bad}, PASSAGE, config)

    assert any(
        "not answerable from the page alone" in problem
        for problem in caught.value.problems
    )


def test_an_answer_that_is_mostly_not_on_the_page_is_refused(config):
    """An answer the page does not give is an answer the child cannot give."""
    bad = [
        dict(
            GOOD[0],
            expected_answer="आरव शहर गया और उसने बाज़ार से मिठाई खरीदी",
            key_points=["आरव"],
        ),
        dict(GOOD[1]),
    ]

    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": bad}, PASSAGE, config)

    assert any("not answerable" in problem for problem in caught.value.problems)


def test_a_question_with_no_key_points_is_refused(config):
    bad = [dict(GOOD[0], key_points=[]), dict(GOOD[1])]

    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": bad}, PASSAGE, config)

    assert any("no key points" in problem for problem in caught.value.problems)


def test_a_page_with_no_words_on_it_is_refused(config):
    with pytest.raises(QuestionsRefused):
        check_questions({"questions": GOOD}, "   \n  ", config)


def test_questions_that_are_not_a_list_are_refused(config):
    with pytest.raises(QuestionsRefused) as caught:
        check_questions({"questions": "आरव ने क्या देखा?"}, PASSAGE, config)

    assert "did not send a list" in str(caught.value)


# ---------------------------------------------------------------------------
# The one model call, against a fake client.
# ---------------------------------------------------------------------------


class FakeCompletions:
    def __init__(self, payload: object):
        self.payload = payload
        self.calls: list[dict] = []

    def completions_v2(self, **kwargs):
        self.calls.append(kwargs)
        content = (
            self.payload
            if isinstance(self.payload, str)
            else json.dumps(self.payload, ensure_ascii=False)
        )
        return {
            "choices": [
                {"message": {"content": content}, "finish_reason": "stop"}
            ]
        }


class FakeClient:
    def __init__(self, payload: object):
        self.chat = FakeCompletions(payload)


def test_write_questions_asks_the_model_and_checks_what_it_says(config):
    client = FakeClient({"questions": GOOD})

    questions = write_questions(
        PASSAGE, config, language_name="Hindi", client=client
    )

    assert len(questions) == 2
    sent = client.chat.calls[0]
    assert sent["model"] == config.chat_model
    assert sent["temperature"] == 0.0
    # Strict structured output, exactly as paathshaam.understand asks for it.
    assert sent["response_format"]["json_schema"]["strict"] is True
    assert "Hindi" in sent["messages"][1]["content"]
    assert "चिड़िया" in sent["messages"][1]["content"]


def test_write_questions_refuses_an_empty_page(config):
    with pytest.raises(QuestionsRefused):
        write_questions("", config, client=FakeClient({"questions": GOOD}))


def test_a_reply_that_is_not_json_is_a_call_failure(config):
    with pytest.raises(SarvamCallFailed):
        write_questions(PASSAGE, config, client=FakeClient("not json at all"))


def test_a_bad_question_from_the_model_is_refused_not_patched_up(config):
    """A patched-up question is a question nobody wrote."""
    bad = [dict(GOOD[0], key_points=["हाथी"]), dict(GOOD[1])]

    with pytest.raises(QuestionsRefused):
        write_questions(PASSAGE, config, client=FakeClient({"questions": bad}))


# ---------------------------------------------------------------------------
# Round-tripping one question.
# ---------------------------------------------------------------------------


def test_a_question_survives_being_written_down_and_read_back():
    question = PageQuestion.from_dict(GOOD[0])

    again = PageQuestion.from_dict(question.to_dict())

    assert again == question


def test_an_edited_question_says_so():
    question = PageQuestion.from_dict({**GOOD[0], "edited": True})

    assert question.edited is True
    assert question.to_dict()["edited"] is True

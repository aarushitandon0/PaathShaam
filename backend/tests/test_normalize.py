"""Script detection, word splitting and normalisation. No API key needed."""

from __future__ import annotations

from paathshaam.normalize import (
    Transliterator,
    dominant_script,
    normalize_word,
    script_for_language,
    script_of,
    split_words,
    strip_marks,
    to_common_script,
)


def test_script_detection():
    assert script_of("बाग") == "Devanagari"
    assert script_of("baag") == "Latin"
    assert script_of("तळे") == "Devanagari"  # Marathi is Devanagari too
    assert script_of("32.") is None  # digits and punctuation have no script
    assert script_of("") is None


def test_dominant_script_of_a_code_mixed_line():
    """The majority script wins, which is what the passage is printed in."""
    assert dominant_script(split_words("मेरा phone number है")) == "Devanagari"
    assert dominant_script(split_words("मेरा फ़ोन नंबर है")) == "Devanagari"
    assert dominant_script(split_words("my phone number है")) == "Latin"
    assert dominant_script(split_words("32 .")) is None


def test_language_to_script():
    assert script_for_language("hi-IN") == "Devanagari"
    assert script_for_language("mr-IN") == "Devanagari"
    assert script_for_language("ta-IN") == "Tamil"
    assert script_for_language("xx-XX") is None


def test_punctuation_and_the_danda_are_stripped():
    assert strip_marks("बाग।") == "बाग"
    assert strip_marks("सुबह-सुबह") == "सुबहसुबह"
    assert strip_marks('"Hello,"') == "Hello"


def test_digits_survive_normalisation():
    assert normalize_word("page32") == "page32"
    assert normalize_word("३२") == "३२"


def test_case_folding():
    assert normalize_word("Baag") == normalize_word("baag") == "baag"
    assert normalize_word("BAAG") == "baag"


def test_the_nukta_is_folded_so_two_spellings_of_one_word_match():
    """फ़ोन and फोन are the same word to a child reading aloud."""
    assert normalize_word("फ़ोन") == normalize_word("फोन")


def test_zero_width_joiners_are_removed():
    assert normalize_word("क‍ख") == normalize_word("कख")


def test_split_words_uses_whitespace_only():
    words = split_words("एक छोटा बाग है। उसमें फूल थे!")
    assert words == ["एक", "छोटा", "बाग", "है।", "उसमें", "फूल", "थे!"]
    # A matra-joined or hyphenated word stays one word, as a teacher counts it.
    assert split_words("सुबह-सुबह बच्चे") == ["सुबह-सुबह", "बच्चे"]


def test_split_words_drops_punctuation_only_tokens():
    assert split_words("बाग -- है") == ["बाग", "है"]
    assert split_words("   ") == []


def test_to_common_script_leaves_matching_words_alone():
    words = ["एक", "छोटा", "बाग"]
    out, converted = to_common_script(words, "Devanagari", transliterate=lambda w, s: "X")
    assert out == words
    assert converted == 0  # nothing was sent to Sarvam


def test_to_common_script_only_converts_the_foreign_script_words():
    calls: list[tuple[str, str]] = []

    def fake(word: str, source_language_code: str) -> str:
        calls.append((word, source_language_code))
        return "फ़ोन"

    out, converted = to_common_script(
        ["मेरा", "phone", "है"], "Devanagari", transliterate=fake
    )
    assert out == ["मेरा", "फ़ोन", "है"]
    assert converted == 1
    assert calls == [("phone", "en-IN")]


def test_to_common_script_never_changes_the_word_count():
    """Indices must stay valid, so a transliteration that splits is collapsed."""
    out, _ = to_common_script(
        ["मेरा", "phone", "है"], "Devanagari", transliterate=lambda w, s: "फ़ो न"
    )
    assert len(out) == 3
    assert out[1] == "फ़ोन"


def test_to_common_script_without_a_transliterator_makes_no_calls():
    words = ["मेरा", "phone", "है"]
    out, converted = to_common_script(words, "Devanagari", transliterate=None)
    assert out == words
    assert converted == 0


def test_a_failed_transliteration_keeps_the_original_word():
    class Boom:
        class text:  # noqa: N801 - mimics the SDK's shape
            @staticmethod
            def transliterate(**_kwargs):
                raise RuntimeError("network down")

    transliterator = Transliterator("hi-IN", client=Boom())
    assert transliterator.transliterate("phone", "en-IN") == "phone"
    assert transliterator.failures == 1


def test_transliteration_answers_are_cached():
    calls = {"n": 0}

    class Fake:
        class text:  # noqa: N801
            @staticmethod
            def transliterate(**_kwargs):
                calls["n"] += 1

                class Response:
                    transliterated_text = "फ़ोन"

                return Response()

    transliterator = Transliterator("hi-IN", client=Fake())
    for _ in range(5):
        assert transliterator.transliterate("phone", "en-IN") == "फ़ोन"
    assert calls["n"] == 1  # one call for five uses of the same word


# ---------------------------------------------------------------------------
# Which languages a whole evening can actually run in.
# ---------------------------------------------------------------------------


def test_the_call_languages_are_the_ten_bulbul_speaks_plus_english():
    """Saaras and Document AI cover 22 languages; Bulbul covers 10 plus English.

    A call needs a voice, so the narrower set is the real ceiling, and this
    table is what the agent's ``initial_language_name`` override is built from.
    """
    from paathshaam.normalize import CALL_LANGUAGE_NAMES

    assert set(CALL_LANGUAGE_NAMES) == {
        "hi-IN", "bn-IN", "gu-IN", "kn-IN", "ml-IN",
        "mr-IN", "od-IN", "pa-IN", "ta-IN", "te-IN",
        "en-IN",
    }
    indian = set(CALL_LANGUAGE_NAMES) - {"en-IN"}
    assert len(indian) == 10


def test_every_call_language_has_a_script_we_can_compare_in():
    """A reading is scored by putting both texts in one script, so each of the
    ten has to be in the script table too."""
    from paathshaam.normalize import CALL_LANGUAGE_NAMES, LANGUAGE_TO_SCRIPT

    for code in CALL_LANGUAGE_NAMES:
        assert code in LANGUAGE_TO_SCRIPT, code


def test_odia_is_od_in_and_never_or_in():
    """Sarvam splits the two codes by endpoint. Every API Paathshaam calls -
    speech to text, text to speech, transliteration, Document AI - uses od-IN;
    or-IN belongs to realtime STT, Dictate, Dubbing and Document Translation."""
    from paathshaam.normalize import (
        CALL_LANGUAGE_NAMES,
        LANGUAGE_TO_SCRIPT,
        SCRIPT_TO_LANGUAGE,
    )

    assert CALL_LANGUAGE_NAMES["od-IN"] == "Odia"
    assert SCRIPT_TO_LANGUAGE["Oriya"] == "od-IN"
    assert "or-IN" not in CALL_LANGUAGE_NAMES
    assert "or-IN" not in LANGUAGE_TO_SCRIPT


def test_a_language_we_cannot_speak_leaves_the_agent_on_its_own_default():
    """Better the agent's configured language than a name the dashboard does
    not know and a call that fails."""
    from paathshaam.normalize import call_language_name

    assert call_language_name("mr-IN") == "Marathi"
    assert call_language_name("sat-IN") is None   # Saaras has it, Bulbul does not
    assert call_language_name("") is None


# ---------------------------------------------------------------------------
# The two interchangeable nasal marks.
#
# Found on a real call: the page printed गेहूँ, Saaras returned गेहूं, and the
# pair scored 0.80 similar - under every threshold in the app. The printed word
# was marked unsure, and an answer of "गेहूं" to a question whose expected
# answer was "गेहूँ" was marked **not understood**, for a child who had it right.
# ---------------------------------------------------------------------------


def test_chandrabindu_and_anusvara_are_one_word():
    """गेहूँ as printed and गेहूं as transcribed are the same word."""
    from paathshaam.normalize import normalize_word

    assert normalize_word("गेहूँ") == normalize_word("गेहूं")
    assert normalize_word("हँसी") == normalize_word("हंसी")


def test_folding_the_nasals_does_not_merge_different_words():
    """The mark is folded, never dropped: हस and हंस stay two words."""
    from paathshaam.normalize import normalize_word

    assert normalize_word("हस") != normalize_word("हंस")
    assert normalize_word("बाग") != normalize_word("बाघ")


def test_an_answer_spelled_with_the_other_nasal_is_still_understood():
    """The bug as the child met it, end to end."""
    from paathshaam.comprehension import PageQuestion, mark_answer
    from paathshaam.config import ScoringConfig

    question = PageQuestion(
        kind="what_happened",
        question="अगली बार किसान ने क्या बोया?",
        expected_answer="गेहूँ",
        key_points=["गेहूँ"],
    )

    mark = mark_answer(question, "अगली बार किसान ने गेहूं बो दिए।", ScoringConfig())

    assert mark.mark == "understood"

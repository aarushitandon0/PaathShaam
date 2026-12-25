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

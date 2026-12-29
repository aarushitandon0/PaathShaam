"""Putting the printed passage and the child's transcript into the same form.

Three steps, in order (METHODOLOGY.md step 3):

1. Script. If a word is written in a different script from the rest of the
   passage, Sarvam's transliteration API is used to bring it across. Nothing is
   sent when the scripts already agree, which is the normal case for a Hindi or
   Marathi passage read in Devanagari, so most scorings make no network call
   here at all.
2. Case folding.
3. Punctuation, Devanagari danda and script noise removed.

Everything except the transliteration call is pure Python, so the alignment
tests run with no API key.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Callable, Iterable

# Unicode script ranges we care about for Indian-language reading passages:
# (name, first code point, last code point).
_SCRIPT_RANGES: tuple[tuple[str, int, int], ...] = (
    ("Latin", 0x0041, 0x024F),
    ("Devanagari", 0x0900, 0x097F),
    ("Devanagari", 0xA8E0, 0xA8FF),  # Devanagari Extended
    ("Bengali", 0x0980, 0x09FF),
    ("Gurmukhi", 0x0A00, 0x0A7F),
    ("Gujarati", 0x0A80, 0x0AFF),
    ("Oriya", 0x0B00, 0x0B7F),
    ("Tamil", 0x0B80, 0x0BFF),
    ("Telugu", 0x0C00, 0x0C7F),
    ("Kannada", 0x0C80, 0x0CFF),
    ("Malayalam", 0x0D00, 0x0D7F),
)

# Language code to use when transliterating into a script.
SCRIPT_TO_LANGUAGE: dict[str, str] = {
    "Devanagari": "hi-IN",
    "Latin": "en-IN",
    "Bengali": "bn-IN",
    "Gurmukhi": "pa-IN",
    "Gujarati": "gu-IN",
    "Oriya": "od-IN",
    "Tamil": "ta-IN",
    "Telugu": "te-IN",
    "Kannada": "kn-IN",
    "Malayalam": "ml-IN",
}

# Which script a BCP-47 code is normally written in.
LANGUAGE_TO_SCRIPT: dict[str, str] = {
    "hi-IN": "Devanagari",
    "mr-IN": "Devanagari",
    "ne-IN": "Devanagari",
    "kok-IN": "Devanagari",
    "sa-IN": "Devanagari",
    "mai-IN": "Devanagari",
    "doi-IN": "Devanagari",
    "brx-IN": "Devanagari",
    "en-IN": "Latin",
    "bn-IN": "Bengali",
    "as-IN": "Bengali",
    "pa-IN": "Gurmukhi",
    "gu-IN": "Gujarati",
    "od-IN": "Oriya",
    "ta-IN": "Tamil",
    "te-IN": "Telugu",
    "kn-IN": "Kannada",
    "ml-IN": "Malayalam",
}

#: The ten Indian languages plus English that Paathshaam can run a whole
#: evening in, with the display name Voice Agents'
#: ``app_overrides.initial_language_name`` takes (a name such as "Hindi", not a
#: BCP-47 code).
#:
#: Why exactly these: Saaras and Document AI both cover all 22 Constitutionally
#: recognised languages plus English, but **Bulbul covers 10 Indian languages
#: plus English**, and transliteration covers the same 10.  A call needs a voice
#: and a reading needs one script to be compared in, so the narrower of the
#: three is the real ceiling, and listing anything wider here would promise a
#: call that cannot be spoken.
#:
#: Odia is ``od-IN`` here, not ``or-IN``: Sarvam's own agent-instructions page
#: splits the two, and ``od-IN`` is the spelling speech-to-text, text-to-speech,
#: translation, transliteration and Document AI all use.  ``or-IN`` belongs to
#: realtime STT, Dictate, Dubbing and Document Translation, none of which
#: Paathshaam calls.
CALL_LANGUAGE_NAMES: dict[str, str] = {
    "hi-IN": "Hindi",
    "bn-IN": "Bengali",
    "gu-IN": "Gujarati",
    "kn-IN": "Kannada",
    "ml-IN": "Malayalam",
    "mr-IN": "Marathi",
    "od-IN": "Odia",
    "pa-IN": "Punjabi",
    "ta-IN": "Tamil",
    "te-IN": "Telugu",
    "en-IN": "English",
}


def call_language_name(language_code: str) -> str | None:
    """The display name for a family's language, or ``None`` if we have none.

    ``None`` means the agent is left on its own configured starting language
    rather than being handed a name the dashboard may not know: a language the
    agent was never set up for would fail the call, and a call that does not
    happen is worse than a call in the agent's default language.
    """
    return CALL_LANGUAGE_NAMES.get((language_code or "").strip())


# Characters that carry no information for "did the child say this word":
# U+093C nukta, U+0951-U+0954 Vedic accents, zero-width joiners, BOM.
_NOISE_CHARS = dict.fromkeys(
    [0x093C, 0x0951, 0x0952, 0x0953, 0x0954, 0x200C, 0x200D, 0xFEFF], None
)

# Nasal marks that stand in for each other in ordinary spelling, folded to one
# form rather than dropped - dropping them would make "हस" and "हंस" the same
# word, which they are not.
#
# Chandrabindu (ँ) and anusvara (ं) are written interchangeably across printed
# Hindi, and Saaras returns whichever it likes: a textbook printing गेहूँ comes
# back as गेहूं on about half the calls.  Before this fold, that pair scored
# 0.80 similar - under every threshold in the app - so the printed word was
# marked *unsure* on the page, and, worse, an answer of "गेहूं" to a question
# whose expected answer was "गेहूँ" was marked **not understood**.  Found on a
# real call: the child answered correctly and was recorded as not having
# followed the story, which two evenings running would have raised an alert to
# the teacher about a child who had it right.
#
# Folding can only ever move a word towards *correct*, never towards *wrong*.
# The other Devanagari nasals are left alone: candrabindu and anusvara are the
# only pair a printer and a recogniser swap freely.
_NASAL_FOLD = {0x0901: "ं"}

_WORD_SPLIT_RE = re.compile(r"\s+", re.UNICODE)


def script_of(text: str) -> str | None:
    """Return the dominant script of a string, or None if it has no letters.

    Digits and punctuation are ignored, so "32." has no script.
    """
    counts: Counter[str] = Counter()
    for char in text:
        if not char.isalpha():
            continue
        code = ord(char)
        for name, lo, hi in _SCRIPT_RANGES:
            if lo <= code <= hi:
                counts[name] += 1
                break
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def dominant_script(words: Iterable[str]) -> str | None:
    """Return the script most of the given words are written in."""
    counts: Counter[str] = Counter()
    for word in words:
        script = script_of(word)
        if script:
            counts[script] += 1
    if not counts:
        return None
    return counts.most_common(1)[0][0]


def strip_marks(text: str) -> str:
    """Remove punctuation, symbols and script noise; keep letters and digits.

    Also folds the two interchangeable Devanagari nasal marks together, so a
    page printing गेहूँ and a transcript saying गेहूं are one word.  See
    :data:`_NASAL_FOLD`.
    """
    text = unicodedata.normalize("NFC", text)
    text = text.translate(_NOISE_CHARS)
    text = text.translate(_NASAL_FOLD)
    kept = []
    for char in text:
        category = unicodedata.category(char)
        # punctuation, symbol, control, separator
        if category[0] in ("P", "S", "C", "Z"):
            continue
        kept.append(char)
    return "".join(kept)


def normalize_word(word: str) -> str:
    """Lowercase one word and strip punctuation and script noise.

    This is the form the aligner compares. It never changes a word's letters,
    so "baag" and "bag" stay different words.
    """
    return strip_marks(word.casefold())


def split_words(text: str) -> list[str]:
    """Split a passage or transcript into words, dropping anything empty.

    Only whitespace splits words, so a hyphenated or matra-joined word stays one
    word, which is how a teacher counts it on the page.
    """
    words = [w for w in _WORD_SPLIT_RE.split(text.strip()) if w]
    return [w for w in words if normalize_word(w)]


class Transliterator:
    """Brings words into one script using Sarvam's transliteration API.

    The API takes one string per call and has no batch form, so answers are
    cached per word. A passage read in its own script costs nothing; a
    code-mixed transcript costs one call per distinct foreign-script word.
    """

    def __init__(
        self,
        target_language_code: str,
        *,
        client: object | None = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.target_language_code = target_language_code
        self._client = client
        self._timeout = timeout_seconds
        self._cache: dict[tuple[str, str], str] = {}
        self.failures = 0

    def _get_client(self):  # pragma: no cover - needs a key
        if self._client is None:
            from .sarvam_client import build_client

            self._client = build_client(timeout_seconds=self._timeout)
        return self._client

    def transliterate(self, word: str, source_language_code: str) -> str:
        """Transliterate one word, caching the answer.

        On any API failure the original word is returned unchanged: a word in
        the wrong script is better than no score at all, and it will end up
        "unsure" rather than wrong.
        """
        key = (source_language_code, word)
        if key in self._cache:
            return self._cache[key]
        try:
            response = self._get_client().text.transliterate(
                input=word,
                source_language_code=source_language_code,
                target_language_code=self.target_language_code,
                numerals_format="native",
            )
            result = (response.transliterated_text or word).strip() or word
        except Exception:  # noqa: BLE001 - one word must never break a reading
            self.failures += 1
            result = word
        self._cache[key] = result
        return result


def to_common_script(
    words: list[str],
    target_script: str,
    *,
    transliterate: Callable[[str, str], str] | None = None,
) -> tuple[list[str], int]:
    """Bring every word into the target script.

    The callable is invoked only for words already in some other script; pass
    None to leave them alone, which is what the offline unit tests do.

    Returns the converted words and how many were actually converted. The list
    length never changes, so word indices stay valid.
    """
    target_language = SCRIPT_TO_LANGUAGE.get(target_script)
    if transliterate is None or target_language is None:
        return list(words), 0

    converted = 0
    out: list[str] = []
    for word in words:
        script = script_of(word)
        if script is None or script == target_script:
            out.append(word)
            continue
        source_language = SCRIPT_TO_LANGUAGE.get(script)
        if source_language is None:
            out.append(word)
            continue
        new_word = transliterate(word, source_language)
        # A transliteration that gained whitespace would break the one-word-in,
        # one-word-out contract that keeps indices valid, so collapse it back.
        new_word = "".join(new_word.split()) or word
        out.append(new_word)
        converted += 1
    return out, converted


def script_for_language(language_code: str) -> str | None:
    """The script a language is normally printed in, e.g. hi-IN to Devanagari."""
    return LANGUAGE_TO_SCRIPT.get(language_code)

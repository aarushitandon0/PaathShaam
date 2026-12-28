"""A labelled test reading: one made-up child, four mistakes planted on purpose.

Why this exists: the scoring engine is the heart of Paathshaam, and until now it
had only been tested against hand-written transcripts in unit tests and against
readings whose mistakes nobody had written down first.  This module writes the
mistakes down *before* the audio is made, so the engine can be marked against an
answer key instead of against an opinion.

The reading is **not a child**.  It is Bulbul reading a deliberately corrupted
copy of the passage, pitch-raised to sound younger over a noisy line.  Every
file it produces, and every screen it appears on, says so.  Nothing here is ever
labelled a real reading.

Four mistakes are planted, one of each kind a child actually makes:

===============  ====================================================
``skipped``      a word left out altogether
``misread``      a word read as a similar-looking one (बाग as बाघ)
``repeated``     a word said twice
``long_pause``   about two seconds of hesitation before a hard word
===============  ====================================================

Everything in this module is pure Python: the child's version, the answer key
and the marking all run with no API key, so the test that checks them does too.
Making the audio and scoring it is :mod:`scripts.make_synthetic_reading`, which
is the only part that spends anything.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .config import REPO_ROOT
from .models import WordStatus
from .normalize import normalize_word, split_words

#: Where the synthetic reading and its answer key live.  The folder is
#: git-ignored because real readings go here too; the four synthetic files are
#: named exceptions in ``.gitignore`` because they hold no child's voice and no
#: child's words.
SYNTHETIC_DIR = REPO_ROOT / "samples" / "readings"

#: The passage the synthetic child is reading.
SYNTHETIC_PASSAGE = REPO_ROOT / "samples" / "hindi_class3_baag.txt"
SYNTHETIC_LANGUAGE = "hi-IN"

#: The audio, the child's version of the text, the answer key, the cached score
#: and the marking.  Only the first is audio, and only the first is git-ignored.
SYNTHETIC_WAV = SYNTHETIC_DIR / "synthetic_child_reading.wav"
SYNTHETIC_TEXT = SYNTHETIC_DIR / "synthetic_child_reading.text.txt"
SYNTHETIC_MISTAKES = SYNTHETIC_DIR / "synthetic_mistakes.json"
SYNTHETIC_REPORT = SYNTHETIC_DIR / "synthetic_child_reading.report.json"
SYNTHETIC_CHECK = SYNTHETIC_DIR / "synthetic_check.json"

#: The ``source`` a reading scored from this audio is stored under, and the
#: words the teacher's screen shows beside it.  It is deliberately neither
#: ``simulated`` nor ``recording``: it is a real scoring run over audio that is
#: not a real child, and both halves of that have to be visible.
SOURCE_SYNTHETIC = "synthetic"
SYNTHETIC_LABEL = "synthetic test reading (Bulbul voice, planted mistakes)"

#: Which demo child's row the synthetic reading fills, when the audio and its
#: cached score are both present.  Kabir, not Aarav: this reading comes out *on
#: track* (a Bulbul voice reads faster than any Class 3 child), and taking over
#: Aarav's row would leave the morning list with nobody who needs help, which is
#: the one thing that screen exists to show.  Kabir's simulated row was on track
#: already, so the shape of the list is unchanged.
SYNTHETIC_FOR_CHILD = "kabir"

#: What stands in for the hesitation in the text handed to Bulbul.  A comma is
#: not spoken, and it gives Bulbul a natural short break at exactly the place
#: the two-second pause is later spliced in.
PAUSE_TEXT = ","

#: How long the planted hesitation is, in seconds.
PAUSE_SECONDS = 2.0


class SyntheticError(RuntimeError):
    """The planted mistakes do not fit the passage they were planted in."""


@dataclass(frozen=True)
class PlantedMistake:
    """One mistake planted in the synthetic reading, written down in advance.

    ``word`` and ``occurrence`` say which word of the printed passage this is
    about - the second ``बाग`` rather than just "बाग" - so the answer key can
    never drift from the passage it was written for.

    ``expected`` is what the engine is *hoped* to say, and nothing in the
    marking depends on it: a mistake the engine marks differently is reported as
    found, missed or unsure exactly as it came out.
    """

    kind: str
    word: str
    occurrence: int
    detail: str
    expected: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "word": self.word,
            "occurrence": self.occurrence,
            "detail": self.detail,
            "expected_status": list(self.expected),
        }


#: The answer key.  Written before the audio was made and never tuned to it.
#:
#: ``बाग`` heard as ``बाघ`` is one letter away from the printed word, and
#: METHODOLOGY.md's second unsure rule says a word that close is unsure however
#: low its similarity, because one letter is exactly what a phone line invents.
#: So *unsure* is the honest expectation there, not *wrong*: the engine is
#: supposed to refuse to call it.
PLANTED: tuple[PlantedMistake, ...] = (
    PlantedMistake(
        kind="skipped",
        word="ऊँची",
        occurrence=1,
        detail="left out altogether",
        expected=(WordStatus.SKIPPED.value,),
    ),
    PlantedMistake(
        kind="misread",
        word="बाग",
        occurrence=1,
        detail="read as बाघ, one letter away",
        expected=(WordStatus.UNSURE.value, WordStatus.WRONG.value),
    ),
    PlantedMistake(
        kind="repeated",
        word="चिड़िया",
        occurrence=1,
        detail="said twice",
        expected=(WordStatus.CORRECT.value,),
    ),
    PlantedMistake(
        kind="long_pause",
        word="चहचहाने",
        occurrence=1,
        detail=f"about {PAUSE_SECONDS:.0f} seconds of hesitation before this word",
        expected=(WordStatus.CORRECT.value,),
    ),
)

#: What the misread word is actually read as.
MISREAD_AS = "बाघ"


def _strip_edge_punctuation(word: str) -> str:
    """Take punctuation off both ends of a word, leaving every letter alone."""
    import unicodedata

    return word.strip().strip("".join(
        char
        for char in word
        if unicodedata.category(char)[0] in ("P", "S")
    )) or word.strip()


def passage_index_of(words: list[str], word: str, occurrence: int) -> int:
    """Index of the ``occurrence``-th printed ``word``, counting from 1.

    Compared on the normalised form, so the printed "बाग।" and the key's "बाग"
    are the same word.
    """
    target = normalize_word(word)
    seen = 0
    for index, candidate in enumerate(words):
        if normalize_word(candidate) == target:
            seen += 1
            if seen == occurrence:
                return index
    raise SyntheticError(
        f"the passage has no {occurrence} occurrence(s) of {word!r}, so the "
        "answer key does not belong to this passage"
    )


@dataclass(frozen=True)
class ChildVersion:
    """The corrupted reading, ready for Bulbul.

    ``pause_char_offset`` is where the hesitation falls in ``text``, as a
    character count.  The audio stage uses it to guess roughly where in the
    recording to look for the break Bulbul left at the comma, and splices the
    two seconds of silence into that break.
    """

    text: str
    words: list[str]
    pause_char_offset: int
    pause_before_word: str
    mistakes: tuple[PlantedMistake, ...]

    @property
    def pause_fraction(self) -> float:
        """Where the hesitation falls, as a share of the way through the text."""
        return self.pause_char_offset / max(1, len(self.text))

    def to_dict(self) -> dict[str, Any]:
        return {
            "what_this_is": (
                "A synthetic test reading: Bulbul reading a deliberately "
                "corrupted copy of samples/hindi_class3_baag.txt. It is NOT a "
                "child and is never labelled a real reading."
            ),
            "passage": str(SYNTHETIC_PASSAGE.relative_to(REPO_ROOT)).replace(
                "\\", "/"
            ),
            "language_code": SYNTHETIC_LANGUAGE,
            "child_version_text": self.text,
            "pause_seconds": PAUSE_SECONDS,
            "pause_before_word": self.pause_before_word,
            "pause_char_offset": self.pause_char_offset,
            "mistakes": [m.to_dict() for m in self.mistakes],
        }


def build_child_version(
    passage_text: str, mistakes: Iterable[PlantedMistake] = PLANTED
) -> ChildVersion:
    """Corrupt the passage the way the answer key says, and nowhere else.

    The child's version is built *from* the passage and the key, so the two can
    never disagree: changing the key changes the text that is spoken.
    """
    passage_words = split_words(passage_text)
    if not passage_words:
        raise SyntheticError("the passage has no words in it")

    mistakes = tuple(mistakes)
    by_kind = {m.kind: m for m in mistakes}
    for required in ("skipped", "misread", "repeated", "long_pause"):
        if required not in by_kind:
            raise SyntheticError(f"the answer key has no {required} mistake in it")

    skip_at = passage_index_of(
        passage_words, by_kind["skipped"].word, by_kind["skipped"].occurrence
    )
    misread_at = passage_index_of(
        passage_words, by_kind["misread"].word, by_kind["misread"].occurrence
    )
    repeat_at = passage_index_of(
        passage_words, by_kind["repeated"].word, by_kind["repeated"].occurrence
    )
    pause_at = passage_index_of(
        passage_words, by_kind["long_pause"].word, by_kind["long_pause"].occurrence
    )

    spoken: list[str] = []
    pause_char_offset = 0
    for index, word in enumerate(passage_words):
        if index == pause_at:
            # The comma goes on the end of the word before, where Bulbul will
            # leave a short break for the two seconds to be spliced into.
            if spoken:
                spoken[-1] = spoken[-1] + PAUSE_TEXT
            pause_char_offset = len(" ".join(spoken))
        if index == skip_at:
            continue
        if index == misread_at:
            # Keep whatever punctuation was printed on the word; only the
            # letters are misread.
            spoken.append(word.replace(by_kind["misread"].word, MISREAD_AS))
            continue
        spoken.append(word)
        if index == repeat_at:
            # A repeated word is said again without its punctuation: a child
            # repeats the word, not the full stop.  Only punctuation is taken
            # off, never a letter or a matra - normalising here would drop the
            # nukta and turn चिड़िया into चिडिया, which is a different sound and
            # would make the repeat a second, unplanned mistake.
            spoken.append(_strip_edge_punctuation(word))

    return ChildVersion(
        text=" ".join(spoken),
        words=[w for w in spoken],
        pause_char_offset=pause_char_offset,
        pause_before_word=by_kind["long_pause"].word,
        mistakes=mistakes,
    )


# ---------------------------------------------------------------------------
# Marking the engine against the answer key.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MistakeVerdict:
    """How the engine did on one planted mistake."""

    mistake: PlantedMistake
    #: ``caught``, ``unsure`` or ``missed``.
    outcome: str
    #: What the engine actually said about the word, in plain words.
    engine_said: str
    status: str | None = None
    heard: str | None = None
    similarity: float | None = None
    gap_seconds: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.mistake.to_dict(),
            "outcome": self.outcome,
            "engine_said": self.engine_said,
            "status": self.status,
            "heard": self.heard,
            "similarity": self.similarity,
            "gap_seconds": self.gap_seconds,
        }


#: The three outcomes, in the order the report prints them.
OUTCOMES = ("caught", "unsure", "missed")


def _word_row(report: dict[str, Any], index: int) -> dict[str, Any]:
    for word in report.get("words", []):
        if int(word.get("index", -1)) == index:
            return word
    raise SyntheticError(
        f"the scored report has no word at index {index}; it was scored against "
        "a different passage"
    )


def _gap_before(report: dict[str, Any], index: int) -> float | None:
    """Seconds of silence between the previous timed word and this one."""
    rows = sorted(report.get("words", []), key=lambda w: int(w.get("index", 0)))
    this = _word_row(report, index)
    start = this.get("start")
    if start is None:
        return None
    previous_end = None
    for word in rows:
        if int(word.get("index", 0)) >= index:
            break
        if word.get("end") is not None:
            previous_end = float(word["end"])
    if previous_end is None:
        return None
    return float(start) - previous_end


def mark_one(
    mistake: PlantedMistake,
    report: dict[str, Any],
    passage_words: list[str],
    *,
    pause_tolerance: float = 0.5,
) -> MistakeVerdict:
    """Mark the engine on one planted mistake, honestly.

    ``caught`` means the engine said what the mistake was.  ``unsure`` means it
    refused to judge the word, which is the fair answer for a near miss and is
    counted separately rather than as a pass or a fail.  ``missed`` means it saw
    nothing wrong.
    """
    index = passage_index_of(passage_words, mistake.word, mistake.occurrence)
    row = _word_row(report, index)
    status = str(row.get("status") or "")
    heard = row.get("heard")
    similarity = row.get("similarity")

    if mistake.kind == "skipped":
        if status == WordStatus.SKIPPED.value:
            outcome, said = "caught", "marked skipped"
        elif status == WordStatus.UNSURE.value:
            outcome, said = "unsure", "not judged: left in grey, never wrong"
        elif status == WordStatus.WRONG.value:
            outcome, said = (
                "caught",
                "marked wrong rather than skipped - the mistake was seen, "
                "under a different name",
            )
        else:
            outcome, said = "missed", f"marked {status}"
        return MistakeVerdict(
            mistake, outcome, said, status=status, heard=heard, similarity=similarity
        )

    if mistake.kind == "misread":
        if status == WordStatus.WRONG.value:
            outcome, said = "caught", f"marked wrong, heard {heard!r}"
        elif status == WordStatus.UNSURE.value:
            outcome, said = (
                "unsure",
                f"not judged: heard {heard!r}, one letter away, so the unsure "
                "rule refused to mark the child wrong",
            )
        elif status == WordStatus.SKIPPED.value:
            outcome, said = "caught", "marked skipped: the misread word did not match"
        else:
            outcome, said = "missed", f"marked {status}, heard {heard!r}"
        return MistakeVerdict(
            mistake, outcome, said, status=status, heard=heard, similarity=similarity
        )

    if mistake.kind == "repeated":
        extras = [
            normalize_word(word) for word in report.get("extra_words", []) or []
        ]
        repeated = normalize_word(mistake.word) in extras
        kept_correct = status == WordStatus.CORRECT.value
        if repeated and kept_correct:
            outcome = "caught"
            said = (
                "the printed word stayed correct and the repeat was listed as "
                "said but not on the page"
            )
        elif repeated:
            outcome = "caught"
            said = (
                f"the repeat was listed as said but not on the page, but the "
                f"printed word was marked {status}"
            )
        elif kept_correct:
            outcome = "missed"
            said = (
                "the printed word stayed correct, but the repeat was not "
                "reported anywhere"
            )
        elif status == WordStatus.UNSURE.value:
            outcome, said = "unsure", "the repeat confused the word into grey"
        else:
            outcome, said = "missed", f"the printed word was marked {status}"
        return MistakeVerdict(
            mistake, outcome, said, status=status, heard=heard, similarity=similarity
        )

    if mistake.kind == "long_pause":
        gap = _gap_before(report, index)
        if gap is None:
            return MistakeVerdict(
                mistake,
                "missed",
                "no timestamps either side of the hesitation, so it is invisible",
                status=status,
                heard=heard,
                similarity=similarity,
            )
        if gap >= PAUSE_SECONDS - pause_tolerance:
            outcome = "caught"
            said = (
                f"{gap:.1f}s of silence before the word in the timestamps, and "
                f"the word itself was marked {status}"
            )
        elif gap >= pause_tolerance:
            outcome = "unsure"
            said = (
                f"only {gap:.1f}s of silence shows in the timestamps, less than "
                f"the {PAUSE_SECONDS:.0f}s planted"
            )
        else:
            outcome = "missed"
            said = f"the timestamps show no pause ({gap:.1f}s)"
        return MistakeVerdict(
            mistake,
            outcome,
            said,
            status=status,
            heard=heard,
            similarity=similarity,
            gap_seconds=round(gap, 2),
        )

    raise SyntheticError(f"no way to mark a {mistake.kind!r} mistake")


def mark_report(
    report: dict[str, Any],
    passage_text: str,
    mistakes: Iterable[PlantedMistake] = PLANTED,
) -> list[MistakeVerdict]:
    """Mark every planted mistake against one scored report."""
    passage_words = split_words(passage_text)
    return [mark_one(m, report, passage_words) for m in mistakes]


def tally(verdicts: Iterable[MistakeVerdict]) -> dict[str, int]:
    """How many planted mistakes were caught, left unsure and missed."""
    counts = {outcome: 0 for outcome in OUTCOMES}
    for verdict in verdicts:
        counts[verdict.outcome] += 1
    counts["total"] = sum(counts[o] for o in OUTCOMES)
    return counts


def load_cached_report(path: Path = SYNTHETIC_REPORT) -> dict[str, Any] | None:
    """The scored report saved beside the audio, if there is one.

    The demo export reads this instead of scoring the audio again, so a rebuilt
    demo costs nothing and needs no API key.
    """
    import json

    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) and payload.get("words") else None

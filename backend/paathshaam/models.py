"""The small data types that travel between the scoring stages."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class WordStatus(str, Enum):
    """What the app decided about one word of the printed passage.

    ``UNSURE`` is the fairness valve: a word the app may have misheard, or one
    read over unclear audio, is never ``WRONG``.
    """

    CORRECT = "correct"
    WRONG = "wrong"
    SKIPPED = "skipped"
    UNSURE = "unsure"


@dataclass(frozen=True)
class AudioChunk:
    """One piece of a reading, short enough for a synchronous Saaras request.

    ``offset_seconds`` is where this chunk begins in the full recording, so word
    timestamps can be put back on the recording's own timeline.
    """

    index: int
    offset_seconds: float
    duration_seconds: float
    path: str
    #: True when the chunk had to be cut mid-speech because no pause was found.
    #: Words touching a hard cut are treated as unclear.
    hard_cut_start: bool = False
    hard_cut_end: bool = False

    @property
    def end_seconds(self) -> float:
        return self.offset_seconds + self.duration_seconds


@dataclass
class SpokenWord:
    """One word Saaras heard, on the full recording's timeline."""

    text: str
    start: float | None
    end: float | None
    #: Index of the chunk this word came from.
    chunk_index: int = 0
    #: dB of this word's audio above the recording's noise floor.  ``None`` when
    #: it could not be measured (no timestamp, or no audio available).
    clarity_db: float | None = None
    #: True when the word sits against a cut made without a pause, so part of it
    #: may be missing.
    at_hard_cut: bool = False

    @property
    def is_clear(self) -> bool:
        """Whether we have any reason to doubt this word's audio."""
        return not self.at_hard_cut and self.start is not None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "start": self.start,
            "end": self.end,
            "chunk_index": self.chunk_index,
            "clarity_db": self.clarity_db,
            "at_hard_cut": self.at_hard_cut,
        }


@dataclass
class WordResult:
    """The verdict on one word of the printed passage."""

    index: int
    passage_word: str
    normalized: str
    status: WordStatus
    #: What the child was heard to say in this word's place, if anything.
    heard: str | None = None
    #: 0..1 similarity between the passage word and what was heard.
    similarity: float | None = None
    start: float | None = None
    end: float | None = None
    clarity_db: float | None = None
    #: Short, teacher-readable explanation of why this status was chosen.
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "passage_word": self.passage_word,
            "normalized": self.normalized,
            "status": self.status.value,
            "heard": self.heard,
            "similarity": (
                None if self.similarity is None else round(self.similarity, 3)
            ),
            "start": self.start,
            "end": self.end,
            "clarity_db": (
                None if self.clarity_db is None else round(self.clarity_db, 1)
            ),
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "WordResult":
        """Rebuild one word's verdict from :meth:`to_dict`'s output."""
        return cls(
            index=int(payload["index"]),
            passage_word=str(payload["passage_word"]),
            normalized=str(payload.get("normalized") or ""),
            status=WordStatus(str(payload["status"])),
            heard=payload.get("heard"),
            similarity=payload.get("similarity"),
            start=payload.get("start"),
            end=payload.get("end"),
            clarity_db=payload.get("clarity_db"),
            reason=str(payload.get("reason") or ""),
        )


@dataclass
class ReadingReport:
    """Everything the teacher's morning list needs for one child."""

    language_code: str
    words: list[WordResult] = field(default_factory=list)
    #: Words the child said that are not in the passage at all.
    extra_words: list[str] = field(default_factory=list)
    wcpm: float | None = None
    reading_seconds: float | None = None
    needs_help: bool = False
    needs_help_reasons: list[str] = field(default_factory=list)
    thresholds: dict[str, Any] = field(default_factory=dict)
    #: Anything the owner should know about this particular scoring run.
    notes: list[str] = field(default_factory=list)

    @property
    def counts(self) -> dict[str, int]:
        counts = {status.value: 0 for status in WordStatus}
        for word in self.words:
            counts[word.status.value] += 1
        counts["total"] = len(self.words)
        return counts

    @property
    def accuracy(self) -> float | None:
        """Correct as a share of the words we were willing to judge.

        Unsure words are left out of both halves of the fraction: the app did
        not judge them, so they neither help nor hurt the child.
        """
        judged = sum(
            1
            for w in self.words
            if w.status
            in (WordStatus.CORRECT, WordStatus.WRONG, WordStatus.SKIPPED)
        )
        if judged == 0:
            return None
        correct = sum(1 for w in self.words if w.status is WordStatus.CORRECT)
        return correct / judged

    def to_dict(self) -> dict[str, Any]:
        return {
            "language_code": self.language_code,
            "wcpm": None if self.wcpm is None else round(self.wcpm, 1),
            "reading_seconds": (
                None if self.reading_seconds is None else round(self.reading_seconds, 2)
            ),
            "accuracy": None if self.accuracy is None else round(self.accuracy, 3),
            "counts": self.counts,
            "needs_help": self.needs_help,
            "needs_help_reasons": self.needs_help_reasons,
            "words": [w.to_dict() for w in self.words],
            "extra_words": self.extra_words,
            "thresholds": self.thresholds,
            "notes": self.notes,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> "ReadingReport":
        """Rebuild a report saved by :meth:`to_dict`.

        ``counts`` and ``accuracy`` are not restored because both are derived
        from the words, so a saved report can never disagree with itself.
        """
        return cls(
            language_code=str(payload.get("language_code") or ""),
            words=[WordResult.from_dict(w) for w in payload.get("words", [])],
            extra_words=list(payload.get("extra_words") or []),
            wcpm=payload.get("wcpm"),
            reading_seconds=payload.get("reading_seconds"),
            needs_help=bool(payload.get("needs_help", False)),
            needs_help_reasons=list(payload.get("needs_help_reasons") or []),
            thresholds=dict(payload.get("thresholds") or {}),
            notes=list(payload.get("notes") or []),
        )

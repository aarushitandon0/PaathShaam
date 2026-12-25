"""Lining the child's words up against the printed page.

A Needleman-Wunsch global alignment over the two word lists, with a fuzzy
substitution score so a near miss costs less than a different word, followed by
one status per passage word (METHODOLOGY.md step 4).

The fairness rule lives in `decide_status`: a passage word is marked *wrong*
only when the child clearly said something else over audio we could hear. A
near miss, or anything read over unclear audio, is *unsure*.

This module is pure Python with no network calls, so it is the part the unit
tests cover directly.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from functools import lru_cache

from .config import ScoringConfig
from .models import SpokenWord, WordResult, WordStatus
from .normalize import normalize_word

# Alignment scores. A perfect match is worth +2, a word sharing two thirds of
# its letters +1, an unrelated word -1, and leaving a word out -1.
MATCH_SCORE = 2.0
MISMATCH_SCORE = -1.0
GAP_PENALTY = -1.0


class Op(str, Enum):
    """One step of the alignment."""

    SUBSTITUTE = "substitute"  # a passage word paired with a spoken word
    DELETE = "delete"  # a passage word the child did not say
    INSERT = "insert"  # a spoken word that is not on the page


@dataclass(frozen=True)
class AlignedPair:
    """One step of the alignment, as indices into the two word lists."""

    op: Op
    passage_index: int | None
    spoken_index: int | None
    similarity: float = 0.0


@lru_cache(maxsize=100_000)
def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance between two already-normalised words."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    previous = list(range(len(b) + 1))
    for i, char_a in enumerate(a, start=1):
        current = [i]
        for j, char_b in enumerate(b, start=1):
            cost = 0 if char_a == char_b else 1
            current.append(
                min(
                    previous[j] + 1,  # delete
                    current[j - 1] + 1,  # insert
                    previous[j - 1] + cost,  # substitute
                )
            )
        previous = current
    return previous[-1]


@lru_cache(maxsize=100_000)
def similarity(a: str, b: str) -> float:
    """How alike two normalised words are, from 0.0 to 1.0.

    1.0 means identical. A one-letter difference in a three-letter word scores
    about 0.67, which lands in the "unsure" band rather than "wrong", because
    that is exactly the kind of difference a phone line can invent.
    """
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    longest = max(len(a), len(b))
    return 1.0 - (edit_distance(a, b) / longest)


def substitution_score(sim: float) -> float:
    """Turn a 0..1 similarity into an alignment score.

    Linear from MISMATCH_SCORE at similarity 0 to MATCH_SCORE at similarity 1.
    """
    return MISMATCH_SCORE + (MATCH_SCORE - MISMATCH_SCORE) * sim


def align(
    passage: list[str],
    spoken: list[str],
    *,
    gap_penalty: float = GAP_PENALTY,
) -> list[AlignedPair]:
    """Globally align two lists of normalised words.

    Returns one AlignedPair per step, in passage order. Standard
    Needleman-Wunsch: O(len(passage) * len(spoken)) time and memory, which is
    nothing for a textbook page of 60 words against a couple of hundred.
    """
    n, m = len(passage), len(spoken)
    # score[i][j] = best score for passage[:i] against spoken[:j]
    score = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        score[i][0] = score[i - 1][0] + gap_penalty
    for j in range(1, m + 1):
        score[0][j] = score[0][j - 1] + gap_penalty

    for i in range(1, n + 1):
        word_a = passage[i - 1]
        row, prev_row = score[i], score[i - 1]
        for j in range(1, m + 1):
            sub = prev_row[j - 1] + substitution_score(similarity(word_a, spoken[j - 1]))
            delete = prev_row[j] + gap_penalty  # passage word not said
            insert = row[j - 1] + gap_penalty  # extra spoken word
            row[j] = max(sub, delete, insert)

    # Walk back from the bottom-right corner. Ties prefer a substitution, then a
    # deletion, which keeps a skipped word anchored where it belongs on the page.
    pairs: list[AlignedPair] = []
    i, j = n, m
    while i > 0 or j > 0:
        if i > 0 and j > 0:
            sim = similarity(passage[i - 1], spoken[j - 1])
            if abs(score[i][j] - (score[i - 1][j - 1] + substitution_score(sim))) < 1e-9:
                pairs.append(AlignedPair(Op.SUBSTITUTE, i - 1, j - 1, sim))
                i -= 1
                j -= 1
                continue
        if i > 0 and abs(score[i][j] - (score[i - 1][j] + gap_penalty)) < 1e-9:
            pairs.append(AlignedPair(Op.DELETE, i - 1, None, 0.0))
            i -= 1
            continue
        if j > 0:
            pairs.append(AlignedPair(Op.INSERT, None, j - 1, 0.0))
            j -= 1
            continue
        break  # pragma: no cover - unreachable while i or j is positive

    pairs.reverse()
    return pairs


def _is_unclear(word: SpokenWord, config: ScoringConfig) -> tuple[bool, str]:
    """Whether we have reason to doubt the audio behind one spoken word."""
    if word.at_hard_cut:
        return True, "audio was cut here without a pause"
    if word.start is None:
        return True, "no timestamp for this word"
    if word.clarity_db is not None and word.clarity_db < config.min_clarity_db:
        return True, f"audio only {word.clarity_db:.0f} dB above the call noise"
    return False, ""


def decide_status(
    sim: float,
    spoken: SpokenWord | None,
    config: ScoringConfig,
    *,
    passage_norm: str = "",
    heard_norm: str = "",
) -> tuple[WordStatus, str]:
    """Decide one passage word's status.

    `spoken` is None when the child said nothing in this word's place. The
    normalised forms are used for the short-word rule below.
    """
    if spoken is None:
        return WordStatus.SKIPPED, "not read"

    unclear, why = _is_unclear(spoken, config)

    if sim >= config.correct_similarity:
        return WordStatus.CORRECT, "read correctly" if sim == 1.0 else "close enough"
    if sim >= config.unsure_similarity:
        # Near miss: the app cannot tell a child's slip from a mishearing.
        return WordStatus.UNSURE, f"heard something close ({sim:.0%} alike)"
    if (
        passage_norm
        and heard_norm
        and edit_distance(passage_norm, heard_norm) <= config.unsure_max_edit_distance
    ):
        # Short words fall below the similarity band on a single letter: "ने"
        # heard as "ना" is only 50% alike. One letter is exactly what a phone
        # line invents, so it is never held against the child.
        return WordStatus.UNSURE, "one letter away from the printed word"
    if unclear:
        # Never mark a child wrong on a word the app may have misheard.
        return WordStatus.UNSURE, why
    return WordStatus.WRONG, "a different word was read"


def _neighbour_audio_is_unclear(
    spoken_words: list[SpokenWord],
    before: int | None,
    after: int | None,
    config: ScoringConfig,
) -> tuple[bool, str]:
    """Whether the audio around a gap in the reading is doubtful.

    A word can look skipped simply because the recording was cut or went quiet
    where it should have been, so the words on either side are checked.
    """
    for index in (before, after):
        if index is None or not (0 <= index < len(spoken_words)):
            continue
        unclear, why = _is_unclear(spoken_words[index], config)
        if unclear:
            return True, why
    return False, ""


def score_alignment(
    passage_words: list[str],
    spoken_words: list[SpokenWord],
    config: ScoringConfig,
    *,
    normalized_passage: list[str] | None = None,
    normalized_spoken: list[str] | None = None,
) -> tuple[list[WordResult], list[str]]:
    """Align and mark up a reading.

    `passage_words` and `spoken_words` are the words as printed and as heard;
    the normalised forms are computed here unless they are supplied (the scorer
    supplies them after the transliteration pass, so it is not redone).

    Returns one WordResult per passage word, plus the words the child said that
    are not on the page at all.
    """
    norm_passage = normalized_passage or [normalize_word(w) for w in passage_words]
    norm_spoken = normalized_spoken or [normalize_word(w.text) for w in spoken_words]
    if len(norm_passage) != len(passage_words) or len(norm_spoken) != len(spoken_words):
        raise ValueError("normalised word lists must match the originals in length")

    pairs = align(norm_passage, norm_spoken)

    results: list[WordResult] = [None] * len(passage_words)  # type: ignore[list-item]
    extra_words: list[str] = []

    # Track which spoken word sits either side of each gap, for the audio check.
    last_spoken_index: int | None = None
    next_spoken_index: dict[int, int | None] = {}
    pending_deletes: list[int] = []
    for pair in pairs:
        if pair.op is Op.SUBSTITUTE or pair.op is Op.INSERT:
            for passage_index in pending_deletes:
                next_spoken_index[passage_index] = pair.spoken_index
            pending_deletes = []
        if pair.op is Op.DELETE and pair.passage_index is not None:
            pending_deletes.append(pair.passage_index)
    for passage_index in pending_deletes:
        next_spoken_index[passage_index] = None

    for pair in pairs:
        if pair.op is Op.INSERT:
            assert pair.spoken_index is not None
            extra_words.append(spoken_words[pair.spoken_index].text)
            last_spoken_index = pair.spoken_index
            continue

        assert pair.passage_index is not None
        i = pair.passage_index

        if pair.op is Op.SUBSTITUTE:
            assert pair.spoken_index is not None
            spoken = spoken_words[pair.spoken_index]
            status, reason = decide_status(
                pair.similarity,
                spoken,
                config,
                passage_norm=norm_passage[i],
                heard_norm=norm_spoken[pair.spoken_index],
            )
            results[i] = WordResult(
                index=i,
                passage_word=passage_words[i],
                normalized=norm_passage[i],
                status=status,
                heard=spoken.text,
                similarity=pair.similarity,
                start=spoken.start,
                end=spoken.end,
                clarity_db=spoken.clarity_db,
                reason=reason,
            )
            last_spoken_index = pair.spoken_index
        else:  # Op.DELETE: nothing was read here
            unclear, why = _neighbour_audio_is_unclear(
                spoken_words, last_spoken_index, next_spoken_index.get(i), config
            )
            if unclear:
                status, reason = WordStatus.UNSURE, f"nothing heard, but {why}"
            else:
                status, reason = WordStatus.SKIPPED, "not read"
            results[i] = WordResult(
                index=i,
                passage_word=passage_words[i],
                normalized=norm_passage[i],
                status=status,
                heard=None,
                similarity=0.0,
                reason=reason,
            )

    missing = [i for i, r in enumerate(results) if r is None]
    if missing:  # pragma: no cover - alignment covers every passage word
        raise AssertionError(f"alignment left passage words unscored: {missing}")
    return results, extra_words

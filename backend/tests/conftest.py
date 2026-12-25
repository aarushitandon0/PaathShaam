"""Shared test helpers. Every test here runs without a Sarvam API key."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Let the tests import paathshaam straight from /backend without installing it.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from paathshaam.config import ScoringConfig  # noqa: E402
from paathshaam.models import SpokenWord  # noqa: E402


@pytest.fixture
def config() -> ScoringConfig:
    """The default thresholds."""
    return ScoringConfig()


def spoken(
    text: str,
    start: float | None = None,
    end: float | None = None,
    *,
    clarity_db: float | None = 20.0,
    at_hard_cut: bool = False,
) -> SpokenWord:
    """One word of a hand-made transcript.

    Clear audio by default, so a test only has to say when audio is bad.
    """
    return SpokenWord(
        text=text,
        start=start,
        end=end,
        clarity_db=clarity_db,
        at_hard_cut=at_hard_cut,
    )


def spoken_sequence(
    words: list[str],
    *,
    start: float = 1.0,
    seconds_per_word: float = 0.5,
    clarity_db: float | None = 20.0,
) -> list[SpokenWord]:
    """A transcript read at an even pace, for timing tests."""
    out = []
    time = start
    for word in words:
        out.append(
            spoken(word, time, time + seconds_per_word * 0.8, clarity_db=clarity_db)
        )
        time += seconds_per_word
    return out

"""Scoring a reading from the call's transcript, with no recording to be had.

Built from the first real reading call, where the child read the whole page and
Sarvam answered the recording download with 404.  Every test here runs with no
API key, no audio and no network: the turns are hand-made in the shape the
Analytics transcripts endpoint returns them.
"""

from __future__ import annotations

from paathshaam.config import ScoringConfig
from paathshaam.transcript_reading import (
    TRANSCRIPT_CONFIDENCE_NOTE,
    is_stage_direction,
    reading_span_seconds,
    reading_turns,
    score_from_transcript,
    spoken_words_from_turns,
)

PASSAGE = "किसान ने आलू बो दिए। भालू चिढ़कर रह गया।"


def turn(role: str, content: str, start=None, end=None) -> dict:
    return {
        "role": role,
        "content": content,
        "audio_start_time": start,
        "audio_end_time": end,
    }


# ---------------------------------------------------------------------------
# Telling the agent's silence from the agent speaking.
# ---------------------------------------------------------------------------


def test_a_bracketed_turn_is_not_the_agent_speaking():
    """Version 2 of the agent said "(चुप रहकर सुनना)" out loud, mid-reading."""
    assert is_stage_direction("(चुप रहकर सुनना)")
    assert is_stage_direction("   ")
    assert is_stage_direction("[listening]")


def test_a_real_sentence_is_the_agent_speaking():
    assert not is_stage_direction("बहुत अच्छा, आरव! शाबाश।")
    assert not is_stage_direction("अब पढ़ो (ज़ोर से)")


# ---------------------------------------------------------------------------
# Finding the reading among everything else the child said.
# ---------------------------------------------------------------------------


def test_the_reading_is_found_and_the_handover_is_not_scored():
    messages = [
        turn("assistant", "फ़ोन आरव को दे दीजिए।", 0.0, 10.0),
        turn("user", "ठीक है।", 10.0, 12.0),
        turn("assistant", "अब ज़ोर से पढ़ो।", 12.0, 16.0),
        turn("user", "किसान ने आलू बो दिए।", 20.0, 24.0),
        turn("user", "भालू चिढ़कर रह गया।", 24.0, 28.0),
        turn("assistant", "बहुत अच्छा, आरव!", 29.0, 32.0),
    ]

    picked = reading_turns(messages)

    assert [text for text, _s, _e in picked] == [
        "किसान ने आलू बो दिए।",
        "भालू चिढ़कर रह गया।",
    ]


def test_the_answers_to_the_questions_are_never_scored_as_reading():
    """The child's own sentences are not the printed page."""
    messages = [
        turn("assistant", "अब ज़ोर से पढ़ो।", 0.0, 4.0),
        turn("user", "किसान ने आलू बो दिए। भालू चिढ़कर रह गया।", 5.0, 15.0),
        turn("assistant", "शाबाश! अब एक बात पूछूँ?", 16.0, 20.0),
        turn("user", "गेहूँ बोया था।", 21.0, 23.0),
        turn("assistant", "अच्छा सोचा!", 24.0, 26.0),
        turn("user", "पता नहीं।", 27.0, 29.0),
    ]

    picked = reading_turns(messages)

    assert len(picked) == 1
    assert picked[0][0] == "किसान ने आलू बो दिए। भालू चिढ़कर रह गया।"


def test_a_reading_split_by_the_agents_stage_directions_is_still_one_reading():
    """Exactly tonight's shape: the reading interrupted by spoken brackets."""
    messages = [
        turn("assistant", "अब ज़ोर से पढ़ो।", 0.0, 4.0),
        turn("user", "किसान ने आलू बो दिए।", 5.0, 9.0),
        turn("assistant", "(चुप रहकर सुनना)", 6.0, 10.0),
        turn("user", "भालू चिढ़कर रह गया।", 11.0, 15.0),
        turn("assistant", "(चुप रहकर सुनना)", 12.0, 16.0),
    ]

    picked = reading_turns(messages)

    assert len(picked) == 2


def test_no_child_turn_at_all_is_no_reading():
    assert reading_turns([turn("assistant", "कोई है?", 0.0, 2.0)]) == []
    assert reading_turns([]) == []


# ---------------------------------------------------------------------------
# Words and timing.
# ---------------------------------------------------------------------------


def test_each_word_gets_an_even_slice_of_its_turns_span():
    words = spoken_words_from_turns([("एक दो", 10.0, 14.0)])

    assert [w.text for w in words] == ["एक", "दो"]
    assert words[0].start == 10.0 and words[0].end == 12.0
    assert words[1].start == 12.0 and words[1].end == 14.0


def test_nothing_heard_the_audio_so_no_word_claims_a_clarity():
    """The missing evidence must not be filled in as "clear"."""
    words = spoken_words_from_turns([("एक दो", 10.0, 14.0)])

    assert all(w.clarity_db is None for w in words)


def test_a_turn_with_no_span_gets_no_invented_times():
    words = spoken_words_from_turns([("एक दो", None, None)])

    assert [w.text for w in words] == ["एक", "दो"]
    assert all(w.start is None and w.end is None for w in words)


def test_the_span_runs_from_the_first_word_to_the_last():
    """Summing the turns would report a child reading at eight hundred wcpm."""
    turns = [("क", 45.98, 48.25), ("ख", 54.62, 57.21), ("ग", 87.26, 90.97)]

    assert reading_span_seconds(turns) == 90.97 - 45.98


def test_no_usable_stamps_is_no_span():
    assert reading_span_seconds([("क", None, None)]) is None


# ---------------------------------------------------------------------------
# The whole thing, and the label it must always carry.
# ---------------------------------------------------------------------------


def test_a_transcript_reading_is_scored_and_labelled_lower_confidence():
    messages = [
        turn("assistant", "अब ज़ोर से पढ़ो।", 0.0, 4.0),
        turn("user", "किसान ने आलू बो दिए। भालू चिढ़कर रह गया।", 10.0, 20.0),
    ]

    report = score_from_transcript(messages, PASSAGE, "hi-IN", ScoringConfig())

    assert report is not None
    assert TRANSCRIPT_CONFIDENCE_NOTE in report.notes
    assert report.wcpm is not None
    statuses = {w.status.value for w in report.words}
    assert statuses == {"correct"}


def test_a_word_read_as_a_different_word_is_still_marked_wrong():
    """The fallback is lower confidence, not a softer marker."""
    messages = [
        turn("assistant", "अब ज़ोर से पढ़ो।", 0.0, 4.0),
        turn("user", "किसान ने आलू बो दिए। भालू खिंचकर रह गया।", 10.0, 20.0),
    ]

    report = score_from_transcript(messages, PASSAGE, "hi-IN", ScoringConfig())

    assert report is not None
    wrong = [w.passage_word for w in report.words if w.status.value == "wrong"]
    assert "चिढ़कर" in wrong


def test_with_no_timings_the_words_are_known_and_the_speed_is_not():
    """What the live endpoint actually returns: turns with no audio stamps."""
    messages = [
        turn("assistant", "अब ज़ोर से पढ़ो।"),
        turn("user", "किसान ने आलू बो दिए। भालू चिढ़कर रह गया।"),
    ]

    report = score_from_transcript(messages, PASSAGE, "hi-IN", ScoringConfig())

    assert report is not None
    assert report.wcpm is None
    assert report.reading_seconds is None
    assert any("no words-per-minute" in note for note in report.notes)
    # The words were still scored.
    assert any(w.status.value == "correct" for w in report.words)


def test_a_call_with_nothing_from_the_child_cannot_be_scored():
    messages = [turn("assistant", "कोई है?", 0.0, 2.0)]

    assert score_from_transcript(messages, PASSAGE, "hi-IN", ScoringConfig()) is None

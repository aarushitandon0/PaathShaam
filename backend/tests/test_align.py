"""Alignment and per-word status, on hand-made transcripts. No API key needed.

The passage used throughout is the first line of the Hindi sample:

    हमारे गाँव में एक छोटा बाग है
"""

from __future__ import annotations

import pytest
from conftest import spoken

from paathshaam.align import Op, align, edit_distance, score_alignment, similarity
from paathshaam.config import ScoringConfig
from paathshaam.models import WordStatus
from paathshaam.normalize import normalize_word

PASSAGE = ["हमारे", "गाँव", "में", "एक", "छोटा", "बाग", "है"]


def statuses(results) -> list[str]:
    return [r.status.value for r in results]


# --- the distance and similarity primitives ---------------------------------


def test_edit_distance_basics():
    assert edit_distance("बाग", "बाग") == 0
    assert edit_distance("बाग", "बाघ") == 1
    assert edit_distance("", "बाग") == 3
    assert edit_distance("बाग", "") == 3


def test_similarity_is_one_for_identical_and_zero_for_empty():
    assert similarity("बाग", "बाग") == 1.0
    assert similarity("", "बाग") == 0.0
    assert similarity("", "") == 1.0


def test_similarity_one_letter_off_in_a_three_letter_word_is_in_the_unsure_band():
    config = ScoringConfig()
    sim = similarity("बाग", "बाघ")
    assert config.unsure_similarity <= sim < config.correct_similarity


# --- the alignment itself ---------------------------------------------------


def test_perfect_reading_aligns_one_to_one():
    pairs = align(PASSAGE, PASSAGE)
    assert len(pairs) == len(PASSAGE)
    assert all(p.op is Op.SUBSTITUTE for p in pairs)
    assert [p.passage_index for p in pairs] == list(range(len(PASSAGE)))
    assert [p.spoken_index for p in pairs] == list(range(len(PASSAGE)))


def test_a_skipped_word_becomes_a_gap_and_does_not_shift_the_rest():
    spoken_words = [w for i, w in enumerate(PASSAGE) if i != 4]  # छोटा left out
    pairs = align(PASSAGE, spoken_words)

    deletes = [p for p in pairs if p.op is Op.DELETE]
    assert len(deletes) == 1
    assert deletes[0].passage_index == 4
    # Every other passage word still pairs with its own word.
    subs = {p.passage_index: p.spoken_index for p in pairs if p.op is Op.SUBSTITUTE}
    assert subs == {0: 0, 1: 1, 2: 2, 3: 3, 5: 4, 6: 5}


def test_an_extra_word_becomes_an_insertion():
    spoken_words = PASSAGE[:3] + ["अच्छा"] + PASSAGE[3:]
    pairs = align(PASSAGE, spoken_words)
    inserts = [p for p in pairs if p.op is Op.INSERT]
    assert len(inserts) == 1
    assert spoken_words[inserts[0].spoken_index] == "अच्छा"


def test_alignment_survives_a_word_swapped_in_the_middle():
    spoken_words = list(PASSAGE)
    spoken_words[5] = "घर"
    pairs = align(PASSAGE, spoken_words)
    assert len(pairs) == len(PASSAGE)
    swapped = [p for p in pairs if p.passage_index == 5][0]
    assert swapped.op is Op.SUBSTITUTE
    assert swapped.similarity < ScoringConfig().unsure_similarity


def test_empty_transcript_leaves_every_passage_word_as_a_gap():
    pairs = align(PASSAGE, [])
    assert len(pairs) == len(PASSAGE)
    assert all(p.op is Op.DELETE for p in pairs)


def test_empty_passage_makes_every_spoken_word_an_insertion():
    pairs = align([], PASSAGE)
    assert all(p.op is Op.INSERT for p in pairs)


# --- statuses ---------------------------------------------------------------


def test_a_perfect_reading_is_all_correct(config):
    results, extra = score_alignment(
        PASSAGE, [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)], config
    )
    assert statuses(results) == ["correct"] * len(PASSAGE)
    assert extra == []


def test_a_clearly_different_word_is_wrong(config):
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)]
    words[5] = spoken("घर", 5, 5.4)  # said "ghar" where the page says "baag"
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[5].status is WordStatus.WRONG
    assert results[5].heard == "घर"
    assert statuses(results).count("wrong") == 1


def test_a_near_miss_is_unsure_not_wrong(config):
    """The core fairness rule: one letter off is never marked wrong."""
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)]
    words[5] = spoken("बाघ", 5, 5.4)  # baagh for baag
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[5].status is WordStatus.UNSURE
    assert "wrong" not in statuses(results)


def test_a_short_word_one_letter_off_is_unsure_not_wrong(config):
    """A two-letter word loses half its similarity to one letter.

    "ने" heard as "ना" scores 0.5, under the unsure band, but one letter is
    exactly what a phone line invents, so it must not be marked wrong.
    """
    passage = ["आरव", "ने", "देखा"]
    words = [spoken("आरव", 0, 0.4), spoken("ना", 0.5, 0.9), spoken("देखा", 1.0, 1.4)]
    results, _ = score_alignment(passage, words, config)
    assert similarity("ने", "ना") < config.unsure_similarity  # the band alone fails it
    assert results[1].status is WordStatus.UNSURE
    assert "one letter away" in results[1].reason


def test_two_letters_off_on_a_short_word_is_still_wrong(config):
    """The rule forgives one letter, not a different word."""
    passage = ["आरव", "ने", "देखा"]
    words = [spoken("आरव", 0, 0.4), spoken("घर", 0.5, 0.9), spoken("देखा", 1.0, 1.4)]
    results, _ = score_alignment(passage, words, config)
    assert results[1].status is WordStatus.WRONG


def test_the_one_letter_rule_can_be_switched_off(config):
    passage = ["आरव", "ने", "देखा"]
    words = [spoken("आरव", 0, 0.4), spoken("ना", 0.5, 0.9), spoken("देखा", 1.0, 1.4)]
    strict = ScoringConfig(unsure_max_edit_distance=0)
    results, _ = score_alignment(passage, words, strict)
    assert results[1].status is WordStatus.WRONG


def test_a_word_left_out_is_skipped(config):
    words = [
        spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE) if w != "छोटा"
    ]
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[4].status is WordStatus.SKIPPED
    assert results[4].heard is None
    assert statuses(results).count("skipped") == 1


def test_a_wrong_word_over_quiet_audio_is_unsure_not_wrong(config):
    """A word the app may have misheard is never counted against the child."""
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)]
    words[5] = spoken("घर", 5, 5.4, clarity_db=2.0)  # barely above the line noise
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[5].status is WordStatus.UNSURE
    assert "dB above" in results[5].reason


def test_a_wrong_word_at_a_hard_cut_is_unsure(config):
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)]
    words[5] = spoken("घर", 5, 5.4, at_hard_cut=True)
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[5].status is WordStatus.UNSURE
    assert "cut" in results[5].reason


def test_a_wrong_word_without_a_timestamp_is_unsure(config):
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)]
    words[5] = spoken("घर", None, None, clarity_db=None)
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[5].status is WordStatus.UNSURE


def test_a_correct_word_over_quiet_audio_stays_correct(config):
    """Unsure protects the child; it must not take away a word they did read."""
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)]
    words[5] = spoken("बाग", 5, 5.4, clarity_db=1.0)
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[5].status is WordStatus.CORRECT


def test_a_gap_next_to_unclear_audio_is_unsure_not_skipped(config):
    """A word can look skipped only because the recording was cut there."""
    words = [
        spoken(w, i, i + 0.4, at_hard_cut=(i == 3))
        for i, w in enumerate(PASSAGE)
        if w != "छोटा"
    ]
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[4].status is WordStatus.UNSURE
    assert "nothing heard" in results[4].reason


def test_extra_words_are_reported_but_do_not_change_the_page(config):
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)]
    words.insert(3, spoken("अच्छा", 2.5, 2.9))
    results, extra = score_alignment(PASSAGE, words, config)
    assert extra == ["अच्छा"]
    assert statuses(results) == ["correct"] * len(PASSAGE)


def test_punctuation_and_case_do_not_matter(config):
    passage = ["बाग", "है।"]
    words = [spoken("बाग,", 0, 0.4), spoken("है", 0.5, 0.9)]
    results, _ = score_alignment(passage, words, config)
    assert statuses(results) == ["correct", "correct"]


def test_result_count_always_matches_the_passage(config):
    """However garbled the reading, the teacher sees every word of the page."""
    for words in (
        [],
        [spoken("कुछ", 0, 0.4)],
        [spoken("हमारे", 0, 0.4)] * 20,
        [spoken(w, i, i + 0.4) for i, w in enumerate(["x", "y", "z"])],
    ):
        results, _ = score_alignment(PASSAGE, words, config)
        assert len(results) == len(PASSAGE)
        assert [r.index for r in results] == list(range(len(PASSAGE)))


def test_thresholds_are_configurable(config):
    """Raising the bar turns a near miss from unsure into wrong."""
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(PASSAGE)]
    words[5] = spoken("बाघ", 5, 5.4)

    strict = ScoringConfig(
        correct_similarity=0.95, unsure_similarity=0.95, unsure_max_edit_distance=0
    )
    results, _ = score_alignment(PASSAGE, words, strict)
    assert results[5].status is WordStatus.WRONG

    lenient = ScoringConfig(correct_similarity=0.5, unsure_similarity=0.5)
    results, _ = score_alignment(PASSAGE, words, lenient)
    assert results[5].status is WordStatus.CORRECT


def test_normalised_lists_must_match_in_length(config):
    with pytest.raises(ValueError):
        score_alignment(
            PASSAGE,
            [spoken("बाग", 0, 0.4)],
            config,
            normalized_passage=["बाग"],
        )


def test_marathi_reading_scores_the_same_way(config):
    passage = ["आमच्या", "शाळेजवळ", "एक", "मोठे", "तळे", "आहे"]
    words = [spoken(w, i, i + 0.4) for i, w in enumerate(passage)]
    words[3] = spoken("छोटे", 3, 3.4)  # a clearly different word
    results, _ = score_alignment(passage, words, config)
    assert results[3].status is WordStatus.WRONG
    assert statuses(results).count("correct") == 5


def test_normalisation_is_applied_before_comparing(config):
    """The aligner compares normalised forms, not what is printed."""
    assert normalize_word("बाग।") == normalize_word("बाग")
    results, _ = score_alignment(["बाग।"], [spoken("बाग", 0, 0.4)], config)
    assert results[0].status is WordStatus.CORRECT
    assert results[0].passage_word == "बाग।"  # the page is shown as printed


# --- a printed word that came back broken in two ----------------------------
#
# Saaras hands "सुबह-सुबह" back as two words and can split a compound like
# "देखकर" into "देख" + "कर".  Both are the child reading the printed word, so
# neither may cost a mark (CLAUDE.md: never mark a child wrong on a word the
# app got wrong itself).


def test_hyphenated_word_heard_as_its_two_parts_is_correct(config):
    passage = ["सुबह-सुबह", "बच्चे", "वहाँ"]
    words = [
        spoken("सुबह", 6.4, 6.8),
        spoken("सुबह", 6.8, 7.2),
        spoken("बच्चे", 7.2, 7.6),
        spoken("वहाँ", 7.6, 7.9),
    ]
    results, extra = score_alignment(passage, words, config)
    assert statuses(results) == ["correct", "correct", "correct"]
    assert extra == []
    # The merged word keeps the whole span, first part's start to last's end.
    assert results[0].start == 6.4
    assert results[0].end == 7.2
    assert results[0].heard == "सुबहसुबह"


def test_split_compound_is_put_back_together(config):
    passage = ["आरव", "को", "देखकर", "चहचहाने"]
    words = [
        spoken("आरव", 1.0, 1.4),
        spoken("को", 1.4, 1.6),
        spoken("देख", 1.6, 1.9),
        spoken("कर", 1.9, 2.1),
        spoken("चहचहाने", 2.1, 2.7),
    ]
    results, extra = score_alignment(passage, words, config)
    assert statuses(results) == ["correct"] * 4
    assert extra == []
    assert results[2].heard == "देखकर"


def test_merging_reports_what_it_joined(config):
    notes: list[str] = []
    score_alignment(
        ["सुबह-सुबह"],
        [spoken("सुबह", 0.1, 0.4), spoken("सुबह", 0.4, 0.7)],
        config,
        notes=notes,
    )
    assert any("as one word" in note for note in notes)


def test_a_repeated_word_is_never_merged_away(config):
    """The planted repeat has to stay visible as a word said twice."""
    passage = ["एक", "चिड़िया", "देखी"]
    words = [
        spoken("एक", 0.1, 0.3),
        spoken("चिड़िया", 0.3, 0.8),
        spoken("चिड़िया", 0.8, 1.3),
        spoken("देखी", 1.3, 1.7),
    ]
    results, extra = score_alignment(passage, words, config)
    assert statuses(results) == ["correct", "correct", "correct"]
    assert extra == ["चिड़िया"]


def test_unrelated_neighbours_are_not_glued_together(config):
    """Only a run that spells a printed word is joined, never a phrase."""
    passage = ["तीन", "छोटे", "बच्चे"]
    words = [
        spoken("तीन", 0.1, 0.4),
        spoken("छोटे", 0.4, 0.8),
        spoken("बच्चे", 0.8, 1.2),
    ]
    merged, _ = score_alignment(passage, words, config)
    assert [r.heard for r in merged] == ["तीन", "छोटे", "बच्चे"]


# --- the start of the recording ---------------------------------------------
#
# When Saaras's first timed word starts seconds into the audio, the opening of
# the reading never reached it, so the words before it are unsure, not skipped.


def test_words_before_a_late_first_word_are_unsure_not_skipped(config):
    """The child read "हमारे गाँव में एक छोटा" and Saaras heard none of it."""
    words = [spoken(w, 2.1 + i * 0.4, 2.4 + i * 0.4) for i, w in enumerate(PASSAGE[5:])]
    results, _ = score_alignment(PASSAGE, words, config)
    assert statuses(results) == ["unsure"] * 5 + ["correct", "correct"]
    assert "2.1s" in results[0].reason


def test_a_late_start_is_reported_to_the_teacher(config):
    notes: list[str] = []
    words = [spoken(w, 2.1 + i * 0.4, 2.4 + i * 0.4) for i, w in enumerate(PASSAGE[5:])]
    score_alignment(PASSAGE, words, config, notes=notes)
    assert any("first word starts" in note for note in notes)


def test_a_prompt_start_still_marks_the_opening_skipped(config):
    """A transcript that begins at once was not cut: those words were skipped."""
    words = [spoken(w, 0.2 + i * 0.4, 0.5 + i * 0.4) for i, w in enumerate(PASSAGE[5:])]
    results, _ = score_alignment(PASSAGE, words, config)
    assert statuses(results) == ["skipped"] * 5 + ["correct", "correct"]


def test_a_late_start_does_not_excuse_a_skip_in_the_middle(config):
    """Only the words before the first heard word are covered by the rule."""
    heard = [w for i, w in enumerate(PASSAGE) if i != 4]
    words = [spoken(w, 2.1 + i * 0.4, 2.4 + i * 0.4) for i, w in enumerate(heard)]
    results, _ = score_alignment(PASSAGE, words, config)
    assert results[4].status is WordStatus.SKIPPED


def test_a_hesitation_inside_a_word_is_not_joined_over(config):
    """देख ... two seconds ... कर is a child hesitating, not a split word.

    Joining the two would hide the pause, and the pause is the thing the
    teacher needs to see. The word itself is still never marked wrong.
    """
    passage = ["आरव", "को", "देखकर", "चहचहाने"]
    words = [
        spoken("आरव", 26.8, 27.2),
        spoken("को", 27.2, 27.4),
        spoken("देख", 27.4, 27.8),
        spoken("कर", 29.8, 30.1),  # 2.0s later
        spoken("चहचहाने", 30.1, 30.8),
    ]
    results, extra = score_alignment(passage, words, config)
    assert results[2].status is WordStatus.UNSURE
    assert results[2].heard == "देख"
    assert extra == ["कर"]
    # The silence is still visible in the timestamps either side of it.
    assert results[3].start - results[2].end == pytest.approx(2.3, abs=0.01)


def test_the_join_gap_is_configurable(config):
    """A longer cap joins the same two parts back together."""
    passage = ["देखकर"]
    words = [spoken("देख", 1.0, 1.4), spoken("कर", 3.4, 3.7)]
    loose = ScoringConfig(max_merge_gap_seconds=3.0)
    results, extra = score_alignment(passage, words, loose)
    assert results[0].status is WordStatus.CORRECT
    assert extra == []

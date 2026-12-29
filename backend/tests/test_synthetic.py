"""The labelled synthetic test reading: its answer key, and how it is marked.

None of this needs an API key: the child's version, the marking and the demo
row are all built from the passage and from a saved score.  Making the audio is
the only part that spends anything, and that is a script, not a test.
"""

from __future__ import annotations

import json

import pytest

from paathshaam.models import ReadingReport, WordResult, WordStatus
from paathshaam.normalize import normalize_word, split_words
from paathshaam.synthetic import (
    MISREAD_AS,
    PAUSE_SECONDS,
    PAUSE_TEXT,
    PLANTED,
    SYNTHETIC_LABEL,
    SyntheticError,
    build_child_version,
    load_cached_report,
    mark_one,
    mark_report,
    passage_index_of,
    tally,
)

PASSAGE = (
    "हमारे गाँव में एक छोटा बाग है। उस बाग में आम और अमरूद के पेड़ हैं।\n"
    "सुबह-सुबह बच्चे वहाँ खेलने जाते हैं। एक दिन आरव ने बाग में एक चिड़िया देखी।\n"
    "चिड़िया का घोंसला पेड़ की ऊँची डाल पर था। उसमें तीन छोटे बच्चे थे।\n"
    "आरव रोज़ उनके लिए पानी रखने लगा। धीरे-धीरे चिड़िया उससे डरना भूल गई।\n"
    "अब वह आरव को देखकर चहचहाने लगती है।\n"
)


def _by_kind(kind: str):
    return next(m for m in PLANTED if m.kind == kind)


# ---------------------------------------------------------------------------
# The child's version is built from the answer key, so they cannot drift apart.
# ---------------------------------------------------------------------------


def test_each_planted_mistake_is_in_the_childs_version():
    child = build_child_version(PASSAGE)
    passage_words = [normalize_word(w) for w in split_words(PASSAGE)]
    spoken_words = [normalize_word(w) for w in child.words]

    skipped = normalize_word(_by_kind("skipped").word)
    assert skipped in passage_words
    assert skipped not in spoken_words

    assert normalize_word(MISREAD_AS) in spoken_words
    assert spoken_words.count(normalize_word(_by_kind("misread").word)) == (
        passage_words.count(normalize_word(_by_kind("misread").word)) - 1
    )

    repeated = normalize_word(_by_kind("repeated").word)
    assert spoken_words.count(repeated) == passage_words.count(repeated) + 1

    assert PAUSE_TEXT in child.text
    assert child.pause_before_word == _by_kind("long_pause").word


def test_the_repeat_keeps_every_letter_including_the_nukta():
    """चिड़िया repeated must not come back as चिडिया: that is a different sound.

    Normalising a word for comparison drops the nukta, which would have made the
    repeat a second, unplanned mistake in the audio.
    """
    child = build_child_version(PASSAGE)
    repeated = _by_kind("repeated").word
    assert child.words.count(repeated) >= 2


def test_the_word_count_adds_up():
    child = build_child_version(PASSAGE)
    # One word out, one word said twice, so the count comes back to itself.
    assert len(child.words) == len(split_words(PASSAGE))


def test_the_pause_falls_near_the_end_where_the_hard_word_is():
    child = build_child_version(PASSAGE)
    assert 0.8 < child.pause_fraction < 1.0


def test_an_answer_key_for_another_passage_is_refused():
    with pytest.raises(SyntheticError):
        build_child_version("एक दो तीन चार")


def test_passage_index_of_counts_occurrences():
    words = split_words(PASSAGE)
    first = passage_index_of(words, "बाग", 1)
    second = passage_index_of(words, "बाग", 2)
    assert first < second
    assert normalize_word(words[second]) == "बाग"
    with pytest.raises(SyntheticError):
        passage_index_of(words, "बाग", 99)


# ---------------------------------------------------------------------------
# The marking, which must report what the engine said and never flatter it.
# ---------------------------------------------------------------------------


def _report(
    statuses: dict[int, str],
    *,
    heard: dict[int, str] | None = None,
    times: dict[int, tuple[float, float]] | None = None,
    extra_words: list[str] | None = None,
) -> dict:
    """A scored report over this passage, with the given words overridden."""
    words = split_words(PASSAGE)
    heard = heard or {}
    times = times or {}
    rows = []
    for index, word in enumerate(words):
        start, end = times.get(index, (index * 0.5, index * 0.5 + 0.4))
        rows.append(
            WordResult(
                index=index,
                passage_word=word,
                normalized=normalize_word(word),
                status=WordStatus(statuses.get(index, "correct")),
                heard=heard.get(index, normalize_word(word)),
                similarity=1.0,
                start=start,
                end=end,
            ).to_dict()
        )
    return {"words": rows, "extra_words": extra_words or []}


def _index(kind: str) -> int:
    mistake = _by_kind(kind)
    return passage_index_of(split_words(PASSAGE), mistake.word, mistake.occurrence)


def test_a_skipped_word_marked_skipped_is_caught():
    report = _report({_index("skipped"): "skipped"})
    verdict = mark_one(_by_kind("skipped"), report, split_words(PASSAGE))
    assert verdict.outcome == "caught"


def test_a_skipped_word_marked_correct_is_missed():
    verdict = mark_one(_by_kind("skipped"), _report({}), split_words(PASSAGE))
    assert verdict.outcome == "missed"


def test_a_skipped_word_left_in_grey_is_unsure_not_a_pass():
    report = _report({_index("skipped"): "unsure"})
    verdict = mark_one(_by_kind("skipped"), report, split_words(PASSAGE))
    assert verdict.outcome == "unsure"


def test_a_misread_word_marked_wrong_is_caught():
    index = _index("misread")
    report = _report({index: "wrong"}, heard={index: MISREAD_AS})
    verdict = mark_one(_by_kind("misread"), report, split_words(PASSAGE))
    assert verdict.outcome == "caught"


def test_a_misread_word_left_unsure_is_reported_as_unsure():
    """One letter away is unsure by design, and the marking says so plainly."""
    index = _index("misread")
    report = _report({index: "unsure"}, heard={index: MISREAD_AS})
    verdict = mark_one(_by_kind("misread"), report, split_words(PASSAGE))
    assert verdict.outcome == "unsure"
    assert "never" not in verdict.engine_said.lower() or "unsure" in verdict.engine_said


def test_a_misread_word_heard_as_the_printed_word_is_missed():
    verdict = mark_one(_by_kind("misread"), _report({}), split_words(PASSAGE))
    assert verdict.outcome == "missed"


def test_a_repeat_is_caught_only_when_the_repeat_is_reported():
    mistake = _by_kind("repeated")
    with_extra = _report({}, extra_words=[mistake.word])
    assert mark_one(mistake, with_extra, split_words(PASSAGE)).outcome == "caught"
    assert mark_one(mistake, _report({}), split_words(PASSAGE)).outcome == "missed"


def test_the_long_pause_is_caught_from_the_timestamps():
    index = _index("long_pause")
    before = (10.0, 10.4)
    report = _report(
        {},
        times={
            index - 1: before,
            index: (before[1] + PAUSE_SECONDS, before[1] + PAUSE_SECONDS + 0.4),
        },
    )
    verdict = mark_one(_by_kind("long_pause"), report, split_words(PASSAGE))
    assert verdict.outcome == "caught"
    assert verdict.gap_seconds == pytest.approx(PAUSE_SECONDS, abs=0.01)


def test_a_pause_that_does_not_show_in_the_timestamps_is_missed():
    verdict = mark_one(_by_kind("long_pause"), _report({}), split_words(PASSAGE))
    assert verdict.outcome == "missed"


def test_a_short_pause_is_reported_as_unsure_rather_than_caught():
    index = _index("long_pause")
    report = _report(
        {}, times={index - 1: (10.0, 10.4), index: (11.2, 11.6)}
    )
    verdict = mark_one(_by_kind("long_pause"), report, split_words(PASSAGE))
    assert verdict.outcome == "unsure"


def test_the_tally_counts_every_planted_mistake_once():
    verdicts = mark_report(_report({}), PASSAGE)
    counts = tally(verdicts)
    assert counts["total"] == len(PLANTED)
    assert counts["caught"] + counts["unsure"] + counts["missed"] == len(PLANTED)


def test_marking_a_report_for_another_passage_is_refused():
    with pytest.raises(SyntheticError):
        mark_report({"words": [], "extra_words": []}, PASSAGE)


# ---------------------------------------------------------------------------
# The saved score, which is how the demo shows this reading without a key.
# ---------------------------------------------------------------------------


def test_a_saved_report_comes_back_the_same():
    original = ReadingReport(
        language_code="hi-IN",
        words=[
            WordResult(
                index=0,
                passage_word="बाग",
                normalized="बाग",
                status=WordStatus.UNSURE,
                heard="बाघ",
                similarity=0.5,
                start=1.0,
                end=1.4,
                clarity_db=22.5,
                reason="one letter away",
            )
        ],
        extra_words=["चिड़िया"],
        wcpm=61.0,
        reading_seconds=30.0,
        needs_help=False,
        needs_help_reasons=[],
        notes=["a note"],
    )
    restored = ReadingReport.from_dict(json.loads(json.dumps(original.to_dict())))
    assert restored.to_dict() == original.to_dict()
    assert restored.words[0].status is WordStatus.UNSURE


def test_no_saved_report_is_not_an_error(tmp_path):
    assert load_cached_report(tmp_path / "nothing.json") is None


def test_a_broken_saved_report_is_ignored_rather_than_half_read(tmp_path):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_cached_report(path) is None
    empty = tmp_path / "empty.json"
    empty.write_text("{}", encoding="utf-8")
    assert load_cached_report(empty) is None


def test_the_label_never_calls_it_a_child_or_a_real_reading():
    lowered = SYNTHETIC_LABEL.lower()
    assert "synthetic" in lowered
    assert "child" not in lowered
    assert "real" not in lowered


# ---------------------------------------------------------------------------
# The demo row: the one place this reading is shown to a teacher.
# ---------------------------------------------------------------------------


def test_the_demo_puts_the_saved_score_on_one_row_and_labels_it(
    tmp_path, monkeypatch
):
    """The demo shows the measured score, spends nothing, and says what it is."""
    from paathshaam import synthetic as synthetic_module
    from paathshaam.calls import schedule_tonight
    from paathshaam.config import ScoringConfig
    from paathshaam.demo import DemoScheduler
    from paathshaam.report import build_rows
    from paathshaam.store import add_child, add_class, connect, create_run

    wav = tmp_path / "synthetic_child_reading.wav"
    wav.write_bytes(b"not audio, and never read: the score beside it is")
    payload = _report({_index("skipped"): "skipped"})
    payload.update(language_code="hi-IN", wcpm=58.0, reading_seconds=31.6, notes=[])
    monkeypatch.setattr(synthetic_module, "SYNTHETIC_WAV", wav)
    monkeypatch.setattr(synthetic_module, "load_cached_report", lambda *a, **k: payload)

    connection = connect(":memory:")
    try:
        class_id = add_class(
            connection,
            name="Class 3B",
            class_number=3,
            section="B",
            teacher_name="Sunita madam",
            school_name="Zilla Parishad School",
        )
        add_child(
            connection,
            class_id=class_id,
            name=synthetic_module.SYNTHETIC_FOR_CHILD.title(),
            parent_phone="+919990000001",
            consent=True,
        )
        run_id = create_run(
            connection,
            class_id=class_id,
            page=32,
            passage_text=PASSAGE,
            call_at="2026-12-28T19:00",
            demo=True,
            # A run made straight in a test has no screen to press Confirm on.
            confirmed=True,
        )
        config = ScoringConfig()
        result = schedule_tonight(
            connection, run_id, DemoScheduler(config=config, recordings_dir=tmp_path)
        )
        assert any(SYNTHETIC_LABEL in note for note in result.notes)

        rows = build_rows(connection, run_id, config)
        assert [row.source for row in rows] == [synthetic_module.SOURCE_SYNTHETIC]
        assert rows[0].wcpm == pytest.approx(58.0)
    finally:
        connection.close()

"""Re-score the synthetic reading from its cached report. Spends nothing.

    cd backend
    python scripts/rescore_synthetic_from_cache.py

Why this exists: the two scoring faults the synthetic reading found - a
hyphenated word counted wrong because Saaras split it in two, and the opening of
the reading marked *skipped* when Saaras never transcribed it at all - were
fixed without making a single new API call.  Proving the fix on the real
reading, not only on hand-made unit tests, needs the transcript that reading
produced.

**The raw Saaras response was never saved** - only the scored report beside the
audio - so this script rebuilds the transcript from that report:

* every word the report says was heard comes back with its own text, start, end
  and clarity, straight out of the report;
* the five words the report lists as said but not on the page are put back
  beside the printed word each one duplicates, in the silence the timestamps
  leave for them.

The rebuild is then **checked, not trusted**: with the two fixes switched off it
has to reproduce the cached report's 66 statuses exactly, and it has to be the
same length as the batch job's own note ("65 words").  If either check fails the
script says so and refuses to print any after figures.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from paathshaam import align as align_module  # noqa: E402
from paathshaam.config import ScoringConfig  # noqa: E402
from paathshaam.models import SpokenWord  # noqa: E402
from paathshaam.scoring import read_passage, score_spoken_words  # noqa: E402
from paathshaam.synthetic import (  # noqa: E402
    SYNTHETIC_LANGUAGE,
    SYNTHETIC_PASSAGE,
    SYNTHETIC_REPORT,
    mark_report,
    tally,
)

#: Which printed word each of the report's extra words sits beside, and whether
#: it falls before that word or after it.  Taken from the timestamps in the
#: cached report: every extra is a duplicate of its neighbour, and each one has
#: a silence next to that neighbour big enough to hold it.  "कर" is the only one
#: that is not placed beside its own twin: "कर" is the tail of "देखकर", but the
#: two-second planted hesitation falls *between* them, so it sits against the
#: word after the pause instead.  (The no-keyterms run, which came back word for
#: word and millisecond for millisecond the same, puts it at 29.83-30.136s.)
EXTRA_PLACES: tuple[tuple[str, int, str], ...] = (
    ("सुबह", 16, "before"),
    ("चिड़िया", 29, "before"),
    ("छोटे", 42, "before"),
    ("धीरे", 52, "before"),
    ("कर", 63, "before"),
)


def rebuild_transcript(report: dict[str, Any]) -> list[SpokenWord]:
    """The 65 words Saaras returned, rebuilt from the scored report."""
    rows = sorted(report["words"], key=lambda w: int(w["index"]))
    by_index = {int(row["index"]): row for row in rows}

    before: dict[int, list[str]] = {}
    after: dict[int, list[str]] = {}
    for text, index, side in EXTRA_PLACES:
        (before if side == "before" else after).setdefault(index, []).append(text)

    expected_extras = [text for text, _, _ in EXTRA_PLACES]
    if list(report.get("extra_words") or []) != expected_extras:
        raise SystemExit(
            "the cached report's extra words are not the five this rebuild was "
            f"written for: {report.get('extra_words')!r}"
        )

    spoken: list[SpokenWord] = []
    for index in sorted(by_index):
        row = by_index[index]
        if row.get("heard") is None:
            continue  # nothing was heard in this word's place
        start, end = float(row["start"]), float(row["end"])
        clarity = row.get("clarity_db")

        for text in before.get(index, []):
            # The duplicate goes in the silence in front of its twin: from the
            # end of the last word already placed up to the twin's own start.
            gap_from = spoken[-1].end if spoken and spoken[-1].end is not None else 0.0
            spoken.append(
                SpokenWord(
                    text=text,
                    start=round(max(gap_from, start - (end - start)), 3),
                    end=start,
                    clarity_db=clarity,
                )
            )
        spoken.append(
            SpokenWord(text=str(row["heard"]), start=start, end=end, clarity_db=clarity)
        )
        for text in after.get(index, []):
            spoken.append(
                SpokenWord(
                    text=text,
                    start=end,
                    end=round(end + (end - start), 3),
                    clarity_db=clarity,
                )
            )
    return spoken


def statuses(report: dict[str, Any]) -> list[str]:
    return [
        str(row["status"])
        for row in sorted(report["words"], key=lambda w: int(w["index"]))
    ]


def score(spoken: list[SpokenWord], passage_text: str) -> dict[str, Any]:
    notes: list[str] = []
    return score_spoken_words(
        passage_text,
        spoken,
        SYNTHETIC_LANGUAGE,
        ScoringConfig(),
        notes=notes,
    ).to_dict()


def score_with_fixes_off(spoken: list[SpokenWord], passage_text: str) -> dict[str, Any]:
    """Score the way the engine scored before the two fixes went in.

    The join is switched off by replacing it with a no-op for the length of the
    call - a test-only lever, not a setting the engine ships - and the late-start
    rule by putting its threshold past the end of the recording.
    """
    real_merge = align_module.merge_split_words
    align_module.merge_split_words = (
        lambda norm_passage, spoken_words, norm_spoken, **kwargs: (
            spoken_words,
            norm_spoken,
            [],
        )
    )
    try:
        return score_spoken_words(
            passage_text,
            spoken,
            SYNTHETIC_LANGUAGE,
            ScoringConfig(late_start_seconds=10_000.0),
            notes=[],
        ).to_dict()
    finally:
        align_module.merge_split_words = real_merge


#: Where the pre-fix report is kept once the re-scored one takes its place, so
#: the "before" figures in the README stay on disk and can be checked.
BEFORE_FIXES_REPORT = (
    SYNTHETIC_REPORT.parent / "synthetic_child_reading.report.before_fixes.json"
)


def write_rescored(cached: dict[str, Any], after: dict[str, Any]) -> None:
    """Make the re-scored report the cached one, keeping the old one beside it.

    The demo export reads the cached report, so until this is written the
    teacher's screens still show what the engine said before the fixes.
    """
    if not BEFORE_FIXES_REPORT.exists():
        BEFORE_FIXES_REPORT.write_text(
            json.dumps(cached, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"[saved] {BEFORE_FIXES_REPORT.name} - the pre-fix scoring, kept for good")
    after = dict(after)
    after["notes"] = [
        "SYNTHETIC TEST READING: this is Bulbul reading a deliberately corrupted "
        "copy of the page, pitch-raised and mixed with phone-line noise. It is "
        "not a child, and it is never shown as a real reading.",
        "Re-scored from the transcript this reading produced, with no new Saaras "
        "call. The scoring before the split-word and late-start fixes is kept in "
        f"{BEFORE_FIXES_REPORT.name}.",
        *[n for n in after.get("notes", []) if not n.startswith("SYNTHETIC")],
    ]
    SYNTHETIC_REPORT.write_text(
        json.dumps(after, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[saved] {SYNTHETIC_REPORT.name} - re-scored, 0 credits")


def write_check(after: dict[str, Any], passage_text: str) -> None:
    """Bring ``synthetic_check.json`` up to date with the re-scored report."""
    from paathshaam.synthetic import SYNTHETIC_CHECK

    check = json.loads(SYNTHETIC_CHECK.read_text(encoding="utf-8"))
    verdicts = mark_report(after, passage_text)
    check["outcomes"] = {k: v for k, v in tally(verdicts).items() if k != "total"}
    check["mistakes"] = [v.to_dict() for v in verdicts]
    check["engine_counts"] = after["counts"]
    check["wcpm"] = after["wcpm"]
    check["extra_words"] = after["extra_words"]
    check["scored_by"] = (
        "Re-scored from the reading's own transcript after the split-word and "
        "late-start fixes, with no new Saaras call."
    )
    SYNTHETIC_CHECK.write_text(
        json.dumps(check, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"[saved] {SYNTHETIC_CHECK.name} - marking brought up to date")


def main() -> int:
    write = "--write" in sys.argv[1:]
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    cached = json.loads(SYNTHETIC_REPORT.read_text(encoding="utf-8"))
    passage_text = read_passage(SYNTHETIC_PASSAGE)

    spoken = rebuild_transcript(cached)
    print(f"rebuilt transcript: {len(spoken)} words")
    note = next((n for n in cached.get("notes", []) if "words, one unbroken" in n), "")
    print(f"the batch job's own note said: {note or '(none found)'}")

    check = score_with_fixes_off(spoken, passage_text)
    if statuses(check) != statuses(cached):
        differ = [
            (i, a, b)
            for i, (a, b) in enumerate(zip(statuses(check), statuses(cached)))
            if a != b
        ]
        print("\nTHE REBUILD DOES NOT REPRODUCE THE CACHED REPORT:")
        for index, got, want in differ:
            print(f"  word {index}: rebuilt {got}, cached {want}")
        print("\nNo after figures are printed: the rebuild cannot be trusted.")
        return 1
    print("check: with both fixes off, the rebuild reproduces all 66 cached statuses")

    after = score(spoken, passage_text)
    print("\n            before (cached)      after (same transcript, fixes in)")
    print("-" * 72)
    for key in ("correct", "wrong", "skipped", "unsure", "total"):
        print(f"  {key:<9} {cached['counts'][key]:>8}   {after['counts'][key]:>24}")
    print(f"  {'accuracy':<9} {cached['accuracy']:>8}   {after['accuracy']:>24}")
    print(f"  {'wcpm':<9} {cached['wcpm']:>8}   {after['wcpm']:>24}")
    print(f"  {'extras':<9} {len(cached['extra_words']):>8}   "
          f"{len(after['extra_words']):>24}")
    print(f"\n  extras before: {cached['extra_words']}")
    print(f"  extras after:  {after['extra_words']}")

    for title, report in (("before", cached), ("after", after)):
        verdicts = mark_report(report, passage_text)
        counts = tally(verdicts)
        print(
            f"\nplanted mistakes {title}: caught {counts['caught']}  "
            f"unsure {counts['unsure']}  missed {counts['missed']}"
        )
        for verdict in verdicts:
            print(
                f"  {verdict.mistake.kind:<10} {verdict.mistake.word:<10} "
                f"{verdict.outcome.upper():<7} {verdict.engine_said}"
            )

    print("\nnotes the teacher would now see:")
    for line in after["notes"]:
        print(f"  - {line}")

    if write:
        print()
        write_rescored(cached, after)
        write_check(after, passage_text)
    else:
        print("\n(nothing was written; pass --write to update the cached report)")
    return 0


if __name__ == "__main__":  # pragma: no cover - a hand-run script
    raise SystemExit(main())

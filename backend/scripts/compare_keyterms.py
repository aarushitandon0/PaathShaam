"""Score the synthetic reading again with no keyterms, and compare. One call.

    cd backend
    python scripts/compare_keyterms.py --budget 0.4

Why: in the first scoring of ``samples/readings/synthetic_child_reading.wav``
the planted misread was *missed*.  "बाग" was read as "बाघ" on purpose, and
Saaras handed back "बाग" - the printed word - so the engine had nothing to
mark.  The page's own words had been sent as keyterms, and a keyterm is a hint,
so the suspicion was that the hint had pulled the misread word back to the word
on the page - the one place a hint must not help.

**It had not.**  The run this script made came back word for word and millisecond
for millisecond the same as the run with keyterms, bar one spurious token, and
the misread was missed either way.  The keyterms are kept on.

So this runs the same audio through the same engine once more with
``use_keyterms=False`` and prints the two readings side by side, word by word,
wherever they differ.  **It changes no default.**  The recommendation is printed
for the owner to decide on.

One Saaras call, priced from the rate card first, refused if it would take this
step past ``--budget``, recorded in the same ledger, cached on its own report
file, and no retries.  The transcript it returns is saved beside the report, so
every later comparison costs nothing.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import soundfile as sf  # noqa: E402

from paathshaam.config import MissingAPIKey, ScoringConfig  # noqa: E402
from paathshaam.models import SpokenWord  # noqa: E402
from paathshaam.sarvam_client import SarvamCallFailed  # noqa: E402
from paathshaam.scoring import read_passage, score_spoken_words  # noqa: E402
from paathshaam.synthetic import (  # noqa: E402
    SYNTHETIC_DIR,
    SYNTHETIC_LANGUAGE,
    SYNTHETIC_PASSAGE,
    SYNTHETIC_REPORT,
    SYNTHETIC_WAV,
    mark_report,
    tally,
)

from scripts.make_synthetic_reading import guard_step  # noqa: E402
from scripts.rescore_synthetic_from_cache import rebuild_transcript  # noqa: E402
from scripts.smoke_sarvam import RATES, OverBudget, record_spend  # noqa: E402

#: The no-keyterms scoring and the transcript it came from.  Both are cached:
#: once they exist this script never calls Saaras again.
NO_KEYTERMS_REPORT = SYNTHETIC_DIR / "synthetic_child_reading.no_keyterms.report.json"
NO_KEYTERMS_TRANSCRIPT = SYNTHETIC_DIR / "synthetic_child_reading.no_keyterms.words.json"


def run_without_keyterms(*, budget: float, step: str) -> dict[str, Any]:
    """One Saaras run on the same audio with the page not sent as keyterms."""
    if NO_KEYTERMS_TRANSCRIPT.exists():
        # The words Saaras returned were saved the first time, so the scoring is
        # redone from them rather than from a report that may predate a fix.
        print(
            f"[cache] saaras: re-scoring {NO_KEYTERMS_TRANSCRIPT.name} - "
            "no call, 0 credits"
        )
        saved = json.loads(NO_KEYTERMS_TRANSCRIPT.read_text(encoding="utf-8"))
        spoken = [SpokenWord(**dict(word)) for word in saved["words"]]
        payload = score_spoken_words(
            read_passage(SYNTHETIC_PASSAGE),
            spoken,
            SYNTHETIC_LANGUAGE,
            ScoringConfig(use_keyterms=False),
            notes=["re-scored from the saved transcript; no new Saaras call"],
        ).to_dict()
        NO_KEYTERMS_REPORT.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return payload

    seconds = sf.info(str(SYNTHETIC_WAV)).duration
    estimate = seconds / 60.0 * RATES["stt_per_minute"]
    print(
        f"[cost ] saaras: {seconds:.1f}s of audio, about {estimate:.3f} credits "
        f"(Rs {estimate:.3f})"
    )
    guard_step(estimate, budget, step, "the no-keyterms Saaras run")

    from paathshaam.scoring import score_reading

    transcript: list[SpokenWord] = []
    report = score_reading(
        SYNTHETIC_WAV,
        SYNTHETIC_PASSAGE,
        SYNTHETIC_LANGUAGE,
        ScoringConfig(use_keyterms=False),
        keep_transcript=transcript,
    )
    total = record_spend(
        f"{step}_saaras_no_keyterms", f"{seconds:.1f}s at 8000 Hz, no keyterms", estimate
    )
    print(f"[spent] saaras: {estimate:.3f} credits (ledger total {total:.3f})")

    payload = report.to_dict()
    payload["notes"] = [
        "SYNTHETIC TEST READING scored with NO keyterms, to measure what the "
        "page-as-keyterms hint does to a misread word. Bulbul, not a child.",
        *payload["notes"],
    ]
    NO_KEYTERMS_REPORT.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    NO_KEYTERMS_TRANSCRIPT.write_text(
        json.dumps(
            {
                "what_this_is": (
                    "The words Saaras returned for the synthetic test reading "
                    "with no keyterms. Words only, no audio: the recording "
                    "itself is never kept beyond scoring."
                ),
                "words": [w.to_dict() for w in transcript],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"[saved] {NO_KEYTERMS_TRANSCRIPT.name} - later comparisons cost nothing")
    return payload


def rows(report: dict[str, Any]) -> dict[int, dict[str, Any]]:
    return {int(row["index"]): row for row in report["words"]}


def compare(with_hints: dict[str, Any], without: dict[str, Any], passage_text: str) -> None:
    a, b = rows(with_hints), rows(without)

    print("\nThe planted misread: बाग, read aloud as बाघ")
    print("-" * 78)
    misread = min(
        index for index, row in a.items() if str(row["normalized"]) == "बाग"
    )
    for title, row in (("with hints   ", a[misread]), ("without hints", b.get(misread))):
        if row is None:
            print(f"  {title}  (no word at index {misread})")
            continue
        print(
            f"  {title}  heard {str(row['heard']):<8} "
            f"{str(row['status']):<8} similarity {row['similarity']}"
        )
    caught = str(b.get(misread, {}).get("status")) in ("wrong", "unsure")
    print(
        "  -> the misread was "
        + ("CAUGHT without the hints" if caught else "MISSED without the hints too")
    )

    print("\nEvery other word that changed")
    print("-" * 78)
    changed = 0
    for index in sorted(a):
        left, right = a[index], b.get(index)
        if right is None:
            continue
        if index == misread:
            continue
        if left["heard"] == right["heard"] and left["status"] == right["status"]:
            continue
        changed += 1
        print(
            f"  {index:>3} {left['passage_word']:<12} "
            f"with: {str(left['heard']):<12} {str(left['status']):<8} | "
            f"without: {str(right['heard']):<12} {str(right['status'])}"
        )
    if not changed:
        print("  nothing else changed")

    print("\nThe two readings as a whole")
    print("-" * 78)
    print(f"  {'':<10}{'with hints':>14}{'without hints':>16}")
    for key in ("correct", "wrong", "skipped", "unsure"):
        print(
            f"  {key:<10}{with_hints['counts'][key]:>14}{without['counts'][key]:>16}"
        )
    print(f"  {'accuracy':<10}{with_hints['accuracy']:>14}{without['accuracy']:>16}")
    print(f"  {'wcpm':<10}{with_hints['wcpm']:>14}{without['wcpm']:>16}")
    print(
        f"  {'extras':<10}{len(with_hints['extra_words']):>14}"
        f"{len(without['extra_words']):>16}"
    )
    print(f"  extras with hints:    {with_hints['extra_words']}")
    print(f"  extras without hints: {without['extra_words']}")

    for title, report in (("with hints", with_hints), ("without hints", without)):
        verdicts = mark_report(report, passage_text)
        counts = tally(verdicts)
        print(
            f"\nplanted mistakes, {title}: caught {counts['caught']}  "
            f"unsure {counts['unsure']}  missed {counts['missed']}"
        )
        for verdict in verdicts:
            print(
                f"  {verdict.mistake.kind:<10} {verdict.mistake.word:<10} "
                f"{verdict.outcome.upper():<7} {verdict.engine_said}"
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--budget", type=float, default=0.4)
    parser.add_argument("--step", default="keyterms")
    args = parser.parse_args(argv)
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    if not SYNTHETIC_WAV.exists():
        print(f"{SYNTHETIC_WAV} is not there; nothing to score.")
        return 1
    if not SYNTHETIC_REPORT.exists():
        print(f"{SYNTHETIC_REPORT} is not there; there is nothing to compare against.")
        return 1

    try:
        without = run_without_keyterms(budget=args.budget, step=args.step)
    except (MissingAPIKey, OverBudget, SarvamCallFailed) as exc:
        print(f"\nNo call was made: {exc}")
        return 1

    # The cached with-keyterms report was scored before the split-word and
    # late-start fixes went in, so comparing it straight against a run made
    # after them would mix three changes together.  The with-hints side is
    # therefore its own transcript re-scored by today's engine, which
    # rescore_synthetic_from_cache.py checks reproduces the cached statuses
    # exactly when the two fixes are switched off.
    cached = json.loads(SYNTHETIC_REPORT.read_text(encoding="utf-8"))
    passage_text = read_passage(SYNTHETIC_PASSAGE)
    with_hints = score_spoken_words(
        passage_text,
        rebuild_transcript(cached),
        SYNTHETIC_LANGUAGE,
        ScoringConfig(),
        notes=[],
    ).to_dict()
    print(
        "\nwith hints = the cached transcript re-scored by today's engine; "
        "without hints = the run just made."
    )
    compare(with_hints, without, passage_text)
    print("\nNo default was changed. The recommendation is in the step's write-up.")
    return 0


if __name__ == "__main__":  # pragma: no cover - a hand-run script
    raise SystemExit(main())

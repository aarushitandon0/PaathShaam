"""The test harness: score one recording against one page from the command line.

    python -m paathshaam.score --audio reading.wav --passage passage.txt --lang hi-IN

Prints the page back with every word coloured by what the app decided, the
words correct per minute, and the counts, and writes the full JSON next to the
audio file (or wherever --json says).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .config import MissingAPIKey, ScoringConfig
from .models import ReadingReport, WordStatus
from .sarvam_client import SarvamCallFailed

# ANSI styling. Grey for "the app is not judging this", which is the colour the
# teacher's page will use too.
_RESET = "\033[0m"
_STYLES: dict[WordStatus, str] = {
    WordStatus.CORRECT: "\033[32m",  # green
    WordStatus.WRONG: "\033[31m",  # red
    WordStatus.UNSURE: "\033[90m",  # grey
    WordStatus.SKIPPED: "\033[90m\033[9m",  # grey, struck through
}


def _enable_ansi_and_utf8() -> bool:
    """Make a Windows console show colours and Devanagari. Returns colour on/off."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
        except (AttributeError, ValueError):  # pragma: no cover - exotic streams
            pass

    if os.environ.get("NO_COLOR"):
        return False
    if not sys.stdout.isatty():
        return False
    if sys.platform == "win32":  # pragma: no cover - Windows only
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            # 7 == ENABLE_VIRTUAL_TERMINAL_PROCESSING | existing default flags
            kernel32.SetConsoleMode(kernel32.GetStdHandle(-11), 7)
        except Exception:  # noqa: BLE001
            return False
    return True


def render_passage(report: ReadingReport, *, colour: bool = True) -> str:
    """The passage with each word coloured by its status, wrapped to the page."""
    pieces: list[str] = []
    line_length = 0
    for word in report.words:
        text = word.passage_word
        if colour:
            text = f"{_STYLES[word.status]}{text}{_RESET}"
        if line_length + len(word.passage_word) > 72:
            pieces.append("\n")
            line_length = 0
        pieces.append(text + " ")
        line_length += len(word.passage_word) + 1
    return "".join(pieces).strip()


def render_summary(report: ReadingReport, *, colour: bool = True) -> str:
    """The lines a teacher would read: speed, counts, and the words to practise."""
    counts = report.counts
    lines: list[str] = []

    wcpm = "not measurable" if report.wcpm is None else f"{report.wcpm:.0f}"
    seconds = (
        "unknown" if report.reading_seconds is None else f"{report.reading_seconds:.1f}s"
    )
    lines.append(f"Words correct per minute: {wcpm}   (read for {seconds})")

    accuracy = (
        "not measurable" if report.accuracy is None else f"{report.accuracy:.0%}"
    )
    lines.append(
        f"Correct {counts['correct']}   wrong {counts['wrong']}   "
        f"skipped {counts['skipped']}   unsure {counts['unsure']}   "
        f"of {counts['total']} words on the page   (accuracy {accuracy})"
    )

    practise = [
        w.passage_word
        for w in report.words
        if w.status in (WordStatus.WRONG, WordStatus.SKIPPED)
    ]
    if practise:
        lines.append("Words to practise: " + ", ".join(practise[:20]))

    unsure = [w.passage_word for w in report.words if w.status is WordStatus.UNSURE]
    if unsure:
        lines.append(
            f"Not judged ({len(unsure)}): " + ", ".join(unsure[:20])
        )

    if report.extra_words:
        lines.append(
            f"Said but not on the page ({len(report.extra_words)}): "
            + ", ".join(report.extra_words[:15])
        )

    verdict = "NEEDS HELP" if report.needs_help else "doing fine"
    if colour:
        verdict = (
            f"\033[31m{verdict}{_RESET}"
            if report.needs_help
            else f"\033[32m{verdict}{_RESET}"
        )
    lines.append(f"Verdict: {verdict}")
    for reason in report.needs_help_reasons:
        lines.append(f"  - {reason}")

    for note in report.notes:
        lines.append(f"Note: {note}")

    return "\n".join(lines)


def _legend(colour: bool) -> str:
    if not colour:
        return "Legend: correct / wrong / unsure / skipped"
    return (
        f"Legend: {_STYLES[WordStatus.CORRECT]}correct{_RESET}  "
        f"{_STYLES[WordStatus.WRONG]}wrong{_RESET}  "
        f"{_STYLES[WordStatus.UNSURE]}unsure{_RESET}  "
        f"{_STYLES[WordStatus.SKIPPED]}skipped{_RESET}"
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m paathshaam.score",
        description=(
            "Score one child's reading of one textbook page. Needs SARVAM_API_KEY "
            "in .env."
        ),
    )
    parser.add_argument("--audio", required=True, help="the child's recording")
    parser.add_argument(
        "--passage", required=True, help="UTF-8 text file of the printed page"
    )
    parser.add_argument(
        "--lang",
        default="hi-IN",
        help="language of the reading, e.g. hi-IN or mr-IN (default: hi-IN)",
    )
    parser.add_argument(
        "--json",
        help="where to write the JSON report (default: next to the audio file)",
    )
    parser.add_argument(
        "--work-dir",
        help=(
            "keep the converted 8 kHz audio and the chunks here instead of in a "
            "temporary folder that is deleted"
        ),
    )
    parser.add_argument(
        "--telephone-filter",
        action="store_true",
        help="also apply a 300-3400 Hz band-pass, the harsher phone-line test",
    )
    parser.add_argument(
        "--wcpm-target",
        type=float,
        help="words correct per minute below which the child needs help",
    )
    parser.add_argument(
        "--max-error-rate",
        type=float,
        help="share of wrong or skipped words above which the child needs help",
    )
    parser.add_argument(
        "--no-colour", action="store_true", help="plain text, no ANSI colours"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    colour = _enable_ansi_and_utf8() and not args.no_colour

    config = ScoringConfig.from_env()
    overrides: dict[str, float] = {}
    if args.wcpm_target is not None:
        overrides["wcpm_target"] = args.wcpm_target
    if args.max_error_rate is not None:
        overrides["max_error_rate"] = args.max_error_rate
    if overrides:
        config = ScoringConfig(**{**config.as_dict(), **overrides})

    from .scoring import score_reading  # imported late so --help needs no audio deps

    try:
        report = score_reading(
            args.audio,
            args.passage,
            args.lang,
            config,
            work_dir=args.work_dir,
            telephone_filter=args.telephone_filter,
        )
    except MissingAPIKey as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (SarvamCallFailed, ValueError, OSError, RuntimeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print()
    print(_legend(colour))
    print()
    print(render_passage(report, colour=colour))
    print()
    print(render_summary(report, colour=colour))

    json_path = Path(args.json) if args.json else Path(args.audio).with_suffix(".json")
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"\nJSON written to {json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

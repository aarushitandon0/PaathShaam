"""The teacher says the page, and this prints what tonight would be.

    python -m paathshaam.plan_tonight --audio teacher.wav

One sentence in, one page out:

1. **Saaras** writes down what she said.
2. **Sarvam 105B** turns it into a class, a section, a subject, a page and a
   time, filling in 7 pm and today when she did not say them.
3. ``textbooks.json`` finds the book that class and subject means.
4. **Document AI** reads that printed page and the exercises, captions and page
   numbers are dropped.

Nothing is called and nothing is stored: this is the screen she reads before she
presses "Call tonight".  Use ``--text`` to try a sentence without recording it.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .config import MissingAPIKey, ScoringConfig
from .doc_ai import PdfError
from .passage import extract_passage, render as render_passage_result
from .sarvam_client import SarvamCallFailed, build_client
from .score import _enable_ansi_and_utf8
from .textbooks import (
    DEFAULT_TEXTBOOKS_DIR,
    BookNotFound,
    TextbookError,
    find_book,
    load_books,
)
from .understand import (
    CouldNotUnderstand,
    TeacherRequest,
    transcribe_teacher,
    understand_text,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m paathshaam.plan_tonight",
        description=(
            "Turn the teacher's one spoken sentence into tonight's class, page, "
            "passage and call time, ready for her to approve."
        ),
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--audio", help="a recording of the teacher's sentence (WAV, MP3, OGG...)"
    )
    source.add_argument(
        "--text",
        help=(
            'the sentence as text, to skip Saaras: --text "Class 3B, Hindi, '
            'page 32, aaj shaam saat baje"'
        ),
    )
    parser.add_argument(
        "--language",
        default="unknown",
        help=(
            "the language she spoke, as hi-IN or mr-IN. The default, unknown, "
            "lets Saaras detect it"
        ),
    )
    parser.add_argument(
        "--textbooks",
        type=Path,
        default=DEFAULT_TEXTBOOKS_DIR,
        help=f"the textbooks folder (default: {DEFAULT_TEXTBOOKS_DIR})",
    )
    parser.add_argument(
        "--keep-titles",
        action="store_true",
        help="keep the page's heading in the passage",
    )
    parser.add_argument(
        "--digital-text",
        action="store_true",
        help="read the PDF's text layer instead of running OCR",
    )
    parser.add_argument(
        "--refresh", action="store_true", help="parse the page again even if cached"
    )
    parser.add_argument(
        "--show-dropped",
        action="store_true",
        help="also list what was left out of the passage, and why",
    )
    parser.add_argument("--json", help="where to write the plan as JSON")
    return parser


def render_plan(request: TeacherRequest) -> str:
    """The heading of the plan: who, what and when."""
    lines = [
        f'She said: "{request.transcript}"',
        "",
        f"Class:    {request.class_label}",
        f"Subject:  {request.subject or '(not said)'}",
        f"Page:     {request.page}",
        f"Calls at: {request.call_time_label} on "
        f"{request.call_at.strftime('%d %b %Y')}",
    ]
    if request.defaults_used:
        lines.append("")
        lines.append("Filled in by the app: " + "; ".join(request.defaults_used))
    for note in request.notes:
        lines.append(f"Note: {note}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:  # noqa: C901 - one linear script
    args = build_parser().parse_args(argv)
    _enable_ansi_and_utf8()

    config = ScoringConfig.from_env()
    now = datetime.now()

    try:
        client = build_client()
    except MissingAPIKey as exc:
        print(exc, file=sys.stderr)
        return 1
    except SarvamCallFailed as exc:
        print(exc, file=sys.stderr)
        return 1

    # 1 and 2: what did she ask for?
    try:
        transcript = args.text
        if transcript is None:
            transcript = transcribe_teacher(
                args.audio, config, client=client, language_code=args.language
            )
        request = understand_text(transcript, config, client=client, now=now)
    except CouldNotUnderstand as exc:
        print(exc, file=sys.stderr)
        return 1
    except SarvamCallFailed as exc:
        print(exc, file=sys.stderr)
        return 1

    print(render_plan(request))
    print()

    # 3: which book is that?
    try:
        books = load_books(args.textbooks)
        book = find_book(
            books,
            class_number=request.class_number,
            subject=request.subject,
        )
    except BookNotFound as exc:
        print(exc, file=sys.stderr)
        print(
            "\nAdd the book to textbooks/textbooks.json, or say the subject in "
            "the sentence.",
            file=sys.stderr,
        )
        return 1
    except TextbookError as exc:
        print(exc, file=sys.stderr)
        return 1

    # 4: what is on that page?
    try:
        result = extract_passage(
            book,
            request.page,
            config,
            client=client,
            textbooks_dir=args.textbooks,
            keep_titles=args.keep_titles,
            refresh=args.refresh,
            digital_text=args.digital_text,
        )
    except (TextbookError, PdfError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except SarvamCallFailed as exc:
        print(f"Document AI: {exc}", file=sys.stderr)
        return 1

    print(render_passage_result(result, show_dropped=args.show_dropped))
    print()
    print(
        f'If this is right, press "Call tonight": '
        f"{request.class_label} reads page {request.page} at "
        f"{request.call_time_label}."
    )

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "teacher_request": request.to_dict(),
            "page": result.to_dict(),
        }
        out.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"JSON written to {out}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

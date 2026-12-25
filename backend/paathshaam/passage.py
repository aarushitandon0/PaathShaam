"""Tonight's passage: one printed textbook page, as text a child can read.

    python -m paathshaam.passage --book "Class 3 Hindi" --page 32

What happens, in order:

1. ``textbooks.json`` says which PDF "Class 3 Hindi" is, and which PDF page
   carries printed page 32.
2. That one page is cut out of the PDF with pypdf - Document AI is billed per
   page and capped at 20 pages a job, so the whole book is never uploaded.
3. **Document AI (Parse)** reads the page and returns its blocks with layout
   tags.
4. :mod:`paathshaam.passage_clean` keeps only the reading text: the page number,
   the running header, the picture captions and the exercises are dropped.
5. The blocks are **cached** under ``textbooks/.cache``, keyed by the SHA-256 of
   that one page, so the same page is never parsed - or paid for - twice, and a
   replaced PDF invalidates its own cache.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import MissingAPIKey, ScoringConfig
from .doc_ai import (
    Block,
    PdfError,
    blocks_from_dicts,
    blocks_to_dicts,
    page_count,
    parse_pdf_page,
    slice_one_page,
)
from .passage_clean import CleanPassage, clean_blocks
from .sarvam_client import SarvamCallFailed
from .score import _enable_ansi_and_utf8
from .textbooks import (
    DEFAULT_TEXTBOOKS_DIR,
    TextBook,
    TextbookError,
    find_book,
    load_books,
)

#: Folder inside /textbooks where parsed pages are kept.
CACHE_DIRNAME = ".cache"

#: Bumped when the cache's own shape changes, so an old file is re-parsed
#: instead of being read wrongly.
CACHE_VERSION = 1


@dataclass
class PassageResult:
    """One extracted page, and where it came from."""

    book: TextBook
    printed_page: int
    pdf_page: int
    passage: CleanPassage
    blocks: list[Block]
    from_cache: bool = False
    cache_path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "book": self.book.to_dict(),
            "printed_page": self.printed_page,
            "pdf_page": self.pdf_page,
            "language_code": self.book.language_code,
            "from_cache": self.from_cache,
            "cache_path": None if self.cache_path is None else str(self.cache_path),
            "passage": self.passage.to_dict(),
        }


def cache_path_for(book: TextBook, printed_page: int, textbooks_dir: Path) -> Path:
    """Where this page's parsed blocks are kept."""
    return textbooks_dir / CACHE_DIRNAME / book.id / f"page-{printed_page:04d}.json"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_cache(path: Path) -> dict[str, Any] | None:
    """Read a cached page, or return ``None`` if there is nothing usable."""
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("cache_version") != CACHE_VERSION:
        return None
    if not payload.get("blocks"):
        return None
    return payload


def write_cache(
    path: Path,
    *,
    book: TextBook,
    printed_page: int,
    pdf_page: int,
    page_sha256: str,
    blocks: list[Block],
    config: ScoringConfig,
) -> None:
    """Save a parsed page so it is never parsed twice."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "cache_version": CACHE_VERSION,
        "book_id": book.id,
        "book": book.to_dict(),
        "printed_page": printed_page,
        "pdf_page": pdf_page,
        "page_sha256": page_sha256,
        "language_code": book.language_code,
        "doc_ai_model": config.doc_ai_model,
        "parsed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "blocks": blocks_to_dicts(blocks),
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def extract_passage(
    book: TextBook,
    printed_page: int,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    textbooks_dir: Path | None = None,
    pdf_page: int | None = None,
    keep_titles: bool = False,
    use_cache: bool = True,
    refresh: bool = False,
    digital_text: bool = False,
) -> PassageResult:
    """Return the reading text of one printed page, parsing it only if needed.

    ``pdf_page`` overrides the printed-page conversion, for checking a book
    whose ``first_printed_page`` has not been worked out yet.
    """
    directory = Path(textbooks_dir or book.directory)
    cache_file = cache_path_for(book, printed_page, directory)
    cached = None if refresh or not use_cache else read_cache(cache_file)

    pdf_exists = book.path.exists()

    # The cache is keyed by the bytes of the single page, so a replaced PDF
    # invalidates it by itself.  With no PDF at hand the cache is still served,
    # which is what lets a demo run from an already-extracted page.
    page_sha: str | None = None
    resolved_pdf_page = pdf_page

    if pdf_exists:
        if resolved_pdf_page is None:
            resolved_pdf_page = book.pdf_page_for(
                printed_page, page_count=page_count(book.path)
            )
        with tempfile.TemporaryDirectory(prefix="paathshaam-page-") as work:
            sliced = slice_one_page(
                book.path, resolved_pdf_page, Path(work) / "page.pdf"
            )
            page_sha = _sha256(sliced)
    elif cached is None:
        raise PdfError(
            f"no textbook PDF at {book.path}, and no cached page {printed_page} "
            f"either. Drop the PDF in {directory} (see textbooks/README.md)."
        )

    if cached is not None:
        same_page = page_sha is None or cached.get("page_sha256") == page_sha
        if same_page:
            blocks = blocks_from_dicts(cached["blocks"])
            passage = clean_blocks(blocks, keep_titles=keep_titles)
            if page_sha is None:
                passage.notes.append(
                    f"Read from the cache: {book.file} is not in /textbooks, so "
                    f"the page could not be checked against the PDF."
                )
            return PassageResult(
                book=book,
                printed_page=printed_page,
                pdf_page=int(cached.get("pdf_page") or resolved_pdf_page or 0),
                passage=passage,
                blocks=blocks,
                from_cache=True,
                cache_path=cache_file,
            )

    if resolved_pdf_page is None:  # pragma: no cover - guarded above
        raise PdfError(f"cannot work out which PDF page carries page {printed_page}")

    blocks = parse_pdf_page(
        book.path,
        resolved_pdf_page,
        book.language_code,
        config,
        client=client,
        digital_text=digital_text,
    )
    if use_cache and page_sha is not None:
        write_cache(
            cache_file,
            book=book,
            printed_page=printed_page,
            pdf_page=resolved_pdf_page,
            page_sha256=page_sha,
            blocks=blocks,
            config=config,
        )

    return PassageResult(
        book=book,
        printed_page=printed_page,
        pdf_page=resolved_pdf_page,
        passage=clean_blocks(blocks, keep_titles=keep_titles),
        blocks=blocks,
        from_cache=False,
        cache_path=cache_file if use_cache else None,
    )


def render(result: PassageResult, *, show_dropped: bool = False) -> str:
    """The page as the owner reads it on the terminal."""
    passage = result.passage
    lines = [
        f"{result.book.name}"
        + (f" ({result.book.book_title})" if result.book.book_title else ""),
        f"printed page {result.printed_page}  ·  PDF page {result.pdf_page}  ·  "
        f"{result.book.language_code}  ·  "
        + ("from cache" if result.from_cache else "parsed just now"),
        "",
    ]
    if passage.title:
        lines.append(f"Title on the page: {passage.title}")
        lines.append("")
    lines.append(passage.text or "(nothing on this page reads as text)")
    lines.append("")
    lines.append(f"{passage.word_count} words for the child to read.")

    if show_dropped and passage.dropped:
        lines.append("")
        lines.append("Left out of the passage:")
        for item in passage.dropped:
            label = item.layout_tag or "untagged"
            lines.append(f"  [{item.reason}] ({label}) {item.text[:70]}")

    for note in passage.notes:
        lines.append(f"Note: {note}")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m paathshaam.passage",
        description=(
            "Read one printed page of a textbook with Sarvam Document AI and "
            "print the text a child is meant to read aloud."
        ),
    )
    parser.add_argument(
        "--book",
        help='the book, as named in textbooks.json, e.g. "Class 3 Hindi"',
    )
    parser.add_argument(
        "--class",
        dest="class_number",
        type=int,
        help="the class number, instead of --book: 3 for Class 3",
    )
    parser.add_argument(
        "--subject", help='the subject, with --class: "Hindi", "Marathi"'
    )
    parser.add_argument(
        "--page",
        type=int,
        required=True,
        help="the page number printed on the page the teacher said",
    )
    parser.add_argument(
        "--pdf-page",
        type=int,
        help=(
            "use this PDF page instead of working it out from --page. For "
            "checking a book whose first_printed_page is not known yet"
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
        help="keep the page's heading in the passage instead of only reporting it",
    )
    parser.add_argument(
        "--digital-text",
        action="store_true",
        help=(
            "read the PDF's own text layer instead of running OCR. Faster and "
            "exact on a born-digital PDF, nonsense on one with a legacy "
            "Devanagari font, so check the output"
        ),
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="parse the page again even if it is cached",
    )
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="do not read or write the page cache",
    )
    parser.add_argument(
        "--show-dropped",
        action="store_true",
        help="also list what was left out of the passage, and why",
    )
    parser.add_argument("--json", help="where to write the result as JSON")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _enable_ansi_and_utf8()

    if not args.book and args.class_number is None:
        print("give either --book or --class", file=sys.stderr)
        return 2

    config = ScoringConfig.from_env()

    try:
        books = load_books(args.textbooks)
        book = find_book(
            books,
            name=args.book,
            class_number=args.class_number,
            subject=args.subject,
        )
        result = extract_passage(
            book,
            args.page,
            config,
            textbooks_dir=args.textbooks,
            pdf_page=args.pdf_page,
            keep_titles=args.keep_titles,
            use_cache=not args.no_cache,
            refresh=args.refresh,
            digital_text=args.digital_text,
        )
    except (TextbookError, PdfError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except MissingAPIKey as exc:
        print(exc, file=sys.stderr)
        return 1
    except SarvamCallFailed as exc:
        print(f"Document AI: {exc}", file=sys.stderr)
        return 1

    print(render(result, show_dropped=args.show_dropped))

    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(
            json.dumps(result.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"\nJSON written to {out}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

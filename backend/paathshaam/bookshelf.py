"""The teacher's own bookshelf: the textbook she uploaded, and the page she picks.

:mod:`paathshaam.textbooks` is the shelf the *owner* fills by hand, by dropping
PDFs in ``/textbooks`` and listing them in ``textbooks.json``.  This module is
the shelf the *teacher* fills from her own screen: she uploads her class's
textbook PDF once, or photographs a single page, and from then on she sets
tonight's reading by picking the book and typing the page number.

What happens to an upload:

1. The file is checked - PDF, JPEG, PNG or TIFF, which is what the Parse
   formats table accepts - and written under ``textbooks/uploads``, which is
   git-ignored.  A PDF's page count is read with pypdf so a page number can be
   checked against it before a single page is ever sent to be read.
2. When she sets tonight's page, the one page she asked for is cut out of the
   PDF and read by **Document AI Parse** (:mod:`paathshaam.doc_ai`), exactly as
   a shelf book's page is.  A photographed page is posted as it is: it is
   already one page.
3. The blocks are cleaned by :mod:`paathshaam.passage_clean`, so the page
   number, the running header, the picture captions and the exercises are left
   out and what is left is the text a child reads.
4. The parsed blocks are **cached** per upload and page, keyed by the SHA-256 of
   the bytes that were actually sent, so the same page is never read - or paid
   for - twice.

Unlike a register photo, the uploaded file is kept.  It is a printed schoolbook
page: it holds no child's name, no parent's number and nothing anybody said.
It has to stay, because the confirm screen shows her that page beside the text
that was read off it, and because tomorrow's page is in the same book.

Nothing here decides that a page is good enough to call children with.  That is
:func:`check_passage`, and :func:`paathshaam.store.approve_run` will not
schedule a call for a page no teacher has confirmed.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tempfile
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from .config import REPO_ROOT, ScoringConfig
from .doc_ai import (
    PdfError,
    blocks_from_dicts,
    blocks_to_dicts,
    page_count,
    parse_one_file,
    slice_one_page,
)
from .normalize import LANGUAGE_TO_SCRIPT, script_of, split_words
from .passage_clean import CleanPassage, clean_blocks
from .store import (
    TextbookUpload,
    UPLOAD_PAGE_PHOTO,
    UPLOAD_PDF,
    add_textbook_upload,
    get_textbook_upload,
)

#: Where uploaded textbooks are kept, one folder per class.  Git-ignored: an
#: NCERT or state-board PDF is not ours to redistribute.
UPLOADS_DIR = REPO_ROOT / "textbooks" / "uploads"

#: Where parsed pages of uploaded books are cached.
UPLOAD_CACHE_DIR = UPLOADS_DIR / ".cache"

#: What an upload may be, and the media type each is posted to Parse with.
#: Exactly the Parse formats table, minus the ones a teacher would never send:
#: https://docs.sarvam.ai/doc-ai/parse/overview (read 29 Dec 2026).
ACCEPTED_SUFFIXES: dict[str, str] = {
    ".pdf": "application/pdf",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}

#: Parse's own per-file ceiling.  Checked here so a teacher is told plainly
#: rather than waiting for an upload that will be rejected.
MAX_UPLOAD_BYTES = 100 * 1024 * 1024

#: Bumped when the cache's shape changes, so an old file is read again instead
#: of being read wrongly.
CACHE_VERSION = 1


class BookshelfError(RuntimeError):
    """Something is wrong with an uploaded book, with a line she can read."""


class PassageRefused(RuntimeError):
    """This page may not become tonight's reading, and here is exactly why.

    Raised by :func:`check_passage`.  ``code`` is what the screen keys its
    wording off; ``hint`` is the one thing she can do about it.
    """

    def __init__(self, message: str, *, code: str, hint: str = ""):
        super().__init__(message)
        self.code = code
        self.hint = hint

    def to_dict(self) -> dict[str, Any]:
        return {"error": str(self), "code": self.code, "hint": self.hint}


# ---------------------------------------------------------------------------
# Putting a book on the shelf.
# ---------------------------------------------------------------------------


def media_type_for(filename: str) -> str:
    """The media type Parse should be given for this file, or a refusal.

    Decided by the file's extension rather than by whatever the browser said it
    was, because the browser's guess is the one thing in an upload a teacher
    has no control over.
    """
    suffix = Path(filename or "").suffix.lower()
    media_type = ACCEPTED_SUFFIXES.get(suffix)
    if media_type is None:
        raise BookshelfError(
            f"{filename or 'that file'} is not a kind of file Document AI can "
            f"read. Upload the textbook as a PDF, or photograph the page as a "
            f"JPEG or PNG."
        )
    return media_type


def save_uploaded_book(
    connection: sqlite3.Connection,
    *,
    class_id: int,
    teacher_id: int,
    filename: str,
    source: BinaryIO | bytes,
    book_name: str = "",
    subject: str = "",
    language_code: str = "hi-IN",
    first_printed_page: int = 1,
    uploads_dir: Path | None = None,
) -> TextbookUpload:
    """Write one uploaded textbook to disk and put it on the class's shelf.

    A PDF becomes a whole book she can pick any page out of; an image becomes a
    single photographed page.  A PDF that pypdf cannot open is refused *before*
    the row is written, so the shelf never shows a book that cannot be read.
    """
    media_type = media_type_for(filename)
    kind = UPLOAD_PDF if media_type == "application/pdf" else UPLOAD_PAGE_PHOTO

    data = source if isinstance(source, bytes) else source.read()
    if not data:
        raise BookshelfError("that file came through empty. Try uploading it again.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise BookshelfError(
            f"that file is {len(data) // (1024 * 1024)} MB, and Document AI "
            f"takes at most {MAX_UPLOAD_BYTES // (1024 * 1024)} MB a file."
        )

    directory = Path(uploads_dir or UPLOADS_DIR) / f"class-{class_id}"
    directory.mkdir(parents=True, exist_ok=True)
    safe = _safe_filename(filename)
    # The name is made unique by the clock rather than by the upload id,
    # because the file has to be written before the row exists to point at it.
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = directory / f"{stamp}-{safe}"
    target.write_bytes(data)

    pages: int | None = None
    try:
        if kind == UPLOAD_PDF:
            pages = page_count(target)
            if pages < 1:  # pragma: no cover - pypdf does not return 0
                raise BookshelfError("that PDF has no pages in it")
        else:
            pages = 1
    except PdfError as exc:
        target.unlink(missing_ok=True)
        raise BookshelfError(
            f"that file would not open as a PDF ({exc}). If it is a photograph "
            f"of one page, upload it as a JPEG or PNG instead."
        ) from exc

    upload_id = add_textbook_upload(
        connection,
        class_id=class_id,
        teacher_id=teacher_id,
        kind=kind,
        book_name=(book_name.strip() or Path(filename).stem or "textbook"),
        subject=subject.strip(),
        language_code=language_code,
        filename=Path(filename).name,
        stored_path=str(target),
        media_type=media_type,
        page_count=pages,
        first_printed_page=max(1, int(first_printed_page or 1)),
    )
    return get_textbook_upload(connection, upload_id)


def _safe_filename(filename: str) -> str:
    """A file name safe to write to disk, built from the one she uploaded.

    Only the base name is kept, and only letters, digits, dot, dash and
    underscore of it, so nothing in an uploaded name can climb out of the
    uploads folder or name a device.
    """
    base = Path(filename or "book.pdf").name
    cleaned = "".join(
        char if (char.isalnum() or char in "._-") else "-"
        for char in unicodedata.normalize("NFKD", base)
    ).strip("-.")
    return cleaned[:80] or "book.pdf"


def file_for(upload: TextbookUpload) -> Path:
    """Where this book's file is, or a refusal saying it has gone."""
    path = Path(upload.stored_path)
    if not upload.stored_path or not path.exists():
        raise BookshelfError(
            f'the file for "{upload.book_name}" is not on this server any more. '
            f"Upload the book again."
        )
    return path


# ---------------------------------------------------------------------------
# Reading one page out of it.
# ---------------------------------------------------------------------------


@dataclass
class UploadedPage:
    """One page read off an uploaded book, and where it came from."""

    upload: TextbookUpload
    printed_page: int
    pdf_page: int
    passage: CleanPassage
    from_cache: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def text(self) -> str:
        return self.passage.text

    def to_dict(self) -> dict[str, Any]:
        return {
            "book": self.upload.to_dict(),
            "printed_page": self.printed_page,
            "pdf_page": self.pdf_page,
            "language_code": self.upload.language_code,
            "from_cache": self.from_cache,
            "passage": self.passage.to_dict(),
            "notes": self.notes,
        }


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cache_path_for(upload_id: int, printed_page: int, cache_dir: Path | None = None) -> Path:
    """Where this upload's page is cached."""
    directory = Path(cache_dir or UPLOAD_CACHE_DIR)
    return directory / f"upload-{upload_id}" / f"page-{printed_page:04d}.json"


def read_page(
    connection: sqlite3.Connection,
    upload: TextbookUpload,
    printed_page: int,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    refresh: bool = False,
    use_cache: bool = True,
    digital_text: bool = False,
    cache_dir: Path | None = None,
) -> UploadedPage:
    """Read one printed page of an uploaded book, paying for it only once.

    The page number is the one **printed on the paper**, as the teacher says
    it.  A page that is not in the PDF raises
    :class:`paathshaam.store.PageNotInBook` before anything is uploaded, so a
    wrong page number never costs a page of Document AI.
    """
    path = file_for(upload)
    notes: list[str] = []

    if upload.is_page_photo:
        pdf_page = 1
        if printed_page != upload.first_printed_page:
            notes.append(
                f"this is a photograph of a single page, so page "
                f"{printed_page} is that photograph whatever number is on it"
            )
        sent = path
        temp_dir = None
    else:
        pdf_page = upload.pdf_page_for(printed_page)
        temp_dir = tempfile.TemporaryDirectory(prefix="paathshaam-upload-page-")
        sent = slice_one_page(path, pdf_page, Path(temp_dir.name) / "page.pdf")

    try:
        page_sha = _sha256(sent)
        cache_file = cache_path_for(upload.id, printed_page, cache_dir)
        cached = None if (refresh or not use_cache) else _read_cache(cache_file)

        if cached is not None and cached.get("page_sha256") == page_sha:
            blocks = blocks_from_dicts(cached["blocks"])
            notes.append(
                "this page was already read, so Document AI was not called again"
            )
            return UploadedPage(
                upload=upload,
                printed_page=printed_page,
                pdf_page=pdf_page,
                passage=clean_blocks(blocks),
                from_cache=True,
                notes=notes,
            )

        blocks = parse_one_file(
            sent,
            upload.language_code,
            config,
            client=client,
            media_type=(
                upload.media_type if upload.is_page_photo else "application/pdf"
            ),
            digital_text=digital_text,
            what=f'page {printed_page} of "{upload.book_name}"',
        )
        if use_cache:
            _write_cache(
                cache_file,
                upload=upload,
                printed_page=printed_page,
                pdf_page=pdf_page,
                page_sha256=page_sha,
                blocks=blocks,
                config=config,
            )
        return UploadedPage(
            upload=upload,
            printed_page=printed_page,
            pdf_page=pdf_page,
            passage=clean_blocks(blocks),
            from_cache=False,
            notes=notes,
        )
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def _read_cache(path: Path) -> dict[str, Any] | None:
    """A cached page, or ``None`` when there is nothing usable."""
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


def _write_cache(
    path: Path,
    *,
    upload: TextbookUpload,
    printed_page: int,
    pdf_page: int,
    page_sha256: str,
    blocks: list[Any],
    config: ScoringConfig,
) -> None:
    """Save a read page so it is never read twice."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "cache_version": CACHE_VERSION,
                "upload_id": upload.id,
                "book_name": upload.book_name,
                "printed_page": printed_page,
                "pdf_page": pdf_page,
                "page_sha256": page_sha256,
                "language_code": upload.language_code,
                "doc_ai_model": config.doc_ai_model,
                "parsed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "blocks": blocks_to_dicts(blocks),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


def forget_cached_pages(upload_id: int, cache_dir: Path | None = None) -> None:
    """Throw away everything cached for one upload, when the book is removed."""
    directory = Path(cache_dir or UPLOAD_CACHE_DIR) / f"upload-{upload_id}"
    shutil.rmtree(directory, ignore_errors=True)


# ---------------------------------------------------------------------------
# Is this page fit to be read to a class?  The checks that block a confirm.
# ---------------------------------------------------------------------------

#: Fewer words than this and there is nothing to read, let alone to score: a
#: words-per-minute figure off a handful of words says nothing, and a page that
#: came back this short is almost always the wrong page or a failed read rather
#: than a real page of a reader.
MIN_PASSAGE_WORDS = 15

#: Below this share of the passage's words in the class's own script, the page
#: is in the wrong language for this class.  Not 100%: a Hindi reader page
#: genuinely carries the odd English word and a numeral or two, and a page is
#: not the wrong language for having "NCERT" printed on it.
MIN_SCRIPT_SHARE = 0.60


def script_share(text: str, language_code: str) -> tuple[float, str | None, str | None]:
    """How much of this text is in the script the class's language is written in.

    Returns the share from 0 to 1, the script that was expected and the script
    that was actually found.  Words with no letters at all - a bare page number,
    a numeral - are left out of both halves, so they neither help nor hurt.
    """
    expected = LANGUAGE_TO_SCRIPT.get((language_code or "").strip())
    words = split_words(text)
    scripts = [script_of(word) for word in words]
    lettered = [s for s in scripts if s]
    if not lettered:
        return 0.0, expected, None
    found = max(set(lettered), key=lettered.count)
    if expected is None:
        # A language we have no script for is not something to block her on.
        return 1.0, None, found
    return lettered.count(expected) / len(lettered), expected, found


def check_passage(
    text: str,
    *,
    language_code: str,
    printed_page: int,
    book_name: str = "the book",
    subject: str = "",
    min_words: int = MIN_PASSAGE_WORDS,
) -> list[str]:
    """Refuse a page that must not become tonight's reading, or return notes.

    Raises :class:`PassageRefused` for the three things the teacher asked to be
    blocked on, each with a sentence saying plainly what is wrong:

    * the page came back **empty**;
    * the page came back **very short**, so there is nothing to read;
    * the page is **in the wrong script** for this class's language, which is
      what "the language does not match the subject" looks like once a page has
      been read - a Marathi class handed a page of the English reader.

    A page number that is not in the book is refused earlier still, by
    :meth:`paathshaam.store.TextbookUpload.pdf_page_for`, before the page is
    ever sent to be read.

    Returns a list of notes worth showing her about a page that is *not*
    refused, so a borderline page is flagged rather than silently accepted.
    """
    notes: list[str] = []
    stripped = (text or "").strip()
    if not stripped:
        raise PassageRefused(
            f"page {printed_page} of {book_name} came back with no text on it.",
            code="empty_page",
            hint=(
                "Check the page number. A page that is all picture, or a scan "
                "too faint to read, comes back empty - photograph that page "
                "and upload the photo instead."
            ),
        )

    words = split_words(stripped)
    if len(words) < min_words:
        raise PassageRefused(
            f"page {printed_page} of {book_name} came back with only "
            f"{len(words)} word{'' if len(words) == 1 else 's'} on it, which is "
            f"too little for a child to read and be scored on.",
            code="too_short",
            hint=(
                f"A reading page needs at least {min_words} words. Check the "
                f"page number - a contents page or a chapter title page reads "
                f"like this - or pick the facing page."
            ),
        )

    share, expected, found = script_share(stripped, language_code)
    if expected is not None and share < MIN_SCRIPT_SHARE:
        subject_said = f" for {subject}" if subject else ""
        raise PassageRefused(
            f"page {printed_page} of {book_name} is not in the language this "
            f"class reads{subject_said}: {int(share * 100)}% of its words are in "
            f"{expected}, and most of it is in {found or 'no script we know'}.",
            code="wrong_language",
            hint=(
                f"This class is set to {language_code}, which is written in "
                f"{expected}. Either you have picked a page out of a different "
                f"book, or this class's language needs changing on its own page."
            ),
        )
    if expected is not None and share < 0.85:
        notes.append(
            f"{int(share * 100)}% of this page is in {expected}; the rest is "
            f"in another script. Check the text before you confirm it."
        )
    return notes


__all__ = [
    "BookshelfError",
    "MIN_PASSAGE_WORDS",
    "MIN_SCRIPT_SHARE",
    "PassageRefused",
    "UPLOADS_DIR",
    "UploadedPage",
    "check_passage",
    "file_for",
    "forget_cached_pages",
    "media_type_for",
    "read_page",
    "save_uploaded_book",
    "script_share",
]

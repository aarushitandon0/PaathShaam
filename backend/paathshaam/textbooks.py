"""The textbook shelf: which PDF is Class 3 Hindi, and where page 32 is in it.

`/textbooks/textbooks.json` maps a class, subject and language to a PDF the
owner has dropped in that folder.  Nothing here touches the network, so all of
it is unit tested without an API key.

Two things this module exists to get right:

* **Naming.**  A teacher says "Class 3B, Hindi" or "कक्षा 3 हिंदी" or just
  "Rimjhim".  Lookup matches the book's name, its title and its aliases with
  case, spaces and punctuation ignored, and can also find a book from a class
  number and subject alone.
* **Page numbers.**  The teacher means the number *printed on the page*.  A
  chapter PDF downloaded from ncert.nic.in may start at printed page 28, so each
  book records `first_printed_page` and the conversion happens in one place.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence

from .config import REPO_ROOT

#: Where the owner drops textbook PDFs, and where textbooks.json lives.
DEFAULT_TEXTBOOKS_DIR = REPO_ROOT / "textbooks"

#: Name of the registry file inside that folder.
REGISTRY_FILENAME = "textbooks.json"


class TextbookError(RuntimeError):
    """Something is wrong with the textbook shelf, with advice on fixing it."""


class BookNotFound(TextbookError):
    """No book in textbooks.json matches what the teacher said."""


class PageOutOfRange(TextbookError):
    """The printed page the teacher asked for is not in this PDF."""


def _key(text: str) -> str:
    """Fold a book name down to something two spellings can be compared on.

    Lowercases, drops punctuation and spaces, normalises Unicode (so a
    pre-composed and a decomposed Devanagari vowel sign match) and turns
    Devanagari digits into ASCII ones, because a teacher may type either.
    """
    folded = unicodedata.normalize("NFC", text).strip().lower()
    out: list[str] = []
    for char in folded:
        if char.isdigit():
            # unicodedata.digit turns "३" into 3 as well as "3".
            out.append(str(unicodedata.digit(char)))
        elif char.isalnum():
            out.append(char)
    return "".join(out)


def _normalize_subject(subject: str) -> str:
    """Fold a subject name, with the common Indian-language spellings mapped.

    So "हिंदी", "hindi" and "Hindī" all come out as ``hindi``.
    """
    aliases = {
        "हिंदी": "hindi",
        "हिन्दी": "hindi",
        "मराठी": "marathi",
        "अंग्रेजी": "english",
        "इंग्रजी": "english",
        "गणित": "maths",
        "math": "maths",
        "mathematics": "maths",
        "ganit": "maths",
    }
    key = _key(subject)
    return aliases.get(unicodedata.normalize("NFC", subject.strip().lower()), key)


@dataclass(frozen=True)
class TextBook:
    """One textbook PDF on the shelf."""

    id: str
    name: str
    class_number: int
    subject: str
    language_code: str
    file: str
    book_title: str = ""
    #: The page number printed on the PDF's first page.  1 for a full-book scan.
    first_printed_page: int = 1
    aliases: tuple[str, ...] = ()
    #: The folder the PDF lives in, so ``path`` can be resolved.
    directory: Path = DEFAULT_TEXTBOOKS_DIR

    @property
    def path(self) -> Path:
        """Where the PDF is on disk."""
        return self.directory / self.file

    @property
    def match_keys(self) -> set[str]:
        """Every spelling this book answers to, folded by :func:`_key`."""
        spellings: list[str] = [self.id, self.name, *self.aliases]
        if self.book_title:
            spellings.append(self.book_title)
            spellings.append(f"class {self.class_number} {self.book_title}")
        spellings.append(f"class {self.class_number} {self.subject}")
        return {_key(s) for s in spellings if s}

    def pdf_page_for(self, printed_page: int, *, page_count: int | None = None) -> int:
        """Turn the page number printed on the paper into the PDF's own page number.

        Both are 1-based.  ``page_count``, when given, is checked so the owner
        gets "page 32 is past the end of this PDF" instead of a pypdf
        IndexError.
        """
        if printed_page < 1:
            raise PageOutOfRange(f"page {printed_page} is not a page number")
        pdf_page = printed_page - self.first_printed_page + 1
        if pdf_page < 1:
            raise PageOutOfRange(
                f"{self.name}: printed page {printed_page} is before this PDF, "
                f"whose first page is printed {self.first_printed_page}"
            )
        if page_count is not None and pdf_page > page_count:
            last_printed = page_count + self.first_printed_page - 1
            raise PageOutOfRange(
                f"{self.name}: printed page {printed_page} is past the end of "
                f"{self.file}, which runs to printed page {last_printed}"
            )
        return pdf_page

    def printed_page_for(self, pdf_page: int) -> int:
        """The inverse of :meth:`pdf_page_for`, for `--pdf-page`."""
        return pdf_page + self.first_printed_page - 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "class_number": self.class_number,
            "subject": self.subject,
            "book_title": self.book_title,
            "language_code": self.language_code,
            "file": self.file,
            "first_printed_page": self.first_printed_page,
        }


def _book_from_entry(entry: dict[str, Any], directory: Path, where: str) -> TextBook:
    """Build one :class:`TextBook` from a JSON entry, or say what is missing."""
    required = ("id", "name", "class_number", "subject", "language_code", "file")
    missing = [field for field in required if not entry.get(field)]
    if missing:
        raise TextbookError(
            f"{where}: a book is missing {', '.join(missing)} "
            f"(entry: {entry.get('id') or entry.get('name') or entry})"
        )
    try:
        class_number = int(entry["class_number"])
    except (TypeError, ValueError) as exc:
        raise TextbookError(
            f"{where}: class_number must be a whole number, got "
            f"{entry['class_number']!r}"
        ) from exc

    first_printed_page = entry.get("first_printed_page", 1)
    try:
        first_printed_page = int(first_printed_page)
    except (TypeError, ValueError) as exc:
        raise TextbookError(
            f"{where}: first_printed_page must be a whole number, got "
            f"{entry['first_printed_page']!r}"
        ) from exc
    if first_printed_page < 1:
        raise TextbookError(f"{where}: first_printed_page must be 1 or more")

    aliases = entry.get("aliases") or []
    if isinstance(aliases, str):
        aliases = [aliases]

    return TextBook(
        id=str(entry["id"]),
        name=str(entry["name"]),
        class_number=class_number,
        subject=str(entry["subject"]),
        language_code=str(entry["language_code"]),
        file=str(entry["file"]),
        book_title=str(entry.get("book_title") or ""),
        first_printed_page=first_printed_page,
        aliases=tuple(str(a) for a in aliases),
        directory=directory,
    )


def load_books(
    textbooks_dir: Path | str | None = None,
    *,
    registry: dict[str, Any] | None = None,
) -> list[TextBook]:
    """Read ``textbooks.json`` and return every book on the shelf.

    Pass ``registry`` to use an already-parsed mapping instead of reading the
    file, which is what the tests do.
    """
    directory = Path(textbooks_dir or DEFAULT_TEXTBOOKS_DIR)
    if registry is None:
        path = directory / REGISTRY_FILENAME
        if not path.exists():
            raise TextbookError(
                f"no textbook list at {path}. Create it as described in "
                f"textbooks/README.md, with one entry per PDF you dropped there."
            )
        try:
            registry = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise TextbookError(f"{path} is not valid JSON: {exc}") from exc
        where = str(path)
    else:
        where = "textbooks.json"

    entries = registry.get("books")
    if not isinstance(entries, list) or not entries:
        raise TextbookError(f'{where}: expected a non-empty "books" list')

    books = [_book_from_entry(entry, directory, where) for entry in entries]

    seen: dict[str, str] = {}
    for book in books:
        if book.id in seen:
            raise TextbookError(f'{where}: two books share the id "{book.id}"')
        seen[book.id] = book.name
    return books


def describe_shelf(books: Iterable[TextBook]) -> str:
    """One line per book, for an error message that actually helps."""
    return "\n".join(
        f'  --book "{b.name}"  ({b.subject}, class {b.class_number}, {b.file})'
        for b in books
    )


def find_book(
    books: Sequence[TextBook],
    *,
    name: str | None = None,
    class_number: int | None = None,
    subject: str | None = None,
) -> TextBook:
    """Find the one book the teacher means, or explain why we cannot.

    Tried in order:

    1. ``name`` against every spelling each book answers to.
    2. ``class_number`` and ``subject`` together.
    3. ``class_number`` alone, but only when that class has exactly one book.

    Raises :class:`BookNotFound` with the shelf listed, so the owner can see
    what to add to ``textbooks.json``.
    """
    if not books:
        raise BookNotFound("there are no books in textbooks.json")

    if name:
        wanted = _key(name)
        exact = [b for b in books if wanted in b.match_keys]
        if len(exact) == 1:
            return exact[0]
        if len(exact) > 1:
            raise BookNotFound(
                f'"{name}" matches more than one book:\n{describe_shelf(exact)}'
            )
        # A name like "Class 3B Hindi" carries the class and subject too, so
        # fall through to the class+subject route rather than giving up.
        partial = [b for b in books if wanted and wanted in _key(b.name)]
        if len(partial) == 1:
            return partial[0]

    if class_number is not None:
        in_class = [b for b in books if b.class_number == class_number]
        if not in_class:
            raise BookNotFound(
                f"no book for class {class_number} in textbooks.json. "
                f"The shelf has:\n{describe_shelf(books)}"
            )
        if subject:
            wanted_subject = _normalize_subject(subject)
            matching = [
                b for b in in_class if _normalize_subject(b.subject) == wanted_subject
            ]
            if len(matching) == 1:
                return matching[0]
            if not matching:
                raise BookNotFound(
                    f'no "{subject}" book for class {class_number}. '
                    f"Class {class_number} has:\n{describe_shelf(in_class)}"
                )
            raise BookNotFound(
                f'class {class_number} has more than one "{subject}" book:\n'
                f"{describe_shelf(matching)}"
            )
        if len(in_class) == 1:
            return in_class[0]
        raise BookNotFound(
            f"class {class_number} has more than one book, so the subject is "
            f"needed:\n{describe_shelf(in_class)}"
        )

    asked = name or "nothing"
    raise BookNotFound(
        f"could not tell which book {asked!r} means. The shelf has:\n"
        f"{describe_shelf(books)}"
    )

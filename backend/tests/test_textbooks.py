"""The textbook shelf: naming a book, and finding a printed page in a PDF.

No API key needed: none of this touches the network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from paathshaam.textbooks import (
    BookNotFound,
    PageOutOfRange,
    TextBook,
    TextbookError,
    find_book,
    load_books,
)

REGISTRY = {
    "books": [
        {
            "id": "class3-hindi",
            "name": "Class 3 Hindi",
            "class_number": 3,
            "subject": "Hindi",
            "book_title": "Rimjhim",
            "language_code": "hi-IN",
            "file": "class3-hindi-rimjhim.pdf",
            "first_printed_page": 1,
            "aliases": ["कक्षा 3 हिंदी", "rimjhim", "रिमझिम"],
        },
        {
            "id": "class3-marathi",
            "name": "Class 3 Marathi",
            "class_number": 3,
            "subject": "Marathi",
            "book_title": "Balbharati",
            "language_code": "mr-IN",
            "file": "class3-marathi.pdf",
        },
        {
            "id": "class4-hindi",
            "name": "Class 4 Hindi",
            "class_number": 4,
            "subject": "Hindi",
            "language_code": "hi-IN",
            "file": "class4-hindi.pdf",
            "first_printed_page": 28,
        },
    ]
}


@pytest.fixture
def books() -> list[TextBook]:
    return load_books(Path("/textbooks-not-read"), registry=REGISTRY)


# --------------------------------------------------------------------------
# Naming a book the way a teacher would
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "spoken",
    [
        "Class 3 Hindi",
        "class 3 hindi",
        "Class-3  Hindi",
        "CLASS 3 HINDI",
        "class3-hindi",
        "Rimjhim",
        "रिमझिम",
        "कक्षा 3 हिंदी",
    ],
)
def test_a_book_answers_to_every_spelling_on_its_shelf_card(books, spoken):
    assert find_book(books, name=spoken).id == "class3-hindi"


def test_devanagari_digits_count_as_digits(books):
    # A teacher's page may show "कक्षा ३ हिंदी" with Devanagari numerals.
    assert find_book(books, name="कक्षा ३ हिंदी").id == "class3-hindi"


def test_a_class_and_a_subject_find_the_book_without_a_name(books):
    assert find_book(books, class_number=3, subject="Hindi").id == "class3-hindi"
    assert find_book(books, class_number=3, subject="Marathi").id == "class3-marathi"


def test_the_subject_may_be_said_in_its_own_language(books):
    assert find_book(books, class_number=3, subject="हिंदी").id == "class3-hindi"
    assert find_book(books, class_number=3, subject="मराठी").id == "class3-marathi"


def test_a_class_with_one_book_needs_no_subject(books):
    assert find_book(books, class_number=4).id == "class4-hindi"


def test_a_class_with_two_books_asks_for_the_subject(books):
    with pytest.raises(BookNotFound) as caught:
        find_book(books, class_number=3)
    assert "subject is needed" in str(caught.value)
    # The error lists the shelf, so the owner can see what to say.
    assert "Class 3 Hindi" in str(caught.value)
    assert "Class 3 Marathi" in str(caught.value)


def test_an_unknown_book_lists_the_shelf(books):
    with pytest.raises(BookNotFound) as caught:
        find_book(books, name="Class 9 Sanskrit")
    assert "Class 3 Hindi" in str(caught.value)


def test_a_subject_the_class_does_not_have_says_so(books):
    with pytest.raises(BookNotFound) as caught:
        find_book(books, class_number=4, subject="Marathi")
    assert "Marathi" in str(caught.value)


def test_a_class_that_is_not_on_the_shelf_says_so(books):
    with pytest.raises(BookNotFound) as caught:
        find_book(books, class_number=7, subject="Hindi")
    assert "class 7" in str(caught.value)


# --------------------------------------------------------------------------
# Printed page -> PDF page
# --------------------------------------------------------------------------


def test_a_full_book_pdf_maps_a_page_to_itself(books):
    book = find_book(books, name="Class 3 Hindi")
    assert book.pdf_page_for(32) == 32
    assert book.pdf_page_for(1) == 1


def test_a_chapter_pdf_starting_at_printed_28_shifts_the_page(books):
    book = find_book(books, name="Class 4 Hindi")
    # Printed page 32 is the fifth sheet of a chapter PDF that starts at 28.
    assert book.pdf_page_for(32) == 5
    assert book.pdf_page_for(28) == 1
    assert book.printed_page_for(5) == 32


def test_a_page_before_the_pdf_starts_is_refused(books):
    book = find_book(books, name="Class 4 Hindi")
    with pytest.raises(PageOutOfRange) as caught:
        book.pdf_page_for(12)
    assert "before this PDF" in str(caught.value)


def test_a_page_past_the_end_names_the_last_printed_page(books):
    book = find_book(books, name="Class 4 Hindi")
    with pytest.raises(PageOutOfRange) as caught:
        book.pdf_page_for(60, page_count=10)
    # 10 pages from printed 28 means the book ends at printed 37.
    assert "printed page 37" in str(caught.value)


def test_page_zero_is_not_a_page(books):
    book = find_book(books, name="Class 3 Hindi")
    with pytest.raises(PageOutOfRange):
        book.pdf_page_for(0)


# --------------------------------------------------------------------------
# A broken textbooks.json says what to fix
# --------------------------------------------------------------------------


def test_a_missing_field_is_named(tmp_path):
    with pytest.raises(TextbookError) as caught:
        load_books(tmp_path, registry={"books": [{"id": "x", "name": "X"}]})
    assert "class_number" in str(caught.value)
    assert "language_code" in str(caught.value)


def test_two_books_with_the_same_id_are_refused(tmp_path):
    entry = REGISTRY["books"][0]
    with pytest.raises(TextbookError) as caught:
        load_books(tmp_path, registry={"books": [entry, dict(entry)]})
    assert "share the id" in str(caught.value)


def test_an_empty_shelf_is_refused(tmp_path):
    with pytest.raises(TextbookError):
        load_books(tmp_path, registry={"books": []})


def test_a_missing_registry_file_points_at_the_readme(tmp_path):
    with pytest.raises(TextbookError) as caught:
        load_books(tmp_path)
    assert "textbooks/README.md" in str(caught.value)


def test_the_registry_is_read_from_disk(tmp_path):
    (tmp_path / "textbooks.json").write_text(
        json.dumps(REGISTRY, ensure_ascii=False), encoding="utf-8"
    )
    loaded = load_books(tmp_path)
    assert [b.id for b in loaded] == [
        "class3-hindi",
        "class3-marathi",
        "class4-hindi",
    ]
    assert loaded[0].path == tmp_path / "class3-hindi-rimjhim.pdf"


def test_the_repositorys_own_textbooks_json_is_valid():
    """The file the owner actually ships must load and name real books."""
    books = load_books()
    assert books, "textbooks/textbooks.json should list at least one book"
    assert find_book(books, name="Class 3 Hindi").language_code == "hi-IN"

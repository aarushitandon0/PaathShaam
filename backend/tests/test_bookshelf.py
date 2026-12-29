"""The teacher's own textbook, and the four things that block a page.

Every check that stands between a PDF she uploaded and a class of children
reading a page aloud:

* the file has to be one Document AI can read at all;
* the page number has to be **in the book** - checked against the PDF's own
  length, before anything is uploaded, so a wrong page number never costs a
  page of Document AI;
* the page cannot come back **empty**;
* the page cannot come back far too **short** to read or to score;
* the page has to be in the **language this class reads**.

No key and no network: Document AI is a fake that returns the blocks the real
one would, and the PDFs are made here with pypdf.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import make_teacher
from pypdf import PdfWriter

from paathshaam.bookshelf import (
    MIN_PASSAGE_WORDS,
    BookshelfError,
    PassageRefused,
    check_passage,
    media_type_for,
    read_page,
    save_uploaded_book,
    script_share,
)
from paathshaam.config import ScoringConfig
from paathshaam.store import (
    PageNotInBook,
    add_class,
    connect,
    get_textbook_upload,
    list_textbook_uploads,
)

#: A real page of a Class 3 Hindi reader is about this long.
PASSAGE = (
    "हमारे गाँव में एक छोटा बाग है। बाग में आम के पेड़ हैं। "
    "सुबह सुबह चिड़िया गाती है। बच्चे वहाँ खेलने जाते हैं। "
    "शाम को सब मिलकर घर लौटते हैं।"
)


@pytest.fixture
def config() -> ScoringConfig:
    return ScoringConfig(doc_ai_poll_seconds=0.01, doc_ai_timeout_seconds=0.5)


@pytest.fixture
def db():
    connection = connect(":memory:")
    try:
        yield connection
    finally:
        connection.close()


@pytest.fixture
def teacher_id(db) -> int:
    return make_teacher(db)


@pytest.fixture
def class_id(db, teacher_id) -> int:
    return add_class(
        db,
        name="Class 3B",
        class_number=3,
        section="B",
        language_code="hi-IN",
        teacher_id=teacher_id,
    )


def make_pdf(path, pages: int = 40):
    """A blank PDF of ``pages`` pages, for the page-number arithmetic."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=420, height=595)
    with open(path, "wb") as handle:
        writer.write(handle)
    return path


class FakeDocAi:
    """Document AI Parse, returning whatever blocks the test asks for."""

    def __init__(self, text: str = PASSAGE, layout_tag: str = "paragraph"):
        self.text = text
        self.layout_tag = layout_tag
        self.parse_calls: list[dict] = []

    def parse(self, **kwargs):
        self.parse_calls.append(kwargs)
        return {"job_id": "job-1"}

    def get_status(self, job_id: str):
        return {"status": "completed"}

    def get_results(self, job_id: str):
        blocks = (
            []
            if not self.text
            else [
                {
                    "text": self.text,
                    "layout_tag": self.layout_tag,
                    "reading_order": 1,
                }
            ]
        )
        return {"documents": [{"pages": [{"page_num": 1, "blocks": blocks}]}]}


class FakeClient:
    def __init__(self, doc_ai: FakeDocAi):
        self.doc_ai = doc_ai


def upload_a_book(db, class_id, teacher_id, tmp_path, *, pages=40, first=1):
    pdf = make_pdf(tmp_path / "rimjhim.pdf", pages=pages)
    return save_uploaded_book(
        db,
        class_id=class_id,
        teacher_id=teacher_id,
        filename="rimjhim.pdf",
        source=pdf.read_bytes(),
        book_name="Class 3 Hindi",
        subject="Hindi",
        language_code="hi-IN",
        first_printed_page=first,
        uploads_dir=tmp_path / "uploads",
    )


# ---------------------------------------------------------------------------
# Putting a book on the shelf.
# ---------------------------------------------------------------------------


def test_a_pdf_goes_on_the_shelf_with_its_length_counted(
    db, class_id, teacher_id, tmp_path
):
    book = upload_a_book(db, class_id, teacher_id, tmp_path, pages=40)

    assert book.kind == "pdf"
    assert book.page_count == 40
    assert book.last_printed_page == 40
    assert [b.id for b in list_textbook_uploads(db, class_id)] == [book.id]


def test_a_photograph_of_one_page_goes_on_the_shelf_as_one_page(
    db, class_id, teacher_id, tmp_path
):
    """Parse takes JPEG and PNG, so a photo needs no converting at all."""
    book = save_uploaded_book(
        db,
        class_id=class_id,
        teacher_id=teacher_id,
        filename="page32.jpg",
        source=b"\xff\xd8\xff\xe0 not really a jpeg, but it is never decoded here",
        book_name="Page 32",
        language_code="hi-IN",
        uploads_dir=tmp_path / "uploads",
    )

    assert book.kind == "page_photo"
    assert book.is_page_photo
    assert book.media_type == "image/jpeg"
    assert book.page_count == 1


def test_a_file_document_ai_cannot_read_is_refused_before_anything_is_saved(
    db, class_id, teacher_id, tmp_path
):
    with pytest.raises(BookshelfError, match="not a kind of file"):
        save_uploaded_book(
            db,
            class_id=class_id,
            teacher_id=teacher_id,
            filename="notes.docx",
            source=b"anything",
            uploads_dir=tmp_path / "uploads",
        )

    assert list_textbook_uploads(db, class_id) == []


def test_a_pdf_that_will_not_open_is_refused_and_its_file_is_not_left_behind(
    db, class_id, teacher_id, tmp_path
):
    uploads = tmp_path / "uploads"

    with pytest.raises(BookshelfError, match="would not open as a PDF"):
        save_uploaded_book(
            db,
            class_id=class_id,
            teacher_id=teacher_id,
            filename="broken.pdf",
            source=b"this is not a PDF at all",
            uploads_dir=uploads,
        )

    assert list_textbook_uploads(db, class_id) == []
    assert list(uploads.rglob("*.pdf")) == []


def test_an_empty_upload_is_refused(db, class_id, teacher_id, tmp_path):
    with pytest.raises(BookshelfError, match="came through empty"):
        save_uploaded_book(
            db,
            class_id=class_id,
            teacher_id=teacher_id,
            filename="empty.pdf",
            source=b"",
            uploads_dir=tmp_path / "uploads",
        )


def test_an_uploaded_name_cannot_climb_out_of_the_uploads_folder(
    db, class_id, teacher_id, tmp_path
):
    """A file name is a string from a browser, so it is treated as one."""
    uploads = tmp_path / "uploads"
    book = save_uploaded_book(
        db,
        class_id=class_id,
        teacher_id=teacher_id,
        filename="../../../../etc/passwd.png",
        source=b"\x89PNG not really",
        uploads_dir=uploads,
    )

    assert uploads.resolve() in Path(book.stored_path).resolve().parents
    assert ".." not in book.stored_path


def test_what_the_page_shows_never_includes_where_the_file_is(
    db, class_id, teacher_id, tmp_path
):
    """The path on this server is nothing a browser has any business knowing."""
    book = upload_a_book(db, class_id, teacher_id, tmp_path)

    assert "stored_path" not in book.to_dict()
    assert book.stored_path not in str(book.to_dict())


@pytest.mark.parametrize(
    "filename,expected",
    [
        ("book.pdf", "application/pdf"),
        ("page.JPG", "image/jpeg"),
        ("page.jpeg", "image/jpeg"),
        ("page.png", "image/png"),
        ("scan.tiff", "image/tiff"),
    ],
)
def test_every_format_parse_accepts_is_accepted_here(filename, expected):
    assert media_type_for(filename) == expected


# ---------------------------------------------------------------------------
# The page number.
# ---------------------------------------------------------------------------


def test_the_page_she_asks_for_is_the_page_that_is_read(
    db, class_id, teacher_id, tmp_path, config
):
    book = upload_a_book(db, class_id, teacher_id, tmp_path, pages=40)
    doc_ai = FakeDocAi()

    read = read_page(
        db, book, 32, config, client=FakeClient(doc_ai), cache_dir=tmp_path / "cache"
    )

    assert read.printed_page == 32
    assert read.pdf_page == 32
    assert read.text.startswith("हमारे गाँव")
    assert doc_ai.parse_calls[0]["language"] == "hi-IN"


def test_a_chapter_pdf_that_starts_at_page_28_still_means_her_page_32(
    db, class_id, teacher_id, tmp_path, config
):
    """The teacher means the number printed on the paper, always."""
    book = upload_a_book(db, class_id, teacher_id, tmp_path, pages=12, first=28)

    read = read_page(
        db, book, 32, config, client=FakeClient(FakeDocAi()),
        cache_dir=tmp_path / "cache",
    )

    assert read.printed_page == 32
    assert read.pdf_page == 5  # 32 - 28 + 1


def test_a_page_number_past_the_end_of_the_pdf_is_refused(
    db, class_id, teacher_id, tmp_path, config
):
    """And refused *before* a page is uploaded, so it costs nothing."""
    book = upload_a_book(db, class_id, teacher_id, tmp_path, pages=40)
    doc_ai = FakeDocAi()

    with pytest.raises(PageNotInBook, match="page 99 is not in this PDF"):
        read_page(
            db, book, 99, config, client=FakeClient(doc_ai),
            cache_dir=tmp_path / "cache",
        )

    assert doc_ai.parse_calls == [], "a page that is not in the book was uploaded"


def test_the_refusal_says_which_pages_the_book_does_have(
    db, class_id, teacher_id, tmp_path
):
    book = upload_a_book(db, class_id, teacher_id, tmp_path, pages=12, first=28)

    with pytest.raises(PageNotInBook) as refused:
        book.pdf_page_for(99)

    assert "page 28 to page 39" in str(refused.value)


def test_a_page_before_the_start_of_a_chapter_pdf_is_refused(
    db, class_id, teacher_id, tmp_path
):
    book = upload_a_book(db, class_id, teacher_id, tmp_path, pages=12, first=28)

    with pytest.raises(PageNotInBook, match="before this PDF"):
        book.pdf_page_for(10)


def test_page_zero_is_not_a_page_number(db, class_id, teacher_id, tmp_path):
    book = upload_a_book(db, class_id, teacher_id, tmp_path)

    with pytest.raises(PageNotInBook, match="not a page number"):
        book.pdf_page_for(0)


def test_a_page_is_read_once_and_then_comes_out_of_the_cache(
    db, class_id, teacher_id, tmp_path, config
):
    """Document AI is billed per page, so the same page is never paid for twice."""
    book = upload_a_book(db, class_id, teacher_id, tmp_path)
    doc_ai = FakeDocAi()
    cache = tmp_path / "cache"

    first = read_page(db, book, 32, config, client=FakeClient(doc_ai), cache_dir=cache)
    second = read_page(db, book, 32, config, client=FakeClient(doc_ai), cache_dir=cache)

    assert len(doc_ai.parse_calls) == 1
    assert first.from_cache is False
    assert second.from_cache is True
    assert second.text == first.text
    assert any("not called again" in note for note in second.notes)


# ---------------------------------------------------------------------------
# Is this page fit to be read to a class?
# ---------------------------------------------------------------------------


def test_a_good_page_passes_with_nothing_to_say_about_it():
    assert check_passage(PASSAGE, language_code="hi-IN", printed_page=32) == []


def test_an_empty_page_is_blocked_and_says_so_plainly():
    with pytest.raises(PassageRefused) as refused:
        check_passage("", language_code="hi-IN", printed_page=32)

    assert refused.value.code == "empty_page"
    assert "no text on it" in str(refused.value)
    assert "page number" in refused.value.hint


def test_a_page_of_nothing_but_whitespace_counts_as_empty():
    with pytest.raises(PassageRefused) as refused:
        check_passage("   \n\t  ", language_code="hi-IN", printed_page=32)

    assert refused.value.code == "empty_page"


def test_a_page_with_only_a_few_words_on_it_is_blocked():
    """A contents page or a chapter title reads like this, and scores like noise."""
    with pytest.raises(PassageRefused) as refused:
        check_passage("पाठ चार", language_code="hi-IN", printed_page=32)

    assert refused.value.code == "too_short"
    assert "only 2 words" in str(refused.value)
    assert str(MIN_PASSAGE_WORDS) in refused.value.hint


def test_the_short_page_message_counts_one_word_as_one_word():
    with pytest.raises(PassageRefused, match="only 1 word on it"):
        check_passage("पाठ", language_code="hi-IN", printed_page=1)


def test_a_page_just_long_enough_is_allowed_through():
    """The line has to be somewhere, and a page on it is hers to judge."""
    assert check_passage(
        " ".join(["शब्द"] * MIN_PASSAGE_WORDS),
        language_code="hi-IN",
        printed_page=32,
    ) == []


def test_a_page_in_the_wrong_language_for_the_class_is_blocked():
    """A Hindi class handed a page out of the English reader."""
    english = (
        "The sun was high above the little village and the children were "
        "walking slowly along the narrow road towards the old school gate."
    )

    with pytest.raises(PassageRefused) as refused:
        check_passage(
            english, language_code="hi-IN", printed_page=32, subject="Hindi"
        )

    assert refused.value.code == "wrong_language"
    assert "Devanagari" in str(refused.value)
    assert "Hindi" in str(refused.value)


def test_an_english_class_is_not_blocked_on_an_english_page():
    english = (
        "The sun was high above the little village and the children were "
        "walking slowly along the narrow road towards the old school gate."
    )

    assert check_passage(english, language_code="en-IN", printed_page=32) == []


def test_a_hindi_page_with_a_word_or_two_of_english_is_not_blocked():
    """A real reader page says NCERT on it, and that is not a wrong language."""
    mixed = PASSAGE + " NCERT"

    assert check_passage(mixed, language_code="hi-IN", printed_page=32) == []


def test_a_mostly_right_page_with_a_lot_of_another_script_is_flagged_not_blocked():
    """Between "fine" and "wrong book" there is "look at this before you confirm"."""
    mixed = " ".join(["गाँव"] * 16 + ["village"] * 4)

    notes = check_passage(mixed, language_code="hi-IN", printed_page=32)

    assert notes and "Devanagari" in notes[0]


def test_a_language_with_no_script_of_its_own_is_never_blocked_on_script():
    """Better to let her judge an odd page than to block one we cannot judge."""
    assert check_passage(PASSAGE, language_code="xx-XX", printed_page=32) == []


def test_the_script_share_ignores_numbers_and_punctuation():
    """"32." is not a word in any script, so it neither helps nor hurts."""
    share, expected, found = script_share("गाँव 32. बाग", "hi-IN")

    assert share == 1.0
    assert expected == "Devanagari"
    assert found == "Devanagari"


def test_a_page_of_nothing_but_numbers_has_no_script_at_all():
    share, _expected, found = script_share("32 33 34", "hi-IN")

    assert share == 0.0
    assert found is None


# ---------------------------------------------------------------------------
# One teacher, one shelf.
# ---------------------------------------------------------------------------


def test_another_teacher_cannot_reach_a_book_on_this_shelf(
    db, class_id, teacher_id, tmp_path
):
    from paathshaam.store import NotYourClass

    book = upload_a_book(db, class_id, teacher_id, tmp_path)
    someone_else = make_teacher(db, email="rekha@example.school")

    assert get_textbook_upload(db, book.id, teacher_id).id == book.id
    with pytest.raises(NotYourClass):
        get_textbook_upload(db, book.id, someone_else)

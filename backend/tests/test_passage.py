"""Reading one page with Document AI, and never paying for it twice.

No API key: the Document AI client is a fake that answers the way the Parse
docs say the real one does
(https://docs.sarvam.ai/doc-ai/parse/response-format). The PDF is a real one,
built here with pypdf, so the page-slicing is tested for real.
"""

from __future__ import annotations

import io
import json

import pytest
from pypdf import PdfReader, PdfWriter

from paathshaam.config import ScoringConfig
from paathshaam.doc_ai import PdfError, page_count, parse_pdf_page, slice_one_page
from paathshaam.passage import cache_path_for, extract_passage, render
from paathshaam.sarvam_client import SarvamCallFailed
from paathshaam.textbooks import PageOutOfRange, TextBook

BLOCKS = [
    {
        "block_id": "p1-b1",
        "text": "बाग में",
        "layout_tag": "chapter-title",
        "reading_order": 1,
    },
    {
        "block_id": "p1-b2",
        "text": "आरव रोज़ बाग में जाता है।",
        "layout_tag": "paragraph",
        "reading_order": 2,
    },
    {
        "block_id": "p1-b3",
        "text": "32",
        "layout_tag": "page-number",
        "reading_order": 3,
    },
]


class FakeDocAi:
    """A Parse job: submit, poll, fetch results."""

    def __init__(self, *, statuses=("completed",), blocks=None, error=None):
        self.statuses = list(statuses)
        self.blocks = BLOCKS if blocks is None else blocks
        self.error = error
        self.parse_calls: list[dict] = []
        self.uploaded: list[bytes] = []
        self.status_calls = 0
        self.results_calls = 0

    def parse(self, **kwargs):
        self.parse_calls.append(kwargs)
        for item in kwargs.get("file") or []:
            self.uploaded.append(item[1].read())
        return {"job_id": "job_1", "status": "pending", "run_id": "run_1"}

    def get_status(self, job_id, **_):
        self.status_calls += 1
        if len(self.statuses) > 1:
            return {"status": self.statuses.pop(0)}
        return {"status": self.statuses[0]}

    def get_results(self, job_id, **_):
        self.results_calls += 1
        document: dict = {
            "filename": "page.pdf",
            "page_count": 1,
            "language": "hi-IN",
            "status": "completed",
            "pages": [{"page_num": 1, "status": "completed", "blocks": self.blocks}],
        }
        if self.error:
            document["error"] = self.error
        return {"job_id": job_id, "type": "digitise", "documents": [document]}


class FakeClient:
    def __init__(self, doc_ai: FakeDocAi):
        self.doc_ai = doc_ai


@pytest.fixture
def fast(tmp_path) -> ScoringConfig:
    """Thresholds with a Document AI poll short enough for a test."""
    return ScoringConfig(doc_ai_poll_seconds=0.01, doc_ai_timeout_seconds=0.05)


def make_pdf(path, pages: int = 40, *, width: float = 420, height: float = 595) -> None:
    """A real PDF of blank pages, so the slicing is not faked."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=width, height=height)
    with open(path, "wb") as handle:
        writer.write(handle)


@pytest.fixture
def book(tmp_path) -> TextBook:
    make_pdf(tmp_path / "class3-hindi.pdf")
    return TextBook(
        id="class3-hindi",
        name="Class 3 Hindi",
        class_number=3,
        subject="Hindi",
        language_code="hi-IN",
        file="class3-hindi.pdf",
        book_title="Rimjhim",
        directory=tmp_path,
    )


# --------------------------------------------------------------------------
# Cutting one page out of the book
# --------------------------------------------------------------------------


def test_only_the_one_page_is_ever_uploaded(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    parse_pdf_page(
        book.path, 32, "hi-IN", fast, client=FakeClient(doc_ai), work_dir=tmp_path
    )

    assert len(doc_ai.uploaded) == 1
    uploaded = PdfReader(io.BytesIO(doc_ai.uploaded[0]))
    assert len(uploaded.pages) == 1, "Parse is billed per page: send one page"


def test_the_job_is_submitted_the_way_the_docs_describe(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    parse_pdf_page(
        book.path, 32, "hi-IN", fast, client=FakeClient(doc_ai), work_dir=tmp_path
    )

    sent = doc_ai.parse_calls[0]
    # The field is "language", not "language_code", which Parse would ignore.
    assert sent["language"] == "hi-IN"
    assert "language_code" not in sent
    # Blocks with layout tags, not a Markdown ZIP.
    assert sent["output_format"] == "json"
    assert sent["content_type"] == "printed"
    assert sent["model"] == "sarvam-vision-v1"
    # The text layer is off unless asked for: Indic PDFs often decode to noise.
    assert "digital_text" not in sent


def test_the_text_layer_is_sent_only_when_asked_for(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    parse_pdf_page(
        book.path,
        32,
        "hi-IN",
        fast,
        client=FakeClient(doc_ai),
        work_dir=tmp_path,
        digital_text=True,
    )
    assert doc_ai.parse_calls[0]["digital_text"] is True


def test_slicing_a_page_that_is_not_there_says_how_many_there_are(tmp_path, book):
    with pytest.raises(PdfError) as caught:
        slice_one_page(book.path, 99, tmp_path / "out.pdf")
    assert "40 pages" in str(caught.value)


def test_a_missing_pdf_points_at_the_textbooks_folder(tmp_path):
    with pytest.raises(PdfError) as caught:
        page_count(tmp_path / "nothing.pdf")
    assert "textbooks/README.md" in str(caught.value)


# --------------------------------------------------------------------------
# Waiting for the job
# --------------------------------------------------------------------------


def test_the_job_is_polled_until_it_stops_moving(tmp_path, book, fast):
    doc_ai = FakeDocAi(statuses=["pending", "processing", "completed"])
    blocks = parse_pdf_page(
        book.path,
        32,
        "hi-IN",
        fast,
        client=FakeClient(doc_ai),
        work_dir=tmp_path,
        sleep=lambda _: None,
    )

    assert doc_ai.status_calls == 3
    assert doc_ai.results_calls == 1
    assert [b.layout_tag for b in blocks] == [
        "chapter-title",
        "paragraph",
        "page-number",
    ]


@pytest.mark.parametrize("status", ["failed", "rejected"])
def test_a_job_that_did_not_complete_is_reported(tmp_path, book, fast, status):
    doc_ai = FakeDocAi(statuses=[status])
    with pytest.raises(SarvamCallFailed) as caught:
        parse_pdf_page(
            book.path, 32, "hi-IN", fast, client=FakeClient(doc_ai), work_dir=tmp_path
        )
    assert status in str(caught.value)
    assert doc_ai.results_calls == 0


def test_a_job_that_never_finishes_gives_up_with_advice(tmp_path, book, fast):
    doc_ai = FakeDocAi(statuses=["processing"])
    with pytest.raises(SarvamCallFailed) as caught:
        parse_pdf_page(
            book.path,
            32,
            "hi-IN",
            fast,
            client=FakeClient(doc_ai),
            work_dir=tmp_path,
            sleep=lambda _: None,
        )
    assert "PAATHSHAAM_DOC_AI_TIMEOUT_SECONDS" in str(caught.value)


def test_a_partially_completed_job_is_still_used(tmp_path, book, fast):
    doc_ai = FakeDocAi(statuses=["partially_completed"])
    blocks = parse_pdf_page(
        book.path, 32, "hi-IN", fast, client=FakeClient(doc_ai), work_dir=tmp_path
    )
    assert blocks


def test_a_document_that_came_back_with_an_error_is_reported(tmp_path, book, fast):
    doc_ai = FakeDocAi(error="PAGE_TOO_LARGE")
    with pytest.raises(SarvamCallFailed) as caught:
        parse_pdf_page(
            book.path, 32, "hi-IN", fast, client=FakeClient(doc_ai), work_dir=tmp_path
        )
    assert "PAGE_TOO_LARGE" in str(caught.value)


def test_a_page_with_no_text_on_it_says_so(tmp_path, book, fast):
    doc_ai = FakeDocAi(blocks=[])
    with pytest.raises(SarvamCallFailed) as caught:
        parse_pdf_page(
            book.path, 32, "hi-IN", fast, client=FakeClient(doc_ai), work_dir=tmp_path
        )
    assert "no text on it" in str(caught.value)


# --------------------------------------------------------------------------
# The page cache
# --------------------------------------------------------------------------


def test_the_passage_is_the_story_without_the_page_furniture(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    result = extract_passage(book, 32, fast, client=FakeClient(doc_ai))

    assert result.passage.text == "आरव रोज़ बाग में जाता है।"
    assert result.passage.title == "बाग में"
    assert result.pdf_page == 32
    assert result.from_cache is False


def test_the_same_page_is_never_parsed_twice(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    client = FakeClient(doc_ai)

    first = extract_passage(book, 32, fast, client=client)
    second = extract_passage(book, 32, fast, client=client)

    assert len(doc_ai.parse_calls) == 1, "the second read should come from the cache"
    assert second.from_cache is True
    assert second.passage.text == first.passage.text
    assert cache_path_for(book, 32, tmp_path).exists()


def test_the_cache_holds_the_blocks_not_just_the_text(tmp_path, book, fast):
    extract_passage(book, 32, fast, client=FakeClient(FakeDocAi()))

    payload = json.loads(
        cache_path_for(book, 32, tmp_path).read_text(encoding="utf-8")
    )
    assert payload["book_id"] == "class3-hindi"
    assert payload["printed_page"] == 32
    assert payload["pdf_page"] == 32
    assert len(payload["page_sha256"]) == 64
    assert [b["layout_tag"] for b in payload["blocks"]] == [
        "chapter-title",
        "paragraph",
        "page-number",
    ]
    # Nothing in the cache may be a secret.
    assert "key" not in json.dumps(payload).lower()


def test_keep_titles_is_applied_to_a_cached_page_too(tmp_path, book, fast):
    client = FakeClient(FakeDocAi())
    extract_passage(book, 32, fast, client=client)

    again = extract_passage(book, 32, fast, client=client, keep_titles=True)
    assert again.from_cache is True
    assert again.passage.text.startswith("बाग में")


def test_refresh_parses_the_page_again(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    client = FakeClient(doc_ai)

    extract_passage(book, 32, fast, client=client)
    result = extract_passage(book, 32, fast, client=client, refresh=True)

    assert len(doc_ai.parse_calls) == 2
    assert result.from_cache is False


def test_no_cache_neither_reads_nor_writes_it(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    client = FakeClient(doc_ai)

    extract_passage(book, 32, fast, client=client, use_cache=False)
    extract_passage(book, 32, fast, client=client, use_cache=False)

    assert len(doc_ai.parse_calls) == 2
    assert not cache_path_for(book, 32, tmp_path).exists()


def test_replacing_the_pdf_invalidates_its_cached_pages(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    client = FakeClient(doc_ai)
    extract_passage(book, 32, fast, client=client)

    # The owner downloads a different edition over the old file: a different
    # page size is enough to make page 32 a different sheet of paper.
    make_pdf(book.path, pages=50, width=595, height=842)

    result = extract_passage(book, 32, fast, client=client)
    assert len(doc_ai.parse_calls) == 2, "a changed page must be read again"
    assert result.from_cache is False


def test_a_cached_page_still_reads_when_the_pdf_is_gone(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    extract_passage(book, 32, fast, client=FakeClient(doc_ai))

    book.path.unlink()

    result = extract_passage(book, 32, fast, client=FakeClient(FakeDocAi()))
    assert result.from_cache is True
    assert any("not in /textbooks" in note for note in result.passage.notes)


def test_no_pdf_and_no_cache_says_where_to_put_the_pdf(tmp_path, book, fast):
    book.path.unlink()
    with pytest.raises(PdfError) as caught:
        extract_passage(book, 32, fast, client=FakeClient(FakeDocAi()))
    assert "textbooks/README.md" in str(caught.value)


def test_a_page_past_the_end_of_the_book_never_reaches_document_ai(
    tmp_path, book, fast
):
    doc_ai = FakeDocAi()
    with pytest.raises(PageOutOfRange):
        extract_passage(book, 500, fast, client=FakeClient(doc_ai))
    assert doc_ai.parse_calls == []


def test_the_pdf_page_override_skips_the_printed_page_sum(tmp_path, book, fast):
    doc_ai = FakeDocAi()
    result = extract_passage(book, 32, fast, client=FakeClient(doc_ai), pdf_page=7)
    assert result.pdf_page == 7
    assert result.printed_page == 32


# --------------------------------------------------------------------------
# What the owner sees
# --------------------------------------------------------------------------


def test_the_printout_names_the_book_the_page_and_the_word_count(tmp_path, book, fast):
    result = extract_passage(book, 32, fast, client=FakeClient(FakeDocAi()))
    text = render(result, show_dropped=True)

    assert "Class 3 Hindi (Rimjhim)" in text
    assert "printed page 32" in text
    assert "PDF page 32" in text
    assert "6 words for the child to read." in text
    assert "[page number] (page-number) 32" in text


def test_the_result_is_json_safe(tmp_path, book, fast):
    result = extract_passage(book, 32, fast, client=FakeClient(FakeDocAi()))
    payload = json.loads(json.dumps(result.to_dict(), ensure_ascii=False))

    assert payload["book"]["id"] == "class3-hindi"
    assert payload["passage"]["word_count"] == 6
    assert payload["language_code"] == "hi-IN"

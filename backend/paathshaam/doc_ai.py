"""Reading one printed page out of a textbook PDF, with Sarvam Document AI.

Verified against the Document AI docs (read 26 Dec 2026):

* https://docs.sarvam.ai/doc-ai/parse/overview
* https://docs.sarvam.ai/doc-ai/parse/configuration
* https://docs.sarvam.ai/doc-ai/parse/response-format

What the docs say, and what this module therefore does:

* Parse is a **job**: ``POST /doc-ai/v1/job/parse`` (SDK ``client.doc_ai.parse``)
  returns a ``job_id``, then ``get_status`` is polled until the status is one of
  ``completed``, ``partially_completed``, ``failed`` or ``rejected``, and only
  then may the output be fetched.  Fetching earlier returns ``409``.
* A Parse job takes **at most 20 pages per request** and is billed per page, so
  Paathshaam cuts the single page the teacher asked for out of the PDF with
  pypdf and sends only that.  Parse has **no page-range parameter** - Classify
  does, Parse does not - so the cutting has to happen here.
* ``get_results`` returns the page's **blocks**: ``text``, ``layout_tag``,
  ``reading_order`` and bounding boxes.  That is what Paathshaam asks for,
  rather than the Markdown ZIP, because the layout tags are exactly what tells a
  page number and a picture caption apart from the reading text.
* The formats table lists **PDF, JPEG, PNG and TIFF** (plus ``.docx`` and ZIP),
  at up to 10 files and 20 pages a request and 100 MiB a file.  So a teacher's
  photograph of one textbook page can be posted exactly as it came off her
  phone, which is what :func:`parse_one_file` does; ``auto_orient`` defaults to
  true, so a page held sideways is turned upright before it is read.  Verified
  against https://docs.sarvam.ai/doc-ai/parse/overview (read 29 Dec 2026).
* The field is ``language``, not ``language_code``; Markdown is ``md``, not
  ``markdown``; ``model`` must be ``sarvam-vision-v1`` or left out.
* Document AI answers a bad key with **401**, not the 403 the speech APIs use.

The API key is never logged and never appears in an exception message.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .config import ScoringConfig
from .sarvam_client import SarvamCallFailed, build_client, describe_api_error

#: Job states that mean the job has stopped moving (Parse response format docs).
TERMINAL_STATES = frozenset(
    {"completed", "partially_completed", "failed", "rejected"}
)
#: Of those, the ones that carry usable output.
USABLE_STATES = frozenset({"completed", "partially_completed"})

#: Parse accepts at most 20 pages in one job.  Paathshaam sends exactly one.
MAX_PAGES_PER_JOB = 20


class PdfError(RuntimeError):
    """The textbook PDF could not be opened or cut."""


@dataclass(frozen=True)
class Block:
    """One region Parse found on the page.

    ``layout_tag`` is Parse's own label - ``paragraph``, ``page-number``,
    ``image-caption``, ``header`` and so on - and is what
    :mod:`paathshaam.passage_clean` uses to keep only the reading text.
    """

    text: str
    layout_tag: str
    reading_order: int
    page_num: int = 1
    block_id: str = ""
    #: Parse's own confidence for this block.  Only the per-page metadata files
    #: and the JSON output carry it, so it is often ``None``.
    confidence: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "layout_tag": self.layout_tag,
            "reading_order": self.reading_order,
            "page_num": self.page_num,
            "block_id": self.block_id,
            "confidence": self.confidence,
        }


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field off either an SDK model or a plain dict."""
    if isinstance(obj, dict):
        value = obj.get(name, default)
    else:
        value = getattr(obj, name, default)
    return default if value is None else value


def page_count(pdf_path: Path | str) -> int:
    """How many pages the PDF has."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    path = Path(pdf_path)
    if not path.exists():
        raise PdfError(
            f"no textbook PDF at {path}. Drop it in /textbooks and check the "
            f'"file" field in textbooks.json (see textbooks/README.md).'
        )
    try:
        return len(PdfReader(str(path)).pages)
    except PdfReadError as exc:
        raise PdfError(f"{path.name} could not be read as a PDF: {exc}") from exc


def slice_one_page(pdf_path: Path | str, pdf_page: int, out_path: Path | str) -> Path:
    """Write PDF page ``pdf_page`` (1-based) out as a one-page PDF.

    Parse is billed per page and capped at 20 pages a job, so only the page the
    teacher asked for is ever uploaded.
    """
    from pypdf import PdfReader, PdfWriter
    from pypdf.errors import PdfReadError

    source = Path(pdf_path)
    if not source.exists():
        raise PdfError(f"no textbook PDF at {source}")
    try:
        reader = PdfReader(str(source))
    except PdfReadError as exc:
        raise PdfError(f"{source.name} could not be read as a PDF: {exc}") from exc

    if not 1 <= pdf_page <= len(reader.pages):
        raise PdfError(
            f"{source.name} has {len(reader.pages)} pages, so there is no "
            f"PDF page {pdf_page}"
        )

    writer = PdfWriter()
    writer.add_page(reader.pages[pdf_page - 1])
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as handle:
        writer.write(handle)
    return out


def blocks_from_results(results: Any) -> list[Block]:
    """Pull the page's blocks out of a finished Parse job's JSON results.

    Shape per the Parse response format docs: ``documents[].pages[].blocks[]``.
    Blocks come back sorted by page then reading order, which is the order a
    person reads the page in.
    """
    out: list[Block] = []
    for document in _field(results, "documents", []) or []:
        error = _field(document, "error")
        if error:
            raise SarvamCallFailed(
                f"Document AI could not read the page: {error}"
            )
        for page in _field(document, "pages", []) or []:
            page_num = int(_field(page, "page_num", 1) or 1)
            for index, block in enumerate(_field(page, "blocks", []) or [], start=1):
                text = str(_field(block, "text", "") or "").strip()
                if not text:
                    continue
                confidence = _field(block, "confidence")
                out.append(
                    Block(
                        text=text,
                        layout_tag=str(_field(block, "layout_tag", "") or "").strip(),
                        reading_order=int(_field(block, "reading_order", index) or index),
                        page_num=page_num,
                        block_id=str(_field(block, "block_id", "") or ""),
                        confidence=(
                            None if confidence is None else float(confidence)
                        ),
                    )
                )
    out.sort(key=lambda b: (b.page_num, b.reading_order))
    return out


def parse_pdf_page(
    pdf_path: Path | str,
    pdf_page: int,
    language_code: str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    work_dir: Path | str | None = None,
    digital_text: bool = False,
    sleep: Any = time.sleep,
) -> list[Block]:
    """Cut one page out of the textbook and have Document AI read it.

    Returns the page's blocks in reading order.  Raises
    :class:`~paathshaam.sarvam_client.SarvamCallFailed` with a message that
    never contains the API key.
    """
    client = client or build_client(timeout_seconds=config.doc_ai_timeout_seconds)

    work = Path(work_dir) if work_dir else Path(pdf_path).parent / ".cache"
    page_pdf = slice_one_page(
        pdf_path, pdf_page, work / f"{Path(pdf_path).stem}-p{pdf_page:04d}.pdf"
    )

    return parse_one_file(
        page_pdf,
        language_code,
        config,
        client=client,
        media_type="application/pdf",
        digital_text=digital_text,
        sleep=sleep,
        what=f"PDF page {pdf_page}",
    )


def parse_one_file(
    path: Path | str,
    language_code: str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    media_type: str = "application/pdf",
    digital_text: bool = False,
    sleep: Any = time.sleep,
    what: str = "the page",
) -> list[Block]:
    """Have Document AI read one file that is already exactly one page.

    The file is posted as it is, so this is the route a **photograph** of a
    textbook page takes - the formats table accepts JPEG, PNG and TIFF beside
    PDF - as well as the single-page PDF :func:`parse_pdf_page` cuts.  Nothing
    here slices or converts: whatever is handed in is one page, and one page is
    what is billed.

    ``what`` only appears in the error message, so the owner is told which page
    came back empty.
    """
    client = client or build_client(timeout_seconds=config.doc_ai_timeout_seconds)
    page = Path(path)

    kwargs: dict[str, Any] = {
        "language": language_code,
        # Blocks with layout tags, not a Markdown ZIP: the tags are what tell a
        # page number from the reading text.
        "output_format": "json",
        "content_type": "printed",
        "model": config.doc_ai_model,
    }
    if digital_text:
        # Born-digital pages read from the PDF's own text layer.  Off by
        # default: many Indian-language textbook PDFs carry a legacy-font text
        # layer that decodes to nonsense, and OCR is the safer read.
        kwargs["digital_text"] = True

    try:
        with open(page, "rb") as handle:
            job = client.doc_ai.parse(
                file=[(page.name, handle, media_type)], **kwargs
            )
    except Exception as exc:  # noqa: BLE001 - every SDK error is reported the same way
        raise SarvamCallFailed(
            f"Document AI would not take the page: {describe_api_error(exc)}"
        ) from exc

    job_id = _field(job, "job_id")
    if not job_id:
        raise SarvamCallFailed("Document AI did not return a job id")

    status = wait_for_job(client, str(job_id), config, sleep=sleep)

    if status not in USABLE_STATES:
        raise SarvamCallFailed(
            f"Document AI job {job_id} finished as {status!r}. "
            f"See https://docs.sarvam.ai/doc-ai/resources/troubleshooting"
        )

    try:
        results = client.doc_ai.get_results(job_id=str(job_id))
    except Exception as exc:  # noqa: BLE001
        raise SarvamCallFailed(
            f"Document AI finished but its results could not be fetched: "
            f"{describe_api_error(exc)}"
        ) from exc

    blocks = blocks_from_results(results)
    if not blocks:
        raise SarvamCallFailed(
            f"Document AI read {what} but found no text on it. "
            f"Check that it is the right page, and that it is not a blank "
            f"or picture-only page."
        )
    return blocks


def wait_for_job(
    client: Any,
    job_id: str,
    config: ScoringConfig,
    *,
    sleep: Any = time.sleep,
) -> str:
    """Poll a Document AI job until it stops moving, and return its status.

    Shared by Parse (:func:`parse_pdf_page`) and Extract
    (:func:`paathshaam.register.read_register_photo`): both are jobs on the
    same ``/doc-ai/v1/job`` endpoints with the same four terminal states.
    """
    waited = 0.0
    while True:
        try:
            response = client.doc_ai.get_status(job_id=job_id)
        except Exception as exc:  # noqa: BLE001
            raise SarvamCallFailed(
                f"could not check Document AI job {job_id}: "
                f"{describe_api_error(exc)}"
            ) from exc

        status = str(_field(response, "status", "") or "").lower()
        if status in TERMINAL_STATES:
            return status

        if waited >= config.doc_ai_timeout_seconds:
            raise SarvamCallFailed(
                f"Document AI job {job_id} was still {status!r} after "
                f"{int(waited)}s. Raise PAATHSHAAM_DOC_AI_TIMEOUT_SECONDS, or "
                f"check the job in the Sarvam dashboard."
            )
        sleep(config.doc_ai_poll_seconds)
        waited += config.doc_ai_poll_seconds


def blocks_to_dicts(blocks: Iterable[Block]) -> list[dict[str, Any]]:
    """Blocks as plain JSON-safe values, for the page cache."""
    return [b.to_dict() for b in blocks]


def blocks_from_dicts(payload: Iterable[dict[str, Any]]) -> list[Block]:
    """Rebuild blocks the page cache wrote out."""
    return [
        Block(
            text=str(item.get("text", "")),
            layout_tag=str(item.get("layout_tag", "")),
            reading_order=int(item.get("reading_order", 0)),
            page_num=int(item.get("page_num", 1)),
            block_id=str(item.get("block_id", "")),
            confidence=item.get("confidence"),
        )
        for item in payload
    ]

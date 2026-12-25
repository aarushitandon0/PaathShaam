"""Keeping only the text a child is meant to read aloud.

Document AI gives back every region of the page with a layout tag - the page
number, the running header, the picture caption, the exercise questions and the
story itself, all in reading order.  The child reads the story.  Everything else
would be scored as words the child skipped, so it has to go.

Three kinds of block are dropped:

1. **Page furniture**, by its layout tag: ``header``, ``footer``, ``footnote``,
   ``page-number``, ``folio``.
2. **Anything that is not text to read**, also by its tag: ``image``,
   ``image-caption``, ``photograph``, ``chart``, ``diagram``, ``table``,
   ``table-caption``, ``formula``, ``sidebar``, ``advertisement``.
3. **The exercises.**  Parse tags a question as a ``paragraph`` or an
   ``ordered-list`` like any other text, so these are found by their heading
   instead: once a short block begins with "अभ्यास", "स्वाध्याय", "प्रश्न",
   "Exercise", "New words" or another marker, that block and everything after it
   on the page is dropped.

Nothing here touches the network, so all of it is unit tested without an API
key, and the teacher is shown exactly what was dropped and why.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

from .doc_ai import Block

# ---------------------------------------------------------------------------
# Layout tags, as Parse spells them
# https://docs.sarvam.ai/doc-ai/parse/response-format#section-types
# ---------------------------------------------------------------------------

#: Tags whose text a child reads aloud.
READING_TAGS = frozenset(
    {
        "paragraph",
        "quote",
        "ordered-list",
        "unordered-list",
        "list",
        "list-item",
        "text",
        "plain-text",
        "body",
        "body-text",
    }
)

#: Headings.  Kept out of the reading text by default and reported separately,
#: because a child who starts at the first line of the story would otherwise
#: have the title counted against them as skipped words.
TITLE_TAGS = frozenset(
    {"headline", "sub-headline", "chapter-title", "section-title", "title"}
)

#: Page furniture: what is printed on every page rather than on this one.
FURNITURE_TAGS = frozenset(
    {"header", "footer", "footnote", "page-number", "page-no", "folio"}
)

#: Regions that are not text a child reads.
NON_READING_TAGS = frozenset(
    {
        "image",
        "image-caption",
        "picture",
        "photograph",
        "photo",
        "figure",
        "figure-caption",
        "caption",
        "chart",
        "diagram",
        "table",
        "table-caption",
        "formula",
        "equation",
        "sidebar",
        "advertisement",
        "signature",
        "stamp",
    }
)

#: A heading that starts the exercises.  Matched against the start of a short
#: block's folded text, so "अभ्यास" as a heading is caught but the word inside a
#: sentence is not.
EXERCISE_MARKERS: tuple[str, ...] = (
    # Hindi
    "अभ्यास",
    "प्रश्न",
    "प्रश्नोत्तर",
    "सोचो",
    "बताओ",
    "सोचकर बताओ",
    "लिखो",
    "उत्तर दो",
    "उत्तर लिखो",
    "शब्दार्थ",
    "कठिन शब्द",
    "नए शब्द",
    "शब्द भंडार",
    "रिक्त स्थान",
    "सही मिलान",
    "मिलान करो",
    "अब तुम्हारी बारी",
    "अब करो",
    "करके देखो",
    "भाषा की बात",
    "खोजबीन",
    "सुनो और बोलो",
    "बोलो और लिखो",
    "पढ़ो और लिखो",
    "क्या हुआ क्यों हुआ",
    "आओ करके देखें",
    # Marathi
    "स्वाध्याय",
    "कृती",
    "कृती करा",
    "खालील",
    "उत्तरे लिहा",
    "जोड्या जुळवा",
    "रिकाम्या जागा",
    "वाचा आणि लिहा",
    "ऐका आणि बोला",
    "विचार करा",
    "तोंडी काम",
    "लेखी काम",
    "शब्दार्थ",
    # English
    "exercise",
    "exercises",
    "question",
    "questions",
    "answer the following",
    "answer these questions",
    "fill in the blanks",
    "match the following",
    "match the columns",
    "tick the correct",
    "true or false",
    "new words",
    "word meanings",
    "think and tell",
    "think and answer",
    "let us talk",
    "let us write",
    "let us do",
    "comprehension",
    "activity",
    "activities",
    "glossary",
)

#: How long a block can be and still be read as an exercise heading rather than
#: as a sentence that happens to start with one of those words.
EXERCISE_HEADING_MAX_CHARS = 80

#: A block that is only a number - in ASCII or Devanagari digits, or a short
#: Roman numeral from the front matter - is the page number, whatever Parse
#: tagged it as.  Roman numerals are capped at four letters so that a real word
#: made only of i, v, x, l, c, d and m is not mistaken for one.
_PAGE_NUMBER_RE = re.compile(
    r"^[\s.\-–—_|()\[\]]*"
    r"(?:[\d०-९]+|[ivxlcdm]{1,4}|[IVXLCDM]{1,4})"
    r"[\s.\-–—_|()\[\]]*$"
)

#: Words that mark a bracketed aside as a reference to a picture.
_FIGURE_WORDS = ("चित्र", "आकृती", "आकृति", "figure", "fig.", "fig ", "picture")

#: Markdown and HTML left over from a table or a heading in a block's text.
_MARKDOWN_HEADING_RE = re.compile(r"^#{1,6}\s*")
_MARKDOWN_BULLET_RE = re.compile(r"^\s*(?:[-*•▪]|\d+[.)])\s+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_BRACKETED_RE = re.compile(r"[(\[（][^)\]）]{0,60}[)\]）]")
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_tag(tag: str) -> str:
    """Fold a layout tag so ``Section Title`` and ``section_title`` agree."""
    return re.sub(r"[\s_]+", "-", (tag or "").strip().lower())


def fold(text: str) -> str:
    """Lowercase, strip punctuation to spaces and collapse runs of spaces.

    Used only for matching headings; the kept text keeps its own punctuation.
    """
    normalized = unicodedata.normalize("NFC", text).lower()
    out = []
    for char in normalized:
        if char.isalnum() or char.isspace():
            out.append(char)
        elif unicodedata.category(char).startswith("M"):
            # Devanagari matras and the virama: Mn (ि is Mc, ् is Mn).  Dropping
            # these would leave "चिड़िया" as "च ड य" and no marker would match.
            out.append(char)
        else:
            out.append(" ")
    return _WHITESPACE_RE.sub(" ", "".join(out)).strip()


def looks_like_page_number(text: str) -> bool:
    """Whether this block is just a page number."""
    stripped = text.strip()
    return bool(stripped) and bool(_PAGE_NUMBER_RE.fullmatch(stripped))


def starts_the_exercises(text: str, tag: str) -> bool:
    """Whether this block is the heading that starts the page's exercises.

    A heading-tagged block counts however long it is.  A paragraph counts only
    while it is short, so a sentence that happens to begin with "लिखो" inside the
    story is not mistaken for the "लिखो" exercise heading.
    """
    folded = fold(text)
    if not folded:
        return False
    if not any(folded.startswith(marker) for marker in EXERCISE_MARKERS):
        return False
    if normalize_tag(tag) in TITLE_TAGS:
        return True
    return len(text.strip()) <= EXERCISE_HEADING_MAX_CHARS


def is_figure_reference(text: str) -> bool:
    """Whether a short block is a bare reference to a picture."""
    folded = fold(text)
    if len(text.strip()) > 60:
        return False
    return any(word.strip() in folded for word in _FIGURE_WORDS)


def tidy_block_text(text: str) -> str:
    """Make one block's text read like the printed line it came from.

    Strips any HTML or Markdown Parse left in, drops bracketed picture
    references, and collapses the line breaks OCR puts at the edge of the page.
    """
    cleaned = unicodedata.normalize("NFC", text)
    cleaned = _HTML_TAG_RE.sub(" ", cleaned)
    cleaned = _MARKDOWN_HEADING_RE.sub("", cleaned.strip())
    cleaned = _MARKDOWN_BULLET_RE.sub("", cleaned)
    cleaned = cleaned.replace("|", " ")
    cleaned = cleaned.replace("­", "")  # soft hyphen
    # "(चित्र 1)" and "(see figure 2)" are the book talking to itself.
    cleaned = _BRACKETED_RE.sub(
        lambda m: "" if is_figure_reference(m.group(0)) else m.group(0), cleaned
    )
    return _WHITESPACE_RE.sub(" ", cleaned).strip()


def has_readable_words(text: str) -> bool:
    """Whether there is anything here a child could read aloud."""
    return any(char.isalpha() for char in text)


@dataclass
class DroppedBlock:
    """One block that was left out of the passage, and why."""

    text: str
    layout_tag: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text[:120],
            "layout_tag": self.layout_tag,
            "reason": self.reason,
        }


@dataclass
class CleanPassage:
    """The reading text of one printed page, and the record of what was cut."""

    text: str
    title: str | None = None
    kept: list[str] = field(default_factory=list)
    dropped: list[DroppedBlock] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def words(self) -> list[str]:
        """The passage as a word list, which is what the scorer aligns against."""
        return self.text.split()

    @property
    def word_count(self) -> int:
        return len(self.words)

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "title": self.title,
            "word_count": self.word_count,
            "paragraphs": self.kept,
            "dropped": [d.to_dict() for d in self.dropped],
            "notes": self.notes,
        }


def clean_blocks(
    blocks: Sequence[Block] | Iterable[Block],
    *,
    keep_titles: bool = False,
) -> CleanPassage:
    """Turn a parsed page's blocks into the text a child reads aloud.

    Blocks are taken in reading order.  ``keep_titles`` puts the page's heading
    into the passage instead of only reporting it, for a page where the teacher
    wants the child to read the title too.
    """
    ordered = sorted(blocks, key=lambda b: (b.page_num, b.reading_order))

    kept: list[str] = []
    dropped: list[DroppedBlock] = []
    notes: list[str] = []
    title: str | None = None
    unknown_tags: set[str] = set()
    in_exercises = False

    for block in ordered:
        tag = normalize_tag(block.layout_tag)
        text = tidy_block_text(block.text)

        def drop(reason: str) -> None:
            dropped.append(DroppedBlock(block.text.strip(), tag, reason))

        # Page furniture is checked before the exercises, so the page number at
        # the foot of the page is still reported as a page number even though
        # it comes after the exercise heading in reading order.
        if text and looks_like_page_number(text):
            drop("page number")
            continue

        if not text or not has_readable_words(text):
            drop("no words to read")
            continue

        if tag in FURNITURE_TAGS:
            drop("page furniture")
            continue

        if tag in NON_READING_TAGS:
            drop("not reading text")
            continue

        if in_exercises:
            drop("after the exercise heading")
            continue

        if starts_the_exercises(block.text, block.layout_tag):
            in_exercises = True
            drop("exercise heading")
            continue

        if tag in TITLE_TAGS:
            if title is None:
                title = text
            if keep_titles:
                kept.append(text)
            else:
                drop("heading")
            continue

        if tag and tag not in READING_TAGS:
            # An unfamiliar tag is kept rather than thrown away: better the
            # teacher sees a line she can delete than loses half the page.
            unknown_tags.add(tag)

        kept.append(text)

    if unknown_tags:
        notes.append(
            "Document AI used layout tags this version does not know ("
            + ", ".join(sorted(unknown_tags))
            + "); their text was kept as reading text."
        )
    if in_exercises:
        notes.append("The exercises at the end of the page were left out.")
    if not kept:
        notes.append(
            "Nothing on this page reads as text for a child: it may be a "
            "picture page, a contents page or an exercise page."
        )

    return CleanPassage(
        text="\n\n".join(kept),
        title=title,
        kept=kept,
        dropped=dropped,
        notes=notes,
    )

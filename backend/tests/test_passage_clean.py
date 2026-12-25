"""Keeping only the words a child is meant to read aloud.

The blocks here are shaped like the ones Document AI's Parse returns -
``text``, ``layout_tag``, ``reading_order`` - as documented at
https://docs.sarvam.ai/doc-ai/parse/response-format, so a change in what Parse
gives back shows up as a failing test. No API key is needed.
"""

from __future__ import annotations

import pytest

from paathshaam.doc_ai import Block, blocks_from_dicts, blocks_from_results
from paathshaam.passage_clean import (
    clean_blocks,
    fold,
    looks_like_page_number,
    normalize_tag,
    starts_the_exercises,
    tidy_block_text,
)


def block(text: str, tag: str, order: int, page: int = 1) -> Block:
    return Block(text=text, layout_tag=tag, reading_order=order, page_num=page)


#: One printed page of a Class 3 Hindi reader, as Parse would hand it over:
#: a running header, a chapter title, the story, a picture and its caption,
#: the exercises, and the page number at the foot.
PAGE_32 = [
    block("रिमझिम", "header", 1),
    block("बाग में", "chapter-title", 2),
    block(
        "आरव रोज़ शाम को बाग में जाता है। वहाँ बहुत सारे पेड़ हैं।",
        "paragraph",
        3,
    ),
    block("एक दिन उसने एक छोटी चिड़िया देखी।", "paragraph", 4),
    block("बाग में खेलते बच्चे", "image-caption", 5),
    block("चिड़िया का चित्र", "image", 6),
    block("अभ्यास", "section-title", 7),
    block("1. आरव कहाँ जाता है?", "ordered-list", 8),
    block("2. उसने क्या देखा?", "ordered-list", 9),
    block("शब्दार्थ : चिड़िया = पक्षी", "paragraph", 10),
    block("32", "page-number", 11),
]


# --------------------------------------------------------------------------
# A whole page
# --------------------------------------------------------------------------


def test_only_the_story_survives():
    cleaned = clean_blocks(PAGE_32)

    assert cleaned.text == (
        "आरव रोज़ शाम को बाग में जाता है। वहाँ बहुत सारे पेड़ हैं।"
        "\n\n"
        "एक दिन उसने एक छोटी चिड़िया देखी।"
    )
    assert cleaned.word_count == 20


def test_the_page_heading_is_reported_but_not_read():
    cleaned = clean_blocks(PAGE_32)
    assert cleaned.title == "बाग में"
    assert "बाग में\n" not in cleaned.text


def test_keep_titles_puts_the_heading_back_in():
    cleaned = clean_blocks(PAGE_32, keep_titles=True)
    assert cleaned.text.startswith("बाग में")


def test_everything_dropped_says_why():
    cleaned = clean_blocks(PAGE_32)
    reasons = {d.text: d.reason for d in cleaned.dropped}

    assert reasons["रिमझिम"] == "page furniture"
    assert reasons["बाग में खेलते बच्चे"] == "not reading text"
    assert reasons["चिड़िया का चित्र"] == "not reading text"
    assert reasons["अभ्यास"] == "exercise heading"
    assert reasons["1. आरव कहाँ जाता है?"] == "after the exercise heading"
    assert reasons["शब्दार्थ : चिड़िया = पक्षी"] == "after the exercise heading"
    assert reasons["32"] == "page number"


def test_the_teacher_is_told_the_exercises_were_left_out():
    cleaned = clean_blocks(PAGE_32)
    assert any("exercises" in note for note in cleaned.notes)


def test_blocks_are_read_in_reading_order_not_the_order_they_arrive():
    shuffled = [PAGE_32[3], PAGE_32[2], PAGE_32[0]]
    cleaned = clean_blocks(shuffled)
    assert cleaned.text.startswith("आरव रोज़")


def test_a_page_of_only_pictures_says_so():
    cleaned = clean_blocks(
        [block("एक हाथी", "image-caption", 1), block("18", "page-number", 2)]
    )
    assert cleaned.text == ""
    assert any("picture page" in note for note in cleaned.notes)


# --------------------------------------------------------------------------
# Page furniture and page numbers
# --------------------------------------------------------------------------


@pytest.mark.parametrize("tag", ["header", "footer", "footnote", "folio", "Page Number"])
def test_page_furniture_goes_whatever_it_says(tag):
    cleaned = clean_blocks(
        [block("कुछ भी", tag, 1), block("यह पढ़ने का वाक्य है।", "paragraph", 2)]
    )
    assert cleaned.text == "यह पढ़ने का वाक्य है।"


@pytest.mark.parametrize("text", ["32", "३२", "- 32 -", "(32)", "xii", "IV", "12."])
def test_a_bare_number_is_a_page_number(text):
    assert looks_like_page_number(text)


@pytest.mark.parametrize("text", ["32 पेड़", "civil", "चिड़िया", "Rimjhim 32"])
def test_a_word_is_not_a_page_number(text):
    assert not looks_like_page_number(text)


def test_a_page_number_tagged_as_a_paragraph_still_goes():
    cleaned = clean_blocks(
        [block("यह वाक्य है।", "paragraph", 1), block("32", "paragraph", 2)]
    )
    assert cleaned.text == "यह वाक्य है।"


# --------------------------------------------------------------------------
# Exercises
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "heading",
    [
        "अभ्यास",
        "प्रश्न",
        "प्रश्न 1.",
        "सोचो और बताओ",
        "शब्दार्थ",
        "नए शब्द",
        "स्वाध्याय",
        "कृती करा",
        "उत्तरे लिहा",
        "Exercise",
        "EXERCISES",
        "Questions",
        "Answer the following questions",
        "New words",
        "Let us talk",
    ],
)
def test_an_exercise_heading_ends_the_passage(heading):
    cleaned = clean_blocks(
        [
            block("यह कहानी का वाक्य है।", "paragraph", 1),
            block(heading, "paragraph", 2),
            block("यह प्रश्न है?", "paragraph", 3),
        ]
    )
    assert cleaned.text == "यह कहानी का वाक्य है।"


def test_a_sentence_that_merely_starts_with_an_exercise_word_is_kept():
    """"लिखो" heads an exercise; a long sentence that opens with it does not."""
    sentence = (
        "लिखो शब्द सुनकर आरव ने अपनी कॉपी निकाली और खिड़की के पास बैठकर "
        "धीरे-धीरे लिखना शुरू किया।"
    )
    cleaned = clean_blocks([block(sentence, "paragraph", 1)])
    assert cleaned.text == sentence


def test_an_exercise_word_as_a_heading_ends_the_passage_however_long():
    heading = (
        "प्रश्न : नीचे दिए गए वाक्यों को पढ़कर सही उत्तर अपनी कॉपी में लिखिए "
        "और अपने साथी को दिखाइए।"
    )
    cleaned = clean_blocks(
        [block("कहानी।", "paragraph", 1), block(heading, "section-title", 2)]
    )
    assert cleaned.text == "कहानी।"


def test_an_exercise_word_inside_a_sentence_is_not_a_heading():
    assert not starts_the_exercises("आरव ने अभ्यास किया और सो गया।", "paragraph")
    assert starts_the_exercises("अभ्यास", "paragraph")


# --------------------------------------------------------------------------
# Tidying one block's text
# --------------------------------------------------------------------------


def test_a_table_left_as_html_is_stripped_of_its_tags():
    assert tidy_block_text("<table><tr><td>एक</td></tr></table>") == "एक"


def test_markdown_a_parse_left_behind_is_removed():
    assert tidy_block_text("## बाग में") == "बाग में"
    assert tidy_block_text("- आरव आया") == "आरव आया"
    assert tidy_block_text("1. आरव आया") == "आरव आया"


def test_a_bracketed_picture_reference_is_dropped_but_other_brackets_stay():
    assert tidy_block_text("आरव आया (चित्र 1) और बैठ गया") == "आरव आया और बैठ गया"
    assert tidy_block_text("आरव (जो छोटा है) आया") == "आरव (जो छोटा है) आया"


def test_line_breaks_inside_a_block_become_single_spaces():
    assert tidy_block_text("आरव\nबाग­में") == "आरव बागमें"


def test_folding_keeps_devanagari_vowel_signs():
    # "चिड़िया" must not lose its matras, or no marker would ever match.
    assert fold("चिड़िया, पक्षी!") == "चिड़िया पक्षी"
    assert fold("Answer THE following:") == "answer the following"


@pytest.mark.parametrize(
    "raw,expected",
    [("Section Title", "section-title"), ("page_number", "page-number"), ("", "")],
)
def test_layout_tags_fold_to_one_spelling(raw, expected):
    assert normalize_tag(raw) == expected


def test_an_unfamiliar_layout_tag_is_kept_and_reported():
    cleaned = clean_blocks([block("यह नया खंड है।", "marginalia", 1)])
    assert cleaned.text == "यह नया खंड है।"
    assert any("marginalia" in note for note in cleaned.notes)


# --------------------------------------------------------------------------
# Reading Parse's own JSON shape
# --------------------------------------------------------------------------


PARSE_RESULTS = {
    "job_id": "job_123",
    "type": "digitise",
    "status": "completed",
    "documents": [
        {
            "filename": "class3-hindi-p0032.pdf",
            "page_count": 1,
            "language": "hi-IN",
            "status": "completed",
            "pages": [
                {
                    "page_num": 1,
                    "status": "completed",
                    "image_width": 1240,
                    "image_height": 1754,
                    "blocks": [
                        {
                            "block_id": "p1-b2",
                            "text": "आरव बाग में गया।",
                            "layout_tag": "paragraph",
                            "reading_order": 2,
                            "coordinates": {"x1": 80, "y1": 74, "x2": 505, "y2": 134},
                            "bbox_norm": [0.048, 0.059, 0.302, 0.107],
                        },
                        {
                            "block_id": "p1-b1",
                            "text": "बाग में",
                            "layout_tag": "chapter-title",
                            "reading_order": 1,
                            "confidence": 0.98,
                        },
                        {"block_id": "p1-b3", "text": "   ", "layout_tag": "paragraph",
                         "reading_order": 3},
                    ],
                }
            ],
        }
    ],
}


def test_blocks_come_back_in_reading_order_with_their_tags():
    blocks = blocks_from_results(PARSE_RESULTS)

    assert [b.reading_order for b in blocks] == [1, 2]
    assert blocks[0].layout_tag == "chapter-title"
    assert blocks[0].confidence == pytest.approx(0.98)
    assert blocks[1].text == "आरव बाग में गया।"
    # The empty block is dropped before it can become a passage paragraph.
    assert all(b.text.strip() for b in blocks)


def test_a_page_of_parse_results_cleans_down_to_the_story():
    cleaned = clean_blocks(blocks_from_results(PARSE_RESULTS))
    assert cleaned.text == "आरव बाग में गया।"
    assert cleaned.title == "बाग में"


def test_blocks_survive_a_round_trip_through_the_cache():
    blocks = blocks_from_results(PARSE_RESULTS)
    again = blocks_from_dicts([b.to_dict() for b in blocks])
    assert again == blocks

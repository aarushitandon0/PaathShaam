"""Draw the sample class register page in ``samples/class_register_sample.png``.

    python samples/make_register.py

Every name and every number in it is **made up**.  The numbers follow India's
usual placeholder pattern (98765 43210 and the nine after it) so that nobody
reading this file mistakes one for a real family's number, and nothing in
Paathshaam ever dials a number that came off a photo: a child added from the
register starts with no consent, and only a parent's own yes on a consent call
changes that.

The page is drawn with two faults on purpose, because they are what the
teacher's check screen exists for:

* **Row 3** carries a nine-digit number, which ``register.normalise_phone``
  marks as "the number has 9 digits, not 10".
* **Row 6**'s name is drawn faintly, as a pencil entry on a photocopied page
  comes out, so Extract has something to be unsure about.

Names are in Latin letters rather than Devanagari because Pillow here is built
without Raqm, so it cannot shape Devanagari matras and would draw them in the
wrong places - a misleading test page.  Many Maharashtra ZP registers are in
fact kept in English, so this is a real register layout; the Devanagari case is
the one to try against the live Extract API with a key, and
``register.INSTRUCTIONS`` tells Extract to keep whichever script it finds.
"""

from __future__ import annotations

import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent / "class_register_sample.png"

#: Made-up rows: roll, child, parent, number as it is written on the page.
ROWS: list[tuple[int, str, str, str]] = [
    (1, "Aarav Patil", "Sunil Patil", "98765 43210"),
    (2, "Diya Shinde", "Rekha Shinde", "98765 43211"),
    # Nine digits: the row the check screen has to catch.
    (3, "Kabir Jadhav", "Anil Jadhav", "98765 4321"),
    (4, "Meera Kamble", "Vaishali Kamble", "98765 43213"),
    (5, "Rohan Gaikwad", "Prakash Gaikwad", "98765 43214"),
    # Drawn faintly: the row Extract should come back unsure about.
    (6, "Sanya More", "Nilima More", "98765 43215"),
    (7, "Ishaan Pawar", "Deepak Pawar", "98765 43216"),
    (8, "Tanvi Bhosale", "Manisha Bhosale", "98765 43217"),
]

#: Which row is written faintly, 1-based as the register numbers it.
FAINT_ROLL = 6

WIDTH, HEIGHT = 1400, 1000
MARGIN = 70
HEADER_HEIGHT = 150
ROW_HEIGHT = 86
COLUMNS = (0.09, 0.36, 0.72, 1.0)  # roll | child | parent | phone, as widths


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """A font that is on the machine, falling back to Pillow's own."""
    for name in (
        "segoeuib.ttf" if bold else "segoeui.ttf",
        "arialbd.ttf" if bold else "arial.ttf",
        "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf",
    ):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def draw_register() -> Image.Image:
    """The register page, before it is made to look like a photograph."""
    image = Image.new("RGB", (WIDTH, HEIGHT), (250, 247, 238))
    draw = ImageDraw.Draw(image)

    title = _font(40, bold=True)
    subtitle = _font(26)
    head = _font(26, bold=True)
    body = _font(30)
    ink = (28, 32, 44)
    rule = (120, 130, 150)

    draw.text((MARGIN, 44), "Zilla Parishad School, Wadgaon", font=title, fill=ink)
    draw.text(
        (MARGIN, 96),
        "Class 3 B   ·   Attendance register 2026-27   ·   Class teacher: Sunita S.",
        font=subtitle,
        fill=(70, 78, 96),
    )

    table_top = HEADER_HEIGHT + 20
    table_left, table_right = MARGIN, WIDTH - MARGIN
    table_width = table_right - table_left
    edges = [table_left] + [table_left + int(table_width * c) for c in COLUMNS]

    # Column headings.
    headings = ("Roll No.", "Name of pupil", "Father / Mother", "Mobile number")
    for index, text in enumerate(headings):
        draw.text((edges[index] + 16, table_top + 18), text, font=head, fill=ink)
    draw.line(
        [(table_left, table_top + 60), (table_right, table_top + 60)],
        fill=ink,
        width=3,
    )

    # Ruled rows.
    first_row_top = table_top + 60
    for position, (roll, child, parent, phone) in enumerate(ROWS):
        top = first_row_top + position * ROW_HEIGHT
        draw.line([(table_left, top), (table_right, top)], fill=rule, width=1)
        faint = roll == FAINT_ROLL
        colour = (150, 155, 168) if faint else (34, 38, 52)
        baseline = top + 24
        for index, text in enumerate((str(roll), child, parent, phone)):
            draw.text((edges[index] + 16, baseline), text, font=body, fill=colour)

    bottom = first_row_top + len(ROWS) * ROW_HEIGHT
    draw.line([(table_left, bottom), (table_right, bottom)], fill=ink, width=3)
    for edge in edges:
        draw.line([(edge, table_top), (edge, bottom)], fill=rule, width=2)

    draw.text(
        (MARGIN, bottom + 28),
        "Names and numbers on this page are invented for testing. Do not dial them.",
        font=_font(22),
        fill=(150, 90, 90),
    )
    return image


def photograph(image: Image.Image, seed: int = 7) -> Image.Image:
    """Make it look like a phone photo: a little skew, shadow and softness.

    Extract's ``auto_orient`` straightens a page for itself, so the point of the
    skew is not to test the rotation - it is so the sample is not a clean
    render that flatters the OCR.
    """
    random.seed(seed)
    tilted = image.rotate(-1.6, expand=True, fillcolor=(236, 233, 226), resample=Image.BICUBIC)

    # An uneven light across the page, as a hand-held photo always has.
    shade = Image.linear_gradient("L").resize(tilted.size).rotate(
        20, resample=Image.BILINEAR
    )
    tilted = Image.composite(
        tilted,
        Image.blend(tilted, Image.new("RGB", tilted.size, (190, 188, 180)), 0.35),
        shade.point(lambda v: 255 - v // 2),
    )
    return tilted.filter(ImageFilter.GaussianBlur(radius=0.6))


def main() -> None:
    photograph(draw_register()).save(OUT, "PNG", optimize=True)
    size_kb = OUT.stat().st_size / 1024
    print(f"wrote {OUT} ({size_kb:.0f} KB)")
    print(f"  {len(ROWS)} invented rows; row 3 has a 9-digit number, row "
          f"{FAINT_ROLL} is written faintly")


if __name__ == "__main__":
    main()

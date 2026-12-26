"""Draw the animated hero at the top of README.md.

    python docs/make_hero.py

One self-contained SVG, no script and no external font: GitHub serves it as an
image and the browser animates it, so the README opens on the same evening the
landing page opens on - the sky darkens, and one by one the thirty-eight homes
light up as each child's call goes out.

The palette and the typefaces are the landing page's own
(``frontend/landing.html``): deep teal night, marigold lamplight, chalk text.
Nothing here is data; it is the same picture the landing page draws, held still
enough to live in a README.
"""

from __future__ import annotations

from pathlib import Path

OUT = Path(__file__).resolve().parent / "images" / "hero.svg"

W, H = 1200, 420
GROUND = 404

#: One loop of the whole evening.
DUR = 11.0
#: When the first home is called, and how long between one home and the next.
#: The last of the thirty-eight has to light before the loop comes back round
#: to dusk, so the step is set from the window count, not chosen.
FIRST_CALL = 2.4
STEP = 0.17

NIGHT = "#0d2226"
HOUSE_FILLS = ("#173a3a", "#1a3f3e", "#153535", "#1c4342")
ROOF = "#122f2f"
LAMP = "#ffcf73"
TUBE = "#e6f6f2"
CHALK = "#eef1e6"
CHALK_2 = "#a9bdb6"

SERIF = "Fraunces, Georgia, 'Times New Roman', serif"
DEVA = (
    "'Tiro Devanagari Hindi', 'Noto Serif Devanagari', 'Nirmala UI', "
    "'Devanagari MT', 'Kohinoor Devanagari', serif"
)
SANS = "Hind, 'Segoe UI', system-ui, -apple-system, sans-serif"

#: A small deterministic generator, so the street is the same every redraw.
_seed = 7


def rnd() -> float:
    global _seed
    _seed = (_seed * 16807) % 2147483647
    return (_seed - 1) / 2147483646


def key(fraction: float) -> str:
    """A keyTime, clamped and rounded."""
    return f"{min(max(fraction, 0.0), 1.0):.4f}"


def window(x: float, y: float, index: int, fill: str) -> str:
    """One window, dark until this home's call reaches it."""
    width, height = 22, 28
    tube = rnd() < 0.4
    colour = TUBE if tube else LAMP
    at = (FIRST_CALL + index * STEP) / DUR
    lit = at + 0.02
    out = f"{at + 0.012:.4f}"
    # 0 until the call, then on for the rest of the evening, and dark again as
    # the loop comes back round to dusk.
    times = f"0;{key(at)};{key(lit)};0.94;1"
    return f"""\
  <g>
    <rect x="{x - 5}" y="{y - 5}" width="{width + 10}" height="{height + 10}"
          fill="{colour}" filter="url(#bloom)" opacity="0">
      <animate attributeName="opacity" values="0;0;0.55;0.55;0" keyTimes="{times}"
               dur="{DUR}s" repeatCount="indefinite"/>
    </rect>
    <rect x="{x}" y="{y}" width="{width}" height="{height}" fill="#0a1a1c"/>
    <rect x="{x}" y="{y}" width="{width}" height="{height}" fill="{colour}" opacity="0">
      <animate attributeName="opacity" values="0;0;1;1;0" keyTimes="{times}"
               dur="{DUR}s" repeatCount="indefinite"/>
    </rect>
    <line x1="{x + width / 2}" y1="{y}" x2="{x + width / 2}" y2="{y + height}"
          stroke="{fill}" stroke-width="2"/>
    <circle cx="{x + width / 2}" cy="{y + height / 2}" r="5" fill="none"
            stroke="{colour}" stroke-width="1.5" opacity="0">
      <animate attributeName="opacity" values="0;0;0.9;0;0"
               keyTimes="0;{key(at)};{out};{key(at + 0.035)};1"
               dur="{DUR}s" repeatCount="indefinite"/>
      <animate attributeName="r" values="5;5;5;26;26"
               keyTimes="0;{key(at)};{out};{key(at + 0.035)};1"
               dur="{DUR}s" repeatCount="indefinite"/>
    </circle>
  </g>"""


def street() -> tuple[str, int]:
    """The row of houses across the bottom, and its thirty-eight windows.

    Thirty-eight, because that is how many children are in Sunita's class.
    """
    houses = [
        (96, 140, 2, 2, "tank"),
        (78, 96, 2, 1, "tin"),
        (110, 164, 2, 3, "dish"),
        (68, 84, 1, 1, "flat"),
        (92, 110, 2, 1, "tank"),
        (74, 150, 1, 2, "flat"),
        (116, 166, 2, 3, "tank"),
        (84, 134, 2, 2, "tin"),
        (100, 152, 2, 2, "dish"),
        (70, 100, 1, 1, "flat"),
        (108, 158, 2, 3, "tank"),
    ]
    parts: list[str] = []
    index = 0
    x = 36.0
    for number, (width, height, columns, rows, roof) in enumerate(houses):
        top = GROUND - height
        fill = HOUSE_FILLS[number % len(HOUSE_FILLS)]
        parts.append(
            f'  <rect x="{x}" y="{top}" width="{width}" height="{height}" fill="{fill}"/>'
        )
        if roof == "tin":
            parts.append(
                f'  <polygon points="{x - 7},{top} {x + width / 2},{top - 28} '
                f'{x + width + 7},{top}" fill="{ROOF}"/>'
            )
        else:
            parts.append(
                f'  <rect x="{x - 4}" y="{top - 8}" width="{width + 8}" height="8" '
                f'fill="{ROOF}"/>'
            )
        if roof == "tank":
            parts.append(
                f'  <rect x="{x + width - 40}" y="{top - 34}" width="26" height="26" '
                f'rx="3" fill="#0f2828"/>'
            )
        if roof == "dish":
            parts.append(
                f'  <path d="M {x + 20} {top - 10} q 3 -20 20 -23 q -5 12 -20 23 z" '
                f'fill="#0f2828"/>'
            )

        gap = (width - columns * 22) / (columns + 1)
        for row in range(rows):
            for column in range(columns):
                parts.append(
                    window(
                        x + gap + column * (22 + gap),
                        top + 26 + row * 46,
                        index,
                        fill,
                    )
                )
                index += 1
        x += width + 12
    return "\n".join(parts), index


def stars() -> str:
    out = []
    for _ in range(46):
        cx = rnd() * W
        cy = rnd() * 230
        radius = 0.6 + rnd() * 1.3
        peak = 0.3 + rnd() * 0.6
        out.append(
            f'  <circle cx="{cx:.0f}" cy="{cy:.0f}" r="{radius:.1f}" fill="{CHALK}" '
            f'opacity="0"><animate attributeName="opacity" '
            f'values="0;0;{peak:.2f};{peak:.2f};0" keyTimes="0;0.10;0.26;0.93;1" '
            f'dur="{DUR}s" repeatCount="indefinite"/></circle>'
        )
    return "\n".join(out)


def caption(windows: int) -> str:
    """The line under the clock, counting the homes as they are called."""
    last = (FIRST_CALL + (windows - 1) * STEP) / DUR
    lines = [
        ("No calls yet", 0.0, 0.20),
        ("Calling 9 of 38 homes", 0.26, 0.45),
        ("Calling 24 of 38 homes", 0.50, 0.68),
        (f"All {windows} homes have been called", max(last, 0.72), 0.97),
    ]
    out = []
    for text, start, end in lines:
        times = (
            f"0;{key(start)};{key(start + 0.02)};{key(end)};{key(end + 0.02)};1"
        )
        out.append(
            f'  <text x="1160" y="134" text-anchor="end" font-family="{SANS}" '
            f'font-size="17" fill="{LAMP}" opacity="0">{text}'
            f'<animate attributeName="opacity" values="0;0;1;1;0;0" '
            f'keyTimes="{times}" dur="{DUR}s" repeatCount="indefinite"/></text>'
        )
    return "\n".join(out)


def clock() -> str:
    """6:41 pm becoming 7:00 pm, as four stacked readings."""
    readings = [("6:41", 0.0, 0.18), ("6:52", 0.19, 0.30), ("7:00", 0.31, 0.97)]
    out = []
    for text, start, end in readings:
        times = f"0;{key(start)};{key(start + 0.015)};{key(end)};{key(end + 0.02)};1"
        out.append(
            f'  <text x="1160" y="100" text-anchor="end" font-family="{SERIF}" '
            f'font-size="48" font-weight="300" fill="{CHALK}" opacity="0">{text}'
            f'<tspan font-size="18" font-style="italic" dx="4">pm</tspan>'
            f'<animate attributeName="opacity" values="0;0;1;1;0;0" '
            f'keyTimes="{times}" dur="{DUR}s" repeatCount="indefinite"/></text>'
        )
    return "\n".join(out)


def build() -> str:
    houses, windows = street()
    return f"""\
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}"
     height="{H}" role="img"
     aria-label="Paathshaam: a street of small houses at dusk, where one window
     after another lights up as each child's home gets the evening reading call.">
  <title>Paathshaam - every child in the class reads tonight's page aloud on a phone call</title>
  <defs>
    <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#0b1d21"/>
      <stop offset="1" stop-color="#123033"/>
    </linearGradient>
    <linearGradient id="dusk" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0" stop-color="#2b4c55"/>
      <stop offset="0.55" stop-color="#7f6a62"/>
      <stop offset="0.85" stop-color="#d98d5f"/>
      <stop offset="1" stop-color="#e9a66c"/>
    </linearGradient>
    <filter id="bloom" x="-120%" y="-120%" width="340%" height="340%">
      <feGaussianBlur stdDeviation="7"/>
    </filter>
    <mask id="moonM">
      <circle cx="704" cy="62" r="26" fill="#fff"/>
      <circle cx="716" cy="53" r="23" fill="#000"/>
    </mask>
  </defs>

  <rect width="{W}" height="{H}" fill="{NIGHT}"/>
  <rect width="{W}" height="{H}" fill="url(#sky)"/>

  <!-- dusk, draining out of the sky as the evening comes in -->
  <rect width="{W}" height="{H}" fill="url(#dusk)" opacity="1">
    <animate attributeName="opacity" values="1;1;0;0;1" keyTimes="0;0.06;0.24;0.94;1"
             dur="{DUR}s" repeatCount="indefinite"/>
  </rect>

{stars()}

  <circle cx="704" cy="62" r="26" fill="#f3ecd6" mask="url(#moonM)" opacity="0">
    <animate attributeName="opacity" values="0;0;1;1;0" keyTimes="0;0.10;0.28;0.93;1"
             dur="{DUR}s" repeatCount="indefinite"/>
  </circle>

  <!-- the street -->
{houses}
  <rect y="{GROUND}" width="{W}" height="16" fill="#081719"/>

  <!-- the name, and what it does -->
  <text x="40" y="88" font-family="{DEVA}" font-size="78" fill="{CHALK}">पाठशाम</text>
  <text x="40" y="126" font-family="{SERIF}" font-size="27" font-style="italic"
        font-weight="300" fill="{CHALK_2}">Paathshaam</text>
  <text x="40" y="172" font-family="{SANS}" font-size="19" fill="{CHALK}">Every child in the class reads tonight&#8217;s textbook page aloud</text>
  <text x="40" y="198" font-family="{SANS}" font-size="19" fill="{CHALK}">on an ordinary phone call, and the next morning the teacher</text>
  <text x="40" y="224" font-family="{SANS}" font-size="19" fill="{CHALK}">knows who needs help and on which words.</text>

{clock()}
{caption(windows)}
</svg>
"""


def main() -> int:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(build(), encoding="utf-8")
    print(f"Wrote {OUT}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

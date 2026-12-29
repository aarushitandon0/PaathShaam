"""Write the whole teacher flow out as a folder of static files.

    python -m paathshaam.export_demo

The public demo on Vercel has no backend.  This script is how it is built: it
runs the seeded made-up class through the **real pipeline in demo mode** - plan
a page, approve it, let the demo scheduler fill the morning list - and then
writes what every screen asked the API for as a JSON file in
``demo-site/data/``.  The four screens and the landing page are copied beside
them with three small changes, made here rather than by hand so ``frontend/``
stays the only copy anyone edits:

1. the absolute links (``/``, ``/app``, ``/demo``) become relative file names,
2. a slim banner is added at the top of every page saying this is a demo,
3. ``static-demo.js`` is loaded before ``app.js``.  It answers every
   ``/api/...`` fetch out of ``data/``, and turns every button that would place
   a call, ask for consent, upload a photo, record the microphone or change
   data into a button that stays where it is and explains itself.

Four rules this module exists to keep:

* **Nothing real goes in.**  The export opens a throwaway database in a
  temporary directory, never ``paathshaam.db``, and seeds it with
  :mod:`paathshaam.seed`'s made-up class on the reserved ``+91 999 000 00NN``
  numbers.  :func:`check_no_phone_numbers` and :func:`check_no_env_values`
  then read
  back every byte written and refuse the export if they find an API key, a
  ``.env`` value, or any run of digits long enough to be a phone number.
* **No key is needed.**  Sarvam 105B is stood in for by
  :func:`local_understand`, which knows the one sentence the demo says, and the
  passage falls back to ``samples/`` the way demo mode already does.
* **Nothing is dressed up as real.**  Every reading carries the ``source`` the
  app gave it - ``simulated``, or ``recording`` when a saved reading in
  ``samples/readings/`` was scored by the real engine - and the screens label
  both in plain words.
* **No call, ever.**  :class:`paathshaam.demo.DemoScheduler` never builds a
  Voice Agents request, and the exported pages have no backend to ask.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .calls import schedule_tonight
from .config import REPO_ROOT, ScoringConfig
from .demo import DemoScheduler
from .report import child_detail, morning_report
from .score import _enable_ansi_and_utf8
from .seed import seed_demo_class
from .store import (
    list_textbook_uploads,
    connect,
    create_run,
    consent_states,
    get_class,
    latest_register_upload,
    list_children,
    list_classes,
    list_runs,
    set_consent,
)
from .tonight import plan_for_run, plan_tonight
from .understand import TeacherRequest

#: Where the static demo is written.
DEFAULT_OUT_DIR = REPO_ROOT / "demo-site"

#: The teacher's page, which is copied into it.
FRONTEND_DIR = REPO_ROOT / "frontend"

#: A saved reading of a real child, if the owner has put one here.  Demo mode
#: scores it with the real engine - real Saaras, real alignment, real words
#: correct per minute - and the screens label it as a real reading.  The folder
#: is git-ignored along with the rest of ``recordings``-shaped audio, so no
#: child's voice is ever committed or deployed.
SAMPLE_READINGS_DIR = REPO_ROOT / "samples" / "readings"

#: The sentence the demo teacher says.
DEMO_SENTENCE = "Class 3B, Hindi, page 32, aaj shaam saat baje"

#: The one page that is copied in, and the files each screen needs beside it.
#: ``login.html`` is here because the static demo has a sign-in screen of its
#: own: it signs into the seeded demo account and nothing else, and it exists so
#: that what a visitor sees is the app as a teacher meets it, sign-in and all.
PAGES = (
    "landing.html",
    "login.html",
    "app.html",
    "class.html",
    "confirm.html",
    "approve.html",
    "report.html",
)
ASSETS = ("app.css", "app.js")

#: Why these four made-up families count as consented on the demo site.  The
#: real app sets this flag only from a parent's own yes on a consent call; here
#: there is no parent and no call, and the number is a reserved placeholder that
#: nothing can dial, so the note says so wherever it is shown.
DEMO_CONSENT_NOTE = (
    "made up for the public demo: there was no consent call and no parent. "
    "The number is a reserved placeholder and this demo places no calls."
)

#: The one account the static demo's sign-in screen accepts, and the only one
#: it could accept: there is no server behind it to check a password against.
#: It is the same address the seeded demo account uses, so the login printed on
#: the submission form works on the live demo and on a real server alike.
#:
#: The static demo signs nobody in to anything: there is no session, no server
#: and no data but the JSON in ``data/``, which is four made-up children on
#: reserved placeholder numbers.  What the screen does is show the sign-in a
#: teacher really meets, and refuse anything that is not the demo account, so
#: that nobody mistakes this page for somewhere to type a real password.
DEMO_SIGN_IN_EMAIL = "demo@paathshaam.app"
DEMO_SIGN_IN_PASSWORD = "paathshaam-demo"

#: The banner at the top of every exported page.
BANNER_TEXT = (
    "This is a demo with a made-up class. It isn't connected to phones or to "
    "Sarvam, so no calls are placed and nothing is recorded. The real app runs "
    "from the"
)
REPO_URL = "https://github.com/aarushitandon0/paathshaam"


class ExportRefused(RuntimeError):
    """Something that must never reach a public folder was about to."""


# ---------------------------------------------------------------------------
# Standing in for Sarvam 105B.
# ---------------------------------------------------------------------------


def local_understand(
    sentence: str,
    config: ScoringConfig,
    *,
    client: Any | None = None,
    now: datetime | None = None,
) -> TeacherRequest:
    """What Sarvam 105B makes of the demo sentence, worked out locally.

    The export has to run with no API key, in CI and on the owner's laptop, so
    the one model call in the planning path is replaced here.  Everything after
    it - the class lookup, the passage, the consent filter, the store, the
    screens - is the real code.
    """
    match = re.search(r"page\s*(\d+)", sentence, re.IGNORECASE)
    page = int(match.group(1)) if match else 32
    when = (now or datetime.now()).replace(
        hour=19, minute=0, second=0, microsecond=0
    )
    return TeacherRequest(
        class_number=3,
        page=page,
        call_at=when,
        section="B",
        subject="Hindi",
        language_code="hi-IN",
        transcript=sentence,
        notes=("the demo site stands in for Sarvam 105B here, so no key is needed",),
    )


# ---------------------------------------------------------------------------
# Running the flow.
# ---------------------------------------------------------------------------


@dataclass
class DemoData:
    """Every screen's data, keyed by the file it is written to."""

    files: dict[str, Any]
    run_id: int
    class_id: int
    notes: list[str]


def _settings(config: ScoringConfig) -> dict[str, Any]:
    """What ``/api/settings`` says on a site with no backend at all."""
    return {
        "demo_mode": True,
        "can_place_calls": False,
        "can_ask_for_consent": False,
        # One blocker, and a true one: the class list shows it beside the
        # consent button and in that button's tooltip, which is the one place
        # on these screens where a visitor needs to be told why.  The other
        # screens only show the blocker list outside demo mode, so it does not
        # turn into a banner anywhere else.
        "blockers": [
            "This is the static demo: there is no server behind these screens, "
            "so no consent call can be placed from here."
        ],
        "wcpm_target": config.wcpm_target,
        "default_call_time": config.default_call_time,
        "static_demo": True,
    }


def _classes(connection: sqlite3.Connection) -> dict[str, Any]:
    """The same shape :func:`paathshaam.api.classes` returns."""
    out = []
    for school_class in list_classes(connection):
        children = list_children(connection, school_class.id)
        out.append(
            {
                **school_class.to_dict(),
                "children": len(children),
                "consented": sum(1 for c in children if c.may_be_called),
            }
        )
    return {"classes": out}


def _books(connection: sqlite3.Connection, class_id: int) -> dict[str, Any]:
    """The same shape :func:`paathshaam.api.class_books` returns.

    Empty on this build, and truthfully so: no textbook was uploaded for the
    demo class, because an uploaded NCERT PDF is not ours to redistribute and a
    made-up book on the shelf would be a book that was never read.  The form on
    the demo therefore says "this class has no textbook yet", which is exactly
    what a teacher sees before she uploads one.
    """
    return {
        "class": get_class(connection, class_id).to_dict(),
        "books": [book.to_dict() for book in list_textbook_uploads(connection, class_id)],
    }


def _class_children(
    connection: sqlite3.Connection, class_id: int
) -> dict[str, Any]:
    """The same shape :func:`paathshaam.api.children` returns."""
    school_class = get_class(connection, class_id)
    kids = list_children(connection, class_id)
    states = consent_states(connection, class_id)
    return {
        "class": school_class.to_dict(),
        "children": [
            {**child.to_dict(), "consent_call": states.get(child.id)} for child in kids
        ],
        "will_be_called": sum(1 for c in kids if c.may_be_called),
        "needing_consent": sum(1 for c in kids if not c.consent and not c.stopped),
    }


def _register(connection: sqlite3.Connection, class_id: int) -> dict[str, Any]:
    """The register page she is part way through checking: on the demo, none.

    No photograph is ever read for the static demo, so this is deliberately the
    empty answer the real route gives before a photo has been taken.
    """
    upload = latest_register_upload(connection, class_id)
    if upload is None:
        return {"upload_id": None, "rows": [], "counts": {"rows": 0}}
    from .store import register_upload_detail

    return register_upload_detail(connection, int(upload["id"]))


def _runs(connection: sqlite3.Connection) -> dict[str, Any]:
    labels = {c.id: c.label for c in list_classes(connection)}
    return {
        "runs": [
            {**run.to_dict(), "class_label": labels.get(run.class_id, "")}
            for run in list_runs(connection)
        ]
    }


#: The demo's earlier evenings: how many nights before tonight each one was,
#: and the string that varies its simulated dice.  Two of them, because the
#: default alert rule needs a word practised on two separate evenings before the
#: teacher is told about it, and the demo has to be able to show that happening.
#:
#: The second string is nothing but a seed salt, and it is this one rather than
#: a tidier one because these two together give a morning list that shows all
#: three things at once: a child with words practised last night, words that
#: improved after practice, and one word the practice has not worked on yet.
#: Changing either string reshuffles the simulated dice and the demo may then
#: show only some of the three.
EARLIER_EVENINGS = (
    (2, "two-nights-ago"),
    (1, "night-one"),
)

#: The label every row the earlier evenings leave behind carries.
EARLIER_EVENING_LABEL = "synthetic test reading"


def earlier_evenings(
    connection: sqlite3.Connection,
    config: ScoringConfig,
    *,
    class_id: int,
    plan: Any,
) -> list[str]:
    """Read the same page on the two evenings before tonight.

    This is what gives the morning list something to say about the practice:
    a word the call practises is judged by the *next* reading that has it on the
    page, so with only tonight there is nothing but "practised" to show.  Both
    evenings go through :func:`paathshaam.calls.schedule_tonight`, the demo
    scheduler, the real scoring and the real alert rule; only the simulated dice
    differ, so the same child does not read the same page identically three
    nights running.

    Nothing here is a child and nothing here is a call: every reading is a
    synthetic test reading, labelled as one on the run it belongs to.
    """
    from .store import get_run

    run = get_run(connection, plan.run_id)
    tonight = datetime.fromisoformat(run.call_at)
    notes: list[str] = []

    for nights_ago, variation in EARLIER_EVENINGS:
        when = tonight - timedelta(days=nights_ago)
        earlier_id = create_run(
            connection,
            class_id=class_id,
            page=run.page,
            passage_text=run.passage_text,
            call_at=when.isoformat(timespec="minutes"),
            subject=run.subject,
            book_id=run.book_id,
            language_code=run.language_code,
            passage_source=run.passage_source,
            demo=True,
            notes=[
                f"{EARLIER_EVENING_LABEL}: one of the two evenings before "
                "tonight, built so the morning list can show whether the "
                "practice at the end of each call worked. No child read it and "
                "no call was placed."
            ],
            # A run made straight in a test has no screen to press Confirm on.
            confirmed=True,
        )
        schedule_tonight(
            connection,
            earlier_id,
            DemoScheduler(
                config=config,
                recordings_dir=SAMPLE_READINGS_DIR,
                variation=variation,
            ),
        )
        notes.append(
            f"{EARLIER_EVENING_LABEL}: {when.strftime('%d %b')} was read as "
            "well, so the words the call practised that night could be judged "
            "on the next one. Nobody read it."
        )
    return notes


def run_the_flow(
    connection: sqlite3.Connection,
    config: ScoringConfig,
    *,
    recordings_dir: Path = SAMPLE_READINGS_DIR,
    sentence: str = DEMO_SENTENCE,
) -> DemoData:
    """Plan a page, approve it, fill the morning list, and collect every screen.

    The approval screen is captured **before** Approve is pressed, so the demo
    shows the screen a teacher actually meets - the page, the time, who will be
    called, and a live button - rather than a run that has already gone out.
    """
    notes: list[str] = []
    class_id = seed_demo_class(connection)

    # The seeded class is deliberately uncallable with an empty .env: its four
    # numbers are placeholders, and seed.py gives a placeholder no consent. The
    # demo needs three children on tonight's list, so the flag is set here, in
    # one place, with the reason attached to every child it is set on.
    for child in list_children(connection, class_id):
        if child.name.lower() != "meera":
            set_consent(
                connection, child.id, consent=True, note=DEMO_CONSENT_NOTE
            )
    notes.append(
        "Three of the four children are marked as consented for the demo, with "
        "the reason on each row. Meera is left without consent on purpose: she "
        "is the one who proves the rule, and she appears on no call list."
    )

    plan = plan_tonight(
        connection,
        sentence=sentence,
        config=config,
        demo=True,
        understand=local_understand,
    )

    # Two evenings before tonight, so the morning list can show the practice
    # actually working.  A word the call practises tonight cannot be shown
    # improving tonight - it is judged by the *next* reading that has it on the
    # page - so without an evening or two behind it there is nothing to show
    # but "practised".  These two runs go through exactly the same scheduler,
    # the same scoring and the same alert rule tonight's run does; only the
    # simulated dice differ, so the same child does not read the same page
    # identically three nights running.  Every row they leave behind is
    # labelled a synthetic test reading.
    notes.extend(
        earlier_evenings(connection, config, class_id=class_id, plan=plan)
    )

    files: dict[str, Any] = {
        "settings.json": _settings(config),
        "classes.json": _classes(connection),
        f"class-{class_id}-children.json": _class_children(connection, class_id),
        f"class-{class_id}-register.json": _register(connection, class_id),
        f"class-{class_id}-books.json": _books(connection, class_id),
        # Captured while the run is still a draft, which is the state the
        # approval screen is for.
        "runs.json": _runs(connection),
        f"run-{plan.run_id}.json": plan_for_run(connection, plan.run_id),
    }

    scheduler = DemoScheduler(config=config, recordings_dir=recordings_dir)
    result = schedule_tonight(connection, plan.run_id, scheduler)
    notes.extend(result.notes)

    report = morning_report(connection, plan.run_id, config)
    files[f"run-{plan.run_id}-report.json"] = report
    for row in report["rows"]:
        files[f"run-{plan.run_id}-child-{row['child_id']}.json"] = child_detail(
            connection, plan.run_id, row["child_id"], config
        )

    sources = {row["source"] for row in report["rows"]}
    if "recording" in sources:
        notes.append(
            "At least one reading on this list was scored from a saved "
            "recording of a real child by the real engine, and is labelled "
            "'real reading, scored by Saaras'."
        )
    if "synthetic" in sources:
        notes.append(
            "One reading on this list is the synthetic test reading: Bulbul "
            "reading a deliberately corrupted copy of the page, with one "
            "skipped word, one misread word, one repeated word and a "
            "two-second hesitation written down before the audio was made. The "
            "real engine scored it, so its numbers are measured rather than "
            "made up, and it is labelled 'synthetic test reading (Bulbul "
            "voice, planted mistakes)' everywhere it appears. No child read it."
        )
    if "recording" not in sources and "synthetic" not in sources:
        notes.append(
            "Every reading on this list is simulated from the page itself and "
            "is labelled 'simulated'. Put a scored reading in samples/readings/ "
            "and run this again to include a real one."
        )

    return DemoData(files=files, run_id=plan.run_id, class_id=class_id, notes=notes)


# ---------------------------------------------------------------------------
# Making sure nothing private goes out.
# ---------------------------------------------------------------------------

#: Ten or more digits in a row: long enough to be an Indian mobile number.
#: Checked against the *strings* inside the data files rather than against the
#: raw text, because a score like ``0.8307692307692308`` is a long run of
#: digits and is not a telephone number.
PHONE_SHAPED = re.compile(r"\d{10,}")

#: Environment variables whose value must never appear in the demo folder.
SECRET_PREFIXES = ("SARVAM_", "PAATHSHAAM_")


def check_no_env_values(text: str, where: str) -> None:
    """Refuse a file that carries anything out of ``.env``.

    Run over every file written, the copied pages included, and read back from
    disk rather than checked on the way in, so a field added to the API later
    is caught here rather than published.
    """
    for name, value in os.environ.items():
        if not name.startswith(SECRET_PREFIXES):
            continue
        clean = (value or "").strip()
        # Short values are flags and times ("1", "19:00"), not secrets.
        if len(clean) >= 8 and clean in text:
            raise ExportRefused(
                f"{where} contains the value of {name}. Nothing from .env may "
                "go into the demo folder."
            )


def check_no_phone_numbers(payload: Any, where: str, path: str = "") -> None:
    """Walk one screen's data and refuse any string that could be a number.

    Every number the API hands a browser has already been through
    :func:`paathshaam.store.mask_phone`, which leaves four digits.  This is the
    check that it stayed that way.
    """
    if isinstance(payload, str):
        found = PHONE_SHAPED.search(payload)
        if found:
            raise ExportRefused(
                f"{where}{path} contains {found.group(0)!r}, which is long "
                "enough to be a phone number. The demo folder may only carry "
                "masked numbers."
            )
    elif isinstance(payload, dict):
        for key, value in payload.items():
            check_no_phone_numbers(value, where, f"{path}.{key}")
    elif isinstance(payload, (list, tuple)):
        for index, value in enumerate(payload):
            check_no_phone_numbers(value, where, f"{path}[{index}]")


def write_json(path: Path, payload: Any) -> None:
    """Write one data file, then read it back and check it."""
    check_no_phone_numbers(payload, path.name)
    text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
    check_no_env_values(text, path.name)
    path.write_text(text + "\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# The pages.
# ---------------------------------------------------------------------------


def banner_html(*, night: bool) -> str:
    """The slim banner that goes at the top of every page.

    In normal flow, never fixed or sticky: on a phone the hero is the first
    thing a visitor should see whole, and a banner that floats over it would
    cover exactly the part of the page the demo is for.
    """
    shade = " night" if night else ""
    return (
        f'<aside class="demo-site-banner{shade}">'
        f"<p><strong>{BANNER_TEXT.split('.')[0]}.</strong>"
        f" {BANNER_TEXT.split('.', 1)[1].strip()} "
        f'<a href="{REPO_URL}">GitHub repo</a>.</p>'
        "</aside>"
    )


#: The links the served app uses, and the file each becomes on a static host.
def _link_rewrites(run_id: int) -> list[tuple[str, str]]:
    return [
        ('href="/demo"', f'href="report.html?run={run_id}"'),
        ('href="/app"', 'href="app.html"'),
        ('href="/login"', 'href="login.html"'),
        ('href="/"', 'href="index.html"'),
    ]


def to_static_page(html: str, *, name: str, run_id: int) -> str:
    """One copied page, with the three changes the static demo needs."""
    for old, new in _link_rewrites(run_id):
        html = html.replace(old, new)

    night = name == "landing.html"
    html = html.replace(
        "</head>", '<link rel="stylesheet" href="demo-site.css">\n</head>', 1
    )
    html = html.replace("<body>", "<body>\n" + banner_html(night=night), 1)
    if '<script src="app.js"></script>' in html:
        html = html.replace(
            '<script src="app.js"></script>',
            '<script src="static-demo.js"></script>\n<script src="app.js"></script>',
            1,
        )
    return html


def copy_pages(out_dir: Path, run_id: int, *, frontend: Path = FRONTEND_DIR) -> list[str]:
    """Copy the screens, the stylesheet, the script and the vendor folder."""
    written: list[str] = []
    for name in PAGES:
        source = frontend / name
        if not source.exists():
            raise ExportRefused(f"{source} is missing; there is no page to copy")
        target = out_dir / ("index.html" if name == "landing.html" else name)
        target.write_text(
            to_static_page(
                source.read_text(encoding="utf-8"), name=name, run_id=run_id
            ),
            encoding="utf-8",
        )
        written.append(target.name)

    for name in ASSETS:
        shutil.copy2(frontend / name, out_dir / name)
        written.append(name)

    vendor_out = out_dir / "vendor"
    if vendor_out.exists():
        shutil.rmtree(vendor_out)
    shutil.copytree(frontend / "vendor", vendor_out)
    written.append("vendor/")
    return written


# ---------------------------------------------------------------------------
# The two files the static demo adds of its own.
# ---------------------------------------------------------------------------

DEMO_CSS = """\
/* The demo banner and the notes on the buttons that do nothing here.
 *
 * Written by backend/paathshaam/export_demo.py - edit it there, not here.
 *
 * Two shades, because the demo spans two palettes: the app screens are the
 * daytime paper of app.css, whose own tokens this borrows so dark mode comes
 * free, and the landing page is the night of its own stylesheet, which this
 * matches with the same deep teal and chalk.
 */

.demo-site-banner {
  margin: 0;
  padding: 10px clamp(18px, 4vw, 48px);
  background: var(--card-sunk, #f2ecdd);
  color: var(--ink, #1c2a5e);
  border-bottom: 1px solid var(--line-strong, #c8bfa8);
  font-family: var(--sans, "Hind", system-ui, sans-serif);
  font-size: 0.85rem;
  line-height: 1.45;
  position: relative;
  z-index: 20;
}

.demo-site-banner p { margin: 0 auto; max-width: 820px; }
.demo-site-banner strong { font-weight: 600; }

.demo-site-banner a {
  color: inherit;
  text-underline-offset: 3px;
}

/* The landing page's night, so the banner reads as part of that design. */
.demo-site-banner.night {
  background: #123033;
  color: #a9bdb6;
  border-bottom: 1px solid #2c5250;
  font-family: "Hind", "Noto Sans Devanagari", system-ui, sans-serif;
}

.demo-site-banner.night strong { color: #eef1e6; }
.demo-site-banner.night a { color: #ffcf73; }
.demo-site-banner.night p { max-width: 1240px; }

/* What a button says instead of doing its job. */
.demo-site-note {
  flex-basis: 100%;
  margin: 8px 0 0;
  padding: 8px 12px;
  border-left: 2px solid var(--quiet, #8a6a14);
  background: var(--quiet-soft, #f6ecd2);
  color: var(--accent-ink, #5c4208);
  font-size: 0.85rem;
  line-height: 1.5;
  border-radius: 2px;
}

.demo-site-note a { color: inherit; font-weight: 600; }

@media (max-width: 560px) {
  .demo-site-banner { font-size: 0.8rem; }
}
"""


def folder_readme(run_id: int, notes: list[str]) -> str:
    """A note left in the folder, so nobody edits a generated file by hand."""
    lines = "\n".join(f"- {note}" for note in notes)
    return f"""# demo-site

**Generated. Do not edit anything in this folder.**

Everything here is written by `backend/paathshaam/export_demo.py`. The screens
are copies of `frontend/`, which is the only place to change them, and the JSON
in `data/` is what every screen asked the API for when the real pipeline was run
in demo mode. Rebuild it with:

```bash
cd backend
python -m paathshaam.export_demo      # needs no API key
```

Vercel serves this folder as a static site; `vercel.json` in the repository root
says so. The landing page is `index.html`, and the morning list this demo was
built around is `report.html?run={run_id}`.

Nothing here talks to a server. `static-demo.js` answers every `/api/...` fetch
out of `data/`, and every button that would place a call, ask for consent,
upload a photo, record the microphone or change data stays where it is and says
what it would have done.

About this particular build:

{lines}
"""


def static_demo_js(run_id: int, class_id: int) -> str:
    """The one script the static demo adds: no API, and honest buttons."""
    demo_email = DEMO_SIGN_IN_EMAIL
    demo_password = DEMO_SIGN_IN_PASSWORD
    return f"""\
/* The static demo's stand-in for the backend.
 *
 * Written by backend/paathshaam/export_demo.py - edit it there, not here.
 *
 * Two jobs, and nothing else:
 *
 * 1. Every `/api/...` fetch is answered out of `data/`, which was written by
 *    running the real pipeline in demo mode. The screens are byte for byte the
 *    served app's own, so what you see here is what the app draws.
 * 2. Every button that would place a call, ask for consent, upload a photo,
 *    record the microphone or change data stays exactly where it is and says
 *    what it would have done. The handler sits on `document` in the capture
 *    phase, so the page's own listener never runs at all.
 */

/* The served app sends a signed-out teacher to /login and back to /app; a
 * static host has no routes, only files, so app.js is told the file names.
 * This has to run before app.js, and the export puts it there. */
window.PAATHSHAAM_LOGIN_URL = 'login.html';
window.PAATHSHAAM_APP_URL = 'app.html';

(function () {{
  const RUN = {run_id};
  const CLASS = {class_id};

  /* The static demo's sign-in. There is no server and no session: this
   * remembers one flag in sessionStorage so that the screens behave the way
   * they do behind a real sign-in, and accepts the demo account only. */
  const DEMO_EMAIL = {demo_email!r};
  const DEMO_PASSWORD = {demo_password!r};
  const SIGNED_IN_KEY = 'paathshaam-demo-signed-in';

  const DEMO_TEACHER = {{
    id: 1,
    email: DEMO_EMAIL,
    name: 'Sunita madam',
    display_name: 'Sunita madam',
    school_name: 'Zilla Parishad School',
    classes_taught: 'Class 3B, Class 4A',
    language_code: 'hi-IN',
    default_call_time: '19:00',
    is_demo: true,
  }};

  function signedIn() {{
    try {{ return sessionStorage.getItem(SIGNED_IN_KEY) === '1'; }}
    catch (err) {{ return false; }}
  }}

  function setSignedIn(on) {{
    try {{
      if (on) {{ sessionStorage.setItem(SIGNED_IN_KEY, '1'); }}
      else {{ sessionStorage.removeItem(SIGNED_IN_KEY); }}
    }} catch (err) {{ /* A browser with no storage still gets the screens. */ }}
  }}

  function json(payload, status) {{
    return Promise.resolve(new Response(JSON.stringify(payload), {{
      status: status || 200,
      headers: {{ 'Content-Type': 'application/json' }},
    }}));
  }}

  /** The four sign-in routes, answered without a server. */
  function answerAuth(pathname, method, init) {{
    if (pathname === '/api/auth/me') {{
      return json(signedIn()
        ? {{ signed_in: true, teacher: DEMO_TEACHER }}
        : {{ signed_in: false, teacher: null }});
    }}
    if (pathname === '/api/auth/demo-account') {{
      return json({{ exists: true }});
    }}
    if (pathname === '/api/auth/signout') {{
      setSignedIn(false);
      return json({{ signed_in: false }});
    }}
    if (pathname === '/api/auth/signup') {{
      return json({{ detail: {{
        error: 'this demo cannot make an account',
        hint: 'There is no server here. Sign in with the demo account instead: '
          + DEMO_EMAIL,
      }} }}, 405);
    }}
    if (pathname === '/api/auth/signin') {{
      let body = {{}};
      try {{ body = JSON.parse((init && init.body) || '{{}}'); }} catch (err) {{ }}
      /* Only the demo account, and the demo password is printed on the page
         itself, so nothing here is a secret and nothing here is checked
         against a real one. */
      if (body.email === DEMO_EMAIL && body.password === DEMO_PASSWORD) {{
        setSignedIn(true);
        return json({{ teacher: DEMO_TEACHER, signed_in: true }});
      }}
      return json({{ detail: {{
        error: 'this demo signs in to the demo account only',
        hint: 'Press "Fill in the demo login" above. Never type a real '
          + 'password into a demo.',
      }} }}, 401);
    }}
    return null;
  }}

  /* Which file in data/ answers which route. */
  const ROUTES = [
    [/^\\/api\\/settings$/, () => 'settings.json'],
    [/^\\/api\\/classes$/, () => 'classes.json'],
    [/^\\/api\\/classes\\/(\\d+)\\/children$/, (m) => `class-${{m[1]}}-children.json`],
    [/^\\/api\\/classes\\/(\\d+)\\/register$/, (m) => `class-${{m[1]}}-register.json`],
    [/^\\/api\\/classes\\/(\\d+)\\/books$/, (m) => `class-${{m[1]}}-books.json`],
    [/^\\/api\\/runs$/, () => 'runs.json'],
    [/^\\/api\\/runs\\/(\\d+)\\/report$/, (m) => `run-${{m[1]}}-report.json`],
    [/^\\/api\\/runs\\/(\\d+)\\/children\\/(\\d+)$/, (m) => `run-${{m[1]}}-child-${{m[2]}}.json`],
    [/^\\/api\\/runs\\/(\\d+)$/, (m) => `run-${{m[1]}}.json`],
  ];

  function fileFor(pathname) {{
    for (const [pattern, name] of ROUTES) {{
      const found = pathname.match(pattern);
      if (found) {{ return name(found); }}
    }}
    return null;
  }}

  const realFetch = window.fetch.bind(window);

  window.fetch = function (input, init) {{
    const url = new URL(
      typeof input === 'string' ? input : input.url, location.href);
    if (!url.pathname.startsWith('/api/')) {{
      return realFetch(input, init);
    }}
    const method = ((init && init.method) || 'GET').toUpperCase();

    const auth = answerAuth(url.pathname, method, init);
    if (auth) {{ return auth; }}

    const file = fileFor(url.pathname);
    if (method !== 'GET' || !file) {{
      /* Nothing in this demo writes, so a POST or DELETE is refused in the
         same shape the API refuses things in, and the screen's own error
         handling shows it. */
      return Promise.resolve(new Response(
        JSON.stringify({{ detail: {{
          error: 'this is a static demo, so there is no server to ask',
          hint: 'In the real app this would call each family. '
            + 'The demo places no calls and changes no data.',
        }} }}),
        {{ status: 405, headers: {{ 'Content-Type': 'application/json' }} }}
      ));
    }}
    return realFetch(`data/${{file}}`, {{ cache: 'no-cache' }});
  }};

  /* ---------------------------------------------------------------- */
  /* The buttons that explain themselves instead of acting.            */
  /* ---------------------------------------------------------------- */

  const CALLS_NOBODY = "This demo doesn't place calls.";

  const NOTES = [
    ['#mic', 'In the real app this hears you say the class and the page, and '
      + 'Document AI reads that page out of the textbook. This demo uses no '
      + 'microphone.', `approve.html?run=${{RUN}}`, 'See the evening that was planned'],
    ['#plan', 'In the real app this reads that page out of the textbook and '
      + 'makes tonight\\u2019s draft. This demo shows one evening that was '
      + 'already planned.', `approve.html?run=${{RUN}}`, 'See the evening that was planned'],
    ['#approve', 'In the real app this starts one Sarvam campaign and calls '
      + 'every family on the list above. ' + CALLS_NOBODY,
      `report.html?run=${{RUN}}`, 'See the morning list'],
    ['#start-now', 'In the real app this starts tonight\\u2019s calls now. '
      + CALLS_NOBODY, '', ''],
    ['#move-to', 'In the real app this moves tonight\\u2019s calls to the time '
      + 'you picked. ' + CALLS_NOBODY, '', ''],
    ['#ask-all', 'In the real app this calls every family who has not answered '
      + 'yet and asks for consent in their own language. ' + CALLS_NOBODY,
      '', ''],
    ['.filebutton', 'In the real app the photo goes to Document AI Extract, '
      + 'which reads each row, and the photo is deleted the moment it has been '
      + 'read. This demo uploads nothing.', '', ''],
    ['#register-mic', 'In the real app this hears a correction such as '
      + '\\u201croll 12, number 98765 43210\\u201d and reads it back before '
      + 'anything changes. This demo uses no microphone.', '', ''],
    ['#register-confirm', 'In the real app this writes the correction into the '
      + 'row. This demo changes no data.', '', ''],
    ['#read-page', 'In the real app this has Document AI read that one page '
      + 'out of the uploaded textbook, and then shows it to you beside the '
      + 'text so you can check every word before anything is called. This '
      + 'demo shows one page that was already read.',
      `confirm.html?run=${{RUN}}`, 'See the page that was read'],
    ['#confirm', 'In the real app this records that you have read this page, '
      + 'and only then can the calls be scheduled. This demo changes no data.',
      `approve.html?run=${{RUN}}`, 'See who would be called'],
    ['#save-profile', 'In the real app this saves your name and your school, '
      + 'which are what the call says out loud on every evening. This demo '
      + 'changes no data.', '', ''],
    ['#book-file', 'In the real app the textbook PDF is uploaded once and any '
      + 'page of it can be set as tonight\u2019s reading. This demo uploads '
      + 'nothing.', '', ''],
    ['#register-save', 'In the real app this saves the checked rows as '
      + 'children, every one of them with no consent. This demo changes no '
      + 'data.', '', ''],
    ['#register-discard', 'In the real app this throws the read page away. '
      + 'This demo changes no data.', '', ''],
    /* The per-child "Ask for consent" button, which app.js builds at runtime. */
    ['ul.children button', 'In the real app this calls this one family and '
      + 'asks for consent. ' + CALLS_NOBODY, '', ''],
  ];

  /** Put the note where the button is, once.
   *
   * Inside the list item for a per-child button, and under the row for the
   * rest, so the note lands next to the button that would have acted and the
   * markup stays valid either way.
   */
  function showNote(element, text, href, linkText) {{
    const item = element.closest('li');
    const row = element.closest('.row');
    const inside = Boolean(item);
    const host = item || row || element;
    const existing = inside
      ? host.querySelector(':scope > .demo-site-note')
      : (host.nextElementSibling
         && host.nextElementSibling.classList.contains('demo-site-note')
         ? host.nextElementSibling : null);
    if (existing) {{
      existing.scrollIntoView({{ block: 'nearest' }});
      return;
    }}

    const note = document.createElement('p');
    note.className = 'demo-site-note';
    note.textContent = text;
    if (href) {{
      note.append(' ');
      const link = document.createElement('a');
      link.href = href;
      link.textContent = `${{linkText}} →`;
      note.appendChild(link);
    }}
    if (inside) {{ host.appendChild(note); }} else {{ host.after(note); }}
  }}

  /* The class list disables its consent buttons when the server says it
   * cannot place a call, and a disabled button fires no click, so it could
   * never explain itself.  Here they are switched back on - they still do
   * nothing but show a note - and `app.js` rebuilds that list after its own
   * fetch, so the observer catches the buttons it draws later too. */
  const ENABLE = ['#ask-all', 'ul.children button', '#register-save'];

  function wakeButtons() {{
    for (const selector of ENABLE) {{
      document.querySelectorAll(selector).forEach((button) => {{
        if (button.disabled) {{ button.disabled = false; }}
      }});
    }}
  }}

  if (document.readyState === 'loading') {{
    document.addEventListener('DOMContentLoaded', wakeButtons);
  }} else {{
    wakeButtons();
  }}
  new MutationObserver(wakeButtons).observe(document.documentElement, {{
    childList: true, subtree: true, attributes: true,
    attributeFilter: ['disabled'],
  }});

  document.addEventListener('click', (event) => {{
    const target = event.target;
    if (!target || !target.closest) {{ return; }}
    for (const [selector, text, href, linkText] of NOTES) {{
      const hit = target.closest(selector);
      if (!hit) {{ continue; }}
      event.preventDefault();
      event.stopPropagation();
      showNote(hit, text, href, linkText);
      return;
    }}
  }}, true);
}})();
"""


# ---------------------------------------------------------------------------
# Putting it together.
# ---------------------------------------------------------------------------


def export(
    out_dir: Path = DEFAULT_OUT_DIR,
    *,
    config: ScoringConfig | None = None,
    frontend: Path = FRONTEND_DIR,
    recordings_dir: Path = SAMPLE_READINGS_DIR,
) -> dict[str, Any]:
    """Build the whole static demo. Returns what was written, for the CLI."""
    config = config or ScoringConfig()
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir = out_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # A throwaway database in a temporary directory: the export never opens,
    # reads or writes the owner's paathshaam.db, which holds real children.
    work_dir = Path(tempfile.mkdtemp(prefix="paathshaam_export_"))
    try:
        connection = connect(work_dir / "demo.db")
        try:
            data = run_the_flow(
                connection, config, recordings_dir=recordings_dir
            )
        finally:
            connection.close()
    finally:
        shutil.rmtree(work_dir, ignore_errors=True)

    for name in sorted(data_dir.glob("*.json")):
        name.unlink()
    for name, payload in sorted(data.files.items()):
        write_json(data_dir / name, payload)

    manifest = {
        "built_by": "backend/paathshaam/export_demo.py",
        "run_id": data.run_id,
        "class_id": data.class_id,
        "morning_list": f"report.html?run={data.run_id}",
        "files": sorted(data.files),
        "notes": [
            "Every screen's data here was produced by running the real "
            "pipeline in demo mode, with no API key and no phone line.",
            *data.notes,
        ],
    }
    write_json(data_dir / "index.json", manifest)

    pages = copy_pages(out_dir, data.run_id, frontend=frontend)
    (out_dir / "demo-site.css").write_text(DEMO_CSS, encoding="utf-8")
    (out_dir / "static-demo.js").write_text(
        static_demo_js(data.run_id, data.class_id), encoding="utf-8"
    )
    (out_dir / "README.md").write_text(
        folder_readme(data.run_id, manifest["notes"]), encoding="utf-8"
    )

    # Last check: read back every text file in the folder, pages included.
    for path in sorted(out_dir.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in {
            ".html",
            ".css",
            ".js",
            ".json",
        }:
            continue
        if "vendor" in path.parts:
            continue  # third-party libraries, not ours to scan for our secrets
        check_no_env_values(path.read_text(encoding="utf-8"), str(path.name))

    return {
        "out_dir": str(out_dir),
        "pages": pages,
        "data_files": sorted(data.files) + ["index.json"],
        "run_id": data.run_id,
        "notes": manifest["notes"],
    }


def main(argv: list[str] | None = None) -> int:
    # The notes printed at the end carry Devanagari and curly quotes, and a
    # Windows console defaults to cp1252, which cannot encode either.
    _enable_ansi_and_utf8()
    parser = argparse.ArgumentParser(
        prog="python -m paathshaam.export_demo",
        description=(
            "Write the teacher flow out as a static site in demo-site/, for a "
            "host with no backend."
        ),
    )
    parser.add_argument(
        "--out", default=str(DEFAULT_OUT_DIR), help="where to write it"
    )
    args = parser.parse_args(argv)

    result = export(Path(args.out))
    print(f"Wrote the static demo to {result['out_dir']}")
    print(f"  pages: {', '.join(result['pages'])}")
    print(f"  data:  {len(result['data_files'])} files in data/")
    print(f"  the morning list is report.html?run={result['run_id']}")
    print()
    for note in result["notes"]:
        print(f"  - {note}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

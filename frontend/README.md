# The landing page and the teacher's screens

One landing page and four teacher screens, no framework and no build step. The
backend serves this folder, so there is nothing to compile and nothing to deploy
separately.

**This folder is the only copy.** The public demo at `demo-site/` is generated
from it by `backend/paathshaam/export_demo.py`, which copies these files,
rewrites the three absolute links, adds the demo banner and loads a shim that
answers every `/api/...` fetch out of `demo-site/data/`. After changing anything
here, rebuild it with `cd backend && python -m paathshaam.export_demo`, and never
edit anything inside `demo-site/`.

```
cd backend
uvicorn paathshaam.api:app --reload --port 8000
```

| Address | File | Screen |
|---|---|---|
| `/` | `landing.html` | **What Paathshaam is.** A scroll-told page: the street at dusk, one child's reading turning into marked words, and the morning notebook. Both "See the demo class" buttons go to `/demo`. |
| `/demo` | — | A redirect to the demo class's newest morning list, or to `/app` with a line saying how to make one when there is no evening yet. |
| `/app` | `app.html` | **Say tonight's page.** She types or speaks one sentence. Each class on the register links to its own list, and the last few evenings are listed underneath. |
| | `class.html?class=1` | **The class list.** Photograph the register page and check the rows Document AI read off it, fixing one by saying "roll 12, number 98765 43210"; then who may be called and who has not answered a consent call, with **Ask for consent** for one child or for everyone still to answer. |
| | `approve.html?run=1` | **Check and approve.** The page, the time, and exactly who will be called. Nothing is called until she presses the button here. Approving after the planned time asks her to start now or pick a new time. |
| | `report.html?run=1` | **This morning.** One row per child, the ones who need help at the top, each with what the call practised with them last night, what has improved since, and an alert naming any word the help has not worked on. Tapping a child opens their own notebook page with every word marked. |
| | `app.css` | The whole look of the teacher's screens. |
| | `app.js` | Fetching, the shared bits of rendering, the red pen circle, and the two-press microphone helper. |
| | `vendor/` | The landing page's libraries and typefaces, kept here rather than fetched from a CDN. |

## One look across both

The landing page carries its own styles inline, because it is one self-contained
page. `app.css` opens with the same palette, the same four typefaces and the same
paper grain as custom properties, so the teacher's screens and the page that
introduces them read as one thing:

| Token | What it is |
|---|---|
| `--paper`, `--desk` | a sheet of paper lying on a school desk |
| `--ink`, `--ink-soft`, `--ink-faint` | school-pen blue, not dashboard grey |
| `--pen`, `--pen-soft` | the red pen, and the wash behind a word it has marked |
| `--rule`, `--margin` | the ruled lines of a notebook and its red margin rule |
| `--glow` | the marigold of every primary button, straight off the landing page |
| `--serif`, `--sans`, `--deva`, `--hand` | Fraunces, Hind, Tiro Devanagari Hindi, Kalam |

The dark theme is the landing page's own night: `--paper` becomes the deep teal
the street is painted on, and the ink becomes chalk. It is defined twice below
the light palette, once under `prefers-color-scheme` and once under
`[data-theme="dark"]`, so a toggle would win in both directions.

The markup carries no utility classes and no inline styles. A `<section
class="card">`, a `<dl class="facts">`, an `<ol class="report">` are what they
look like, so the HTML can be restructured without hunting through CSS.

### The four word colours

Straight from METHODOLOGY.md, and the same marks the landing page uses. They
should keep their meanings whatever else changes:

| Class | Mark | Meaning |
|---|---|---|
| `.w.correct` | green, ruled under | the child said this word |
| `.w.wrong` | red, and circled in the notebook | they said a different word, and the app is confident about it |
| `.w.skipped` | grey, struck through | they left it out |
| `.w.unsure` | grey, dotted rule under | the app would not judge it — **never** a mistake, so never red |

### The three practice lines

Under each child's row, and again inside their notebook page, are the three
lists of what the evening call itself did about the hard words. They are built
by `practiceLine()` and `practiceLines()` in `report.html`, and the three are
deliberately not the same colour as each other, because they ask different
things of the teacher:

| Class | Mark | Meaning |
|---|---|---|
| `.practice-line[data-kind="practised"]` | neutral pills on sunken paper | the call said these words and the child repeated each one. Nothing to do. |
| `.practice-line[data-kind="improved"]` | the correct green | practised on an earlier evening, read correctly since. Nothing to do. |
| `.practice-line[data-kind="alert"]` | the red pen, bold | practised on two separate evenings and still read wrong. **The one line on the page that asks her for something.** |

Every line carries a `.why` sentence under it in plain words, so a red word is
never shown without saying what it means. An **unsure** word is never in the
alert line: the same rule as the colours above.

### The notebook

On the morning list, opening a child's row opens their own page of a notebook:
ruled paper at `--rule-height`, the red margin rule down the left, headings in
the teacher's handwriting, and a hand-drawn red circle round each wrong word.
The circle is built in `penCircle()` in `app.js` from a small deterministic
wobble, so a word keeps the same circle across a redraw and no two words get the
same one. **Only a word the app is confident about is ever circled**, which is
the same rule as the colours: an unsure word stays grey and unmarked.

## `vendor/`, and why there is still no build step

The landing page uses GSAP, ScrollTrigger, SplitText and Lenis, and nine Google
Fonts families. All of them are downloaded into `vendor/` at the exact versions
the page was written against and loaded from there:

| File | Version |
|---|---|
| `vendor/gsap.min.js` | GSAP 3.13.0 |
| `vendor/ScrollTrigger.min.js` | 3.13.0 |
| `vendor/SplitText.min.js` | 3.13.0 |
| `vendor/lenis.min.js` | Lenis 1.3.29 |
| `vendor/fonts.css` + `vendor/fonts/*.woff2` | the same `css2` request the page used to make, with every `fonts.gstatic.com` URL rewritten to the local copy |

Nothing is bundled, minified or compiled here: these are the published files,
served from this folder. A demo should not go dark because a CDN is slow.

## What the screens will not do

- **Nothing here can place a reading call.** The only route that does is
  `POST /api/runs/{id}/approve`, and it refuses a run that was already approved,
  so the button cannot be pressed twice into two rounds of calls. The consent
  buttons place a consent call and nothing else: they set no flag, because only
  the parent's own answer does that.
- **Nothing here can give a child consent.** There is no button that sets the
  flag, in any screen, and in demo mode the consent buttons are off altogether
  with the banner saying why: a pretend yes is not a parent's consent.
- **A parent's number is never sent to the browser in full.** The API returns
  `parent_phone_masked`, which is the last four digits, so a screenshot or a
  demo video cannot leak a family's number.
- **Everything from the API is written with `textContent`**, never `innerHTML`,
  so a child's name or a textbook page can never be read as markup.
- Demo mode replaces the telephone, not the Sarvam key: the first screen
  still asks the real Saaras and Sarvam 105B what she said. In demo mode
  every screen carries the orange banner and each simulated
  reading carries its own `simulated` tag, because a demo that looks like a real
  call is worse than no demo.
- **A refusal is sometimes a question.** Approving after the planned time comes
  back as a 409 carrying two options rather than an error, and `approve.html`
  shows them as two buttons: start now, or move tonight to a time she picks.

## Motion

The landing page animates on scroll with GSAP and ScrollTrigger, with Lenis
smoothing the scroll itself. Under `prefers-reduced-motion: reduce` none of that
starts at all, and the CSS defaults are the **finished** state of every
animation: the windows are lit, the words are on the page, the notebook is drawn
and the red pen circles are closed. Nothing is hidden behind an animation that
will not run.

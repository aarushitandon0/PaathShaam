# The teacher's page

Three screens, no framework and no build step. The backend serves this folder,
so there is nothing to compile and nothing to deploy separately.

```
cd backend
uvicorn paathshaam.api:app --reload --port 8000
# then open http://127.0.0.1:8000
```

| File | Screen |
|---|---|
| `index.html` | **Say tonight's page.** She types or speaks one sentence. |
| `approve.html?run=1` | **Check and approve.** The page, the time, and exactly who will be called. Nothing is called until she presses the button here. |
| `report.html?run=1` | **This morning.** One row per child, the ones who need help at the top. Tapping a child opens tonight's page with every word marked. |
| `app.css` | The whole look. |
| `app.js` | Fetching and the shared bits of rendering. |

## Restyling it

Every colour, radius, shadow and typeface is a custom property in `:root` at the
top of `app.css`, and the dark palette is the same names redefined twice below
it (once under `prefers-color-scheme`, once under `[data-theme="dark"]`, so a
toggle would win in both directions). Change those tokens and the three screens
change together.

The markup carries no utility classes and no inline styles. A `<section
class="card">`, a `<dl class="facts">`, an `<ol class="report">` are what they
look like, so the HTML can be restructured without hunting through CSS.

The four word colours come straight from METHODOLOGY.md and should keep their
meanings whatever else changes:

| Class | Meaning |
|---|---|
| `.w.correct` | the child said this word |
| `.w.wrong` | they said a different word, and the app is confident about it |
| `.w.skipped` | they left it out (struck through) |
| `.w.unsure` | the app would not judge it — **never** a mistake, so never red |

## What the screens will not do

- **Nothing here can place a call.** The only route that does is
  `POST /api/runs/{id}/approve`, and it refuses a run that was already approved,
  so the button cannot be pressed twice into two rounds of calls.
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

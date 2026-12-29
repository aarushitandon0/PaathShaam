# Paathshaam backend: the teacher says the page, and a child reads it

The whole loop now runs end to end: **she says the page, every consented child
is called and reads, and the next morning she gets a short list.**

Start it and open the teacher's page:

```
cd backend
python -m paathshaam.seed                      # the demo class, Class 3B
uvicorn paathshaam.api:app --reload --port 8000
# then open http://127.0.0.1:8000
```

`/` is the landing page, `/app` is the teacher's own page, and `/demo` is a
shortcut to the demo class's morning list.

Four screens, described in [`../frontend/README.md`](../frontend/README.md):
the class list and its consent calls, say tonight's page, approve it, read the
morning list. Set `PAATHSHAAM_DEMO=1` in `.env` to walk the last three without a
phone ringing - consent is never asked for in demo mode, because a pretend yes
is not a parent's consent.

The command-line tools below are still there, and are the quickest way to check
one piece at a time.

* **She says the page.** `python -m paathshaam.plan_tonight --audio teacher.wav`
  takes one spoken sentence - "Class 3B, Hindi, page 32, aaj shaam saat baje" -
  and prints the class, the page, tonight's passage and the call time, ready for
  her to approve.
* **The page is read off the real textbook.**
  `python -m paathshaam.passage --book "Class 3 Hindi" --page 32` cuts that one
  page out of the official PDF, has Document AI read it, and keeps only the text
  a child reads aloud.
* **The parent is asked first.** `python -m paathshaam.consent_call --child 3
  --webhook-url https://.../call-webhook?token=...` places one consent call: who
  is calling, what the evening call is, that the recording is scored and then
  deleted, and one question. Only the parent's explicit yes sets the flag.
* **The child reads it on a call.** `python -m paathshaam.call_one` places one
  Sarvam Voice Agents call, waits for the webhook, downloads the recording, keeps
  the child's channel, scores it and deletes the audio.

**Before a real call can be placed, read
[`../agent/README.md`](../agent/README.md)** - the agent has to be created in
the Sarvam dashboard, and a phone number needs KYC.

**The consent call is built, and it is its own agent.** `agent/consent_agent.yaml`
is what it says, and it needs its own `SARVAM_CONSENT_AGENT_ID` and
`SARVAM_CONSENT_AGENT_VERSION` in `.env`. A parent's yes reaches the store only
through that call's own webhook: no route, button or demo mode can set the flag.
`python -m paathshaam.seed` still seeds flags for the demo class, so only ever
seed numbers whose owners have agreed in person.

## Install

```
python -m pip install -r backend/requirements.txt
copy .env.example .env        # then put your key from dashboard.sarvam.ai in it
```

`.env` is git-ignored. There are **two** keys, and neither is ever printed,
logged, or written into a report:

- `SARVAM_API_KEY` — the model APIs (Saaras, Bulbul, Mayura, Document AI,
  Sarvam 105B), sent as an `api-subscription-key` header.
- `SARVAM_VOICE_AGENTS_API_KEY` — Voice Agents (the calls, campaigns,
  recordings and analytics), sent as an `X-API-Key` header. A different key
  from a different dashboard; `SARVAM_API_KEY` is used as a fallback when it is
  unset. Sending the model key here is answered with
  `401 "Invalid API key format."`.

No ffmpeg is needed: `soundfile` bundles libsndfile, which reads WAV, FLAC,
OGG, OPUS and MP3. For M4A, AMR or WMA, convert to WAV first.

## The whole evening, joined up

### 1. The class list

```
cd backend
python -m paathshaam.seed
```

That creates **Class 3B** with four children on the four
`PAATHSHAAM_DEMO_PHONE_*` numbers from `.env`. Three are seeded with consent
already given; the fourth is seeded **without** it on purpose, because she is
the one who proves the rule by never appearing on a call list anywhere in the
app. A number that is not in `.env` is seeded as a placeholder with no consent,
so running this with an empty `.env` still gives you a class to click through
and still cannot dial anybody.

Everything about a class lives in one SQLite file (`paathshaam.db`, or
`PAATHSHAAM_DB`): classes, children, consent, runs, readings, word results and
a register page waiting to be checked. **No audio, no transcript and no photo
ever reaches it** - only the passage's own words and what was heard in each
one's place.

#### A real class list: photographing the register

A teacher does not type 38 names and numbers. She photographs one page of the
register she already keeps, and **Document AI Extract** reads it.

Open a class and press **Photograph the register page**. What happens:

1. The photo is posted to Extract as a job - `client.doc_ai.extract(...)`, then
   `get_status` until it stops moving, then `get_results`. The fields come from
   a JSON Schema sent as `schema`, which the docs are explicit must be a **JSON
   string, not a dict**. `mode` is `basic`, which is the mode the docs put
   Indic-script forms in and the cheaper of the two; `auto_orient` is left at
   its default of true, because a register photo is often held sideways.
2. **The photo is deleted**, in a `finally` block, so it goes even when Extract
   fails. Nothing writes it anywhere else and no stored row points back to it.
3. The rows come back on screen for her to check. Two kinds of row are marked:

   | Marked | Why |
   |---|---|
   | the number is not ten digits | `+91`, a leading zero and spaces are taken off first, so "+91 98765 43210" and "09876543210" are one good number. What is left has to be ten digits and start 6-9. |
   | the name came out unclear | **Extract returns a confidence per field** - the one place in Paathshaam where a Sarvam product does - and a name under `PAATHSHAAM_REGISTER_MIN_CONFIDENCE` (0.80) is marked rather than accepted. A field Extract could not find at all comes back `null` with confidence 0, and is reported as missing, never guessed. |

4. She fixes a row by **saying it**: "roll 12, number 98765 43210". Saaras
   writes it down, Sarvam 105B turns it into a row, a column and a value, and
   the screen shows her one line - *"roll 12, Kabir Jadhav: change the parent's
   number from ···4321 to ···3210"*. **Nothing is written until she presses
   Confirm.** A misheard digit is a child called on a stranger's number, so the
   confirmation is not a nicety; the corrected number is held on the server
   under a one-use token and never sent to the browser at all.
5. **Save** turns the checked rows into children - every one of them with
   `consent = 0`. A row still marked is refused rather than saved, or left in
   the draft while the good rows are saved. Nothing added this way can be
   dialled until that child's own parent says yes on a consent call.

`samples/class_register_sample.png` is a made-up register page to try it on,
drawn with one nine-digit number and one faint name so both marks appear.

#### Asking the parents: the consent call

Nothing may be dialled for a child until their parent has said yes on a call of
their own, and that call is a **second agent**, built from
[`../agent/consent_agent.yaml`](../agent/consent_agent.yaml). It says who is
calling - the teacher's name and the school's name - explains in two sentences
that the child will get a call at seven in the evening to read a page aloud and
that the recording is scored and then deleted, and asks one question.

From her page: open a class and press **Ask for consent**, for one child or for
everyone who has not answered. From the command line:

```
cd backend
python -m paathshaam.consent_call --class-id 1 --dry-run
python -m paathshaam.consent_call --child 3 --webhook-url "https://something.trycloudflare.com/call-webhook?token=YOURTOKEN"
```

The rule, and it is the whole module:

| What came back | What is recorded |
|---|---|
| the agent's `consent` output variable is `yes`, or the parent clearly said yes | consent, with the date and time |
| `no`, or a clear no in the call | no consent; an older yes is taken away |
| `unclear`, no answer to the question, a bad line | **nothing changes** - a child who had consent keeps it, a child who did not still does not |
| nobody answered, the line was busy, the call failed | nothing changes; she can ask again |
| anyone says "stop", on this call or any later one | every child on that number is stopped for good, and no route puts them back |

Three things worth knowing:

- **Nothing is recorded when the call is placed.** The flag waits for the
  parent's own answer at the webhook, so a consent call without a reachable
  webhook is refused rather than placed: a question asked and thrown away is a
  family asked twice.
- **Demo mode never asks.** The buttons are off and the route answers 409. A
  simulated yes is not consent.
- **There is no "press 1".** Sarvam's docs say DTMF keypad input "is planned"
  and no webhook field reports a keypress, so the consent call is a spoken yes
  or no only.

### 2. Her page

```
uvicorn paathshaam.api:app --reload --port 8000
```

| Route | What it is |
|---|---|
| `GET /` | the four screens, served from `../frontend` |
| `POST /api/classes/{id}/register` | she photographed the register page; Document AI reads it and **the photo is deleted at once** |
| `GET /api/classes/{id}/register` | the register page she is part way through checking |
| `POST /api/register/{id}/rows/{n}` | correct one row by typing it |
| `POST /api/register/{id}/fix/voice` | correct one row by saying it; **nothing changes yet** |
| `POST /api/register/{id}/fix/confirm` | she read the change back and agreed; now it is written |
| `POST /api/register/{id}/save` | the checked rows become children, **every one with no consent** |
| `POST /api/auth/signup` | a new teacher's account; the password is bcrypt-hashed and never stored |
| `POST /api/auth/signin` | sign in; sets the session cookie |
| `POST /api/auth/signout` | sign out; the session row is deleted |
| `GET /api/auth/me` | who is signed in, and her profile |
| `GET`/`POST /api/teacher/profile` | her name, school, classes, language and usual call time |
| `POST /api/classes/{id}/books` | she uploads the class's textbook PDF, or a photograph of one page |
| `GET /api/classes/{id}/books` | that class's shelf |
| `GET /api/books/{id}/page-view` | the page itself, to show beside the text |
| `POST /api/understand` | she typed the sentence; this only **fills in the form**, and reads no page |
| `POST /api/understand/voice` | she pressed the microphone; Saaras writes it down and the audio is deleted at once |
| `POST /api/reading` | the form: this class, this book, this page. Reads that one page and saves an **unconfirmed** draft |
| `POST /api/runs/{id}/confirm` | she has read the page beside the text: **the safety step**. Only confirmed text is ever called or scored |
| `GET /api/classes/{id}/children` | the class list, with each child's consent state |
| `POST /api/children/{id}/consent-call` | ask one parent for consent; their phone rings now |
| `POST /api/classes/{id}/consent-calls` | ask everyone in the class who has not answered yet |
| `GET /api/runs/{id}` | the approval screen: page, time, and exactly who will be called |
| `POST /api/runs/{id}/approve` | **the only route in the app that places a call** |
| `GET /api/runs/{id}/report` | the morning list, needs-help first |
| `GET /api/runs/{id}/children/{child_id}` | one child's page, word by word |
| `POST /call-webhook` | Sarvam posts each finished call here, consent calls included. **Every request must carry `PAATHSHAAM_WEBHOOK_TOKEN`**, and with no token set it accepts nothing at all |
| `GET /api/settings` | demo mode, and what `.env` is still missing |

Planning a sentence writes a **draft** run. A draft has called nobody. Two locks
stand between it and a ringing phone:

1. `POST /approve` **refuses a run that was already approved**, so the button
   cannot be pressed twice into two rounds of calls to the same families.
2. Every number comes from `store.children_to_call`, which filters on consent in
   SQL *and* again in Python, and every reading row is opened through
   `store.start_reading`, which checks consent a third time. There is no code
   path from a number without consent to a telephone.

### 3. Tonight's calls

On Approve, one **Sarvam campaign** is created for the class with one **cohort**
holding its consented children, so Sarvam handles the dialling rate and the
retries for a busy or unanswered line, and starts the campaign itself at the
teacher's time. `{"mode": "instant"}` on the approve call forces the older loop
of instant outbound calls instead, for a workspace where campaigns are not
enabled - those go out immediately and are not retried. The dashboard steps a
campaign needs are in [`../agent/README.md`](../agent/README.md).

As each call finishes, Sarvam posts it to `/call-webhook`, and in the background
the app downloads the stitched stereo recording, keeps the caller's channel,
scores it with the existing engine, saves the scores and word results, and
**deletes every copy of the audio**.

**Approving after the planned time.** A campaign is created in `scheduled`
status and starts itself when `start_timestamp` is reached - there is no
documented "start now" - so approving a 7 pm run at 7:05 would create a campaign
that has already missed its start. Nothing is created: `POST /approve` answers
**409 with a choice** (`code: "start_time_passed"`), the run stays a draft, and
she sends it again as `{"when": "now"}` or `{"when": "19:30"}`. Her screen shows
those as two buttons. A start outside the 18:00-20:30 window a school may call in
is allowed but noted, because Sarvam will hold the calls until the window opens.

A campaign payload is not an instant-outbound one, and the difference matters:
it carries `next_action_status`, which says whether Sarvam is going to try this
family again. While it does, the child is left **still waiting** rather than
written off, so the teacher never reads "nobody answered" at 7:05 for a call
that connects at 7:30.

### 4. The morning list

One row per child, sorted so the child to sit with first is at the top:

| Status | What it means |
|---|---|
| **needs help** | read, and below the target or over the error share. Slowest reader first. |
| **unsure, listen again** | read, but more than 35% of the page was unsure - a bad line or a quiet child. Not a verdict. |
| **didn't pick up** | no reading tonight, and no retry still to come. |
| **on track** | read at or above the target. |
| **still waiting** | the evening is not over for this child yet. |

The words to practise are the wrong and skipped words, most often missed first.
**An unsure word is never in that list**: it was never a mistake. Tapping a
child opens tonight's page with every word green, red, grey or struck through,
exactly as the scoring engine marked it.

Each row also carries what the call itself did about the hard words, which is
three lists and only one of them asks anything of her:

| On the row | What it means |
|---|---|
| **practised on the call** | the words last night's call said and had the child repeat, at most `max_practice_on_call` of them |
| **improved after practice** | practised on an earlier evening, and read correctly on a reading since |
| **help hasn't worked yet** | practised on at least `practice_alert_evenings` separate evenings and still being read wrong, named exactly |

`followup.py` holds all three, and the alert rule is pure and unit tested. An
**unsure** reading never puts a word in the third list: the same rule that keeps
a child from being marked wrong keeps them off the alert list.

### 5. Demo mode

```
# in .env
PAATHSHAAM_DEMO=1
```

Runs the whole flow with no phone: the same consent filter, the same approval
gate, the same store, the same screens. Only the two things that touch the
outside world are swapped.

* **No call is placed.** `DemoScheduler` never builds a Voice Agents request at
  all, so there is no number to get wrong.
* **The reading comes from a file, not a phone.** Drop a recording at
  `recordings/demo/<child>.wav` - `aarav.wav`, `diya.mp3` - and it is scored by
  the **real** engine: real Saaras, real alignment, real words correct per
  minute. That is the honest demo, and it needs `SARVAM_API_KEY`. With no
  recording, a **simulated** reading is made up from the page itself so the
  screens have something to show with no key at all.

**What demo mode does not replace is the Sarvam key.** It swaps out the
*telephone*, which is the thing a KYC approval holds up - planning still goes
through the real Saaras, the real Sarvam 105B and the real Document AI, so
Every route under `/api/` needs a signed-in teacher, bar the four
`/api/auth/` ones and `/call-webhook`, which carries Sarvam's own token
instead. A teacher only ever sees her own classes and children.

`POST /api/reading` needs `SARVAM_API_KEY` like any other run. With no key at all
the screens still load and a run planned earlier still reports, but a new
sentence cannot be understood and the page says so.

Nothing in demo mode can produce a row that looks like a real call. Every demo
reading is stored with its `source`, the run carries `demo = 1`, every screen
carries the banner, and each simulated row carries its own `simulated` tag. A
simulated page always contains at least one **unsure** word, because that
fairness rule is the thing worth demonstrating.

Demo mode also stands in for the printed page: with no textbook PDF on the shelf
it falls back to a sample passage from `../samples` and says so on the approval
screen in those words. A real run refuses instead - it never reads a sample to a
class and calls it page 32.

## Making the webhook reachable: a tunnel

Sarvam posts every finished call to a URL it has to be able to reach, and the
only way to be reachable from a laptop is a tunnel. Two settings in `.env`:

```
# one terminal: a public address for http://localhost:8000
cloudflared tunnel --url http://localhost:8000
# or
ngrok http 8000
```

Each prints an `https://...` address. Put it in `.env` with a token of your own:

```
PAATHSHAAM_WEBHOOK_BASE=https://something.trycloudflare.com
PAATHSHAAM_WEBHOOK_TOKEN=a-long-random-string-you-invented
```

`PAATHSHAAM_WEBHOOK_BASE` is the base only - no path, no trailing slash. The app
builds `.../call-webhook?token=...` from the two and hands that to Sarvam.

**The token is required, not optional.** `/call-webhook` checks every request
against it, in the query string or in an `X-Paathshaam-Token` header, and with
no token set it refuses everything with a 503 rather than accepting anything.
Sarvam documents `Sarvam-Signature` only for *stored* webhook configs and states
that an inline `url` delivery is not signed, so this token is the only check
there is - and the endpoint is a public address that writes into children's
results. Generate one with:

```
python -c "import secrets; print(secrets.token_urlsafe(24))"
```

`GET /api/settings` lists whatever is still missing, in the same words the
teacher's page shows her. A free cloudflared address changes every time the
tunnel restarts, so update `PAATHSHAAM_WEBHOOK_BASE` each time - a campaign
created with yesterday's address reports to nothing, and every reading stays
"still waiting".

## Tonight's page, from her one sentence

Put the textbook PDFs in [`../textbooks`](../textbooks/README.md) and describe
them in `textbooks.json` first - that README says how to download the real NCERT
Class 3 Hindi book and how page numbers are handled.

```
cd backend
python -m paathshaam.plan_tonight --audio ../samples/teacher-class3b.wav
python -m paathshaam.plan_tonight --text "Class 3B, Hindi, page 32, aaj shaam saat baje"
```

`--text` skips Saaras, which is the quick way to try a phrasing. It prints:

```
She said: "Class 3B, Hindi, page 32, aaj shaam saat baje"

Class:    Class 3B
Subject:  Hindi
Page:     32
Calls at: 7:00 pm on 26 Dec 2026

Class 3 Hindi (Rimjhim)
printed page 32  ·  PDF page 32  ·  hi-IN  ·  parsed just now

Title on the page: बाग में

आरव रोज़ शाम को बाग में जाता है। वहाँ बहुत सारे पेड़ हैं।

13 words for the child to read.
```

If she leaves out the time it is 7 pm today; if she leaves out the page or the
class, it says which one it could not hear instead of guessing.

| Flag | What it does |
|---|---|
| `--text "..."` | the sentence as text, instead of a recording |
| `--language hi-IN` | the language she spoke (default: let Saaras detect it) |
| `--show-dropped` | also list what was left out of the passage, and why |
| `--keep-titles` | keep the page's heading in the passage |
| `--refresh` | parse the page again even if it is cached |
| `--json plan.json` | write the whole plan out |

## Read one printed page

```
cd backend
python -m paathshaam.passage --book "Class 3 Hindi" --page 32 --show-dropped
python -m paathshaam.passage --class 3 --subject Hindi --page 32
```

Each extracted page is cached under `textbooks/.cache/<book>/page-0032.json`,
keyed by the SHA-256 of that one page, so the same page is never parsed - or
paid for - twice, and replacing the PDF invalidates its own cache.

| Flag | What it does |
|---|---|
| `--pdf-page 5` | use this PDF page instead of working it out from `--page` |
| `--digital-text` | read the PDF's own text layer instead of running OCR |
| `--no-cache` | neither read nor write the page cache |
| `--textbooks dir/` | a different textbooks folder |

### What is dropped, and why

Document AI returns every region of the page with a layout tag, and only some of
them are reading text:

| Dropped | How it is spotted |
|---|---|
| The running header, the footer, footnotes | `layout_tag` is `header`, `footer`, `footnote`, `folio` |
| The page number | `layout_tag` is `page-number`, or the block is just a number |
| Pictures, captions, tables, formulas | `layout_tag` is `image`, `image-caption`, `table`, `formula`, ... |
| The exercises | a short block begins with "अभ्यास", "स्वाध्याय", "प्रश्न", "शब्दार्थ", "Exercise", "New words"... - and then everything after it |
| The chapter title | `layout_tag` is a heading. Reported separately, so a child who starts at the story is not marked down for skipping it. `--keep-titles` puts it back |

A sentence inside the story that merely *starts* with an exercise word is kept:
a marker only ends the passage when it heads a short block or a heading.

## Place one reading call

Set up the dashboard and `.env` as [`../agent/README.md`](../agent/README.md)
says, start a tunnel so Sarvam can reach the webhook, then:

```
cd backend
python -m paathshaam.call_one     --phone +91XXXXXXXXXX --child "Aarav" --page 32     --passage ../samples/hindi_class3_baag.txt     --webhook-url https://something.trycloudflare.com
```

Useful flags:

| Flag | What it does |
|---|---|
| `--interaction-id 20261225/9f1c...` | score a call that already happened, when a webhook was missed |
| `--recording call.wav` | score a stereo recording on disk, without spending a call |
| `--teacher`, `--school` | the names the agent reads out |
| `--wait 420` | seconds to wait for the call to finish |
| `--port 8787`, `--host` | where the local webhook listens |
| `--keep-audio` | do not delete the recording (it holds a child's voice) |

Without `--webhook-url` the script waits, then looks the attempt up in the
Analytics interactions list instead, matching on `job_id`. That works, but it is
slower and cannot tell an unanswered call from one whose recording is not ready,
so a tunnel is better.

The webhook can also be run on its own:

```
uvicorn paathshaam.call_webhook:app --port 8787
```

## Score one recording

```
cd backend
python -m paathshaam.score --audio ../recordings/aarav.wav \
    --passage ../samples/hindi_class3_baag.txt --lang hi-IN
```

It prints the page with each word in green (correct), red (wrong), grey
(unsure) or struck through (skipped), then the words correct per minute and the
counts, and writes the full JSON next to the audio file.

Useful flags:

| Flag | What it does |
|---|---|
| `--json path.json` | write the report somewhere else |
| `--work-dir dir/` | keep the converted 8 kHz audio and the chunks instead of deleting them |
| `--telephone-filter` | also apply the 300-3400 Hz band-pass of a real line, the harsher test |
| `--wcpm-target 45` | change the speed at which a child is flagged (default 60, NIPUN Bharat's Class 3 goal) |
| `--max-error-rate 0.15` | change the share of wrong words at which a child is flagged |
| `--no-colour` | plain text |

On Windows, if Devanagari shows as boxes, use Windows Terminal rather than the
old console host; the CLI already forces UTF-8 output.

## Test

```
cd backend
python -m pytest
```

All 542 tests run with **no API key, no recordings, no textbook PDF and no
phone line**: the alignment, words-per-minute, normalisation and report tests
use hand-made transcripts, the audio and channel-split tests generate their own
two-tone stereo "calls", the webhook tests post the payloads from Sarvam's own
docs, the passage tests build a real PDF with pypdf and answer with the block
shapes from the Parse docs, the register tests answer with the `result` and
`annotations` shapes from the Extract response-format docs, the consent, approval, late-approval, ordering and
demo-mode tests run against an in-memory SQLite database with a fake scheduler
that records the numbers it was asked to dial and dials nothing, and the Saaras, Document AI,
Sarvam 105B and Voice Agents tests all use fake clients.

What the fakes cannot measure is how well Sarvam 105B actually hears
"aaj shaam saat baje", or how well Document AI reads a real Devanagari textbook
page or a handwritten register. Both need a key, and `plan_tonight --text` and `passage --show-dropped`
are there to check them by hand.

## How a reading is scored

```
call -> stereo recording -> caller's channel only, cut where the agent
                            speaks again after the reading   <- practice.py
     -> 8 kHz mono
     -> Saaras verbatim + word timestamps + keyterms
        (one batch job over 30s, else one synchronous request)
     -> one script -> align against the page -> status per word
     -> words correct per minute -> needs help
     -> judge the words practised on earlier evenings  <- followup.py
     -> store what this call practised                <- followup.py
     -> delete the audio
```

The cut is the one new stage. A recording now holds the reading **and** the
practice at the end of the call, and only the reading may be scored; the join is
found on the agent's own channel, where the reading is a longer silence than
anything else on the call. See METHODOLOGY.md, "Cutting the reading off the
practice". A recording with no such silence - a mono one, or a call with no
reading in it - is scored whole with a note saying so.

| Module | Job |
|---|---|
| `audio.py` | caller-channel split, 8 kHz mono conversion, silence detection, chunking, per-word clarity |
| `practice.py` | where the reading ends and the practice begins, and reading the agent's `practised_words` back off a webhook |
| `followup.py` | whether a practised word came right on a later reading, and the teacher's alert rule |
| `transcribe.py` | synchronous Saaras calls, keyterm selection, merging chunks onto one timeline |
| `transcribe_batch.py` | the Saaras Batch API: one job for a whole reading, the default over 30s |
| `normalize.py` | script detection, transliteration, case and punctuation folding |
| `align.py` | Needleman-Wunsch alignment and the per-word verdict |
| `fluency.py` | words correct per minute, error rate, the needs-help flag |
| `scoring.py` | wires the stages together and picks the Saaras route |
| `score.py` | the scoring CLI |
| `voice_agent.py` | placing an instant outbound call, reading its webhook, fetching the recording |
| `call_webhook.py` | the local endpoint Sarvam posts a finished call to |
| `call_one.py` | the one-call CLI: call, score, print, delete |
| `textbooks.py` | the shelf: which PDF is Class 3 Hindi, and where printed page 32 is in it |
| `doc_ai.py` | cutting one page out of the PDF, and the Document AI Parse job |
| `passage_clean.py` | keeping only the text a child reads: no furniture, captions or exercises |
| `passage.py` | the passage CLI, and the page cache |
| `understand.py` | Saaras plus Sarvam 105B: one spoken sentence into a class, page and time |
| `plan_tonight.py` | the CLI that chains all of it into the screen she approves |
| `consent.py` | what the parent actually said: only an explicit yes is consent |
| `consent_call.py` | the consent agent, placing the call, and writing the answer down |
| `register.py` | the class register photo: the Document AI Extract job, the per-field confidences, and the checks that mark a row |
| `register_fix.py` | fixing one register row by saying it: Saaras, Sarvam 105B, and the confirm-before-writing rule |
| `store.py` | the SQLite store, and the consent rule every call goes through |
| `seed.py` | the demo class, Class 3B |
| `tonight.py` | one sentence into a draft run, ready for her to approve |
| `campaign.py` | Sarvam campaigns and cohorts: one campaign per class per evening |
| `calls.py` | the approval gate, the two schedulers, and scoring what comes back |
| `demo.py` | demo mode: no phone, and a reading from a file or made up from the page |
| `report.py` | the morning list: the five statuses, the ordering, the words to practise |
| `api.py` | the FastAPI app behind the three screens, and the call webhook |

### Why a batch job for a whole reading

A synchronous Saaras request takes 30 seconds of audio at most, and a child
reading a textbook page takes a minute or more. The Batch API takes the whole
recording in one job (up to two hours) and returns word timestamps "on the full
file's timeline", so there are no chunk offsets to splice and no words cut in
half at a chunk boundary to forgive. Verbatim mode, keyterms and
`timestamp_granularity="word"` all work there, so nothing is given up. The
synchronous split-at-pauses route is still used for readings that already fit in
one request, and as the fallback when a batch job fails.

## The "unsure" rule, and why it is not what the plan assumed

METHODOLOGY.md assumed Saaras returns a confidence per word. **It does not.**
The documented response carries only `text`, `start` and `end` per word; the
only confidence-like field is `language_probability`, which is about the
detected language, not the transcript. So "unsure" is decided from three
signals the engine can actually measure:

1. **How close the words are.** A near miss (similarity between
   `unsure_similarity` and `correct_similarity`) is unsure, never wrong.
2. **One letter away.** A short word loses half its similarity to a single
   letter, so anything within `unsure_max_edit_distance` letters of the printed
   word is unsure whatever the similarity says.
3. **How clear the audio was.** Each word's audio is measured against this
   call's own noise floor; below `min_clarity_db` the app does not judge it.
   Words at a cut made without a pause, words with no timestamp, and gaps next
   to either, are unsure too.

Unsure words are left out of both halves of the accuracy fraction, so they
neither help nor hurt the child. A correct word read over bad audio stays
correct: the rule only ever protects.

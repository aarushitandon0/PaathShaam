# Paathshaam backend: the teacher says the page, and a child reads it

Build steps 1, 2 and the first half of 3.

* **She says the page.** `python -m paathshaam.plan_tonight --audio teacher.wav`
  takes one spoken sentence - "Class 3B, Hindi, page 32, aaj shaam saat baje" -
  and prints the class, the page, tonight's passage and the call time, ready for
  her to approve.
* **The page is read off the real textbook.**
  `python -m paathshaam.passage --book "Class 3 Hindi" --page 32` cuts that one
  page out of the official PDF, has Document AI read it, and keeps only the text
  a child reads aloud.
* **The child reads it on a call.** `python -m paathshaam.call_one` places one
  Sarvam Voice Agents call, waits for the webhook, downloads the recording, keeps
  the child's channel, scores it and deletes the audio.

No teacher's page UI and no consent flow yet. **Before a call can be placed,
read [`../agent/README.md`](../agent/README.md)** - the agent has to be created
in the Sarvam dashboard, and a phone number needs KYC.

## Install

```
python -m pip install -r backend/requirements.txt
copy .env.example .env        # then put your key from dashboard.sarvam.ai in it
```

`.env` is git-ignored. The key is read from `SARVAM_API_KEY` and is never
printed, logged, or written into a report.

No ffmpeg is needed: `soundfile` bundles libsndfile, which reads WAV, FLAC,
OGG, OPUS and MP3. For M4A, AMR or WMA, convert to WAV first.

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

All 332 tests run with **no API key, no recordings, no textbook PDF and no
phone line**: the alignment, words-per-minute, normalisation and report tests
use hand-made transcripts, the audio and channel-split tests generate their own
two-tone stereo "calls", the webhook tests post the payloads from Sarvam's own
docs, the passage tests build a real PDF with pypdf and answer with the block
shapes from the Parse docs, and the Saaras, Document AI, Sarvam 105B and Voice
Agents tests all use fake clients.

What the fakes cannot measure is how well Sarvam 105B actually hears
"aaj shaam saat baje", or how well Document AI reads a real Devanagari textbook
page. Both need a key, and `plan_tonight --text` and `passage --show-dropped`
are there to check them by hand.

## How a reading is scored

```
call -> stereo recording -> caller's channel only -> 8 kHz mono
     -> Saaras verbatim + word timestamps + keyterms
        (one batch job over 30s, else one synchronous request)
     -> one script -> align against the page -> status per word
     -> words correct per minute -> needs help -> delete the audio
```

| Module | Job |
|---|---|
| `audio.py` | caller-channel split, 8 kHz mono conversion, silence detection, chunking, per-word clarity |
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
| `api.py` | FastAPI app, health check only so far |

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

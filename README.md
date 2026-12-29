<div align="center">

# पाठशाम · Paathshaam

**An AI reading assistant that works like a second teacher. It hears every child in a class read their textbook page aloud each evening, reads the hard words back with them, asks whether they understood the page — and tells the teacher the next morning only about the children that did not help.**

Built for the Sarvam AI Year-End Hackathon 2026, in the *Read More Books* track.

<!-- Animated, and drawn by docs/make_hero.py. If you are reading this in an
     editor that shows no picture, open docs/images/hero.svg in a browser. -->
![A street of small houses at dusk: the sky darkens, the clock reaches seven, and one window after another lights up as each child's home gets the evening reading call](docs/images/hero.svg)

**[▶ Watch the film](https://youtu.be/R0TmiFsMqq4)** · **[▶ Live demo](https://paath-shaam-sh.vercel.app/)**

The film is the whole idea end to end: she says the page, the calls go out at the time she picked, a child reads, the voice practises a word with them, and the list is waiting in the morning. The live demo is the whole teacher flow with a made-up class, no backend and no calls placed.

It opens on the landing page. Press **Sign in** — in the top bar, or *Try the teacher demo* under the first sentence — and **sign in as** `demo@paathshaam.app` **/** `paathshaam-demo`, a demo account on a demo site. The login is filled in for you; press *Sign in*. It is public on purpose, so never type a real password into it.

</div>

In a government school class of 38 children, most children read aloud to their teacher only a few times a year. Paathshaam calls every child's home at a time the teacher picks, so each child reads that day's page aloud on an ordinary phone call. The teacher does nothing but say the page once and read a short list the next morning.

Three things happen on each call, and only the last one ever reaches her:

1. **The child reads**, into a silence the voice never interrupts.
2. **The call helps.** It praises the child by name, then practises up to three of the words they stumbled over — it says each word slowly, the child repeats it once, and it praises them whatever they say.
3. **The call asks.** Two short questions about the page, one at a time, kindly, to find out whether any of it reached them. A child who does not know is told the answer warmly and the call moves on.

Nothing ever tells a child a word or an answer was wrong, and nothing gives a score. The teacher is interrupted only where the help did not work: a word still read wrong after two evenings of practice, or a story the reading has not reached for two evenings running.

---

## See it move

Recorded from the running app, not mock-ups. Every name is made up.

| The evening begins | The child reads |
|---|---|
| ![38 windows light up one by one as each home is called](docs/images/landing-evening.gif) | ![the child's voice becoming words on the textbook page, each one marked](docs/images/landing-reading.gif) |
| The clock moves and each of the 38 windows lights as that home gets its call. | Saaras writes down what the child actually said, and every word lands on the printed page marked correct, wrong, skipped or unsure. |

| The morning list |
|---|
| ![the notebook page sliding up, with a red pen circling each wrong word](docs/images/landing-morning.gif) |
| The next morning the list is already waiting, slowest reader at the top, red pen round the words to practise. |

### Walking through it

The [live demo](https://paath-shaam-sh.vercel.app/) **opens on the landing page** — what this is and why it exists. Both of its *Sign in* buttons go to [the sign-in](https://paath-shaam-sh.vercel.app/login); sign in with the demo account above and you are on Sunita's own page. From there it is six screens, in the order she meets them:

| | Screen | What to look at |
|---|---|---|
| 1 | **Sign in** | The demo account, printed and filled in. Nothing else is accepted. |
| 2 | **Her page** — *Your details* | Her name, her school and her call time. These are what the call says out loud. |
| 3 | **Her page** — *Tonight's reading* | The textbook she uploaded once (*Class 3 Hindi, Veena*, pages 114–121), and the page she picks: **115**, the farmer and the bear. |
| 4 | **Check the page** | Document AI's own eight blocks beside the text — two kept, six dropped, each saying why. Parse tagged the story's first sentence as a *headline*, so the cleanup dropped it; the teacher has put it back, and the text is marked *edited from what was read*. Below it, **the two questions** Sarvam 105B wrote from the text she confirmed, editable. |
| 5 | **Check and approve** | Three children will be called, one will not, and it says which and why. |
| 6 | **This morning** | Three rows, worst first. Aarav needs help: words still wrong after two evenings of practice, and *didn't follow it* two evenings running. Open a row for the page word by word, and for each question with the one-line reason behind its mark. |

Every screen's data came from running the real pipeline in demo mode — the real planner, the real Document AI cleanup, the real consent filter, the real scorer, the real alert rules — written out as JSON by `backend/paathshaam/export_demo.py`. No call is placed and nothing is recorded; every button that would call a family, ask for consent or record a microphone stays where it is and says what it would have done instead.

Two things in it are saved rather than live, and both say so on screen: the **Document AI result** for page 115 (`samples/doc_ai/page-0115.json`) and the **two questions** (`questions-0115.json`). Both came off real calls and were saved so the demo rebuilds with no API key and without the textbook PDF, which is not ours to redistribute.

> **[The film](https://youtu.be/R0TmiFsMqq4)** shows the evening as the family meets it. It is an illustrated film, not a recording of a real call — nothing in it, and nothing in this repository, is a real child or a real family's phone. What the real calls on 29 December did prove is written up in [testing on real calls](#testing-on-real-calls), and the rest in [what is real and what is simulated](#what-is-real-and-what-is-simulated).

---

## Why this matters now

2026-27 is the year by which NIPUN Bharat aims for every child in India to read by Class 3. In ASER 2024, only **23.4%** of Class 3 children in government schools could read a Class 2 text, and UDISE+ 2025-26 counts **1,00,843 single-teacher schools**.

The tools that exist today still work one child at a time. Wadhwani AI's oral reading assessment has reached 12.5 million students, but each child still reads into the teacher's own phone during school hours, so her time remains the limit. Paathshaam moves the reading to the evening at home, where it costs her nothing. All the numbers are sourced in [STORY.md](STORY.md#sources).

**Why a phone call, not an app.** About 85.5% of Indian households own a smartphone (NSO, May 2025), but only about 48% of rural women own any mobile phone (Business Standard, May 2025) — the phone at home is often with the father during the day, or is a basic phone. Paathshaam never asks a parent or child to own a smartphone, install an app, open a link, use WhatsApp or read anything. They answer a phone call.

---

## How it works

**1. The teacher says the page.** She presses one button and speaks a sentence — *"Class 3B, Hindi, page 115, aaj shaam saat baje."* Sarvam 105B turns it into a class, a page and a time; Document AI pulls that page from the textbook PDF. She is shown **the page itself beside the text**, corrects any word, and confirms it. Only confirmed text is ever read to a child or scored against.

**2. The two questions are written.** Confirming is also what produces them: Sarvam 105B writes one *what happened* question and one *why* question from the confirmed text, each with the answer the page gives. She reads both on that same screen and can correct or delete either. A question is never written from text nobody has read.

**3. Every child is called and reads.** A Voice Agents campaign calls each consented family at her chosen time. A Bulbul voice greets the parent in their own language, asks for the child, then stays quiet while the page is read. Sarvam handles the dialling rate and retries busy or unanswered lines.

**4. The call helps, then asks.** It praises the child, practises up to three hard words against tonight's page — which it has as an input variable — and then asks the two questions. If the child read a page on an earlier evening, the call **opens** with one question about that story, before today's reading.

**5. The morning list.** The recording is cut first: the agent's own channel says where it starts speaking again after the reading, and only what comes before that is scored. Everything after it — the praise, the practice, the answers — is not reading and is never aligned against the page. The reading goes to Saaras in verbatim mode with word timestamps; every word is marked correct, wrong, skipped or unsure, with words correct per minute against NIPUN Bharat's 60-a-minute Class 3 goal. The answers are marked separately, against the call's original-language transcript. **The recording is deleted as soon as it is scored.**

**Setting up a class takes two steps, once.** She photographs her class register and Document AI reads each name and number, which she corrects by speaking (*"roll 12, number 98765 43210"*). Then each family gets one short consent call, and only a parent's clear spoken yes ever puts a child on a call list.

### What reaches her, and what she does about it

Five things per child. Only two of them ask anything of her.

| On her morning page | What it means | What she does |
|---|---|---|
| **practised on the call** | The call said these words, the child repeated each one, and it praised them. At most three a night. | Nothing. |
| **improved after practice** | Practised on an earlier evening, read correctly since. | Nothing — this is the part that never became her problem. |
| **understood today** | What the child made of tonight's two questions: understood, partly, not, or unsure. | Nothing, unless it is two evenings running. |
| **remembered after 1 day / 3 days** | Whether an earlier story is still there. | Nothing — it is context for the row above. |
| **help hasn't worked yet** | A word practised on two separate evenings and still read wrong, named exactly. Or a child the reading has not reached for two evenings the app could judge. | Sit with this child, on that word or on the story itself. |

### The rule the whole thing is built around

**A child is never marked down on something the app might have misheard.** Phone audio is 8 kHz and children's voices are hard to transcribe, so a near miss, a word one letter from the printed word, and anything spoken while the audio was not clearly above the call's own noise floor are all marked **unsure** — shown in grey and left out of the accuracy count entirely, so they neither help nor hurt. The same rule carries into the questions: an answer the app could not hear is *unsure*, **never** *not*, and can never on its own put a child in front of the teacher.

The same rule is why the printed page and the transcript are put into one form before anything is compared: one script, one case, no punctuation, and the two Devanagari nasal marks a printer and a recogniser swap freely folded into one, so गेहूँ on the page and गेहूं in the transcript are one word. Real calls found that one: see [a printer's nasal mark](#a-printers-nasal-mark-was-marking-correct-reading-unsure). [METHODOLOGY.md](METHODOLOGY.md) has the scoring in full.

---

## Languages

Ten Indian languages — Hindi, Marathi, Bengali, Tamil, Telugu, Kannada, Malayalam, Gujarati, Punjabi, Odia — plus English. The call greets the family in their own language, Saaras transcribes in the language of the textbook, and Mayura puts transcript and page into the same script before comparing, so a word is never marked wrong only for coming back in another script. The questions are asked in the language of the call; **an answer in any language, or a mix of them, counts the same.** Testing so far has used Hindi passages.

---

## How Sarvam is used

| Product | What it does in Paathshaam | Where |
|---|---|---|
| **Voice Agents** — campaigns, instant outbound, consent calls | Calls a whole class in one evening, with Sarvam managing the dialling rate and retries; one short consent call per family where only an explicit spoken yes counts | [`campaign.py`](backend/paathshaam/campaign.py), [`calls.py`](backend/paathshaam/calls.py), [`consent_call.py`](backend/paathshaam/consent_call.py) |
| **Voice Agents** — recordings | The stereo recording with the caller on its own channel, so only the child's side is scored | [`voice_agent.py`](backend/paathshaam/voice_agent.py), [`audio.py`](backend/paathshaam/audio.py) |
| **Voice Agents** — transcripts | The turn-by-turn transcript **in the call's own language**, which is what the answers are marked against | [`voice_agent.py`](backend/paathshaam/voice_agent.py), [`comprehension.py`](backend/paathshaam/comprehension.py) |
| **Voice Agents** — agent variables | Hands the agent tonight's page, the two questions and the recall question; reads back the words it practised and its own marks | [`practice.py`](backend/paathshaam/practice.py), [`agent/reading_agent.yaml`](agent/reading_agent.yaml) |
| **Saaras** — batch, verbatim, word timestamps | Writes down the child's reading exactly as spoken, with a time on every word | [`transcribe_batch.py`](backend/paathshaam/transcribe_batch.py) |
| **Saaras** — synchronous | Hears the teacher's own sentence and her spoken register corrections | [`understand.py`](backend/paathshaam/understand.py), [`register_fix.py`](backend/paathshaam/register_fix.py) |
| **Bulbul V4** | A friendly voice in the family's language, on every call | [`agent/reading_agent.yaml`](agent/reading_agent.yaml) |
| **Document AI** — Parse | Reads tonight's page out of the textbook PDF | [`doc_ai.py`](backend/paathshaam/doc_ai.py), [`passage.py`](backend/paathshaam/passage.py) |
| **Document AI** — Extract | Reads names and parents' numbers off a photo of the class register | [`register.py`](backend/paathshaam/register.py) |
| **Mayura** | Puts transcript and printed page into one script before comparing; the same step then folds the nasal marks a printer and a recogniser swap, in pure Python with no call | [`normalize.py`](backend/paathshaam/normalize.py) |
| **Sarvam 105B** | Turns *"Class 3B, page 32"* into a class and page; **writes the two questions** from the confirmed page | [`understand.py`](backend/paathshaam/understand.py), [`questions.py`](backend/paathshaam/questions.py) |

---

## How it is put together

One FastAPI app, one SQLite file, and a handful of screens with no build step. Everything outside that box is a Sarvam product or the family's own telephone.

```
frontend/              the teacher's screens — plain HTML, CSS and JS
backend/paathshaam/
  api.py               the one backend; every /api/ route needs her session
  tonight.py           plan an evening: class, book, page, time
  questions.py         Sarvam 105B writes the two questions, and they are checked
  calls.py             the approval gate, the schedulers, scoring what comes back
  practice.py          cut the reading off everything after it; pick hard words
  comprehension.py     mark the answers; the recall schedule; the alert rule
  scoring.py align.py  transcript → words lined up against the page → verdicts
  report.py            the morning list, needs-help first
  store.py             SQLite: classes, children, consent, readings, questions
agent/                 what each voice agent says, as YAML
```

Two rules live in `store.py` rather than in the API, so no route, script or background task can get round them: **a number without consent is never dialled**, and **a page no teacher has confirmed is never called on or questioned about**.

[`backend/README.md`](backend/README.md) is the full developer guide, with a command-line tool for each part of the loop.

---

## Testing on a planted-mistake reading

The engine had been tested on hand-written transcripts and on audio whose mistakes nobody wrote down first. So one labelled test reading was made where the answer key came **before** the audio: four mistakes written down, the reading produced to contain exactly those, and the engine marked against the key with nothing tuned to make it pass.

Bulbul (`bulbul:v4-flash`, `chhavi_hi_kids`, pace 0.8) reads a corrupted copy of `samples/hindi_class3_baag.txt` at 8 kHz mono, pitched up 12%, with two seconds of room tone spliced in and hiss at 26 dB SNR. **It is not a child and is never shown as one** — the morning list labels it *synthetic test reading (Bulbul voice, planted mistakes)*.

**3 caught, 0 unsure, 1 missed of 4 planted**, the same before and after the fixes it prompted.

| Planted mistake | What the engine said | |
|---|---|---|
| **ऊँची** left out | marked **skipped** | caught |
| **बाग** read as **बाघ** | marked **correct**, heard बाग | **missed** |
| **चिड़िया** said twice | printed word stayed correct, repeat listed under "said but not on the page" | caught |
| **~2 s hesitation** before चहचहाने | 2.3 s of silence in the timestamps, the word itself correct | caught |

It also found two faults nobody planted, both in the engine rather than the child — a split word scored as a mistake, and a late transcript start scored as skipped words — and both are now fixed. The fix was measured on the same reading with **no new Saaras call**: the transcript was rebuilt from the saved report and re-scored, and with the fixes switched off the rebuild has to reproduce all 66 cached statuses, which it does.

A word read as a minimal pair of the printed word stays invisible to this engine when Saaras hears the printed word, and no scoring rule can recover it. The answer key, the text given to Bulbul, and the scoring before and after the fixes are all in `samples/readings/`; the WAV is git-ignored with every other recording.

```bash
cd backend
python scripts/make_synthetic_reading.py --budget 2   # one Bulbul call, one Saaras run
```

---

## Testing on real calls

On the evening of 29 December 2026 the whole loop was run against a real Sarvam
number, on real phone calls, for the first time. **Every call was placed to the
builder's own phone and to no other number.** No child was called, and every row
those calls produced is stored and shown as a test reading by the builder. The
page read was printed page 115 of **NCERT *Veena*, Class 3 Hindi**, Unit 4.

### The consent call works

Four consent calls were dialled. **Two recorded an explicit yes and set the
flag; two recorded "no clear answer" and set nothing** - and both of those were
right to refuse. On one the call was missed. On the other the parent answered
"haan" to the agent's *"is this Aarav's parent?"* and rang off before the
consent question itself; the extraction prompt says in so many words that a yes
to a different question is not consent, and it answered `unclear` rather than
banking a yes that had not been given. That is the DPDP safeguard behaving as
designed, and it is the single most important thing the evening proved.

A yes arrives as the agent's own `consent` output variable, never from the
translated transcript, and only that value sets the flag.

### The reading call connects, and the whole shape of it runs

The reading call completed the entire conversation: handover to the child, the
reading, praise by name, two words practised, both questions asked, the answer
given warmly when the child did not know, and a clean goodbye through
`end_interaction` at **147 seconds**, inside the seven-minute cap.

### The agent was speaking its own stage directions, and that is fixed

The first reading call exposed the worst fault of the evening. Committed version
2 of the reading agent **said its own instructions out loud while the child was
reading** - three turns of "(chup rahkar sunna)", *(listening silently)*, with
real audio timestamps, in the middle of the page. The cause was the prompt's
opening task list, written as bracketed items, which the model read as dialogue
rather than as instruction.

**Committed version 3 fixes it:** the task list is prose with no brackets, step 4
says to produce no reply at all while the child reads and names the only three
things that end the silence, and a rule now says anything in brackets is an
instruction and never a line to speak. On the version 3 calls the spoken Hindi
stage direction is gone.

It is not wholly solved. Version 3 twice emitted its own reasoning as an English
HTML comment instead - `<!-- The user is reading the passage. According to the
instructions, I must remain completely silent... <interruption>` - for 0.9 and
3.2 seconds. The leak changed shape rather than stopping, and a version 4 would
have to address the general case rather than the Hindi phrasing.

### The recordings came back empty, so scoring fell back to the transcript

**Not one call produced a downloadable recording.** Every attempt answered

```
404 - No audio source found for interaction {interaction_id}
```

which is Sarvam's own message with its own placeholder left unformatted, and
`audio_url` was `null` on every interaction, including ones over an hour old. So
this is not a question of waiting for the stitched file to appear. Nothing in
the agent config, the published schema or the MCP server exposes a recording or
retention setting: `output_config` carries only `output_type` and
`background_sound`. `agent/README.md` step 4 claims recordings need nothing
switched on, and this evening contradicts that.

So [`paathshaam.transcript_reading`](backend/paathshaam/transcript_reading.py)
was written: when no recording can be had, the reading is scored from the call's
own transcript in the call's own language, through the same aligner, the same
thresholds and the same unsure rule. It is **labelled "scored from the
transcript, lower confidence" on every screen it appears on**, because the words
come from conversational ASR rather than Saaras in verbatim mode, the timings are
interpolated across each turn rather than measured, and nothing heard the audio,
so per-word clarity - the evidence the unsure rule leans on hardest - is simply
absent. The recording stays the main path.

One limit worth naming: the public Analytics transcripts endpoint returns only
`turn_id`, `role`, `content` and `language_name`. **It carries no audio
timestamps**, so through the app's own code path the words are scored and
**words correct per minute comes back empty** rather than invented.

### What the scored readings said

| | First reading call (agent v2) | Completed reading call (agent v3) |
|---|---|---|
| Length | 91 s, cut off mid-call | **147 s, completed** |
| Scored from | transcript | transcript |
| Correct | 56 | 31 |
| **Wrong** | **1** | **0** |
| Unsure | 4 | 30 |
| Words correct per minute | 74.7 | not measurable |

The first call is the one with the useful word-level result: the page was read to
the end, and of the mistakes planted in it **one was caught outright**.

| Planted | Read as | Marked |
|---|---|---|
| **kheejhkar** | khinchkar | **wrong - caught** |
| milin | mili | unsure |
| jaden | jade | unsure |
| gehun (twice) | gehun, written with anusvara | unsure, **now correct** |

The three near-misses are nasalisation differences, as likely to be the line or
the recogniser as the reader, and every one of them went to **unsure, never
wrong**. The last of them is not a near miss at all and is now scored correct;
see [the nasal mark](#a-printers-nasal-mark-was-marking-correct-reading-unsure)
below. On the completed call only about half the page reached the transcript
and the last turn arrived garbled, and **every one of those words was marked
unsure and not one was marked wrong**. That is the fairness rule this whole app
turns on, holding on real audio: a child is never marked wrong on a word the app
may have misheard.

### The practice and the questions come back

On the completed call the agent praised the child by name, then practised two
words - *"chalo, ye shabd saath mein padhte hain. suno - u-pa-j. ab tum kaho."*
and then *khee-jh* - one repeat each, stopping short of the cap of three,
praising whatever came back and never saying a word was wrong.
**`practised_words` arrived populated with both words**, which settles the open
question about a free-text output variable's shape; the app accepts either a
list or a comma-separated string.

Both questions were asked, one at a time, and **both marks were made after the
call against the original-language transcript, not from the agent's mid-call
guess**:

| Question | Answered | Mark | Reason shown to the teacher |
|---|---|---|---|
| what did the farmer sow next time | the farmer sowed potatoes | **not** | the answer did not carry what the page says |
| why did the bear get only roots | the child said they did not know | **not** | the child said they did not know |

When the child said they did not know, the call answered warmly and moved on, and
never said an answer was wrong.

### A printer's nasal mark was marking correct reading unsure

The calls turned up one fault that nothing written by hand had: **chandrabindu
(ँ) and anusvara (ं) are written interchangeably across printed Hindi, and
Saaras returns whichever it likes.** A textbook printing गेहूँ came back as गेहूं
on about half the calls. That pair scored 0.80 similar — under every threshold
in the app — so a word the child read correctly was marked *unsure* on the page,
and an answer spelled with the other mark was marked **not understood**: the
child had it right and was recorded as not having followed the story, which two
evenings running would have put them in front of the teacher for nothing.

[`normalize.py`](backend/paathshaam/normalize.py) now **folds the two marks
together** as part of the same-script step, before anything is compared, so the
fix reaches the words, the answers and the recall questions at once. Only that
one pair is folded, and the marks are folded rather than dropped: dropping them
would make हंस and हस the same word, which they are not. **The fold can only
ever move a word towards *correct*, never towards *wrong*** — three unit tests
hold that line, including one that the fold does not merge two genuinely
different words.

### The campaign path is still not proven

Every call this evening went out as **instant outbound**. Campaign creation was
attempted twice and failed both times: once on authentication, and once with

```
500 Internal Server Error - Please try again later.
```

from `POST /scheduling/v1/.../campaigns`. No campaign was created, nothing
dialled, and no credits were spent. `campaign.py` sends both documented
spellings of `connection_configs` and falls back to trying each alone, but
**only on a 422**, which the create-campaign page documents as its only error, so
a 500 is not covered and the fallback never ran. Whether the dual-spelling body
caused the 500 or Sarvam was simply unwell cannot be told from one response.
**So a whole class in one evening remains unproven; one child at a time is
proven.**

### Two other things the evening settled

**Voice Agents needs its own API key.** The model APIs (Saaras, Bulbul, Mayura,
Document AI, 105B) take `SARVAM_API_KEY` as an `api-subscription-key` header;
Voice Agents takes a **separate key** as `X-API-Key`. Sending the model key is
answered with `401 "Invalid API key format."`, a complaint about the key's
*shape* raised before the org is looked at, which reads like a malformed key
rather than the wrong one of two. Both keys are now documented, and
`SARVAM_VOICE_AGENTS_API_KEY` is what the calls use.

**Language identification will take the call away from Hindi.** On one reading
call the agent opened in Hindi, the tester said "Thanks, please stay on the line"
in English, and Sarvam's language identification switched the rest of the call to
English, including the instruction to read the page. The child never read, and
the engine marked **nothing** wrong. Sarvam's own agents playbook warns of
exactly this. The page a child must read is in one language, so for a reading
call the detected-language list should be narrowed to that language alone; it has
not been changed yet.

---

## What is real and what is simulated

Honestly, as of this commit.

**Built and running against the live Sarvam APIs.** The scoring engine end to end — caller channel, 8 kHz conversion, Saaras batch in verbatim mode with keyterms and word timestamps, Mayura normalisation, Needleman-Wunsch alignment, the unsure rule, words correct per minute. Sarvam 105B reading the teacher's sentence and writing the page's two questions. Document AI Parse on a real NCERT PDF, and Extract on a register photo with its per-field confidence. Instant outbound calls and campaigns, the webhook, and scoring each recording when it arrives. **868 unit tests run with no API key, no recording, no textbook PDF and no phone line.**

**Not yet proven:**

| What | Why |
|---|---|
| **A family's phone ringing** | A Sarvam number needs KYC approval, which is not instant. Demo mode runs the whole flow without one, but cannot show a real phone ringing. |
| **Everything the agent says after the reading** | The prompt, the ten input variables and the seven output variables are written and committed in [`agent/reading_agent.yaml`](agent/reading_agent.yaml), and none of it has been through a call. What only a call can settle: whether the agent stays silent through the whole reading and *then* practises exactly three words and asks exactly two questions; whether it skips the questions and answers `out_of_time` rather than being cut off by the seven-minute cap; whether a free-text output variable comes back as a list or a string (the app accepts either); and whether a whole page fits in an agent variable at all — the docs publish no length limit, and no assurance that there is none. |
| **The agent's own live judgements** | Mid-call, with no transcript behind them, the agent guesses which words were hard and how each answer went. Both are rougher than the after-call work, and both are harmless by construction: it never says a word or an answer was wrong, and the teacher's list is built from the after-call comparison, never from the agent's guess. Nothing the agent decides can mark a child down. |
| **Marking answers by comparing content words** | The answers are compared offline rather than by a model, so a child who answers correctly in words the page does not use can be marked *partly* rather than *understood*. The thresholds are set to err that way, and *unsure* means the app declines to judge rather than marking a child *not*. Marking with 105B is the obvious next step; it is a cost per call rather than per page. |
| **The reading/practice cut on a real recording** | The rule is unit tested against hand-made agent channels, including one with the whole new shape of the call in it. The twenty-second threshold is a judgement about how long a child takes over a page. A recording it cannot read — a mono one, or a call the agent never went quiet on — is scored whole with a note saying so. |
| **Accuracy on real children's voices** | Tested on hand-made transcripts and on the [planted-mistake reading](#testing-on-a-planted-mistake-reading), not yet on real Class 3 children over an 8 kHz line. **This is the project's biggest open question.** |
| **Document AI on a real Devanagari page, Extract on a Devanagari register** | Parse is tested against the block shapes in Sarvam's docs; the sample register is in Latin letters because the image generator here cannot shape Devanagari. Both still need a manual test with a key. |
| **How reliably consent is understood** | Only an explicit spoken yes sets the flag and the fallback is unit tested on Sarvam's documented payloads, but a real parent's *"हो, चालेल"* has not been tested. |

### Gaps found in Sarvam's docs, and how the design changed

1. **Saaras returns no per-word confidence** — only `text`, `start`, `end`; `language_probability` is about the detected language. So "unsure" is decided from three signals the engine measures itself. Document AI Extract *does* return a confidence per field, and `register.py` uses it.
2. **There is no keypad input yet.** DTMF is documented as planned and no field reports a keypress, so the consent call asks for a spoken yes or no, not "press 1".
3. **The webhook's transcript is translated.** `interaction_transcript` arrives as `{role, en_text}` — English. An answer translated into English cannot be compared with an answer the page gives in Hindi, so the answers are marked against the Analytics **transcripts** endpoint, which publishes `content` in the call's own language. (It also spells the agent `assistant` where the rest of the API spells it `agent`.)
4. **An inline webhook URL is not signed.** Sarvam signs stored webhook configs but not inline URLs, so `/call-webhook` checks a secret token of its own on every request and refuses everything when none is set.
5. **A campaign cannot be started immediately.** It starts at its `start_timestamp`, so approving a 7 pm run at 7:05 asks her for a new time rather than creating a campaign that has missed its own start.
6. **Synchronous Saaras takes 30 seconds per request**, and a page takes a minute or more, so readings go to the Batch API and keep one continuous timeline.
7. **Parse has no page-range option** and is billed per page, so only the one page asked for is cut out and uploaded.
8. **Saaras accepts at most 50 keyterms**, fewer than a page has distinct words, so the slots go to the longest and least common ones and the report says so.
9. **An output variable's shape is documented only for enums.** `practised_words` is a list of words off tonight's page, which cannot be an enum, so the app accepts a list or a comma-separated string and ignores anything else rather than guessing.
10. **There is no REST endpoint for creating or updating an agent.** Programmatic authoring exists only through Sarvam's MCP server (`configure_agent`, and `sarvam://schemas/agent-config`), so both YAML files use the dashboard's own labels and nothing in them was invented from a guessed endpoint.

---

## Children's privacy

Paathshaam records children reading, so every rule here is enforced in code and covered by tests.

- **Consent comes first, from the parent's own voice.** The flag is set in exactly one place — that call's webhook — and no route, button or demo mode can set it. Every number dialled passes a consent filter in both SQL and Python, as India's DPDP Act 2023 requires.
- **"Stop" is permanent.** Said on any call, it removes every child on that number for good. Coming back needs a new consent call, not a button.
- **Recordings are deleted after scoring**, including every working copy, even when scoring fails.
- **No audio and no transcript is ever stored.** The database keeps the page's words, the verdict on each, what was heard in its place, and the reading speed. A consent call stores its decision and one line about how it was made.
- **Nothing the child said in the practice or the questions is kept.** The practised words are printed words off the page. Each answer is compared with the expected answer while the recording is being scored and then goes with the audio; only the mark and one line of English about it remain. There is deliberately no output variable carrying an answer.
- **The register photo is deleted the moment it is read**, even if Document AI fails.
- **Sarvam's own retention should be set to 1 day.** Sarvam keeps its copy indefinitely until a data policy is set, and Voice Agents does not support zero retention.
- **Parents' numbers are masked** to their last four digits everywhere but the screen where she checks the register against the paper.
- **Scores are a daily practice check, not an exam**, because the app cannot verify that the child, and not a sibling, is reading.

---

## Run it locally

```bash
python -m pip install -r backend/requirements.txt
cp .env.example .env            # on Windows: copy .env.example .env
# add your key from https://dashboard.sarvam.ai to .env as SARVAM_API_KEY

cd backend
python -m paathshaam.seed       # the demo account and Class 3B; prints the login
python -m pytest                # 868 tests, no key or network needed
uvicorn paathshaam.api:app --reload --port 8000
```

Open <http://127.0.0.1:8000> and sign in as `demo@paathshaam.app` / `paathshaam-demo`.

| Address | What it is |
|---|---|
| `/` | the landing page |
| `/login` | sign in, or make an account |
| `/app` | the teacher's own page, where she sets tonight's page |
| `/demo` | straight to the demo class's morning list |
| `/docs` | the API, as FastAPI documents it |

Every page but the first two sends a signed-out browser to `/login?next=`, and back to the page she was after once she is in; every `/api/` route answers 401 without a session. The landing page's libraries and typefaces are committed under [`frontend/vendor/`](frontend/vendor/), so a blocked CDN cannot take the demo down. There is still no build step.

**Demo mode** (`PAATHSHAAM_DEMO=1`) runs the full flow with no calls placed. The consent filter, approval gate, database, screens and scoring engine are all the real ones; only the telephone is replaced. Put a recording at `recordings/demo/aarav.wav` and it is scored by the real pipeline with real Saaras; without one, a stand-in reading is generated from the page and labelled `simulated` everywhere it appears. Demo mode never asks for consent, because a simulated yes is not consent.

**Running it for real** also needs an agent in the Sarvam dashboard, a number through KYC, and a public tunnel for the webhook — [`agent/README.md`](agent/README.md) walks through every step.

**Rebuilding the public demo** after changing anything in `frontend/`:

```bash
cd backend && python -m paathshaam.export_demo    # writes demo-site/, needs no key
```

Then commit `demo-site/` and push; Vercel redeploys from the repository root, where `vercel.json` points it at `demo-site`. No build command, no environment variables — the export refuses to write a file containing anything from `.env` or any run of digits long enough to be a phone number. To look at it before pushing:

```bash
cd demo-site && python -m http.server 8899     # then open http://127.0.0.1:8899
```

---

## Other documents

| File | What it covers |
|---|---|
| [PROJECT.md](PROJECT.md) | What is being built, the core loop, the build order, what is left for later |
| [METHODOLOGY.md](METHODOLOGY.md) | How a reading is scored word by word, how an answer is marked, and why "unsure" exists |
| [STORY.md](STORY.md) | Sunita's story, and every sourced number with its link |
| [backend/README.md](backend/README.md) | The developer guide: every module, command-line tool and flag |
| [agent/README.md](agent/README.md) | The Sarvam dashboard steps, the agent variables, and the doc gaps found while building |
| [frontend/README.md](frontend/README.md) | The teacher's screens |
| [textbooks/README.md](textbooks/README.md) · [samples/README.md](samples/README.md) · [video/README.md](video/README.md) | Adding real NCERT PDFs; the sample passages and register; [the film](https://youtu.be/R0TmiFsMqq4) and what must not change between its two cuts |

The NCERT and state-board PDFs are not ours to redistribute, so they are not in this repository. No real child's name, number or voice is in it either: the sample register, the sample passages and the demo class are all made up.

<div align="center">

# पाठशाम · Paathshaam

**A phone call that hears every child in a class read their textbook page aloud each evening, reads the words they found hard back with them before it hangs up, and tells the teacher the next morning only about the children that did not help.**

Built for the Sarvam AI Year-End Hackathon 2026, in the *Read More Books* track.

<!-- Animated, and drawn by docs/make_hero.py. If you are reading this in an
     editor that shows no picture, open docs/images/hero.svg in a browser. -->
![A street of small houses at dusk: the sky darkens, the clock reaches seven, and one window after another lights up as each child's home gets the evening reading call](docs/images/hero.svg)

**[▶ Live demo](https://paath-shaam-sh.vercel.app/)** — the whole teacher flow with a made-up class, no backend and no calls placed.

</div>

In a government school class of 38 children, most children get to read aloud to their teacher only a few times a year. Paathshaam changes that by calling every child's home at a time the teacher picks, so each child reads that day's textbook page aloud on an ordinary phone call.

The call does not stop at listening. When the child has finished, the voice praises them by name and then practises up to three of the words they found hard — it says each word slowly, the child repeats it once, and it praises them whatever they say — before saying goodnight. Most hard words are worked on the evening they appear, by the call itself. The teacher's morning page shows what the call practised with each child and which of those words they have since read correctly, and it raises an alert naming the exact word only when the call has practised it on two separate evenings and the child is still not reading it. That is the whole shape of the thing: the call does the part that does not need her, and she is interrupted where it did not work.

---

## See it move

These are recorded from the running app, not mock-ups. Every name is made up.

| The evening begins | The child reads |
|---|---|
| ![38 windows light up one by one as each home is called](docs/images/landing-evening.gif) | ![the child's voice becoming words on the textbook page, each one marked](docs/images/landing-reading.gif) |
| The clock moves and each of the 38 windows lights as that home gets its call. The time is the teacher's to choose; seven is only the example on the page. | Saaras writes down what the child actually said, and every word lands on the printed page marked correct, wrong, skipped or unsure. |

| The morning list |
|---|
| ![the notebook page sliding up, with a red pen circling each wrong word](docs/images/landing-morning.gif) |
| The next morning the list is already waiting, with the slowest reader at the top and the red pen round the words to practise. |

> **The demo video** of a real evening — the teacher speaking, a phone ringing, a child reading — is recorded separately and linked here once a Sarvam phone number clears KYC. Nothing in this repository fakes a ringing phone; see [what is real and what is simulated](#what-is-real-and-what-is-simulated).

### Click through it yourself

The [live demo](https://paath-shaam-sh.vercel.app/) is the four teacher screens with no backend behind them. Every screen's data was produced by running the real pipeline in demo mode — the real planner, the real consent filter, the real scorer, the real morning list — and written out as JSON by `backend/paathshaam/export_demo.py`. It is not connected to a phone line or to Sarvam, so no call is placed and nothing is recorded, and every button that would call a family, ask for consent, upload a photo or record a microphone stays where it is and says what it would have done instead.

To rebuild it after changing anything in `frontend/`:

```bash
cd backend
python -m paathshaam.export_demo      # writes demo-site/, needs no API key
```

---

## The story

Sunita teaches Class 3 at a government school near Pune, and she has 38 children in her class. She knows that some of them cannot really read yet, but listening to one child read takes about five minutes, so she can only do a proper reading check a few times a year. By the time she finds out that Aarav is stuck, months have gone by.

With Paathshaam, Sunita says one sentence after school: *"Class 3B, Hindi, page 32, aaj shaam saat baje."* At the time she picked, Aarav's mother gets a call on her basic phone. A friendly voice greets her in Marathi, using Sunita's name and the school's name, and asks her to hand the phone to Aarav. He reads page 32 aloud, the voice thanks him, and the call ends.

The next morning Sunita opens one screen and sees that six children need help today, with the slowest reader at the top and the exact words each child got wrong. Aarav stumbled on "vidyarthi" and "baag", so she knows whom to sit with first and which words to practise with him.

---

## Why this matters now

2026-27 is the year by which NIPUN Bharat aims for every child in India to read by Class 3. In ASER 2024, however, only **23.4%** of Class 3 children in government schools could read a Class 2 text, and UDISE+ 2025-26 counts **1,00,843 schools with a single teacher**, where one person has to teach every class.

The tools that exist today still work one child at a time. Wadhwani AI's oral reading assessment has reached 12.5 million students, which is a real achievement, but each child still reads into the teacher's own phone during school hours, so the teacher's time remains the limit. Paathshaam moves the reading to the evening at home, where it costs the teacher nothing, so she can hear every child every day instead of a few children a few times a year. All the numbers are sourced in [STORY.md](STORY.md#sources).

### Why a phone call rather than an app

About 85.5% of Indian households own at least one smartphone (NSO, May 2025), but only about 48% of rural women own any mobile phone at all (Business Standard, May 2025), so the phone at home is often with the father during the day or is a basic phone. An evening call works on whatever phone the family has. Paathshaam never asks a parent or child to own a smartphone, install an app, open a link, use WhatsApp or read anything, because they only have to answer a phone call.

---

## How it works

**1. The teacher says the page.** After school she presses one button and speaks her sentence. Sarvam 105B turns it into a class, a page and a time, and Document AI pulls that page from the official NCERT textbook PDF. She reads the page on screen, sees exactly who will be called and who will not (and why), and presses **Call tonight**.

**2. Every child gets a call and reads.** At the time she chose, a Sarvam Voice Agents campaign calls each family that has agreed. A Bulbul voice greets the parent in their own language, asks them to hand the phone to the child, and then stays quiet while the child reads the page aloud. Sarvam handles the dialling rate and retries busy or unanswered lines.

**3. The call helps with the words the child found hard.** The agent is given tonight's page itself, as an input variable, so on the call it knows what the child was supposed to say. When the child says they are done, it praises them by name and then says, in the language of the call, *"come, let us read these words together"* — in Hindi, *"चलो, ये शब्द साथ में पढ़ते हैं"* — and practises at most three of the words they stumbled over, skipped or said differently. It says each word slowly and clearly, the child repeats it once, and it praises them whatever they say. It never says a word was wrong, never gives a score, and never corrects a child while they are still reading: the long silence the child reads into is exactly as it was. The words it practised come back after the call as an output variable.

**4. The teacher gets a short list in the morning.** Each recording now holds the reading and then the practice, so it is cut in two first: the agent's own channel is read to find where it starts speaking again after the reading, and only what comes before that point is scored. That part goes to Saaras in verbatim mode with word timestamps, so it captures what the child actually said rather than a corrected version. Every word is lined up against the printed page and marked correct, wrong, skipped or unsure, and the app works out words correct per minute against NIPUN Bharat's Class 3 goal of about 60 words a minute. The recording is deleted as soon as it is scored.

**5. And the teacher is told only when the help has not worked.** Every practised word is checked on the child's next reading of a page it appears on, and recorded as correct, still wrong, or unsure — and unsure never counts as still wrong. Her morning page shows, per child, the words practised last night, the words that have improved since, and an alert naming the exact word when the call has practised it on at least two separate evenings and the child is still reading it wrong. The number of evenings is `practice_alert_evenings` in [`config.py`](backend/paathshaam/config.py).

**Setting up a class takes two steps, done once.** The teacher photographs her class register, and Document AI reads each child's name and parent's number, which she can correct by speaking (*"roll 12, number 98765 43210"*). Then each family gets one short consent call in their language, and only a parent's clear spoken yes ever puts a child on a call list.

### What the call does about the hard words

Three things reach the teacher per child, and only one of them asks anything of
her:

| On her morning page | What it means | What she does |
|---|---|---|
| **practised on the call** | The call said these words, the child repeated each one, and the call praised them. At most three a night, one repeat each. | Nothing. |
| **improved after practice** | Practised on an earlier evening, and read correctly on a later reading. | Nothing — this is the part that never became her problem. |
| **help hasn't worked yet** | Practised on at least two separate evenings, and still being read wrong. Named exactly. | Sit with this child on this word. |

A word the app would not judge is never in the third row. The same "unsure"
rule that keeps a child from being marked wrong keeps them off the alert list:
an unclear reading is not evidence that the practice failed.

### The rule the scoring is built around

A child is never marked wrong on a word the app might have misheard. Phone audio is only 8 kHz and children's voices are hard to transcribe, so a word that is a near miss, a word only one letter away from the printed word, and any word spoken while the call's audio was not clearly above its own background noise are all marked **unsure**. Unsure words appear in grey for the teacher and are left out of the accuracy count entirely, so they neither help nor hurt the child. [METHODOLOGY.md](METHODOLOGY.md) explains the scoring in full.

---

## Languages

Paathshaam works in **10 Indian languages**: Hindi, Marathi, Bengali, Tamil, Telugu, Kannada, Malayalam, Gujarati, Punjabi and Odia. The call greets the family in their own language, Saaras transcribes the child's reading in the language of the textbook, and Mayura transliteration puts the transcript and the printed page into the same script before they are compared, so a word is never marked wrong only because it came back in a different script. Testing so far has used Hindi textbook passages, and the other languages use the same pipeline.

---

## How Sarvam is used

Paathshaam is built on six Sarvam products, and each one does a job that the app could not do without it.

| Product | What it does in Paathshaam | Where it is called |
|---|---|---|
| **Voice Agents** (instant outbound) | Places one reading call and scores it end to end | [`voice_agent.py`](backend/paathshaam/voice_agent.py), [`call_one.py`](backend/paathshaam/call_one.py) |
| **Voice Agents** (campaigns and cohorts) | Calls a whole class in one evening, with Sarvam managing the dialling rate and retries | [`campaign.py`](backend/paathshaam/campaign.py), [`calls.py`](backend/paathshaam/calls.py) |
| **Voice Agents** (consent calls) | Makes one short call per family, where only an explicit spoken yes adds a child to the list | [`consent_call.py`](backend/paathshaam/consent_call.py), [`consent.py`](backend/paathshaam/consent.py) |
| **Voice Agents** (call recordings) | Fetches the stereo recording with the caller on a separate channel, so only the child's side is scored | [`voice_agent.py`](backend/paathshaam/voice_agent.py), [`audio.py`](backend/paathshaam/audio.py) |
| **Voice Agents** (agent variables) | Hands the agent tonight's printed page so it can practise the hard words on the call, and reads back the words it practised | [`practice.py`](backend/paathshaam/practice.py), [`calls.py`](backend/paathshaam/calls.py), [`agent/reading_agent.yaml`](agent/reading_agent.yaml) |
| **Saaras** (batch, verbatim, word timestamps) | Writes down the child's reading exactly as spoken, with a time on every word | [`transcribe_batch.py`](backend/paathshaam/transcribe_batch.py), [`transcribe.py`](backend/paathshaam/transcribe.py) |
| **Saaras** (synchronous) | Hears the teacher's own sentence and her spoken corrections to the register | [`understand.py`](backend/paathshaam/understand.py), [`register_fix.py`](backend/paathshaam/register_fix.py) |
| **Bulbul V4** | Gives every call a friendly voice in the family's language (set on the agent in the dashboard) | [`agent/reading_agent.yaml`](agent/reading_agent.yaml), [`agent/consent_agent.yaml`](agent/consent_agent.yaml) |
| **Document AI** (Parse) | Reads tonight's page out of the official textbook PDF | [`doc_ai.py`](backend/paathshaam/doc_ai.py), [`passage.py`](backend/paathshaam/passage.py), [`passage_clean.py`](backend/paathshaam/passage_clean.py) |
| **Document AI** (Extract) | Reads children's names and parents' numbers from a photo of the class register | [`register.py`](backend/paathshaam/register.py) |
| **Mayura** (transliteration) | Puts the transcript and the printed page into one script before comparing them | [`normalize.py`](backend/paathshaam/normalize.py) |
| **Sarvam 105B** | Turns *"Class 3B, page 32"* into a class and page, and *"roll 12, number 98765 43210"* into a corrected register row | [`understand.py`](backend/paathshaam/understand.py), [`register_fix.py`](backend/paathshaam/register_fix.py) |

---

## How it is put together

One FastAPI app, one SQLite file and four screens with no build step. Everything
outside that box is a Sarvam product or the family's own telephone.

```mermaid
flowchart TB
    subgraph her["The teacher"]
        T["Sunita's phone or laptop"]
    end

    subgraph app["Paathshaam - one FastAPI app"]
        direction TB
        UI["4 screens, no build step<br/>frontend/"]
        API["paathshaam.api<br/>plan - approve - webhook - report"]
        ENG["The scoring engine<br/>audio - transcribe - normalize - align - fluency"]
        DB[("SQLite<br/>classes - children - consent<br/>readings - word results")]
        UI --> API
        API --> ENG
        API <--> DB
        ENG --> DB
    end

    subgraph sarvam["Sarvam"]
        LLM["Sarvam 105B<br/>what she said"]
        DOC["Document AI<br/>Parse and Extract"]
        VA["Voice Agents<br/>campaigns and recordings"]
        STT["Saaras<br/>verbatim + word times"]
        TTS["Bulbul V4<br/>the voice on the call"]
        MAY["Mayura<br/>one script"]
    end

    HOME["The family's phone<br/>any phone, no app"]

    T --> UI
    API --> LLM
    API --> DOC
    API --> VA
    VA --> TTS
    VA -. "rings" .-> HOME
    HOME -. "the child reads" .-> VA
    VA -- "webhook: this call is done" --> API
    API --> STT
    ENG --> MAY
```

### One evening, end to end

```mermaid
sequenceDiagram
    autonumber
    actor S as Sunita
    participant A as Paathshaam
    participant L as Sarvam 105B
    participant D as Document AI
    participant V as Voice Agents
    actor P as Parent and child
    participant R as Saaras

    S->>A: presses the microphone, "Class 3B, page 32"
    A->>L: what class, what page, what time?
    L-->>A: class 3B, page 32, this evening
    A->>D: Parse that one page of the textbook PDF
    D-->>A: the printed passage
    A-->>S: the page, the time, and exactly who will be called
    Note over S,A: nothing is dialled until she presses Call tonight
    S->>A: Call tonight
    A->>V: one campaign, only children whose parents said yes
    V->>P: rings at the time she picked, greets in their language
    P-->>V: the child reads the page aloud
    V->>P: well done, Aarav. Now let us read these words together
    P-->>V: the child repeats each of up to three words
    V-->>A: webhook, this call is finished, and the words it practised
    A->>V: fetch the recording, keep the child's channel
    A->>A: cut it where the agent speaks again: score the reading, not the practice
    A->>R: verbatim, word timestamps, the page's keyterms
    R-->>A: what the child actually said, word by word
    A->>A: align, mark each word, work out words correct per minute
    A->>A: did the words practised on earlier evenings come right?
    A->>A: delete every copy of the recording
    S->>A: next morning, opens one page
    A-->>S: what the call practised, what improved, and one word it did not fix
```

### How one reading is scored

The rule the whole engine is built around: a child is never marked wrong on a
word the app might have misheard. [METHODOLOGY.md](METHODOLOGY.md) has the full
reasoning.

```mermaid
flowchart LR
    REC["stereo recording<br/>caller on the left channel"] --> CH["keep the child's channel"]
    CH --> HZ["8 kHz mono,<br/>the quality a phone line gives"]
    HZ --> BATCH{"longer than<br/>30 seconds?"}
    BATCH -- yes --> BA["Saaras Batch<br/>one timeline, no splicing"]
    BATCH -- no --> SY["Saaras synchronous"]
    BA --> TXT["verbatim transcript<br/>and a time on every word"]
    SY --> TXT
    PAGE["tonight's printed page"] --> KEY["50 keyterms:<br/>the longest, least common words"]
    KEY --> BA
    KEY --> SY
    TXT --> NORM["Mayura: both texts<br/>into one script"]
    PAGE --> NORM
    NORM --> ALIGN["Needleman-Wunsch<br/>word alignment"]
    ALIGN --> MARK["correct, wrong, skipped, unsure"]
    MARK --> WCPM["words correct per minute,<br/>first spoken word to last"]
    WCPM --> LIST["the morning list"]
    REC -.-> DEL["deleted as soon as it is scored"]
```

Where "unsure" comes from, since Saaras returns no per-word confidence:

```mermaid
flowchart TD
    W["a word of the printed page"] --> M{"did the child<br/>say this word?"}
    M -- "clearly, yes" --> OK["correct"]
    M -- "nothing there" --> SK["skipped"]
    M -- "something else" --> N1{"0.60 to 0.85<br/>alike?"}
    N1 -- yes --> U["unsure"]
    N1 -- no --> N2{"one letter<br/>away?"}
    N2 -- yes --> U
    N2 -- no --> N3{"under 6 dB above<br/>this call's own<br/>noise floor?"}
    N3 -- "yes, or no timestamp" --> U
    N3 -- no --> WR["wrong"]
    U --> OUT["grey, and left out of both<br/>halves of the accuracy fraction:<br/>it neither helps nor hurts the child"]
```

### Consent, and what is kept

```mermaid
flowchart LR
    PH["a photo of the<br/>class register"] --> EX["Document AI Extract"]
    EX --> CHK["she checks every row,<br/>and fixes one by saying it"]
    CHK --> SAVE["saved with NO consent"]
    PH -.-> DEL1["the photo is deleted<br/>the moment it is read"]
    SAVE --> ASK["one consent call<br/>in the family's language"]
    ASK --> ANS{"the parent's<br/>own answer"}
    ANS -- "an explicit yes" --> YES["may be called"]
    ANS -- "no, or unclear" --> NO["never called"]
    ANS -- "stop" --> STOP["every child on that number,<br/>removed for good"]
    YES --> CALL["this evening's call list"]
```

| Kept in the database | Never kept |
|---|---|
| the page's words and the result for each one | any audio, of a child or of the teacher |
| what was heard in place of a wrong word | any transcript of a call |
| words correct per minute, and the evening it belongs to | the register photograph |
| a consent decision and one line about how it was made | a recording, once it has been scored |

---

## Signing in

Every teacher page and every API route needs a signed-in teacher, and **a
teacher only ever sees her own classes and children**. A class belongs to one
teacher, and every child, evening and reading is reached through a class, so
that one column is what keeps one register out of another.

A teacher signs up with an email and a password. The password is stored only as
a **bcrypt hash** — nothing in Paathshaam writes, logs or returns a plain
password — and signing in sets one session cookie whose value is *not* what the
database holds: the row is keyed by a SHA-256 of it, so a copy of
`paathshaam.db` cannot be used to sign in as anybody. Signing out deletes the
row.

Asking for a class that is not hers is answered **“there is no class 7 on your
register”**, never “that is not yours”, because the second wording would itself
be a fact about somebody else. A wrong email and a wrong password get the same
answer, for the same reason.

The rule is checked against the app's own route table rather than a hand-written
list: [`test_auth.py`](backend/tests/test_auth.py) walks every route under
`/api/`, fails if one of them lacks the sign-in dependency, and then calls each
one with no cookie at all and fails if it answers anything but 401. A route
added next week is covered by that test the day it is written. The only
exceptions are the sign-in routes themselves and `/call-webhook`, which is
Sarvam's and carries its own token instead.

### The test account

A ready account, seeded with Sunita madam's demo class:

| | |
|---|---|
| **email** | `demo@paathshaam.app` |
| **password** | `paathshaam-demo` |

Made by `python -m paathshaam.seed`, which prints these two lines. That password
is a **published credential, not a secret**: it opens an account holding four
made-up children on reserved placeholder numbers that nothing in this app can
dial, and it is bcrypt-hashed like any other. Set `PAATHSHAAM_DEMO_PASSWORD` in
`.env` to change it. A real school never runs the seed — teachers sign
themselves up — and in a real deployment every child's name, every parent's
number and every reading sits behind that teacher's own login, on HTTPS with
`PAATHSHAAM_COOKIE_SECURE=1`.

The [live demo](https://paathshaam.vercel.app) has no backend at all, so it
carries a sign-in screen that signs into that one demo account and nothing else,
clearly labelled, with the login filled in by a button. Nobody should type a
real password into it, and it tells them so.

---

## Her details

Her name, her school, the classes she teaches, the language the calls are
spoken in, and the time they usually go out, at the top of her own page and
editable there.

Her name and her school are not decoration: they are the greeting variables the
agent says out loud — *“Sunita madam from Zilla Parishad School”* — so saving
her profile writes them onto her classes, which is where
`calls.agent_variables_for` reads them from. The call time is what tonight's
form fills itself in with.

---

## The textbook, the page, and the confirm step

### She uploads the textbook once

On each class she uploads that class's textbook **PDF**, or, for a book she has
no PDF of, a **photograph of the one page** she wants read. Document AI Parse
accepts PDF, JPEG, PNG and TIFF, so a photo straight off her phone is posted as
it is, and `auto_orient` turns a page held sideways upright.

Nothing is read off it on upload and no page is paid for: the file is checked,
a PDF's length counted with pypdf, and it goes on the shelf. If the PDF is a
chapter downloaded from ncert.nic.in that begins at printed page 28, she says
so once, and from then on *page 32* means the page she and the child both see.

Unlike the register photo, this file is **kept** — it is a printed schoolbook
page, with no child's name and no number on it, and it has to stay because the
page is shown back to her to check and because tomorrow's page is in the same
book. It is git-ignored: an NCERT or state-board PDF is not ours to
redistribute.

### She picks the page

She picks the class, the book and the page number. Saying *“Class 3B, page 32”*
still works, and Sarvam 105B still reads it — but it now only **fills in that
same form** for her to check. Nothing is read, saved or called until she presses
the button herself.

That one page is cut out of the PDF and read by Document AI Parse. The same page
is never read twice: the parsed blocks are cached per book and page, keyed by
the SHA-256 of the bytes that were actually sent.

### She confirms it — the safety step

Before any call is scheduled she is shown **the page itself beside the text that
was read off it**, with the book's name and the page number. A photographed page
is the photograph; a page of a PDF is that one page, which the browser renders
on its own. She can correct any word, and then presses **Confirm**.

Only confirmed text becomes `passage_text`. From that moment it is what the call
reads out, what every word is scored against, and what her morning list shows.
What Document AI first read stays beside it in `extracted_text`, so the two can
always be compared, and a correction is noted on the evening by name.

**Calls cannot be scheduled for a passage that is not confirmed.** That is
enforced in `store.approve_run` — beside the consent rule, at the one place
every call path goes through — so no route, command-line tool or background task
can get round it. Who confirmed it, and when, are stored.

Four things block a page outright, each with a sentence saying plainly what is
wrong:

| What is wrong | What she is told |
|---|---|
| the page number is not in the PDF | “page 999 is not in this PDF, which runs from page 1 to page 40” — and this is checked **before anything is uploaded**, so a wrong page number never costs a page of Document AI |
| the page came back empty | “page 32 came back with no text on it” — a page that is all picture, or a scan too faint to read |
| the page came back very short | “only 2 words on it, which is too little for a child to read and be scored on” — a contents page or a chapter title reads like this |
| the page is not in the class's language | “18% of its words are in Devanagari, and most of it is in Latin” — a Hindi class handed a page of the English reader |

The language check is a share, not a rule of thumb: a real reader page carries
the odd English word and a numeral or two, and a page is not the wrong language
for having *NCERT* printed on it. Between “fine” and “wrong book” there is a
third answer, *look at this before you confirm*.

The same checks run again on the text she **edited**, because an edit can empty
a page as surely as a bad scan can.

---

## The screens

The teacher's screens and the landing page share one palette, one set of
typefaces and the same four word colours, so the page that explains Paathshaam
and the page she works in are visibly the same thing. Every colour, typeface and
the paper grain itself are custom properties at the top of
[`frontend/app.css`](frontend/app.css).

### 1. Sign in, at `/login`

Email and password, or a new account. The one teacher screen that does not need
a session, because it is how one is got.

### 2. Tonight's page, at `/app`

Her details at the top. She presses the microphone once and says the class and
the page, or types it, and checks the form it fills in.

![Tonight's page: a microphone button, a sentence box, the register and the last few evenings](docs/images/screen-tonight.png)

### 3. The class list, at `class.html?class=1`

The class's textbook shelf, the register read off a photograph, and who may be
called. Nothing on this screen can give a child consent.

![The class list: the register card, the consent card, and four children with their consent state](docs/images/screen-class.png)

### 4. Check the page, at `confirm.html?run=1`

The page itself beside the text that was read off it. Every word is hers to
correct, and **nothing can be scheduled until she has confirmed it**.

### 5. Check and approve, at `approve.html?run=1`

The page, the time, and exactly who will be called and who will not. **This is
the only screen in the app that can place a call**, and it refuses a page nobody
has confirmed.

![The approval screen: the passage, who will be called, and who will not and why](docs/images/screen-approve.png)

### 6. This morning, at `report.html?run=1`

One row per child, the ones who need help at the top. Tapping a child opens
their own notebook page, with every word marked and the red pen round the words
to practise.

![The morning list with a child's notebook page open, wrong words circled in red pen](docs/images/screen-morning.png)

It is built for a teacher holding a phone in a corridor, so every screen works
down to 360 px wide:

<img src="docs/images/screen-morning-phone.png" alt="The same notebook page on a 360 px phone screen" width="320">

---

## Testing on a planted-mistake reading

The engine had been tested on hand-written transcripts and on audio whose
mistakes nobody had written down first. So one labelled test reading was made
where the answer key came **before** the audio: the four mistakes were written
down, the reading was then produced to contain exactly those, and the engine was
marked against the key without anything being tuned to make it pass.

**What the reading is.** Bulbul (`bulbul:v4-flash`, speaker `chhavi_hi_kids`,
pace 0.8) reads a deliberately corrupted copy of
`samples/hindi_class3_baag.txt` at 8 kHz mono. The catalog publishes no age for
any persona and the "kids" styles are voices for speaking *to* children, so the
pitch is raised 12% with numpy and scipy to sound younger, about two seconds of
room tone is spliced into the break before the hard word, and light band-limited
hiss is mixed in at 26 dB SNR. **It is not a child, and it is never shown as
one:** the morning list labels it *synthetic test reading (Bulbul voice, planted
mistakes)*.

```bash
cd backend
python scripts/make_synthetic_reading.py --budget 2   # one Bulbul call, one Saaras run
```

The answer key, the text Bulbul was given, the score and the marking are in
`samples/readings/`; the WAV stays git-ignored with every other recording.

**How it did: 3 caught, 0 unsure, 1 missed of 4 planted** — the same before and
after the fixes below.

| Planted mistake | What the engine said | |
|---|---|---|
| **ऊँची** left out | marked **skipped** | caught |
| **बाग** read as **बाघ** | marked **correct**, heard बाग | **missed** |
| **चिड़िया** said twice | printed word stayed correct, the repeat listed under "said but not on the page" | caught |
| **~2 s hesitation** before चहचहाने | 2.3 s of silence in the word timestamps, the word itself correct | caught |

The reading also found two faults nobody planted, both in the engine rather than
in the child. Both are now fixed, and the fix was measured on this same reading
with **no new Saaras call**: the transcript it produced was rebuilt from the
saved report and re-scored, and the rebuild is checked rather than trusted — with
the two fixes switched off it has to reproduce all 66 of the cached report's
statuses, which it does.

```bash
cd backend
python scripts/rescore_synthetic_from_cache.py          # free; --write updates the cache
```

| The page as a whole | before the fixes | after |
|---|---|---|
| correct | 57 | 59 |
| wrong | 2 | 0 |
| skipped | 6 | 1 |
| unsure | 1 | 6 |
| accuracy | 87.7% | 98.3% |
| words correct per minute | 116.1 | 120.1 |
| said but not on the page | 5 | 3 |

**Fault 1: hyphenated and split words were marked wrong for being split.**
Saaras returned सुबह-सुबह and धीरे-धीरे as सुबह and धीरे, with the second halves
in the "said but not on the page" list, and both printed words were marked
**wrong** at 0.5 similarity. That broke this project's own rule that a child is
never marked wrong on a word the app misheard: the child said the word correctly
and the app's own tokenisation turned it into a mistake. Before the alignment
runs, any run of up to three adjacent transcript words whose normalised forms
spell a normalised passage word is now joined back into one word, spanning the
first part's start to the last part's end. Both words are now **correct**, and
the teacher's report says which words were joined.

A run is never joined when one of its own parts already spells that passage
word, so the planted repeat (चिड़िया चिड़िया) still shows as a word said twice.

**Fault 2: the opening of the reading was blamed on the child.** Saaras's first
timed word starts at 2.06 s, so हमारे गाँव में एक छोटा came back with no
transcript at all and were marked *skipped* — five of the six skipped words on
this page were this fault, not the planted skip. When the first timed word
starts a second or more into the recording, those leading words are now
**unsure**, never skipped, and the report says why. A transcript that begins at
once still marks an unread opening as skipped, and a late start never excuses a
skip in the middle of the page.

**A third fault, found by the fix for the first one.** Joining देख + कर back into
देखकर looked right and was not: the two are 2.032 s apart, because the planted
hesitation falls *inside* that word. Joining them swallowed the pause, and the
engine stopped reporting the hesitation at all. Two parts are therefore only
joined across a silence of at most 0.25 s — in this reading the two halves of
सुबह-सुबह and धीरे-धीरे are 0.000 s and 0.004 s apart, so the real splits are far
inside it. देखकर stays *unsure* (heard as देख, 60% alike), कर stays in the "said
but not on the page" list, and the 2.3 s hesitation is reported as before. This
is why the after column has six unsure words and three extras rather than five
and two.

**Why the misread is still missed, and what was tested.** Saaras transcribed बाघ
as बाग, so the alignment never saw a substitution at all. The first suspicion was
Paathshaam's own doing: every passage word is sent as a keyterm, बाग among them,
and a keyterm biases recognition towards the printed word — which is exactly the
word a minimal-pair misreading has to be told apart from. **That was measured,
and it is not the cause.** The same audio was scored once more with the page not
sent as keyterms at all:

```bash
cd backend
python scripts/compare_keyterms.py --budget 0.4   # one Saaras run, about 0.26 credits
```

| | with keyterms | without keyterms |
|---|---|---|
| बाग (read as बाघ) | heard बाग, **correct** | heard बाग, **correct** |
| every other word's status | — | unchanged |
| correct / wrong / skipped / unsure | 59 / 0 / 1 / 6 | 59 / 0 / 1 / 6 |
| accuracy | 98.3% | 98.3% |
| words correct per minute | 120.1 | 120.1 |
| said but not on the page | चिड़िया, छोटे, कर | चिड़िया, **चू**, कर |

The two transcripts came back word for word and millisecond for millisecond
identical bar one token: a spurious छोटे became a spurious चू. The misread was
missed either way, so **on this reading the keyterms neither caused the miss nor
helped**, and the real explanation lies in the audio or in Saaras's own language
model — ग and घ differ only by aspiration, which an 8 kHz line carries poorly,
and Bulbul's own rendering of बाघ may never have been distinct in the first
place. Keyterms are therefore **kept on**, which is also the conservative choice:
the one effect measured was a slightly less odd spurious token. One reading is
not enough to drop a feature the docs recommend for names and uncommon words, and
dropping them would cost exactly the recognition help a real child's reading of
an uncommon word needs.

**What is still missed.** A word read as a minimal pair of the printed word is
invisible to this engine when Saaras hears the printed word, and no scoring rule
can recover it. Three spurious or duplicate tokens on a 66-word page also remain
in the "said but not on the page" list. Nothing was tuned to make any of this
pass, and the pre-fix scoring is kept on disk in
`samples/readings/synthetic_child_reading.report.before_fixes.json`.

---

## What is real and what is simulated

This section describes the project honestly as of this commit.

### Built and running against the live Sarvam APIs

- **The scoring engine:** splitting out the caller's channel, converting to 8 kHz mono, Saaras batch transcription in verbatim mode with keyterms and word timestamps, Mayura normalisation, Needleman-Wunsch word alignment, the unsure rule and words correct per minute, all of it covered by unit tests that need no key (735 across the whole suite).
- **Tonight's page:** Sarvam 105B reading the teacher's sentence, Document AI Parse on the real NCERT PDF, and cleanup that removes headers, page furniture and exercises from the page.
- **The register photo:** Document AI Extract with its per-field confidence, checks on each row, spoken corrections, and a save that creates every child with no consent.
- **Placing calls:** instant outbound calls and campaigns are both built against the live APIs, along with downloading and scoring each recording when the webhook arrives.
- **Following up the practice:** cutting the reading off the practice, recording what each call practised, judging each practised word against the child's next reading of a page it appears on, and the alert rule itself — all built, and all unit tested on hand-made data with no key. What has *not* been through a telephone is the agent's half of it; see the row below.

### Simulated or not yet proven

| What | Why |
|---|---|
| **A family's phone ringing in the demo** | A Sarvam phone number needs KYC approval, which is not instant. Demo mode runs the whole flow without one, but it cannot show a real phone ringing. |
| **The practice on the call itself** | The prompt, the `passage_text` input variable and the `practised_words` output variable are written and committed in [`agent/reading_agent.yaml`](agent/reading_agent.yaml), and nothing in them has been through a real call. Three things can only be settled by one: whether the agent really stays silent through the whole reading and *then* practises exactly three words, whether a free-text output variable comes back as a list or as one string (the app accepts either), and whether a whole textbook page fits in an agent variable at all — the docs publish no length limit, and also no assurance that there is none. |
| **The agent's live choice of which words to practise** | On the call the agent compares what it heard against `passage_text` itself, mid-call, with no transcript, no transliteration and no alignment behind it, so it is rougher than the after-call scoring and it may practise a word the child read perfectly well. This is harmless by construction rather than by luck: the agent never says a word was wrong, so an extra word is one more word read together and praised, and the teacher's list is built from the scoring engine's verdicts and never from the agent's guess. Nothing the agent chooses can mark a child wrong. |
| **The reading/practice cut on a real recording** | The rule is unit tested against hand-made agent channels, and the twenty-second threshold is a judgement about how long a child takes over a page against how long a pause in a conversation lasts. The first real stereo recording is what will confirm it. A recording it cannot read — a mono one, or a call the agent never went quiet on — is scored whole with a note saying so, rather than having anything thrown away. |
| **Accuracy on real children's voices** | The engine is tested on hand-made transcripts and on a [planted-mistake reading in a Bulbul voice](#testing-on-a-planted-mistake-reading), where it caught 3 of 4 planted mistakes and showed three faults of its own, all three now fixed, but it has not yet been measured on real Class 3 children reading over an 8 kHz line. This is the project's biggest open question. |
| **Document AI on a real Devanagari textbook page** | Parse is tested against the block shapes in Sarvam's docs, but how well it reads a printed Rimjhim page still needs checking with a key. |
| **Extract on a Devanagari register** | The sample register is in Latin letters because the image generator here cannot shape Devanagari, so the Devanagari case still needs a manual test. |
| **How reliably consent is understood** | Only an explicit spoken yes sets the flag, and the fallback is unit tested on Sarvam's documented payloads, but how well a real parent's "हो, चालेल" is caught has not been tested yet. |

### Gaps found in Sarvam's docs, and how the design changed

These came from reading the docs carefully while building, and each one changed the design.

1. **Saaras returns no per-word confidence.** The response gives only `text`, `start` and `end` per word, and `language_probability` refers to the detected language rather than the transcript. The engine therefore decides "unsure" from three signals it measures itself: a near miss, a one-letter difference, and the word's audio compared with the call's own noise floor. Document AI Extract does return a confidence per field, and `register.py` uses it.
2. **There is no keypad input yet.** The docs say DTMF input is planned, and no webhook or interactions field reports a keypress, so the consent call asks for a spoken yes or no instead of "press 1".
3. **The webhook transcript is in English.** The `interaction_transcript` arrives as `{role, en_text}` turns, and the original-language transcript is only on the Analytics interactions API. The app therefore uses the transcript only as a fallback for a clear yes, no or "stop", and stores nothing from it.
4. **An inline webhook URL is not signed.** Sarvam signs stored webhook configs but not inline URLs, so `/call-webhook` checks a secret token of its own on every request, and refuses everything when no token is configured.
5. **A campaign cannot be started immediately.** A campaign starts itself at its `start_timestamp`, so if the teacher approves a 7 pm run at 7:05, the app asks her to choose a new time instead of creating a campaign that has already missed its start.
6. **Synchronous Saaras takes 30 seconds of audio per request.** A child reading a page takes a minute or more, so readings go to the Batch API, which keeps one continuous timeline of word timestamps.
7. **Parse has no page-range option** and is billed per page, so the app cuts out the one page the teacher asked for and uploads only that page.
8. **Saaras accepts at most 50 keyterms**, while a textbook page has more distinct words than that, so `choose_keyterms` uses the 50 slots on the longest and least common words and notes it in the report.
9. **An output variable's shape is only documented for enums.** `consent`, `handed_to_child` and `not_read_reason` are enums with documented values; `practised_words` is a list of words off tonight's page, which cannot be an enum. The docs do not say whether a free-text output variable arrives as a list or as one string, so [`practice.py`](backend/paathshaam/practice.py) accepts either and ignores anything else rather than guessing.

---

## Children's privacy

Paathshaam records children reading, so every rule below is enforced in code and covered by tests.

- **Consent comes first, from the parent's own voice.** A child is called only after their parent said yes on a consent call. The consent flag is set in exactly one place, from that call's webhook, and no route, button or demo mode can set it. Every number the app dials passes a consent filter in both SQL and Python, in line with India's DPDP Act 2023, which requires a parent's consent before a child's data is processed.
- **"Stop" is permanent.** If anyone says stop on any call, every child on that number is removed for good, and coming back requires a new consent call rather than a button.
- **Recordings are deleted after scoring.** The app downloads the recording, keeps only the child's channel, scores it and deletes every copy, even when scoring fails.
- **No audio or transcript is ever stored.** The database keeps only the page's words, the result for each word, what was heard in its place and the reading speed. A consent call stores only its decision and one line about how it was made.
- **The words the call practises are printed words, not the child's.** The practice at the end of each call is stored as the words off tonight's page that the call said, and the status a later reading gave each of them. Nothing the child said in the practice is recorded, and the practice itself is cut off the recording before the reading is scored, so it is never transcribed at all.
- **The register photo is deleted as soon as it is read**, even if Document AI fails.
- **Sarvam's own retention should be set to 1 day.** Sarvam keeps its own copy of each recording indefinitely until a data policy is set, and Voice Agents does not support zero retention, so the setup guide sets it to 1 day under Settings, Workspace, Data policy.
- **Parents' numbers are masked** to their last four digits on every screen except the one where the teacher checks the register against the paper.
- **Scores are a daily practice check, not an exam**, because the app cannot verify that the child, and not a sibling, is the one reading.

---

## Run it locally

```bash
python -m pip install -r backend/requirements.txt
cp .env.example .env            # on Windows: copy .env.example .env
# add your key from https://dashboard.sarvam.ai to .env as SARVAM_API_KEY

cd backend
python -m paathshaam.seed       # the demo account and its class, Class 3B;
                                # prints the login
python -m pytest                # 735 tests, no key or network needed
uvicorn paathshaam.api:app --reload --port 8000
```

Then open <http://127.0.0.1:8000> and sign in as `demo@paathshaam.app` with
`paathshaam-demo`, which is what the seed prints.

| Address | What it is |
|---|---|
| `/` | the landing page: what Paathshaam is |
| `/login` | sign in, or make an account |
| `/app` | the teacher's own page, where she sets tonight's page |
| `/demo` | a shortcut straight to the demo class's morning list |
| `/docs` | the API, as FastAPI documents it |

Every page but the first two sends a signed-out browser to `/login`, and every
route under `/api/` answers 401 without a session.

The landing page's libraries and typefaces (GSAP, ScrollTrigger, SplitText,
Lenis and the Google Fonts it uses) are committed under
[`frontend/vendor/`](frontend/vendor/) and loaded from there, so a slow or
blocked CDN cannot take the demo down with it. There is still no build step.

### Demo mode

Setting `PAATHSHAAM_DEMO=1` in `.env` runs the full flow without placing any phone calls. The consent filter, approval screen, database, screens and scoring engine are all the same as in a real run, and only the phone call is replaced. If you put a recording of a child reading at `recordings/demo/aarav.wav`, it is scored by the real pipeline with real Saaras transcription. Without a recording, a stand-in reading is generated from the page so the screens have something to show, and it is labelled `simulated` everywhere it appears. Demo mode never asks parents for consent, because a simulated yes is not consent.

### Running it for real

Real calls also need an agent created in the Sarvam dashboard, a phone number approved through KYC, and a public tunnel so Sarvam can send finished calls back to the app. [`agent/README.md`](agent/README.md) walks through every dashboard step, and [`backend/README.md`](backend/README.md) is the full developer guide, with a command-line tool for each part of the loop.

### Deploying the public demo

The demo is static, so there is no server to run and no environment variable to set on the host.

1. Rebuild the folder if anything in `frontend/` has changed: `cd backend && python -m paathshaam.export_demo`.
2. Commit `demo-site/`, `vercel.json` and `.vercelignore`, and push to GitHub.
3. On [vercel.com](https://vercel.com), sign in with GitHub and press **Add New… → Project**.
4. Under **Import Git Repository**, find `paathshaam` and press **Import**. (If it is not listed, press **Adjust GitHub App Permissions** and give Vercel access to the repository.)
5. On the configure screen:
   - **Framework Preset:** `Other`.
   - **Root Directory:** leave it as `./`, the repository root. Do **not** set it to `demo-site` — `vercel.json` lives at the root and is what points Vercel at `demo-site`, and Vercel only reads `vercel.json` from the root directory you choose.
   - **Build and Output Settings:** leave everything off. There is no build command and no install command; `vercel.json` already sets `"outputDirectory": "demo-site"`.
   - **Environment Variables:** add none. The demo needs no key, and nothing from `.env` is ever in the folder.
6. Press **Deploy** and wait for the build to finish.
7. Copy the deployment URL into the two places this README names it — the **Live demo** line at the top, and the **live demo** link under [Click through it yourself](#click-through-it-yourself).

Every later push to the default branch redeploys it.

---

## Other documents

| File | What it covers |
|---|---|
| [PROJECT.md](PROJECT.md) | What is being built, the core loop, the build order and what is left for later |
| [STORY.md](STORY.md) | Sunita's story and every sourced number with its link |
| [METHODOLOGY.md](METHODOLOGY.md) | How a reading is scored word by word, and why "unsure" exists |
| [backend/README.md](backend/README.md) | The developer guide, covering every module, command-line tool and flag |
| [agent/README.md](agent/README.md) | The Sarvam dashboard steps and the doc gaps found while building |
| [frontend/README.md](frontend/README.md) | The teacher's screens |
| [textbooks/README.md](textbooks/README.md) | How to add the real NCERT PDFs |
| [samples/README.md](samples/README.md) | The sample passages and the made-up class register |
| [video/README.md](video/README.md) | The demo video: the generation prompt, the captions and the look rules |

The NCERT and state-board textbook PDFs are not ours to redistribute, so they are not in this repository. No real child's name, number or voice is in it either, because the sample register, the sample passages and the demo class are all made up.

# Methodology: how Paathshaam scores a reading

The scoring is the technical heart of Paathshaam. It has to be fair to the child, so the rule throughout is that the app only marks a word wrong when it is confident the child said something else.

## 1. Getting clean audio

- Each reading call is recorded by Sarvam Voice Agents as one stitched stereo
  WAV, with the **caller on the left channel and the agent on the right**.
  Paathshaam downloads it from the Analytics recordings endpoint and keeps only
  the left channel, so the agent's voice and most room noise are left out.
- The audio is treated as phone quality (8 kHz mono). Voice Agents hands
  telephony recordings back at 11.025 kHz, and during development every test
  recording is converted to 8 kHz mono too, so accuracy is measured on the same
  kind of audio the real calls produce.
- A synchronous Saaras request takes at most 30 seconds of audio, and a child
  reading a textbook page takes a minute or more. So **readings longer than 30
  seconds go to the Saaras Batch API by default**, which takes the whole
  recording in one job (up to two hours) and returns word timestamps on the
  file's own timeline, with no splicing of offsets. Only readings that already
  fit inside one request use the synchronous endpoint; splitting at silences is
  kept as a fallback for when the batch job fails or is turned off.

### Cutting the reading off the practice

A reading call no longer ends when the child says "हो गया". The agent praises
them, practises up to three of the words they found hard, then asks two short
questions about the page, and only then says goodbye - and when the child read a
page on an earlier evening it opens by asking one question about *that* story,
before today's reading. So one recording now holds several things, in this
order:

    [greeting] [recall question] [the child reads the page]
    [praise] [practice] [two questions about the page] [goodbye]

Only the reading is a reading, and **only the reading is scored**. Two things go
wrong if the rest is left on the end. Every practised word would reach Saaras
twice, the second time right after the agent had read it out loud, so the child
would be marked on words the app had just said to them. And the answers to the
questions are the child's **own sentences**, not the page's, so the aligner would
line them up against the page and read them as a misreading of it. Those are the
two things the scoring must never do.

The cut is found on the **agent's own channel**, which the stereo recording
already gives us. The agent is told to stay silent for the whole reading, and a
textbook page takes well over a minute, so on that channel the reading is a
longer silence than anything else on the call. So:

1. the stretches where the agent is speaking are found on its channel, the same
   way silences are found anywhere else in Paathshaam - above this channel's own
   noise floor, not above absolute zero, because a phone line is never silent.
   A run shorter than `practice_min_agent_speech_seconds` (0.4 s) is a click or
   a word of the child's bleeding across the channels, not a turn;
2. the longest gap between two of those turns that is at least
   `practice_min_reading_gap_seconds` (20 s) long is taken to be the reading;
3. the cut is where the agent **next starts speaking**, which is the praise.

The questions on the end do not change that, and it is worth saying why the rule
is "the longest gap" rather than "the first gap over twenty seconds". The
question part puts more agent turns after the cut, and a child thinking about a
*why* question can be quiet for a good while - but the agent speaks between
every question, and a page takes well over a minute to read aloud. A thinking
pause longer than a whole page read aloud is not a thing that happens, so the
reading wins. `test_practice.py` builds a channel with the whole new shape of the
call in it - greeting, 95 s of reading, praise, three practised words, two
questions with 18 s and 25 s of thinking after them - and checks that the cut is
still the praise.

The child's channel is then kept up to that point and goes into the engine
exactly as before: the same alignment, the same "unsure" rule, the same words
correct per minute, measured over the reading and nothing else.

Two cases produce no cut, and in both the whole recording is scored rather than
anything being thrown away, with a line on the teacher's report saying so: a
**mono recording**, which has no agent channel to read, and a call the agent
**never went quiet on** for twenty seconds, which is a call with no reading in
it - the child was out, or the parent talked it through.

The words the call practised are stored separately, next to the scores, and are
never scored as reading. So are the marks for the questions.

## 2. Writing down exactly what the child said

- The reading goes to Saaras in **verbatim mode**, so the transcript keeps the
  child's mistakes instead of correcting them into the right word. Verbatim is
  available on both the synchronous and the batch endpoint, and Paathshaam uses
  it on both.
- The words of tonight's passage are passed as **keyterms**, which helps Saaras
  recognise the words the child is meant to read, including names and less
  common words. Saaras accepts **at most 50 keyterms of 64 characters each**,
  and only on `saaras:v4`. A textbook page usually has more than 50 distinct
  words, so `choose_keyterms` spends the 50 slots where recognition needs the
  help: it normalises each passage word, drops anything shorter than two
  letters, drops a built-in list of Hindi, Marathi and English function words
  ("और", "आहे", "the"), keeps one entry per distinct word, and then ranks what
  is left **longest normalised form first, ties broken alphabetically** so the
  same page always produces the same 50. Names and long uncommon words win the
  slots; "और" does not. The teacher's report says so whenever a page had more
  distinct words than slots.
- Saaras returns **word-level timestamps** - a `words` list of `{text, start,
  end}` - which give each word's start and end time in seconds. This needs
  `saaras:v4` and `timestamp_granularity="word"`, and it works in verbatim
  mode. A word Saaras could not time comes back with `start` and `end` as null,
  and an untimed word is never marked wrong.

## 3. Putting both texts in the same form

- The printed passage and the transcript can come back in different scripts or spellings, so both are passed through **Mayura** transliteration into one script, then lowercased with punctuation removed.

## 4. Lining the child's words up against the page

- **A printed word that came back broken in two is put back together first.**
  Saaras hands a hyphenated word like "सुबह-सुबह" back as two words, and a
  compound like "देखकर" can come back as "देख" + "कर". Any run of up to three
  adjacent transcript words whose normalised forms spell a normalised passage
  word is joined into one, spanning the first part's start to the last part's
  end, because the child read that word correctly and the app's own
  tokenisation must not turn it into a mistake. A run is never joined when one
  of its own parts already spells that passage word, so a repeated word stays
  visible as a word said twice, and never across a silence longer than
  `max_merge_gap_seconds` (0.25 s), because a child who stopped for two seconds
  in the middle of a word has hesitated and the teacher has to see it.
- The two word lists are aligned with a sequence alignment (Needleman-Wunsch
  style), where an exact match scores highest, a near match (small edit distance
  after normalisation) scores partly, and an insertion or skip costs a penalty.
- Each word of the printed passage then gets one status:
  - **Correct:** the child said this word.
  - **Wrong:** the child said a different word in its place, and the app has no
    reason to doubt what it heard.
  - **Skipped:** the child left this word out.
  - **Unsure:** the app will not judge this word.

### How "unsure" is actually decided

This plan originally assumed Saaras returns a confidence score per word. **It
does not.** The documented response carries only `text`, `start` and `end` per
word; the only confidence-like field, `language_probability`, is about the
detected language and not about the transcript. So "unsure" is decided from
four signals the engine can measure for itself, checked in this order:

1. **A near miss.** When the word Saaras heard is between
   `unsure_similarity` (0.60) and `correct_similarity` (0.85) alike to the
   printed word, the app cannot tell a child's slip from a mishearing, so the
   word is unsure rather than wrong.
2. **One letter away from the printed word.** A short word loses half its
   similarity to a single letter: "ने" heard as "ना" is only 50% alike, which
   would fall below the near-miss band. One letter is exactly what a phone line
   invents, so any word within `unsure_max_edit_distance` (1) letters of the
   printed word is unsure whatever the similarity says.
3. **The recording started before the transcript did.** When the first word
   Saaras timed starts `late_start_seconds` (1.0) or more into the recording,
   the opening of the reading never reached the transcript at all, so the
   passage words before that first word are unsure rather than skipped: the
   child may well have read them. Only the words before the first word heard
   are covered, so a skip in the middle of the page is still a skip.
4. **Audio that is not clear above this call's noise floor.** A phone line is
   never silent, so each word's loudest frame is measured against the 10th
   percentile of the call's own frame energy. A word sitting fewer than
   `min_clarity_db` (6 dB) above that floor is unsure. So is a word with no
   timestamp, a word touching a cut made without a pause, and a gap in the
   reading whose neighbouring words have either problem.

A word that is clearly correct stays correct even over bad audio: the rule only
ever protects the child, and never takes a correct word away.

- Unsure words are left out of **both halves** of the accuracy fraction, so they
  neither help nor hurt the child, and the teacher sees them in grey rather than
  red.

## 5. Reading speed

- **Words correct per minute (WCPM)** is the standard measure of oral reading fluency, and it is what PARAKH and NIPUN Bharat use.
- Paathshaam calculates it from the word timestamps, from the first spoken word to the last, not from the length of the call, so the time spent greeting the parent or handing over the phone does not count.

## 6. The teacher's list

- A child is flagged as needing help when their WCPM is below the grade-level
  target the teacher's state uses, or when the share of wrong and skipped words
  passes a set threshold. The default target is **60 words correct per minute**,
  which is NIPUN Bharat's goal for the end of Class 3, and the default error
  share is 20%. Both values can be changed per run or per state.
- Children who were not reached, or who said they did not have the book, appear separately with that reason instead of a score.

## 7. Did the practice work, and when the teacher is told

The point of practising on the call is that most hard words should never reach
the teacher at all: the call says them, the child repeats them, and by the next
evening or the one after the child reads them. She is told only about the words
where that did not happen.

- **A practised word is judged by the next reading that contains it.** Not by
  the same call - the practice happens *after* the page has been read, so
  tonight's practice is about tomorrow's reading - and not by a page the word is
  not printed on, which says nothing either way and leaves the word waiting.
  "Next" is the run's own call time, not the order the rows happened to be
  written in, so an evening scored late is still the evening it was.
- Each judged word is recorded as **correct**, **wrong** or **unsure**, from the
  status the scoring engine gave it. A word left out of a later reading counts
  as wrong: a child who skips a word they were practised on has not learnt it.
  A word printed twice on a page and read right once counts as read.
- **Unsure never counts as still wrong.** This is the same rule the per-word
  scoring follows, carried into the alert. An unsure reading is not evidence, so
  it can never on its own put a word in front of the teacher, and it never
  undoes a word she has seen the child read correctly. What it does not do is
  wipe out an earlier *wrong* reading: a word practised twice, read wrong the
  one time the app could judge it and unclear since, still reaches her, because
  the help has had its chances and nothing has yet shown it working. The cost of
  being wrong there is her glancing at a word the child may already have learnt,
  not a child marked wrong on a bad line.
- **The teacher is alerted only when the help has had its chances.** A word has
  to have been practised on at least `practice_alert_evenings` separate evenings
  - **2** by default, changeable in `config.py` or with
  `PAATHSHAAM_PRACTICE_ALERT_EVENINGS` - *and* still be wrong on the latest
  reading that judged it. Two practices of the same word on one evening count as
  one evening, because an evening is a reading.
- Below that threshold she is not interrupted at all. That is what makes this a
  second teacher rather than one more thing on her list: the morning page asks
  something of her only once the call has tried twice and failed.

The morning list therefore shows, per child: the words **practised on the call**
last night, the words that **improved after practice**, and an **alert naming
the exact word** when the help has not worked yet.

## 8. Did the child understand it, and do they still remember it?

Everything above answers *can this child say the words on the page*. It does not
answer whether anything on the page reached them, which is the other half of
reading more and remembering it. This is how that half is answered, and it is
answered the same way: carefully, and never to the child's cost.

### The two questions

When the teacher presses Confirm, **Sarvam 105B writes two questions** from the
text she has just confirmed, in the class's own language, each with the answer
the page gives and the two to four words that answer really turns on:

* one **what happened** question, whose answer is a fact stated on the page;
* one **why** question, whose answer is a reason the page itself gives.

No opinion questions. "Did you like the story?" cannot be marked fairly, and a
child who answers it honestly would be marked down for it. Everything asked is
answerable from the page alone, and `check_questions` refuses the model's reply
outright - rather than patching it up - on any of six counts: the wrong number of
questions, the wrong kinds or the wrong order, an empty question or answer, a
question longer than a Class 3 child can hold in their head, a key point that is
**not actually printed on the page**, or an expected answer less than half of
which comes off the page. A page it will not write a fair question about simply
has no questions that evening, and the call reads it and practises the hard words
as before.

**No question is ever written from unconfirmed text.** That is the confirm
screen's whole safety rule, and a question is the same thing in another shape: it
is read to the child and the child is marked on it. So `save_run_questions`
refuses a run no teacher has confirmed, in the store rather than in the API, for
the same reason and in the same place `approve_run` refuses to call a class on an
unconfirmed page. The teacher then reads both questions on that screen and can
correct either, or delete both - and deleting both is a real answer, saved as
one.

### On the call

After the practice, the agent asks them one at a time, kindly. It asks the
question as written, goes quiet, and praises whatever comes back. A child who is
silent is asked **once** more in simpler words, and then told the answer warmly
and moved on. It never says an answer was wrong, never gives a score, and never
asks a third question. At the end of the call a child should not feel they have
been tested.

**The questions must fit inside the seven minutes.** If fewer than
`min_question_seconds` (90 s) are left when the practice finishes, they are
skipped and the teacher is told *skipped, out of time* - not that the child did
not understand. Ninety seconds is two questions, a wait for each answer, and room
to say the answer warmly; less than that is a child cut off mid-sentence by a
call that hangs up, which is worse than not being asked. The agent is told to
make that call itself, and because the docs do not say whether a prompt can
reason about how much of a call is left, **the backend checks it too** from the
call's own duration.

### Marking the answers, after the call

Each answer is compared with the expected answer and marked **understood**,
**partly**, **not** or **unsure**, with one line the teacher can read.

* The comparison is on **content words** - the key points the question turns on,
  with the function words dropped on both sides - so a child who says the right
  thing in their own words is understood, and "because" and "और" never earn a
  mark. At or above `understood_share` (0.60) of what the answer turns on is
  *understood*; at or above `partly_share` (0.25) is *partly*.
* **Any language, including a mix.** The question is asked in the language of
  the call; the answer may come back in Hindi, in the home language, in both, or
  with an English word in the middle. The words are normalised the aligner's way
  first, so a different spelling or a nukta is not a different word.
* **A child is never marked "not" on an answer the app could not hear.** This is
  the per-word *unsure* rule carried into comprehension. No answer in the
  transcript, or an answer too short to be evidence, is *unsure* and counts as
  nothing either way. A child who says in so many words that they do not know is
  marked *not*, because that is an answer and the teacher needs to see it.
* **We cannot tell whether a parent helped, so we do not guess.** What was said
  is marked as what was said.

The transcript it is marked against is the **original-language** one, from
`GET /api/analytics/v1/{org}/{ws}/{app}/transcripts/{interaction_id}`, not the
webhook's own `interaction_transcript`: that one carries `en_text`, an English
translation, and an answer translated into English cannot be compared with an
answer the page gives in Hindi. The agent also marks each answer live, as an
enum, but that is a **fallback** for a call whose transcript could not be
fetched - rougher, with no comparison behind it - and it is labelled as the
agent's wherever it is shown.

**Nothing the child said is kept.** The transcript is read while the recording is
being scored and goes with the audio; only the mark and the one-line reason reach
the database. There is deliberately no output variable carrying an answer.

### Asking again, a day later and three days later

A story the child could answer about the same evening may be gone by the
weekend, so each story is asked about again: **once the next evening, and once
more three evenings later**. The call opens with it, before today's reading, and
it is always the *what happened* question - a *why* question three evenings later
asks a seven-year-old to reason about something they may only half recall.

One recall question per call. A child with two stories due is asked about the
**older** one, because that is the one closest to being forgotten - which means
the two recalls are two different evenings, so the teacher's page reads them off
the child's history rather than off one call. A story is never asked about twice
for the same evening, and a child who was not reached on the night a story was
read is never asked about it: they never heard it.

### What the teacher is told

Per child, the morning list shows **understood today** and **remembered after 1
day** / **after 3 days**. An evening is only *understood* when every question it
could judge was understood; one *not* among them makes it *partly*.

She is asked to do something about it only after **two evenings in a row** that
the app could actually judge - `understanding_alert_evenings`, 2 by default. One
bad evening is a tired child at eight o'clock, not a child the reading is failing
to reach. An evening with nothing judged, or whose questions were skipped for
time, **neither breaks the run nor lengthens it**: it is passed over, exactly as
an unsure word is passed over in the practice alert. A *partly* breaks it, because
the alert is for a child the reading is not reaching at all.

## 9. Honest limits

- The app cannot verify that the child, and not a sibling or parent, is reading, so the list is a daily practice check, not an exam.
- Accuracy on children's voices over a phone line is the biggest risk and is measured first, on real recordings, before anything else is built. The measured accuracy is reported honestly in the submission.
- Recordings are deleted after scoring, and only scores and word results are
  kept. The words the call practised are kept too: they are printed words off
  the page, not anything the child said.
- **The agent's live choice of words is rougher than the scoring.** On the call
  the agent compares what it heard against `passage_text` itself, mid-call, with
  no transcript, no transliteration and no alignment behind it, so it is less
  precise than the after-call scoring and it may practise a word the child read
  perfectly well. That is harmless by construction: the agent never says a word
  was wrong, so an extra word is one more word read together and praised, and
  the teacher's list is built from the scoring engine's verdicts, never from the
  agent's guess. Nothing the agent chooses can mark a child wrong.
- **The practice is unproven until a real call.** The prompt, the two new
  variables and the cut between the reading and the practice have all been built
  and unit tested, and none of them has been through a telephone. Whether the
  agent really stays silent through the reading and then practises exactly three
  words, whether `practised_words` comes back as a list or a string, and whether
  a whole page fits in an agent variable at all, can only be settled on the first
  real call. `agent/reading_agent.yaml` says the same.
- **The questions are rougher than the reading, and rougher on purpose.** The
  answers are marked by comparing content words, not by a model: the one paid
  call this whole feature makes is the 105B call that writes the questions. So a
  child who answers correctly in words that share nothing with the page can be
  marked *partly* rather than *understood*. The thresholds are set to make that
  the direction it errs in - 60% of what an answer turns on, not all of it - and
  the *unsure* rule means the app declines to judge rather than marking a child
  *not* when it is not confident. Marking the answers with 105B as well is the
  obvious next thing, and it is a per-call cost rather than a per-page one, which
  is why it is not in this version.
- **The questions have never been through a telephone either.** Whether the agent
  really asks exactly two, waits, asks once more in simpler words and then gives
  the answer warmly; whether it skips them and fills in `questions_skipped`
  rather than being cut off by the seven-minute cap; and whether `recall_question`
  arriving empty really does make it skip the opening rather than ask a blank
  question - all of that is prompt behaviour, unit tested in the backend and
  unproven on a call. `agent/reading_agent.yaml` says the same.
- **The reading/practice cut has been tested on built audio, not on a real
  recording.** Its rule is unit tested against hand-made agent channels; the
  twenty-second threshold is a judgement about how long a child takes over a page
  and how long a pause in a conversation lasts, and the first real recording is
  what will confirm it.

# Samples

Three short reading passages, and one made-up class register page.

## Reading passages

Three short Class 3 level passages to record children reading, two in Hindi and
one in Marathi. Each is about 60 words, which is roughly a minute of reading at
NIPUN Bharat's Class 3 target of 60 words correct per minute - past the 30
seconds a synchronous Saaras request takes, so a reading of either goes to the
Saaras Batch API in one piece.

| File | Language | `--lang` | Words |
|---|---|---|---|
| `hindi_class3_baag.txt` | Hindi | `hi-IN` | 60 |
| `marathi_class3_shala.txt` | Marathi | `mr-IN` | 56 |
| `hindi_class3_kisan_aur_bhalu.txt` | Hindi | `hi-IN` | 122 |

`hindi_class3_kisan_aur_bhalu.txt` is **the farmer and the bear**, and it is the
page the static demo uses to show the understand-and-remember step: it is a
story with something to ask about, which a description of a garden is not. It
sits at page 115 of the demo's made-up book, is read three evenings before
tonight, and the demo's calls then ask about it again one evening later and
three evenings later. Like the other two it is written for testing - a short
retelling of a folk tale in our own words, not a page out of anybody's
textbook.

These are written for testing, not taken from a textbook. Once Document AI is
wired up (build step 2) the passage comes from the real NCERT or Balbharati page
instead.

## Recording over a real phone call

1. Put the passage on a screen or print it for the child.
2. Call the phone the child is on and record the call (any recorder; a real
   reading call is placed and scored by `python -m paathshaam.call_one`, which
   gets the stereo recording from Sarvam Voice Agents and keeps the child's own
   channel - see `agent/README.md`).
3. Save the recording as WAV, MP3, FLAC, OGG or OPUS. For M4A, AMR or WMA,
   convert to WAV first.
4. Score it:

   ```
   cd backend
   python -m paathshaam.score --audio ../recordings/aarav.wav \
       --passage ../samples/hindi_class3_baag.txt --lang hi-IN
   ```

Recordings belong in `recordings/`, which `.gitignore` excludes: a child's audio
is never committed, and the real pipeline deletes it once the reading is scored.


## The synthetic test reading

`readings/` holds one labelled test reading and its paperwork. It is **not a
child**: it is Bulbul reading a deliberately corrupted copy of
`hindi_class3_baag.txt`, pitch-raised to sound younger and mixed with light
phone-line noise, with four mistakes planted in it on purpose - one skipped
word, one word misread as a similar one, one repeated word, and about two
seconds of hesitation before a hard word.

| File | What it is |
|---|---|
| `synthetic_mistakes.json` | the answer key, written **before** the audio was made |
| `synthetic_child_reading.text.txt` | the corrupted text Bulbul was given |
| `synthetic_child_reading.wav` | the reading itself (git-ignored, like every WAV here) |
| `synthetic_child_reading.report.json` | the score the real engine gave it |
| `synthetic_check.json` | how the engine was marked against the key |
| `synthetic_child_reading.report.before_fixes.json` | the score before the split-word and late-start fixes, kept so the README's before figures can be checked |
| `synthetic_child_reading.no_keyterms.report.json` | the same audio scored with the page not sent to Saaras as keyterms |
| `synthetic_child_reading.no_keyterms.words.json` | the words Saaras returned on that run, so every later comparison costs nothing |

Rebuild it with `python scripts/make_synthetic_reading.py` from `backend/`,
which spends about 0.9 credits and nothing at all if the files are already
there. The results are written up in
[the README](../README.md#testing-on-a-planted-mistake-reading). The reading
appears on the demo morning list labelled *synthetic test reading (Bulbul voice,
planted mistakes)* and is never labelled real.


## The sample class register page

`class_register_sample.png` is one page of a class register, drawn by
`make_register.py`. **Every name and every number on it is invented**, and the
numbers follow India's usual placeholder pattern so nobody mistakes one for a
real family's. Nothing in Paathshaam dials a number that came off a photo
anyway: a child added from the register starts with no consent, and only a
parent's own yes on a consent call changes that.

Two faults are drawn on the page on purpose, because catching them is what the
teacher's check screen is for:

| Row | Fault | What she sees |
|---|---|---|
| 3 | the number has only nine digits | "the number has 9 digits, not 10" |
| 6 | the name is written faintly | Extract comes back under 80% sure, so the name is marked unclear |

Redraw it with `python samples/make_register.py`.

The names are in Latin letters rather than Devanagari because Pillow here is
built without Raqm and cannot shape Devanagari matras - it would draw them in
the wrong places and make a misleading test page. Many Maharashtra ZP registers
are kept in English, so this is a real register layout, but **the Devanagari
case is untested against the live API**: `register.INSTRUCTIONS` tells Extract
to keep whichever script it finds, and that is worth checking by hand with a
key before the demo.

### Reading it

From the teacher's page: open a class and press **Photograph the register
page**. The photo is deleted as soon as Document AI has read it, the rows come
back for her to check, and nothing is saved until she presses Save.

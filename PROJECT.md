# Paathshaam

An AI reading assistant that works like a second teacher. Every child in a class
reads tonight's textbook page aloud on a phone call; the call helps them with the
words they found hard and asks whether the page reached them; and the next
morning the teacher hears only about the children the help has not worked for.

Built for the Sarvam AI Year-End Hackathon 2026, Read More Books track.

## The problem

A government school teacher with 35 to 40 children cannot listen to each one read every day. Listening to one child takes about five minutes, so a proper reading check happens only a few times a year, and a child who is falling behind can go unnoticed for months. India's NIPUN Bharat mission set 2026-27 as the year every child should read by Class 3, yet in ASER 2024 only 23.4% of Class 3 children in government schools could read a Class 2 text, and over 1 lakh schools still have a single teacher (UDISE+ 2025-26). The tools that exist today, such as Wadhwani AI's reading assessment, still work one child at a time on the teacher's phone.

## What Paathshaam does

Paathshaam lets the whole class read to someone every evening without adding work for the teacher. She says the page once, the app calls every child's home at the time she chooses, the child reads the page aloud on that call, and the app scores each word against the printed page. The next morning she sees a short list of the children who need help, with the exact words each one got wrong, so she knows whom to sit with that day.

The call does not stop at listening. When the child has finished reading, the voice praises them by name and then says, in the family's own language, "come, let us read these words together", and practises up to three of the words they stumbled over: it says each word slowly, the child repeats it once, and it praises them whatever they say. It never tells a child a word was wrong, never gives a score, and never interrupts while the child is still reading. That is what makes Paathshaam a second teacher rather than only a check: most hard words are worked on the same evening they appear, by the call itself, and never have to reach the teacher at all.

Nor does it stop at the words. Reading a page aloud shows that a child can *say*
the words; it does not show that anything on the page reached them. So after the
practice the call asks two short questions about the page - one about what
happened, one about why - written by Sarvam 105B from the text the teacher
confirmed and corrected by her on screen. They are asked one at a time, kindly; a
child who does not know is told the answer warmly and the call moves on. And
because a story the child could answer about tonight may be gone by the weekend,
each story is asked about again the next evening and once more three evenings
later. The morning list therefore says, per child, **understood today** and
**remembered after 1 day** and **after 3 days** - and names the questions only
for a child the reading has not reached two evenings running.

She is told about a word only once that has not worked. Every practised word is checked on the child's next reading that has it on the page, and only when the same word is still being read wrong after the call has practised it on two separate evenings does her morning list raise an alert and name the word. A word the app would not judge never counts as still wrong.

A phone call is used because it reaches every home, whether the family has a smartphone or a basic phone, and there is nothing to install or read.

## The core loop

1. **The teacher says the page.** She signs in, picks the class, the book she has uploaded and the page — or presses the microphone and says "Class 3B, page 32", which Sarvam 105B turns into that same form for her to check. Document AI pulls the passage from the textbook PDF, she is shown **the page itself beside the text** and corrects any word, and only the text she confirms is read to the children or scored against. Confirming is also what produces the two questions: they are written from the confirmed text and from nothing else, and she reads and corrects them on that same screen.
2. **Every child gets a call and reads.** A Sarvam Voice Agents campaign calls each parent who agreed, in their language with a Bulbul voice, asks them to hand the phone to the child, and stays quiet while the child reads. Busy or unanswered lines are retried half an hour and an hour after the time she chose.
3. **The call helps with the hard words.** When the child says they are done, the voice praises them by name and practises at most three of the words they found hard, one repeat each, then says goodbye. The words it practised come back as an output variable on the call.
4. **The teacher gets a short list.** The child's side of the recording is cut where the agent starts speaking again after the reading, so only the reading is scored - never the practice and never the answers to the questions, which are the child's own sentences and not the page's. That part goes to Saaras in verbatim mode, the words are lined up against the page, and each word is marked right, wrong, skipped or unsure, with words correct per minute. The answers are marked separately, against the call's original-language transcript, as understood, partly, not or unsure - never *not* on an answer the app could not hear. Her list shows, per child, what the call practised, what has improved since, whether the page was understood tonight and whether an earlier story is still remembered, and an alert naming any word, or any story, the help has not worked on yet.

## One-time setup

- The teacher photographs her class register. The Extract API reads each row - roll number, child's name, parent's name, parent's number - which schools already collect on the UDISE+ student form. The photo is deleted the moment it has been read. She checks the rows on screen, where any number that is not ten digits and any name Extract was less than 80% sure of is marked, and she corrects one by saying "roll 12, number 98765 43210" - Saaras hears it, Sarvam 105B turns it into a row and a field, and the change is made only after she reads it back and confirms. Every child saved this way starts with no consent.
- Each parent gets one short consent call in their language and says yes or no out loud. (Not "or presses 1": Sarvam's docs say DTMF keypad input is planned and no webhook field reports a keypress, so there is nothing to press yet.) Only parents who say an explicit yes are ever called again, as India's DPDP Act 2023 requires a parent's consent before a child's data is used, and anyone who says "stop" on any call is never called again.

## Build order

1. **Done.** Scoring engine: phone-quality audio, Saaras verbatim transcript with timestamps, Mayura normalisation, word alignment, the "unsure" rule, words correct per minute.
2. **Done.** Passage extraction from textbook PDFs with Document AI Parse, plus the shelf of textbooks and the page cache.
3. **Done.** Evening calls with Voice Agents campaigns, the webhook, downloading the child's channel of each recording, and scoring it.
4. **Done.** Register photo with Document AI Extract and a spoken correction, consent calls, and the teacher's screens.
5. **Done.** A static public demo of the whole teacher flow, built from the real
   pipeline in demo mode by `backend/paathshaam/export_demo.py` and served from
   `demo-site/` on Vercel, with no backend and no calls.
6. **Done.** The call helps with the hard words: the agent praises the child
   and practises up to three of them, the reading is cut off the practice before
   scoring, each practised word is followed up on the child's next reading of a
   page it appears on, and the teacher is alerted only after two evenings of
   practice have not worked. Unproven on a real call; see
   [METHODOLOGY.md](METHODOLOGY.md#9-honest-limits).
7. **Done.** Teacher sign-in, her profile, and the textbook upload with a
   confirm step: every page and route needs a signed-in teacher and shows her
   only her own classes; she uploads the class's textbook once and picks the
   page; and the page itself is shown beside the extracted text, where she
   corrects any word and confirms it. Only confirmed text is ever read to a
   child or scored against, and `approve_run` refuses an unconfirmed page.
8. **Done.** Did the child understand it, and do they remember it: Sarvam 105B
   writes two questions from the page the teacher confirms, she corrects them on
   the confirm screen, the call asks them kindly after the practice and opens
   with one recall question about a story read one or three evenings earlier, the
   answers are marked against the call's original-language transcript as
   understood, partly, not or unsure, and the morning list shows "understood
   today" and "remembered after 1 day / after 3 days" with an alert only after
   two evenings in a row. Unproven on a real call; see
   [METHODOLOGY.md](METHODOLOGY.md#9-honest-limits).
9. **Next.** Demo video and submission.

The whole loop runs: she says the page, every consented child is called, reads,
is helped with the words they found hard and is asked whether any of the page
reached them, and the next morning she gets a short list - with an alert only
where the help has not worked. 829 tests run with no API key, no recordings, no
textbook PDF and no phone line. What is still simulated,
and the gaps found in Sarvam's docs, are set out honestly in
[README.md](README.md#what-is-real-and-what-is-simulated).

## Later, not for the hackathon

- Marking the answers with Sarvam 105B rather than by comparing content words.
  It would be more forgiving of a child who answers correctly in words the page
  does not use - but it is a cost per call rather than per page, which is why
  this version compares offline and errs towards *unsure*.
- A one-line result for the parent at the end of each call.
- A spoken morning summary call to the teacher.
- Each child's progress over weeks.

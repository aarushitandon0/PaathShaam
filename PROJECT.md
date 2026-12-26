# Paathshaam

Every child in a class reads tonight's textbook page aloud on a phone call, and the next morning the teacher knows exactly who is stuck and on which words.

Built for the Sarvam AI Year-End Hackathon 2026, Read More Books track.

## The problem

A government school teacher with 35 to 40 children cannot listen to each one read every day. Listening to one child takes about five minutes, so a proper reading check happens only a few times a year, and a child who is falling behind can go unnoticed for months. India's NIPUN Bharat mission set 2026-27 as the year every child should read by Class 3, yet in ASER 2024 only 23.4% of Class 3 children in government schools could read a Class 2 text, and over 1 lakh schools still have a single teacher (UDISE+ 2025-26). The tools that exist today, such as Wadhwani AI's reading assessment, still work one child at a time on the teacher's phone.

## What Paathshaam does

Paathshaam lets the whole class read to someone every evening without adding work for the teacher. She says the page once, the app calls every child's home at a set time, the child reads the page aloud on that call, and the app scores each word against the printed page. The next morning she sees a short list of the children who need help, with the exact words each one got wrong, so she knows whom to sit with that day.

A phone call is used because it reaches every home, whether the family has a smartphone or a basic phone, and there is nothing to install or read.

## The core loop

1. **The teacher says the page.** On her one page she presses the microphone and says "Class 3B, page 32". Sarvam 105B turns that into the class and page, Document AI pulls the passage from the official textbook PDF, and she checks it and presses "Call tonight".
2. **Every child gets a call and reads.** A Sarvam Voice Agents campaign calls each parent who agreed, in their language with a Bulbul voice, asks them to hand the phone to the child, and stays quiet while the child reads. Busy or unanswered lines are retried at 7:30 and 8 pm.
3. **The teacher gets a short list.** The child's side of the recording goes to Saaras in verbatim mode, the words are lined up against the page, and each word is marked right, wrong, skipped or unsure, with words correct per minute.

## One-time setup

- The teacher photographs her class register. The Extract API reads each row - roll number, child's name, parent's name, parent's number - which schools already collect on the UDISE+ student form. The photo is deleted the moment it has been read. She checks the rows on screen, where any number that is not ten digits and any name Extract was less than 80% sure of is marked, and she corrects one by saying "roll 12, number 98765 43210" - Saaras hears it, Sarvam 105B turns it into a row and a field, and the change is made only after she reads it back and confirms. Every child saved this way starts with no consent.
- Each parent gets one short consent call in their language and says yes or no out loud. (Not "or presses 1": Sarvam's docs say DTMF keypad input is planned and no webhook field reports a keypress, so there is nothing to press yet.) Only parents who say an explicit yes are ever called again, as India's DPDP Act 2023 requires a parent's consent before a child's data is used, and anyone who says "stop" on any call is never called again.

## Build order

1. **Done.** Scoring engine: phone-quality audio, Saaras verbatim transcript with timestamps, Mayura normalisation, word alignment, the "unsure" rule, words correct per minute.
2. **Done.** Passage extraction from textbook PDFs with Document AI Parse, plus the shelf of textbooks and the page cache.
3. **Done.** Evening calls with Voice Agents campaigns, the webhook, downloading the child's channel of each recording, and scoring it.
4. **Done.** Register photo with Document AI Extract and a spoken correction, consent calls, and the teacher's four screens.
5. **Done.** A static public demo of the whole teacher flow, built from the real
   pipeline in demo mode by `backend/paathshaam/export_demo.py` and served from
   `demo-site/` on Vercel, with no backend and no calls.
6. **Next.** Demo video and submission.

The whole loop runs: she says the page, every consented child is called and
reads, and the next morning she gets a short list. 569 tests run with no API
key, no recordings, no textbook PDF and no phone line. What is still simulated,
and the gaps found in Sarvam's docs, are set out honestly in
[README.md](README.md#what-is-real-and-what-is-simulated).

## Later, not for the hackathon

- The agent saying a child's hardest words and having them repeat.
- A one-line result for the parent at the end of each call.
- A spoken morning summary call to the teacher.
- Each child's progress over weeks.

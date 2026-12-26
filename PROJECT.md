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

- The teacher photographs her class register. The Extract API reads each child's name and parent's number, which schools already collect on the UDISE+ student form. She corrects anything unclear by saying it aloud.
- Each parent gets one short consent call in their language and says yes or no out loud. (Not "or presses 1": Sarvam's docs say DTMF keypad input is planned and no webhook field reports a keypress, so there is nothing to press yet.) Only parents who say an explicit yes are ever called again, as India's DPDP Act 2023 requires a parent's consent before a child's data is used, and anyone who says "stop" on any call is never called again.

## Build order

1. Scoring engine: phone-quality audio, Saaras verbatim transcript with timestamps, Mayura normalisation, word alignment, the "unsure" rule, words correct per minute.
2. Passage extraction from textbook PDFs with Document AI.
3. Evening calls with Voice Agents campaigns, and downloading the child's channel of each recording.
4. Register photo, consent calls and the teacher's one page.
5. Demo video and submission.

## Later, not for the hackathon

- The agent saying a child's hardest words and having them repeat.
- A one-line result for the parent at the end of each call.
- A spoken morning summary call to the teacher.
- Each child's progress over weeks.

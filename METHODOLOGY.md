# Methodology: how Paathshaam scores a reading

The scoring is the technical heart of Paathshaam. It has to be fair to the child, so the rule throughout is that the app only marks a word wrong when it is confident the child said something else.

## 1. Getting clean audio

- Each reading call is recorded by Sarvam Voice Agents with the caller and the agent on separate channels. Paathshaam downloads the recording and keeps only the child's channel, so the agent's voice and most room noise are left out.
- The audio is treated as phone quality (8 kHz mono). During development every test recording is converted to this, so accuracy is measured on the same kind of audio the real calls produce.
- Saaras takes about 30 seconds per standard request, so readings are split at natural pauses using silence detection, and each chunk keeps its time offset so the timings can be joined back up. The batch API is the alternative for long readings.

## 2. Writing down exactly what the child said

- Each chunk goes to Saaras in **verbatim mode**, so the transcript keeps the child's mistakes instead of correcting them into the right word.
- The words of tonight's passage are passed as **keyterms**, which helps Saaras recognise the words the child is meant to read, including names and less common words.
- Saaras returns **word-level timestamps**, which give each word's start and end time.

## 3. Putting both texts in the same form

- The printed passage and the transcript can come back in different scripts or spellings, so both are passed through **Mayura** transliteration into one script, then lowercased with punctuation removed.

## 4. Lining the child's words up against the page

- The two word lists are aligned with a sequence alignment (Needleman-Wunsch style), where an exact match scores highest, a near match (small edit distance after normalisation) scores partly, and an insertion or skip costs a penalty.
- Each word of the printed passage then gets one status:
  - **Correct:** the child said this word.
  - **Wrong:** the child said a different word in its place, and the app is confident about what was said.
  - **Skipped:** the child left this word out.
  - **Unsure:** the transcript for this word has low confidence or the audio is unclear, so the app does not judge it.
- The "unsure" rule protects the child: a word the app may have misheard is never counted as wrong, and the teacher sees it in grey rather than red.

## 5. Reading speed

- **Words correct per minute (WCPM)** is the standard measure of oral reading fluency, and it is what PARAKH and NIPUN Bharat use.
- Paathshaam calculates it from the word timestamps, from the first spoken word to the last, not from the length of the call, so the time spent greeting the parent or handing over the phone does not count.

## 6. The teacher's list

- A child is flagged as needing help when their WCPM is below the grade-level target the teacher's state uses, or when the share of wrong and skipped words passes a set threshold. Both values can be changed.
- Children who were not reached, or who said they did not have the book, appear separately with that reason instead of a score.

## 7. Honest limits

- The app cannot verify that the child, and not a sibling or parent, is reading, so the list is a daily practice check, not an exam.
- Accuracy on children's voices over a phone line is the biggest risk and is measured first, on real recordings, before anything else is built. The measured accuracy is reported honestly in the submission.
- Recordings are deleted after scoring, and only scores and word results are kept.

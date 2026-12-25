# Paathshaam backend: the scoring engine

Build step 1 only. A recording of a child reading plus the printed page go in;
a per-word report, words correct per minute, and a needs-help flag come out.
No calling and no teacher's page yet.

## Install

```
python -m pip install -r backend/requirements.txt
copy .env.example .env        # then put your key from dashboard.sarvam.ai in it
```

`.env` is git-ignored. The key is read from `SARVAM_API_KEY` and is never
printed, logged, or written into a report.

No ffmpeg is needed: `soundfile` bundles libsndfile, which reads WAV, FLAC,
OGG, OPUS and MP3. For M4A, AMR or WMA, convert to WAV first.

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
| `--wcpm-target 60` | change the speed at which a child is flagged |
| `--max-error-rate 0.15` | change the share of wrong words at which a child is flagged |
| `--no-colour` | plain text |

On Windows, if Devanagari shows as boxes, use Windows Terminal rather than the
old console host; the CLI already forces UTF-8 output.

## Test

```
cd backend
python -m pytest
```

All 106 tests run with **no API key and no recordings**: the alignment,
words-per-minute, normalisation and report tests use hand-made transcripts, the
audio tests generate their own tones, and the pipeline tests use a fake Sarvam
client.

## How a reading is scored

```
recording -> 8 kHz mono -> split at pauses (each chunk keeps its offset)
          -> Saaras verbatim + word timestamps + keyterms
          -> one script -> align against the page -> status per word
          -> words correct per minute -> needs help
```

| Module | Job |
|---|---|
| `audio.py` | 8 kHz mono conversion, silence detection, chunking, per-word clarity |
| `transcribe.py` | Saaras calls, keyterm selection, merging chunks onto one timeline |
| `normalize.py` | script detection, transliteration, case and punctuation folding |
| `align.py` | Needleman-Wunsch alignment and the per-word verdict |
| `fluency.py` | words correct per minute, error rate, the needs-help flag |
| `scoring.py` | wires the stages together |
| `score.py` | the CLI |
| `api.py` | FastAPI app, health check only so far |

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

# Sample passages

Two short Class 3 level passages to record children reading, one in Hindi and
one in Marathi. Each is about 60 words, which is roughly a minute of reading at
NIPUN Bharat's Class 3 target of 60 words correct per minute - past the 30
seconds a synchronous Saaras request takes, so a reading of either goes to the
Saaras Batch API in one piece.

| File | Language | `--lang` | Words |
|---|---|---|---|
| `hindi_class3_baag.txt` | Hindi | `hi-IN` | 60 |
| `marathi_class3_shala.txt` | Marathi | `mr-IN` | 56 |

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

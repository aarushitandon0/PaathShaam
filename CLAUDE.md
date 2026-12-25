# CLAUDE.md

Instructions for Claude Code working in this repository. Read PROJECT.md, STORY.md and METHODOLOGY.md (all in the repository root) before starting any task.

## Hard rules

- **Never run any git command.** No `git init`, `add`, `commit`, `push`, `branch`, `remote`, `stash` or `reset`. The owner creates the repo and makes every commit by hand. If a step would normally need git, skip it and say so.
- **Never hard-code, print or log the Sarvam API key.** Load `SARVAM_API_KEY` from `.env`. Keep `.env.example` up to date and `.env` in `.gitignore`.
- **Do not guess Sarvam APIs.** Before writing any call to a Sarvam product, read the official docs at https://docs.sarvam.ai (and the official SDK). If the docs are unclear or differ from this plan, stop and tell the owner instead of inventing endpoints or parameters.
- **Build only the core loop.** Teacher says the page → every child gets a call and reads → teacher gets a short list next morning. Anything else goes in the "Later" list in PROJECT.md, not in code.
- **Nothing for parents or children may need a smartphone, an app, a link, WhatsApp or reading.** They only ever answer a normal phone call.
- **Children's privacy first.** Keep only scores and word results. Delete call recordings after scoring. Never store a child's audio longer than needed. Only call parents who said yes on the consent call, and stop for good when anyone says "stop".
- **A child is never marked wrong on a word the app misheard.** Low-confidence words are "unsure", never "wrong".

## Stack

- Backend: Python 3.11, FastAPI, in `/backend`. Package name `paathshaam`.
- Storage: SQLite for the hackathon (classes, children, consent, readings, word results).
- Frontend: one simple teacher page in `/frontend` (the owner does the UI design; keep markup clean and easy to restyle).
- Tests: pytest. The alignment and words-per-minute logic must have unit tests that run without any API key.

## Sarvam products and their jobs

| Product | Job in Paathshaam |
|---|---|
| Voice Agents (campaigns, instant outbound, call recordings) | Consent calls and evening reading calls, retries, per-child details, recordings with the caller on its own channel |
| Saaras (speech-to-text) | Verbatim transcript of the child's reading, word timestamps, passage words as keyterms |
| Bulbul (text-to-speech) | The friendly voice in the family's language on every call |
| Document AI | Reading the chosen page from the official textbook PDF |
| Extract API | Reading names and parent numbers from a photo of the class register |
| Mayura (transliteration) | Putting the transcript and the passage into the same script before comparing |
| Sarvam 105B | Turning the teacher's spoken "Class 3B, page 32" into a class and page |

## Known limits to respect

- Saaras standard requests take about 30 seconds of audio: split longer audio at pauses and keep each chunk's time offset, or use the batch API.
- Phone audio is 8 kHz mono: test everything on audio converted to that.

## Code style

- Small, readable modules with docstrings. Type hints throughout.
- Every external call wrapped with clear errors and timeouts.
- After each task, tell the owner exactly how to run and test it, what you assumed, and what you didn't do.

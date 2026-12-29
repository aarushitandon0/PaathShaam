# demo-site

**Generated. Do not edit anything in this folder.**

Everything here is written by `backend/paathshaam/export_demo.py`. The screens
are copies of `frontend/`, which is the only place to change them, and the JSON
in `data/` is what every screen asked the API for when the real pipeline was run
in demo mode. Rebuild it with:

```bash
cd backend
python -m paathshaam.export_demo      # needs no API key
```

Vercel serves this folder as a static site; `vercel.json` in the repository root
says so. **The demo opens on `index.html`, which is the landing page** - what
this is and why it exists - and both of its *Sign in* buttons go to
`login.html`, the sign-in screen with the demo account printed on it. The
morning list this demo was built around is `report.html?run=1`.

Nothing here talks to a server. `static-demo.js` answers every `/api/...` fetch
out of `data/`, and every button that would place a call, ask for consent,
upload a photo, record the microphone or change data stays where it is and says
what it would have done.

About this particular build:

- Every screen's data here was produced by running the real pipeline in demo mode, with no API key and no phone line.
- Three of the four children are marked as consented for the demo, with the reason on each row. Meera is left without consent on purpose: she is the one who proves the rule, and she appears on no call list.
- demo data: "Class 3 Hindi, Veena, Unit 4" is on the shelf as the book she uploaded once. The row carries no file: the PDF is not ours to redistribute, and a static demo has no server to serve it from.
- demo data: Document AI Parse really did read this page, on 2026-12-29T10:55:04+00:00, and its blocks were saved so this demo can be rebuilt with no API key and without the textbook PDF. The text beside the page is produced from those blocks by the real cleanup.
- the cleanup dropped 6 of Document AI's 8 blocks before the child sees the page - the heading, the figure descriptions, the unit footer, the page number and the reprint line. The confirm screen shows all of them, kept and dropped alike.
- demo data: the two questions the call asks about page 115 are what Sarvam 105B actually wrote about it, saved from that one call and put back through the same six checks any model reply goes through. No model was called to build this demo.
- synthetic test reading: 26 Dec, page 115, was read as well. Nobody read it.
- demo data: the two questions the call asks about page 115 are what Sarvam 105B actually wrote about it, saved from that one call and put back through the same six checks any model reply goes through. No model was called to build this demo.
- synthetic test reading: 27 Dec, page 115, was read as well. Nobody read it.
- demo data: the two questions the call asks about page 115 are what Sarvam 105B actually wrote about it, saved from that one call and put back through the same six checks any model reply goes through. No model was called to build this demo.
- synthetic test reading: 28 Dec, page 115, was read as well. Nobody read it.
- demo data: Document AI tagged the story's first sentence as a headline, so the cleanup dropped it. On the confirm screen the teacher put it back, and it is her corrected text that the class is read and scored against. The confirm screen shows both.
- demo data: the page was confirmed exactly as the confirm screen confirms it, which is the step that lets the two questions be written from it. No question is ever written from unconfirmed text.
- demo data: the two questions the call asks about page 115 are what Sarvam 105B actually wrote about it, saved from that one call and put back through the same six checks any model reply goes through. No model was called to build this demo.
- DEMO MODE: no call was placed and no number was dialled. 3 children were scheduled exactly as a real run would schedule them.
- Aarav: simulated at 38 wcpm; practised “देखो”: still did not read it; practised “गेहूँ”: read it correctly this time; practised “बो”: read it correctly this time; the call practised “किसान”, “तो”, “गया”; the call asked 2 questions about page 115: not, not; the call opened by asking about page 115, read 3 evening(s) ago: not
- Diya: simulated at 72 wcpm; practised “कहा”: still did not read it; practised “और”: read it correctly this time; the call practised “कहा”, “मेरी”; the call asked 2 questions about page 115: understood, understood; the call opened by asking about page 115, read 3 evening(s) ago: partly
- Kabir: simulated at 64 wcpm; practised “बार”: read it correctly this time; practised “देखो”: still did not read it; practised “मेरी”: read it correctly this time; the call practised “ने”, “भालू”, “देखो”; the call asked 2 questions about page 115: understood, unsure; the call opened by asking about page 115, read 3 evening(s) ago: partly
- Every reading on this list is simulated from the page itself and is labelled 'simulated'. Put a scored reading in samples/readings/ and run this again to include a real one.

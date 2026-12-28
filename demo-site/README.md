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
says so. The landing page is `index.html`, and the morning list this demo was
built around is `report.html?run=1`.

Nothing here talks to a server. `static-demo.js` answers every `/api/...` fetch
out of `data/`, and every button that would place a call, ask for consent,
upload a photo, record the microphone or change data stays where it is and says
what it would have done.

About this particular build:

- Every screen's data here was produced by running the real pipeline in demo mode, with no API key and no phone line.
- Three of the four children are marked as consented for the demo, with the reason on each row. Meera is left without consent on purpose: she is the one who proves the rule, and she appears on no call list.
- synthetic test reading: 27 Dec was read as well, so the words the call practised that night could be judged on the next one. Nobody read it.
- synthetic test reading: 28 Dec was read as well, so the words the call practised that night could be judged on the next one. Nobody read it.
- DEMO MODE: no call was placed and no number was dialled. 3 children were scheduled exactly as a real run would schedule them.
- Aarav: simulated at 38 wcpm; practised “गाँव”: read it correctly this time; practised “एक”: read it correctly this time; practised “के”: still did not read it; the call practised “बाग”, “के”, “पेड़”
- Diya: simulated at 72 wcpm; practised “दिन”: read it correctly this time; practised “छोटे”: read it correctly this time; the call practised “एक”
- Kabir: synthetic test reading (Bulbul voice, planted mistakes), 120 wcpm
- One reading on this list is the synthetic test reading: Bulbul reading a deliberately corrupted copy of the page, with one skipped word, one misread word, one repeated word and a two-second hesitation written down before the audio was made. The real engine scored it, so its numbers are measured rather than made up, and it is labelled 'synthetic test reading (Bulbul voice, planted mistakes)' everywhere it appears. No child read it.

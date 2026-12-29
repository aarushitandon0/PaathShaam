/* Shared helpers for the teacher's screens.
 *
 * No framework and no build step: the backend returns JSON, these functions
 * fetch it and the page puts it in the DOM. Everything that comes back from the
 * API is written with textContent rather than innerHTML, so a child's name or a
 * textbook page can never be read as markup.
 */

/** Where the sign-in screen is.
 *
 * `/login` on a served app. The static demo has no server and no routes, so
 * `static-demo.js` sets `window.PAATHSHAAM_LOGIN_URL` to `login.html` before
 * this file loads, and everything that sends her to sign in follows it. */
const LOGIN_URL = window.PAATHSHAAM_LOGIN_URL || '/login';

/** The ?run= and ?child= on the current URL. */
function params() {
  return new URLSearchParams(location.search);
}

/** A refusal from the API as one line a teacher can read. */
function detailToText(detail, fallback) {
  if (detail && typeof detail === 'object') {
    const parts = [detail.error, detail.hint].filter(Boolean);
    if (detail.dashboard_steps) { parts.push(detail.dashboard_steps.join(' ')); }
    if (parts.length) { return parts.join(' — '); }
    return JSON.stringify(detail);
  }
  return String(detail || fallback || 'that did not work');
}

async function readError(response) {
  let detail;
  try {
    const body = await response.json();
    detail = body.detail ?? body;
  } catch (err) {
    detail = await response.text().catch(() => '');
  }
  return detailToText(detail, `${response.status} ${response.statusText}`);
}

async function getJSON(url) {
  const response = await fetch(url);
  if (!response.ok) { throw new Error(await readError(response)); }
  return response.json();
}

async function postJSON(url, body) {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  });
  if (!response.ok) { throw new Error(await readError(response)); }
  return response.json();
}

/** POST that hands back the parsed body even when the server refuses.
 *
 * A refusal is sometimes a question rather than an error - the late-approval
 * choice is a 409 carrying two options - so the screen needs the structure,
 * not just a line of text. */
async function postJSONDetail(url, body) {
  const response = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body ?? {}),
  });
  let payload = null;
  try { payload = await response.json(); } catch (err) { payload = null; }
  const detail = payload && payload.detail !== undefined ? payload.detail : payload;
  return { ok: response.ok, status: response.status, body: payload, detail };
}

async function postForm(url, formData) {
  const response = await fetch(url, { method: 'POST', body: formData });
  if (!response.ok) { throw new Error(await readError(response)); }
  return response.json();
}

/** Show the red banner at the top of the page. */
function showError(title, err) {
  const banner = document.getElementById('error');
  if (!banner) { return; }
  document.getElementById('error-title').textContent = title;
  document.getElementById('error-body').textContent =
    err && err.message ? err.message : String(err ?? '');
  banner.hidden = false;
  banner.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

function hideError() {
  const banner = document.getElementById('error');
  if (banner) { banner.hidden = true; }
}

/** The demo-mode banner, on every screen that can be in demo mode. */
function showDemoBanner(on) {
  const banner = document.getElementById('demo-banner');
  if (banner) { banner.hidden = !on; }
}

/** One <li> of a children list: a name, a pill, and the masked number. */
function childListItem(child, { pill } = {}) {
  const li = document.createElement('li');
  const name = document.createElement('span');
  name.className = 'name';
  name.textContent = child.name;
  li.appendChild(name);

  if (pill) {
    const tag = document.createElement('span');
    tag.className = 'pill';
    tag.textContent = pill;
    li.appendChild(tag);
  }

  const phone = document.createElement('span');
  phone.className = 'phone';
  phone.textContent = child.parent_phone_masked;
  li.appendChild(phone);

  if (child.why_not_called) {
    const why = document.createElement('span');
    why.className = 'why';
    why.textContent = child.why_not_called;
    li.appendChild(why);
  }
  return li;
}

/** A list of plain strings as <li> children of an element. */
function fillList(element, items) {
  element.innerHTML = '';
  (items || []).forEach((text) => {
    const li = document.createElement('li');
    li.textContent = text;
    element.appendChild(li);
  });
  return (items || []).length;
}

/* A red pen circle, drawn the way a teacher draws one: round the word, not
 * quite closed, and never twice the same. The wobble comes from a small
 * deterministic generator so a word keeps its own circle across a redraw. */
const SVG_NS = 'http://www.w3.org/2000/svg';

function penCircle(seedText) {
  let seed = 7;
  for (const character of seedText) {
    seed = (seed * 31 + character.codePointAt(0)) % 2147483647;
  }
  const next = () => {
    seed = (seed * 16807) % 2147483647;
    return (seed - 1) / 2147483646;
  };
  const j = () => next() * 6 - 3;
  const d = `M ${10 + j()} ${24 + j()} C ${6 + j()} ${4 + j()} ${90 + j()} ${j()} `
    + `${96 + j()} ${18 + j()} C ${100 + j()} ${36 + j()} ${14 + j()} ${42 + j()} `
    + `${5 + j()} ${26 + j()} C ${2 + j()} ${14 + j()} ${36 + j()} ${4 + j()} `
    + `${70 + j()} ${7 + j()}`;

  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('viewBox', '0 0 100 44');
  svg.setAttribute('preserveAspectRatio', 'none');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(SVG_NS, 'path');
  path.setAttribute('d', d);
  path.setAttribute('fill', 'none');
  path.setAttribute('stroke', 'currentColor');
  path.setAttribute('stroke-width', '2.2');
  path.setAttribute('stroke-linecap', 'round');
  path.setAttribute('vector-effect', 'non-scaling-stroke');
  svg.appendChild(path);
  return svg;
}

/** Tonight's page with every word coloured, built from the scoring engine's
 *  own statuses. Returns a <p class="passage"> ready to insert.
 *
 *  A wrong word gets the red pen round it, the way the teacher would mark it
 *  on paper. Only a word the app is confident about is ever circled: an unsure
 *  word stays grey and unmarked, because a bad phone line is not a mistake. */
function renderScoredPassage(words) {
  const passage = document.createElement('p');
  passage.className = 'passage';
  words.forEach((word, index) => {
    if (index) { passage.appendChild(document.createTextNode(' ')); }
    const span = document.createElement('span');
    span.className = `w ${word.status}`;
    span.textContent = word.word;
    const heard = word.heard && word.heard !== word.word
      ? `, heard "${word.heard}"` : '';
    span.title = `${word.status}${heard}${word.reason ? ' — ' + word.reason : ''}`;
    if (word.status === 'wrong') {
      span.appendChild(penCircle(`${word.word}${index}`));
    }
    passage.appendChild(span);
  });
  return passage;
}

/** Record one short clip from the microphone and hand it to `onBlob`.
 *
 * The same two presses as the first screen's microphone: press to start, press
 * again to stop. The audio never leaves the browser except to the route the
 * caller names, which deletes it as soon as Saaras has written it down. */
function recordOnce(button, stateElement, { onBlob, idle, stop, listening }) {
  let recorder = null;
  let chunks = [];
  const say = (text) => { if (stateElement) { stateElement.textContent = text; } };

  button.addEventListener('click', async () => {
    if (recorder && recorder.state === 'recording') { recorder.stop(); return; }
    if (!navigator.mediaDevices || !window.MediaRecorder) {
      showError('This browser cannot record', 'Type the correction instead.');
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      recorder = new MediaRecorder(stream);
      chunks = [];
      recorder.ondataavailable = (event) => chunks.push(event.data);
      recorder.onstop = async () => {
        stream.getTracks().forEach((track) => track.stop());
        button.setAttribute('aria-pressed', 'false');
        button.textContent = idle;
        say('Writing down what you said…');
        try {
          await onBlob(new Blob(chunks, { type: 'audio/webm' }));
        } finally {
          say('');
        }
      };
      recorder.start();
      button.setAttribute('aria-pressed', 'true');
      button.textContent = stop;
      say(listening);
      hideError();
    } catch (err) {
      showError('The microphone could not be opened', err);
    }
  });
}

/* ---------------------------------------------------------------- */
/* Who is signed in                                                   */
/* ---------------------------------------------------------------- */

/** Fill in the "signed in as" strip, and send her to sign in if she is not.
 *
 * Every teacher screen calls this first. The server already redirects a
 * signed-out browser asking for the page itself, so this is the second line of
 * the same rule: it catches a session that ran out while the tab was open,
 * which otherwise shows as a screenful of failed fetches.
 *
 * Returns the teacher, or null when she has been sent away.
 */
async function showWhoAmI({ redirect = true } = {}) {
  let me = null;
  try {
    me = await getJSON('/api/auth/me');
  } catch (err) {
    return null;
  }
  if (!me.signed_in) {
    if (redirect) {
      location.href = `${LOGIN_URL}?next=${encodeURIComponent(
        location.pathname + location.search)}`;
    }
    return null;
  }

  const strip = document.getElementById('whoami');
  if (strip) {
    const name = document.getElementById('whoami-name');
    const school = document.getElementById('whoami-school');
    if (name) { name.textContent = me.teacher.display_name; }
    if (school) { school.textContent = me.teacher.school_name; }
    strip.hidden = false;
  }
  return me.teacher;
}

/** Sign out, and land on the sign-in page saying so. */
async function signOut() {
  try {
    await postJSON('/api/auth/signout', {});
  } catch (err) {
    /* Even if the request fails the cookie may be gone; go anyway. */
  }
  location.href = `${LOGIN_URL}?signed-out=1`;
}

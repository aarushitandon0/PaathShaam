/* The static demo's stand-in for the backend.
 *
 * Written by backend/paathshaam/export_demo.py - edit it there, not here.
 *
 * Two jobs, and nothing else:
 *
 * 1. Every `/api/...` fetch is answered out of `data/`, which was written by
 *    running the real pipeline in demo mode. The screens are byte for byte the
 *    served app's own, so what you see here is what the app draws.
 * 2. Every button that would place a call, ask for consent, upload a photo,
 *    record the microphone or change data stays exactly where it is and says
 *    what it would have done. The handler sits on `document` in the capture
 *    phase, so the page's own listener never runs at all.
 */

/* The served app sends a signed-out teacher to /login and back to /app; a
 * static host has no routes, only files, so app.js is told the file names.
 * This has to run before app.js, and the export puts it there. */
window.PAATHSHAAM_LOGIN_URL = 'login.html';
window.PAATHSHAAM_APP_URL = 'app.html';

(function () {
  const RUN = 1;
  const CLASS = 1;

  /* The static demo's sign-in. There is no server and no session: this
   * remembers one flag in sessionStorage so that the screens behave the way
   * they do behind a real sign-in, and accepts the demo account only. */
  const DEMO_EMAIL = 'demo@paathshaam.app';
  const DEMO_PASSWORD = 'paathshaam-demo';
  const SIGNED_IN_KEY = 'paathshaam-demo-signed-in';

  const DEMO_TEACHER = {
    id: 1,
    email: DEMO_EMAIL,
    name: 'Sunita madam',
    display_name: 'Sunita madam',
    school_name: 'Zilla Parishad School',
    classes_taught: 'Class 3B, Class 4A',
    language_code: 'hi-IN',
    default_call_time: '19:00',
    is_demo: true,
  };

  function signedIn() {
    try { return sessionStorage.getItem(SIGNED_IN_KEY) === '1'; }
    catch (err) { return false; }
  }

  function setSignedIn(on) {
    try {
      if (on) { sessionStorage.setItem(SIGNED_IN_KEY, '1'); }
      else { sessionStorage.removeItem(SIGNED_IN_KEY); }
    } catch (err) { /* A browser with no storage still gets the screens. */ }
  }

  function json(payload, status) {
    return Promise.resolve(new Response(JSON.stringify(payload), {
      status: status || 200,
      headers: { 'Content-Type': 'application/json' },
    }));
  }

  /** The four sign-in routes, answered without a server. */
  function answerAuth(pathname, method, init) {
    if (pathname === '/api/auth/me') {
      return json(signedIn()
        ? { signed_in: true, teacher: DEMO_TEACHER }
        : { signed_in: false, teacher: null });
    }
    if (pathname === '/api/auth/demo-account') {
      return json({ exists: true });
    }
    if (pathname === '/api/auth/signout') {
      setSignedIn(false);
      return json({ signed_in: false });
    }
    if (pathname === '/api/auth/signup') {
      return json({ detail: {
        error: 'this demo cannot make an account',
        hint: 'There is no server here. Sign in with the demo account instead: '
          + DEMO_EMAIL,
      } }, 405);
    }
    if (pathname === '/api/auth/signin') {
      let body = {};
      try { body = JSON.parse((init && init.body) || '{}'); } catch (err) { }
      /* Only the demo account, and the demo password is printed on the page
         itself, so nothing here is a secret and nothing here is checked
         against a real one. */
      if (body.email === DEMO_EMAIL && body.password === DEMO_PASSWORD) {
        setSignedIn(true);
        return json({ teacher: DEMO_TEACHER, signed_in: true });
      }
      return json({ detail: {
        error: 'this demo signs in to the demo account only',
        hint: 'Press "Fill in the demo login" above. Never type a real '
          + 'password into a demo.',
      } }, 401);
    }
    return null;
  }

  /* Which file in data/ answers which route. */
  const ROUTES = [
    [/^\/api\/settings$/, () => 'settings.json'],
    [/^\/api\/classes$/, () => 'classes.json'],
    [/^\/api\/classes\/(\d+)\/children$/, (m) => `class-${m[1]}-children.json`],
    [/^\/api\/classes\/(\d+)\/register$/, (m) => `class-${m[1]}-register.json`],
    [/^\/api\/classes\/(\d+)\/books$/, (m) => `class-${m[1]}-books.json`],
    [/^\/api\/runs$/, () => 'runs.json'],
    [/^\/api\/runs\/(\d+)\/report$/, (m) => `run-${m[1]}-report.json`],
    [/^\/api\/runs\/(\d+)\/children\/(\d+)$/, (m) => `run-${m[1]}-child-${m[2]}.json`],
    [/^\/api\/runs\/(\d+)$/, (m) => `run-${m[1]}.json`],
  ];

  function fileFor(pathname) {
    for (const [pattern, name] of ROUTES) {
      const found = pathname.match(pattern);
      if (found) { return name(found); }
    }
    return null;
  }

  const realFetch = window.fetch.bind(window);

  window.fetch = function (input, init) {
    const url = new URL(
      typeof input === 'string' ? input : input.url, location.href);
    if (!url.pathname.startsWith('/api/')) {
      return realFetch(input, init);
    }
    const method = ((init && init.method) || 'GET').toUpperCase();

    const auth = answerAuth(url.pathname, method, init);
    if (auth) { return auth; }

    const file = fileFor(url.pathname);
    if (method !== 'GET' || !file) {
      /* Nothing in this demo writes, so a POST or DELETE is refused in the
         same shape the API refuses things in, and the screen's own error
         handling shows it. */
      return Promise.resolve(new Response(
        JSON.stringify({ detail: {
          error: 'this is a static demo, so there is no server to ask',
          hint: 'In the real app this would call each family. '
            + 'The demo places no calls and changes no data.',
        } }),
        { status: 405, headers: { 'Content-Type': 'application/json' } }
      ));
    }
    return realFetch(`data/${file}`, { cache: 'no-cache' });
  };

  /* ---------------------------------------------------------------- */
  /* The buttons that explain themselves instead of acting.            */
  /* ---------------------------------------------------------------- */

  const CALLS_NOBODY = "This demo doesn't place calls.";

  const NOTES = [
    ['#mic', 'In the real app this hears you say the class and the page, and '
      + 'Document AI reads that page out of the textbook. This demo uses no '
      + 'microphone.', `approve.html?run=${RUN}`, 'See the evening that was planned'],
    ['#plan', 'In the real app this reads that page out of the textbook and '
      + 'makes tonight\u2019s draft. This demo shows one evening that was '
      + 'already planned.', `approve.html?run=${RUN}`, 'See the evening that was planned'],
    ['#approve', 'In the real app this starts one Sarvam campaign and calls '
      + 'every family on the list above. ' + CALLS_NOBODY,
      `report.html?run=${RUN}`, 'See the morning list'],
    ['#start-now', 'In the real app this starts tonight\u2019s calls now. '
      + CALLS_NOBODY, '', ''],
    ['#move-to', 'In the real app this moves tonight\u2019s calls to the time '
      + 'you picked. ' + CALLS_NOBODY, '', ''],
    ['#ask-all', 'In the real app this calls every family who has not answered '
      + 'yet and asks for consent in their own language. ' + CALLS_NOBODY,
      '', ''],
    ['.filebutton', 'In the real app the photo goes to Document AI Extract, '
      + 'which reads each row, and the photo is deleted the moment it has been '
      + 'read. This demo uploads nothing.', '', ''],
    ['#register-mic', 'In the real app this hears a correction such as '
      + '\u201croll 12, number 98765 43210\u201d and reads it back before '
      + 'anything changes. This demo uses no microphone.', '', ''],
    ['#register-confirm', 'In the real app this writes the correction into the '
      + 'row. This demo changes no data.', '', ''],
    ['#read-page', 'In the real app this has Document AI read that one page '
      + 'out of the uploaded textbook, and then shows it to you beside the '
      + 'text so you can check every word before anything is called. This '
      + 'demo shows one page that was already read.',
      `confirm.html?run=${RUN}`, 'See the page that was read'],
    ['#confirm', 'In the real app this records that you have read this page, '
      + 'and only then can the calls be scheduled. This demo changes no data.',
      `approve.html?run=${RUN}`, 'See who would be called'],
    ['#save-profile', 'In the real app this saves your name and your school, '
      + 'which are what the call says out loud on every evening. This demo '
      + 'changes no data.', '', ''],
    ['#book-file', 'In the real app the textbook PDF is uploaded once and any '
      + 'page of it can be set as tonight’s reading. This demo uploads '
      + 'nothing.', '', ''],
    ['#register-save', 'In the real app this saves the checked rows as '
      + 'children, every one of them with no consent. This demo changes no '
      + 'data.', '', ''],
    ['#register-discard', 'In the real app this throws the read page away. '
      + 'This demo changes no data.', '', ''],
    /* The per-child "Ask for consent" button, which app.js builds at runtime. */
    ['ul.children button', 'In the real app this calls this one family and '
      + 'asks for consent. ' + CALLS_NOBODY, '', ''],
  ];

  /** Put the note where the button is, once.
   *
   * Inside the list item for a per-child button, and under the row for the
   * rest, so the note lands next to the button that would have acted and the
   * markup stays valid either way.
   */
  function showNote(element, text, href, linkText) {
    const item = element.closest('li');
    const row = element.closest('.row');
    const inside = Boolean(item);
    const host = item || row || element;
    const existing = inside
      ? host.querySelector(':scope > .demo-site-note')
      : (host.nextElementSibling
         && host.nextElementSibling.classList.contains('demo-site-note')
         ? host.nextElementSibling : null);
    if (existing) {
      existing.scrollIntoView({ block: 'nearest' });
      return;
    }

    const note = document.createElement('p');
    note.className = 'demo-site-note';
    note.textContent = text;
    if (href) {
      note.append(' ');
      const link = document.createElement('a');
      link.href = href;
      link.textContent = `${linkText} →`;
      note.appendChild(link);
    }
    if (inside) { host.appendChild(note); } else { host.after(note); }
  }

  /* The class list disables its consent buttons when the server says it
   * cannot place a call, and a disabled button fires no click, so it could
   * never explain itself.  Here they are switched back on - they still do
   * nothing but show a note - and `app.js` rebuilds that list after its own
   * fetch, so the observer catches the buttons it draws later too. */
  const ENABLE = ['#ask-all', 'ul.children button', '#register-save'];

  function wakeButtons() {
    for (const selector of ENABLE) {
      document.querySelectorAll(selector).forEach((button) => {
        if (button.disabled) { button.disabled = false; }
      });
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', wakeButtons);
  } else {
    wakeButtons();
  }
  new MutationObserver(wakeButtons).observe(document.documentElement, {
    childList: true, subtree: true, attributes: true,
    attributeFilter: ['disabled'],
  });

  document.addEventListener('click', (event) => {
    const target = event.target;
    if (!target || !target.closest) { return; }
    for (const [selector, text, href, linkText] of NOTES) {
      const hit = target.closest(selector);
      if (!hit) { continue; }
      event.preventDefault();
      event.stopPropagation();
      showNote(hit, text, href, linkText);
      return;
    }
  }, true);
})();

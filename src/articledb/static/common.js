// ---------- which library this page shows ----------
// ?project=<id> on a page means it shows that shared project's library instead of your own. Every
// request to /api/ and every link to another page of the library keeps it.

export const project = Number(new URLSearchParams(location.search).get('project')) || null;

/** The URL with this page's ?project= added (API calls and links to library pages). */
export function withProject(url, to = project) {
  const u = new URL(url, location.origin);
  if (u.pathname.startsWith('/api/projects') || u.pathname === '/api/me') return url; // not about one library
  if (to) u.searchParams.set('project', to);
  else u.searchParams.delete('project');
  return u.pathname + u.search + u.hash;
}

export async function api(path, options = {}) {
  path = withProject(path);
  const opts = { ...options };
  if (opts.json !== undefined) {
    opts.body = JSON.stringify(opts.json);
    opts.headers = { 'Content-Type': 'application/json', ...(opts.headers || {}) };
    delete opts.json;
  }
  const res = await fetch(path, opts);
  if (res.status === 401) {  // signed out (session expired): sign in again, then come back here
    location.href = `/login?next=${encodeURIComponent(location.pathname + location.search)}`;
    throw new Error('Please sign in');
  }
  if (!res.ok) {
    let detail = res.statusText || `something went wrong on the server (error ${res.status})`;  // HTTP/2 has no status text
    try { detail = (await res.json()).detail || detail; } catch { /* not JSON */ }
    const err = new Error(typeof detail === 'object' ? detail.message || res.statusText : detail);
    err.status = res.status;
    err.detail = detail;
    throw err;
  }
  return res.json();
}

export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export function authorsShort(authors, max = 3) {
  if (!authors || !authors.length) return '';
  if (authors.length <= max) return authors.join(', ');
  return `${authors.slice(0, max).join(', ')} et al.`;
}

export function metaLine(a) {
  return [authorsShort(a.authors), a.year, a.journal].filter(Boolean).map(esc).join(' · ');
}

/** Render text with [start, end] spans wrapped in <mark>. */
export function marked(text, marks = []) {
  let out = '';
  let pos = 0;
  for (const [s, e] of [...marks].sort((a, b) => a[0] - b[0])) {
    if (s < pos) continue;
    out += esc(text.slice(pos, s)) + '<mark>' + esc(text.slice(s, e)) + '</mark>';
    pos = e;
  }
  return out + esc(text.slice(pos));
}

// The library view last shown in this tab (folder in the URL, filters kept by library.js),
// so leaving an article returns to it rather than to the full list.
export function libraryUrl() {
  let url = '/';
  try { url = sessionStorage.getItem('library-url') || '/'; } catch { /* private window */ }
  // Only a view of the same library (the tab may have switched libraries since).
  const same = (Number(new URL(url, location.origin).searchParams.get('project')) || null) === project;
  return same ? url : withProject('/');
}

export function toast(message, ms = 3500) {
  let box = document.querySelector('.toasts');
  if (!box) {
    box = document.createElement('div');
    box.className = 'toasts';
    document.body.appendChild(box);
  }
  const el = document.createElement('div');
  el.className = 'toast';
  el.textContent = message;
  box.appendChild(el);
  setTimeout(() => el.remove(), ms);
}

export function debounce(fn, ms) {
  let t;
  return (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
}

export async function ollamaStatus(el) {
  try {
    const s = await api('/api/status');
    if (!s.ollama.ok) {
      el.textContent = `Semantic search offline — ${s.ollama.message}`;
      el.classList.add('warn');
    } else {
      el.textContent = '';
      el.classList.remove('warn');
    }
    return s;
  } catch {
    return null;
  }
}

/** Show the signed-in user's name, linking to their account page. */
export async function accountLink(el) {
  try {
    const me = await api('/api/me');
    el.textContent = me.username;
    el.hidden = false;
    return me;
  } catch { /* the page redirects to sign in */ }
  return null;
}

// ---------- theme ----------

const THEMES = ['auto', 'light', 'dark'];
const THEME_ICONS = {
  auto: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><circle cx="12" cy="12" r="8.5"/><path d="M12 3.5v17a8.5 8.5 0 0 0 0-17Z" fill="currentColor"/></svg>',
  light: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4 6 18M18 6l1.4-1.4"/></svg>',
  dark: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.5A8.5 8.5 0 1 1 9.5 3.5a7 7 0 0 0 11 11Z"/></svg>',
};
const THEME_LABELS = { auto: 'Theme: automatic (follows your system)', light: 'Theme: light', dark: 'Theme: dark' };

export function themeSetting() {
  try {
    const t = localStorage.getItem('theme');
    return THEMES.includes(t) ? t : 'auto';
  } catch {
    return 'auto';
  }
}

/** True when the page is currently shown in dark colours. */
export function isDark() {
  const t = document.documentElement.dataset.theme;
  return t ? t === 'dark' : window.matchMedia('(prefers-color-scheme: dark)').matches;
}

function applyTheme(setting) {
  if (setting === 'auto') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = setting;
  try { localStorage.setItem('theme', setting); } catch { /* private mode */ }
  window.dispatchEvent(new Event('themechange'));
}

/** Turn a button into the Auto → Light → Dark switch. Listen for 'themechange' to react. */
export function themeButton(btn) {
  const render = () => {
    const t = themeSetting();
    btn.innerHTML = THEME_ICONS[t];
    btn.title = `${THEME_LABELS[t]} — click to change`;
    btn.setAttribute('aria-label', THEME_LABELS[t]);
  };
  btn.addEventListener('click', () => {
    applyTheme(THEMES[(THEMES.indexOf(themeSetting()) + 1) % THEMES.length]);
    render();
  });
  window.matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => {
    if (themeSetting() === 'auto') window.dispatchEvent(new Event('themechange'));
  });
  render();
}

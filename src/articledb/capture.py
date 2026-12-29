"""Saving a web page from the user's own browser, where the page is already open (so sites that refuse
the server, cookie walls and logins don't matter):

- `POST /api/capture`, for the Safari Shortcut: the page as JSON, with a personal capture token. A
  capture token can do this one thing only.
- `GET /capture`, for the bookmarklet in other browsers: a small window, signed in as usual, that
  receives the page from the tab that opened it and saves it after the user confirms.
"""

import asyncio
import json
import logging
from html import escape
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, PlainTextResponse

from . import accounts, config, db, libraries, storage, webauth, webpages

router = APIRouter()
log = logging.getLogger("articledb.capture")
MAX_BODY = webpages.MAX_PAGE_BYTES + 1_000_000  # the page plus its address and title, JSON-escaped


def _text(message: str, status: int = 200) -> PlainTextResponse:
    """Shortcuts show the answer's text as it is, whatever the status, so it is written for people."""
    return PlainTextResponse(message, status_code=status, headers={"Cache-Control": "no-store"})


def _token_user(request: Request):
    auth = request.headers.get("authorization", "").strip()
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer":  # the ready-made Shortcut sends what was pasted, with or without "Bearer"
        scheme, token = "bearer", auth
    if not token.strip():
        return None
    conn = accounts.connect()
    try:
        return accounts.capture_token_user(conn, token.strip())
    finally:
        conn.close()


async def _read_body(request: Request) -> bytes | None:
    """The request body, or None when it is larger than MAX_BODY."""
    length = request.headers.get("content-length") or "0"
    if not length.isdigit() or int(length) > MAX_BODY:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_BODY:
            return None
    return bytes(body)


def _save(username: str, url: str, html: str) -> int:
    from . import journal
    from .server import worker  # the running app's ingest worker

    step = journal.current()
    if step is not None:
        step.actor = username  # recorded as theirs in the history
    library = libraries.library_dir(username)
    if not (library / "library.db").exists():
        db.init_db(library)
    conn = db.connect(library)
    try:
        storage.for_library(library).take(len(html.encode("utf-8", "replace")))
        article_id = webpages.add(conn, url, html)
    finally:
        conn.close()
    worker.submit(library, article_id)
    return article_id


def _title(title, url: str) -> str:
    title = " ".join(str(title or "").split())
    return (title[:117] + "…") if len(title) > 120 else (title or url)


@router.post("/api/capture")
async def capture_page(request: Request):
    user = await asyncio.to_thread(_token_user, request)
    if user is None:
        return _text("The library did not accept the capture token. Make a new one on your Account page "
                     "and put it in the Shortcut.", 401)
    if not webpages.enabled_for(user["username"]):
        return _text("Saving web pages is not switched on for your account yet.", 403)
    body = await _read_body(request)
    if body is None:
        return _text(f"This page is too large to save (more than {webpages.MAX_PAGE_BYTES // 1_000_000} MB).", 413)
    try:
        data = json.loads(body)
        url, html = data["url"], data["html"]
        if not isinstance(url, str) or not isinstance(html, str):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        return _text("The Shortcut did not send the page. Check that its JavaScript step sends "
                     "url, title and html, and that the request body is the JavaScript result.", 400)
    try:
        await asyncio.to_thread(_save, user["username"], url, html)
    except ValueError as e:
        return _text(f"Not saved: {e}", 400)
    return _text(f"Saving “{_title(data.get('title'), url)}” to your library.")


# ---------- the ready-made Shortcut ----------

SHORTCUT = Path(__file__).parent / "static" / "save-to-library.shortcut"  # made by deploy/make-shortcut.py


def shortcut_ready() -> bool:
    """Whether the signed Shortcut sends pages to this server (it has the address built in)."""
    try:
        made_for = SHORTCUT.with_suffix(".url").read_text().strip().rstrip("/")
    except OSError:
        return False
    return SHORTCUT.exists() and made_for == config.PUBLIC_URL


@router.get("/capture/shortcut")
def download_shortcut(user: webauth.CurrentUser):
    if not webpages.enabled_for(user["username"]) or not shortcut_ready():
        return _text("The ready-made Shortcut is not available here.", 404)
    return FileResponse(SHORTCUT, media_type="application/octet-stream", filename="Save to library.shortcut")


# ---------- the bookmarklet's window ----------

def bookmarklet() -> str:
    """The bookmark's code: opens /capture and hands it the page once the window says it is ready.
    The page goes only to the library's own origin, and only to the window this tab opened."""
    origin = json.dumps(config.PUBLIC_URL)
    code = (
        "(function(){var L=" + origin + ",w=window.open(L+'/capture','articledb_capture',"
        "'popup,width=540,height=440');if(!w)return;window.addEventListener('message',function(e){"
        "if(e.source===w&&e.origin===L&&e.data==='articledb-ready')w.postMessage({type:'articledb-capture',"
        "url:location.href,title:document.title,html:document.documentElement.outerHTML},L)})})()"
    )
    return "javascript:" + code


_CAPTURE_JS = """
const box = document.getElementById('capture');
const show = html => { box.innerHTML = html; };
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let page = null;
window.addEventListener('message', e => {
  if (e.source !== window.opener || !e.data || e.data.type !== 'articledb-capture' || page) return;
  let url;
  try { url = new URL(e.data.url); } catch { return; }
  if (url.origin !== e.origin || !/^https?:$/.test(url.protocol)) {
    show('<div class="notice" role="alert">This page can\\'t be saved this way.</div>');
    return;
  }
  page = { url: e.data.url, html: String(e.data.html || '') };
  show(`<p class="hint">Save this page to your library?</p>
    <p><b>${esc(e.data.title || url.href)}</b><br><span class="hint">${esc(url.host)}</span></p>
    <div class="row"><button class="btn primary" id="save" type="button">Save to library</button>
      <button class="btn" type="button" id="cancel">Cancel</button></div>`);
  document.getElementById('cancel').onclick = () => window.close();
  const save = document.getElementById('save');
  save.focus();
  save.onclick = async () => {
    save.disabled = true;
    save.textContent = 'Saving…';
    const r = await fetch('/api/web', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                        body: JSON.stringify(page) });
    if (r.ok) {
      const { id } = await r.json();
      show(`<div class="notice ok" role="status">Saved. It will be ready in your library in a minute.</div>
        <p><a href="/article/${id}" target="_blank">Open it</a></p>`);
      setTimeout(() => window.close(), 2500);
    } else {
      let msg = 'Saving failed (' + r.status + ')';
      try { msg = (await r.json()).detail || msg; } catch {}
      show(`<div class="notice" role="alert">${esc(msg)}</div>`);
    }
  };
});
if (window.opener) {
  window.opener.postMessage('articledb-ready', '*');
  setTimeout(() => { if (!page) show(`<div class="notice" role="alert">The page did not arrive. Some sites
    block this; save the page as a PDF instead (Print → Save as PDF) and upload that.</div>`); }, 4000);
} else {
  show(`<p>Use the <b>Save to library</b> bookmark while you are on the page you want to save.</p>
    <p class="hint">Some sites (and links opened in a new tab by them) cut the connection to this window.
    Then save the page as a PDF (Print → Save as PDF) and upload that.</p>
    <p><a href="/account#capture">How to set up the bookmark</a></p>`);
}
"""


@router.get("/capture")
def capture_window(user: webauth.CurrentUser):
    if not webpages.enabled_for(user["username"]):
        body = "<h1>Save web page</h1><p>Saving web pages is not switched on for your account yet.</p>"
    else:
        body = f"""<h1>Save web page</h1>
    <div id="capture"><p class="hint">Waiting for the page…</p></div>
    <script>{_CAPTURE_JS}</script>"""
    resp = webauth._page("Save web page", body)
    resp.headers["Content-Security-Policy"] = "frame-ancestors 'none'"
    resp.headers["X-Frame-Options"] = "DENY"
    return resp


def account_section(user, new_token: str = "", error: str = "") -> str:
    """The part of the Account page about saving from the browser (only shown while it is switched on)."""
    if not webpages.enabled_for(user["username"]):
        return ""
    conn = accounts.connect()
    try:
        tokens = accounts.capture_tokens(conn, user["id"])
    finally:
        conn.close()
    rows = "".join(
        f"""<li><span><b>{escape(t['name'])}</b> <span class="hint">· made {webauth._date(t['created_at'])}
        · {'last used ' + webauth._date(t['last_used_at']) if t['last_used_at'] else 'not used yet'}</span></span>
        <form method="post" action="/account/capture-tokens/{t['id']}/revoke">
          <button class="btn small danger">Revoke</button></form></li>"""
        for t in tokens
    ) or '<li class="hint">None yet.</li>'
    made = ""
    if new_token:
        made = f"""<div class="notice ok" role="status">Your new token, ready to paste into the Shortcut.
        Copy it now: it is shown only this once.
        <div class="row"><input class="input" id="cap-token" value="Bearer {escape(new_token)}" readonly onclick="this.select()">
        <button class="btn" type="button"
          onclick="navigator.clipboard.writeText(document.getElementById('cap-token').value).then(()=>this.textContent='Copied')">Copy</button></div>
      </div>
      <script>history.replaceState(null, '', '/account#capture');
        document.getElementById('cap-token').scrollIntoView({{block: 'center'}});</script>"""
    endpoint = f"{config.PUBLIC_URL}/api/capture"
    js = "completion(JSON.stringify({url: location.href, title: document.title, html: document.documentElement.outerHTML}));"
    token_form = """<form method="post" action="/account/capture-tokens" class="row">
      <input class="input" name="name" placeholder="Name, e.g. iPhone" maxlength="60" style="flex:1">
      <button class="btn primary">Make a capture token</button>
    </form>"""
    allow_scripts = """Allow the Shortcut to read the page: on iPhone and iPad in Settings → Apps → Shortcuts →
        Advanced → <b>Allow Running Scripts</b>; on a Mac in Shortcuts → Settings → Advanced. The first time on a
        site, the Shortcut asks whether it may run there."""
    build = f"""<ol class="steps">
      <li>Make a capture token: {token_form}</li>
      <li>In the <b>Shortcuts</b> app, tap <b>+</b> and name the shortcut <i>Save to library</i>. In its
        details (ⓘ), turn on <b>Show in Share Sheet</b> and let it receive only <b>Safari web pages</b>.</li>
      <li>Add <b>Run JavaScript on Web Page</b> (input: Shortcut Input) and replace its code with:
        <div class="row"><input class="input" id="cap-js" value="{escape(js)}" readonly onclick="this.select()">
        <button class="btn" type="button"
          onclick="navigator.clipboard.writeText(document.getElementById('cap-js').value).then(()=>this.textContent='Copied')">Copy</button></div></li>
      <li>Add <b>Get Contents of URL</b> with this address:
        <div class="row"><input class="input" id="cap-url" value="{escape(endpoint)}" readonly onclick="this.select()">
        <button class="btn" type="button"
          onclick="navigator.clipboard.writeText(document.getElementById('cap-url').value).then(()=>this.textContent='Copied')">Copy</button></div>
        Under <b>Show More</b>: Method <b>POST</b>; add a header <code>Authorization</code> whose value is your
        token (it starts with <code>Bearer</code>); Request Body <b>File</b>, set to <b>JavaScript Result</b>.</li>
      <li>Add <b>Show Notification</b> with <b>Contents of URL</b>, so you see whether it worked.</li>
      <li>{allow_scripts}</li>
    </ol>"""
    if shortcut_ready():
        steps = f"""<ol class="steps">
      <li>Make a capture token, then tap <b>Copy</b>: {token_form}</li>
      <li><a class="btn primary" href="/capture/shortcut">Add the Shortcut</a> · open the downloaded file if it
        doesn't open by itself, tap <b>Add Shortcut</b>, and paste your token when it asks for it.</li>
      <li>{allow_scripts}</li>
    </ol>
    <details><summary class="hint">Or build the Shortcut yourself</summary>{build}</details>"""
    else:
        steps = build
    return f"""
    <h2 id="capture">Saving from your browser</h2>
    <p class="hint">For pages the library can't fetch itself (Reuters, X, LinkedIn, pages behind a login or a
    cookie wall): your browser sends the page as you see it.</p>
    <h3>On a computer (Chrome, Edge, Firefox, Safari)</h3>
    <p>Drag this button to your bookmarks bar: <a class="btn small" href="{escape(bookmarklet())}"
      onclick="event.preventDefault()" title="Drag me to the bookmarks bar">Save to library</a></p>
    <p class="hint">On a page you want to keep, click the bookmark, then <b>Save to library</b> in the window
    that opens. You need to be signed in to the library in that browser.</p>
    <h3>On iPhone and iPad (Safari), and Safari on a Mac</h3>
    <p class="hint">A Shortcut in Safari's share menu. It uses a capture token: a key that can only save pages
    into your library.</p>
    {made}{webauth._error(error)}
    {steps}
    <p class="hint">Then, on a page in Safari: Share → <b>Save to library</b>.</p>
    <h3>Your capture tokens</h3>
    <ul class="apps">{rows}</ul>"""

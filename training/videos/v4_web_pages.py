"""4. Saving web pages: paste a link; or, for sites that keep the library out, send the page from your own
browser (the Shortcut on a phone, the bookmark on a computer).

Real: the library, the Account page, the capture token, the bookmark's window and both saves (the phone's
goes through /api/capture with the token, as the Shortcut sends it). Illustrations: Safari's share
button and share sheet, the Shortcut's notification and the laptop's bookmarks bar, drawn over the page.
"""

import time

from stage import PUBLIC_URL

NUMBER = 4
SLUG = "web-pages"
TITLE = "Save web pages to your library"

LINK = "https://en.wikipedia.org/wiki/Retrieval-augmented_generation"
PHONE_PAGE = "https://en.m.wikipedia.org/wiki/Prompt_engineering"
LAPTOP_PAGE = "https://en.wikipedia.org/wiki/Word_embedding"

# Banners that come and go (fundraising, notices) would make every recording different.
QUIET_PAGE = """() => {
  const s = document.createElement('style');
  s.textContent = '#siteNotice, #centralNotice, .frb, .cdx-message, .mw-dismissable-notice {display:none !important}';
  document.head.appendChild(s);
}"""

SAFARI_SHARE = """() => {
  const css = document.createElement('style');
  css.textContent = `
    #rec-toolbar { position: fixed; left: 0; right: 0; bottom: 0; height: 46px; z-index: 2147483000;
      background: rgba(246,246,248,.97); border-top: 1px solid #dcdce2; display: flex;
      justify-content: space-around; align-items: center; font: 22px -apple-system, system-ui, sans-serif; color: #0a6cff; }
    #rec-toolbar span { width: 44px; text-align: center; }
    #rec-sheet-back { position: fixed; inset: 0; background: rgba(0,0,0,.3); z-index: 2147483001; }
    #rec-sheet { position: fixed; left: 8px; right: 8px; bottom: 8px; z-index: 2147483002;
      font: 16px -apple-system, system-ui, sans-serif; color: #111; }
    #rec-sheet .card { background: #f2f2f6; border-radius: 16px; padding: 14px 16px; margin-bottom: 8px;
      display: flex; gap: 12px; align-items: center; }
    #rec-sheet .card .icon { width: 44px; height: 44px; border-radius: 10px; background: #fff; display: grid;
      place-items: center; font-size: 22px; }
    #rec-sheet .card small { color: #6e6e76; display: block; font-size: 13px; }
    #rec-sheet .list { background: #f2f2f6; border-radius: 16px; overflow: hidden; }
    #rec-sheet .list div { padding: 14px 16px; border-bottom: 1px solid #e0e0e6; display: flex;
      justify-content: space-between; }
    #rec-sheet .list div:last-child { border-bottom: 0; }
    #rec-sheet .list b { font-weight: 600; }
    #rec-note { position: fixed; left: 8px; right: 8px; top: 8px; z-index: 2147483003; background: rgba(245,245,248,.97);
      border-radius: 18px; padding: 12px 14px; box-shadow: 0 8px 30px rgba(0,0,0,.18);
      font: 15px/1.35 -apple-system, system-ui, sans-serif; color: #111; display: flex; gap: 11px; }
    #rec-note .icon { width: 38px; height: 38px; border-radius: 9px; background: linear-gradient(135deg,#3b6cf6,#8d4bf6);
      display: grid; place-items: center; color: #fff; font-size: 19px; flex: none; }
    #rec-note small { color: #6e6e76; font-size: 13px; }`;
  document.head.appendChild(css);
  const bar = document.createElement('div');
  bar.id = 'rec-toolbar';
  bar.innerHTML = `<span>‹</span><span style="color:#b9b9c0">›</span>
    <span id="rec-share"><svg width="22" height="26" viewBox="0 0 22 26" fill="none" stroke="#0a6cff" stroke-width="2"
      stroke-linecap="round" stroke-linejoin="round"><path d="M11 16V2M6 7l5-5 5 5M7 11H3v13h16V11h-4"/></svg></span>
    <span>⧉</span><span>⋯</span>`;
  document.body.appendChild(bar);
  document.getElementById('rec-share').onclick = () => {
    const back = document.createElement('div');
    back.id = 'rec-sheet-back';
    const sheet = document.createElement('div');
    sheet.id = 'rec-sheet';
    sheet.innerHTML = `
      <div class="card"><div class="icon">W</div><div><b>${document.title.replace(/</g, '&lt;')}</b>
        <small>${location.host}</small></div></div>
      <div class="list"><div>Copy <span>⧉</span></div><div>Add to Reading List <span>◎</span></div>
        <div id="rec-save"><b>Save to library</b> <span>⤓</span></div><div>Add Bookmark <span>☆</span></div>
        <div>Find on Page <span>⌕</span></div></div>`;
    document.body.append(back, sheet);
    document.getElementById('rec-save').onclick = () => { back.remove(); sheet.remove(); };
  };
}"""

NOTIFY = """text => {
  const n = document.createElement('div');
  n.id = 'rec-note';
  n.innerHTML = `<div class="icon">⤓</div><div><b>Save to library</b> <small>now</small><br>${text.replace(/</g, '&lt;')}</div>`;
  document.body.appendChild(n);
}"""

BOOKMARKS_BAR = """() => {
  const bar = document.createElement('div');
  bar.id = 'rec-bookmarks';
  bar.style.cssText = `position: fixed; inset: 0 0 auto 0; height: 34px; z-index: 2147483000; background: #ececf0;
    border-bottom: 1px solid #d6d6dc; display: flex; align-items: center; gap: 6px; padding: 0 12px;
    font: 13px -apple-system, system-ui, sans-serif; color: #333;`;
  bar.innerHTML = `<span style="padding:4px 10px">Bookmarks</span><span style="padding:4px 10px">Reading</span>
    <span id="rec-bookmark" style="padding:4px 10px;border-radius:7px;background:#fff;font-weight:600">⤓ Save to library</span>`;
  document.body.appendChild(bar);
  document.documentElement.style.paddingTop = '34px';
}"""


def wait_ready(v, title_part: str, timeout: float = 120) -> int:
    """Until the saved page is ready in alex's library (real time: the video doesn't wait)."""
    end = time.time() + timeout
    while time.time() < end:
        for a in v.api("alex", "GET", "/api/articles"):
            if title_part.lower() in (a.get("title") or "").lower() and a.get("source_type") == "web":
                if a["status"] == "ready":
                    return a["id"]
                if a["status"] == "error":
                    raise RuntimeError(f"saving {title_part} failed: {a.get('error')}")
        time.sleep(1)
    seen = [(a.get("title"), a["status"]) for a in v.api("alex", "GET", "/api/articles") if a.get("source_type") == "web"]
    raise TimeoutError(f"{title_part} was not ready in time; web pages: {seen}")


def script(v):
    v.card(TITLE, "Paste a link, or send the page from your phone or browser",
           "Besides PDFs, your library keeps web pages: articles, blog posts, reports. Here's how to add them.")

    page = v.use("alex")
    page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=PUBLIC_URL)
    v.say("Got a link? Tap Add web page, paste the address, and save.", "Paste a link")
    v.goto("/")
    v.tap("#add-web", settle=0.2)
    v.tap("#web-url", settle=0.1, fade=False)
    page.fill("#web-url", LINK)
    v.shot(fade=False)
    v.wait(0.5).tap("#web-form button[type=submit]", settle=0.8)

    v.say("The library fetches the page and keeps a clean copy, to read, highlight and search like any paper.",
          "A clean copy, like a paper")
    article = wait_ready(v, "Retrieval-augmented generation")
    v.refresh()
    v.cue(0.3).tap(f".article-row .row-link[href*='/article/{article}']", settle=0.3)
    v.wait_for("#pages canvas")
    page.wait_for_timeout(1500)
    v.refresh()
    first = page.locator("#pages canvas").first.bounding_box()
    v.cue(0.55).zoom(dict(first, height=first["height"] * 0.45), 1.7)  # the top of the first page

    v.say("Some sites keep the library out: news sites, LinkedIn, X, or pages behind a login. "
          "Then save the page from your own browser, as you see it.", "Blocked? Save it from your browser")
    v.zoom(None)
    v.goto("/account")
    v.scroll("#capture")
    v.cue(0.5).spot("#capture + p")

    v.say("On iPhone, that's a Shortcut. Once, on your Account page, make a capture token and copy it.",
          "iPhone: make a capture token")
    v.spot(None)
    v.type("#capture ~ ol input[name=name]", "iPhone")
    v.tap("button:has-text('Make a capture token')", settle=0.3)
    v.wait_for("#cap-token")
    token = page.input_value("#cap-token")
    v.spot("#cap-token")
    v.cue(0.8).tap("#cap-token + button", settle=0.3)

    v.say("Then tap Add the Shortcut, and paste the token when it asks.", "Add the Shortcut, paste the token")
    v.spot("a:has-text('Add the Shortcut')")
    v.cue(0.3).tap("a:has-text('Add the Shortcut')", press=False, settle=0.5)

    v.say("Now, on any page in Safari, tap Share, then Save to library.", "Share › Save to library")
    v.spot(None)
    v.goto(PHONE_PAGE)
    v.run(QUIET_PAGE, shot=False)
    html = page.evaluate("document.documentElement.outerHTML")  # what the Shortcut sends: the page as shown
    v.run(SAFARI_SHARE, fade=False)
    v.cue(0.4).tap("#rec-share", settle=0.9, fade=False, scroll=False)
    v.tap("#rec-save", settle=0.1, fade=False, scroll=False)

    v.say("A notification confirms it, and the page is in your library.", "Saved, as you saw it")
    answer = v.stage.http.post("/api/capture", headers={"Authorization": token},
                               json={"url": page.url, "title": page.title(), "html": html})
    answer.raise_for_status()
    v.run(NOTIFY, answer.text, fade=False)
    v.wait(2.2)
    wait_ready(v, "Prompt engineering")
    v.goto("/")
    v.spot(".article-row:has-text('Prompt engineering')")

    v.say("On a computer, drag the Save to library button from your Account page to your bookmarks bar.",
          "On a computer: a bookmark")
    v.spot(None)
    laptop = v.use("alex", "laptop")
    v.goto("/account")
    button = "a[title='Drag me to the bookmarks bar']"
    bookmarklet = laptop.get_attribute(button, "href")
    v.cue(0.3).spot(button)

    v.say("On a page you want to keep, click the bookmark and confirm. Your browser sends the page, "
          "so this works behind a login too.", "Click the bookmark, then Save")
    v.spot(None)
    v.goto(LAPTOP_PAGE)
    v.run(QUIET_PAGE, shot=False)
    v.run(BOOKMARKS_BAR, fade=False)
    v.cue(0.25).tap("#rec-bookmark", press=False, settle=0.1)
    with laptop.context.expect_page() as opened:
        laptop.evaluate(bookmarklet.removeprefix("javascript:"))
    popup = opened.value
    popup.wait_for_selector("#save")
    v.popup(popup, 540, 300)
    v.wait(0.4).tap("#save", settle=0.2)
    popup.wait_for_selector(".notice.ok")
    v.refresh()

    v.say("Paste a link, or save from your browser: either way, it's in your library, ready to search.",
          "Paste a link, or save from your browser")
    v.popup(None)
    wait_ready(v, "Word embedding")
    v.goto("/")
    v.spot(".article-row:has-text('web page') >> nth=0")

"""Saving web pages: safe fetching, cleaning (ads out, the article's images in), the reading PDF,
and web pages behaving like any other article (search, annotations, duplicates, the API)."""

import io
import json
import re
import socket
import time

import httpx
import pymupdf
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from articledb import accounts, capture, config, copying, db, edits, ingest, libraries, search, server, trash, webpages
from articledb.pdfparse import parse_pdf

URL = "https://news.example.com/2026/11/sourdough-starters?utm_source=newsletter"


def png(w, h, shade=120):
    pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, w, h), False)
    pix.clear_with(shade)
    return pix.tobytes("png")


def webp(w, h):
    out = io.BytesIO()
    Image.new("RGB", (w, h), (30, 120, 200)).save(out, "WEBP")
    return out.getvalue()


ARTICLE = """<!doctype html><html><head>
<title>Wild yeast in sourdough starters | Example News</title>
<meta property="og:title" content="Wild yeast in sourdough starters">
<meta property="og:site_name" content="Example News">
<meta name="author" content="Ada Baker">
<meta property="article:published_time" content="2026-11-03T08:00:00Z">
<meta property="og:image" content="https://cdn.example.com/lead.jpg">
<link rel="canonical" href="https://news.example.com/2026/11/sourdough-starters">
</head><body>
<nav><a href="/">Home</a> <a href="/science">Science</a> <a href="/food">Food</a> <a href="/subscribe">Subscribe</a></nav>
<aside class="sidebar"><div class="ad"><img src="https://ad.doubleclick.net/banner.png" width="300" height="250">
  Advertisement: buy the premium kneading machine today</div></aside>
<article>
<h1>Wild yeast in sourdough starters</h1>
<p>Bakers have long suspected that every starter carries its own community of wild yeast and lactic acid
bacteria. A new survey of five hundred kitchens now shows how strongly the flour and the baker's hands shape
that community, and why two starters fed the same way can still taste completely different.</p>
<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" data-src="https://cdn.example.com/kitchen-small.png"
     data-srcset="https://cdn.example.com/kitchen-small.png 400w, https://cdn.example.com/kitchen-large.png 1200w"
     alt="A jar of bubbling starter">
<noscript><img src="https://cdn.example.com/kitchen-large.png"></noscript>
<h2>Flour matters most</h2>
<p>Whole grain rye flour brought the richest mix of microbes into the jar. Starters made with refined wheat flour
settled on fewer species within a week, while rye starters kept changing for almost a month before they
stabilised. The researchers think the bran carries most of the microbes into the dough.</p>
<figure><img src="https://cdn.example.com/chart.webp" alt="Species per starter"><figcaption>Species per starter
by flour type.</figcaption></figure>
<h2>The baker's hands</h2>
<p>Swabs from the bakers' hands matched the bacteria in their own starters far better than those of other
kitchens. Washing hands before feeding the starter made surprisingly little difference to the final community,
which suggests the skin's own microbes settle in the jar over many feedings.</p>
<img src="https://cdn.example.com/icon.png" alt="share">
<h2>Temperature and time</h2>
<p>Warm kitchens favoured faster acidification and a sharper taste, cool kitchens a milder and more complex
flavour. Feeding schedules mattered less than either flour or temperature once a starter was established.</p>
<img src="https://stats.example.com/rt.gif?id=1" width="1" height="1">
</article>
<div class="newsletter">Sign up for our newsletter to get the best food science stories every week.</div>
<footer>Copyright Example News. All rights reserved. Privacy policy. Cookie settings.</footer>
</body></html>"""

WEB = {  # the internet, as far as these tests are concerned
    "https://news.example.com/2026/11/sourdough-starters?utm_source=newsletter": (ARTICLE.encode(), "text/html"),
    "https://cdn.example.com/kitchen-large.png": (png(1200, 700), "image/png"),
    "https://cdn.example.com/kitchen-small.png": (png(400, 233, 90), "image/png"),
    "https://cdn.example.com/chart.webp": (webp(640, 400), "image/webp"),
    "https://cdn.example.com/icon.png": (png(24, 24), "image/png"),
    "https://cdn.example.com/lead.jpg": (png(1200, 630, 60), "image/png"),
    "https://stats.example.com/rt.gif?id=1": (png(1, 1), "image/gif"),
    "https://ad.doubleclick.net/banner.png": (png(300, 250), "image/png"),
}


@pytest.fixture
def internet(monkeypatch):
    """Serve WEB instead of the real internet; records what was fetched."""
    fetched = []

    def get(self, url, accept, max_bytes, referer=None):
        fetched.append(url)
        if url not in WEB:
            raise webpages.FetchError(f"{url} answered with an error (404)")
        data, ctype = WEB[url]
        if isinstance(data, Exception):
            raise data
        return data, url, ctype

    monkeypatch.setattr(webpages.Fetcher, "get", get)
    monkeypatch.setattr(webpages, "_check_host", lambda host, port: None)
    return fetched


# ---------- addresses ----------

@pytest.mark.parametrize("ip", ["127.0.0.1", "10.1.2.3", "172.17.0.2", "192.168.1.10", "169.254.169.254",
                                "100.64.0.7", "0.0.0.0", "::1", "fe80::1", "fc00::5", "::ffff:127.0.0.1"])
def test_internal_addresses_are_refused(ip):
    assert not webpages._public_ip(ip)


def test_public_addresses_are_allowed():
    assert webpages._public_ip("93.184.216.34") and webpages._public_ip("2606:4700::6810:84e5")


def test_a_name_with_any_internal_address_is_refused(monkeypatch):
    infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ("93.184.216.34", "10.0.0.5")]
    monkeypatch.setattr(webpages.socket, "getaddrinfo", lambda *a, **k: infos)
    with pytest.raises(webpages.FetchError, match="not a public internet address"):
        webpages._check_host("sneaky.example", 443)


def test_redirects_to_internal_addresses_are_refused(monkeypatch):
    def resolve(host, port, **kw):
        ip = {"public.example": "93.184.216.34", "ollama": "172.18.0.3"}[host]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(webpages.socket, "getaddrinfo", resolve)
    asked = []

    def handler(request):
        asked.append(str(request.url))
        if request.url.host == "public.example":
            return httpx.Response(302, headers={"Location": "http://ollama:11434/api/tags"})
        return httpx.Response(200, text="internal")

    with webpages.Fetcher() as f:
        f.client = httpx.Client(transport=httpx.MockTransport(handler))
        with pytest.raises(webpages.FetchError, match="ollama is not a public"):
            f.get("https://public.example/page", "text/html", 1000)
    assert asked == ["https://public.example/page"]  # the internal address was never contacted


def test_connections_go_only_to_checked_addresses(monkeypatch):
    """Also when a name resolves to a public address for the first check and an internal one after."""
    answers = iter(["93.184.216.34", "10.0.0.5"])
    monkeypatch.setattr(webpages.socket, "getaddrinfo",
                        lambda host, port, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (next(answers), port))])
    reached = []
    monkeypatch.setattr(webpages.httpcore.SyncBackend, "connect_tcp",
                        lambda self, host, port, *a: reached.append(host) or (_ for _ in ()).throw(OSError("stop")))
    with webpages.Fetcher() as f:
        assert isinstance(f.client._transport._pool._network_backend, webpages._PublicOnly)
        with pytest.raises(webpages.FetchError, match="rebind.example is not a public"):
            f.get("https://rebind.example/page", "text/html", 1000)
    assert reached == []  # never connected to the internal address
    backend = webpages._PublicOnly()
    answers = iter(["93.184.216.34"])
    with pytest.raises(OSError, match="stop"):
        backend.connect_tcp("public.example", 443)
    assert reached == ["93.184.216.34"]  # connects to the address that was checked, not the name


def test_images_get_only_the_site_as_referrer():
    assert webpages._origin("https://news.example/private/page?token=abc#x") == "https://news.example/"


def test_refusals_explain_what_to_do(monkeypatch):
    monkeypatch.setattr(webpages, "_check_host", lambda host, port: None)
    with webpages.Fetcher() as f:
        f.client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
        with pytest.raises(webpages.FetchError, match="Save it from your browser"):
            f.get("https://www.reuters.com/x", "text/html", 1000)
        f.client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"x" * 2000)))
        with pytest.raises(webpages.FetchError, match="more than"):
            f.get("https://big.example/", "text/html", 1000)


def test_only_web_addresses_are_accepted(library):
    for bad in ("file:///etc/passwd", "javascript:alert(1)", "ftp://example.com/x", "example.com", ""):
        with pytest.raises(ValueError):
            webpages.add(library, bad)
    with pytest.raises(ValueError, match="not a public"):
        webpages.add(library, "http://127.0.0.1:8484/api/articles")
    assert library.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 0


def test_addresses_are_compared_without_tracking_parameters():
    n = webpages.normalize_url
    assert n("https://www.Example.com/a/b/?utm_source=x&id=3#comments") == n("http://example.com/a/b?id=3")
    assert n("https://example.com/a?id=3") != n("https://example.com/a?id=4")


# ---------- cleaning and laying out ----------

def test_cleaning_keeps_the_article_and_its_images(internet, tmp_path):
    page = webpages.extract(ARTICLE, URL)
    assert page.title == "Wild yeast in sourdough starters"
    assert page.authors == ["Ada Baker"] and page.site == "Example News" and page.published == "2026-11-03"
    assert page.canonical_url == "https://news.example.com/2026/11/sourdough-starters"
    for junk in ("premium kneading machine", "newsletter", "Cookie settings", "Subscribe"):
        assert junk not in page.body

    body = webpages.save_images(page, webpages.Fetcher(), tmp_path / "images")
    stored = sorted(p.name for p in (tmp_path / "images").iterdir())
    # The lazy-loaded photo (largest version, once), and the WebP chart converted for the PDF.
    assert stored == ["00.png", "01.jpg"]
    assert "https://cdn.example.com/kitchen-large.png" in internet and "kitchen-small" not in " ".join(internet)
    assert not any("doubleclick" in u or "rt.gif" in u for u in internet)  # never even fetched
    assert "lead.jpg" not in " ".join(internet)  # the article has pictures of its own
    assert 'src="00.png"' in body and 'src="01.jpg"' in body and "icon.png" not in body

    pdf = webpages.render_pdf(page, body, tmp_path / "images", "2026-11-05")
    (tmp_path / "page.pdf").write_bytes(pdf)
    doc = pymupdf.open(tmp_path / "page.pdf")
    assert doc[0].rect.width == webpages.PAGE_W and doc.metadata["title"] == page.title
    assert sum(len(p.get_images()) for p in doc) == 2
    parsed = parse_pdf(str(tmp_path / "page.pdf"))
    assert parsed.title == "Wild yeast in sourdough starters"
    assert [s.title for s in parsed.sections[1:]] == ["Flour matters most", "The baker's hands", "Temperature and time"]
    text = " ".join(c.text for c in parsed.chunks)
    assert "Whole grain rye flour" in text and "Ada Baker" in text and "news.example.com" in text


def test_lead_image_is_used_when_the_article_has_none(internet, tmp_path):
    bare = ARTICLE.replace("<img", "<span").replace("<noscript>", "").replace("</noscript>", "")
    page = webpages.extract(bare, URL)
    body = webpages.save_images(page, webpages.Fetcher(), tmp_path / "images")
    assert body.startswith('<img src="00.png"') and "lead.jpg" in " ".join(internet)


def test_long_headings_and_emoji(tmp_path):
    page = webpages.Page(url=URL, title="Thread 🚀 about bread")
    body = ("<h2>This subtitle is really a standfirst that runs on for far more words than any real "
            "section heading would ever need</h2><p>Some text 😀 here.</p>")
    pdf = webpages.render_pdf(page, body, tmp_path / "images", "2026-11-05")
    (tmp_path / "p.pdf").write_bytes(pdf)
    parsed = parse_pdf(str(tmp_path / "p.pdf"))
    assert [s.title for s in parsed.sections] == ["Front matter"]  # the standfirst is no section
    text = pymupdf.open(tmp_path / "p.pdf")[0].get_text()
    assert "Thread about bread" in text and "Some text here." in text


def test_srcset_addresses_may_contain_commas():
    small = "https://substackcdn.com/image/fetch/w_424,c_limit,f_webp,q_auto:good/https%3A%2F%2Fa.png"
    large = "https://substackcdn.com/image/fetch/w_1456,c_limit,f_webp,q_auto:good/https%3A%2F%2Fa.png"
    assert webpages._srcset_best(f"{small} 424w, {large} 1456w") == large
    assert webpages._srcset_best("a.jpg 1x,b.jpg 2x") == "b.jpg"
    assert webpages._srcset_best("a.jpg, b.jpg 2x") == "b.jpg"
    assert webpages._srcset_best("a.jpg") == "a.jpg"


def test_headings_that_skip_a_level(tmp_path):
    # Substack posts jump from <h2> to <h4>; a PDF outline may only go one level deeper at a time
    page = webpages.Page(url=URL, title="Organoids")
    body = ("<h2>Why now</h2><p>Text.</p><h4>Detail</h4><p>More.</p>"
            "<h3>Back up</h3><p>And more.</p><h2>Outlook</h2><p>End.</p>")
    pdf = webpages.render_pdf(page, body, tmp_path / "images", "2026-11-05")
    toc = pymupdf.open("pdf", pdf).get_toc()
    assert [(lvl, t) for lvl, t, _ in toc] == [
        (1, "Why now"), (2, "Detail"), (2, "Back up"), (1, "Outlook")]


def test_tall_images_are_made_to_fit_on_a_page():
    # MuPDF can't place an image taller than a page; depending on where it falls, it starts the layout over,
    # forever (a 342 x 911 px figure on Wikipedia's "Transformer (deep learning)" hung the ingest worker).
    for width, height in ((342, 911), (300, 4000), (1200, 800), (2000, 300)):
        w = int(re.search(r"width:(\d+)pt", webpages._img_tag("00.png", width, height)).group(1))
        assert w <= webpages.PAGE_W - 2 * webpages.MARGIN
        assert w * height / width <= webpages.PAGE_H - 2 * webpages.MARGIN - 40
    assert "width:30pt" in webpages._img_tag("00.png", 40, 40)  # small pictures keep their own size


def test_a_layout_that_never_ends_is_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(webpages, "MAX_PDF_PAGES", 2)
    body = "<p>" + "Many words in a long article. " * 400 + "</p>"
    with pytest.raises(ValueError, match="could not be laid out"):
        webpages.render_pdf(webpages.Page(url=URL, title="Long"), body, tmp_path / "images", "2026-11-05")


# ---------- in the library ----------

def _ready(conn, article_id):
    return dict(conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone())


def test_a_saved_page_is_an_article_like_any_other(library, internet):
    article_id = webpages.add(library, URL)
    ingest.ingest_article(library, article_id)
    art = _ready(library, article_id)
    assert art["status"] == "ready" and art["source_type"] == "web"
    assert art["title"] == "Wild yeast in sourdough starters" and json.loads(art["authors"]) == ["Ada Baker"]
    assert art["journal"] == "Example News" and art["year"] == 2026 and art["published"] == "2026-11-03"
    assert art["url"] == URL and art["canonical_url"] == "https://news.example.com/2026/11/sourdough-starters"
    folder = webpages.web_dir(library, art["web_id"])
    assert (folder / "page.html").exists() and json.loads((folder / "meta.json").read_text())["site"] == "Example News"
    assert ingest.pdf_path(library, art["sha256"]).exists()

    # Searchable, with sections, and annotatable by quote (as Claude does it).
    hits = search.search_articles(library, "rye flour bran microbes")["results"]
    assert hits and hits[0]["article"]["id"] == article_id
    found = edits.find_quote(library, article_id, "Washing hands before feeding the starter")
    assert found and "The baker" in found[0]["section"]
    ann = edits.add_annotation(library, article_id, edits.quote_rects(*found), "Washing hands", "skin microbes!")
    assert ann["rects"]

    # Re-indexing keeps the saved copy: nothing is fetched again.
    internet.clear()
    ingest.ingest_article(library, article_id)
    assert internet == [] and _ready(library, article_id)["sha256"] == art["sha256"]

    # The same page saved again later (another link to it) is flagged as a duplicate.
    again = webpages.add(library, "https://www.news.example.com/2026/11/sourdough-starters/?utm_medium=social")
    WEB[_ready(library, again)["url"]] = WEB[URL]
    try:
        ingest.ingest_article(library, again)
    finally:
        del WEB[_ready(library, again)["url"]]
    dup = _ready(library, again)
    assert dup["duplicate_of"] == article_id and "same web address" in dup["duplicate_reason"]

    # Deleting removes the PDF and everything that was captured.
    ingest.delete_article(library, again)
    ingest.delete_article(library, article_id)
    assert not folder.exists() and not list((library.library / "pdfs").iterdir())


def test_the_captured_page_stays_with_its_owner(library, internet):
    """page.html may hold more than the article (a page behind a sign-in): copies leave it out, and
    it is removed a month after saving. The trash keeps it, as the article comes back from there."""
    article_id = webpages.add(library, URL)
    ingest.ingest_article(library, article_id)
    web_id = _ready(library, article_id)["web_id"]
    folder = webpages.web_dir(library, web_id)
    db.init_db(libraries.library_dir("colleague"))
    other = db.connect(libraries.library_dir("colleague"))
    try:
        r = copying.copy(copying.Side(library, None), copying.Side(other, None), [article_id], [])
        copied = webpages.web_dir(other, web_id)
        assert r.copied == 1 and (copied / "meta.json").exists() and list((copied / "images").iterdir())
        assert not (copied / "page.html").exists()
    finally:
        other.close()
    assert (folder / "page.html").exists()
    assert webpages.drop_old_captures(library) == 0  # just saved
    library.execute("UPDATE articles SET added_at = '2026-01-01T00:00:00+00:00'")
    library.commit()
    assert webpages.drop_old_captures(library) == 1
    assert not (folder / "page.html").exists() and (folder / "meta.json").exists()
    (folder / "page.html").write_text("<html>captured</html>")
    trash.move(library, article_id)
    assert (trash.trash_dir(library.library) / "web" / web_id / "page.html").exists()


def test_page_sent_by_the_browser_is_not_fetched_again(library, internet):
    html = ARTICLE.replace("Bakers have long suspected", "Logged-in readers learn")
    article_id = webpages.add(library, "https://paywalled.example.com/story", html=html)
    ingest.ingest_article(library, article_id)
    assert "https://paywalled.example.com/story" not in internet
    assert _ready(library, article_id)["status"] == "ready"
    assert search.search_articles(library, '"Logged-in readers learn"')["results"]


def test_a_link_to_a_pdf_adds_the_pdf(library, internet, tmp_path):
    from test_core import make_pdf

    WEB["https://journal.example.org/files/paper.pdf"] = (make_pdf(tmp_path / "p.pdf").read_bytes(), "application/pdf")
    try:
        article_id = webpages.add(library, "https://journal.example.org/files/paper.pdf")
        ingest.ingest_article(library, article_id)
    finally:
        del WEB["https://journal.example.org/files/paper.pdf"]
    art = _ready(library, article_id)
    assert art["source_type"] == "pdf" and art["filename"] == "paper.pdf" and art["web_id"] is None
    assert art["title"] == "Sourdough Fermentation Dynamics" and art["status"] == "ready"
    assert not (library.library / "web").exists() or not list((library.library / "web").iterdir())


def test_failed_saving_can_be_retried(library, internet):
    url = "https://flaky.example.com/story"
    WEB[url] = (webpages.FetchError("flaky.example.com refused to give the page to the library's server (403)."), "")
    article_id = webpages.add(library, url)
    try:
        with pytest.raises(webpages.FetchError):
            ingest.ingest_article(library, article_id)
        WEB[url] = WEB[URL]
        ingest.ingest_article(library, article_id)  # what "Try again" does
    finally:
        del WEB[url]
    assert _ready(library, article_id)["status"] == "ready"


# ---------- the API ----------

def test_saving_pages_is_only_for_accounts_trying_it_out(data_dir, fake_ai, internet, monkeypatch):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    accounts.init()
    conn = accounts.connect()
    links = {name: accounts.create_invite(conn, accounts.create_user(conn, name)["id"]) for name in ("toon", "anna")}
    conn.close()
    monkeypatch.setattr(config, "WEB_PAGES_USERS", {"toon"})
    anna = TestClient(server.app)  # a second browser; the app is started by the first
    with TestClient(server.app) as toon:
        for client, name in ((toon, "toon"), (anna, "anna")):
            client.post(f"/invite/{links[name]}", data={"password": "a long password", "repeat": "a long password"})
        assert anna.get("/api/me").json()["web_pages"] is False
        assert anna.post("/api/web", json={"url": URL}).status_code == 404

        assert toon.get("/api/me").json()["web_pages"] is True
        assert toon.post("/api/web", json={"url": "not a link"}).status_code == 400
        assert toon.post("/api/web", json={"url": URL}, headers={"Origin": "https://evil.example"}).status_code == 403
        article_id = toon.post("/api/web", json={"url": URL}).json()["id"]
        assert toon.get(f"/api/articles/{article_id}/pdf").status_code in (200, 404)  # 404 while still saving
        for _ in range(100):
            art = toon.get(f"/api/articles/{article_id}").json()
            if art["status"] in ("ready", "error"):
                break
            time.sleep(0.1)
        assert art["status"] == "ready", art["error"]
        row = next(a for a in toon.get("/api/articles").json() if a["id"] == article_id)
        assert row["source_type"] == "web" and row["journal"] == "Example News" and row["url"] == URL
        r = toon.get(f"/api/articles/{article_id}/pdf")
        assert r.status_code == 200 and r.content.startswith(b"%PDF")
        assert anna.get("/api/articles").json() == []

    lib = db.connect(data_dir / "users" / "toon")
    try:
        assert lib.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 1
    finally:
        lib.close()


def test_page_from_the_browser_completes_a_failed_attempt(library, internet):
    url = "https://www.blocked.example.com/story?utm_source=x"
    WEB[url] = (webpages.FetchError("blocked.example.com refused to give the page to the library's server (401)."), "")
    article_id = webpages.add(library, url)
    try:
        with pytest.raises(webpages.FetchError):
            ingest.ingest_article(library, article_id)
    finally:
        del WEB[url]
    library.execute("UPDATE articles SET status = 'error', error = 'refused' WHERE id = ?", (article_id,))  # as the worker does
    library.commit()
    # The same page, sent by the browser under a slightly different address, fills in that entry.
    again = webpages.add(library, "https://blocked.example.com/story/", html=ARTICLE)
    assert again == article_id and _ready(library, article_id)["status"] == "queued"
    ingest.ingest_article(library, article_id)
    assert _ready(library, article_id)["status"] == "ready"
    assert library.execute("SELECT COUNT(*) FROM articles").fetchone()[0] == 1


# ---------- saving from the browser ----------

def _signed_in(client, conn, name):
    link = accounts.create_invite(conn, accounts.create_user(conn, name)["id"])
    client.post(f"/invite/{link}", data={"password": "a long password", "repeat": "a long password"})


def _wait(client, article_id):
    for _ in range(100):
        art = client.get(f"/api/articles/{article_id}").json()
        if art["status"] in ("ready", "error"):
            return art
        time.sleep(0.05)
    raise AssertionError("not saved in time")


def test_capture_tokens_save_pages_and_do_nothing_else(data_dir, fake_ai, internet, monkeypatch):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    monkeypatch.setattr(config, "WEB_PAGES_USERS", {"toon"})
    accounts.init()
    conn = accounts.connect()
    phone = TestClient(server.app)  # the Shortcut: no cookies, only the token
    with TestClient(server.app) as toon:
        _signed_in(toon, conn, "toon")
        page = toon.get("/account").text
        assert "Saving from your browser" in page and "javascript:" in page
        made = toon.post("/account/capture-tokens", data={"name": "iPhone"}).text
        token = made.split('id="cap-token" value="Bearer ')[1].split('"')[0]
        assert token.startswith("adbc_") and "iPhone" in made
        assert token not in toon.get("/account").text  # shown only once
        assert accounts.connect().execute("SELECT COUNT(*) FROM capture_tokens WHERE token_hash = ?",
                                          (token,)).fetchone()[0] == 0  # only its hash is stored

        body = json.dumps({"url": "https://blocked.example.com/story", "title": "Wild yeast", "html": ARTICLE})
        auth = {"Authorization": f"Bearer {token}", "Content-Type": "text/plain"}
        r = phone.post("/api/capture", content=body, headers=auth)
        assert r.status_code == 200 and "Wild yeast" in r.text
        article_id = toon.get("/api/articles").json()[0]["id"]
        assert _wait(toon, article_id)["status"] == "ready"
        assert "https://blocked.example.com/story" not in internet  # the page came from the browser

        # The token opens nothing else: not the library, not the account.
        assert phone.get("/api/articles", headers=auth).status_code == 401
        assert phone.get("/account", headers=auth, follow_redirects=False).status_code == 303
        assert phone.post("/api/capture", content="{}", headers=auth).status_code == 400
        assert phone.post("/api/capture", content=body,
                          headers={"Authorization": "Bearer adbc_wrong"}).status_code == 401
        # The ready-made Shortcut sends the pasted token as it is, with or without "Bearer".
        r = phone.post("/api/capture", content=body.replace("Wild yeast", "Sourdough"),
                       headers={"Authorization": f"  {token} ", "Content-Type": "text/plain"})
        assert r.status_code == 200 and "Sourdough" in r.text
        assert phone.post("/api/capture", content=body, headers={"Authorization": "Basic x"}).status_code == 401
        big = json.dumps({"url": "https://a.example.com/", "html": "x" * (webpages.MAX_PAGE_BYTES + 2_000_000)})
        assert phone.post("/api/capture", content=big, headers=auth).status_code == 413

        # Revoked, it no longer works.
        token_id = accounts.capture_tokens(conn, 1)[0]["id"]
        toon.post(f"/account/capture-tokens/{token_id}/revoke")
        assert phone.post("/api/capture", content=body, headers=auth).status_code == 401

        # Accounts without web pages get no tokens, and a token stops working when it is switched off.
        token = accounts.create_capture_token(conn, 1, "Mac")
        monkeypatch.setattr(config, "WEB_PAGES_USERS", set())
        assert phone.post("/api/capture", content=body, headers={"Authorization": f"Bearer {token}"}).status_code == 403
        assert "Saving from your browser" not in toon.get("/account").text
        assert toon.post("/account/capture-tokens", data={"name": "x"}).status_code == 404
    conn.close()


def test_the_ready_made_shortcut(data_dir, fake_ai, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    monkeypatch.setattr(config, "WEB_PAGES_USERS", {"toon"})
    made = tmp_path / "save-to-library.shortcut"
    monkeypatch.setattr(capture, "SHORTCUT", made)
    accounts.init()
    conn = accounts.connect()
    with TestClient(server.app) as toon:
        _signed_in(toon, conn, "toon")
        monkeypatch.setattr(config, "PUBLIC_URL", "https://library.example.com")  # after: cookies turn Secure
        assert "Add the Shortcut" not in toon.get("/account").text  # not made yet: build it yourself
        assert toon.get("/capture/shortcut").status_code == 404
        made.write_bytes(b"AEA1signed")
        made.with_suffix(".url").write_text("https://other.example.com\n")
        assert "Add the Shortcut" not in toon.get("/account").text  # made for another server
        made.with_suffix(".url").write_text("https://library.example.com/\n")
        assert "Add the Shortcut" in toon.get("/account").text
        r = toon.get("/capture/shortcut")
        assert r.status_code == 200 and r.content == b"AEA1signed"
        assert "Save%20to%20library.shortcut" in r.headers["content-disposition"]
        monkeypatch.setattr(config, "WEB_PAGES_USERS", set())
        assert toon.get("/capture/shortcut").status_code == 404
    conn.close()


def test_the_bookmarklet_window(data_dir, fake_ai, monkeypatch):
    monkeypatch.setattr(config, "WEB_PAGES_USERS", {"toon"})
    accounts.init()
    conn = accounts.connect()
    with TestClient(server.app) as toon:
        assert toon.get("/capture", follow_redirects=False).headers["location"] == "/login?next=/capture"
        _signed_in(toon, conn, "toon")
        r = toon.get("/capture")
        assert "Waiting for the page" in r.text and r.headers["x-frame-options"] == "DENY"
        assert "e.source !== window.opener" in r.text and "url.origin !== e.origin" in r.text
    conn.close()
    code = __import__("articledb.capture", fromlist=["bookmarklet"]).bookmarklet()
    assert code.startswith("javascript:") and "%" not in code and json.dumps(config.PUBLIC_URL) in code


def test_code_in_a_sentence_stays_in_the_sentence():
    raw = """<html><body><article><h1>Tool</h1>
      <p>Start the server with <code>--no-grammar</code> when the model should answer freely, as explained below.</p>
      <p>This second paragraph is only here so that there is enough text on the page to count as an article.</p>
      <div class="highlight"><pre>git clone tool\ncd tool</pre></div><pre><code>make all</code></pre>
      <table><tr><th>Option</th><th>Meaning</th></tr>
      <tr><td><code>-v</code></td><td>says <code>more</code> or <code>less</code></td></tr></table>
      </article></body></html>"""
    body = webpages.extract(raw, URL).body
    assert "with <code>--no-grammar</code> when" in body
    assert "says <code>more</code> or <code>less</code>" in body
    assert "<pre>git clone tool\ncd tool</pre>" in body and "<pre>make all</pre>" in body


def test_table_row_taller_than_a_page(tmp_path, monkeypatch):
    monkeypatch.setattr(webpages, "MAX_PDF_PAGES", 60)
    small = "<table><tr><th>Size</th></tr><tr><td>small</td></tr></table>"
    tall = ("<table><tr><th>Tier</th><th>Status</th></tr>"
            f"<tr><td>Spark</td><td>{'passed ' * 1500}<code>lastword</code></td></tr></table>")
    page = webpages.Page(url=URL, title="Receipts")
    body = f"<h2>First</h2>{small}<h2>Second</h2>{tall}<h2>Third</h2><p>The end.</p>"
    flat = webpages._fit_tables(body, tmp_path)
    assert flat.count("<table>") == 1 and "<b>Status:</b>" in flat  # the small table stays a table
    doc = pymupdf.open("pdf", webpages.render_pdf(page, body, tmp_path, "2026-12-24"))
    text = "".join(p.get_text() for p in doc)
    assert text.count("passed") == 1500 and "lastword" in text and "The end." in text
    assert [h[1] for h in doc.get_toc()] == ["First", "Second", "Third"]


def test_wide_table_keeps_all_its_columns(tmp_path):
    def table(columns):
        return ("<table><tr>" + "".join(f"<th>Benchmark{i}</th>" for i in range(columns)) + "</tr><tr>"
                + "".join(f"<td>score{i}</td>" for i in range(columns)) + "</tr></table>")
    page = webpages.Page(url=URL, title="Scores")
    assert 'class="small"' in webpages._fit_tables(table(6), tmp_path)  # smaller print is enough
    assert "<table" not in webpages._fit_tables(table(12), tmp_path)
    for columns in (3, 6, 12):
        doc = pymupdf.open("pdf", webpages.render_pdf(page, table(columns), tmp_path, "2026-12-24"))
        text = "".join(p.get_text() for p in doc)
        assert all(f"Benchmark{i}" in text and f"score{i}" in text for i in range(columns))


def test_long_line_of_code_wraps(tmp_path):
    page = webpages.Page(url=URL, title="Install")
    body = f"<pre>first line\n  download {'--option value ' * 12}--last\nend</pre>"
    doc = pymupdf.open("pdf", webpages.render_pdf(page, body, tmp_path, "2026-12-24"))
    text = doc[0].get_text()
    joined = re.sub(r"\s", "", text)  # where the lines break depends on the fonts
    assert joined.count("--optionvalue") == 12 and "--last" in joined and "first line\n" in text


KOREAN = "제 서버도 직접 점검해 봤습니다. 반대로 클라우드 서버에서도 집 컴퓨터에 연결할 수 있었습니다. " * 6


def _foreign(meta="", text=KOREAN):
    return f"<html><head>{meta}<title>Note</title></head><body><article><p>{text}</p></article></body></html>"


@pytest.mark.parametrize("meta", ["", '<meta charset="euc-kr">', '<?xml version="1.0" encoding="euc-kr"?>'])
def test_browser_pages_are_read_as_utf8_whatever_they_declare(meta, tmp_path):
    page = webpages.extract(_foreign(meta).encode(), URL)  # stored as UTF-8; X declares nothing
    assert "직접 점검해" in page.body
    pdf = tmp_path / "page.pdf"
    pdf.write_bytes(webpages.render_pdf(page, page.body, tmp_path / "img", "2026-12-27"))
    with pymupdf.open(pdf) as doc:
        assert "클라우드" in doc[0].get_text().replace("\n", "")


def test_fetched_pages_in_other_encodings():
    declared = _foreign('<meta charset="euc-kr">').encode("euc-kr")
    assert "직접 점검해" in webpages.extract(declared, URL).body
    assert "직접 점검해" in webpages._decode(_foreign().encode("euc-kr"), "text/html; charset=euc-kr")
    assert "직접 점검해" in webpages._decode(_foreign().encode("utf-16"))
    assert "café “à la”" in webpages._decode(_foreign(text="café “à la”").encode("cp1252"), "text/html; charset=ISO-8859-1")
    assert "직접" in webpages._decode(_foreign().encode() + b"\xff", "text/html; charset=utf-8")

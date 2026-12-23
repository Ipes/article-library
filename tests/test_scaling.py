"""Large libraries and more users: searches before indexing, what changed instead of the whole list,
storage limits, fewer database backups, and the pages about the service."""

import os
import shutil
import subprocess
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import numpy as np
import pytest
from test_projects import app, sign_in, upload, user_id  # noqa: F401 (app is a fixture)

from articledb import accounts, config, db, embed, ingest, legal, libraries, projects, search, server, storage
from test_core import _add, make_other_pdf, make_pdf

BACKUP = Path(__file__).parents[1] / "deploy" / "backup.sh"


# ---------- searches go before indexing ----------

@pytest.fixture
def ollama(monkeypatch):
    """A stand-in for Ollama that works through requests one at a time and remembers them."""
    sent, busy = [], threading.Lock()

    def post(self, url, json):
        with busy:
            time.sleep(0.05)
            sent.append(json["input"])
        vectors = np.ones((len(json["input"]), config.EMBED_DIM)).tolist()
        return httpx.Response(200, json={"embeddings": vectors}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.Client, "post", post)
    return sent


def test_a_search_does_not_wait_for_indexing(ollama):
    def index():
        with embed.in_background():
            embed.embed([f"passage {i}" for i in range(20)])

    worker = threading.Thread(target=index)
    worker.start()
    time.sleep(0.08)
    embed.embed(["a search"])
    at = ollama.index(["a search"])
    worker.join()
    assert at <= 3  # after the batch under way (and at most one that was just starting), not after all ten
    assert len(ollama) == 11 and all(len(batch) <= embed.BACKGROUND_BATCH for batch in ollama)


def test_indexing_waits_while_someone_is_waiting(ollama):
    def index():
        with embed.in_background():
            embed.embed(["passage"])

    with embed._turn(background=False):  # a search under way
        worker = threading.Thread(target=index)
        worker.start()
        time.sleep(0.1)
        assert ollama == []
    worker.join(2)
    assert ollama == [["passage"]]


def test_a_failed_search_does_not_block_indexing(monkeypatch):
    def refuse(self, url, json):
        raise httpx.ConnectError("no")

    monkeypatch.setattr(httpx.Client, "post", refuse)
    with pytest.raises(embed.EmbeddingError):
        embed.embed(["a search"])
    assert embed._waiting == 0


# ---------- keyword search ----------

def test_keyword_search_within_an_article_looks_at_all_of_it(library, tmp_path, monkeypatch):
    """The best matches of the whole library may not push out those of the article searched in."""
    first, _ = _add(library, make_pdf(tmp_path / "a.pdf")), _add(library, make_other_pdf(tmp_path / "b.pdf"))
    hits, _ = search.hybrid(library, '"sourdough"')
    assert hits and all(h["keyword"] for h in hits)
    article = hits[0]["article_id"]
    within, _ = search.hybrid(library, '"sourdough"', article_id=article, k=1)
    assert within and {h["article_id"] for h in within} == {article}
    other = next(r[0] for r in library.execute("SELECT id FROM articles WHERE id != ?", (article,)))
    assert all(h["article_id"] == other for h in search.hybrid(library, '"sourdough"', article_id=other)[0])
    assert first


@pytest.fixture
def no_worker(app, monkeypatch):  # noqa: F811
    """Nothing is indexed in the background, so only the test itself changes articles and file sizes."""
    monkeypatch.setattr(server.worker, "submit", lambda *a: None)


# ---------- what changed ----------

def test_changes_since(app, no_worker, tmp_path):  # noqa: F811
    sign_in(app, "anna")
    first = upload(app, make_pdf(tmp_path / "a.pdf"))
    lib = libraries.library_dir("anna")
    conn = db.connect(lib)
    old = (datetime.now(UTC) - timedelta(hours=1)).isoformat(timespec="seconds")
    conn.execute("UPDATE articles SET status = 'ready', updated_at = ?", (old,))
    conn.commit()
    second = upload(app, make_other_pdf(tmp_path / "b.pdf"))
    since = db.now()
    r = app.get("/api/articles/changes", params={"since": since}).json()
    assert [a["id"] for a in r["articles"]] == [second] and r["total"] == 2 and r["busy"] == 1
    # The same rows as in the whole list, so the page can put them in place.
    whole = {a["id"]: a for a in app.get("/api/articles").json()}
    assert r["articles"][0].keys() == whole[second].keys()

    ingest._set_status(conn, first, "error", "broken file")  # noticed, whatever the change was
    conn.close()
    changed = {a["id"]: a for a in app.get("/api/articles/changes", params={"since": since}).json()["articles"]}
    assert changed[first]["status"] == "error" and changed[first]["error"] == "broken file"
    assert app.get("/api/articles/changes", params={"since": "yesterday"}).status_code == 422


# ---------- storage limits ----------

def set_quota(name, gb):
    conn = accounts.connect()
    accounts.set_quota(conn, user_id(name), gb)
    conn.close()


def used(name):
    conn = accounts.connect()
    try:
        return storage.for_user(accounts.user_by_name(conn, name)).used
    finally:
        conn.close()


def test_uploads_stop_at_the_limit(app, no_worker, tmp_path):  # noqa: F811
    sign_in(app, "anna")
    pdf = make_pdf(tmp_path / "a.pdf")
    upload(app, pdf)
    set_quota("anna", used("anna") / storage.GB)
    other = make_other_pdf(tmp_path / "b.pdf")
    files = [("files", (p.name, p.read_bytes(), "application/pdf")) for p in (other, pdf)]
    refused, again = app.post("/api/articles", files=files).json()
    assert refused["full"] and "no room" in refused["error"] and "id" not in refused
    assert again["duplicate"]  # a file that is there already takes no space
    assert len(app.get("/api/articles").json()) == 1
    set_quota("anna", 0)  # no limit
    assert "id" in app.post("/api/articles", files=files[:1]).json()[0]


def test_the_default_limit_and_an_own_one(app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "QUOTA_GB", 5.0)
    sign_in(app, "toon")
    assert "of 5 GB used" in app.get("/account").text
    r = app.post(f"/admin/users/{user_id('toon')}/limit", data={"gb": "30"}, follow_redirects=False)
    assert r.status_code == 303 and "of 30 GB used" in app.get("/account").text and 'value="30"' in app.get("/admin").text
    app.post(f"/admin/users/{user_id('toon')}/limit", data={"gb": ""})
    assert "of 5 GB used" in app.get("/account").text
    assert app.post(f"/admin/users/{user_id('toon')}/limit", data={"gb": "lots"}).status_code == 400
    assert app.post(f"/admin/users/{user_id('toon')}/limit", data={"gb": "nan"}).status_code == 400
    sign_in(app, "anna")
    assert app.post(f"/admin/users/{user_id('anna')}/limit", data={"gb": "99"}).status_code == 403


def test_a_project_counts_for_its_owner_and_copies_count_once(app, no_worker, tmp_path):  # noqa: F811
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Ageing"}).json()["id"]
    app.post(f"/api/projects/{pid}/members", json={"username": "anna"})
    mine = upload(app, make_pdf(tmp_path / "a.pdf"))
    conn = db.connect(libraries.library_dir("toon"))
    ingest.ingest_article(conn, mine)
    pdf = ingest.pdf_path(conn, conn.execute("SELECT sha256 FROM articles").fetchone()[0]).stat().st_size
    conn.close()
    room = storage.for_library(projects.library_dir(pid))
    assert room.used == used("toon")
    app.post("/api/copy", json={"to_project": pid, "ids": [mine]})
    # The PDF is linked, so on the disk once: the copy only adds to the project's database.
    folders = [libraries.library_dir("toon"), projects.library_dir(pid)]
    apart = sum(storage.Room([f], None).used for f in folders)
    assert apart - storage.Room(folders, None).used == pdf

    # anna's upload to the project is toon's storage, not hers.
    before = used("anna")
    set_quota("toon", used("toon") / storage.GB)
    sign_in(app, "anna")
    r = app.post("/api/articles", params={"project": pid},
                 files=[("files", ("b.pdf", make_other_pdf(tmp_path / "b.pdf").read_bytes(), "application/pdf"))])
    assert r.json()[0]["full"] and used("anna") == before


def test_copying_skips_what_does_not_fit(app, no_worker, tmp_path):  # noqa: F811
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Ageing"}).json()["id"]
    app.post(f"/api/projects/{pid}/members", json={"username": "anna"})
    in_project = upload(app, make_pdf(tmp_path / "a.pdf"), project=pid)
    conn = db.connect(projects.library_dir(pid))
    ingest.ingest_article(conn, in_project)
    conn.close()
    sign_in(app, "anna")
    app.get("/api/articles")
    set_quota("anna", (used("anna") + 10) / storage.GB)
    r = app.post("/api/copy", params={"project": pid}, json={"to_project": None, "ids": [in_project]}).json()
    assert r["copied"] == 0 and "no room" in r["skipped"][0]["reason"]


# ---------- backups ----------

def _can_run_backup() -> bool:
    gnu_date = subprocess.run(["date", "-u", "-d", "2026-12-01"], check=False, capture_output=True).returncode == 0
    return gnu_date and shutil.which("rclone") is not None


@pytest.mark.skipif(not _can_run_backup(), reason="needs rclone and GNU date, as in the server's image")
def test_older_backups_are_kept_weekly(tmp_path):
    today = datetime.now(UTC).date()
    days = [today - timedelta(days=n) for n in range(45)]
    for d in days:
        (tmp_path / "databases" / d.isoformat()).mkdir(parents=True)
        (tmp_path / "databases" / d.isoformat() / "accounts.db").write_text("x")
    env = {**os.environ, "R2_BUCKET": str(tmp_path), "RCLONE_CONFIG_R2_TYPE": "local", "RCLONE_CONFIG_R2_ACCESS_KEY_ID": "x"}
    for _ in range(2):  # a second run changes nothing
        subprocess.run(["sh", str(BACKUP), "--prune"], env=env, check=True)
        kept = {date.fromisoformat(p.parent.name) for p in tmp_path.glob("databases/*/accounts.db")}
        assert set(days[:8]) <= kept and min(kept) >= today - timedelta(days=30)
        older = [d for d in kept if d < today - timedelta(days=7)]
        weeks = {d.isocalendar()[:2] for d in days[:31]}
        assert {d.isocalendar()[:2] for d in kept} == weeks  # one for every week ...
        assert len({d.isocalendar()[:2] for d in older}) == len(older)  # ... and only one


# ---------- terms, privacy policy, source code ----------

def test_legal_pages_need_an_operator(app, monkeypatch):  # noqa: F811
    assert app.get("/terms").status_code == 404 and app.get("/privacy").status_code == 404
    assert "/terms" not in app.get("/login").text
    monkeypatch.setattr(config, "OPERATOR", {"name": "Example <Ltd>", "address": "1 Street, Town", "country": "Utopia",
                                             "email": "hello@example.org", "number": ""})
    monkeypatch.setattr(config, "SOURCE_URL", "https://example.org/source")
    assert "Ltd&gt;, 1 Street, Town (" in app.get("/terms").text
    monkeypatch.setitem(config.OPERATOR, "address", "")  # may be left out
    assert "Ltd&gt; (" in app.get("/terms").text
    for path in ("/terms", "/privacy"):  # readable without an account
        page = app.get(path)
        assert page.status_code == 200 and "Example &lt;Ltd&gt;" in page.text and "hello@example.org" in page.text
        assert "None" not in page.text and "{" not in page.text.split('<div class="legal">')[1]
    assert 'href="https://example.org/source"' in app.get("/login").text
    conn = accounts.connect()
    link = accounts.create_invite(conn, accounts.create_user(conn, "carl")["id"])
    conn.close()
    assert "you agree to" in app.get(f"/invite/{link}").text
    sign_in(app, "anna")
    assert 'href="/privacy"' in app.get("/").text
    assert legal.online()

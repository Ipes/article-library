import re

import pytest
from fastapi.testclient import TestClient

from articledb import accounts, config, db, ingest, libraries, server, webauth
from test_core import _add, make_pdf


@pytest.fixture
def conn(data_dir):
    accounts.init()
    c = accounts.connect()
    yield c
    c.close()


def test_passwords_are_hashed():
    stored = accounts.hash_password("correct horse battery")
    assert stored.startswith("scrypt$") and "correct" not in stored
    assert accounts.verify_password("correct horse battery", stored)
    assert not accounts.verify_password("wrong horse battery", stored)
    assert not accounts.verify_password("anything", None)
    with pytest.raises(accounts.AccountError):
        accounts.check_password_rules("short")


def test_invite_sign_in_and_disable(conn):
    user = accounts.create_user(conn, "Anna")
    assert user["username"] == "anna" and user["password_hash"] is None
    with pytest.raises(accounts.AccountError, match="already"):
        accounts.create_user(conn, "anna")
    with pytest.raises(accounts.AccountError):
        accounts.create_user(conn, "../etc")
    assert accounts.authenticate(conn, "anna", "") is None  # no password before the invite is accepted

    old = accounts.create_invite(conn, user["id"])
    token = accounts.create_invite(conn, user["id"])
    assert accounts.invite_user(conn, old) is None  # a new link replaces the old one
    accounts.accept_invite(conn, token, "a long enough password")
    assert (libraries.library_dir("anna") / "library.db").exists()
    with pytest.raises(accounts.AccountError, match="expired"):
        accounts.accept_invite(conn, token, "another long password")  # links work once

    assert accounts.authenticate(conn, "ANNA", "a long enough password")["id"] == user["id"]
    assert accounts.authenticate(conn, "anna", "wrong password!") is None
    session = accounts.create_session(conn, user["id"])
    assert accounts.session_user(conn, session)["username"] == "anna"
    assert token not in str(conn.execute("SELECT * FROM invites").fetchall())

    accounts.set_disabled(conn, user["id"], True)
    assert accounts.session_user(conn, session) is None
    assert accounts.authenticate(conn, "anna", "a long enough password") is None
    accounts.set_disabled(conn, user["id"], False)
    session = accounts.create_session(conn, user["id"])
    accounts.end_session(conn, session)
    assert accounts.session_user(conn, session) is None


def _grant(conn, user_id):
    """A Claude connection and a capture token, as the app stores them."""
    conn.execute("""INSERT INTO oauth_tokens(token_hash, kind, grant_id, client_id, user_id, scopes, resource,
                    expires_at, granted_at) VALUES ('h' || ?, 'refresh', 'g', 'c', ?, '[]', 'r', 9999999999, '2026-11-01T00:00:00+00:00')""",
                 (user_id, user_id))
    conn.commit()
    accounts.create_capture_token(conn, user_id, "Safari")


def _count(conn, table, user_id):
    return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (user_id,)).fetchone()[0]


def test_recovery_revokes_access(conn):
    anna, toon = accounts.create_user(conn, "anna"), accounts.create_user(conn, "toon")
    for u in (anna, toon):
        accounts.accept_invite(conn, accounts.create_invite(conn, u["id"]), "a long enough password")
        _grant(conn, u["id"])
    here, phone = accounts.create_session(conn, anna["id"]), accounts.create_session(conn, anna["id"])

    # Changing the password signs out the other devices; Claude and capture tokens stay.
    accounts.change_password(conn, anna["id"], "a long enough password", "a new long password", keep_session=here)
    assert accounts.session_user(conn, here) and accounts.session_user(conn, phone) is None
    assert _count(conn, "oauth_tokens", anna["id"]) == 1 and _count(conn, "capture_tokens", anna["id"]) == 1

    # A reset by sign-in link (account recovery) ends everything.
    accounts.accept_invite(conn, accounts.create_invite(conn, anna["id"]), "a third long password")
    assert accounts.session_user(conn, here) is None
    assert _count(conn, "oauth_tokens", anna["id"]) == 0 and _count(conn, "capture_tokens", anna["id"]) == 0
    assert _count(conn, "oauth_tokens", toon["id"]) == 1  # others are not affected

    # After a restore: everyone, and the sign-in links issued before it.
    toons = accounts.create_session(conn, toon["id"])
    link = accounts.create_invite(conn, toon["id"])
    accounts.sign_out_everywhere(conn, None)
    assert accounts.session_user(conn, toons) is None and accounts.invite_user(conn, link) is None
    assert conn.execute("SELECT COUNT(*) FROM oauth_tokens").fetchone()[0] == 0


def test_sign_out_everywhere_button(conn, monkeypatch):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    user = accounts.create_user(conn, "anna")
    accounts.accept_invite(conn, accounts.create_invite(conn, user["id"]), "a long enough password")
    _grant(conn, user["id"])
    other = accounts.create_session(conn, user["id"])
    with TestClient(server.app) as client:
        client.post("/login", data={"username": "anna", "password": "a long enough password"})
        assert "Sign out everywhere and disconnect apps" in client.get("/account").text
        r = client.post("/account/sign-out-everywhere", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert client.get("/api/articles").status_code == 401
    assert accounts.session_user(conn, other) is None
    assert _count(conn, "oauth_tokens", user["id"]) == 0 and _count(conn, "capture_tokens", user["id"]) == 0


def test_login_throttle():
    t = accounts.LoginThrottle(limit=3, window=60, name_limit=10)
    for _ in range(3):
        assert t.wait_seconds("user:anna", "ip:1") == 0
        t.failed("user:anna", "ip:1")
    assert t.wait_seconds("user:bob", "ip:1") > 0  # this address has to wait, for any account
    assert t.wait_seconds("user:anna", "ip:2") == 0  # but the account isn't locked for its owner
    for n in range(7):
        t.failed("user:anna", f"ip:other{n}")
    assert t.wait_seconds("user:anna", "ip:2") > 0  # until very many addresses are guessing together
    t.succeeded("user:anna")
    assert t.wait_seconds("user:anna", "ip:2") == 0


def _invite(conn, name, admin=False):
    user = accounts.create_user(conn, name, is_admin=admin)
    return accounts.create_invite(conn, user["id"])


def test_web_sign_in_and_private_libraries(conn, fake_ai, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    toon_link, anna_link = _invite(conn, "toon", admin=True), _invite(conn, "anna")
    anna_lib = libraries.library_dir("anna")
    db.init_db(anna_lib)
    lib = db.connect(anna_lib)
    _add(lib, make_pdf(tmp_path / "paper.pdf"))
    lib.close()

    anna = TestClient(server.app)  # a second browser; the app is already started by the first
    with TestClient(server.app) as toon:
        r = toon.get("/article/1?q=dough", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login?next=/article/1%3Fq%3Ddough"
        assert toon.get("/api/articles").status_code == 401
        assert toon.get("/api/articles/1/pdf").status_code == 401

        page = toon.get(f"/invite/{toon_link}")
        # With no-referrer, browsers send "Origin: null" with the form, and it would be refused.
        assert page.status_code == 200 and 'content="same-origin"' in page.text
        r = toon.post(f"/invite/{toon_link}", data={"password": "long password 1", "repeat": "different"})
        assert r.status_code == 400 and "not the same" in r.text
        r = toon.post(f"/invite/{toon_link}", data={"password": "long password 1", "repeat": "long password 1"},
                      headers={"Origin": "http://testserver"}, follow_redirects=False)  # as a browser sends it
        assert r.status_code == 303 and "httponly" in r.headers["set-cookie"].lower()
        assert toon.get(f"/invite/{toon_link}").status_code == 410
        assert toon.get("/api/me").json() == {"username": "toon", "is_admin": True, "web_pages": False,
                                             "projects": False}

        anna.post(f"/invite/{anna_link}", data={"password": "anna's password", "repeat": "anna's password"})
        assert [a["title"] for a in anna.get("/api/articles").json()] == ["Sourdough Fermentation Dynamics"]
        pdf = anna.get("/api/articles/1/pdf")
        assert pdf.status_code == 200 and "private" in pdf.headers["cache-control"]
        # Opening it again costs a 304, not the whole file; and only for its owner.
        assert anna.get("/api/articles/1/pdf", headers={"If-None-Match": pdf.headers["etag"]}).status_code == 304
        assert toon.get("/api/articles/1/pdf", headers={"If-None-Match": pdf.headers["etag"]}).status_code == 404
        assert anna.get("/api/articles/1/pdf", headers={"Range": "bytes=0-99"}).status_code == 206
        # Shown in the viewer, or saved under a name made from its details.
        assert pdf.headers["content-disposition"].startswith("inline")
        saved = anna.get("/api/articles/1/pdf?download=1")
        assert saved.content == pdf.content and saved.headers["content-disposition"].startswith("attachment;")
        assert "Sourdough%20Fermentation%20Dynamics.pdf" in saved.headers["content-disposition"]
        # Toon's library is his own: Anna's article doesn't exist there.
        assert toon.get("/api/articles").json() == []
        assert toon.get("/api/articles/1/pdf").status_code == 404
        assert toon.get("/api/search", params={"q": "sourdough"}).json()["results"] == []

        # Only administrators manage users; they see library sizes, not contents.
        assert anna.get("/admin").status_code == 403
        page = toon.get("/admin").text
        assert "anna" in page and "Sourdough" not in page
        r = toon.post("/admin/users", data={"username": "bob"})
        link = re.search(r'value="(http[^"]+/invite/[^"]+)"', r.text).group(1)
        assert link.startswith("http") and toon.get(link.split("testserver", 1)[-1]).status_code == 200
        anna_id = accounts.user_by_name(conn, "anna")["id"]
        toon.post(f"/admin/users/{anna_id}/disable")
        assert anna.get("/api/me").status_code == 401  # signed out at once
        toon.post(f"/admin/users/{anna_id}/enable")

        # Requests from other sites that change something are refused.
        assert toon.post("/logout", headers={"Origin": "https://evil.example"}).status_code == 403
        r = toon.post("/logout", follow_redirects=False)
        assert r.status_code == 303 and toon.get("/api/me").status_code == 401


def test_web_login_form(conn, monkeypatch):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    accounts.accept_invite(conn, _invite(conn, "anna"), "anna's password")
    with TestClient(server.app) as client:
        r = client.post("/login", data={"username": "anna", "password": "anna's password", "next": "//evil.example"},
                        follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/"  # never redirects off-site
        assert client.get("/api/me").status_code == 200
        r = client.post("/login", data={"username": "anna", "password": "anna's password", "next": "/article/3"},
                        follow_redirects=False)
        assert r.headers["location"] == "/article/3"

        for _ in range(5):
            r = client.post("/login", data={"username": "anna", "password": "guess"})
            assert r.status_code == 400 and "Wrong user name or password" in r.text
        r = client.post("/login", data={"username": "anna", "password": "anna's password"})
        assert r.status_code == 429 and "Too many failed attempts" in r.text


def test_login_throttle_behind_proxy(conn, monkeypatch):
    """Behind Cloudflare all requests come from the tunnel; one visitor's guesses mustn't lock out the rest."""
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    monkeypatch.setattr(config, "CLIENT_IP_HEADER", "cf-connecting-ip")
    accounts.accept_invite(conn, _invite(conn, "anna"), "anna's password")
    with TestClient(server.app) as client:
        for i in range(5):
            client.post("/login", data={"username": f"guess{i}", "password": "guess"},
                        headers={"CF-Connecting-IP": "203.0.113.9"})
        r = client.post("/login", data={"username": "nobody", "password": "x"}, headers={"CF-Connecting-IP": "203.0.113.9"})
        assert r.status_code == 429
        r = client.post("/login", data={"username": "anna", "password": "anna's password"},
                        headers={"CF-Connecting-IP": "198.51.100.4"}, follow_redirects=False)
        assert r.status_code == 303

        # With X-Forwarded-For only the proxy's own (last) entry counts, not what the visitor sent along.
        monkeypatch.setattr(config, "CLIENT_IP_HEADER", "x-forwarded-for")
        monkeypatch.setattr(webauth, "throttle", accounts.LoginThrottle())
        for i in range(5):
            client.post("/login", data={"username": f"guess{i}", "password": "guess"},
                        headers={"X-Forwarded-For": f"10.0.0.{i}, 203.0.113.7"})
        r = client.post("/login", data={"username": "nobody", "password": "x"},
                        headers={"X-Forwarded-For": "10.9.9.9, 203.0.113.7"})
        assert r.status_code == 429


def test_folders_and_moving_articles(conn, fake_ai, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    link = _invite(conn, "anna")
    with TestClient(server.app) as anna:
        anna.post(f"/invite/{link}", data={"password": "anna's password", "repeat": "anna's password"})
        thesis = anna.post("/api/folders", json={"name": "Thesis"}).json()
        ch2 = anna.post("/api/folders", json={"name": "Chapter 2", "parent_id": thesis["id"]}).json()
        assert anna.get("/api/folders").json() == [ch2, thesis]  # by name
        assert anna.post("/api/folders", json={"name": "thesis"}).status_code == 400
        assert anna.post("/api/folders", json={"name": "  "}).status_code == 400

        # A PDF added while a folder is open goes into that folder.
        pdf = make_pdf(tmp_path / "paper.pdf").read_bytes()
        r = anna.post("/api/articles", files=[("files", ("paper.pdf", pdf, "application/pdf"))],
                      data={"folder_id": str(ch2["id"])})
        article = r.json()[0]["id"]
        assert anna.get("/api/articles").json()[0]["folder_ids"] == [ch2["id"]]
        move = lambda **kw: anna.post("/api/articles/move", json={"ids": [article], **kw})
        # Add keeps its other folders; moving from the folder being viewed leaves only that one.
        assert move(action="add", folder_id=thesis["id"]).json() == {
            "changed": 1, "folders": {str(article): [thesis["id"], ch2["id"]]}}
        other = anna.post("/api/folders", json={"name": "Other"}).json()
        assert move(folder_id=other["id"], from_folder_id=thesis["id"]).json()["folders"][str(article)] == [ch2["id"], other["id"]]
        # Viewing Thesis with its subfolders, moving takes it out of Chapter 2 as well.
        assert move(folder_id=thesis["id"], from_folder_id=thesis["id"], with_subfolders=True).json()["folders"][
            str(article)] == [thesis["id"], other["id"]]
        assert move(action="remove", from_folder_id=other["id"]).json()["folders"][str(article)] == [thesis["id"]]
        assert move(action="remove").status_code == 400
        assert move(folder_id=None).json() == {"changed": 1, "folders": {str(article): []}}  # Unfiled
        assert move(folder_id=None).json()["changed"] == 0
        assert "folder_ids" not in anna.get(f"/api/articles/{article}").json()
        assert move(folder_id=999).status_code == 404
        assert move(action="add", folder_id=ch2["id"]).json()["changed"] == 1

        assert anna.patch(f"/api/folders/{thesis['id']}", json={"parent_id": ch2["id"]}).status_code == 400
        moved = anna.patch(f"/api/folders/{ch2['id']}", json={"parent_id": None, "name": "Ch. 2"}).json()
        assert moved == {"id": ch2["id"], "parent_id": None, "name": "Ch. 2"}
        assert anna.delete(f"/api/folders/{thesis['id']}").json() == {"deleted": thesis["id"]}
        assert anna.delete(f"/api/folders/{thesis['id']}").status_code == 404


def test_too_large_upload_is_refused(conn, fake_ai, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    monkeypatch.setattr(config, "MAX_UPLOAD_MB", 0.001)  # 1000 bytes
    link = _invite(conn, "anna")
    with TestClient(server.app) as anna:
        anna.post(f"/invite/{link}", data={"password": "anna's password", "repeat": "anna's password"})
        pdf = make_pdf(tmp_path / "paper.pdf").read_bytes()
        assert len(pdf) > 1000
        r = anna.post("/api/articles", files=[("files", ("book.pdf", pdf, "application/pdf")),
                                              ("files", ("small.pdf", b"%PDF-1.4 tiny", "application/pdf"))])
        big, small = r.json()
        assert "too large" in big["error"] and "id" not in big
        assert "too large" not in small.get("error", "")  # the rest of the batch is still handled
        assert all(a["filename"] != "book.pdf" for a in anna.get("/api/articles").json())

"""The Claude connector: OAuth sign-in and MCP calls over HTTP, as Claude makes them."""

import base64
import hashlib
import json
import secrets
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from articledb import accounts, db, ingest, libraries, server
from test_core import _add, make_other_pdf, make_pdf

BASE = "http://localhost:8484"  # the default ARTICLEDB_PUBLIC_URL
CALLBACK = "https://claude.ai/api/mcp/auth_callback"


@pytest.fixture
def app(data_dir, fake_ai, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    accounts.init()
    conn = accounts.connect()
    for name, pdf in (("toon", make_pdf), ("anna", make_other_pdf)):
        user = accounts.create_user(conn, name)
        accounts.accept_invite(conn, accounts.create_invite(conn, user["id"]), f"{name}'s password")
        lib = db.connect(libraries.library_dir(name))
        _add(lib, pdf(tmp_path / f"{name}.pdf"))
        lib.close()
    conn.close()
    with TestClient(server.app, base_url=BASE) as client:
        yield client


def register(client, redirect=CALLBACK):
    return client.post("/register", json={
        "redirect_uris": [redirect], "client_name": "Claude", "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
    })


def connect(client, user, decision="allow"):
    """Claude's side of the flow, with `user` signing in and answering the consent page."""
    claude = register(client).json()
    verifier = secrets.token_urlsafe(40)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    r = client.get("/authorize", params={
        "response_type": "code", "client_id": claude["client_id"], "redirect_uri": CALLBACK, "state": "xyz",
        "code_challenge": challenge, "code_challenge_method": "S256", "resource": f"{BASE}/mcp",
    }, follow_redirects=False)
    consent = r.headers["location"]
    r = client.get(consent, follow_redirects=False)
    assert r.headers["location"].startswith("/login?next=/oauth/consent/")  # signs in first
    client.post("/login", data={"username": user, "password": f"{user}'s password"})
    page = client.get(consent)
    assert "Connect Claude?" in page.text and f"signed in as <b>{user}</b>" in page.text
    r = client.post(consent, data={"decision": decision}, follow_redirects=False)
    back = urlparse(r.headers["location"])
    params = parse_qs(back.query)
    assert f"{back.scheme}://{back.netloc}{back.path}" == CALLBACK and params["state"] == ["xyz"]
    client.post("/logout")
    if decision != "allow":
        return params
    code = params["code"][0]
    token = client.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK,
        "client_id": claude["client_id"], "code_verifier": verifier, "resource": f"{BASE}/mcp",
    })
    assert token.status_code == 200
    reuse = client.post("/token", data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": CALLBACK,
        "client_id": claude["client_id"], "code_verifier": verifier,
    })
    assert reuse.status_code == 400  # codes work once
    return {**token.json(), "client_id": claude["client_id"]}


def call(client, access_token, tool, **arguments):
    r = client.post("/mcp", headers={
        "Authorization": f"Bearer {access_token}", "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
    if r.status_code != 200:
        return r.status_code
    data = json.loads(next(line[5:] for line in r.text.splitlines() if line.startswith("data:")))
    return data["result"]["content"][0]["text"]


def plain(text):
    """A tool's answer without the closing line about the history."""
    return text.split("\n\nRecorded in the library's history")[0] if isinstance(text, str) else text


def test_discovery_documents(app):
    assert app.post("/mcp", json={}).status_code == 401
    resource = app.get("/.well-known/oauth-protected-resource/mcp").json()
    assert resource["resource"] == f"{BASE}/mcp" and resource["authorization_servers"] == [BASE]
    meta = app.get("/.well-known/oauth-authorization-server").json()
    assert meta["registration_endpoint"] == f"{BASE}/register" and "S256" in meta["code_challenge_methods_supported"]


def test_each_user_gets_their_own_library(app):
    toon, anna = connect(app, "toon"), connect(app, "anna")
    assert "Sourdough" in call(app, toon["access_token"], "list_articles")
    assert "Coral Reef" not in call(app, toon["access_token"], "list_articles")
    assert "Coral Reef" in call(app, anna["access_token"], "list_articles")
    assert "Sourdough" not in call(app, anna["access_token"], "search_library", query="sourdough fermentation")
    assert call(app, "made-up-token", "list_articles") == 401


def test_folders_in_the_connector(app):
    from articledb import folders

    lib = db.connect(libraries.library_dir("toon"))
    thesis = folders.create(lib, "Thesis")
    ch2 = folders.create(lib, "Chapter 2", thesis["id"])
    reading = folders.create(lib, "Reading")
    folders.file_articles(lib, [1], "add", ch2["id"])
    folders.file_articles(lib, [1], "add", reading["id"])
    lib.close()
    toon = connect(app, "toon")["access_token"]
    assert "folders: Reading; Thesis › Chapter 2" in call(app, toon, "list_articles")
    assert "Sourdough" in call(app, toon, "list_articles", folder="Reading")
    assert call(app, toon, "list_articles", folder="unfiled") == "No matching articles."
    assert "Sourdough" in call(app, toon, "list_articles", folder="thesis")  # includes subfolders
    assert "Sourdough" in call(app, toon, "list_articles", folder="Thesis > Chapter 2")
    assert call(app, toon, "list_articles", folder="Nope").startswith("No folder named “Nope”. Folders: Reading; Thesis")
    assert "Folders: Reading; Thesis › Chapter 2" in call(app, toon, "get_article", article_id=1)


def test_organizing_from_claude(app):
    toon = connect(app, "toon")["access_token"]
    tools = app.post("/mcp", headers={
        "Authorization": f"Bearer {toon}", "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    data = json.loads(next(line[5:] for line in tools.text.splitlines() if line.startswith("data:")))
    hints = {t["name"]: t["annotations"]["readOnlyHint"] for t in data["result"]["tools"]}
    assert not hints["organize_articles"] and not hints["delete_folder"] and hints["list_folders"]

    assert call(app, toon, "list_folders") == "No folders yet.\n\nUnfiled: 1 of 1 articles"
    assert "Abstract: " in call(app, toon, "list_articles", folder="unfiled", abstracts=True)
    done = call(app, toon, "organize_articles", moves=[{"folder": "Baking › Bread", "article_ids": [1]}])
    assert done.startswith("Created 2 folders: Baking; Baking › Bread\nFiled 1 article:\n- Baking › Bread: 1")
    assert "undo_change(" in done  # recorded: one call is one step in the history
    assert call(app, toon, "list_folders").startswith(
        "Folders:\n- Baking (1 article, 0 directly in it)\n  - Bread (1 article)")
    # An article can be in several folders: "add" keeps it where it is, "move" files it in exactly the listed ones.
    added = call(app, toon, "organize_articles", moves=[{"folder": "Favourites", "article_ids": [1]}], mode="add")
    assert added.startswith("Created 1 folder: Favourites\nAdded 1 article:\n- Favourites: 1")
    assert "folders: Baking › Bread; Favourites" in call(app, toon, "list_articles")
    assert call(app, toon, "list_folders").endswith(
        "Unfiled: 0 of 1 articles (an article can be in several folders, so the counts can add up to more)")
    moved = call(app, toon, "organize_articles", moves=[{"folder": "Baking › Bread", "article_ids": [1]}])
    assert "Taken out of their other folders: 1 left Favourites" in moved
    assert "(folder: Baking › Bread)" in call(app, toon, "list_articles")
    assert plain(call(app, toon, "delete_folder", folder="Favourites")) == "Deleted “Favourites”."
    assert call(app, toon, "organize_articles", moves=[{"folder": "X", "article_ids": [42]}]) == (
        "Nothing was changed: No article with ID 42.")

    assert plain(call(app, toon, "rename_folder", folder="bread", new_name="Sourdough", new_parent="")) == (
        "Done: the folder is now “Sourdough”.")
    # A folder with articles can go too: they leave it (no article is deleted), and it can be undone.
    gone = call(app, toon, "delete_folder", folder="Sourdough")
    assert plain(gone) == "Deleted “Sourdough”. Its 1 article is now in no folder (unless they are in others)."
    change = gone.split('undo_change("')[1].split('")')[0]
    assert plain(call(app, toon, "undo_change", change_id=change)).startswith("Undone:\n  Deleted the folder “Sourdough”")
    assert "(folder: Sourdough)" in call(app, toon, "list_articles")
    call(app, toon, "delete_folder", folder="Sourdough")
    assert plain(call(app, toon, "delete_folder", folder="Baking")) == "Deleted “Baking”."
    assert call(app, toon, "delete_folder", folder="Baking").startswith("Nothing was changed: No folder named")

    anna = connect(app, "anna")["access_token"]  # each user organises only their own library
    assert call(app, anna, "list_folders") == "No folders yet.\n\nUnfiled: 1 of 1 articles"


def test_refresh_rotates_tokens(app):
    toon = connect(app, "toon")
    r = app.post("/token", data={"grant_type": "refresh_token", "refresh_token": toon["refresh_token"],
                                 "client_id": toon["client_id"]})
    fresh = r.json()
    assert r.status_code == 200 and fresh["access_token"] != toon["access_token"]
    assert call(app, toon["access_token"], "list_articles") == 401  # old tokens stop working
    assert "Sourdough" in call(app, fresh["access_token"], "list_articles")
    again = app.post("/token", data={"grant_type": "refresh_token", "refresh_token": toon["refresh_token"],
                                     "client_id": toon["client_id"]})
    assert again.status_code == 400


def test_cancel_disconnect_and_disable(app):
    assert connect(app, "toon", decision="deny")["error"] == ["access_denied"]

    toon = connect(app, "toon")
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    page = app.get("/account").text
    assert "Claude" in page and f"{BASE}/mcp" in page
    grant = page.split("/account/apps/")[1].split("/")[0]
    app.post(f"/account/apps/{grant}/disconnect")
    assert call(app, toon["access_token"], "list_articles") == 401
    app.post("/logout")

    anna = connect(app, "anna")
    conn = accounts.connect()
    accounts.set_disabled(conn, accounts.user_by_name(conn, "anna")["id"], True)
    conn.close()
    assert call(app, anna["access_token"], "list_articles") == 401


def test_only_known_redirects_and_this_resource(app):
    r = register(app, "https://evil.example/callback")
    assert r.status_code == 400 and r.json()["error"] == "invalid_redirect_uri"
    assert register(app, "https://claude.ai/api/mcp/auth_callback").status_code == 201
    claude = register(app).json()
    r = app.get("/authorize", params={
        "response_type": "code", "client_id": claude["client_id"], "redirect_uri": CALLBACK, "state": "s",
        "code_challenge": "x" * 43, "code_challenge_method": "S256", "resource": "https://other.example/mcp",
    }, follow_redirects=False)
    assert "error=invalid_target" in r.headers["location"]


def test_cleanup_keeps_what_is_still_used(app):
    toon = connect(app, "toon")
    unused = register(app).json()["client_id"]
    conn = accounts.connect()
    with conn:  # a day later, with the access token expired
        conn.execute("UPDATE oauth_clients SET created_at = '2000-01-01T00:00:00+00:00'")
        conn.execute("UPDATE oauth_tokens SET expires_at = 0 WHERE kind = 'access'")
    assert accounts.cleanup()["unused clients"] == 1 and accounts.cleanup()["unused clients"] == 0
    clients = {r[0] for r in conn.execute("SELECT client_id FROM oauth_clients")}
    assert toon["client_id"] in clients and unused not in clients  # approved once, so Claude can come back
    assert [r[0] for r in conn.execute("SELECT kind FROM oauth_tokens")] == ["refresh"]
    conn.close()
    r = app.post("/token", data={"grant_type": "refresh_token", "refresh_token": toon["refresh_token"],
                                 "client_id": toon["client_id"]})
    assert "Sourdough" in call(app, r.json()["access_token"], "list_articles")


def test_completing_details_and_annotating_from_claude(app):
    from articledb import edits

    toon = connect(app, "toon")["access_token"]
    assert "(missing: authors, journal, doi)" in call(app, toon, "list_articles", incomplete=True)
    page = call(app, toon, "read_pages", article_id=1)
    assert "--- page 1 ---" in page and "Journal of Crumb" in page  # the raw page, references and all

    done = call(app, toon, "update_article_info", article_id=1, authors=["Ann Baker", " Bo  Crust "], year=2021,
                doi="https://doi.org/10.1234/Dough.1")
    assert done.splitlines()[:4] == ["Updated article 1:", "- authors: (empty) → Ann Baker, Bo Crust",
                                     "- year: 2001 → 2021", "- doi: (empty) → 10.1234/dough.1"]
    assert call(app, toon, "update_article_info", article_id=1, year=3021) == (
        "Nothing was changed: 3021 isn't a plausible publication year.")
    assert call(app, toon, "update_article_info", article_id=1, year=2021).startswith("Nothing changed")
    assert "Baker & Crust, 2021" in call(app, toon, "list_articles")

    quote = "Starter cultures differ between bakeries, e.g. in  their dominant species."  # crosses a line
    added = call(app, toon, "add_annotation", article_id=1, quote=quote, note="Why starters taste different")
    assert added.startswith("Added annotation 1 on page 1 (§1 Introduction")
    assert f"{BASE}/article/1?ann=1" in added
    assert call(app, toon, "add_annotation", article_id=1, quote=quote,
                note="Why starters taste different").startswith("Annotation 1 already exists")
    assert call(app, toon, "add_annotation", article_id=1, quote="Rye flour was used.").startswith(
        "Nothing was added: couldn't find that text")
    lib = db.connect(libraries.library_dir("toon"))
    ann = lib.execute("SELECT * FROM annotations WHERE id = 1").fetchone()
    rects = json.loads(ann["rects"])
    assert ann["author"] == "claude" and ann["quote"] == quote.replace("  ", " ")
    assert len(rects) == 2 and all(r[0] == 0 and 72 <= r[1] < r[3] for r in rects)  # one per line
    mine = edits.add_annotation(lib, 1, [[0, 72, 300, 200, 312]], "Dough samples", "My own note")
    lib.close()
    shown = call(app, toon, "get_annotations", article_id=1)
    assert "Annotation 1 [added by Claude]" in shown and "Note: Why starters taste different" in shown
    assert f"Annotation {mine['id']} [the user's own]" in shown and "Note: My own note" in shown
    assert "ANNOTATION ADDED BY CLAUDE" in call(app, toon, "get_passage", passage_id=_annotation_chunk(1))

    # Claude can now remove the user's own highlights too; it is recorded, and the user can take it back.
    removed = call(app, toon, "delete_annotation", annotation_id=mine["id"])
    assert plain(removed) == f"Removed annotation {mine['id']} (the user's own): “Dough samples”."
    assert plain(call(app, toon, "delete_annotation", annotation_id=1)).startswith("Removed annotation 1 (added by Claude)")
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    art = app.get("/api/articles/1").json()
    assert art["authors"] == ["Ann Baker", "Bo Crust"] and art["annotations"] == []
    step = next(s for s in app.get("/api/history").json() if s["label"] == "delete_annotation" and not s["undone_by"]
                and "Dough samples" in s["changes"][0])
    assert step["via"] == "claude" and step["actor"] == "toon"
    app.post(f"/api/history/{step['id']}/undo", json={})
    assert [a["id"] for a in app.get("/api/articles/1").json()["annotations"]] == [mine["id"]]


def _annotation_chunk(annotation_id):
    lib = db.connect(libraries.library_dir("toon"))
    try:
        return lib.execute("SELECT id FROM chunks WHERE annotation_id = ?", (annotation_id,)).fetchone()[0]
    finally:
        lib.close()

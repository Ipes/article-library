"""History with undo, and the trash: every change can be taken back, and deleted articles come back whole."""

import sqlite3
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from articledb import accounts, config, db, ingest, journal, libraries, projects, server, trash
from test_core import _add, make_other_pdf, make_pdf

RECT = [[0, 72, 100, 300, 112]]


@pytest.fixture
def app(data_dir, fake_ai, monkeypatch):
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    monkeypatch.setattr(config, "PROJECTS_USERS", {"*"})
    accounts.init()
    conn = accounts.connect()
    for name in ("toon", "anna"):
        user = accounts.create_user(conn, name)
        accounts.accept_invite(conn, accounts.create_invite(conn, user["id"]), f"{name}'s password")
    conn.close()
    with TestClient(server.app) as client:
        client.post("/login", data={"username": "toon", "password": "toon's password"})
        yield client


@pytest.fixture
def articles(app, tmp_path):
    conn = db.connect(libraries.library_dir("toon"))
    ids = [_add(conn, make_pdf(tmp_path / "a.pdf")), _add(conn, make_other_pdf(tmp_path / "b.pdf"))]
    conn.close()
    return ids


def lib():
    return db.connect(libraries.library_dir("toon"))


def latest(app, **params):
    return app.get("/api/history", params=params).json()[0]


def undo(app, step, force=False, **params):
    return app.post(f"/api/history/{step['id']}/undo", params=params, json={"force": force})


def test_changes_are_recorded_and_undone(app, articles):
    a, _b = articles
    app.patch(f"/api/articles/{a}", json={"title": "A better title", "tags": ["bread"]})
    step = latest(app)
    assert step["actor"] == "toon" and step["via"] == "web"
    assert step["changes"] == ["Changed title, tags of “A better title”"]
    assert undo(app, step).status_code == 200
    art = app.get(f"/api/articles/{a}").json()
    assert art["title"] == "Sourdough Fermentation Dynamics" and art["tags"] == []
    assert app.get("/api/history").json()[1]["undone_by"] == latest(app)["id"]
    assert undo(app, step).status_code == 409  # once is enough

    # An undo is a step of its own, so it can be undone too (redo).
    assert undo(app, latest(app)).status_code == 200
    assert app.get(f"/api/articles/{a}").json()["title"] == "A better title"


def test_notes_and_highlights_come_back_searchable(app, articles):
    a, _ = articles
    app.patch(f"/api/articles/{a}", json={"notes": "First thoughts about crumb"})
    ann = app.post(f"/api/articles/{a}/annotations", json={"rects": RECT, "quote": "q", "note": "keep this"}).json()
    app.patch(f"/api/articles/{a}", json={"notes": "Rewritten completely"})
    app.patch(f"/api/annotations/{ann['id']}", json={"note": "changed my mind", "color": "pink"})
    assert latest(app)["changes"] == ["Changed an annotation on “Sourdough Fermentation Dynamics”: “q”"]
    undo(app, latest(app))
    restored = app.get(f"/api/articles/{a}").json()["annotations"][0]
    assert (restored["note"], restored["color"]) == ("keep this", "green")

    notes_step = app.get("/api/history").json()[2]  # the rewrite of the notes
    assert notes_step["changes"] == ["Edited the notes on “Sourdough Fermentation Dynamics”"]
    undo(app, notes_step)
    assert app.get(f"/api/articles/{a}").json()["notes"] == "First thoughts about crumb"
    conn = lib()
    assert [r[0] for r in conn.execute("SELECT text FROM chunks WHERE kind = 'note'")] == ["First thoughts about crumb"]

    app.delete(f"/api/annotations/{ann['id']}")
    undo(app, latest(app))
    back = app.get(f"/api/articles/{a}").json()["annotations"]
    assert [(x["id"], x["note"]) for x in back] == [(ann["id"], "keep this")]  # same number, so links still work
    assert conn.execute("SELECT COUNT(*) FROM chunks WHERE annotation_id = ?", (ann["id"],)).fetchone()[0] == 1
    conn.close()


def test_later_changes_are_not_overwritten_without_asking(app, articles):
    a, _ = articles
    app.patch(f"/api/articles/{a}", json={"title": "Second"})
    first = latest(app)
    app.patch(f"/api/articles/{a}", json={"title": "Third"})
    r = undo(app, first)
    assert r.status_code == 409 and "changed again since" in r.json()["detail"]
    assert app.get(f"/api/articles/{a}").json()["title"] == "Third"
    assert undo(app, first, force=True).json()["forced"] is True
    assert app.get(f"/api/articles/{a}").json()["title"] == "Sourdough Fermentation Dynamics"


def test_folders_and_filing_come_back(app, articles):
    a, b = articles
    thesis = app.post("/api/folders", json={"name": "Thesis"}).json()["id"]
    ch1 = app.post("/api/folders", json={"name": "Chapter 1", "parent_id": thesis}).json()["id"]
    app.post("/api/articles/move", json={"ids": [a, b], "action": "add", "folder_id": ch1})
    app.post("/api/articles/move", json={"ids": [a], "action": "add", "folder_id": thesis})
    assert latest(app)["changes"] == ["Filed “Sourdough Fermentation Dynamics” in “Thesis”"]

    # A big mistake: move everything out of every folder, then delete the folder tree.
    app.post("/api/articles/move", json={"ids": [a, b], "action": "move", "folder_id": None})
    assert latest(app)["changes"] == ["Took “Sourdough Fermentation Dynamics” out of “Thesis”",
                                      "Took 2 articles out of “Chapter 1”"]
    unfile = latest(app)
    app.delete(f"/api/folders/{thesis}")
    assert latest(app)["changes"][-1] == "Deleted the folder “Thesis”"
    undo(app, latest(app))
    undo(app, unfile)
    tree = {f["id"]: f for f in app.get("/api/folders").json()}
    assert tree[thesis]["name"] == "Thesis" and tree[ch1]["parent_id"] == thesis
    filed = {x["id"]: sorted(x["folder_ids"]) for x in app.get("/api/articles").json()}
    assert filed == {a: sorted([thesis, ch1]), b: [ch1]}


def test_deleted_articles_wait_in_the_trash(app, articles):
    a, b = articles
    folder = app.post("/api/folders", json={"name": "Keep"}).json()["id"]
    app.post("/api/articles/move", json={"ids": [a], "action": "add", "folder_id": folder})
    ann = app.post(f"/api/articles/{a}/annotations", json={"rects": RECT, "quote": "q", "note": "important"}).json()
    app.patch(f"/api/articles/{a}", json={"notes": "My notes"})
    conn = lib()
    passages = conn.execute("SELECT COUNT(*) FROM chunks WHERE article_id = ? AND kind = 'text'", (a,)).fetchone()[0]
    conn.close()

    assert app.delete(f"/api/articles/{a}").json() == {"deleted": a, "trash": True}
    assert [x["id"] for x in app.get("/api/articles").json()] == [b]
    assert all(r["article"]["id"] != a for r in app.get("/api/search", params={"q": "sourdough"}).json()["results"])
    assert latest(app)["changes"] == ["Moved “Sourdough Fermentation Dynamics” to the trash"]
    items = app.get("/api/trash").json()["items"]
    assert [(x["original_id"], x["title"], x["trashed_by"]) for x in items] == [
        (a, "Sourdough Fermentation Dynamics", "toon")]

    # Restoring brings it back whole: same number, highlights, notes, folders, and its search data.
    r = app.post(f"/api/trash/{items[0]['id']}/restore").json()
    assert r["id"] == a and r["with_history"]
    art = app.get(f"/api/articles/{a}").json()
    assert art["notes"] == "My notes" and [x["id"] for x in art["annotations"]] == [ann["id"]]
    assert next(x for x in app.get("/api/articles").json() if x["id"] == a)["folder_ids"] == [folder]
    conn = lib()
    assert conn.execute("SELECT COUNT(*) FROM chunks c JOIN chunks_vec v ON v.chunk_id = c.id "
                        "WHERE c.article_id = ? AND c.kind = 'text'", (a,)).fetchone()[0] == passages
    conn.close()
    assert app.get("/api/trash").json()["items"] == []
    assert app.get(f"/api/articles/{a}/pdf").status_code == 200


def test_deleting_from_an_older_library(app, articles):
    """Libraries made before folders became labels still have articles.folder_id; the trash doesn't."""
    a, _ = articles
    conn = lib()
    conn.execute("ALTER TABLE articles ADD COLUMN folder_id INTEGER REFERENCES folders(id)")
    conn.commit()
    conn.close()
    assert app.delete(f"/api/articles/{a}").json() == {"deleted": a, "trash": True}
    items = app.get("/api/trash").json()["items"]
    assert app.post(f"/api/trash/{items[0]['id']}/restore").json()["id"] == a


def test_undoing_a_deletion_or_an_addition(app, articles, tmp_path):
    a, b = articles
    app.delete(f"/api/articles/{b}")
    undo(app, latest(app))
    assert {x["id"] for x in app.get("/api/articles").json()} == {a, b}

    # Undoing an upload moves the new article to the trash (where it can be restored from in turn).
    pdf = make_pdf(tmp_path / "new.pdf", extra=" A third article about rye.")
    new = app.post("/api/articles", files=[("files", ("new.pdf", pdf.read_bytes(), "application/pdf"))]).json()[0]["id"]
    step = latest(app)
    assert step["changes"] == ["Added “new”"]
    undo(app, step)
    assert new not in {x["id"] for x in app.get("/api/articles").json()}
    assert [x["original_id"] for x in app.get("/api/trash").json()["items"]] == [new]


def test_the_trash_empties_itself_after_30_days(app, articles):
    a, b = articles
    app.delete(f"/api/articles/{a}")
    app.delete(f"/api/articles/{b}")
    library = libraries.library_dir("toon")
    t = db.connect(trash.trash_dir(library))
    old = (datetime.now(UTC) - timedelta(days=31)).isoformat(timespec="seconds")
    t.execute("UPDATE articles SET trashed_at = ? WHERE original_id = ?", (old, a))
    t.commit()
    sha = t.execute("SELECT sha256 FROM articles WHERE original_id = ?", (a,)).fetchone()[0]
    t.close()
    assert trash.purge(library) == 1
    assert [x["original_id"] for x in app.get("/api/trash").json()["items"]] == [b]
    assert not (trash.trash_dir(library) / "pdfs" / f"{sha}.pdf").exists()
    # Undoing the deletion of an article that is gone for good says so, and restores nothing else of it.
    first_delete = app.get("/api/history").json()[1]
    r = undo(app, first_delete).json()
    assert r["missing"] == ["“Sourdough Fermentation Dynamics” is no longer in the trash"]

    assert app.post("/api/trash/empty").json() == {"removed": 1}
    conn = lib()
    conn.execute("UPDATE history_steps SET at = ?", (old,))
    conn.commit()
    assert journal.prune(conn) >= 3 and conn.execute("SELECT COUNT(*) FROM history_changes").fetchone()[0] == 0
    conn.close()


def test_history_in_a_project_says_who(app, articles):
    a, b = articles
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    app.post(f"/api/projects/{pid}/members", json={"username": "anna"})
    r = app.post("/api/copy", json={"to_project": pid, "ids": [a, b]}).json()
    assert r["copied"] == 2
    p = {"project": pid}
    copy_step = latest(app, **p)
    assert copy_step["changes"] == ["Added “Sourdough Fermentation Dynamics”",
                                    "Added “Coral Reef Recovery After Marine Heatwaves”"]
    app.post("/login", data={"username": "anna", "password": "anna's password"})
    arts = app.get("/api/articles", params=p).json()
    app.post(f"/api/articles/{arts[0]['id']}/annotations", params=p, json={"rects": RECT, "note": "anna's"})
    step = latest(app, **p)
    assert step["actor"] == "anna" and step["changes"] == [f"Added an annotation by anna on “{arts[0]['title']}”"]
    # Members can undo, but not into others' work: Anna may not undo Toon's copy (that would remove
    # articles he added) nor Toon undo Anna's highlight. Toon, an owner, may undo his copy.
    r = undo(app, copy_step, **p)
    assert r.status_code == 409 and "someone else added" in r.json()["detail"]
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    r = undo(app, step, **p)
    assert r.status_code == 409 and "anna's highlight" in r.json()["detail"]
    assert undo(app, copy_step, **p).status_code == 200  # the copies move to the project's trash
    assert app.get("/api/articles", params=p).json() == []
    assert len(app.get("/api/trash", params=p).json()["items"]) == 2
    # Removing from a project's trash for good can't be undone: only an owner, or whoever deleted it.
    items = app.get("/api/trash", params=p).json()["items"]
    t = trash.trash_dir(projects.library_dir(pid)) / "library.db"
    conn = sqlite3.connect(t)
    conn.execute("UPDATE articles SET trashed_by = 'anna' WHERE id = ?", (items[1]["id"],))
    conn.commit()
    conn.close()
    app.post("/login", data={"username": "anna", "password": "anna's password"})
    assert app.delete(f"/api/trash/{items[0]['id']}", params=p).status_code == 403
    assert app.post("/api/trash/empty", params=p).status_code == 403
    page = app.get("/trash", params=p).text
    assert page.count("Delete for good") == 1 and "Empty the trash" not in page and "Only an owner" in page
    assert app.post(f"/trash/{items[0]['id']}/delete", params=p).status_code == 403
    assert app.post("/trash/empty", params=p).status_code == 403
    assert app.delete(f"/api/trash/{items[1]['id']}", params=p).json() == {"removed": items[1]["id"]}  # her own
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    assert "Empty the trash" in app.get("/trash", params=p).text
    assert app.post(f"/api/trash/{items[0]['id']}/restore", params=p).status_code == 200
    # The project's trash is backed up with it.
    copies = libraries.snapshot(config.DATA_DIR.parent / "backup")
    assert any(f"projects/{pid}/trash/library.db" in str(c) for c in copies)
    # Other people's libraries stay out of reach.
    assert app.get("/api/history", params={"project": 999}).status_code == 404
    assert projects.library_dir(pid).exists()


def test_the_history_and_trash_pages(app, articles):
    a, b = articles
    app.patch(f"/api/articles/{a}", json={"title": "Renamed <b>"})
    page = app.get("/history").text
    assert "Changed title of “Renamed &lt;b&gt;”" in page and "<b>toon</b>" in page  # names are text, not markup
    step = latest(app)
    r = app.post(f"/history/{step['id']}/undo", follow_redirects=False)
    assert r.status_code == 303 and "Undone" in app.get(r.headers["location"]).text
    assert app.get(f"/api/articles/{a}").json()["title"] == "Sourdough Fermentation Dynamics"

    # A conflict is explained, with a button to undo anyway.
    app.patch(f"/api/articles/{a}", json={"title": "Second"})
    first = latest(app)
    app.patch(f"/api/articles/{a}", json={"title": "Third"})
    page = app.post(f"/history/{first['id']}/undo")
    assert page.status_code == 409 and "changed again since" in page.text and "Undo anyway" in page.text
    app.post(f"/history/{first['id']}/undo", data={"force": "1"})
    assert app.get(f"/api/articles/{a}").json()["title"] == "Sourdough Fermentation Dynamics"

    app.delete(f"/api/articles/{b}")
    page = app.get("/trash").text
    assert "Coral Reef Recovery" in page
    assert "for good in 30 days" in page  # just deleted: the full 30 days
    trash_id = app.get("/api/trash").json()["items"][0]["id"]
    r = app.post(f"/trash/{trash_id}/restore", follow_redirects=False)
    assert "Restored" in app.get(r.headers["location"]).text
    assert latest(app)["changes"] == ["Brought “Coral Reef Recovery After Marine Heatwaves” back from the trash"]
    app.delete(f"/api/articles/{b}")
    trash_id = app.get("/api/trash").json()["items"][0]["id"]
    app.post(f"/trash/{trash_id}/delete")
    assert "The trash is empty" in app.get("/trash").text

    # Only for members: a project you aren't in looks like one that doesn't exist.
    app.post("/login", data={"username": "anna", "password": "anna's password"})
    pid = app.post("/api/projects", json={"name": "Anna's"}).json()["id"]
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    assert app.get("/history", params={"project": pid}).status_code == 404
    assert app.get("/trash", params={"project": pid}).status_code == 404
    assert app.post("/trash/empty", params={"project": pid}).status_code == 404

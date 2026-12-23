# ruff: noqa: F811  (the `app` fixture comes from test_connector and is used by name)
"""The Claude connector in shared projects, and Claude's safety nets: history, undo and the trash."""

import pytest
from test_connector import (
    BASE,
    app,  # noqa: F401  (the fixture: toon and anna, one article each)
    call,
    connect,
    plain,
)

from articledb import accounts, config


def user_id(name):
    conn = accounts.connect()
    try:
        return accounts.user_by_name(conn, name)["id"]
    finally:
        conn.close()


@pytest.fixture
def team(app, monkeypatch):
    monkeypatch.setattr(config, "PROJECTS_USERS", {"*"})
    toon, anna = connect(app, "toon")["access_token"], connect(app, "anna")["access_token"]
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    pid = app.post("/api/projects", json={"name": "Bread science"}).json()["id"]
    app.post(f"/api/projects/{pid}/members", json={"username": "anna"})
    return app, toon, anna, pid


def change_id(answer):
    return answer.split('undo_change("')[1].split('")')[0]


def test_claude_works_in_projects(team):
    app, toon, anna, pid = team
    assert f"project “Bread science” (number {pid}): 0 articles, 2 members, the user is an owner" in \
        call(app, toon, "list_libraries")
    copied = call(app, toon, "copy_articles", to_library="bread", article_ids=[1], include_notes=True)
    assert plain(copied).startswith("Copied 1 article into the project “Bread science”.")

    found = call(app, anna, "search_library", query="sourdough acidity", library="Bread science")
    assert found.startswith(f"Library: the shared project “Bread science” (number {pid}).")
    assert f"{BASE}/article/1?" in found and f"project={pid}" in found  # links open the project
    assert "Sourdough" not in call(app, anna, "search_library", query="sourdough acidity")  # anna's own library

    # Anna asks Claude to highlight; Toon's Claude sees whose it is, but may not change or remove it.
    added = call(app, anna, "add_annotation", article_id=1, quote="Starter cultures differ between bakeries",
                 note="Anna: check this", library=pid)
    assert added.startswith("Library: the shared project") and "Added annotation 1" in added
    shown = call(app, toon, "get_annotations", article_id=1, library=str(pid))
    assert "Annotation 1 [added by Claude for anna]" in shown
    for tool, more in (("update_annotation", {"note": "Toon: no"}), ("delete_annotation", {})):
        refused = call(app, toon, tool, annotation_id=1, library=pid, **more)
        assert "Nothing was changed: annotation 1 is anna's." in refused and "Recorded" not in refused
    changed = call(app, anna, "update_annotation", annotation_id=1, note="Anna: agreed", color="pink", library=pid)
    assert "Updated annotation 1 (added by Claude for anna)" in changed
    history = call(app, toon, "show_history", library=pid, limit=5)
    assert "Claude for anna:\n    Changed an annotation by Claude for anna on “Sourdough Fermentation Dynamics”" in history
    # Nor can Toon (or his Claude) undo Anna's change: that would change her highlight too.
    assert "would change other members' own work" in call(app, toon, "undo_change", change_id=change_id(changed),
                                                          force=True, library=pid)
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    r = app.post(f"/api/history/{change_id(changed)}/undo", params={"project": pid}, json={"force": True})
    assert r.status_code == 409 and "anna's highlight on article 1" in r.json()["detail"]
    assert "\nUndone:\n  Changed an annotation" in call(app, anna, "undo_change", change_id=change_id(changed),
                                                          library=pid)
    assert "Note: Anna: check this" in call(app, toon, "get_annotations", article_id=1, library=pid)

    # Notes: each member has a box, and Claude writes only in the user's own.
    call(app, toon, "write_notes", article_id=1, text="Toon's view.", library=pid)
    wrote = call(app, anna, "write_notes", article_id=1, text="Anna's view.", library=pid)
    assert "Wrote the user's own notes on article 1" in wrote
    seen = call(app, anna, "get_article", article_id=1, library=pid)
    assert "User's own notes on this article:\nAnna's view." in seen
    assert "Notes by toon (another member) on this article:\nToon's view." in seen
    assert "would change other members' own work" in call(app, toon, "undo_change", change_id=change_id(wrote),
                                                          library=pid)
    assert "Anna's view." in call(app, toon, "get_article", article_id=1, library=pid)

    # Articles: only an owner or whoever added one can remove it, also by undoing the copy.
    assert "Not deleted: in a shared project only an owner or the member who added" in \
        call(app, anna, "delete_articles", article_ids=[1], library=pid)
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    copy_step = next(s["id"] for s in app.get("/api/history", params={"project": pid}).json()
                     if s["label"] == "copy_articles")
    assert "would move articles to the trash that someone else added" in \
        call(app, anna, "undo_change", change_id=copy_step, library=pid)


def test_deleting_is_undoable(team):
    app, toon, _anna, _pid = team
    gone = call(app, toon, "delete_articles", article_ids=[1, 7])
    assert plain(gone) == "Moved 1 article to the trash:\n[1] Sourdough Fermentation Dynamics\nNo article with ID 7."
    assert call(app, toon, "list_articles") == "No matching articles."
    listed = call(app, toon, "list_trash")
    assert "trash number 1: " in listed and "deleted " in listed and "by toon" in listed
    assert plain(call(app, toon, "restore_articles", trash_numbers=[1])) == \
        "- [1] Sourdough Fermentation Dynamics: restored"
    assert "Sourdough" in call(app, toon, "search_library", query="sourdough acidity")

    # Undo works on Claude's own changes too, and says when it can't.
    gone = call(app, toon, "delete_articles", article_ids=[1])
    assert plain(call(app, toon, "undo_change", change_id=change_id(gone))).startswith(
        "Undone:\n  Moved “Sourdough Fermentation Dynamics” to the trash")
    assert plain(call(app, toon, "undo_change", change_id=change_id(gone))) == \
        "Nothing was changed: That step was undone already."
    assert "Sourdough" in call(app, toon, "list_articles")

    # The user sees what Claude did in the library's history, and can undo it there.
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    steps = app.get("/api/history").json()
    assert [(s["via"], s["label"]) for s in steps[:2]] == [("claude", "undo_change"), ("claude", "delete_articles")]


def test_no_way_into_other_libraries(team, monkeypatch):
    app, toon, anna, bread = team
    app.post("/login", data={"username": "anna", "password": "anna's password"})
    annas = app.post("/api/projects", json={"name": "Anna's secret"}).json()["id"]
    for library in ("Anna's secret", str(annas), f"#{annas}"):
        answer = call(app, toon, "search_library", query="coral", library=library)
        assert "isn't one of the user's libraries" in answer and "Coral" not in answer
    assert "Anna's secret" not in call(app, toon, "list_libraries")
    assert "is ambiguous" not in call(app, toon, "list_articles", library="Bread")  # a unique part of a name is fine
    assert call(app, toon, "copy_articles", to_library=str(annas), article_ids=[1]).startswith("Nothing was copied")

    # Another user's own library can't be named either.
    for library in ("anna", "Anna", "../anna", "users/anna"):
        answer = call(app, toon, "list_articles", library=library)
        assert "isn't one of the user's libraries" in answer and "Coral" not in answer

    # A member who leaves (or is removed) loses access at once, in Claude and in the web app.
    assert "isn't one of the user's libraries" not in call(app, anna, "list_articles", library=bread)
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    assert app.delete(f"/api/projects/{bread}/members/{user_id('anna')}").status_code == 200
    assert "isn't one of the user's libraries" in call(app, anna, "list_articles", library=bread)
    assert "isn't one of the user's libraries" in call(app, anna, "list_trash", library=bread)
    app.post("/login", data={"username": "anna", "password": "anna's password"})
    for url in ("/api/articles", "/api/history", "/api/trash", "/history", "/trash", "/api/articles/1/pdf"):
        assert app.get(url, params={"project": bread}).status_code == 404, url
    # And a deleted project is gone for its former members too.
    app.post("/login", data={"username": "toon", "password": "toon's password"})
    assert app.delete(f"/api/projects/{bread}").json() == {"deleted": bread}
    assert "isn't one of the user's libraries" in call(app, toon, "list_articles", library=bread)

    monkeypatch.setattr(config, "PROJECTS_USERS", set())  # projects switched off for everyone
    assert "(no shared projects)" in call(app, toon, "list_libraries")
    assert "isn't one of the user's libraries" in call(app, toon, "list_articles", library="Bread science")

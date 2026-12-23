"""Shared project libraries: who can open them, what each role may do, and how they are kept."""

import pytest
from fastapi.testclient import TestClient

from articledb import accounts, config, copying, db, ingest, libraries, projects, search, server
from test_core import _add, make_other_pdf, make_pdf


@pytest.fixture
def app(data_dir, fake_ai, monkeypatch):
    """toon and anna try projects out; bob has an account but not the feature."""
    monkeypatch.setattr(server, "worker", ingest.IngestWorker())
    monkeypatch.setattr(config, "PROJECTS_USERS", {"toon", "anna"})
    accounts.init()
    conn = accounts.connect()
    for name in ("toon", "anna", "bob"):
        user = accounts.create_user(conn, name, is_admin=name == "toon")
        accounts.accept_invite(conn, accounts.create_invite(conn, user["id"]), f"{name}'s password")
    conn.close()
    with TestClient(server.app) as client:
        yield client


def sign_in(client, name):
    r = client.post("/login", data={"username": name, "password": f"{name}'s password"}, follow_redirects=False)
    assert r.status_code == 303


def upload(client, path, project=None):
    params = {"project": project} if project else {}
    r = client.post("/api/articles", params=params,
                    files=[("files", (path.name, path.read_bytes(), "application/pdf"))])
    return r.json()[0]["id"]


def user_id(name):
    conn = accounts.connect()
    try:
        return accounts.user_by_name(conn, name)["id"]
    finally:
        conn.close()


def test_only_members_can_open_a_project(app, tmp_path):
    sign_in(app, "toon")
    project = app.post("/api/projects", json={"name": "  Ageing   study "}).json()
    assert project["name"] == "Ageing study" and project["role"] == "owner"
    pid = project["id"]
    in_project = upload(app, make_pdf(tmp_path / "shared.pdf"), project=pid)
    mine = upload(app, make_other_pdf(tmp_path / "mine.pdf"))
    assert in_project == mine == 1  # two libraries, each with its own numbering

    # The project and toon's own library don't see each other's articles.
    titles = lambda r: [a["filename"] for a in r.json()]
    assert titles(app.get("/api/articles", params={"project": pid})) == ["shared.pdf"]
    assert titles(app.get("/api/articles")) == ["mine.pdf"]
    assert app.get("/api/articles/1", params={"project": pid}).json()["added_by"] == "toon"

    # anna isn't a member yet: the project looks the same as one that doesn't exist.
    sign_in(app, "anna")
    assert app.get("/api/projects").json() == []
    for path in ("/api/articles", "/api/articles/1", "/api/articles/1/pdf", "/api/folders", "/api/status"):
        assert app.get(path, params={"project": pid}).status_code == 404, path
        assert app.get(path, params={"project": 999}).status_code == 404, path
    assert app.get(f"/api/projects/{pid}").status_code == 404
    assert app.delete("/api/articles/1", params={"project": pid}).status_code == 404

    sign_in(app, "toon")
    assert app.post(f"/api/projects/{pid}/members", json={"username": "Anna"}).json()["role"] == "member"
    assert app.post(f"/api/projects/{pid}/members", json={"username": "anna"}).status_code == 400  # already in
    assert app.post(f"/api/projects/{pid}/members", json={"username": "nobody"}).status_code == 400

    sign_in(app, "anna")
    assert [(p["name"], p["role"], p["member_count"]) for p in app.get("/api/projects").json()] == [
        ("Ageing study", "member", 2)]
    assert titles(app.get("/api/articles", params={"project": pid})) == ["shared.pdf"]
    assert app.get("/api/articles/1/pdf", params={"project": pid}).content == (tmp_path / "shared.pdf").read_bytes()
    assert titles(app.get("/api/articles")) == []  # anna's own library is still her own
    detail = app.get(f"/api/projects/{pid}").json()
    assert [(m["username"], m["role"]) for m in detail["members"]] == [("toon", "owner"), ("anna", "member")]


def test_what_owners_and_members_may_do(app, tmp_path):
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    app.post(f"/api/projects/{pid}/members", json={"username": "anna"})
    toons = upload(app, make_pdf(tmp_path / "toon.pdf"), project=pid)

    sign_in(app, "anna")
    annas = upload(app, make_other_pdf(tmp_path / "anna.pdf"), project=pid)
    folder = app.post("/api/folders", params={"project": pid}, json={"name": "Methods"})
    assert folder.status_code == 200  # members organise the project too
    # Members remove what they added, not what others added.
    assert app.delete(f"/api/articles/{toons}", params={"project": pid}).status_code == 403
    assert app.delete(f"/api/articles/{annas}", params={"project": pid}).json() == {"deleted": annas, "trash": True}
    # Only owners manage the project.
    assert app.patch(f"/api/projects/{pid}", json={"name": "Mine now"}).status_code == 403
    assert app.post(f"/api/projects/{pid}/members", json={"username": "bob"}).status_code == 403
    assert app.delete(f"/api/projects/{pid}/members/{user_id('toon')}").status_code == 403
    assert app.delete(f"/api/projects/{pid}").status_code == 403

    sign_in(app, "toon")
    assert app.patch(f"/api/projects/{pid}", json={"name": "Coral reefs"}).json()["name"] == "Coral reefs"
    assert app.patch(f"/api/projects/{pid}", json={"name": " "}).status_code == 400
    annas = upload(app, tmp_path / "anna.pdf", project=pid)
    conn = db.connect(projects.library_dir(pid))
    conn.execute("UPDATE articles SET added_by = 'anna' WHERE id = ?", (annas,))
    conn.commit()
    conn.close()
    assert app.delete(f"/api/articles/{annas}", params={"project": pid}).status_code == 200  # owners may


def test_a_project_always_keeps_an_owner(app):
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    toon, anna = user_id("toon"), user_id("anna")
    app.post(f"/api/projects/{pid}/members", json={"username": "anna"})
    assert app.delete(f"/api/projects/{pid}/members/{toon}").status_code == 400  # the only owner can't leave
    assert app.patch(f"/api/projects/{pid}/members/{toon}", json={"role": "member"}).status_code == 400
    roles = app.patch(f"/api/projects/{pid}/members/{anna}", json={"role": "owner"}).json()
    assert {m["username"]: m["role"] for m in roles} == {"toon": "owner", "anna": "owner"}
    assert app.delete(f"/api/projects/{pid}/members/{toon}").json() == {"removed": toon}  # toon leaves
    assert app.get("/api/articles", params={"project": pid}).status_code == 404

    sign_in(app, "anna")
    assert app.delete(f"/api/projects/{pid}/members/{anna}").status_code == 400
    assert app.post(f"/api/projects/{pid}/members", json={"username": "toon"}).status_code == 200
    assert app.delete(f"/api/projects/{pid}/members/{toon}").json() == {"removed": toon}  # owners remove members


def test_projects_are_only_for_accounts_trying_them_out(app, monkeypatch):
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    r = app.post(f"/api/projects/{pid}/members", json={"username": "bob"})
    assert r.status_code == 400 and "tried out" in r.json()["detail"]

    sign_in(app, "bob")
    assert app.get("/api/projects").status_code == 404
    assert app.post("/api/projects", json={"name": "Mine"}).status_code == 404

    # Someone added before the trial was narrowed can't get in either.
    conn = accounts.connect()
    conn.execute("INSERT INTO project_members(project_id, user_id, role) VALUES (?, ?, 'member')",
                 (pid, user_id("bob")))
    conn.commit()
    conn.close()
    assert app.get("/api/articles", params={"project": pid}).status_code == 404
    monkeypatch.setattr(config, "PROJECTS_USERS", {"*"})
    assert app.get("/api/articles", params={"project": pid}).status_code == 200


def test_deleting_a_project_and_keeping_them(app, tmp_path):
    sign_in(app, "toon")
    first = app.post("/api/projects", json={"name": "First"}).json()["id"]
    second = app.post("/api/projects", json={"name": "Second"}).json()["id"]
    upload(app, make_pdf(tmp_path / "paper.pdf"), project=second)
    assert libraries.all_libraries() == [libraries.library_dir("anna"), libraries.library_dir("bob"),
                                         libraries.library_dir("toon"),
                                         projects.library_dir(first), projects.library_dir(second)]

    # Backups take every project's database too.
    copies = libraries.snapshot(tmp_path / "backup")
    assert f"projects/{second}/library.db" in {p.relative_to(tmp_path / "backup").as_posix() for p in copies}

    # The admin page shows how big a project is, not what is in it, nor its name.
    page = app.get("/admin").text
    assert "Shared projects" in page and f"Project {second}" in page
    assert "Second" not in page and "paper.pdf" not in page

    assert app.delete(f"/api/projects/{second}").json() == {"deleted": second}
    assert not projects.library_dir(second).exists()
    assert app.get("/api/articles", params={"project": second}).status_code == 404
    assert app.post("/api/projects", json={"name": "Third"}).json()["id"] == second + 1  # numbers aren't reused


def test_personal_libraries_need_no_project(app, tmp_path):
    """Nothing changes for libraries without ?project=: removing works as before, whoever added it."""
    sign_in(app, "bob")
    article = upload(app, make_pdf(tmp_path / "paper.pdf"))
    assert app.get(f"/api/articles/{article}").json()["added_by"] is None
    assert app.delete(f"/api/articles/{article}").json() == {"deleted": article, "trash": True}


def _project_with_article(app, tmp_path):
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    app.post(f"/api/projects/{pid}/members", json={"username": "anna"})
    return pid, upload(app, make_pdf(tmp_path / "paper.pdf"), project=pid)


def test_everyone_sees_all_highlights_and_changes_only_their_own(app, tmp_path):
    pid, article = _project_with_article(app, tmp_path)
    p = {"project": pid}
    highlight = lambda note: app.post(f"/api/articles/{article}/annotations", params=p, json={
        "rects": [[0, 72, 100, 300, 112]], "quote": "sourdough", "note": note}).json()
    toons = highlight("toon's thought")
    assert toons["member"] == "toon" and toons["author"] is None

    sign_in(app, "anna")
    annas = highlight("anna's thought")
    seen = app.get(f"/api/articles/{article}", params=p).json()["annotations"]
    assert [(a["member"], a["note"]) for a in seen] == [("toon", "toon's thought"), ("anna", "anna's thought")]
    assert app.patch(f"/api/annotations/{toons['id']}", params=p, json={"note": "mine now"}).status_code == 403
    assert app.delete(f"/api/annotations/{toons['id']}", params=p).status_code == 403
    assert app.patch(f"/api/annotations/{annas['id']}", params=p, json={"note": "better"}).json()["note"] == "better"
    assert app.delete(f"/api/annotations/{annas['id']}", params=p).json() == {"deleted": annas["id"]}

    # Owners can't change other people's highlights either: they are someone's own words.
    sign_in(app, "toon")
    highlight_id = toons["id"]
    assert app.patch(f"/api/annotations/{highlight_id}", params=p, json={"color": "pink"}).json()["color"] == "pink"
    sign_in(app, "anna")
    highlight("anna again")
    sign_in(app, "toon")
    annas = [a for a in app.get(f"/api/articles/{article}", params=p).json()["annotations"] if a["member"] == "anna"]
    assert app.delete(f"/api/annotations/{annas[0]['id']}", params=p).status_code == 403


def test_everyone_has_their_own_notes(app, tmp_path):
    pid, article = _project_with_article(app, tmp_path)
    p = {"project": pid}
    assert app.patch(f"/api/articles/{article}", params=p, json={"notes": "Toon: check the methods."}).json()[
        "notes"] == "Toon: check the methods."
    sign_in(app, "anna")
    art = app.get(f"/api/articles/{article}", params=p).json()
    assert art["notes"] == "" and [(n["member"], n["notes"]) for n in art["member_notes"]] == [
        ("toon", "Toon: check the methods.")]
    app.patch(f"/api/articles/{article}", params=p, json={"notes": "Anna: the sample is small.", "tags": ["reefs"]})
    art = app.get(f"/api/articles/{article}", params=p).json()
    assert art["notes"] == "Anna: the sample is small." and art["tags"] == ["reefs"]
    assert [n["member"] for n in art["member_notes"]] == ["toon"]
    assert app.get("/api/articles", params=p).json()[0]["has_notes"]

    # Both are searchable, each under its writer's name, and stay so when the article is indexed again.
    conn = db.connect(projects.library_dir(pid))
    notes = lambda: [(r["section"], r["label"], r["text"]) for r in conn.execute(
        "SELECT section, label, text FROM chunks WHERE kind = 'note' ORDER BY seq")]
    expected = [("Notes by anna", "anna", "Anna: the sample is small."),
                ("Notes by toon", "toon", "Toon: check the methods.")]
    assert notes() == expected
    ingest.ingest_article(conn, article, refresh_metadata=False)
    assert notes() == expected

    # Emptying your notes box removes your notes, not anyone else's.
    app.patch(f"/api/articles/{article}", params=p, json={"notes": "  "})
    assert notes() == expected[1:]
    assert conn.execute("SELECT notes FROM articles WHERE id = ?", (article,)).fetchone()[0] == ""
    conn.close()


def test_highlights_and_notes_in_your_own_library_are_unchanged(app, tmp_path):
    sign_in(app, "bob")
    article = upload(app, make_pdf(tmp_path / "paper.pdf"))
    ann = app.post(f"/api/articles/{article}/annotations", json={"rects": [[0, 72, 100, 300, 112]], "note": "x"}).json()
    assert ann["member"] is None
    assert app.patch(f"/api/articles/{article}", json={"notes": "My own notes"}).json()["notes"] == "My own notes"
    art = app.get(f"/api/articles/{article}").json()
    assert art["notes"] == "My own notes" and "member_notes" not in art
    conn = db.connect(libraries.library_dir("bob"))
    assert [(r[0], r[1]) for r in conn.execute("SELECT section, label FROM chunks WHERE kind = 'note'")] == [
        ("My notes", None)]
    conn.close()
    assert app.delete(f"/api/annotations/{ann['id']}").json() == {"deleted": ann["id"]}


# ---------- copying between libraries ----------

def _own_articles(name, tmp_path):
    """Two indexed articles in `name`'s own library (as if uploaded earlier)."""
    lib = libraries.library_dir(name)
    db.init_db(lib)
    conn = db.connect(lib)
    ids = [_add(conn, make_pdf(tmp_path / f"{name}-a.pdf")), _add(conn, make_other_pdf(tmp_path / f"{name}-b.pdf"))]
    conn.close()
    return ids


def test_copying_folders_into_a_project(app, tmp_path):
    import os

    a, b = _own_articles("toon", tmp_path)
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    reefs = app.post("/api/folders", json={"name": "Reefs"}).json()["id"]
    methods = app.post("/api/folders", json={"name": "Methods", "parent_id": reefs}).json()["id"]
    app.post("/api/folders", json={"name": "Private"})
    app.post("/api/articles/move", json={"ids": [a], "action": "add", "folder_id": reefs})
    app.post("/api/articles/move", json={"ids": [a, b], "action": "add", "folder_id": methods})
    app.post(f"/api/articles/{a}/annotations", json={"rects": [[0, 72, 100, 300, 112]], "quote": "q", "note": "mine"})
    app.patch(f"/api/articles/{a}", json={"notes": "Private thoughts", "tags": ["fermentation"]})

    # Copying Reefs takes Methods along; a, in both, is copied once and filed in both.
    r = app.post("/api/copy", json={"to_project": pid, "folder_ids": [reefs, methods]}).json()
    assert r == {"copied": 2, "already": 0, "skipped": [], "folders": 2}
    p = {"project": pid}
    copies = {x["filename"]: x for x in app.get("/api/articles", params=p).json()}
    tree = {f["name"]: f for f in app.get("/api/folders", params=p).json()}
    assert set(tree) == {"Reefs", "Methods"} and tree["Methods"]["parent_id"] == tree["Reefs"]["id"]
    assert sorted(copies["toon-a.pdf"]["folder_ids"]) == sorted([tree["Reefs"]["id"], tree["Methods"]["id"]])
    assert copies["toon-b.pdf"]["folder_ids"] == [tree["Methods"]["id"]]
    a2 = copies["toon-a.pdf"]["id"]
    art = app.get(f"/api/articles/{a2}", params=p).json()
    # Without asking, your highlights and notes stay behind; the article's details come along.
    assert art["annotations"] == [] and art["notes"] == "" and art["tags"] == ["fermentation"]
    assert art["added_by"] == "toon" and art["status"] == "ready" and art["sections"]

    # The text and its search vectors were copied, not indexed again, and the PDF is the same file.
    mine, shared = db.connect(libraries.library_dir("toon")), db.connect(projects.library_dir(pid))
    count = lambda c, aid: c.execute(
        "SELECT COUNT(*), COUNT(v.chunk_id) FROM chunks c LEFT JOIN chunks_vec v ON v.chunk_id = c.id "
        "WHERE c.article_id = ? AND c.kind IN ('text', 'caption')", (aid,)).fetchone()[:]
    assert count(shared, a2) == count(mine, a) and count(shared, a2)[1] > 0
    sha = art["sha256"]
    assert os.stat(ingest.pdf_path(mine, sha)).st_ino == os.stat(ingest.pdf_path(shared, sha)).st_ino
    hits, _ = search.search_passages(shared, "sourdough fermentation acidity")
    assert hits and hits[0]["article_id"] == a2

    # Again, now with highlights and notes: nothing is copied twice.
    for _ in range(2):
        r = app.post("/api/copy", json={"to_project": pid, "ids": [a], "include_notes": True}).json()
        assert r["copied"] == 0 and r["already"] == 1
    art = app.get(f"/api/articles/{a2}", params=p).json()
    assert [(x["member"], x["note"]) for x in art["annotations"]] == [("toon", "mine")]
    assert art["notes"] == "Private thoughts"

    # Deleting the original leaves the copy (and its PDF) alone.
    app.delete(f"/api/articles/{a}")
    assert app.get(f"/api/articles/{a2}/pdf", params=p).status_code == 200
    mine.close()
    shared.close()


def test_copying_back_takes_only_your_own_highlights(app, tmp_path):
    pid, article = _project_with_article(app, tmp_path)
    p = {"project": pid}
    conn = db.connect(projects.library_dir(pid))
    ingest.ingest_article(conn, article)  # ready, whatever the worker is doing
    conn.close()
    app.post(f"/api/articles/{article}/annotations", params=p, json={"rects": [[0, 72, 100, 300, 112]], "note": "toon's"})
    app.patch(f"/api/articles/{article}", params=p, json={"notes": "toon's notes"})

    sign_in(app, "anna")
    app.post(f"/api/articles/{article}/annotations", params=p, json={"rects": [[0, 72, 130, 300, 142]], "note": "anna's"})
    r = app.post("/api/copy", params=p, json={"to_project": None, "ids": [article], "include_notes": True}).json()
    assert r["copied"] == 1
    mine = app.get("/api/articles").json()
    art = app.get(f"/api/articles/{mine[0]['id']}").json()
    assert [(x["member"], x["note"]) for x in art["annotations"]] == [(None, "anna's")]
    assert art["notes"] == "" and art["added_by"] is None


def test_what_can_not_be_copied(app, tmp_path):
    (a, _b) = _own_articles("toon", tmp_path)
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    assert app.post("/api/copy", json={"to_project": None, "ids": [a]}).status_code == 400  # into itself
    assert app.post("/api/copy", json={"to_project": pid}).status_code == 400  # nothing
    assert app.post("/api/copy", json={"to_project": pid, "ids": [999]}).status_code == 404
    assert app.post("/api/copy", json={"to_project": pid, "folder_ids": [999]}).status_code == 404
    conn = db.connect(libraries.library_dir("toon"))
    conn.execute("UPDATE articles SET status = 'processing' WHERE id = ?", (a,))
    conn.commit()
    conn.close()
    r = app.post("/api/copy", json={"to_project": pid, "ids": [a]}).json()
    assert r["copied"] == 0 and r["skipped"][0]["reason"] == "it is still being processed"

    # Only into projects you are in (anna's project, which toon isn't a member of).
    sign_in(app, "anna")
    annas = app.post("/api/projects", json={"name": "Anna's"}).json()["id"]
    sign_in(app, "toon")
    assert app.post("/api/copy", json={"to_project": annas, "ids": [_b]}).status_code == 404


# ---------- the project pages ----------

def test_the_project_pages(app):
    sign_in(app, "toon")
    assert "You are not in any projects yet" in app.get("/projects").text
    r = app.post("/projects", data={"name": "Reefs'); alert(1); ('"}, follow_redirects=False)
    assert r.status_code == 303
    page_url = r.headers["location"].split("?")[0]
    pid = int(page_url.rsplit("/", 1)[1])
    page = app.get(r.headers["location"]).text
    assert "Project created" in page and f'href="/?project={pid}"' in page
    assert "alert(1); (&#x27;" in page and "alert(1); ('" not in page  # the name is text, never script

    page = app.post(f"{page_url}/members", data={"username": "anna"}).text
    assert "Added anna" in page and "<b>anna</b>" in page
    assert "There is no account named nobody" in app.post(f"{page_url}/members", data={"username": "nobody"}).text
    anna = user_id("anna")
    assert "Make member" in app.post(f"{page_url}/members/{anna}/role", data={"role": "owner"}).text
    app.post(f"{page_url}/members/{anna}/role", data={"role": "member"})
    assert "Renamed" in app.post(f"{page_url}/rename", data={"name": "Coral reefs"}).text
    assert "Coral reefs" in app.get("/projects").text

    # anna, a member, sees the project but not the owners' forms; she can leave.
    sign_in(app, "anna")
    page = app.get(page_url).text
    assert "Coral reefs" in page and "Add someone" not in page and "Delete project" not in page
    assert app.post(f"{page_url}/rename", data={"name": "Mine"}).status_code == 400
    r = app.post(f"{page_url}/members/{anna}/remove", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/projects"
    assert app.get(page_url).status_code == 404

    sign_in(app, "toon")
    assert "A project needs an owner" in app.post(f"{page_url}/members/{user_id('toon')}/remove").text
    assert app.post(f"{page_url}/delete", follow_redirects=False).status_code == 303
    assert app.get(page_url).status_code == 404

    sign_in(app, "bob")  # not trying projects out
    assert app.get("/projects").status_code == 404
    assert "Shared projects" not in app.get("/account").text


def test_copies_into_one_library_take_turns(app, tmp_path):
    """A double-click, or two people copying the same articles at once: no error, nothing stored twice."""
    import concurrent.futures as cf

    ids = _own_articles("toon", tmp_path)
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    src = libraries.library_dir("toon")
    run = lambda: copying.copy(copying.Side(db.connect(src), None),
                               copying.Side(db.connect(projects.library_dir(pid)), "toon"), ids, [], True)
    with cf.ThreadPoolExecutor(4) as pool:
        results = [f.result() for f in [pool.submit(run) for _ in range(4)]]
    assert sum(r.copied for r in results) == 2 and sum(r.already for r in results) == 6
    conn = db.connect(projects.library_dir(pid))
    assert conn.execute("SELECT COUNT(*), COUNT(DISTINCT sha256) FROM articles").fetchone()[:] == (2, 2)
    conn.close()


def test_copied_highlights_and_notes_get_their_vectors_afterwards(app, tmp_path):
    a, _b = _own_articles("toon", tmp_path)
    sign_in(app, "toon")
    pid = app.post("/api/projects", json={"name": "Reefs"}).json()["id"]
    app.post(f"/api/articles/{a}/annotations", json={"rects": [[0, 72, 100, 300, 112]], "quote": "q",
                                                     "note": "crumb structure"})
    app.patch(f"/api/articles/{a}", json={"notes": "Toon thinks the oven matters"})
    app.post("/api/copy", json={"to_project": pid, "ids": [a], "include_notes": True})
    conn = db.connect(projects.library_dir(pid))
    missing = lambda: conn.execute(
        "SELECT COUNT(*) FROM chunks c LEFT JOIN chunks_vec v ON v.chunk_id = c.id "
        "WHERE v.chunk_id IS NULL AND c.kind IN ('annotation', 'note')").fetchone()[0]
    # Searchable by keyword at once; the vectors come from the worker's next maintenance pass.
    assert app.get("/api/search", params={"project": pid, "q": '"crumb structure"'}).json()["results"]
    ingest.embed_missing(conn)
    assert missing() == 0
    conn.close()


def test_notes_are_not_overwritten_unseen(app, tmp_path):
    """A browser tab says what the notes were when it got them; if they changed since (another tab,
    or Claude), its save is refused with the newer text, in a project and in one's own library."""
    pid, article = _project_with_article(app, tmp_path)
    for p in ({"project": pid}, {}):
        a = article if p else upload(app, make_other_pdf(tmp_path / "own.pdf"))
        url = f"/api/articles/{a}"
        assert app.patch(url, params=p, json={"notes": "v1", "notes_base": ""}).json()["notes"] == "v1"
        assert app.patch(url, params=p, json={"notes": "v2 by Claude"}).status_code == 200  # no base: as Claude
        r = app.patch(url, params=p, json={"notes": "v1 and more", "notes_base": "v1"})
        assert r.status_code == 409 and r.json()["detail"]["notes"] == "v2 by Claude"
        assert app.patch(url, params=p, json={"notes": "both", "notes_base": "v2 by Claude"}).json()["notes"] == "both"
        assert app.patch(url, params=p, json={"notes": "both", "notes_base": "v1"}).status_code == 200  # same text: fine

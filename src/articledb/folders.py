"""Folders: a nested tree to file articles in. An article can be in any number of folders (none:
"unfiled"), like a label; the library list can still show every article regardless of its folders."""

import sqlite3

from . import db


def all_folders(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT id, parent_id, name FROM folders ORDER BY name COLLATE NOCASE").fetchall()
    return [dict(r) for r in rows]


def paths(conn: sqlite3.Connection) -> dict[int, str]:
    """Folder id -> 'Parent › Child' for every folder."""
    folders = {f["id"]: f for f in all_folders(conn)}

    def path(fid: int) -> str:
        names, seen = [], set()
        while fid in folders and fid not in seen:
            seen.add(fid)
            names.append(folders[fid]["name"])
            fid = folders[fid]["parent_id"]
        return " › ".join(reversed(names))

    return {fid: path(fid) for fid in folders}


def subtree(conn: sqlite3.Connection, folder_id: int) -> set[int]:
    """The folder and all folders below it."""
    rows = conn.execute(
        """WITH RECURSIVE t(id) AS (SELECT ? UNION SELECT f.id FROM folders f JOIN t ON f.parent_id = t.id)
           SELECT id FROM t""", (folder_id,),
    ).fetchall()
    return {r[0] for r in rows}


def get(conn: sqlite3.Connection, folder_id: int) -> dict:
    row = conn.execute("SELECT id, parent_id, name FROM folders WHERE id = ?", (folder_id,)).fetchone()
    if row is None:
        raise KeyError(folder_id)
    return dict(row)


def _clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise ValueError("A folder needs a name")
    if len(name) > 200:
        raise ValueError("That folder name is too long")
    return name


def _check_unique(conn: sqlite3.Connection, parent_id: int | None, name: str, exclude: int | None = None) -> None:
    clash = conn.execute(
        "SELECT 1 FROM folders WHERE parent_id IS ? AND name = ? COLLATE NOCASE AND id IS NOT ?",
        (parent_id, name, exclude),
    ).fetchone()
    if clash:
        raise ValueError(f"There is already a folder named “{name}” here")


def _insert(conn: sqlite3.Connection, name: str, parent_id: int | None) -> int:
    return conn.execute(
        "INSERT INTO folders(parent_id, name, created_at) VALUES (?, ?, ?)", (parent_id, name, db.now())
    ).lastrowid


def create(conn: sqlite3.Connection, name: str, parent_id: int | None = None) -> dict:
    name = _clean_name(name)
    if parent_id is not None:
        get(conn, parent_id)
    _check_unique(conn, parent_id, name)
    folder_id = _insert(conn, name, parent_id)
    conn.commit()
    return get(conn, folder_id)


def update(conn: sqlite3.Connection, folder_id: int, fields: dict) -> dict:
    """Rename (`name`) and/or move (`parent_id`, None for the top level) a folder."""
    folder = get(conn, folder_id)
    name = _clean_name(fields["name"]) if "name" in fields else folder["name"]
    parent_id = fields["parent_id"] if "parent_id" in fields else folder["parent_id"]
    if parent_id is not None:
        get(conn, parent_id)
        if parent_id in subtree(conn, folder_id):
            raise ValueError("A folder can't be moved into itself or one of its subfolders")
    _check_unique(conn, parent_id, name, exclude=folder_id)
    conn.execute("UPDATE folders SET name = ?, parent_id = ? WHERE id = ?", (name, parent_id, folder_id))
    conn.commit()
    return get(conn, folder_id)


def delete(conn: sqlite3.Connection, folder_id: int) -> None:
    """Delete a folder; its articles and subfolders move up to its parent (at the top level, the
    articles just leave it and keep their other folders). No article is deleted. A subfolder whose
    name is already taken there keeps it with a number added."""
    folder = get(conn, folder_id)
    parent = folder["parent_id"]
    if parent is not None:
        conn.execute(
            "INSERT OR IGNORE INTO article_folders(article_id, folder_id) SELECT article_id, ? FROM article_folders WHERE folder_id = ?",
            (parent, folder_id),
        )
    for child in conn.execute("SELECT id, name FROM folders WHERE parent_id = ?", (folder_id,)).fetchall():
        name, n = child["name"], 1
        while conn.execute(
            "SELECT 1 FROM folders WHERE parent_id IS ? AND name = ? COLLATE NOCASE AND id != ?", (parent, name, folder_id)
        ).fetchone():
            n += 1
            name = f"{child['name']} ({n})"
        conn.execute("UPDATE folders SET parent_id = ?, name = ? WHERE id = ?", (parent, name, child["id"]))
    conn.execute("DELETE FROM folders WHERE id = ?", (folder_id,))
    conn.commit()


def folders_of(conn: sqlite3.Connection, article_ids) -> dict[int, list[int]]:
    """Article id -> the ids of the folders it is in (sorted; [] if unfiled), for existing articles."""
    ids = sorted(set(article_ids))
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    out = {r[0]: [] for r in conn.execute(f"SELECT id FROM articles WHERE id IN ({marks})", ids)}
    for article_id, folder_id in conn.execute(
        f"SELECT article_id, folder_id FROM article_folders WHERE article_id IN ({marks}) ORDER BY folder_id", ids
    ):
        out[article_id].append(folder_id)
    return out


def _unlink(conn: sqlite3.Connection, article_ids: list[int], folder_ids: set[int] | None) -> None:
    """Take articles out of these folders (None: out of every folder)."""
    if not article_ids:
        return
    marks = ",".join("?" * len(article_ids))
    if folder_ids is None:
        conn.execute(f"DELETE FROM article_folders WHERE article_id IN ({marks})", article_ids)
    elif folder_ids:
        fmarks = ",".join("?" * len(folder_ids))
        conn.execute(
            f"DELETE FROM article_folders WHERE article_id IN ({marks}) AND folder_id IN ({fmarks})",
            (*article_ids, *folder_ids),
        )


def _link(conn: sqlite3.Connection, article_ids: list[int], folder_id: int) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO article_folders(article_id, folder_id) VALUES (?, ?)",
        [(a, folder_id) for a in article_ids],
    )


def file_articles(
    conn: sqlite3.Connection, article_ids: list[int], action: str, folder_id: int | None = None,
    from_folders: set[int] | None = None,
) -> dict[int, list[int]]:
    """Change which folders articles are in. Returns article id -> its folder ids afterwards, for
    the articles that exist.

    - "add": also put them in `folder_id`; they stay in their other folders.
    - "move": take them out of `from_folders` (None: out of every folder) and into `folder_id`.
      A `folder_id` of None takes them out of every folder ("unfiled").
    - "remove": take them out of `from_folders`.
    """
    if action not in ("add", "move", "remove"):
        raise ValueError(f"Unknown action {action!r}")
    if folder_id is not None:
        get(conn, folder_id)
    if action == "add" and folder_id is None:
        raise ValueError("Adding needs a folder")
    ids = list(folders_of(conn, article_ids))  # only articles that exist
    if action == "move" and folder_id is None:
        from_folders = None
    if action in ("move", "remove"):
        _unlink(conn, ids, from_folders)
    if action in ("move", "add") and folder_id is not None:
        _link(conn, ids, folder_id)
    conn.commit()
    return folders_of(conn, ids)


def split_path(path: str) -> list[str]:
    """'Thesis › Chapter 2' (or 'Thesis > Chapter 2') -> ['Thesis', 'Chapter 2']."""
    return [_clean_name(part) for part in (path or "").replace(">", "›").split("›")]


def _child(conn: sqlite3.Connection, parent_id: int | None, name: str) -> int | None:
    row = conn.execute(
        "SELECT id FROM folders WHERE parent_id IS ? AND name = ? COLLATE NOCASE", (parent_id, name)
    ).fetchone()
    return row[0] if row else None


def find(conn: sqlite3.Connection, path: str) -> int | None:
    """The folder at this path from the top level (names compared case-insensitively), or None."""
    folder_id = None
    for name in split_path(path):
        folder_id = _child(conn, folder_id, name)
        if folder_id is None:
            return None
    return folder_id


def organize(conn: sqlite3.Connection, moves: list[tuple[str | None, list[int]]], mode: str = "move") -> dict:
    """File articles into folders by path, creating the folders that don't exist yet.

    mode "move": every listed article ends up in exactly the folders it is listed for (it can be
    listed for several); a path of None (or '') takes it out of every folder. "add": the listed
    articles also go into those folders and stay in their other ones. All or nothing: a bad path,
    an unknown article, or an article listed both as unfiled and for a folder raises ValueError
    and changes nothing.

    Returns {"created": [paths], "moved": [(path, [ids])], "before": {id: [folder ids]},
    "after": {id: [folder ids]}}."""
    if mode not in ("move", "add"):
        raise ValueError(f"Unknown mode “{mode}”: use move or add")
    plan, unfile, filed = [], set(), set()
    for path, ids in moves:
        names = split_path(path) if (path or "").strip() else []
        ids = list(dict.fromkeys(ids))
        if not names:
            if mode == "add":
                raise ValueError("Adding needs a folder path for every entry")
            unfile.update(ids)
        else:
            filed.update(ids)
        plan.append((names, ids))
    both = unfile & filed
    if both:
        raise ValueError(f"Article {min(both)} is listed both for a folder and for no folder")
    seen = unfile | filed
    before = folders_of(conn, seen)
    missing = sorted(seen - before.keys())
    if missing:
        raise ValueError("No article with ID " + ", ".join(map(str, missing)))
    created, moved = [], []
    try:
        if mode == "move":
            _unlink(conn, sorted(seen), None)
        for names, ids in plan:
            folder_id = None
            for depth, name in enumerate(names):
                child = _child(conn, folder_id, name)
                if child is None:
                    child = _insert(conn, name, folder_id)
                    created.append(" › ".join(names[: depth + 1]))
                folder_id = child
            if folder_id is not None:
                _link(conn, ids, folder_id)
            moved.append((" › ".join(names) or None, ids))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return {"created": list(dict.fromkeys(created)), "moved": moved, "before": before, "after": folders_of(conn, seen)}


def delete_empty(conn: sqlite3.Connection, folder_id: int) -> int:
    """Delete a folder and its subfolders if no article is filed in any of them; returns how many
    folders went. Raises ValueError if the folder still holds articles."""
    get(conn, folder_id)
    ids = subtree(conn, folder_id)
    marks = ",".join("?" * len(ids))
    n = conn.execute(
        f"SELECT COUNT(DISTINCT article_id) FROM article_folders WHERE folder_id IN ({marks})", tuple(ids)
    ).fetchone()[0]
    if n:
        raise ValueError(f"That folder still holds {n} article{'s' if n != 1 else ''}; move them out first")
    conn.execute(f"DELETE FROM folders WHERE id IN ({marks})", tuple(ids))
    conn.commit()
    return len(ids)

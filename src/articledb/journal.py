"""History with undo: every change to a library, by a person in the web app or by Claude, recorded with
what was there before, so it can be undone.

How changes are caught: while a *step* is active (one web request, or one Claude tool call; see
`step()`), every connection opened to a library gets temporary SQLite triggers that copy each changed
row's old and new values into `history_changes`. Nothing has to remember to record anything, so a new
code path can't forget to. Work outside a step (indexing, the worker's maintenance) is not recorded:
it only derives search data from what is recorded.

Recorded: article details and notes (and that an article was added or deleted), highlights, members'
notes in projects, folders, and which folders articles are in. Not recorded: search data (passages,
vectors, sections, cached citations), which undo rebuilds.

Undo puts the old values back as a new step, so an undo can itself be undone. Deleted articles come
back from the library's trash (trash.py), with their search data.
"""

import contextvars
import json
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

KEEP_DAYS = 30  # history is kept as long as the trash and the backups

# table -> (key columns, recorded columns, columns whose change counts as an update)
TABLES = {
    "articles": (("id",), ("id", "sha256", "title", "authors", "year", "journal", "doi", "arxiv_id", "abstract",
                           "tags", "notes", "duplicate_ignore", "added_by", "source_type", "url"),
                 ("title", "authors", "year", "journal", "doi", "arxiv_id", "abstract", "tags", "notes",
                  "duplicate_ignore")),
    "annotations": (("id",), ("id", "article_id", "page", "rects", "quote", "note", "color", "author", "member",
                              "created_at", "updated_at"), ("rects", "quote", "note", "color", "author", "member")),
    "article_notes": (("article_id", "member"), ("article_id", "member", "notes", "updated_at"), ("notes",)),
    "folders": (("id",), ("id", "parent_id", "name", "created_at"), ("parent_id", "name")),
    "article_folders": (("article_id", "folder_id"), ("article_id", "folder_id"), ()),
}


@dataclass
class Step:
    """Who is changing things, and how. `actor` may be filled in after the step starts (the web app
    learns who is signed in only once the request is being handled)."""

    via: str  # web | claude | system
    actor: str | None = None
    label: str = ""  # what was asked: a web request or a Claude tool
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:16])


_current: contextvars.ContextVar[Step | None] = contextvars.ContextVar("journal_step", default=None)


def current() -> Step | None:
    return _current.get()


@contextmanager
def step(via: str, actor: str | None = None, label: str = ""):
    """Everything changed in libraries inside this block is one step in their history."""
    token = _current.set(Step(via, actor, label))
    try:
        yield _current.get()
    finally:
        _current.reset(token)


def _json(prefix: str, cols) -> str:
    return "json_object(" + ", ".join(f"'{c}', {prefix}.{c}" for c in cols) + ")"


def _triggers() -> list[str]:
    out = ["CREATE TEMP TABLE IF NOT EXISTS journal_ctx (step TEXT, at TEXT, actor TEXT, via TEXT, label TEXT)"]
    # Older SQLite (3.40 in the server image) refuses "main." on the table a trigger writes to; the
    # names are unambiguous without it (journal_ctx is the only temp table).
    new_step = """INSERT OR IGNORE INTO history_steps(id, at, actor, via, label)
                  SELECT step, at, actor, via, label FROM temp.journal_ctx"""
    for table, (keys, cols, watched) in TABLES.items():
        key_new, key_old = _json("NEW", keys), _json("OLD", keys)
        change = ("INSERT INTO history_changes(step, tbl, op, key, before, after) "
                  "SELECT step, '{t}', '{op}', {key}, {before}, {after} FROM temp.journal_ctx")
        out.append(f"""CREATE TEMP TRIGGER IF NOT EXISTS journal_{table}_ins AFTER INSERT ON main.{table}
            WHEN EXISTS (SELECT 1 FROM temp.journal_ctx) BEGIN {new_step};
            {change.format(t=table, op='insert', key=key_new, before='NULL', after=_json('NEW', cols))}; END""")
        out.append(f"""CREATE TEMP TRIGGER IF NOT EXISTS journal_{table}_del AFTER DELETE ON main.{table}
            WHEN EXISTS (SELECT 1 FROM temp.journal_ctx) BEGIN {new_step};
            {change.format(t=table, op='delete', key=key_old, before=_json('OLD', cols), after='NULL')}; END""")
        if watched:
            differs = " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in watched)
            out.append(f"""CREATE TEMP TRIGGER IF NOT EXISTS journal_{table}_upd
                AFTER UPDATE OF {', '.join(watched)} ON main.{table}
                WHEN EXISTS (SELECT 1 FROM temp.journal_ctx) AND ({differs}) BEGIN {new_step};
                {change.format(t=table, op='update', key=key_new, before=_json('OLD', cols),
                               after=_json('NEW', cols))}; END""")
    return out


TRIGGERS = _triggers()


def attach(conn: sqlite3.Connection) -> None:
    """Called for every new library connection: record its changes if a step is active."""
    s = _current.get()
    if s is None:
        return
    if conn.execute("SELECT 1 FROM main.sqlite_master WHERE name = 'history_changes'").fetchone() is None:
        return  # not set up yet (init_db creates the tables)
    for sql in TRIGGERS:
        conn.execute(sql)
    conn.execute("DELETE FROM temp.journal_ctx")
    conn.execute("INSERT INTO temp.journal_ctx VALUES (?, ?, ?, ?, ?)",
                 (s.id, _now(), s.actor, s.via, s.label))
    conn.commit()  # no transaction left open: it would pin this connection to an old view of the library


@contextmanager
def recording(conn: sqlite3.Connection, via: str, actor: str | None = None, label: str = ""):
    """Record the changes made through an already open connection as one step (for code that runs
    outside a request or a Claude call)."""
    with step(via, actor, label):
        attach(conn)
        try:
            yield
        finally:
            conn.execute("DELETE FROM temp.journal_ctx")
            conn.commit()


def refresh(conn: sqlite3.Connection) -> None:
    """Bring the connection's idea of the current step up to date (e.g. the actor became known)."""
    s = _current.get()
    if s is not None and _has_ctx(conn):
        conn.execute("UPDATE temp.journal_ctx SET actor = ?, label = ?", (s.actor, s.label))
        conn.commit()


def _has_ctx(conn) -> bool:
    return conn.execute("SELECT 1 FROM temp.sqlite_master WHERE name = 'journal_ctx'").fetchone() is not None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# ---------- reading the history ----------

def steps(conn: sqlite3.Connection, limit: int = 50, via: str | None = None, before: str | None = None) -> list[dict]:
    """The most recent steps, newest first, each with a description of what it changed."""
    sql = "SELECT * FROM history_steps WHERE 1=1"
    params: list = []
    if via:
        sql += " AND via = ?"
        params.append(via)
    if before:
        sql += " AND at < ?"
        params.append(before)
    rows = conn.execute(sql + " ORDER BY at DESC, rowid DESC LIMIT ?", (*params, limit)).fetchall()
    return [{**dict(r), "changes": describe(conn, r["id"])} for r in rows]


def get_step(conn: sqlite3.Connection, step_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM history_steps WHERE id = ?", (step_id,)).fetchone()
    return {**dict(row), "changes": describe(conn, step_id)} if row else None


def _changes(conn, step_id: str) -> list[dict]:
    return [{**dict(r), "key": json.loads(r["key"]), "before": json.loads(r["before"]) if r["before"] else None,
             "after": json.loads(r["after"]) if r["after"] else None}
            for r in conn.execute("SELECT * FROM history_changes WHERE step = ? ORDER BY id", (step_id,))]


def _title(conn, article_id, image: dict | None = None) -> str:
    if image and image.get("title"):
        return image["title"]
    row = conn.execute("SELECT title, filename FROM articles WHERE id = ?", (article_id,)).fetchone()
    if row:
        return row["title"] or row["filename"] or f"article {article_id}"
    return f"article {article_id}"


def _folder_name(conn, folder_id, images: dict) -> str:
    if folder_id in images:
        return images[folder_id]
    row = conn.execute("SELECT name FROM folders WHERE id = ?", (folder_id,)).fetchone()
    return row["name"] if row else f"folder {folder_id}"


def describe(conn: sqlite3.Connection, step_id: str, max_lines: int = 8) -> list[str]:
    """What a step changed, in a few readable lines."""
    changes = _changes(conn, step_id)
    folder_names = {c["key"]["id"]: (c["before"] or c["after"])["name"] for c in changes if c["tbl"] == "folders"}
    lines: list[str] = []
    filed: dict[tuple[str, int], set[int]] = {}
    trashed = [c for c in changes if c["tbl"] == "articles" and c["op"] == "delete"]
    gone = {c["key"]["id"] for c in trashed}
    # Articles a restore or an undo brought back from the trash: what hangs off them came back with them.
    label = (conn.execute("SELECT label FROM history_steps WHERE id = ?", (step_id,)).fetchone() or {"label": ""})
    bringing_back = any(w in (label["label"] or "") for w in ("restore", "undo"))
    if bringing_back:
        gone |= {c["key"]["id"] for c in changes if c["tbl"] == "articles" and c["op"] == "insert"}
    for c in changes:
        t, op, b, a = c["tbl"], c["op"], c["before"], c["after"]
        if t == "articles":
            title = f"“{_title(conn, c['key']['id'], a or b)}”"  # as it is called now
            if op == "insert":
                lines.append(f"Brought {title} back from the trash" if bringing_back else f"Added {title}")
            elif op == "delete":
                lines.append(f"Moved {title} to the trash")
            else:
                fields = [f for f in TABLES["articles"][2] if b.get(f) != a.get(f)]
                if fields == ["notes"]:
                    lines.append(f"Edited the notes on {title}")
                elif fields == ["duplicate_ignore"]:
                    lines.append(f"Marked {title} as not a duplicate")
                else:
                    lines.append(f"Changed {', '.join(f.replace('_', ' ') for f in fields)} of {title}")
        elif t == "annotations":
            img = b or a
            if img["article_id"] in gone:
                continue  # part of moving the article to the trash
            kind = "annotation" if (img.get("note") or "").strip() else "highlight"
            whose = f" by {img['member']}" if img.get("member") else ""
            whose = " by Claude" + (f" for {img['member']}" if img.get("member") else "") \
                if img.get("author") == "claude" else whose
            title = f"“{_title(conn, img['article_id'])}”"
            verb = {"insert": "Added", "delete": "Removed", "update": "Changed"}[op]
            quote = (img.get("quote") or "")[:60]
            lines.append(f"{verb} {'an' if kind == 'annotation' else 'a'} {kind}{whose} on {title}"
                         + (f": “{quote}”" if quote else ""))
        elif t == "article_notes":
            img = b or a
            if img["article_id"] in gone:
                continue
            lines.append(f"{'Removed' if op == 'delete' else 'Edited'} {img['member']}'s notes on "
                         f"“{_title(conn, img['article_id'])}”")
        elif t == "folders":
            if op == "insert":
                lines.append(f"Created the folder “{a['name']}”")
            elif op == "delete":
                lines.append(f"Deleted the folder “{b['name']}”")
            elif b["name"] != a["name"]:
                lines.append(f"Renamed the folder “{b['name']}” to “{a['name']}”")
            else:
                where = _folder_name(conn, a["parent_id"], folder_names) if a["parent_id"] else "the top level"
                lines.append(f"Moved the folder “{a['name']}” into “{where}”")
        elif t == "article_folders":
            img = b or a
            if img["article_id"] in gone:
                continue
            filed.setdefault((op, img["folder_id"]), set()).add(img["article_id"])
    for (op, folder_id), ids in sorted(filed.items(), key=lambda kv: (kv[0][0] != "insert", kv[0][1])):
        n = len(ids)
        what = f"{n} article{'s' if n != 1 else ''}" if n > 1 else f"“{_title(conn, next(iter(ids)))}”"
        name = _folder_name(conn, folder_id, folder_names)
        lines.append(f"Filed {what} in “{name}”" if op == "insert" else f"Took {what} out of “{name}”")
    if len(lines) > max_lines:
        lines = lines[: max_lines - 1] + [f"… and {len(lines) - max_lines + 1} more changes"]
    return lines


# ---------- undo ----------

class UndoError(Exception):
    """The step can't be undone (as asked)."""


def conflicts(conn: sqlite3.Connection, step_id: str) -> list[str]:
    """Changes of this step that were changed again afterwards (undoing would overwrite those)."""
    out = []
    for c in reversed(_changes(conn, step_id)):
        keys, _cols, watched = TABLES[c["tbl"]]
        where = " AND ".join(f"{k} = ?" for k in keys)
        row = conn.execute(f"SELECT * FROM {c['tbl']} WHERE {where}", tuple(c["key"][k] for k in keys)).fetchone()
        if c["op"] == "insert":
            continue  # undoing an addition removes it, whatever happened to it since (articles go to the trash)
        if c["op"] == "delete":
            if row is not None and c["tbl"] == "article_notes":
                out.append(f"{c['key']['member']}'s notes on article {c['key']['article_id']} were written again")
            continue
        if row is None:
            out.append(f"{c['tbl'][:-1].replace('_', ' ')} {c['key']} was deleted since")
        elif any(row[f] != c["after"].get(f) for f in watched):
            out.append(f"{c['tbl'][:-1].replace('_', ' ')} {c['key']} was changed again since")
    return out


def _about(c: dict, article_id: int) -> bool:
    image = c["before"] or c["after"]
    return c["key"].get("id") == article_id if c["tbl"] == "articles" else image.get("article_id") == article_id


def others_work(changes: list[dict], member: str) -> list[str]:
    """What undoing these changes would change or remove of other project members' own work: their
    highlights and their notes boxes. (Bringing deleted ones back is fine, and so is what goes to the
    trash with an article that the step added.)"""
    added = {c["key"]["id"] for c in changes if c["tbl"] == "articles" and c["op"] == "insert"}
    out = []
    for c in changes:
        if c["tbl"] not in ("annotations", "article_notes") or c["op"] == "delete":
            continue
        image = c["after"] or c["before"]
        whose = image.get("member")
        if whose != member and image.get("article_id") not in added:
            what = "highlight" if c["tbl"] == "annotations" else "notes"
            out.append(f"{whose or 'someone else'}'s {what} on article {image.get('article_id')}")
    return list(dict.fromkeys(out))


def undo(conn: sqlite3.Connection, step_id: str, force: bool = False, only_article: int | None = None,
         member: str | None = None, owner: bool = False) -> dict:
    """Undo a step: put back what it changed, newest change first. Run inside a step of its own, so
    the undo is recorded too. Refuses (UndoError) when the step was undone already, or when things it
    changed were changed again since, unless force=True. With only_article, only what the step did to
    that article is undone (restoring one article from the trash) and the step stays as it is.
    In a project, `member` is who undoes it: it is refused (even with force) when it would change or
    remove another member's highlights or notes, as only they may change those; and, unless they are
    an `owner` of the project, when it would move articles to the trash that someone else added.
    Returns {"undone", "step", "missing", "forced", "articles": {old article id: id now}}."""
    from . import citations, trash
    from .duplicates import recheck_after_edit
    from .ingest import index_annotation, index_notes

    if _current.get() is None:
        raise RuntimeError("undo() must run inside a journal step")
    s = conn.execute("SELECT * FROM history_steps WHERE id = ?", (step_id,)).fetchone()
    if s is None:
        raise UndoError("There is no such step in this library's history.")
    if s["undone_by"] and only_article is None:
        raise UndoError("That step was undone already.")
    changes = list(reversed(_changes(conn, step_id)))
    if only_article is not None:
        changes = [c for c in changes if _about(c, only_article)]
    if not changes:
        raise UndoError("That step changed nothing that can be undone.")
    if member is not None and (theirs := others_work(changes, member)):
        raise UndoError("It would change other members' own work, which only they can change: "
                        + "; ".join(theirs[:5]) + ("…" if len(theirs) > 5 else "") + ".")
    if member is not None and not owner:
        theirs = []
        for c in changes:
            if c["tbl"] == "articles" and c["op"] == "insert":
                row = conn.execute("SELECT title, added_by FROM articles WHERE id = ?", (c["key"]["id"],)).fetchone()
                if row is not None and row["added_by"] != member:
                    theirs.append(f"“{row['title']}” (added by {row['added_by'] or 'someone else'})")
        if theirs:
            raise UndoError("It would move articles to the trash that someone else added, which only they or an "
                            "owner of the project can do: " + "; ".join(theirs[:5]) + ("…" if len(theirs) > 5 else "") + ".")
    found = conflicts(conn, step_id) if only_article is None else []
    if found and not force:
        raise UndoError("Some of it was changed again since: " + "; ".join(found[:5])
                        + ("…" if len(found) > 5 else "") + ". Undo the later changes first, or undo anyway.")
    refresh(conn)
    undo_id = _current.get().id

    # 1. Deleted articles come back from the trash first, so what hangs off them can return too.
    remap: dict[int, int] = {}
    missing: list[str] = []
    for c in changes:
        if c["tbl"] == "articles" and c["op"] == "delete":
            new_id = trash.restore_original(conn, c["key"]["id"], c["before"]["sha256"])
            if new_id is None:
                missing.append(f"“{c['before']['title']}” is no longer in the trash")
            else:
                remap[c["key"]["id"]] = new_id
    gone = {c["key"]["id"] for c in changes if c["tbl"] == "articles" and c["op"] == "delete"}

    # 2. Rows put back as they were, in one transaction (foreign keys checked at the end).
    touched_ann, touched_notes, touched_meta = set(), set(), set()
    added_articles = []
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("PRAGMA defer_foreign_keys = ON")
        for c in changes:
            t, op, key = c["tbl"], c["op"], c["key"]
            keys, cols, watched = TABLES[t]
            if t == "articles":
                if op == "insert":
                    added_articles.append(key["id"])
                elif op == "update":
                    sets = [f for f in watched if f in c["before"]]
                    conn.execute(f"UPDATE articles SET {', '.join(f'{f} = ?' for f in sets)} WHERE id = ?",
                                 (*(c["before"][f] for f in sets), key["id"]))
                    touched_meta.add(key["id"])
                    if c["before"].get("notes") != c["after"].get("notes"):
                        touched_notes.add(key["id"])
                continue  # deletions: restored from the trash above
            image = dict(c["before"] or c["after"])
            if "article_id" in image:
                if image["article_id"] in gone and image["article_id"] not in remap:
                    continue  # its article is gone for good
                image["article_id"] = remap.get(image["article_id"], image["article_id"])
            where = " AND ".join(f"{k} = ?" for k in keys)
            key_values = tuple(image[k] if k == "article_id" else key[k] for k in keys)
            if op == "insert":
                conn.execute(f"DELETE FROM {t} WHERE {where}", key_values)
            elif op == "update":
                sets = [f for f in cols if f not in keys]
                conn.execute(f"UPDATE {t} SET {', '.join(f'{f} = ?' for f in sets)} WHERE {where}",
                             (*(c["before"][f] for f in sets), *key_values))
            else:  # delete: put the row back (a highlight keeps its number unless that was taken since)
                row = dict(c["before"])
                row.update({k: image[k] for k in image if k == "article_id"})
                if t in ("folders", "annotations") and conn.execute(
                        f"SELECT 1 FROM {t} WHERE id = ?", (row["id"],)).fetchone():
                    row.pop("id")
                conn.execute(f"INSERT OR IGNORE INTO {t}({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                             tuple(row.values()))
            if t == "annotations":
                touched_ann.add(key["id"])
            elif t == "article_notes":
                touched_notes.add(image["article_id"])
        conn.execute("INSERT OR IGNORE INTO history_steps(id, at, actor, via, label) VALUES (?, ?, ?, ?, ?)",
                     (undo_id, _now(), _current.get().actor, _current.get().via, _current.get().label))
        if only_article is None:
            conn.execute("UPDATE history_steps SET undone_by = ? WHERE id = ?", (undo_id, step_id))
            conn.execute("UPDATE history_steps SET undoes = ? WHERE id = ?", (step_id, undo_id))
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # 3. Articles this step added go to the trash.
    for article_id in added_articles:
        if conn.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone():
            trash.move(conn, article_id)

    # 4. Search data and derived details follow.
    for ann_id in touched_ann:
        index_annotation(conn, ann_id, embed_now=False)
    for article_id in touched_notes:
        if conn.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone():
            index_notes(conn, article_id, embed_now=False)
    for article_id in touched_meta:
        if conn.execute("SELECT 1 FROM articles WHERE id = ?", (article_id,)).fetchone():
            citations.forget(conn, article_id)
            recheck_after_edit(conn, article_id)
    articles = {c["key"]["id"]: remap.get(c["key"]["id"]) for c in changes if c["tbl"] == "articles"}
    return {"undone": step_id, "step": undo_id, "missing": missing, "forced": bool(found), "articles": articles}


def prune(conn: sqlite3.Connection, days: int = KEEP_DAYS) -> int:
    """Forget steps older than `days`."""
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    with conn:
        old = [r[0] for r in conn.execute("SELECT id FROM history_steps WHERE at < ?", (cutoff,))]
        for i in range(0, len(old), 500):
            part = old[i:i + 500]
            marks = ",".join("?" * len(part))
            conn.execute(f"DELETE FROM history_changes WHERE step IN ({marks})", part)
            conn.execute(f"DELETE FROM history_steps WHERE id IN ({marks})", part)
    return len(old)

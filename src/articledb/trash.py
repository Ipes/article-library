"""The trash: articles deleted from a library (by a person or by Claude) wait here for 30 days before they
are removed for good, so a deletion can be undone.

Each library has its own trash: a small library of its own in <library>/trash/, holding the deleted
articles with their PDF (hard-linked), text, sections and search vectors, so restoring one is as quick
as copying it. What hung off the article (highlights, members' notes, folders) is in the library's
history (journal.py), from where restoring puts it back.
"""

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import db, journal

KEEP_DAYS = 30
SKIP = {"id", "trashed_at", "trashed_by", "original_id"}


def trash_dir(library: Path) -> Path:
    return library / "trash"


@contextmanager
def _open(library: Path):
    path = trash_dir(library)
    if not (path / "library.db").exists():
        db.init_db(path)
    conn = db.connect(path, journal=False)
    try:
        yield conn
    finally:
        conn.close()


def _columns(src, dest) -> list[str]:
    """The article columns to carry from one database to the other: those both have. Libraries made
    before folders became labels still have a leftover articles.folder_id that a new trash lacks."""
    have = {r[1] for r in dest.execute("PRAGMA table_info(articles)")}
    return [r[1] for r in src.execute("PRAGMA table_info(articles)") if r[1] in have and r[1] not in SKIP]


def move(conn: db.Connection, article_id: int) -> None:
    """Move an article to the trash. Its deletion (and what hung off it) is recorded in the history."""
    from .copying import transfer
    from .ingest import delete_article

    art = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    if art is None:
        raise KeyError(article_id)
    s = journal.current()
    with _open(conn.library) as t:
        values = {c: art[c] for c in _columns(conn, t)}
        values.update(trashed_at=db.now(), trashed_by=(s.actor if s else None), original_id=article_id)
        for (older,) in t.execute("SELECT id FROM articles WHERE sha256 = ?", (art["sha256"],)).fetchall():
            delete_article(t, older)  # an older deletion of the same file
        transfer(conn, t, art, values)
    if s is None:  # not part of a step (e.g. the command line): still recorded, so it can be restored
        with journal.recording(conn, "system", label="delete"):
            delete_article(conn, article_id)
    else:
        delete_article(conn, article_id)


def restore_original(conn: db.Connection, original_id: int, sha256: str) -> int | None:
    """Bring a deleted article back from the trash: under its old number when that is free. Returns its
    number in the library, or None if it is not in the trash (any more). If the same file was added to
    the library again meanwhile, that article's number is returned and the trash copy dropped."""
    from .copying import transfer
    from .duplicates import check_duplicate
    from .ingest import delete_article

    with _open(conn.library) as t:
        art = t.execute("SELECT * FROM articles WHERE original_id = ? AND sha256 = ? ORDER BY trashed_at DESC",
                        (original_id, sha256)).fetchone()
        if art is None:
            return None
        again = conn.execute("SELECT id FROM articles WHERE sha256 = ?", (sha256,)).fetchone()
        if again:
            new_id = again["id"]
        else:
            values = {c: art[c] for c in _columns(t, conn)}
            free = conn.execute("SELECT 1 FROM articles WHERE id = ?", (original_id,)).fetchone() is None
            new_id = transfer(t, conn, art, values, new_id=original_id if free else None)
            check_duplicate(conn, new_id)
        delete_article(t, art["id"])  # the library has its own link to the PDF
    return new_id


def items(library: Path) -> list[dict]:
    """What is in the trash, most recently deleted first."""
    if not (trash_dir(library) / "library.db").exists():
        return []
    with _open(library) as t:
        rows = t.execute("""SELECT id, original_id, sha256, title, filename, authors, year, source_type, url,
                                   trashed_at, trashed_by FROM articles ORDER BY trashed_at DESC, id DESC""").fetchall()
    return [db.article_dict(r) for r in rows]


def purge(library: Path, days: int = KEEP_DAYS, trash_id: int | None = None) -> int:
    """Remove articles from the trash for good: those deleted more than `days` ago, or one (trash_id),
    or all (days=0). Returns how many."""
    from .ingest import delete_article

    if not (trash_dir(library) / "library.db").exists():
        return 0
    cutoff = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    with _open(library) as t:
        if trash_id is not None:
            ids = [r[0] for r in t.execute("SELECT id FROM articles WHERE id = ?", (trash_id,))]
        else:
            ids = [r[0] for r in t.execute("SELECT id FROM articles WHERE trashed_at <= ?", (cutoff,))]
        for article_id in ids:
            delete_article(t, article_id)
    return len(ids)


def restore(conn: db.Connection, trash_id: int) -> dict:
    """Restore one article from the trash with what hung off it (highlights, notes, folders): the part
    of the step that deleted it which concerns this article. Must run inside a journal step."""
    with _open(conn.library) as t:
        art = t.execute("SELECT original_id, sha256, title FROM articles WHERE id = ?", (trash_id,)).fetchone()
    if art is None:
        raise KeyError(trash_id)
    row = conn.execute(
        """SELECT step FROM history_changes WHERE tbl = 'articles' AND op = 'delete'
           AND json_extract(key, '$.id') = ? AND json_extract(before, '$.sha256') = ?
           ORDER BY id DESC LIMIT 1""", (art["original_id"], art["sha256"])).fetchone()
    if row is None:  # its deletion is no longer in the history: bring back the article alone
        new_id = restore_original(conn, art["original_id"], art["sha256"])
        return {"id": new_id, "title": art["title"], "with_history": False}
    result = journal.undo(conn, row["step"], force=True, only_article=art["original_id"])
    return {"id": result["articles"].get(art["original_id"]), "title": art["title"], "with_history": True}

"""Changes to an article's details and annotations, shared by the web app and the Claude connector."""

import json
import sqlite3

from . import citations, db
from .duplicates import recheck_after_edit
from .ingest import index_annotation, index_notes
from .metadata import DOI_RE, _clean_doi
from .pdfparse import spans_to_rects

INFO_FIELDS = ("title", "authors", "year", "journal", "doi", "arxiv_id", "abstract", "tags")


def _clean(field: str, value):
    """Tidy a new value for an article field; ValueError if it can't be used."""
    if value is None:
        return None
    if field in ("authors", "tags"):
        return [" ".join(str(v).split()) for v in value if str(v).strip()]
    if field == "year":
        year = int(value)
        if not 1000 <= year <= 2100:
            raise ValueError(f"{year} isn't a plausible publication year")
        return year
    if field == "doi":
        value = value.strip()
        if not value:
            return None
        m = DOI_RE.search(value)
        if not m:
            raise ValueError(f"“{value}” isn't a DOI (they look like 10.1234/abcd)")
        return _clean_doi(m.group(1))
    if field == "notes":
        return value
    if field == "abstract":
        return value.strip() or None
    return " ".join(str(value).split()) or None


def update_article(conn: sqlite3.Connection, article_id: int, fields: dict) -> dict:
    """Set article fields (INFO_FIELDS and notes). Returns the old values of the fields that changed.
    Keeps the search index, duplicate flags and cached citations in step."""
    row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    if row is None:
        raise KeyError(article_id)
    old = db.article_dict(row)
    new = {k: _clean(k, v) for k, v in fields.items()}
    changed = {k: v for k, v in new.items() if v != old[k]}
    if not changed:
        return {}
    values = {k: json.dumps(v) if k in ("authors", "tags") else v for k, v in changed.items()}
    values["updated_at"] = db.now()
    conn.execute(f"UPDATE articles SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?",
                 (*values.values(), article_id))
    conn.commit()
    if "notes" in changed:
        index_notes(conn, article_id)
    if changed.keys() & {"title", "doi", "authors", "year"}:
        recheck_after_edit(conn, article_id)
    if changed.keys() & {"title", "doi", "authors", "year", "journal"}:
        citations.forget(conn, article_id)
    return {k: old[k] for k in changed}


def add_annotation(conn: sqlite3.Connection, article_id: int, rects: list, quote: str = "", note: str = "",
                   color: str = "green", author: str | None = None, member: str | None = None) -> dict:
    """Store an annotation (rects: [[page, x0, y0, x1, y1], ...]) and index it for search.
    `author` is None for the user's own annotations and 'claude' for those Claude adds. In a project
    library, `member` is whose annotation it is: who made it, or who asked Claude to."""
    if not rects:
        raise ValueError("An annotation needs at least one rectangle")
    rects = [[int(r[0]), *[round(v, 1) for v in r[1:5]]] for r in rects]
    cur = conn.execute(
        """INSERT INTO annotations(article_id, page, rects, quote, note, color, author, member,
                                   created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (article_id, min(r[0] for r in rects), json.dumps(rects), quote.strip(), note.strip(), color, author,
         member, db.now(), db.now()),
    )
    conn.commit()
    index_annotation(conn, cur.lastrowid)
    row = conn.execute("SELECT * FROM annotations WHERE id = ?", (cur.lastrowid,)).fetchone()
    return {**dict(row), "rects": json.loads(row["rects"])}


def delete_annotation(conn: sqlite3.Connection, annotation_id: int) -> None:
    conn.execute("DELETE FROM annotations WHERE id = ?", (annotation_id,))
    conn.commit()
    index_annotation(conn, annotation_id)  # removes its chunk


def member_notes(conn: sqlite3.Connection, article_id: int) -> list[dict]:
    """In a project library: every member's notes on the article, by member name."""
    return [dict(r) for r in conn.execute(
        "SELECT member, notes, updated_at FROM article_notes WHERE article_id = ? ORDER BY member", (article_id,))]


def set_member_notes(conn: sqlite3.Connection, article_id: int, member: str, notes: str,
                     embed_now: bool = True) -> None:
    """In a project library: replace one member's notes on the article (empty notes remove them)."""
    notes = (notes or "").strip()
    old = conn.execute("SELECT notes FROM article_notes WHERE article_id = ? AND member = ?",
                       (article_id, member)).fetchone()
    if (old["notes"] if old else "") == notes:
        return
    with conn:
        if notes:
            conn.execute(
                """INSERT INTO article_notes(article_id, member, notes, updated_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(article_id, member) DO UPDATE SET notes = excluded.notes,
                                                               updated_at = excluded.updated_at""",
                (article_id, member, notes, db.now()))
        else:
            conn.execute("DELETE FROM article_notes WHERE article_id = ? AND member = ?", (article_id, member))
    index_notes(conn, article_id, embed_now)


_CHAR_MAP = str.maketrans({"‘": "'", "’": "'", "‚": "'", "“": '"', "”": '"', "„": '"', "–": "-", "—": "-",
                           "‐": "-", "‑": "-", "−": "-", "­": None, "ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff",
                           "ﬃ": "ffi", "ﬄ": "ffl"})


def _normalize(text: str) -> tuple[str, list[int]]:
    """Lower-case text with typographic quotes, dashes and ligatures made plain and runs of
    whitespace made one space, plus for each character the index it came from."""
    out, origin = [], []
    for i, ch in enumerate(text):
        plain = ch.lower().translate(_CHAR_MAP)
        if ch.isspace():
            plain = " "
            if out and out[-1] == " ":
                continue
        for c in plain:
            out.append(c)
            origin.append(i)
    return "".join(out), origin


def find_quote(conn: sqlite3.Connection, article_id: int, quote: str, passage_id: int | None = None):
    """Where `quote` is in the article's text: (chunk row, start, end) for the first passage that
    contains it (only `passage_id` if given), or None. Matching ignores case, whitespace and
    typographic quotes, dashes and ligatures."""
    wanted = _normalize(quote.strip())[0]
    if not wanted:
        return None
    sql = "SELECT * FROM chunks WHERE article_id = ? AND kind IN ('text', 'caption') AND positions IS NOT NULL"
    params: tuple = (article_id,)
    if passage_id is not None:
        sql += " AND id = ?"
        params += (passage_id,)
    for row in conn.execute(sql + " ORDER BY seq", params):
        text, origin = _normalize(row["text"])
        at = text.find(wanted)
        if at < 0:
            continue
        return row, origin[at], origin[at + len(wanted) - 1] + 1
    return None


def quote_rects(row, start: int, end: int) -> list[list]:
    return spans_to_rects(json.loads(row["positions"]), start, end)

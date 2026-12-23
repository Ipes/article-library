"""Copying articles (and folders of them) from one library to another: from your own library into a
project, from a project back into your own library, or between projects.

A copy is independent of the original. Its text, sections and search vectors are copied as they are,
so nothing has to be indexed again, and the PDF is hard-linked where possible (PDFs never change once
stored). Highlights and notes come along only when asked for, and only the copying user's own; their
search vectors are made afterwards by the indexing worker (embed_missing), so a copy never waits on Ollama.
Copies into the same library take turns, so a double-click or two people copying the same articles at
once can't store an article twice.
"""

import os
import shutil
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path

from . import db, folders, webpages
from .duplicates import check_duplicate
from .edits import set_member_notes
from .ingest import index_annotation, index_notes, pdf_path
from .storage import Room, StorageFull

# Article columns that travel with a copy. Not: notes and folders (handled separately), duplicate
# flags (worked out again in the target library), added_by (the one copying).
ARTICLE_COLUMNS = ("sha256", "filename", "title", "authors", "year", "journal", "doi", "arxiv_id", "abstract",
                   "tags", "page_count", "status", "minhash", "source_type", "web_id", "url", "canonical_url",
                   "published")
SECTION_COLUMNS = ("idx", "level", "title", "path", "page_start", "page_end", "kind")
CHUNK_COLUMNS = ("kind", "seq", "section", "page_start", "page_end", "label", "text", "positions")

_locks: dict[Path, threading.Lock] = {}
_locks_guard = threading.Lock()


def _lock_for(library: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(library.resolve(), threading.Lock())


@dataclass
class Side:
    """One end of a copy: a library connection, and whose highlights and notes count as the user's
    there (`member` is their name in a project library, None in their own)."""

    conn: db.Connection
    member: str | None

    @property
    def is_project(self) -> bool:
        return self.member is not None


@dataclass
class Result:
    copied: int = 0
    already: int = 0  # the target had it already; it was only filed (and given your notes)
    skipped: list[dict] = field(default_factory=list)  # [{id, title, reason}]
    folders: int = 0  # folders made in the target
    ids: dict[int, int] = field(default_factory=dict)  # source article id -> target article id

    def as_dict(self) -> dict:
        return {"copied": self.copied, "already": self.already, "skipped": self.skipped, "folders": self.folders}


def _link_file(src, dest) -> None:
    if dest.exists() or not src.exists():
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dest)
    except OSError:  # another file system, or links not allowed
        tmp = dest.with_suffix(".tmp")
        shutil.copyfile(src, tmp)
        tmp.replace(dest)


def _copy_article(src: Side, dest: Side, art: sqlite3.Row, include_notes: bool, result: Result) -> int | None:
    existing = dest.conn.execute("SELECT id FROM articles WHERE sha256 = ?", (art["sha256"],)).fetchone()
    new_id = None if existing else _copy_contents(src, dest, art)
    if new_id is None:  # there already, or added meanwhile by an upload of the same file
        new_id = dest.conn.execute("SELECT id FROM articles WHERE sha256 = ?", (art["sha256"],)).fetchone()["id"]
        result.already += 1
    else:
        result.copied += 1
    if include_notes:
        _copy_own_notes(src, dest, art["id"], new_id)
    return new_id


def _copy_contents(src: Side, dest: Side, art: sqlite3.Row) -> int | None:
    """Copy one article's row, sections, passages and their vectors in one transaction. None if the
    target got an article with the same file in the meantime."""
    values = {c: art[c] for c in ARTICLE_COLUMNS}
    values.update(added_at=db.now(), updated_at=db.now(), added_by=dest.member)
    new_id = transfer(src.conn, dest.conn, art, values, capture=False)  # a copy is shared: no raw page
    if new_id is not None:
        check_duplicate(dest.conn, new_id)
    return new_id


def transfer(s: db.Connection, d: db.Connection, art: sqlite3.Row, values: dict, new_id: int | None = None,
             capture: bool = True) -> int | None:
    """Put an article into library `d`: its files (the PDF hard-linked), a row with `values`, and its
    sections, passages and vectors as they are in `s`. With new_id, under that number. One transaction;
    None if `d` has an article with the same file (or number) already. Without `capture`, a saved web
    page comes without the page as captured (page.html), only its images and details."""
    _link_file(pdf_path(s, art["sha256"]), pdf_path(d, art["sha256"]))
    if art["web_id"]:
        web_src, web_dest = webpages.web_dir(s, art["web_id"]), webpages.web_dir(d, art["web_id"])
        if web_src.is_dir() and not web_dest.exists():
            keep_raw = capture or art["status"] != "ready"  # not yet saved: it is still needed
            shutil.copytree(web_src, web_dest, ignore=None if keep_raw else shutil.ignore_patterns("page.html"))
    if new_id is not None:
        values = {"id": new_id, **values}
    sections = s.execute(f"SELECT id, {', '.join(SECTION_COLUMNS)} FROM sections WHERE article_id = ? ORDER BY idx",
                         (art["id"],)).fetchall()
    rows = s.execute(
        f"""SELECT c.section_id, {', '.join('c.' + c for c in CHUNK_COLUMNS)}, v.embedding
            FROM chunks c LEFT JOIN chunks_vec v ON v.chunk_id = c.id
            WHERE c.article_id = ? AND c.kind IN ('text', 'caption') ORDER BY c.id""", (art["id"],)).fetchall()
    d.execute("BEGIN IMMEDIATE")  # the write lock first, so the chunk ids below stay ours
    try:
        try:
            new_id = d.execute(f"INSERT INTO articles({', '.join(values)}) VALUES ({', '.join('?' * len(values))})",
                               tuple(values.values())).lastrowid
        except sqlite3.IntegrityError:
            d.rollback()
            return None
        section_ids = {}
        for sec in sections:
            section_ids[sec["id"]] = d.execute(
                f"INSERT INTO sections(article_id, {', '.join(SECTION_COLUMNS)}) VALUES (?{', ?' * len(SECTION_COLUMNS)})",
                (new_id, *(sec[c] for c in SECTION_COLUMNS))).lastrowid
        first = (d.execute("SELECT MAX(id) FROM chunks").fetchone()[0] or 0) + 1
        d.executemany(
            f"""INSERT INTO chunks(id, article_id, section_id, {', '.join(CHUNK_COLUMNS)})
                VALUES (?, ?, ?{', ?' * len(CHUNK_COLUMNS)})""",
            [(first + i, new_id, section_ids.get(r["section_id"]), *(r[c] for c in CHUNK_COLUMNS))
             for i, r in enumerate(rows)])
        d.executemany("INSERT INTO chunks_vec(chunk_id, article_id, kind, embedding) VALUES (?, ?, ?, ?)",
                      [(first + i, new_id, r["kind"], r["embedding"]) for i, r in enumerate(rows)
                       if r["embedding"] is not None])
        d.commit()
    except BaseException:
        d.rollback()
        raise
    return new_id


def _copy_own_notes(src: Side, dest: Side, src_id: int, dest_id: int) -> None:
    """The user's own highlights and notes on the article, from one library to the other. Highlights the
    target already has (same passage, same note) aren't added twice; notes only fill an empty box."""
    s, d = src.conn, dest.conn
    whose = "member = ?" if src.is_project else "member IS NULL"
    params = (src_id, src.member) if src.is_project else (src_id,)
    for ann in s.execute(f"SELECT * FROM annotations WHERE article_id = ? AND {whose} ORDER BY id", params).fetchall():
        same = d.execute("SELECT 1 FROM annotations WHERE article_id = ? AND rects = ? AND note = ? AND member IS ?",
                         (dest_id, ann["rects"], ann["note"], dest.member)).fetchone()
        if same:
            continue
        with d:
            new = d.execute(
                """INSERT INTO annotations(article_id, page, rects, quote, note, color, author, member,
                                           created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (dest_id, ann["page"], ann["rects"], ann["quote"], ann["note"], ann["color"], ann["author"],
                 dest.member, ann["created_at"], ann["updated_at"])).lastrowid
        index_annotation(d, new, embed_now=False)

    if src.is_project:
        row = s.execute("SELECT notes FROM article_notes WHERE article_id = ? AND member = ?",
                        (src_id, src.member)).fetchone()
        notes = row["notes"] if row else ""
    else:
        notes = s.execute("SELECT notes FROM articles WHERE id = ?", (src_id,)).fetchone()["notes"] or ""
    if not notes.strip():
        return
    if dest.is_project:
        if not d.execute("SELECT 1 FROM article_notes WHERE article_id = ? AND member = ?",
                         (dest_id, dest.member)).fetchone():
            set_member_notes(d, dest_id, dest.member, notes, embed_now=False)
    elif not (d.execute("SELECT notes FROM articles WHERE id = ?", (dest_id,)).fetchone()["notes"] or "").strip():
        with d:
            d.execute("UPDATE articles SET notes = ? WHERE id = ?", (notes, dest_id))
        index_notes(d, dest_id, embed_now=False)


def _copy_folder_tree(src: Side, dest: Side, root: int, parent: int | None, result: Result) -> dict[int, int]:
    """Recreate a folder and its subfolders under `parent` in the target, reusing folders of the same
    name that are already there. Returns source folder id -> target folder id."""
    mapping = {}

    def walk(folder_id: int, into: int | None) -> None:
        f = folders.get(src.conn, folder_id)
        same = dest.conn.execute("SELECT id FROM folders WHERE parent_id IS ? AND name = ? COLLATE NOCASE",
                                 (into, f["name"])).fetchone()
        if same:
            target = same["id"]
        else:
            target = folders.create(dest.conn, f["name"], into)["id"]
            result.folders += 1
        mapping[folder_id] = target
        for child in src.conn.execute("SELECT id FROM folders WHERE parent_id = ? ORDER BY name COLLATE NOCASE",
                                      (folder_id,)).fetchall():
            walk(child["id"], target)

    walk(root, parent)
    return mapping


def copy(src: Side, dest: Side, article_ids: list[int], folder_ids: list[int], include_notes: bool = False,
         room: Room | None = None) -> Result:
    """Copy articles, and folders with everything in them (subfolders included), into another library.
    Articles that are in several of the copied folders are copied once and filed in each. Copies into
    the same library take turns. With `room`, articles there is no storage left for are skipped."""
    with _lock_for(dest.conn.library):
        return _copy(src, dest, article_ids, folder_ids, include_notes, room)


def _copy(src: Side, dest: Side, article_ids: list[int], folder_ids: list[int], include_notes: bool,
          room: Room | None) -> Result:
    result = Result()
    mapping: dict[int, int] = {}
    for folder_id in dict.fromkeys(folder_ids):
        folders.get(src.conn, folder_id)  # KeyError: no such folder
        if folder_id in mapping:
            continue  # inside a folder copied already
        mapping.update(_copy_folder_tree(src, dest, folder_id, None, result))

    wanted = list(dict.fromkeys(article_ids))
    if mapping:
        marks = ",".join("?" * len(mapping))
        wanted += [r[0] for r in src.conn.execute(
            f"SELECT DISTINCT article_id FROM article_folders WHERE folder_id IN ({marks}) ORDER BY article_id",
            tuple(mapping)) if r[0] not in wanted]

    for article_id in wanted:
        art = src.conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
        if art is None:
            raise KeyError(article_id)
        if art["status"] != "ready":
            reason = "it couldn't be processed" if art["status"] == "error" else "it is still being processed"
            result.skipped.append({"id": article_id, "title": art["title"] or art["filename"], "reason": reason})
            continue
        if room is not None:
            try:
                room.take_link(pdf_path(src.conn, art["sha256"]))
            except StorageFull as e:
                result.skipped.append({"id": article_id, "title": art["title"] or art["filename"], "reason": str(e)})
                continue
        result.ids[article_id] = _copy_article(src, dest, art, include_notes, result)

    for source_id, target_id in result.ids.items():
        in_folders = [mapping[f] for (f,) in src.conn.execute(
            "SELECT folder_id FROM article_folders WHERE article_id = ?", (source_id,)) if f in mapping]
        for folder_id in in_folders:
            folders.file_articles(dest.conn, [target_id], "add", folder_id)
    return result

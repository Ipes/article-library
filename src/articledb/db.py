"""SQLite storage: articles, sections, chunks, annotations, a keyword index
(FTS5) and a vector index (sqlite-vec), all in a single database file."""

import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import sqlite_vec

from . import config

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS articles (
    id          INTEGER PRIMARY KEY,
    sha256      TEXT UNIQUE NOT NULL,
    filename    TEXT,
    title       TEXT,
    authors     TEXT,              -- JSON list of names
    year        INTEGER,
    journal     TEXT,
    doi         TEXT,
    arxiv_id    TEXT,
    abstract    TEXT,
    tags        TEXT DEFAULT '[]', -- JSON list
    notes       TEXT DEFAULT '',   -- free-form article notes (markdown)
    page_count  INTEGER,
    status      TEXT NOT NULL DEFAULT 'queued',  -- queued | processing | ready | error
    error       TEXT,
    added_at    TEXT,
    updated_at  TEXT,
    minhash          BLOB,             -- text fingerprint for duplicate detection
    duplicate_of     INTEGER,          -- older article this one appears to duplicate
    duplicate_reason TEXT,
    duplicate_ignore TEXT DEFAULT '[]',  -- article ids the user said are not duplicates
    source_type   TEXT DEFAULT 'pdf',  -- pdf | web (a saved web page, laid out as a PDF)
    web_id        TEXT,                -- web pages: the folder web/<web_id>/ with what was captured
    url           TEXT,                -- web pages (and PDFs added by link): where it came from
    canonical_url TEXT,                -- normalized address, to recognise the same page saved twice
    published     TEXT                 -- web pages: publication date, YYYY-MM-DD, when the page gives it
);

CREATE TABLE IF NOT EXISTS folders (
    id          INTEGER PRIMARY KEY,
    parent_id   INTEGER REFERENCES folders(id),  -- NULL: top level
    name        TEXT NOT NULL,
    created_at  TEXT
);

-- An article can be in any number of folders; in none, it is "unfiled".
CREATE TABLE IF NOT EXISTS article_folders (
    article_id  INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    folder_id   INTEGER NOT NULL REFERENCES folders(id) ON DELETE CASCADE,
    PRIMARY KEY (article_id, folder_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS article_folders_folder ON article_folders(folder_id);

CREATE TABLE IF NOT EXISTS sections (
    id          INTEGER PRIMARY KEY,
    article_id  INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    idx         INTEGER NOT NULL,  -- order within the article
    level       INTEGER NOT NULL,
    title       TEXT NOT NULL,
    path        TEXT NOT NULL,     -- "3 Model › 3.2 Attention"
    page_start  INTEGER,           -- 1-based
    page_end    INTEGER,
    kind        TEXT DEFAULT 'body'  -- body | references
);
CREATE INDEX IF NOT EXISTS sections_article ON sections(article_id, idx);

-- Citation strings formatted by doi.org, cached per style.
CREATE TABLE IF NOT EXISTS citations (
    article_id  INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    style       TEXT NOT NULL,
    text        TEXT NOT NULL,
    PRIMARY KEY (article_id, style)
);

CREATE TABLE IF NOT EXISTS annotations (
    id          INTEGER PRIMARY KEY,
    article_id  INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    page        INTEGER NOT NULL,  -- 0-based page of the first rect
    rects       TEXT NOT NULL,     -- JSON [[page, x0, y0, x1, y1], ...] in PDF user space
    quote       TEXT,
    note        TEXT DEFAULT '',
    color       TEXT DEFAULT 'green',
    author      TEXT,              -- NULL: the user; 'claude': added by Claude at the user's request
    member      TEXT,              -- in a project library: whose it is (who made it, or asked Claude to)
    created_at  TEXT,
    updated_at  TEXT
);
CREATE INDEX IF NOT EXISTS annotations_article ON annotations(article_id);

-- In a project library: each member's own notes on an article (personal libraries use articles.notes).
CREATE TABLE IF NOT EXISTS article_notes (
    article_id  INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    member      TEXT NOT NULL,     -- username
    notes       TEXT NOT NULL,
    updated_at  TEXT,
    PRIMARY KEY (article_id, member)
) WITHOUT ROWID;

-- Everything searchable is a chunk: article text, figure/table captions,
-- passage annotations and article-level notes.
CREATE TABLE IF NOT EXISTS chunks (
    id            INTEGER PRIMARY KEY,
    article_id    INTEGER NOT NULL REFERENCES articles(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL,   -- text | caption | annotation | note
    seq           INTEGER NOT NULL,
    section_id    INTEGER,
    section       TEXT,            -- section path at the time of indexing
    page_start    INTEGER,         -- 1-based
    page_end      INTEGER,
    label         TEXT,            -- "Figure 3", annotation quote, ...
    text          TEXT NOT NULL,
    positions     TEXT,            -- JSON [[page0, x0, y0, x1, y1, char_start, char_end], ...]
    annotation_id INTEGER
);
CREATE INDEX IF NOT EXISTS chunks_article ON chunks(article_id, kind, seq);
CREATE INDEX IF NOT EXISTS chunks_annotation ON chunks(annotation_id);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
    text, content='chunks', content_rowid='id',
    tokenize='porter unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;
CREATE TRIGGER IF NOT EXISTS chunks_au AFTER UPDATE OF text ON chunks BEGIN
    INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', old.id, old.text);
    INSERT INTO chunks_fts(rowid, text) VALUES (new.id, new.text);
END;

-- History with undo (journal.py): one step per web request or Claude call, its changes with the rows
-- before and after.
CREATE TABLE IF NOT EXISTS history_steps (
    id         TEXT PRIMARY KEY,
    at         TEXT NOT NULL,
    actor      TEXT,              -- who: the signed-in user (also when Claude acts for them)
    via        TEXT NOT NULL,     -- web | claude | system
    label      TEXT,              -- what was asked: a web request or a Claude tool
    undone_by  TEXT,              -- the step that undid this one
    undoes     TEXT               -- the step this one undid
);
CREATE INDEX IF NOT EXISTS history_steps_at ON history_steps(at);
CREATE TABLE IF NOT EXISTS history_changes (
    id      INTEGER PRIMARY KEY,
    step    TEXT NOT NULL,
    tbl     TEXT NOT NULL,
    op      TEXT NOT NULL,        -- insert | update | delete
    key     TEXT NOT NULL,        -- JSON
    before  TEXT,                 -- JSON row, NULL for an insert
    after   TEXT                  -- JSON row, NULL for a delete
);
CREATE INDEX IF NOT EXISTS history_changes_step ON history_changes(step);

CREATE VIRTUAL TABLE IF NOT EXISTS chunks_vec USING vec0(
    chunk_id   INTEGER PRIMARY KEY,
    article_id INTEGER,
    kind       TEXT,
    embedding  float[{config.EMBED_DIM}] distance_metric=cosine
);
"""


# Columns added after the first release, added to existing databases on startup.
MIGRATIONS = [
    ("articles", "updated_at", "TEXT"),
    ("articles", "minhash", "BLOB"),
    ("articles", "duplicate_of", "INTEGER"),
    ("articles", "duplicate_reason", "TEXT"),
    ("articles", "duplicate_ignore", "TEXT DEFAULT '[]'"),
    ("annotations", "author", "TEXT"),
    ("articles", "source_type", "TEXT DEFAULT 'pdf'"),
    ("articles", "web_id", "TEXT"),
    ("articles", "url", "TEXT"),
    ("articles", "canonical_url", "TEXT"),
    ("articles", "published", "TEXT"),
    ("articles", "added_by", "TEXT"),  # in a project library: the member who added it
    ("annotations", "member", "TEXT"),
    ("history_steps", "undoes", "TEXT"),
    ("articles", "trashed_at", "TEXT"),  # in a library's trash (trash.py): when, by whom, and its old number
    ("articles", "trashed_by", "TEXT"),
    ("articles", "original_id", "INTEGER"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    for table, column, decl in MIGRATIONS:
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            except sqlite3.OperationalError as e:  # another process (web/MCP) migrated first
                if "duplicate column" not in str(e):
                    raise
    # For the library page, which asks every few seconds what changed while articles are being indexed.
    conn.execute("CREATE INDEX IF NOT EXISTS articles_updated ON articles(updated_at)")
    conn.execute("CREATE INDEX IF NOT EXISTS articles_status ON articles(status)")
    # Libraries from before articles could be in several folders kept one folder per article in
    # articles.folder_id. Copy those into article_folders once; the old column then stays empty.
    if "folder_id" in {r[1] for r in conn.execute("PRAGMA table_info(articles)")}:
        conn.execute(
            """INSERT OR IGNORE INTO article_folders(article_id, folder_id)
               SELECT id, folder_id FROM articles WHERE folder_id IN (SELECT id FROM folders)"""
        )
        conn.execute("UPDATE articles SET folder_id = NULL WHERE folder_id IS NOT NULL")
    conn.commit()


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Connection(sqlite3.Connection):
    """A connection to one user's library. `library` is that library's folder, which also
    holds its PDFs, so code given a connection always finds the right files."""

    library: Path


def connect(library: Path, journal: bool = True) -> Connection:
    library.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(library / "library.db", timeout=30, check_same_thread=False, factory=Connection)
    conn.library = library
    conn.row_factory = sqlite3.Row
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    if journal:
        from . import journal as history

        history.attach(conn)  # records changes while a step (a web request, a Claude call) is active
    return conn


def init_db(library: Path) -> None:
    (library / "pdfs").mkdir(parents=True, exist_ok=True)
    conn = connect(library, journal=False)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        stored = dict(conn.execute("SELECT key, value FROM meta").fetchall())
        current = {"embed_model": config.EMBED_MODEL, "embed_dim": str(config.EMBED_DIM)}
        if not stored:
            conn.executemany("INSERT INTO meta(key, value) VALUES (?, ?)", current.items())
            conn.commit()
        elif stored.get("embed_dim") != current["embed_dim"]:
            raise RuntimeError(
                f"The library in {library} was indexed with {stored.get('embed_model')} "
                f"({stored.get('embed_dim')} dims) but the configured model is "
                f"{config.EMBED_MODEL} ({config.EMBED_DIM} dims). Use the original model, "
                "or move the library aside and re-add its PDFs."
            )
    finally:
        conn.close()


def serialize(vec: np.ndarray) -> bytes:
    return sqlite_vec.serialize_float32(np.asarray(vec, dtype=np.float32).tolist())


def delete_chunks(conn: sqlite3.Connection, where: str, params: tuple) -> None:
    """Delete chunks (and their vectors) matching a WHERE clause on `chunks`."""
    ids = [r[0] for r in conn.execute(f"SELECT id FROM chunks WHERE {where}", params)]
    if not ids:
        return
    marks = ",".join("?" * len(ids))
    conn.execute(f"DELETE FROM chunks_vec WHERE chunk_id IN ({marks})", ids)
    conn.execute(f"DELETE FROM chunks WHERE id IN ({marks})", ids)


def insert_chunk(conn: sqlite3.Connection, article_id: int, chunk: dict, vector: np.ndarray | None) -> int:
    cur = conn.execute(
        """INSERT INTO chunks(article_id, kind, seq, section_id, section, page_start, page_end,
                              label, text, positions, annotation_id)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            article_id,
            chunk["kind"],
            chunk.get("seq", 0),
            chunk.get("section_id"),
            chunk.get("section"),
            chunk.get("page_start"),
            chunk.get("page_end"),
            chunk.get("label"),
            chunk["text"],
            json.dumps(chunk["positions"]) if chunk.get("positions") is not None else None,
            chunk.get("annotation_id"),
        ),
    )
    chunk_id = cur.lastrowid
    if vector is not None:
        insert_vector(conn, chunk_id, article_id, chunk["kind"], vector)
    return chunk_id


def insert_vector(conn: sqlite3.Connection, chunk_id: int, article_id: int, kind: str, vector: np.ndarray) -> None:
    conn.execute(
        "INSERT INTO chunks_vec(chunk_id, article_id, kind, embedding) VALUES (?, ?, ?, ?)",
        (chunk_id, article_id, kind, serialize(vector)),
    )


def article_dict(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["authors"] = json.loads(d.get("authors") or "[]")
    d["tags"] = json.loads(d.get("tags") or "[]")
    d.pop("minhash", None)
    d.pop("duplicate_ignore", None)
    d.pop("folder_id", None)  # left over in older libraries; folders are in article_folders
    if "folder_ids" in d:
        d["folder_ids"] = json.loads(d["folder_ids"] or "[]")
    return d

"""Adding articles to the library and keeping the search indexes up to date."""

import hashlib
import json
import logging
import re
import threading
from collections import deque
from pathlib import Path

from . import db, storage, webpages
from .duplicates import backfill as backfill_duplicates
from .duplicates import check_duplicate, minhash
from .embed import EmbeddingError, embed, in_background
from .metadata import build_metadata
from .pdfparse import parse_pdf

log = logging.getLogger("articledb.ingest")

# In an article's `error` while its status is still 'queued', 'fetching' or 'processing': the app stopped
# while handling it, and it gets one more try.
INTERRUPTED = "The app stopped while handling this article"


def pdf_path(conn: db.Connection, sha256: str) -> Path:
    return conn.library / "pdfs" / f"{sha256}.pdf"


def known_pdf(conn: db.Connection, data: bytes) -> bool:
    """Whether this very file is in the library already."""
    sha = hashlib.sha256(data).hexdigest()
    return conn.execute("SELECT 1 FROM articles WHERE sha256 = ?", (sha,)).fetchone() is not None


def store_pdf(conn: db.Connection, data: bytes, filename: str) -> tuple[int, bool]:
    """Save a PDF into the library. Returns (article_id, newly_added)."""
    if not data.startswith(b"%PDF"):
        raise ValueError(f"{filename} is not a PDF file")
    sha = hashlib.sha256(data).hexdigest()
    row = conn.execute("SELECT id FROM articles WHERE sha256 = ?", (sha,)).fetchone()
    if row:
        return row["id"], False
    path = pdf_path(conn, sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(path)
    cur = conn.execute(
        "INSERT INTO articles(sha256, filename, title, status, added_at, updated_at) VALUES (?, ?, ?, 'queued', ?, ?)",
        (sha, filename, re.sub(r"\.pdf$", "", filename, flags=re.IGNORECASE), db.now(), db.now()),
    )
    conn.commit()
    return cur.lastrowid, True


def embedding_text(title: str, chunk: dict) -> str:
    """What gets embedded: the passage plus enough context to disambiguate it."""
    kind = chunk["kind"]
    if kind == "caption":
        return f"{title}\n{chunk.get('section') or ''}\n{chunk['text']}"
    if kind == "annotation":
        return f"{title}\nMy note on a passage: {chunk['text']}"
    if kind == "note":
        whose = chunk.get("section") or "My notes"  # in a project: "Notes by anna"
        return f"{title}\n{whose} on this article:\n{chunk['text']}"
    return f"{title}\n{chunk.get('section') or ''}\n\n{chunk['text']}"


def ingest_article(conn: db.Connection, article_id: int, refresh_metadata: bool = True, limited: bool = False) -> None:
    """Parse, chunk and embed one article (also used to re-index). With `limited`, a web page is only
    saved if its owner has the storage left for it."""
    art = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    if art is None:
        return
    if art["source_type"] == "web" and not pdf_path(conn, art["sha256"]).exists():
        # A web page not saved yet (or whose saving failed): fetch, clean and lay it out first.
        _set_status(conn, article_id, "fetching")
        webpages.capture(conn, article_id, storage.for_library(conn.library) if limited else None)
        art = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
        refresh_metadata = True
    _set_status(conn, article_id, "processing")

    parsed = parse_pdf(str(pdf_path(conn, art["sha256"])))
    if not refresh_metadata:
        meta = {}
    elif art["source_type"] == "web":
        meta = webpages.metadata(conn, art)
    else:
        meta = build_metadata(parsed, art["filename"] or "")
    title = meta.get("title") or art["title"] or ""

    sections = parsed.sections
    chunks = []
    for seq, c in enumerate(parsed.chunks):
        sec = sections[c.section_idx]
        chunks.append({
            "kind": c.kind, "seq": seq, "section_idx": c.section_idx, "section": sec.path,
            "page_start": c.page_start, "page_end": c.page_end, "label": c.label or None,
            "text": c.text, "positions": c.positions,
        })
    vectors = embed([embedding_text(title, c) for c in chunks])  # before touching the DB

    with conn:
        db.delete_chunks(conn, "article_id = ? AND kind IN ('text', 'caption')", (article_id,))
        conn.execute("DELETE FROM sections WHERE article_id = ?", (article_id,))
        section_ids = {}
        for s in sections:
            cur = conn.execute(
                """INSERT INTO sections(article_id, idx, level, title, path, page_start, page_end, kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (article_id, s.idx, s.level, s.title, s.path, s.page_start, s.page_end, s.kind),
            )
            section_ids[s.idx] = cur.lastrowid
        for c, vec in zip(chunks, vectors):
            c["section_id"] = section_ids[c["section_idx"]]
            db.insert_chunk(conn, article_id, c, vec)
        body = " ".join(c["text"] for c in chunks if c["kind"] == "text")
        fields = {"page_count": parsed.page_count, "minhash": minhash(body), "error": None, "updated_at": db.now()}
        if meta:
            conn.execute("DELETE FROM citations WHERE article_id = ?", (article_id,))
            fields.update({
                "title": meta["title"], "authors": json.dumps(meta["authors"]), "year": meta["year"],
                "journal": meta["journal"], "doi": meta["doi"], "arxiv_id": meta["arxiv_id"],
                "abstract": meta["abstract"],
            })
        conn.execute(
            f"UPDATE articles SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
            (*fields.values(), article_id),
        )
    # Notes and annotations embed the title, which may just have changed.
    index_notes(conn, article_id)
    for row in conn.execute("SELECT id FROM annotations WHERE article_id = ?", (article_id,)).fetchall():
        index_annotation(conn, row["id"])
    check_duplicate(conn, article_id)  # before 'ready', so the UI never shows it unflagged
    _set_status(conn, article_id, "ready")


def _set_status(conn: db.Connection, article_id: int, status: str, error: str | None = None) -> None:
    """Also sets updated_at, by which an open library page notices the change. On the way (fetching,
    processing) a note that it was INTERRUPTED before stays."""
    if status in ("fetching", "processing"):
        conn.execute("UPDATE articles SET status = ?, updated_at = ? WHERE id = ?", (status, db.now(), article_id))
    else:
        conn.execute("UPDATE articles SET status = ?, error = ?, updated_at = ? WHERE id = ?",
                     (status, error, db.now(), article_id))
    conn.commit()


def _try_embed(texts: list[str]):
    try:
        return embed(texts)
    except EmbeddingError as e:
        log.warning("Indexed without vectors (keyword search only until re-embedded): %s", e)
        return [None] * len(texts)


def _note_pieces(text: str) -> list[str]:
    """Notes split at paragraphs into pieces of about 220 words at most."""
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text or "") if p.strip()]
    pieces, current = [], ""
    for p in paragraphs:
        if current and len((current + " " + p).split()) > 220:
            pieces.append(current)
            current = p
        else:
            current = f"{current}\n\n{p}" if current else p
    if current:
        pieces.append(current)
    return pieces


def index_notes(conn: db.Connection, article_id: int, embed_now: bool = True) -> None:
    """(Re)index the free-form article notes as 'note' chunks: the user's own (a personal library) or
    every member's (a project; their name is in the chunk's label). With embed_now=False the vectors
    are left for the worker's maintenance pass (embed_missing), so bulk work doesn't wait on Ollama."""
    art = conn.execute("SELECT title, notes FROM articles WHERE id = ?", (article_id,)).fetchone()
    sources = [("My notes", None, art["notes"])]
    sources += [(f"Notes by {r['member']}", r["member"], r["notes"]) for r in conn.execute(
        "SELECT member, notes FROM article_notes WHERE article_id = ? ORDER BY member", (article_id,))]
    chunks = []
    for section, member, text in sources:
        for piece in _note_pieces(text):
            chunks.append({"kind": "note", "seq": len(chunks), "section": section, "label": member, "text": piece})
    if not embed_now:
        vectors = [None] * len(chunks)
    else:
        vectors = _try_embed([embedding_text(art["title"] or "", c) for c in chunks]) if chunks else []
    with conn:
        db.delete_chunks(conn, "article_id = ? AND kind = 'note'", (article_id,))
        for c, vec in zip(chunks, vectors):
            db.insert_chunk(conn, article_id, c, vec)


def annotation_text(note: str, quote: str) -> str:
    note, quote = (note or "").strip(), (quote or "").strip()
    if note and quote:
        return f"{note}\n\n> {quote}"
    return note or quote


def index_annotation(conn: db.Connection, annotation_id: int, embed_now: bool = True) -> None:
    ann = conn.execute(
        """SELECT a.*, ar.title AS article_title FROM annotations a JOIN articles ar ON ar.id = a.article_id
           WHERE a.id = ?""",
        (annotation_id,),
    ).fetchone()
    if ann is None:
        with conn:
            db.delete_chunks(conn, "annotation_id = ?", (annotation_id,))
        return
    rects = json.loads(ann["rects"])
    sec = conn.execute(
        """SELECT id, path FROM sections WHERE article_id = ? AND page_start <= ? AND kind = 'body'
           ORDER BY idx DESC LIMIT 1""",
        (ann["article_id"], ann["page"] + 1),
    ).fetchone()
    pages = [r[0] + 1 for r in rects] or [ann["page"] + 1]
    chunk = {
        "kind": "annotation", "seq": 0, "section_id": sec["id"] if sec else None,
        "section": sec["path"] if sec else None, "page_start": min(pages), "page_end": max(pages),
        "label": (ann["quote"] or "")[:300], "text": annotation_text(ann["note"], ann["quote"]),
        "positions": None, "annotation_id": annotation_id,
    }
    (vec,) = _try_embed([embedding_text(ann["article_title"] or "", chunk)]) if embed_now else (None,)
    with conn:
        db.delete_chunks(conn, "annotation_id = ?", (annotation_id,))
        db.insert_chunk(conn, ann["article_id"], chunk, vec)


def embed_missing(conn: db.Connection) -> int:
    """Embed chunks that were stored while Ollama was unavailable."""
    rows = conn.execute(
        """SELECT c.id, c.article_id, c.kind, c.section, c.text, a.title FROM chunks c
           JOIN articles a ON a.id = c.article_id
           LEFT JOIN chunks_vec v ON v.chunk_id = c.id WHERE v.chunk_id IS NULL"""
    ).fetchall()
    if not rows:
        return 0
    vectors = embed([embedding_text(r["title"] or "", dict(r)) for r in rows])
    conn.execute("BEGIN IMMEDIATE")  # the write lock first: another connection may be embedding the same chunks
    try:
        for r, vec in zip(rows, vectors):
            # Skip chunks replaced or deleted (or given a vector) while Ollama was busy.
            if conn.execute("SELECT 1 FROM chunks c LEFT JOIN chunks_vec v ON v.chunk_id = c.id "
                            "WHERE c.id = ? AND v.chunk_id IS NULL", (r["id"],)).fetchone():
                db.insert_vector(conn, r["id"], r["article_id"], r["kind"], vec)
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return len(rows)


def delete_article(conn: db.Connection, article_id: int) -> None:
    art = conn.execute("SELECT sha256, web_id FROM articles WHERE id = ?", (article_id,)).fetchone()
    if art is None:
        return
    with conn:
        db.delete_chunks(conn, "article_id = ?", (article_id,))
        conn.execute("DELETE FROM articles WHERE id = ?", (article_id,))
    pdf_path(conn, art["sha256"]).unlink(missing_ok=True)
    webpages.delete_files(conn, art["web_id"])
    # Copies flagged as duplicates of this article are no longer duplicates of it.
    for row in conn.execute("SELECT id FROM articles WHERE duplicate_of = ?", (article_id,)).fetchall():
        check_duplicate(conn, row["id"])


class IngestWorker:
    """Background thread that indexes newly added PDFs one at a time. It takes turns between
    libraries, so one user's bulk import doesn't hold up everyone else's uploads."""

    def __init__(self):
        # library -> article ids waiting; None asks for maintenance (duplicate backfill, missing
        # vectors). Dict order is the rotation: a library moves to the back after each turn.
        self.pending: dict[Path, deque[int | None]] = {}
        self.current: tuple[Path, int] | None = None
        self.cond = threading.Condition()
        self.thread = threading.Thread(target=self._run, name="ingest", daemon=True)

    def start(self, libraries: list[Path]):
        for library in libraries:
            conn = db.connect(library)
            try:
                pending = self._unfinished(conn)
            finally:
                conn.close()
            for article_id in pending:
                self.submit(library, article_id)
            self.submit(library, None)
        self.thread.start()

    def _unfinished(self, conn: db.Connection) -> list[int]:
        """What was waiting when the app stopped, and last what it was handling at that moment. That gets
        one more try, as most of the time the app was simply updated. If the app stops again during that
        try, the article is probably what stops it: then it is left alone until the user tries again."""
        pending = [r["id"] for r in conn.execute(
            "SELECT id FROM articles WHERE status = 'queued' ORDER BY error IS NOT NULL, id")]
        for row in conn.execute("""SELECT id, error FROM articles WHERE status IN ('fetching', 'processing')
                                   ORDER BY id""").fetchall():
            if row["error"] == INTERRUPTED:
                log.error("%s: article %d was being handled twice when the app stopped; left alone",
                          conn.library.name, row["id"])
                _set_status(conn, row["id"], "error", "The app stopped twice while handling this article, so it "
                            "was left alone. You can try again, or delete it.")
            else:
                _set_status(conn, row["id"], "queued", INTERRUPTED)
                pending.append(row["id"])
        return pending

    def submit(self, library: Path, article_id: int | None):
        with self.cond:
            waiting = self.pending.setdefault(library, deque())
            if article_id not in waiting:
                waiting.append(article_id)
            self.cond.notify()

    def forget(self, library: Path):
        """Drops what is waiting for a library that is about to be deleted."""
        with self.cond:
            self.pending.pop(library, None)

    def queued(self, library: Path) -> int:
        with self.cond:
            return sum(1 for a in self.pending.get(library, ()) if a is not None)

    def processing(self, library: Path) -> int | None:
        current = self.current
        return current[1] if current and current[0] == library else None

    def _next(self) -> tuple[Path, int | None]:
        with self.cond:
            while not self.pending:
                self.cond.wait()
            library = next(iter(self.pending))
            waiting = self.pending.pop(library)
            article_id = waiting.popleft()
            if waiting:
                self.pending[library] = waiting
            return library, article_id

    def _run(self):
        with in_background():  # searches go first
            self._work()

    def _work(self):
        while True:
            library, article_id = self._next()
            if not (library / "library.db").exists():
                continue  # deleted meanwhile (a project); don't bring an empty library back
            try:
                conn = db.connect(library)
            except Exception:
                log.exception("Cannot open library %s", library)
                continue
            try:
                if article_id is None:
                    n = backfill_duplicates(conn)
                    if n:
                        log.info("%s: checked %d existing articles for duplicates", library.name, n)
                    n = embed_missing(conn)
                    if n:
                        log.info("%s: embedded %d chunks that had no vectors yet", library.name, n)
                    continue
                self.current = (library, article_id)
                ingest_article(conn, article_id, limited=True)
                log.info("%s: indexed article %d", library.name, article_id)
            except Exception as e:  # keep the worker alive; surface the error in the UI
                log.exception("%s: failed to index article %s", library.name, article_id)
                if article_id is not None:
                    _set_status(conn, article_id, "error", str(e))
            finally:
                self.current = None
                conn.close()


def add_files(library: Path, paths: list[str]) -> list[tuple[str, int, bool]]:
    """Add PDFs synchronously (CLI)."""
    db.init_db(library)
    conn = db.connect(library)
    results = []
    try:
        for p in paths:
            data = Path(p).read_bytes()
            article_id, new = store_pdf(conn, data, Path(p).name)
            if new:
                try:
                    ingest_article(conn, article_id)
                except Exception as e:
                    _set_status(conn, article_id, "error", str(e))
                    raise
            results.append((p, article_id, new))
    finally:
        conn.close()
    return results


def add_url(library: Path, url: str) -> int:
    """Save a web page synchronously (CLI)."""
    db.init_db(library)
    conn = db.connect(library)
    try:
        article_id = webpages.add(conn, url)
        try:
            ingest_article(conn, article_id)
        except Exception as e:
            _set_status(conn, article_id, "error", str(e))
            raise
    finally:
        conn.close()
    return article_id

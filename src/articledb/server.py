"""Web UI and JSON API."""

import asyncio
import hashlib
import json
import logging
import re
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import (
    accounts,
    capture,
    citations,
    config,
    copying,
    db,
    edits,
    folders,
    historypages,
    journal,
    legal,
    libraries,
    limits,
    mcp_server,
    oauth,
    projectpages,
    projects,
    storage,
    trash,
    webauth,
    webpages,
)
from .duplicates import keep_both
from .embed import ollama_status
from .ingest import IngestWorker, index_annotation, known_pdf, pdf_path, store_pdf
from .search import article_highlights, search_articles

STATIC = Path(__file__).parent / "static"
log = logging.getLogger("articledb.server")
worker = IngestWorker()
connector = None  # the Claude connector (/mcp plus its OAuth endpoints), created at startup


@asynccontextmanager
async def lifespan(app: FastAPI):
    libraries.require_no_legacy()
    accounts.init()
    conn = accounts.connect()
    try:
        if conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
            log.warning("No accounts yet. Create the first one with: articledb account add <name> --admin")
    finally:
        conn.close()
    existing = libraries.all_libraries()
    for library in existing:
        db.init_db(library)  # applies schema migrations
    worker.start(existing)
    global connector
    connector = mcp_server.http_app()
    housekeeping = asyncio.create_task(_housekeeping())
    try:
        async with mcp_server.mcp.session_manager.run():
            yield
    finally:
        housekeeping.cancel()


async def _housekeeping():
    """Clears expired sign-ins and OAuth leftovers from accounts.db, and history and trash older than
    30 days from every library, at startup and then daily."""
    while True:
        try:
            removed = await asyncio.to_thread(accounts.cleanup)
            if any(removed.values()):
                log.info("Cleaned up accounts.db: %s", ", ".join(f"{n} {what}" for what, n in removed.items() if n))
        except Exception:
            log.exception("Cleaning up accounts.db failed")
        try:
            await asyncio.to_thread(_tidy_libraries)
        except Exception:
            log.exception("Tidying the libraries' history and trash failed")
        await asyncio.sleep(24 * 3600)


def _tidy_libraries():
    for library in libraries.all_libraries():
        purged = trash.purge(library)
        conn = db.connect(library)
        try:
            forgotten = journal.prune(conn)
            captures = webpages.drop_old_captures(conn)
        finally:
            conn.close()
        if purged or forgotten or captures:
            log.info("%s: removed %d articles from the trash for good, forgot %d history steps, "
                     "removed %d old captured pages", library.name, purged, forgotten, captures)


# No /docs and /openapi.json: a description of every function is of use to an attacker only.
app = FastAPI(title="Article Library", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
app.include_router(webauth.router)
app.include_router(oauth.router)
app.include_router(capture.router)
app.include_router(projectpages.router)
app.include_router(historypages.router)
app.include_router(legal.router)
app.add_exception_handler(HTTPException, webauth.http_error)


@app.middleware("http")
async def record_changes(request, call_next):
    """Every request that may change something is one step in the history of the libraries it changes
    (journal.py); who made it is filled in once the request knows who is signed in."""
    if request.method in ("GET", "HEAD", "OPTIONS") or request.url.path.startswith("/mcp"):
        return await call_next(request)
    with journal.step("web", label=f"{request.method} {request.url.path}"):
        return await call_next(request)


@app.middleware("http")
async def same_origin_writes(request, call_next):
    if not webauth.same_origin(request):
        return JSONResponse({"detail": "Cross-site request refused"}, status_code=403)
    return await call_next(request)


@app.middleware("http")
async def revalidate_ui_files(request, call_next):
    """Make browsers check for a newer page/JS/CSS on every load (a cheap 304 when unchanged),
    so an updated app is never hidden behind a stale cached copy."""
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith(("/static/", "/article/")):
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


app.add_middleware(limits.RequestLimits)  # the last one added is the first to see a request


@dataclass(frozen=True)
class Access:
    """The library a request works in, and who is asking."""

    library: Path
    username: str
    project_id: int | None = None  # None: the user's own library
    role: str | None = None  # in a project: owner | member

    @property
    def member(self) -> str | None:
        """Whose new annotations and notes are: in a project the signed-in member, else nobody in particular."""
        return self.username if self.project_id is not None else None

    def may_remove(self, added_by: str | None) -> bool:
        """Articles in a project can be removed by an owner or by whoever added them."""
        return self.project_id is None or self.role == "owner" or added_by == self.username

    def may_purge(self, trashed_by: str | None) -> bool:
        """Removing an article from a project's trash for good can't be undone, so only an owner or
        whoever deleted it may; emptying the whole trash (trashed_by=None) is for owners."""
        return self.project_id is None or self.role == "owner" or (trashed_by is not None and trashed_by == self.username)


def current_access(user: webauth.CurrentUser, project: int | None = None) -> Access:
    """The library this request works in: the signed-in user's own, or with ?project=<id> a project
    they are a member of. Every endpoint gets its library from here, and only here."""
    return open_library(user, project)


def open_library(user: sqlite3.Row, project: int | None) -> Access:
    """The user's own library (project None) or a project's, if they are a member; else 404."""
    step = journal.current()
    if step is not None and step.actor is None:
        step.actor = user["username"]  # the history records who made this request's changes
    if project is None:
        library = libraries.library_dir(user["username"])
        if not (library / "library.db").exists():
            db.init_db(library)
        return Access(library, user["username"])
    if not projects.enabled_for(user["username"]):
        raise HTTPException(404, "Project not found")
    conn = accounts.connect()
    try:
        role = projects.role(conn, user["id"], project)
    except projects.NotFound:
        raise HTTPException(404, "Project not found") from None
    finally:
        conn.close()
    library = projects.library_dir(project)
    if not (library / "library.db").exists():
        db.init_db(library)
    return Access(library, user["username"], project, role)


CurrentAccess = Annotated[Access, Depends(current_access)]


def current_library(access: CurrentAccess) -> Path:
    return access.library


Library = Annotated[Path, Depends(current_library)]


def _mark_added(conn, access: Access, article_id: int) -> None:
    """In a project, remember who added an article (so they may remove it again)."""
    if access.project_id is not None:
        conn.execute("UPDATE articles SET added_by = ? WHERE id = ?", (access.username, article_id))
        conn.commit()


def _article(conn, article_id: int) -> dict:
    row = conn.execute("SELECT * FROM articles WHERE id = ?", (article_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Article not found")
    return db.article_dict(row)


@app.get("/")
def index(user: webauth.CurrentUser):
    return _page("index.html")


@app.get("/article/{article_id}")
def article_page(article_id: int, user: webauth.CurrentUser):
    return _page("article.html")


def _asset_version() -> str:
    """Fingerprint of the UI files; changes whenever one of them is edited."""
    h = hashlib.md5()
    for f in sorted(STATIC.glob("*.*")):  # vendor/ is pinned and never changes
        st = f.stat()
        h.update(f"{f.name}:{st.st_mtime_ns}:{st.st_size}".encode())
    return h.hexdigest()[:10]


def _page(name: str) -> HTMLResponse:
    """Serve a page with versioned asset URLs, so a browser can never combine an updated page
    with stale cached scripts. The import map versions the modules' own imports too."""
    v = _asset_version()
    html = (STATIC / name).read_text()
    html = re.sub(r'(/static/[\w.-]+\.(?:css|js))"', rf'\1?v={v}"', html)
    modules = {f"/static/{f.name}": f"/static/{f.name}?v={v}" for f in STATIC.glob("*.js")}
    importmap = f'<script type="importmap">{json.dumps({"imports": modules})}</script>\n'
    html = html.replace("</head>", importmap + "</head>", 1).replace("<!--footer-->", legal.footer(), 1)
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/api/status")
def status(lib: Library):
    conn = db.connect(lib)
    try:
        counts = dict(conn.execute("SELECT status, COUNT(*) FROM articles GROUP BY status").fetchall())
    finally:
        conn.close()
    return {"ollama": ollama_status(), "articles": counts, "queue": worker.queued(lib), "processing": worker.processing(lib)}


def _list(conn, where: str = "", params: tuple = ()) -> list[dict]:
    """Articles as the library page lists them."""
    rows = conn.execute(
        f"""SELECT a.id, a.title, a.authors, a.year, a.journal, a.doi, a.tags, a.status, a.error,
                      a.page_count, a.added_at, a.updated_at, a.filename, a.duplicate_of, a.duplicate_reason,
                      a.source_type, a.url, a.published,
                      d.title AS duplicate_title,
                      (SELECT json_group_array(f.folder_id) FROM article_folders f WHERE f.article_id = a.id) AS folder_ids,
                      (SELECT COUNT(*) FROM annotations n WHERE n.article_id = a.id) AS annotation_count,
                      LENGTH(TRIM(a.notes)) > 0
                        OR EXISTS (SELECT 1 FROM article_notes m WHERE m.article_id = a.id) AS has_notes
               FROM articles a LEFT JOIN articles d ON d.id = a.duplicate_of {where}
               ORDER BY a.added_at DESC, a.id DESC""", params
    ).fetchall()
    return [db.article_dict(r) for r in rows]


@app.get("/api/articles")
def list_articles(lib: Library):
    conn = db.connect(lib)
    try:
        return _list(conn)
    finally:
        conn.close()


@app.get("/api/articles/changes")
def changed_articles(lib: Library, since: datetime):
    """The articles added or changed since a moment (an article's updated_at): what the library page
    asks for every few seconds while articles are being indexed, instead of the whole list. Goes back
    a minute further, as a change can be stored a little after the time it carries."""
    start = (since if since.tzinfo else since.replace(tzinfo=UTC)).astimezone(UTC) - timedelta(minutes=1)
    conn = db.connect(lib)
    try:
        articles = _list(conn, "WHERE a.updated_at >= ?", (start.isoformat(timespec="seconds"),))
        (total,) = conn.execute("SELECT COUNT(*) FROM articles").fetchone()
        (busy,) = conn.execute("SELECT COUNT(*) FROM articles WHERE status IN ('queued', 'fetching', 'processing')").fetchone()
    finally:
        conn.close()
    return {"articles": articles, "total": total, "busy": busy}


@app.post("/api/articles")
async def upload(lib: Library, access: CurrentAccess, files: list[UploadFile] = File(...),
                 folder_id: int | None = Form(None)):
    """Add PDFs; new articles go into `folder_id` when given (the folder open in the library)."""
    results = []
    room = storage.for_library(lib)
    conn = db.connect(lib)
    try:
        if folder_id is not None:
            try:
                folders.get(conn, folder_id)
            except KeyError:
                folder_id = None  # deleted meanwhile: add them unfiled
        for f in files:
            if (f.size or 0) > config.MAX_UPLOAD_MB * 1_000_000:
                results.append({"filename": f.filename, "error": f"{f.filename} is too large "
                                f"({f.size / 1_000_000:.0f} MB; the limit is {config.MAX_UPLOAD_MB} MB)"})
                continue
            data = await f.read()
            try:
                if not known_pdf(conn, data):
                    room.take(len(data))
                article_id, new = store_pdf(conn, data, f.filename or "upload.pdf")
            except storage.StorageFull as e:
                results.append({"filename": f.filename, "error": str(e), "full": True})
                continue
            except ValueError as e:
                results.append({"filename": f.filename, "error": str(e)})
                continue
            if new:
                _mark_added(conn, access, article_id)
                if folder_id is not None:
                    folders.file_articles(conn, [article_id], "add", folder_id)
                worker.submit(lib, article_id)
                results.append({"filename": f.filename, "id": article_id, "duplicate": False})
            else:
                existing = conn.execute("SELECT title FROM articles WHERE id = ?", (article_id,)).fetchone()
                results.append({"filename": f.filename, "id": article_id, "duplicate": True, "title": existing["title"]})
    finally:
        conn.close()
    return results


class WebPageIn(BaseModel):
    url: str
    html: str | None = None  # the page as the browser shows it; without it the server fetches the page
    folder_id: int | None = None


@app.post("/api/web")
def add_web_page(page: WebPageIn, lib: Library, access: CurrentAccess, user: webauth.CurrentUser):
    """Save a web page into the library; it is fetched, cleaned and indexed in the background."""
    if not webpages.enabled_for(user["username"]):
        raise HTTPException(404, "Not found")
    conn = db.connect(lib)
    try:
        try:
            storage.for_library(lib).take(len((page.html or "").encode("utf-8", "replace")))
            article_id = webpages.add(conn, page.url, page.html)
        except ValueError as e:
            raise HTTPException(400, str(e))
        _mark_added(conn, access, article_id)
        if page.folder_id is not None:
            try:
                folders.get(conn, page.folder_id)
                folders.file_articles(conn, [article_id], "add", page.folder_id)
            except KeyError:
                pass  # deleted meanwhile: the page stays unfiled
    finally:
        conn.close()
    worker.submit(lib, article_id)
    return {"id": article_id}


@app.get("/api/articles/{article_id}")
def get_article(article_id: int, lib: Library, access: CurrentAccess):
    conn = db.connect(lib)
    try:
        art = _article(conn, article_id)
        if access.project_id is not None:
            # `notes` is the signed-in member's own notes box; the others' are in member_notes.
            everyone = edits.member_notes(conn, article_id)
            art["notes"] = next((n["notes"] for n in everyone if n["member"] == access.username), "")
            art["member_notes"] = [n for n in everyone if n["member"] != access.username]
        art["sections"] = [
            dict(r) for r in conn.execute(
                "SELECT id, idx, level, title, path, page_start, page_end, kind FROM sections WHERE article_id = ? ORDER BY idx",
                (article_id,),
            )
        ]
        art["annotations"] = _annotations(conn, article_id)
        art["duplicate"] = None
        if art["duplicate_of"]:
            orig = conn.execute(
                "SELECT id, title, authors, year, added_at FROM articles WHERE id = ?", (art["duplicate_of"],)
            ).fetchone()
            if orig:
                art["duplicate"] = {**db.article_dict(orig), "reason": art["duplicate_reason"]}
        return art
    finally:
        conn.close()


class ArticleUpdate(BaseModel):
    title: str | None = None
    authors: list[str] | None = None
    year: int | None = None
    journal: str | None = None
    doi: str | None = None
    tags: list[str] | None = None
    notes: str | None = None
    # The notes as the browser last had them from the server: if they have changed since (another
    # tab, device, or Claude), the save is refused (409) rather than overwriting that.
    notes_base: str | None = None


def _own_notes(conn, access: "Access", article_id: int) -> str:
    if access.project_id is None:
        return conn.execute("SELECT notes FROM articles WHERE id = ?", (article_id,)).fetchone()["notes"] or ""
    return next((n["notes"] for n in edits.member_notes(conn, article_id) if n["member"] == access.username), "")


@app.patch("/api/articles/{article_id}")
def update_article(article_id: int, update: ArticleUpdate, lib: Library, access: CurrentAccess):
    conn = db.connect(lib)
    try:
        _article(conn, article_id)
        fields = update.model_dump(exclude_unset=True)
        base = fields.pop("notes_base", None)
        if "notes" in fields and base is not None:
            current = _own_notes(conn, access, article_id)
            if current not in (base, fields["notes"] or ""):
                raise HTTPException(409, {"message": "These notes were changed elsewhere since you opened them.",
                                          "notes": current})
        try:
            if access.project_id is not None and "notes" in fields:  # in a project, everyone has their own notes
                edits.set_member_notes(conn, article_id, access.username, fields.pop("notes") or "")
            edits.update_article(conn, article_id, fields)
        except ValueError as e:
            raise HTTPException(400, str(e))
        art = _article(conn, article_id)
        if access.project_id is not None:
            art["notes"] = _own_notes(conn, access, article_id)
        return art
    finally:
        conn.close()


@app.delete("/api/articles/{article_id}")
def remove_article(article_id: int, lib: Library, access: CurrentAccess):
    conn = db.connect(lib)
    try:
        art = _article(conn, article_id)
        if not access.may_remove(art.get("added_by")):
            raise HTTPException(403, "Only the member who added this article, or an owner of the project, can remove it.")
        trash.move(conn, article_id)  # restorable for 30 days
        return {"deleted": article_id, "trash": True}
    finally:
        conn.close()


@app.post("/api/articles/{article_id}/keep-both")
def not_a_duplicate(article_id: int, lib: Library):
    """The user says this article is not a duplicate of the one it was flagged against."""
    conn = db.connect(lib)
    try:
        _article(conn, article_id)
        keep_both(conn, article_id)
        return _article(conn, article_id)
    finally:
        conn.close()


@app.post("/api/articles/{article_id}/reindex")
def reindex(article_id: int, lib: Library):
    conn = db.connect(lib)
    try:
        _article(conn, article_id)
        conn.execute("UPDATE articles SET status = 'queued', error = NULL, updated_at = ? WHERE id = ?",
                     (db.now(), article_id))
        conn.commit()
    finally:
        conn.close()
    worker.submit(lib, article_id)
    return {"queued": article_id}


class ArticlesMove(BaseModel):
    ids: list[int]
    action: Literal["move", "add", "remove"] = "move"
    folder_id: int | None = None  # move/add: the target; moving to None takes them out of every folder
    from_folder_id: int | None = None  # move/remove: the folder they leave (None: every folder)
    with_subfolders: bool = False  # leave from_folder_id's subfolders too (the list was showing them)


@app.post("/api/articles/move")
def move_articles(move: ArticlesMove, lib: Library):
    """File the articles: returns {"changed": n, "folders": {article id: [folder ids]}}."""
    conn = db.connect(lib)
    try:
        from_folders = None
        if move.from_folder_id is not None:
            folders.get(conn, move.from_folder_id)
            from_folders = folders.subtree(conn, move.from_folder_id) if move.with_subfolders else {move.from_folder_id}
        elif move.action == "remove":
            raise HTTPException(400, "Say which folder to remove the articles from")
        before = folders.folders_of(conn, move.ids)
        after = folders.file_articles(conn, move.ids, move.action, move.folder_id, from_folders)
        return {"changed": sum(before[i] != after[i] for i in after), "folders": after}
    except KeyError:
        raise HTTPException(404, "Folder not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.get("/api/folders")
def list_folders(lib: Library):
    conn = db.connect(lib)
    try:
        return folders.all_folders(conn)
    finally:
        conn.close()


class FolderCreate(BaseModel):
    name: str
    parent_id: int | None = None


class FolderUpdate(BaseModel):
    name: str | None = None
    parent_id: int | None = None  # set explicitly to null to move a folder to the top level


@app.post("/api/folders")
def create_folder(folder: FolderCreate, lib: Library):
    conn = db.connect(lib)
    try:
        return folders.create(conn, folder.name, folder.parent_id)
    except KeyError:
        raise HTTPException(404, "Folder not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.patch("/api/folders/{folder_id}")
def update_folder(folder_id: int, update: FolderUpdate, lib: Library):
    conn = db.connect(lib)
    try:
        return folders.update(conn, folder_id, update.model_dump(exclude_unset=True))
    except KeyError:
        raise HTTPException(404, "Folder not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.delete("/api/folders/{folder_id}")
def delete_folder(folder_id: int, lib: Library):
    conn = db.connect(lib)
    try:
        folders.delete(conn, folder_id)
        return {"deleted": folder_id}
    except KeyError:
        raise HTTPException(404, "Folder not found")
    finally:
        conn.close()


@app.get("/api/citation-styles")
def citation_styles():
    return [{"key": k, "label": label} for k, (label, _) in citations.STYLES.items()]


@app.get("/api/articles/{article_id}/citation")
def citation(article_id: int, lib: Library, style: str = "apa"):
    conn = db.connect(lib)
    try:
        return citations.get_citation(conn, article_id, style)
    except KeyError:
        raise HTTPException(404, "Article not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        conn.close()


@app.get("/api/articles/{article_id}/pdf")
def get_pdf(article_id: int, lib: Library, request: Request, download: bool = False):
    """The stored PDF; with ?download=1 as a file to save, named after its authors, year and title."""
    conn = db.connect(lib)
    try:
        row = conn.execute("SELECT sha256, title, authors, year FROM articles WHERE id = ?", (article_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "Article not found")
        # A stored PDF never changes, so the browser may keep it and only ask whether it is still
        # the same file (a 304 instead of megabytes again). "private": never kept by a shared cache.
        headers = {"ETag": f'"{row["sha256"]}"', "Cache-Control": "private, no-cache"}
        if headers["ETag"] in request.headers.get("if-none-match", ""):
            return Response(status_code=304, headers=headers)
        if not pdf_path(conn, row["sha256"]).exists():
            raise HTTPException(404, "This web page is still being saved")
        name = citations.file_name({**dict(row), "authors": json.loads(row["authors"] or "[]")})
        return FileResponse(pdf_path(conn, row["sha256"]), media_type="application/pdf", headers=headers,
                            filename=name, content_disposition_type="attachment" if download else "inline")
    finally:
        conn.close()


@app.get("/api/articles/{article_id}/highlights")
def highlights(article_id: int, lib: Library, q: str = "", chunk: int | None = None):
    conn = db.connect(lib)
    try:
        _article(conn, article_id)
        return article_highlights(conn, article_id, q, chunk)
    finally:
        conn.close()


@app.get("/api/search")
def search(q: str, lib: Library, limit: int = 30):
    if not q.strip():
        return {"query": q, "terms": [], "results": [], "semantic_error": None}
    conn = db.connect(lib)
    try:
        return search_articles(conn, q, limit=limit)
    finally:
        conn.close()


def _annotations(conn, article_id: int) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM annotations WHERE article_id = ? ORDER BY page, id", (article_id,)
    ).fetchall()
    return [{**dict(r), "rects": json.loads(r["rects"])} for r in rows]


class AnnotationIn(BaseModel):
    rects: list[list[float]]
    quote: str = ""
    note: str = ""
    color: str = "green"


class AnnotationUpdate(BaseModel):
    note: str | None = None
    color: str | None = None


@app.post("/api/articles/{article_id}/annotations")
def create_annotation(article_id: int, ann: AnnotationIn, lib: Library, access: CurrentAccess):
    conn = db.connect(lib)
    try:
        _article(conn, article_id)
        try:
            return edits.add_annotation(conn, article_id, ann.rects, ann.quote, ann.note, ann.color,
                                        member=access.member)
        except ValueError as e:
            raise HTTPException(400, str(e))
    finally:
        conn.close()


def _own_annotation(conn, access: Access, annotation_id: int) -> None:
    """404 if there is no such annotation; 403 if it is another project member's."""
    row = conn.execute("SELECT member FROM annotations WHERE id = ?", (annotation_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "Annotation not found")
    if access.project_id is not None and row["member"] != access.username:
        raise HTTPException(403, f"This is {row['member'] or 'someone else'}'s annotation; only they can change it.")


@app.patch("/api/annotations/{annotation_id}")
def update_annotation(annotation_id: int, update: AnnotationUpdate, lib: Library, access: CurrentAccess):
    fields = update.model_dump(exclude_none=True)
    try:
        edits.check_length(fields.get("note"), edits.MAX_NOTE, "The note")
        edits.check_length(fields.get("color"), edits.MAX_COLOR, "The colour")
    except ValueError as e:
        raise HTTPException(400, str(e))
    conn = db.connect(lib)
    try:
        _own_annotation(conn, access, annotation_id)
        if fields:
            fields["updated_at"] = db.now()
            conn.execute(
                f"UPDATE annotations SET {', '.join(f'{k} = ?' for k in fields)} WHERE id = ?",
                (*fields.values(), annotation_id),
            )
            conn.commit()
            index_annotation(conn, annotation_id)
        row = conn.execute("SELECT * FROM annotations WHERE id = ?", (annotation_id,)).fetchone()
        return {**dict(row), "rects": json.loads(row["rects"])}
    finally:
        conn.close()


@app.delete("/api/annotations/{annotation_id}")
def delete_annotation(annotation_id: int, lib: Library, access: CurrentAccess):
    conn = db.connect(lib)
    try:
        _own_annotation(conn, access, annotation_id)
        edits.delete_annotation(conn, annotation_id)
        return {"deleted": annotation_id}
    finally:
        conn.close()


# ---------- history and trash ----------

@app.get("/api/history")
def history(lib: Library, limit: int = 50, via: str | None = None, before: str | None = None):
    """Recent changes to this library, newest first: who, how (web or Claude), what."""
    conn = db.connect(lib)
    try:
        return journal.steps(conn, min(limit, 200), via, before)
    finally:
        conn.close()


class UndoIn(BaseModel):
    force: bool = False  # also when some of it was changed again since


@app.post("/api/history/{step_id}/undo")
def undo_step(step_id: str, body: UndoIn, access: CurrentAccess):
    lib = access.library
    conn = db.connect(lib)
    try:
        try:
            result = journal.undo(conn, step_id, force=body.force, member=access.member,
                                  owner=access.role == "owner")
        except journal.UndoError as e:
            raise HTTPException(409, str(e)) from None
        result["changes"] = journal.describe(conn, step_id)
    finally:
        conn.close()
    worker.submit(lib, None)  # search vectors for what came back
    return result


@app.get("/api/trash")
def trash_items(lib: Library):
    return {"items": trash.items(lib), "keep_days": trash.KEEP_DAYS}


@app.post("/api/trash/{trash_id}/restore")
def restore_from_trash(trash_id: int, lib: Library):
    conn = db.connect(lib)
    try:
        try:
            result = trash.restore(conn, trash_id)
        except KeyError:
            raise HTTPException(404, "Not in the trash") from None
    finally:
        conn.close()
    worker.submit(lib, None)
    return result


@app.delete("/api/trash/{trash_id}")
def remove_from_trash(trash_id: int, access: CurrentAccess):
    """Remove one article from the trash for good (people only: the Claude connector can't). In a
    project: an owner, or whoever deleted it."""
    item = next((t for t in trash.items(access.library) if t["id"] == trash_id), None)
    if item is None:
        raise HTTPException(404, "Not in the trash")
    if not access.may_purge(item["trashed_by"]):
        raise HTTPException(403, "Only an owner of the project, or whoever deleted it, can remove it for good.")
    trash.purge(access.library, trash_id=trash_id)
    return {"removed": trash_id}


@app.post("/api/trash/empty")
def empty_trash(access: CurrentAccess):
    if not access.may_purge(None):
        raise HTTPException(403, "Only an owner of the project can empty its trash.")
    return {"removed": trash.purge(access.library, days=0)}


# ---------- shared projects ----------

def _projects_user(user: webauth.CurrentUser):
    if not projects.enabled_for(user["username"]):
        raise HTTPException(404, "Not found")
    return user


ProjectsUser = Annotated[sqlite3.Row, Depends(_projects_user)]


def _project_call(fn, *args):
    """Runs a projects.* function, turning its refusals into HTTP errors."""
    conn = accounts.connect()
    try:
        return fn(conn, *args)
    except projects.NotFound:
        raise HTTPException(404, "Project not found") from None
    except projects.NotAllowed as e:
        raise HTTPException(403, str(e)) from None
    except accounts.AccountError as e:
        raise HTTPException(400, str(e)) from None
    finally:
        conn.close()


class ProjectIn(BaseModel):
    name: str


class MemberIn(BaseModel):
    username: str
    role: Literal["owner", "member"] = "member"


class MemberUpdate(BaseModel):
    role: Literal["owner", "member"]


@app.get("/api/projects")
def list_projects(user: ProjectsUser):
    return _project_call(projects.for_user, user["id"])


@app.post("/api/projects")
def create_project(project: ProjectIn, user: ProjectsUser):
    project_id = _project_call(projects.create, user["id"], project.name)
    return _project_call(projects.get, user["id"], project_id)


@app.get("/api/projects/{project_id}")
def get_project(project_id: int, user: ProjectsUser):
    return {**_project_call(projects.get, user["id"], project_id),
            "members": _project_call(projects.members, user["id"], project_id)}


@app.patch("/api/projects/{project_id}")
def rename_project(project_id: int, project: ProjectIn, user: ProjectsUser):
    _project_call(projects.rename, user["id"], project_id, project.name)
    return _project_call(projects.get, user["id"], project_id)


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: int, user: ProjectsUser):
    _project_call(projects.delete, user["id"], project_id)
    worker.forget(projects.library_dir(project_id))
    return {"deleted": project_id}


@app.post("/api/projects/{project_id}/members")
def add_project_member(project_id: int, member: MemberIn, user: ProjectsUser):
    return _project_call(projects.add_member, user["id"], project_id, member.username, member.role)


@app.patch("/api/projects/{project_id}/members/{member_id}")
def change_project_member(project_id: int, member_id: int, update: MemberUpdate, user: ProjectsUser):
    _project_call(projects.set_role, user["id"], project_id, member_id, update.role)
    return _project_call(projects.members, user["id"], project_id)


@app.delete("/api/projects/{project_id}/members/{member_id}")
def remove_project_member(project_id: int, member_id: int, user: ProjectsUser):
    """An owner removes a member, or a member leaves (their own id)."""
    _project_call(projects.remove_member, user["id"], project_id, member_id)
    return {"removed": member_id}


class CopyIn(BaseModel):
    to_project: int | None = None  # None: into your own library
    ids: list[int] = []
    folder_ids: list[int] = []  # each with its subfolders and everything in them
    include_notes: bool = False  # also your own highlights and notes


@app.post("/api/copy")
def copy_articles(body: CopyIn, access: CurrentAccess, user: webauth.CurrentUser):
    """Copy articles and folders from this library (?project=…, or your own) into another one."""
    if body.to_project == access.project_id:
        raise HTTPException(400, "Choose another library to copy into.")
    if not body.ids and not body.folder_ids:
        raise HTTPException(400, "Nothing to copy.")
    target = open_library(user, body.to_project)
    src, dest = db.connect(access.library), db.connect(target.library)
    try:
        result = copying.copy(copying.Side(src, access.member), copying.Side(dest, target.member),
                              body.ids, body.folder_ids, body.include_notes,
                              room=storage.for_library(target.library))
    except KeyError:
        raise HTTPException(404, "Article or folder not found") from None
    finally:
        src.close()
        dest.close()
    worker.submit(target.library, None)  # vectors for the copied highlights and notes, in the background
    return result.as_dict()


async def _connector(scope, receive, send):
    await connector(scope, receive, send)


# Last, so the routes above take precedence: everything else goes to the connector.
app.mount("/", _connector)

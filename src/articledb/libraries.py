"""Every user has a library of their own: a folder under data/users/ holding that user's
library.db and pdfs/. Shared projects have one each under data/projects/ (see projects.py).
Nothing is shared between libraries, so a connection to one library can never return another
library's articles."""

import os
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

from . import config

USER_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


def check_username(user: str) -> str:
    user = (user or "").strip().lower()
    if not USER_RE.match(user):
        raise ValueError(
            f"Invalid user name {user!r}: use 1-64 lowercase letters, digits, '.', '_' or '-', "
            "starting with a letter or digit."
        )
    return user


def library_dir(user: str) -> Path:
    return config.USERS_DIR / check_username(user)


def all_libraries() -> list[Path]:
    """Every user's library, then every project's."""
    from .projects import all_libraries as project_libraries

    users = sorted(p for p in config.USERS_DIR.iterdir() if (p / "library.db").exists()) \
        if config.USERS_DIR.is_dir() else []
    return users + project_libraries()


def legacy_library() -> Path | None:
    """The single-user library of earlier versions (data/library.db), if it is still there."""
    return config.DATA_DIR if (config.DATA_DIR / "library.db").exists() else None


def require_no_legacy() -> None:
    if legacy_library():
        raise RuntimeError(
            f"Found a single-user library in {config.DATA_DIR}. Move it into a user's library first:\n"
            "    articledb migrate --user <name>"
        )


def migrate_legacy(user: str) -> Path:
    """Move data/library.db and data/pdfs/ into data/users/<user>/."""
    src = legacy_library()
    if src is None:
        raise RuntimeError(f"No single-user library found in {config.DATA_DIR}")
    dest = library_dir(user)
    if (dest / "library.db").exists():
        raise RuntimeError(f"{dest} already holds a library; not overwriting it")
    # Fold the write-ahead log into the main file, so the library is one self-contained file.
    conn = sqlite3.connect(src / "library.db", timeout=2)
    try:
        conn.execute("BEGIN EXCLUSIVE")  # fails while another process (web UI, Claude) has it open for writing
        conn.rollback()
        busy, _, _ = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    except sqlite3.OperationalError:
        busy = 1
    finally:
        conn.close()
    if busy:
        raise RuntimeError(
            "The library is in use. Stop `articledb serve` and quit Claude Desktop, then try again."
        )
    dest.mkdir(parents=True, exist_ok=True)
    for name in ("library.db-wal", "library.db-shm"):
        (src / name).unlink(missing_ok=True)
    shutil.move(src / "library.db", dest / "library.db")
    if (src / "pdfs").is_dir():
        shutil.move(src / "pdfs", dest / "pdfs")
    return dest


def usage(user: str) -> dict:
    """How many articles a user's library holds and how much disk it takes (not what is in it)."""
    return library_usage(library_dir(user))


def library_usage(lib: Path) -> dict:
    if not (lib / "library.db").exists():
        return {"articles": 0, "bytes": 0}
    conn = sqlite3.connect(f"file:{lib / 'library.db'}?mode=ro", uri=True)
    try:
        (articles,) = conn.execute("SELECT COUNT(*) FROM articles").fetchone()
    finally:
        conn.close()
    return {"articles": articles, "bytes": sum(f.stat().st_size for f in lib.rglob("*") if f.is_file())}


def set_aside_unknown() -> list[tuple[Path, Path]]:
    """After a restore: moves every library that no account or project in accounts.db belongs to out of the
    way, to data/set-aside/<time>/. They were made after the day of the backup. Left where they are, the
    next account or project with the same name or number would open them. Returns [(from, to)]."""
    from datetime import UTC, datetime

    from . import accounts

    conn = accounts.connect()
    try:
        known = {config.USERS_DIR: {r[0] for r in conn.execute("SELECT username FROM users")},
                 config.PROJECTS_DIR: {str(r[0]) for r in conn.execute("SELECT id FROM projects")}}
    finally:
        conn.close()
    if not known[config.USERS_DIR]:
        raise RuntimeError("accounts.db has no accounts, so nothing was moved. Was it restored?")
    aside = config.DATA_DIR / "set-aside" / f"{datetime.now(UTC):%Y%m%d-%H%M%S}"
    moved = []
    for root, names in known.items():
        for folder in sorted(root.iterdir()) if root.is_dir() else []:
            if folder.is_dir() and folder.name not in names:
                target = aside / root.name / folder.name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(folder, target)
                moved.append((folder, target))
    return moved


FILE_DIRS = ("pdfs", "web", "trash/pdfs", "trash/web")  # what a library's database refers to
MISSING_LIST = "missing-files.txt"


def snapshot_with_files(dest: Path, attempts: int = 3) -> list[Path]:
    """A backup of everything as it was at one moment: the databases (as `snapshot`) and, next to
    them, links to every PDF and saved page they refer to (hard links: no extra space, and they stay
    even if the library deletes the file meanwhile). Checked: every file a database refers to is
    there. If an article was deleted between the two steps it is tried again. Files that are missing
    from the library itself are listed in missing-files.txt (and on stderr) rather than stopping the
    backup. `dest` must not exist yet or be empty; it is on the same disk as the data, for the links."""
    if dest.exists() and any(dest.iterdir()):
        raise RuntimeError(f"{dest} is not empty")
    for attempt in range(attempts):
        if dest.exists():
            shutil.rmtree(dest)
        copies = snapshot(dest)
        for lib in all_libraries():
            _link_files(lib, dest)
        missing = [m for c in copies if c.name == "library.db" for m in _missing(c, dest)]
        if not missing:
            return copies
    (dest / MISSING_LIST).write_text("\n".join(missing) + "\n")
    import sys

    print(f"Backup: {len(missing)} files the databases refer to are missing from the library: "
          + "; ".join(missing[:10]), file=sys.stderr)
    return copies


def _link_files(lib: Path, dest: Path) -> None:
    for sub in FILE_DIRS:
        root = lib / sub
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            target = dest / f.relative_to(config.DATA_DIR)
            try:
                if not f.is_file():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(f, target)
                except FileExistsError:
                    pass
                except OSError as e:
                    if isinstance(e, FileNotFoundError):
                        raise
                    shutil.copy2(f, target)  # another disk: copy instead
            except FileNotFoundError:
                continue  # deleted meanwhile; the check below decides whether that matters


def _missing(copy: Path, dest: Path) -> list[str]:
    """The files the database copy at `copy` refers to that are not next to it."""
    folder = copy.parent
    with closing(sqlite3.connect(f"file:{copy}?mode=ro", uri=True)) as conn:
        rows = conn.execute("SELECT sha256, web_id, status FROM articles").fetchall()
    out = []
    for sha, web_id, status in rows:
        if not sha.startswith("web:") and not (folder / "pdfs" / f"{sha}.pdf").exists():
            out.append((folder / "pdfs" / f"{sha}.pdf").relative_to(dest).as_posix())
        if web_id and status == "ready" and not (folder / "web" / web_id).is_dir():
            out.append((folder / "web" / web_id).relative_to(dest).as_posix())
    return out


def snapshot(dest: Path) -> list[Path]:
    """Consistent copies of the accounts database and every library database (users' and projects'), taken while the server
    keeps running, at the same paths under `dest`. (PDFs never change once stored; copy them as they are.)"""
    sources = [config.DATA_DIR / "accounts.db", *(lib / "library.db" for lib in all_libraries()),
               *(lib / "trash" / "library.db" for lib in all_libraries())]
    copies = []
    for src in sources:
        if not src.exists():
            continue
        target = dest / src.relative_to(config.DATA_DIR)
        target.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(src, timeout=30)) as s, closing(sqlite3.connect(target)) as t:
            s.backup(t)
        copies.append(target)
    return copies

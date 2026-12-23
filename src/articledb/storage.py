"""How much space an account may use, and how much is left.

An account's storage is its own library plus the shared projects it pays for: those it created, as
long as it is still an owner (else the project's longest-standing owner takes over). Trash counts too. A
file that is in several of these, such as an article copied into a project, is on the disk once and counted once.
The limit is set per account on the Admin page; without one, ARTICLEDB_QUOTA_GB applies to everyone."""

import os
import sqlite3
from pathlib import Path

from . import accounts, config, libraries, projects

GB = 1_000_000_000


class StorageFull(ValueError):
    """There is no room for this. The message is written for the user."""


def limit_bytes(user: sqlite3.Row | dict) -> int | None:
    """The account's limit; None: no limit. In the accounts table NULL is the default and 0 no limit."""
    gb = config.QUOTA_GB if user["quota_gb"] is None else user["quota_gb"]
    return int(gb * GB) if gb else None


def payer(conn: sqlite3.Connection, project_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT u.* FROM project_members m JOIN users u ON u.id = m.user_id JOIN projects p ON p.id = m.project_id
           WHERE m.project_id = ? AND m.role = 'owner'
           ORDER BY u.id = p.created_by DESC, m.added_at, u.id LIMIT 1""", (project_id,)).fetchone()


def _owned_by(conn: sqlite3.Connection, user: sqlite3.Row | dict) -> list[Path]:
    out = [libraries.library_dir(user["username"])]
    for (project_id,) in conn.execute("SELECT project_id FROM project_members WHERE user_id = ? AND role = 'owner'",
                                      (user["id"],)).fetchall():
        if payer(conn, project_id)["id"] == user["id"]:
            out.append(projects.library_dir(project_id))
    return out


def _files(folder: Path):
    """(inode, size) of every file below `folder`; files that vanish meanwhile are left out."""
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return
    for e in entries:
        try:
            if e.is_dir(follow_symlinks=False):
                yield from _files(Path(e.path))
            else:
                st = e.stat(follow_symlinks=False)
                yield (st.st_dev, st.st_ino), st.st_size
        except OSError:
            continue


class Room:
    """What is left of an account's storage. Counted once; `take` keeps it up to date while adding."""

    def __init__(self, folders: list[Path], limit: int | None):
        self.limit = limit
        self.files = {inode: size for folder in folders for inode, size in _files(folder)}
        self.used = sum(self.files.values())

    def take(self, size: int) -> None:
        """Counts `size` more bytes, or raises StorageFull and counts nothing."""
        if self.limit is not None and self.used + size > self.limit:
            raise StorageFull(f"there is no room for it: {self.used / GB:.1f} GB of {self.limit / GB:g} GB is in use")
        self.used += size

    def take_link(self, path: Path) -> None:
        """Counts an existing file that is about to be hard-linked: free if the account has it already."""
        try:
            st = path.stat()
        except OSError:
            return
        if (st.st_dev, st.st_ino) not in self.files:
            self.take(st.st_size)
            self.files[(st.st_dev, st.st_ino)] = st.st_size


def for_user(user: sqlite3.Row | dict) -> Room:
    conn = accounts.connect()
    try:
        folders = _owned_by(conn, user)
    finally:
        conn.close()
    return Room(folders, limit_bytes(user))


def for_library(library: Path) -> Room:
    """The room there is in a library: that of the user it belongs to, or who pays for the project."""
    conn = accounts.connect()
    try:
        if library.parent == config.PROJECTS_DIR:
            user = payer(conn, int(library.name))
        else:
            user = accounts.user_by_name(conn, library.name)
    finally:
        conn.close()
    return for_user(user) if user is not None else Room([], None)


def describe(room: Room) -> str:
    used = f"{room.used / GB:.1f} GB"
    return f"{used} of {room.limit / GB:g} GB used" if room.limit is not None else f"{used} used"

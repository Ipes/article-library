"""Shared project libraries: a library that several accounts work in together.

A project's library is an ordinary library (projects/<id>/library.db and pdfs/), so everything a
personal library does works in it too. Who may open it is kept in accounts.db: a project has members,
and every member is an owner or a member. Personal libraries are never shared; people copy articles
into a project.

Owners manage the members, rename and delete the project, and can remove any article. Members add,
file, highlight, annotate and edit articles, and remove the articles they added themselves.
"""

import shutil
import sqlite3
from pathlib import Path

from . import config, db
from .accounts import AccountError

ROLES = ("owner", "member")
MAX_NAME = 80


class NotFound(LookupError):
    """No such project, or the user isn't a member (the two look the same from outside)."""


class NotAllowed(PermissionError):
    """The user is a member, but their role doesn't allow this."""


def enabled_for(username: str) -> bool:
    """Whether this account can use projects (while the feature is being tried out)."""
    return "*" in config.PROJECTS_USERS or username.lower() in config.PROJECTS_USERS


def library_dir(project_id: int) -> Path:
    return config.PROJECTS_DIR / str(int(project_id))


def all_libraries() -> list[Path]:
    if not config.PROJECTS_DIR.is_dir():
        return []
    return sorted((p for p in config.PROJECTS_DIR.iterdir() if p.name.isdigit() and (p / "library.db").exists()),
                  key=lambda p: int(p.name))


def _name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise AccountError("Give the project a name.")
    if len(name) > MAX_NAME:
        raise AccountError(f"Use a name of at most {MAX_NAME} characters.")
    return name


def role(conn: sqlite3.Connection, user_id: int, project_id: int) -> str:
    """The user's role in the project. NotFound if there is no such project or they aren't in it."""
    row = conn.execute(
        "SELECT role FROM project_members WHERE project_id = ? AND user_id = ?", (project_id, user_id)
    ).fetchone()
    if row is None:
        raise NotFound(project_id)
    return row["role"]


def _require_owner(conn: sqlite3.Connection, user_id: int, project_id: int) -> None:
    if role(conn, user_id, project_id) != "owner":
        raise NotAllowed("Only an owner of the project can do this.")


def get(conn: sqlite3.Connection, user_id: int, project_id: int) -> dict:
    """The project as the user sees it (with their role)."""
    my_role = role(conn, user_id, project_id)
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
    return {**dict(row), "role": my_role}


def for_user(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    """The projects the user is in, by name."""
    rows = conn.execute(
        """SELECT p.*, m.role, (SELECT COUNT(*) FROM project_members x WHERE x.project_id = p.id) AS member_count
           FROM projects p JOIN project_members m ON m.project_id = p.id AND m.user_id = ?
           ORDER BY p.name COLLATE NOCASE, p.id""", (user_id,)).fetchall()
    return [dict(r) for r in rows]


def create(conn: sqlite3.Connection, owner_id: int, name: str) -> int:
    name = _name(name)
    # The number is also the folder's name. Never one that has a folder already: after an older accounts.db
    # was put back, that folder can be a newer project's, with other people's articles in it.
    folders = [int(p.name) for p in config.PROJECTS_DIR.iterdir() if p.name.isdecimal()] \
        if config.PROJECTS_DIR.is_dir() else []
    with conn:
        project_id = conn.execute(
            """INSERT INTO projects(id, name, created_by, created_at) VALUES
               (MAX(?, COALESCE((SELECT seq FROM sqlite_sequence WHERE name = 'projects'), 0)) + 1, ?, ?, ?)""",
            (max(folders, default=0), name, owner_id, db.now()),
        ).lastrowid
        conn.execute(
            "INSERT INTO project_members(project_id, user_id, role, added_at) VALUES (?, ?, 'owner', ?)",
            (project_id, owner_id, db.now()),
        )
    db.init_db(library_dir(project_id))
    return project_id


def rename(conn: sqlite3.Connection, user_id: int, project_id: int, name: str) -> None:
    _require_owner(conn, user_id, project_id)
    name = _name(name)
    with conn:
        conn.execute("UPDATE projects SET name = ? WHERE id = ?", (name, project_id))


def delete(conn: sqlite3.Connection, user_id: int, project_id: int) -> None:
    """Removes the project and its library (articles, highlights, notes) for every member."""
    _require_owner(conn, user_id, project_id)
    with conn:
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))  # members go with it
    shutil.rmtree(library_dir(project_id), ignore_errors=True)


def members(conn: sqlite3.Connection, user_id: int, project_id: int) -> list[dict]:
    role(conn, user_id, project_id)  # members can see who else is in the project
    rows = conn.execute(
        """SELECT u.id AS user_id, u.username, u.disabled, m.role, m.added_at
           FROM project_members m JOIN users u ON u.id = m.user_id
           WHERE m.project_id = ? ORDER BY m.role = 'member', u.username""", (project_id,)).fetchall()
    return [dict(r) for r in rows]


def add_member(conn: sqlite3.Connection, user_id: int, project_id: int, username: str, new_role: str = "member") -> dict:
    """Adds an existing account to the project. Accounts are made by an administrator."""
    _require_owner(conn, user_id, project_id)
    if new_role not in ROLES:
        raise AccountError(f"Unknown role {new_role!r}.")
    username = (username or "").strip().lower()
    user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if user is None:
        raise AccountError(f"There is no account named {username}. An administrator can make one.")
    if user["disabled"]:
        raise AccountError(f"The account {username} is disabled.")
    if not enabled_for(user["username"]):
        raise AccountError(f"{user['username']} can't use projects yet (they are being tried out by a few accounts).")
    if conn.execute("SELECT 1 FROM project_members WHERE project_id = ? AND user_id = ?",
                    (project_id, user["id"])).fetchone():
        raise AccountError(f"{user['username']} is already in this project.")
    with conn:
        conn.execute(
            "INSERT INTO project_members(project_id, user_id, role, added_at) VALUES (?, ?, ?, ?)",
            (project_id, user["id"], new_role, db.now()),
        )
    return {"user_id": user["id"], "username": user["username"], "role": new_role}


def _owners(conn: sqlite3.Connection, project_id: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM project_members WHERE project_id = ? AND role = 'owner'",
                        (project_id,)).fetchone()[0]


def set_role(conn: sqlite3.Connection, user_id: int, project_id: int, member_id: int, new_role: str) -> None:
    _require_owner(conn, user_id, project_id)
    if new_role not in ROLES:
        raise AccountError(f"Unknown role {new_role!r}.")
    current = role(conn, member_id, project_id)
    if current == "owner" and new_role != "owner" and _owners(conn, project_id) == 1:
        raise AccountError("A project needs an owner. Make someone else an owner first.")
    with conn:
        conn.execute("UPDATE project_members SET role = ? WHERE project_id = ? AND user_id = ?",
                     (new_role, project_id, member_id))


def remove_member(conn: sqlite3.Connection, user_id: int, project_id: int, member_id: int) -> None:
    """An owner removes someone, or a member leaves (member_id == user_id). What they added, their
    highlights and their notes stay in the project."""
    if member_id != user_id:
        _require_owner(conn, user_id, project_id)
    current = role(conn, member_id, project_id)
    if current == "owner" and _owners(conn, project_id) == 1:
        raise AccountError("A project needs an owner. Make someone else an owner first, "
                           "or delete the project.")
    with conn:
        conn.execute("DELETE FROM project_members WHERE project_id = ? AND user_id = ?", (project_id, member_id))


def overview(conn: sqlite3.Connection) -> list[dict]:
    """Every project with its owners and number of members, for the admin page. Not its name: like a
    library's contents, that is for its members only."""
    rows = conn.execute(
        """SELECT p.id, p.created_at,
                  (SELECT group_concat(u.username, ', ') FROM project_members m JOIN users u ON u.id = m.user_id
                   WHERE m.project_id = p.id AND m.role = 'owner') AS owners,
                  (SELECT COUNT(*) FROM project_members m WHERE m.project_id = p.id) AS member_count
           FROM projects p ORDER BY p.id""").fetchall()
    return [dict(r) for r in rows]

"""User accounts, sign-in links, sessions and the Claude connector's OAuth grants, kept in
data/accounts.db (separate from the libraries). Passwords are stored as scrypt hashes; links and session tokens only as SHA-256
hashes, so a copy of this database can't be used to sign in."""

import base64
import hashlib
import hmac
import logging
import secrets
import sqlite3
import threading
import time
from collections import deque
from datetime import UTC, datetime, timedelta

from . import config, db, libraries

log = logging.getLogger("articledb.accounts")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY,
    username      TEXT UNIQUE NOT NULL,  -- also the name of the user's library folder
    password_hash TEXT,                  -- NULL until the user has accepted their invite
    is_admin      INTEGER NOT NULL DEFAULT 0,
    disabled      INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT,
    last_login_at TEXT,
    quota_gb      REAL                   -- storage limit; NULL: the server's default, 0: none (storage.py)
);

-- Sign-in links: an invite for a new user, or a password reset for an existing one.
CREATE TABLE IF NOT EXISTS invites (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at  TEXT,
    expires_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash  TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at  TEXT,
    expires_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);

-- OAuth for the Claude connector (see oauth.py).
CREATE TABLE IF NOT EXISTS oauth_clients (
    client_id   TEXT PRIMARY KEY,
    info        TEXT NOT NULL,         -- OAuthClientInformationFull as JSON
    created_at  TEXT,
    last_granted_at TEXT               -- NULL while no user has approved this client
);
-- Authorization requests waiting for the user to sign in and approve them.
CREATE TABLE IF NOT EXISTS oauth_requests (
    id_hash     TEXT PRIMARY KEY,
    client_id   TEXT NOT NULL,
    params      TEXT NOT NULL,         -- AuthorizationParams as JSON
    expires_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_codes (
    code_hash   TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    data        TEXT NOT NULL,         -- AuthorizationCode (without the code) as JSON
    expires_at  REAL NOT NULL
);
-- Access and refresh tokens. A grant is one approval; refreshing replaces its tokens.
CREATE TABLE IF NOT EXISTS oauth_tokens (
    token_hash  TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,         -- access | refresh
    grant_id    TEXT NOT NULL,
    client_id   TEXT NOT NULL,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    scopes      TEXT NOT NULL,         -- JSON list
    resource    TEXT,
    expires_at  INTEGER NOT NULL,
    granted_at  TEXT
);
CREATE INDEX IF NOT EXISTS oauth_tokens_grant ON oauth_tokens(grant_id);
CREATE INDEX IF NOT EXISTS oauth_tokens_user ON oauth_tokens(user_id);

-- Capture tokens: let a Shortcut save web pages into one user's library, and do nothing else.
CREATE TABLE IF NOT EXISTS capture_tokens (
    id           INTEGER PRIMARY KEY,
    token_hash   TEXT UNIQUE NOT NULL,
    user_id      INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    created_at   TEXT,
    last_used_at TEXT
);
CREATE INDEX IF NOT EXISTS capture_tokens_user ON capture_tokens(user_id);

-- Shared project libraries (see projects.py). AUTOINCREMENT: a deleted project's number, which is
-- also its folder name, is never given to a new project.
CREATE TABLE IF NOT EXISTS projects (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    created_by  INTEGER REFERENCES users(id),
    created_at  TEXT
);
CREATE TABLE IF NOT EXISTS project_members (
    project_id  INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    role        TEXT NOT NULL DEFAULT 'member',  -- owner | member
    added_at    TEXT,
    PRIMARY KEY (project_id, user_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS project_members_user ON project_members(user_id);
"""

MIN_PASSWORD = 10
MAX_PASSWORD = 1000
INVITE_DAYS = 7
SESSION_DAYS = 30
UNUSED_CLIENT_DAYS = 1  # a client registration nobody approved within a day is removed
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


class AccountError(ValueError):
    """A request the user can fix (name taken, password too short, link expired, ...)."""


class WrongPassword(AccountError):
    pass


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DATA_DIR / "accounts.db", timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    return conn


def init() -> None:
    conn = connect()
    try:
        conn.executescript(SCHEMA)
        if "last_granted_at" not in {r[1] for r in conn.execute("PRAGMA table_info(oauth_clients)")}:
            try:
                with conn:  # clients with tokens were approved; the others count from now
                    conn.execute("ALTER TABLE oauth_clients ADD COLUMN last_granted_at TEXT")
                    conn.execute("""UPDATE oauth_clients SET last_granted_at =
                                    (SELECT MAX(granted_at) FROM oauth_tokens t WHERE t.client_id = oauth_clients.client_id)""")
            except sqlite3.OperationalError as e:  # another process migrated first
                if "duplicate column" not in str(e):
                    raise
        if "quota_gb" not in {r[1] for r in conn.execute("PRAGMA table_info(users)")}:
            try:
                conn.execute("ALTER TABLE users ADD COLUMN quota_gb REAL")
            except sqlite3.OperationalError as e:
                if "duplicate column" not in str(e):
                    raise
    finally:
        conn.close()


def cleanup() -> dict[str, int]:
    """Removes what can no longer be used: expired sessions, OAuth requests, codes and tokens, and
    client registrations that never got a user's approval. Returns how many of each were removed."""
    now, cutoff = time.time(), (datetime.now(UTC) - timedelta(days=UNUSED_CLIENT_DAYS)).isoformat(timespec="seconds")
    conn = connect()
    try:
        with conn:
            removed = {
                "sessions": conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (db.now(),)).rowcount,
                "authorization requests": conn.execute(
                    "DELETE FROM oauth_requests WHERE expires_at <= ?", (now,)).rowcount,
                "authorization codes": conn.execute("DELETE FROM oauth_codes WHERE expires_at <= ?", (now,)).rowcount,
                "tokens": conn.execute("DELETE FROM oauth_tokens WHERE expires_at <= ?", (now,)).rowcount,
                "unused clients": conn.execute(
                    "DELETE FROM oauth_clients WHERE last_granted_at IS NULL AND created_at <= ?", (cutoff,)).rowcount,
            }
        _give_back_space(conn)
        return removed
    finally:
        conn.close()


def _give_back_space(conn: sqlite3.Connection, at_least: int = 1_000_000) -> None:
    """Deleting rows leaves the file as large as it was, on the disk and in every backup: shrink it."""
    free = conn.execute("PRAGMA freelist_count").fetchone()[0] * conn.execute("PRAGMA page_size").fetchone()[0]
    if free < at_least:
        return
    try:
        conn.execute("VACUUM")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except sqlite3.OperationalError as e:  # in use: the next cleanup tries again
        log.warning("Could not shrink accounts.db: %s", e)


def _later(**delta) -> str:
    return (datetime.now(UTC) + timedelta(**delta)).isoformat(timespec="seconds")


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


# ---------- passwords ----------

def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    b64 = lambda b: base64.b64encode(b).decode()
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${b64(salt)}${b64(key)}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    _, n, r, p, salt, key = stored.split("$")
    key = base64.b64decode(key)
    test = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=int(n), r=int(r), p=int(p), dklen=len(key))
    return hmac.compare_digest(test, key)


_DUMMY_HASH = hash_password(secrets.token_hex(8))  # checked for unknown names, so they take as long


def check_password_rules(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(password) > MAX_PASSWORD:
        raise AccountError(f"Use a password of at most {MAX_PASSWORD} characters.")


# ---------- users ----------

def user_by_name(conn: sqlite3.Connection, username: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM users WHERE username = ?", (username.strip().lower(),)).fetchone()


def create_user(conn: sqlite3.Connection, username: str, is_admin: bool = False) -> sqlite3.Row:
    try:
        username = libraries.check_username(username)
    except ValueError as e:
        raise AccountError(str(e)) from None
    if user_by_name(conn, username):
        raise AccountError(f"There is already an account named {username}.")
    conn.execute(
        "INSERT INTO users(username, is_admin, created_at) VALUES (?, ?, ?)", (username, int(is_admin), db.now())
    )
    conn.commit()
    return user_by_name(conn, username)


def list_users(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """SELECT u.*, (SELECT MAX(expires_at) FROM invites i WHERE i.user_id = u.id) AS invite_expires
           FROM users u ORDER BY u.username"""
    ).fetchall()
    return [dict(r) for r in rows]


def set_disabled(conn: sqlite3.Connection, user_id: int, disabled: bool) -> None:
    with conn:
        conn.execute("UPDATE users SET disabled = ? WHERE id = ?", (int(disabled), user_id))
        if disabled:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM invites WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM oauth_tokens WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM oauth_codes WHERE user_id = ?", (user_id,))
            conn.execute("DELETE FROM capture_tokens WHERE user_id = ?", (user_id,))


def set_quota(conn: sqlite3.Connection, user_id: int, gb: float | None) -> None:
    """The account's storage limit in GB. None: the server's default; 0: no limit."""
    if gb is not None and not 0 <= gb <= 100_000:
        raise AccountError("Give the storage limit in GB, for example 30.")
    with conn:
        conn.execute("UPDATE users SET quota_gb = ? WHERE id = ?", (gb, user_id))


def sign_out_everywhere(conn: sqlite3.Connection, user_id: int | None, keep_session: str | None = None,
                        apps: bool = True) -> None:
    """End a user's sessions (but `keep_session`, a session token), and with `apps` also disconnect
    Claude and other connected apps and revoke the capture tokens. user_id None: everyone (after a
    restore, so an older accounts.db can't bring back what was revoked since)."""
    who, args = ("user_id = ?", (user_id,)) if user_id is not None else ("1", ())
    with conn:
        if keep_session:
            conn.execute(f"DELETE FROM sessions WHERE {who} AND token_hash != ?", (*args, _token_hash(keep_session)))
        else:
            conn.execute(f"DELETE FROM sessions WHERE {who}", args)
        if apps:
            conn.execute(f"DELETE FROM oauth_tokens WHERE {who}", args)
            conn.execute(f"DELETE FROM oauth_codes WHERE {who}", args)
            conn.execute(f"DELETE FROM capture_tokens WHERE {who}", args)
        if user_id is None:
            conn.execute("DELETE FROM invites")  # sign-in links issued before the backup
            conn.execute("DELETE FROM oauth_requests")


def change_password(conn: sqlite3.Connection, user_id: int, current: str, new: str,
                    keep_session: str | None = None) -> None:
    """Also signs out everywhere else (the session `keep_session` stays)."""
    row = conn.execute("SELECT password_hash FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None or not verify_password(current, row["password_hash"]):
        raise WrongPassword("Your current password is not correct.")
    check_password_rules(new)
    with conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(new), user_id))
    sign_out_everywhere(conn, user_id, keep_session=keep_session, apps=False)


# ---------- sign-in links ----------

def create_invite(conn: sqlite3.Connection, user_id: int) -> str:
    """A link token that lets the user (re)set their password. Replaces earlier links."""
    token = secrets.token_urlsafe(32)
    with conn:
        conn.execute("DELETE FROM invites WHERE user_id = ?", (user_id,))
        conn.execute(
            "INSERT INTO invites(token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (_token_hash(token), user_id, db.now(), _later(days=INVITE_DAYS)),
        )
    return token


def invite_url(token: str) -> str:
    return f"{config.PUBLIC_URL}/invite/{token}"


def invite_user(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT u.* FROM invites i JOIN users u ON u.id = i.user_id
           WHERE i.token_hash = ? AND i.expires_at > ? AND u.disabled = 0""",
        (_token_hash(token), db.now()),
    ).fetchone()


def accept_invite(conn: sqlite3.Connection, token: str, password: str) -> sqlite3.Row:
    user = invite_user(conn, token)
    if user is None:
        raise AccountError("This link has expired or was already used. Ask your administrator for a new one.")
    check_password_rules(password)
    with conn:
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(password), user["id"]))
        conn.execute("DELETE FROM invites WHERE user_id = ?", (user["id"],))
    sign_out_everywhere(conn, user["id"])  # a reset signs out everywhere and disconnects apps
    db.init_db(libraries.library_dir(user["username"]))
    return user


# ---------- sign-in and sessions ----------

def authenticate(conn: sqlite3.Connection, username: str, password: str) -> sqlite3.Row | None:
    if len(password) > MAX_PASSWORD:
        return None
    user = user_by_name(conn, username)
    ok = verify_password(password, user["password_hash"] if user else _DUMMY_HASH)
    if not ok or user is None or user["disabled"] or not user["password_hash"]:
        return None
    return user


def create_session(conn: sqlite3.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    with conn:
        conn.execute("DELETE FROM sessions WHERE expires_at <= ?", (db.now(),))
        conn.execute(
            "INSERT INTO sessions(token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (_token_hash(token), user_id, db.now(), _later(days=SESSION_DAYS)),
        )
        conn.execute("UPDATE users SET last_login_at = ? WHERE id = ?", (db.now(), user_id))
    return token


def session_user(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
           WHERE s.token_hash = ? AND s.expires_at > ? AND u.disabled = 0""",
        (_token_hash(token), db.now()),
    ).fetchone()


def end_session(conn: sqlite3.Connection, token: str) -> None:
    with conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))


# ---------- capture tokens ----------

CAPTURE_PREFIX = "adbc_"  # recognisable in a Shortcut, and by secret scanners
MAX_CAPTURE_TOKENS = 10


def create_capture_token(conn: sqlite3.Connection, user_id: int, name: str) -> str:
    """A new token for saving web pages into this user's library. Only its hash is stored, so it
    is shown once."""
    name = " ".join(name.split())[:60] or "Shortcut"
    if conn.execute("SELECT COUNT(*) FROM capture_tokens WHERE user_id = ?", (user_id,)).fetchone()[0] \
            >= MAX_CAPTURE_TOKENS:
        raise AccountError(f"You have {MAX_CAPTURE_TOKENS} tokens already. Revoke one you no longer use first.")
    token = CAPTURE_PREFIX + secrets.token_urlsafe(32)
    with conn:
        conn.execute(
            "INSERT INTO capture_tokens(token_hash, user_id, name, created_at) VALUES (?, ?, ?, ?)",
            (_token_hash(token), user_id, name, db.now()),
        )
    return token


def capture_tokens(conn: sqlite3.Connection, user_id: int) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, name, created_at, last_used_at FROM capture_tokens WHERE user_id = ? ORDER BY id", (user_id,))]


def revoke_capture_token(conn: sqlite3.Connection, user_id: int, token_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM capture_tokens WHERE id = ? AND user_id = ?", (token_id, user_id))


def capture_token_user(conn: sqlite3.Connection, token: str) -> sqlite3.Row | None:
    """The user a capture token belongs to (None if it is unknown, revoked or the user is disabled)."""
    if not token.startswith(CAPTURE_PREFIX):
        return None
    th = _token_hash(token)
    user = conn.execute(
        """SELECT u.* FROM capture_tokens t JOIN users u ON u.id = t.user_id
           WHERE t.token_hash = ? AND u.disabled = 0""", (th,)).fetchone()
    if user is not None:
        with conn:
            conn.execute("UPDATE capture_tokens SET last_used_at = ? WHERE token_hash = ?", (db.now(), th))
    return user


class Throttle:
    """Counts events per key ("what:who") within the last `window` seconds and says how long to wait once
    there were as many as the limit for that kind of key. Kept in memory: a key is only stored when
    something is counted for it, forgotten when the window has passed, and there are never more than
    MAX_KEYS, so strangers can't fill the memory with made-up names."""

    MAX_KEYS = 20_000

    def __init__(self, window: int, limits: dict[str, int], default: int = 5):
        self.window, self.limits, self.default = window, limits, default
        self.events: dict[str, deque[float]] = {}
        self.lock = threading.Lock()

    def _limit(self, key: str) -> int:
        return self.limits.get(key.partition(":")[0], self.default)

    def _recent(self, key: str, now: float) -> deque[float]:
        times = self.events.get(key)
        if times is None:
            return deque()
        while times and times[0] <= now - self.window:
            times.popleft()
        if not times:
            del self.events[key]
        return times

    def _make_room(self, now: float) -> None:
        if len(self.events) < self.MAX_KEYS:
            return
        for key in list(self.events):
            self._recent(key, now)
        if len(self.events) >= self.MAX_KEYS:  # still full: the longest quiet ones go, a tenth at a time
            # Those that are being refused stay longest, or flooding would be a way to be let in again.
            quiet = sorted(self.events, key=lambda k: (len(self.events[k]) >= self._limit(k), self.events[k][-1]))
            for key in quiet[:max(1, self.MAX_KEYS // 10)]:
                del self.events[key]

    def _wait(self, keys: tuple[str, ...], now: float) -> int:
        waits = [times[0] + self.window - now for k in keys if len(times := self._recent(k, now)) >= self._limit(k)]
        return int(max(waits)) + 1 if waits else 0

    def _count(self, keys: tuple[str, ...], now: float) -> None:
        for k in keys:
            self._recent(k, now)
            if k not in self.events:
                self._make_room(now)
            self.events.setdefault(k, deque()).append(now)

    def take(self, *keys: str) -> int:
        """0 when an attempt is allowed, which then counts at once; else the seconds until it will be.
        In one go, so many attempts at the same moment can't all pass before the first is counted."""
        now = time.monotonic()
        with self.lock:
            wait = self._wait(keys, now)
            if not wait:
                self._count(keys, now)
            return wait

    def give_back(self, *keys: str) -> None:
        """The attempt just taken was not a failure after all."""
        with self.lock:
            for k in keys:
                if times := self.events.get(k):
                    times.pop()
                    if not times:
                        del self.events[k]

    def wait_seconds(self, *keys: str) -> int:
        """As `take`, without making an attempt."""
        with self.lock:
            return self._wait(keys, time.monotonic())

    def failed(self, *keys: str) -> None:
        with self.lock:
            self._count(keys, time.monotonic())

    def succeeded(self, key: str) -> None:
        with self.lock:
            self.events.pop(key, None)


class LoginThrottle(Throttle):
    """Slows down password guessing: after `limit` failures from the same address within `window`
    seconds, that address has to wait. An account itself only has to wait after `name_limit` failures
    from all addresses together: with a low limit there, anyone could lock someone else out by typing
    wrong passwords for their name."""

    def __init__(self, limit: int = 5, window: int = 15 * 60, name_limit: int = 100):
        super().__init__(window, {"user": name_limit}, default=limit)

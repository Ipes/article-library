"""Signing in: the login, invite, account and admin pages, and `current_user`, the check that
every page and API call goes through to find out whose library it may use."""

import ipaddress
import sqlite3
from datetime import UTC, datetime
from html import escape
from typing import Annotated
from urllib.parse import quote, urlparse

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import HTMLResponse, RedirectResponse

from . import accounts, config, legal, libraries, projects, storage, webpages

COOKIE = "articledb_session"
ICON = (
    "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Crect x='5' y='3' "
    "width='22' height='26' rx='3' fill='%232c5bd6'/%3E%3Crect x='9' y='9' width='14' height='2.5' rx='1' "
    "fill='white'/%3E%3Crect x='9' y='14' width='14' height='2.5' rx='1' fill='%23ffd200'/%3E%3Crect x='9' "
    "y='19' width='10' height='2.5' rx='1' fill='white'/%3E%3C/svg%3E"
)

router = APIRouter()
throttle = accounts.LoginThrottle()


# ---------- who is asking ----------

def current_user(request: Request) -> sqlite3.Row:
    token = request.cookies.get(COOKIE)
    if token:
        conn = accounts.connect()
        try:
            user = accounts.session_user(conn, token)
        finally:
            conn.close()
        if user is not None:
            return user
    raise HTTPException(401, "Please sign in")


CurrentUser = Annotated[sqlite3.Row, Depends(current_user)]


def admin_user(user: CurrentUser) -> sqlite3.Row:
    if not user["is_admin"]:
        raise HTTPException(403, "Only administrators can do this")
    return user


AdminUser = Annotated[sqlite3.Row, Depends(admin_user)]


async def http_error(request: Request, exc: HTTPException):
    """Send people who aren't signed in to the login page; API calls get a plain 401."""
    path = request.url.path
    if exc.status_code == 401 and request.method == "GET" and not path.startswith("/api/"):
        target = path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(f"/login?next={quote(target)}", 303)
    return await http_exception_handler(request, exc)


def same_origin(request: Request) -> bool:
    """False for a browser request that changes something and comes from another site.
    (SameSite cookies already block those; this is a second line of defence.)"""
    origin = request.headers.get("origin")
    if request.method in ("GET", "HEAD", "OPTIONS") or not origin:
        return True
    allowed = {request.headers.get("host"), urlparse(config.PUBLIC_URL).netloc}
    return urlparse(origin).netloc in allowed


def _client_ip(request: Request) -> str:
    if config.CLIENT_IP_HEADER and (ip := request.headers.get(config.CLIENT_IP_HEADER)):
        return ip.split(",")[-1].strip()  # X-Forwarded-For: anything before the proxy's own entry is the visitor's say
    return request.client.host if request.client else "?"


def client_network(request: Request) -> str:
    """Whom to count failed attempts for: the visitor's address, or for IPv6 the network it is in, as
    one connection at home has more IPv6 addresses than anyone could count."""
    ip = _client_ip(request)
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip[:64]
    if addr.version == 6 and addr.ipv4_mapped:
        return str(addr.ipv4_mapped)
    return str(ipaddress.ip_network((addr, 64), strict=False)) if addr.version == 6 else str(addr)


def _safe_next(target: str) -> str:
    """Only redirect within this site after signing in."""
    if not target.startswith("/") or target.startswith(("//", "/\\")):
        return "/"
    return target


def _signed_in(target: str, token: str) -> RedirectResponse:
    resp = RedirectResponse(_safe_next(target), 303)
    resp.set_cookie(
        COOKIE, token, max_age=accounts.SESSION_DAYS * 86400, path="/", httponly=True, samesite="lax",
        secure=config.PUBLIC_URL.startswith("https://"),
    )
    return resp


@router.get("/api/me")
def me(user: CurrentUser):
    return {"username": user["username"], "is_admin": bool(user["is_admin"]),
            "web_pages": webpages.enabled_for(user["username"]), "projects": projects.enabled_for(user["username"])}


# ---------- pages ----------

def _page(title: str, body: str, status: int = 200, wide: bool = False) -> HTMLResponse:
    html = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <!-- Keeps sign-in links out of requests to other sites. Not no-referrer: browsers then send
       "Origin: null" with our own forms, which same_origin() refuses. -->
  <meta name="referrer" content="same-origin">
  <title>{escape(title)} · Article Library</title>
  <link rel="icon" href="{ICON}">
  <link rel="stylesheet" href="/static/app.css">
  <script>try{{var t=localStorage.getItem("theme");if(t==="light"||t==="dark")document.documentElement.dataset.theme=t}}catch(e){{}}</script>
</head>
<body class="auth">
  <main class="auth-card{' wide' if wide else ''}">
    <a class="brand" href="/">Article Library</a>
    {body}
    {legal.footer()}
  </main>
</body>
</html>"""
    return HTMLResponse(html, status_code=status, headers={"Cache-Control": "no-store"})


def _error(message: str) -> str:
    return f'<div class="notice" role="alert">{escape(message)}</div>' if message else ""


def _date(iso: str | None) -> str:
    return datetime.fromisoformat(iso).strftime("%-d %b %Y") if iso else "—"


def _login_page(target: str, error: str = "", username: str = "", status: int = 200) -> HTMLResponse:
    return _page("Sign in", f"""
    <h1>Sign in</h1>
    {_error(error)}
    <form method="post" action="/login" class="stack">
      <input type="hidden" name="next" value="{escape(target)}">
      <label>User name<input class="input" name="username" value="{escape(username)}" autocomplete="username"
             autocapitalize="none" required autofocus></label>
      <label>Password<input class="input" type="password" name="password" autocomplete="current-password" required></label>
      <button class="btn primary">Sign in</button>
    </form>
    <p class="hint">No account yet, or forgot your password? Ask your administrator for a sign-in link.</p>""",
                 status=status)


@router.get("/login")
def login_form(request: Request, next: str = "/"):
    try:
        current_user(request)
        return RedirectResponse(_safe_next(next), 303)
    except HTTPException:
        return _login_page(next)


@router.post("/login")
def login(
    request: Request,
    username: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    next: Annotated[str, Form()] = "/",
):
    name = username.strip().lower()
    keys = (f"ip:{client_network(request)}",)
    if libraries.USER_RE.match(name):  # anything else can't be an account, so there is nothing to protect
        keys += (f"user:{name}",)
    else:
        username = ""
    wait = throttle.take(*keys)  # counts as a failure until the password turns out to be right
    if wait:
        return _login_page(next, f"Too many failed attempts. Try again in {wait // 60 + 1} minutes.", username, 429)
    conn = accounts.connect()
    try:
        user = accounts.authenticate(conn, username, password)
        if user is None:
            return _login_page(next, "Wrong user name or password.", username, 400)
        throttle.give_back(keys[0])
        throttle.succeeded(f"user:{name}")
        return _signed_in(next, accounts.create_session(conn, user["id"]))
    finally:
        conn.close()


@router.post("/logout")
def logout(request: Request):
    token = request.cookies.get(COOKIE)
    if token:
        conn = accounts.connect()
        try:
            accounts.end_session(conn, token)
        finally:
            conn.close()
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie(COOKIE, path="/")
    return resp


def _invite_page(token: str, user: sqlite3.Row, error: str = "", status: int = 200) -> HTMLResponse:
    first = not user["password_hash"]
    heading = f"Welcome, {escape(user['username'])}" if first else "Choose a new password"
    intro = ("Choose a password to open your article library." if first
             else f"Choose a new password for <b>{escape(user['username'])}</b>. This signs you out everywhere else.")
    return _page("Set your password", f"""
    <h1>{heading}</h1>
    <p>{intro}</p>
    {_error(error)}
    <form method="post" action="/invite/{escape(token)}" class="stack">
      <input type="text" name="username" value="{escape(user['username'])}" autocomplete="username" hidden>
      <label>Password <span class="hint">(at least {accounts.MIN_PASSWORD} characters)</span>
        <input class="input" type="password" name="password" autocomplete="new-password"
               minlength="{accounts.MIN_PASSWORD}" required autofocus></label>
      <label>Repeat password<input class="input" type="password" name="repeat" autocomplete="new-password" required></label>
      {legal.agreement() if first else ""}
      <button class="btn primary">Save password and sign in</button>
    </form>""", status=status)


_EXPIRED = """
    <h1>This link no longer works</h1>
    <p>Sign-in links work once and expire after {days} days. Ask your administrator for a new one.</p>
    <p><a href="/login">Go to sign in</a></p>"""


@router.get("/invite/{token}")
def invite_form(token: str):
    conn = accounts.connect()
    try:
        user = accounts.invite_user(conn, token)
    finally:
        conn.close()
    if user is None:
        return _page("Link expired", _EXPIRED.format(days=accounts.INVITE_DAYS), status=410)
    return _invite_page(token, user)


@router.post("/invite/{token}")
def accept_invite(token: str, password: Annotated[str, Form()] = "", repeat: Annotated[str, Form()] = ""):
    conn = accounts.connect()
    try:
        user = accounts.invite_user(conn, token)
        if user is None:
            return _page("Link expired", _EXPIRED.format(days=accounts.INVITE_DAYS), status=410)
        if password != repeat:
            return _invite_page(token, user, "The two passwords are not the same.", 400)
        try:
            accounts.accept_invite(conn, token, password)
        except accounts.AccountError as e:
            return _invite_page(token, user, str(e), 400)
        return _signed_in("/", accounts.create_session(conn, user["id"]))
    finally:
        conn.close()


def _account_page(user: sqlite3.Row, message: str = "", error: str = "", status: int = 200,
                  capture_token: str = "", capture_error: str = "") -> HTMLResponse:
    from .capture import account_section
    from .oauth import connected_apps

    usage = libraries.usage(user["username"])
    conn = accounts.connect()
    try:
        apps = connected_apps(conn, user["id"])
    finally:
        conn.close()
    app_rows = "".join(
        f"""<li><span><b>{escape(a['name'])}</b> <span class="hint">· connected {_date(a['granted_at'])}</span></span>
        <form method="post" action="/account/apps/{escape(a['grant_id'])}/disconnect">
          <button class="btn small danger">Disconnect</button></form></li>"""
        for a in apps
    ) or '<li class="hint">None yet.</li>'
    admin = '<a class="btn" href="/admin">Manage users</a>' if user["is_admin"] else ""
    if projects.enabled_for(user["username"]):
        admin = '<a class="btn" href="/projects">Shared projects</a>' + admin
    done = f'<div class="notice ok" role="status">{escape(message)}</div>' if message else ""
    return _page("Your account", f"""
    <h1>{escape(user['username'])}</h1>
    <p class="hint">{usage['articles']} articles · {storage.describe(storage.for_user(user))}</p>
    <div class="row"><a class="btn" href="/">← Library</a>{admin}
      <form method="post" action="/logout"><button class="btn">Sign out</button></form></div>
    <h2>Claude connector</h2>
    <p class="hint">Add this library to Claude as a custom connector with this address, then sign in when asked.
      Claude can then read your library and your projects, and make changes for you, which you can undo
      on the History page. What it reads is sent to Anthropic to answer you.</p>
    <div class="row"><input class="input" id="mcp-url" value="{escape(config.PUBLIC_URL)}/mcp" readonly onclick="this.select()">
      <button class="btn" type="button"
        onclick="navigator.clipboard.writeText(document.getElementById('mcp-url').value).then(()=>this.textContent='Copied')">Copy</button></div>
    <h2>Connected apps</h2>
    <ul class="apps">{app_rows}</ul>
    {account_section(user, capture_token, capture_error)}
    <h2>Change password</h2>
    {done}{_error(error)}
    <form method="post" action="/account/password" class="stack">
      <input type="text" name="username" value="{escape(user['username'])}" autocomplete="username" hidden>
      <label>Current password<input class="input" type="password" name="current" autocomplete="current-password" required></label>
      <label>New password <span class="hint">(at least {accounts.MIN_PASSWORD} characters)</span>
        <input class="input" type="password" name="password" autocomplete="new-password" minlength="{accounts.MIN_PASSWORD}" required></label>
      <label>Repeat new password<input class="input" type="password" name="repeat" autocomplete="new-password" required></label>
      <button class="btn primary">Change password</button>
    </form>
    <p class="hint">Changing your password signs you out on your other devices.</p>
    <h2>Lost a device?</h2>
    <form method="post" action="/account/sign-out-everywhere" class="stack"
      onsubmit="return confirm('Sign out on every device, disconnect Claude and every other app, and revoke your capture tokens?')">
      <p class="hint">Signs you out on every device (this one too), disconnects Claude and other apps, and
        revokes your capture tokens. Connect Claude again afterwards.</p>
      <div><button class="btn danger">Sign out everywhere and disconnect apps</button></div>
    </form>""", status=status)


@router.get("/account")
def account(user: CurrentUser):
    return _account_page(user)


@router.post("/account/sign-out-everywhere")
def sign_out_everywhere(user: CurrentUser):
    conn = accounts.connect()
    try:
        accounts.sign_out_everywhere(conn, user["id"])
    finally:
        conn.close()
    resp = RedirectResponse("/login", 303)
    resp.delete_cookie(COOKIE, path="/")
    return resp


@router.post("/account/password")
def change_password(
    request: Request,
    user: CurrentUser,
    current: Annotated[str, Form()] = "",
    password: Annotated[str, Form()] = "",
    repeat: Annotated[str, Form()] = "",
):
    if password != repeat:
        return _account_page(user, error="The two new passwords are not the same.", status=400)
    key = f"change:{user['id']}"  # whoever finds a signed-in browser can't go on guessing the password
    wait = throttle.take(key)
    if wait:
        return _account_page(user, error=f"Too many failed attempts. Try again in {wait // 60 + 1} minutes.", status=429)
    conn = accounts.connect()
    try:
        accounts.change_password(conn, user["id"], current, password, keep_session=request.cookies.get(COOKIE))
        throttle.succeeded(key)
    except accounts.WrongPassword as e:
        return _account_page(user, error=str(e), status=400)
    except accounts.AccountError as e:
        throttle.give_back(key)  # the current password was right, the new one isn't good enough
        return _account_page(user, error=str(e), status=400)
    finally:
        conn.close()
    return _account_page(user, message="Your password has been changed, and your other devices are signed out.")


@router.post("/account/capture-tokens")
def new_capture_token(user: CurrentUser, name: Annotated[str, Form()] = ""):
    if not webpages.enabled_for(user["username"]):
        raise HTTPException(404, "Not found")
    conn = accounts.connect()
    try:
        token = accounts.create_capture_token(conn, user["id"], name)
    except accounts.AccountError as e:
        return _account_page(user, capture_error=str(e), status=400)
    finally:
        conn.close()
    return _account_page(user, capture_token=token)


@router.post("/account/capture-tokens/{token_id}/revoke")
def revoke_capture_token(token_id: int, user: CurrentUser):
    conn = accounts.connect()
    try:
        accounts.revoke_capture_token(conn, user["id"], token_id)
    finally:
        conn.close()
    return RedirectResponse("/account#capture", 303)


# ---------- admin ----------

def _size(n: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024


def _status(u: dict) -> str:
    if u["disabled"]:
        return '<span class="pill off">Disabled</span>'
    if not u["password_hash"]:
        if u["invite_expires"] and datetime.fromisoformat(u["invite_expires"]) > datetime.now(UTC):
            return f'<span class="pill">Invited · link valid until {_date(u["invite_expires"])}</span>'
        return '<span class="pill off">Invite expired</span>'
    return "Active"


def _admin_page(admin: sqlite3.Row, link: tuple[str, str] | None = None, error: str = "",
                status: int = 200) -> HTMLResponse:
    conn = accounts.connect()
    try:
        users = accounts.list_users(conn)
        shared = projects.overview(conn)
    finally:
        conn.close()
    project_rows = []
    for p in shared:
        usage = libraries.library_usage(projects.library_dir(p["id"]))
        project_rows.append(f"""<tr><td><b>Project {p['id']}</b></td><td>{escape(p['owners'] or '—')}</td>
            <td class="num">{p['member_count']}</td><td class="num">{usage['articles']}</td>
            <td class="num">{_size(usage['bytes'])}</td><td>{_date(p['created_at'])}</td></tr>""")
    projects_html = f"""<h2>Shared projects</h2>
    <div class="table-wrap"><table class="users">
      <thead><tr><th>Project</th><th>Owners</th><th class="num">Members</th><th class="num">Articles</th>
        <th class="num">Storage</th><th>Created</th></tr></thead>
      <tbody>{''.join(project_rows)}</tbody>
    </table></div>""" if shared else ""
    rows = []
    default = f"{config.QUOTA_GB:g}" if config.QUOTA_GB else "no limit"
    for u in users:
        usage, room = libraries.usage(u["username"]), storage.for_user(u)
        actions = [f"""<form method="post" action="/admin/users/{u['id']}/link"><button class="btn small"
            title="A one-time link to set a (new) password">{'Sign-in link' if not u['password_hash'] else 'Reset password'}</button></form>"""]
        if u["id"] != admin["id"]:
            verb = "enable" if u["disabled"] else "disable"
            actions.append(f"""<form method="post" action="/admin/users/{u['id']}/{verb}"><button
                class="btn small{'' if u['disabled'] else ' danger'}">{verb.title()}</button></form>""")
        role = " · admin" if u["is_admin"] else ""
        rows.append(f"""<tr><td><b>{escape(u['username'])}</b><span class="hint">{role}</span></td>
            <td>{_status(u)}</td><td class="num">{usage['articles']}</td><td class="num">{room.used / storage.GB:.1f} GB</td>
            <td><form method="post" action="/admin/users/{u['id']}/limit" class="limit"><input class="input" type="number"
                name="gb" min="0" step="any" value="{'' if u['quota_gb'] is None else f"{u['quota_gb']:g}"}"
                placeholder="{default}" aria-label="Storage limit of {escape(u['username'])} in GB">
                <button class="btn small">Set</button></form></td>
            <td>{_date(u['last_login_at'])}</td><td class="actions">{''.join(actions)}</td></tr>""")
    link_html = ""
    if link:
        name, url = link
        link_html = f"""<div class="notice ok" role="status">
        Send this link to <b>{escape(name)}</b>. It works once and expires in {accounts.INVITE_DAYS} days.
        <div class="row"><input class="input" id="link" value="{escape(url)}" readonly onclick="this.select()">
        <button class="btn" type="button"
          onclick="navigator.clipboard.writeText(document.getElementById('link').value).then(()=>this.textContent='Copied')">Copy</button></div>
      </div>"""
    return _page("Users", f"""
    <div class="row"><h1>Users</h1><span class="spacer"></span><a class="btn" href="/">← Library</a></div>
    {link_html}{_error(error)}
    <form method="post" action="/admin/users" class="row add-user">
      <input class="input" name="username" placeholder="New user name, e.g. anna" autocapitalize="none" required>
      <label class="check"><input type="checkbox" name="is_admin" value="1"> Administrator</label>
      <button class="btn primary">Create sign-in link</button>
    </form>
    <div class="table-wrap"><table class="users">
      <thead><tr><th>User</th><th>Status</th><th class="num">Articles</th><th class="num">Storage</th>
        <th>Limit (GB)</th><th>Last sign-in</th><th></th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table></div>
    {projects_html}
    <p class="hint">Storage counts an account's own library, its trash and the shared projects it created. An empty
      limit is the standard one ({f"{config.QUOTA_GB:g} GB" if config.QUOTA_GB else "no limit"}); 0 is no limit.</p>
    <p class="hint">Every library is private. The Admin page shows how big a library is, not what
      is in it. But a reset link opens the account for whoever uses it: send it only to its owner, whose password
      stops working once it is used.</p>""",
                 status=status, wide=True)


@router.get("/admin")
def admin_page(admin: AdminUser):
    return _admin_page(admin)


@router.post("/admin/users")
def add_user(admin: AdminUser, username: Annotated[str, Form()] = "", is_admin: Annotated[str, Form()] = ""):
    conn = accounts.connect()
    try:
        user = accounts.create_user(conn, username, is_admin=bool(is_admin))
        token = accounts.create_invite(conn, user["id"])
    except accounts.AccountError as e:
        return _admin_page(admin, error=str(e), status=400)
    finally:
        conn.close()
    return _admin_page(admin, link=(user["username"], accounts.invite_url(token)))


def _target(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row:
    user = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        raise HTTPException(404, "No such user")
    return user


@router.post("/admin/users/{user_id}/link")
def new_link(user_id: int, admin: AdminUser):
    conn = accounts.connect()
    try:
        user = _target(conn, user_id)
        if user["disabled"]:
            return _admin_page(admin, error=f"Enable {user['username']} first.", status=400)
        token = accounts.create_invite(conn, user_id)
    finally:
        conn.close()
    return _admin_page(admin, link=(user["username"], accounts.invite_url(token)))


@router.post("/admin/users/{user_id}/limit")
def set_limit(user_id: int, admin: AdminUser, gb: Annotated[str, Form()] = ""):
    conn = accounts.connect()
    try:
        _target(conn, user_id)
        try:
            accounts.set_quota(conn, user_id, float(gb.replace(",", ".")) if gb.strip() else None)
        except (ValueError, accounts.AccountError):
            return _admin_page(admin, error="Give the storage limit in GB, for example 30.", status=400)
    finally:
        conn.close()
    return RedirectResponse("/admin", 303)


@router.post("/admin/users/{user_id}/{action}")
def set_disabled(user_id: int, action: str, admin: AdminUser):
    if action not in ("enable", "disable"):
        raise HTTPException(404)
    if user_id == admin["id"]:
        return _admin_page(admin, error="You can't disable your own account.", status=400)
    conn = accounts.connect()
    try:
        _target(conn, user_id)
        accounts.set_disabled(conn, user_id, action == "disable")
    finally:
        conn.close()
    return RedirectResponse("/admin", 303)

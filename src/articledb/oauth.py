"""OAuth for the Claude connector. Claude registers itself, sends the user here to sign in
and approve access, and then calls the MCP server with a token tied to that user, so every
tool call works on the library of the person who approved it.

The MCP SDK provides the OAuth endpoints (/register, /authorize, /token, /revoke and the
metadata documents); this module stores clients, codes and tokens in accounts.db and adds the
consent page. Codes and tokens are stored only as SHA-256 hashes."""

import json
import secrets
import time
from html import escape
from typing import Annotated
from urllib.parse import urlparse

from fastapi import APIRouter, Form, HTTPException
from fastapi.responses import RedirectResponse
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from . import accounts, config, db
from .accounts import _token_hash
from .webauth import CurrentUser, _page

SCOPE = "library"
REQUEST_SECONDS = 10 * 60  # to sign in and approve
CODE_SECONDS = 5 * 60
ACCESS_SECONDS = 60 * 60
REFRESH_SECONDS = 90 * 24 * 3600


def resource_url() -> str:
    return f"{config.PUBLIC_URL}/mcp"


def auth_settings() -> AuthSettings:
    return AuthSettings(
        issuer_url=config.PUBLIC_URL,
        resource_server_url=resource_url(),
        validate_token_resource=True,
        required_scopes=[SCOPE],
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
        ),
        revocation_options=RevocationOptions(enabled=True),
    )


def _redirect_allowed(uri: str) -> bool:
    """Only a known host, and only encrypted; without encryption only to the user's own computer, where
    apps such as Claude Code wait for the answer."""
    parts = urlparse(uri)
    host = parts.hostname or ""
    if parts.scheme != "https" and not (parts.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")):
        return False
    return any(host == h or host.endswith("." + h) for h in config.OAUTH_REDIRECT_HOSTS)


def _same_resource(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


class Provider:
    """The SDK's OAuthAuthorizationServerProvider, backed by accounts.db."""

    def _conn(self):
        return accounts.connect()

    # ---------- clients ----------

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        conn = self._conn()
        try:
            row = conn.execute("SELECT info FROM oauth_clients WHERE client_id = ?", (client_id,)).fetchone()
        finally:
            conn.close()
        return OAuthClientInformationFull.model_validate_json(row["info"]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        # Only apps that send people back to a known place (Claude) can connect, so a link
        # crafted by someone else can't trick a user into handing over their library.
        for uri in client_info.redirect_uris or []:
            if not _redirect_allowed(str(uri)):
                raise RegistrationError(
                    "invalid_redirect_uri",
                    f"Redirects to {urlparse(str(uri)).hostname} are not allowed by this library",
                )
        conn = self._conn()
        try:
            with conn:
                conn.execute(
                    "INSERT INTO oauth_clients(client_id, info, created_at) VALUES (?, ?, ?)",
                    (client_info.client_id, client_info.model_dump_json(), db.now()),
                )
        finally:
            conn.close()

    # ---------- authorization ----------

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and not _same_resource(params.resource, resource_url()):
            raise AuthorizeError("invalid_target", f"This server only issues tokens for {resource_url()}")
        request_id = secrets.token_urlsafe(32)
        conn = self._conn()
        try:
            with conn:
                conn.execute("DELETE FROM oauth_requests WHERE expires_at <= ?", (time.time(),))
                conn.execute(
                    "INSERT INTO oauth_requests(id_hash, client_id, params, expires_at) VALUES (?, ?, ?, ?)",
                    (_token_hash(request_id), client.client_id, params.model_dump_json(),
                     time.time() + REQUEST_SECONDS),
                )
        finally:
            conn.close()
        return f"{config.PUBLIC_URL}/oauth/consent/{request_id}"

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str):
        conn = self._conn()
        try:
            row = conn.execute(
                "SELECT data FROM oauth_codes WHERE code_hash = ? AND expires_at > ?",
                (_token_hash(authorization_code), time.time()),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return AuthorizationCode.model_validate({**json.loads(row["data"]), "code": authorization_code})

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, code: AuthorizationCode) -> OAuthToken:
        conn = self._conn()
        try:
            with conn:
                row = conn.execute(
                    "DELETE FROM oauth_codes WHERE code_hash = ? RETURNING user_id", (_token_hash(code.code),)
                ).fetchone()
                if row is None:  # used already
                    raise TokenError("invalid_grant", "Authorization code was already used")
                granted_at = db.now()
                conn.execute("UPDATE oauth_clients SET last_granted_at = ? WHERE client_id = ?",
                             (granted_at, client.client_id))
                return self._issue(conn, secrets.token_hex(16), client.client_id, row["user_id"],
                                   code.scopes, resource_url(), granted_at)
        finally:
            conn.close()

    # ---------- tokens ----------

    def _issue(self, conn, grant_id: str, client_id: str, user_id: int, scopes: list[str],
               resource: str, granted_at: str) -> OAuthToken:
        access, refresh = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        now = int(time.time())
        for token, kind, ttl in ((access, "access", ACCESS_SECONDS), (refresh, "refresh", REFRESH_SECONDS)):
            conn.execute(
                """INSERT INTO oauth_tokens(token_hash, kind, grant_id, client_id, user_id, scopes, resource,
                                            expires_at, granted_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (_token_hash(token), kind, grant_id, client_id, user_id, json.dumps(scopes), resource,
                 now + ttl, granted_at),
            )
        return OAuthToken(access_token=access, expires_in=ACCESS_SECONDS, scope=" ".join(scopes),
                          refresh_token=refresh)

    def _token(self, token: str, kind: str):
        conn = self._conn()
        try:
            return conn.execute(
                """SELECT t.*, u.username FROM oauth_tokens t JOIN users u ON u.id = t.user_id
                   WHERE t.token_hash = ? AND t.kind = ? AND t.expires_at > ? AND u.disabled = 0""",
                (_token_hash(token), kind, int(time.time())),
            ).fetchone()
        finally:
            conn.close()

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str):
        row = self._token(refresh_token, "refresh")
        if row is None or row["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=row["client_id"], scopes=json.loads(row["scopes"]),
                            expires_at=row["expires_at"], resource=row["resource"], subject=row["username"])

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        conn = self._conn()
        try:
            with conn:
                old = conn.execute(
                    "SELECT * FROM oauth_tokens WHERE token_hash = ? AND kind = 'refresh'",
                    (_token_hash(refresh_token.token),),
                ).fetchone()
                if old is None:
                    raise TokenError("invalid_grant", "Refresh token was already used")
                # Rotate: the old access and refresh tokens of this grant stop working.
                conn.execute("DELETE FROM oauth_tokens WHERE grant_id = ?", (old["grant_id"],))
                return self._issue(conn, old["grant_id"], old["client_id"], old["user_id"],
                                   scopes or json.loads(old["scopes"]), old["resource"], old["granted_at"])
        finally:
            conn.close()

    async def load_access_token(self, token: str) -> AccessToken | None:
        row = self._token(token, "access")
        if row is None:
            return None
        return AccessToken(token=token, client_id=row["client_id"], scopes=json.loads(row["scopes"]),
                           expires_at=row["expires_at"], resource=row["resource"], subject=row["username"])

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        conn = self._conn()
        try:
            with conn:
                row = conn.execute("SELECT grant_id FROM oauth_tokens WHERE token_hash = ?",
                                   (_token_hash(token.token),)).fetchone()
                if row:
                    conn.execute("DELETE FROM oauth_tokens WHERE grant_id = ?", (row["grant_id"],))
        finally:
            conn.close()

    async def exchange_identity_assertion(self, client, params) -> OAuthToken:
        raise TokenError("unsupported_grant_type", "The JWT bearer grant is not supported")


provider = Provider()


# ---------- consent page ----------

router = APIRouter()


def _pending(conn, request_id: str):
    row = conn.execute(
        "SELECT * FROM oauth_requests WHERE id_hash = ? AND expires_at > ?", (_token_hash(request_id), time.time())
    ).fetchone()
    if row is None:
        return None, None, None
    params = AuthorizationParams.model_validate_json(row["params"])
    client_row = conn.execute("SELECT info FROM oauth_clients WHERE client_id = ?", (row["client_id"],)).fetchone()
    client = OAuthClientInformationFull.model_validate_json(client_row["info"]) if client_row else None
    return row, params, client


_EXPIRED = """
    <h1>This request has expired</h1>
    <p>Go back to Claude and connect the article library again.</p>"""


@router.get("/oauth/consent/{request_id}")
def consent_page(request_id: str, user: CurrentUser):
    conn = accounts.connect()
    try:
        _, params, client = _pending(conn, request_id)
    finally:
        conn.close()
    if client is None:
        return _page("Request expired", _EXPIRED, status=410)
    app = escape(client.client_name or "An application")
    back = escape(urlparse(str(params.redirect_uri)).hostname or "")
    return _page("Connect to your library", f"""
    <h1>Connect {app}?</h1>
    <p><b>{app}</b> wants to work in your library, signed in as <b>{escape(user['username'])}</b>:</p>
    <ul>
      <li>search and read your articles, highlights and notes, and those in the shared projects you are
        in (also the other members' highlights and notes there);</li>
      <li>change things for you: file articles into folders, correct their details, write your notes,
        add and change your highlights, move articles to the trash, and copy articles or folders
        between your library and your projects.</li>
    </ul>
    <p>Every change is recorded on the library's History page, where you can undo it; deleted articles
       stay in the trash for 30 days. It can't change other members' highlights or notes, manage
       accounts or members, or empty the trash.</p>
    <p class="hint">What it reads (passages, highlights, notes) is sent to {app} to answer you; an undo
       can't take that back.</p>
    <p class="hint">After you allow this you'll go back to <b>{back}</b>. You can disconnect it at any
       time from your account page.</p>
    <form method="post" action="/oauth/consent/{escape(request_id)}" class="row">
      <button class="btn primary" name="decision" value="allow">Allow</button>
      <button class="btn" name="decision" value="deny">Cancel</button>
    </form>
    <p class="hint" style="margin-top:18px">Not {escape(user['username'])}?
      <a href="/account">Sign out</a> first, then try again.</p>""")


@router.post("/oauth/consent/{request_id}")
def consent(request_id: str, user: CurrentUser, decision: Annotated[str, Form()] = "deny"):
    conn = accounts.connect()
    try:
        with conn:
            row, params, client = _pending(conn, request_id)
            if client is None:
                return _page("Request expired", _EXPIRED, status=410)
            conn.execute("DELETE FROM oauth_requests WHERE id_hash = ?", (row["id_hash"],))
            if decision != "allow":
                target = construct_redirect_uri(str(params.redirect_uri), error="access_denied", state=params.state)
                return RedirectResponse(target, 303)
            code = secrets.token_urlsafe(32)
            data = AuthorizationCode(
                code="-", scopes=params.scopes or [SCOPE], expires_at=time.time() + CODE_SECONDS,
                client_id=client.client_id, code_challenge=params.code_challenge,
                redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=resource_url(), subject=user["username"],
            )
            conn.execute(
                "INSERT INTO oauth_codes(code_hash, user_id, data, expires_at) VALUES (?, ?, ?, ?)",
                (_token_hash(code), user["id"], data.model_dump_json(exclude={"code"}), data.expires_at),
            )
    finally:
        conn.close()
    return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state), 303)


# ---------- connected apps (account page) ----------

def connected_apps(conn, user_id: int) -> list[dict]:
    rows = conn.execute(
        """SELECT t.grant_id, t.granted_at, c.info FROM oauth_tokens t
           LEFT JOIN oauth_clients c ON c.client_id = t.client_id
           WHERE t.user_id = ? AND t.kind = 'refresh' AND t.expires_at > ? ORDER BY t.granted_at""",
        (user_id, int(time.time())),
    ).fetchall()
    out = []
    for r in rows:
        name = json.loads(r["info"]).get("client_name") if r["info"] else None
        out.append({"grant_id": r["grant_id"], "name": name or "Unnamed app", "granted_at": r["granted_at"]})
    return out


@router.post("/account/apps/{grant_id}/disconnect")
def disconnect(grant_id: str, user: CurrentUser):
    conn = accounts.connect()
    try:
        with conn:
            n = conn.execute("DELETE FROM oauth_tokens WHERE grant_id = ? AND user_id = ?",
                             (grant_id, user["id"])).rowcount
    finally:
        conn.close()
    if not n:
        raise HTTPException(404, "No such connection")
    return RedirectResponse("/account", 303)

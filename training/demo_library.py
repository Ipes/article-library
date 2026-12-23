"""The demo library the training videos are recorded in: two made-up colleagues, open-access arXiv papers,
folders, highlights, a shared project, and a few changes made by Claude through the connector.

Run in the project's own environment (it uses the app's code):

    uv run python training/demo_library.py build    # downloads the papers once, then builds from scratch
    uv run python training/demo_library.py serve    # the demo server, on a copy of the built library

Everything lives in training/.cache/ (ignored by git). Nothing here touches a real library: the data
folder is set before the app is imported. The server presents itself under the team's public address
(PUBLIC_URL below), so the pages show what colleagues will see; the recorder routes that address to this
local server, and nothing is sent to the real one.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

HERE = Path(__file__).resolve().parent
CACHE = HERE / ".cache"
PAPERS = CACHE / "papers"
BUILT = CACHE / "demo-built"  # the library as `build` leaves it
LIVE = CACHE / "demo-live"  # a fresh copy of it for each recording, so recordings can change things
PORT = 8599
LOCAL = f"http://127.0.0.1:{PORT}"
PUBLIC_URL = "https://library.qualified-ai.com"

ME, COLLEAGUE = "alex", "maya"
PASSWORD = "demo password for the training videos"

# Open-access papers on arXiv, pinned to a version so every build has the same text and pages.
PAPER_LIST = {
    "resnet": "1512.03385v1",  # Deep Residual Learning for Image Recognition
    "attention": "1706.03762v7",  # Attention Is All You Need
    "bert": "1810.04805v2",
    "adam": "1412.6980v9",
    "batchnorm": "1502.03167v3",
    "layernorm": "1607.06450v1",
    "scaling": "2001.08361v1",  # Scaling Laws for Neural Language Models
    "lora": "2106.09685v2",
    "cot": "2201.11903v6",  # Chain-of-Thought Prompting
    "rag": "2005.11401v4",  # Retrieval-Augmented Generation
    "dpr": "2004.04906v3",  # Dense Passage Retrieval (added to the project by the colleague)
    "lost": "2307.03172v3",  # Lost in the Middle (added to the project by the colleague)
}
MINE = ["resnet", "batchnorm", "layernorm", "adam", "attention", "bert", "scaling", "lora", "cot", "rag"]
THEIRS = ["dpr", "lost"]
PROJECT = "RAG assistant"


def env(data: Path) -> dict:
    return {
        **os.environ,
        "ARTICLEDB_DATA": str(data),
        "ARTICLEDB_PORT": str(PORT),
        "ARTICLEDB_HOST": "127.0.0.1",
        "ARTICLEDB_PUBLIC_URL": PUBLIC_URL,
        "ARTICLEDB_PROJECTS": "*",
        "ARTICLEDB_WEB_PAGES": "*",
        "ARTICLEDB_USER": ME,
    }


def download_papers() -> None:
    import httpx

    PAPERS.mkdir(parents=True, exist_ok=True)
    for key, arxiv in PAPER_LIST.items():
        target = PAPERS / f"{key}.pdf"
        if target.exists():
            continue
        print(f"downloading arXiv {arxiv}")
        r = httpx.get(f"https://arxiv.org/pdf/{arxiv}", follow_redirects=True, timeout=120,
                      headers={"User-Agent": "article-library-training-videos"})
        r.raise_for_status()
        assert r.content.startswith(b"%PDF"), f"arXiv {arxiv} did not return a PDF"
        target.write_bytes(r.content)
        time.sleep(1)  # arXiv asks automated clients to go slowly


def start_server(data: Path, quiet: bool = True) -> subprocess.Popen:
    import httpx

    try:
        httpx.get(f"{LOCAL}/login", timeout=2)
        raise RuntimeError(f"something is already running on port {PORT}; stop it first")
    except httpx.HTTPError:
        pass
    out = open(data.parent / "server.log", "a") if quiet else None  # noqa: SIM115 (the server keeps it)
    proc = subprocess.Popen([str(Path(sys.executable).with_name("articledb")), "serve"], env=env(data),
                            stdout=out, stderr=subprocess.STDOUT if quiet else None, cwd=HERE.parent)
    for _ in range(120):
        try:
            if httpx.get(f"{LOCAL}/login", timeout=2).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        if proc.poll() is not None:
            raise RuntimeError(f"the demo server stopped; see {data.parent / 'server.log'}")
        time.sleep(0.5)
    proc.terminate()
    raise RuntimeError("the demo server did not start")


def fresh_copy() -> Path:
    """A copy of the built library to record in (APFS clones it instantly)."""
    if not (BUILT / "data").exists():
        raise SystemExit("Build the demo library first: uv run python training/demo_library.py build")
    if LIVE.exists():
        shutil.rmtree(LIVE)
    LIVE.mkdir(parents=True)
    subprocess.run(["cp", "-cR" if sys.platform == "darwin" else "-R", str(BUILT / "data"), str(LIVE / "data")],
                   check=True)
    return LIVE / "data"


def use_data(data: Path) -> None:
    """Point the app's code in this process at the demo's data folder (never a real library)."""
    os.environ["ARTICLEDB_DATA"] = str(data)
    from articledb import config

    config.DATA_DIR, config.USERS_DIR, config.PROJECTS_DIR = data, data / "users", data / "projects"
    config.PUBLIC_URL = PUBLIC_URL


def session_cookie(data: Path, username: str) -> str:
    """A sign-in session for `username`, made directly in the demo's accounts database."""
    use_data(data)
    from articledb import accounts

    conn = accounts.connect()
    try:
        return accounts.create_session(conn, accounts.user_by_name(conn, username)["id"])
    finally:
        conn.close()


# ---------- building ----------

class Web:
    """The web app's API as one signed-in person uses it."""

    def __init__(self, data: Path, username: str):
        import httpx

        self.username = username
        self.http = httpx.Client(base_url=LOCAL, timeout=120,
                                 cookies=None, headers={"Cookie": f"articledb_session={session_cookie(data, username)}"})

    def __call__(self, method: str, path: str, **kw):
        r = self.http.request(method, path, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{self.username}: {method} {path} → {r.status_code} {r.text[:300]}")
        return r.json() if "json" in r.headers.get("content-type", "") else r.text


class Claude:
    """Claude's side of the connector for one person: the same OAuth sign-in and MCP calls Claude makes."""

    CALLBACK = "https://claude.ai/api/mcp/auth_callback"

    def __init__(self, data: Path, username: str):
        import httpx

        self.http = httpx.Client(base_url=LOCAL, timeout=300)
        client = self.http.post("/register", json={
            "redirect_uris": [self.CALLBACK], "client_name": "Claude", "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        }).json()
        verifier = secrets.token_urlsafe(40)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        r = self.http.get("/authorize", params={
            "response_type": "code", "client_id": client["client_id"], "redirect_uri": self.CALLBACK, "state": "x",
            "code_challenge": challenge, "code_challenge_method": "S256", "resource": f"{PUBLIC_URL}/mcp",
        })
        consent = urlparse(r.headers["location"]).path  # the path only: never the real public server
        cookie = {"Cookie": f"articledb_session={session_cookie(data, username)}"}
        r = self.http.post(consent, data={"decision": "allow"}, headers=cookie)
        code = parse_qs(urlparse(r.headers["location"]).query)["code"][0]
        self.token = self.http.post("/token", data={
            "grant_type": "authorization_code", "code": code, "redirect_uri": self.CALLBACK,
            "client_id": client["client_id"], "code_verifier": verifier, "resource": f"{PUBLIC_URL}/mcp",
        }).json()["access_token"]

    def __call__(self, tool: str, **arguments) -> str:
        r = self.http.post("/mcp", headers={
            "Authorization": f"Bearer {self.token}", "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-06-18",
        }, json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})
        r.raise_for_status()
        data = json.loads(next(line[5:] for line in r.text.splitlines() if line.startswith("data:")))
        return data["result"]["content"][0]["text"]


def make_accounts(data: Path) -> None:
    use_data(data)
    from articledb import accounts

    accounts.init()
    conn = accounts.connect()
    try:
        for name, admin in ((ME, True), (COLLEAGUE, False)):
            user = accounts.create_user(conn, name, is_admin=admin)
            accounts.accept_invite(conn, accounts.create_invite(conn, user["id"]), PASSWORD)
    finally:
        conn.close()


def upload(web: Web, keys: list[str], project: int | None = None) -> dict[str, int]:
    params = {"project": project} if project else {}
    ids = {}
    for key in keys:  # one by one, so "Recently added" lists them in a set order
        with open(PAPERS / f"{key}.pdf", "rb") as f:
            res = web("POST", "/api/articles", params=params, files=[("files", (f"{key}.pdf", f, "application/pdf"))])
        ids[key] = res[0]["id"]
        time.sleep(1.1)  # distinct "added" times
    return ids


def wait_until_indexed(web: Web, project: int | None = None) -> None:
    params = {"project": project} if project else {}
    for _ in range(1800):
        arts = web("GET", "/api/articles", params=params)
        waiting = [a["id"] for a in arts if a["status"] not in ("ready", "error")]
        if not waiting:
            errors = [a for a in arts if a["status"] == "error"]
            if errors:
                raise RuntimeError(f"indexing failed: {[(a['filename'], a['error']) for a in errors]}")
            return
        time.sleep(2)
    raise RuntimeError("indexing took too long")


def highlight(web: Web, library: Path, article_id: int, quote: str, note: str = "", color: str = "green",
              project: int | None = None) -> None:
    """A highlight as a person makes it in the viewer (the same positions the viewer would send)."""
    from articledb import db, edits

    conn = db.connect(library)
    try:
        found = edits.find_quote(conn, article_id, quote)
        if found is None:
            raise RuntimeError(f"quote not found in article {article_id}: {quote[:60]}")
        chunk, start, end = found
        rects, exact = edits.quote_rects(chunk, start, end), " ".join(chunk["text"][start:end].split())
    finally:
        conn.close()
    web("POST", f"/api/articles/{article_id}/annotations", params={"project": project} if project else {},
        json={"rects": rects, "quote": exact, "note": note, "color": color})


def build() -> None:
    download_papers()
    if BUILT.exists():
        shutil.rmtree(BUILT)
    data = BUILT / "data"
    data.mkdir(parents=True)
    make_accounts(data)
    server = start_server(data)
    try:
        populate(data)
    finally:
        server.terminate()
        server.wait(30)
    print(f"Built the demo library in {data}")


def populate(data: Path) -> None:
    me, them = Web(data, ME), Web(data, COLLEAGUE)
    print("uploading the papers")
    ids = upload(me, MINE)
    wait_until_indexed(me)
    import demo_content

    demo_content.populate(data, me, them, ids)


def serve() -> None:
    """The demo server on a fresh copy of the built library. Writes sign-in sessions for both people to
    demo-live/sessions.json (for the recorder's browser) and prints "ready" once it answers."""
    data = fresh_copy()
    sessions = {name: session_cookie(data, name) for name in (ME, COLLEAGUE)}
    (LIVE / "sessions.json").write_text(json.dumps(sessions))
    server = start_server(data, quiet="--quiet" in sys.argv)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # the recorder stops us this way
    print(f"ready: demo server on {LOCAL} (as {PUBLIC_URL}); Ctrl+C stops it", flush=True)
    try:
        server.wait()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        server.terminate()
        server.wait(20)


if __name__ == "__main__":
    sys.path.insert(0, str(HERE))
    {"build": build, "serve": serve, "download": download_papers}[sys.argv[1] if len(sys.argv) > 1 else "build"]()

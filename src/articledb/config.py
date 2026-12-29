"""Settings, overridable through environment variables."""

import getpass
import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

DATA_DIR = Path(os.environ.get("ARTICLEDB_DATA", PROJECT_ROOT / "data")).expanduser()
USERS_DIR = DATA_DIR / "users"  # one library per user: users/<name>/library.db + pdfs/
PROJECTS_DIR = DATA_DIR / "projects"  # one library per shared project: projects/<id>/library.db + pdfs/

# Whose library the command line and the local (stdio) MCP server use. The web UI uses the signed-in user's.
DEFAULT_USER = os.environ.get("ARTICLEDB_USER") or getpass.getuser().lower()

OLLAMA_URL = os.environ.get("ARTICLEDB_OLLAMA_URL", "http://localhost:11434").rstrip("/")
EMBED_MODEL = os.environ.get("ARTICLEDB_EMBED_MODEL", "bge-m3")
EMBED_DIM = int(os.environ.get("ARTICLEDB_EMBED_DIM", "1024"))

WEB_HOST = os.environ.get("ARTICLEDB_HOST", "127.0.0.1")
WEB_PORT = int(os.environ.get("ARTICLEDB_PORT", "8484"))
# Base URL used for "open this passage" links in answers given through Claude.
PUBLIC_URL = os.environ.get("ARTICLEDB_PUBLIC_URL", f"http://localhost:{WEB_PORT}").rstrip("/")

# Largest PDF the web UI accepts. Cloudflare refuses requests over 100 MB, so a bigger file could
# never arrive through the tunnel anyway; refusing it up front gives a clear message instead.
# library.js has the same number (MAX_FILE_BYTES).
MAX_UPLOAD_MB = 95

# How much each account may store, in GB (1 GB = 1,000,000,000 bytes); 0 or empty: no limit. An
# administrator can give an account its own limit on the Admin page. See storage.py.
QUOTA_GB = float(os.environ.get("ARTICLEDB_QUOTA_GB", "").strip() or 0)

# Where people can get this program's source code: under the AGPL, everyone who uses it over a network
# must be offered the source of the version that is running. Shown at the foot of the pages.
SOURCE_URL = os.environ.get("ARTICLEDB_SOURCE_URL", "").strip()

# Who offers the service. With a name, email address and country filled in, the terms of use and the
# privacy policy are online (/terms and /privacy) and linked from every page; see legal.py.
OPERATOR = {k: os.environ.get(f"ARTICLEDB_OPERATOR_{k.upper()}", "").strip()
            for k in ("name", "address", "email", "country", "number")}

# Behind a proxy every request comes from the proxy's address. Name the header the proxy puts the
# visitor's address in (Cloudflare: CF-Connecting-IP; Tailscale Funnel: X-Forwarded-For), so failed
# sign-ins are counted per visitor.
# Only set this when the server can't be reached without going through that proxy.
CLIENT_IP_HEADER = os.environ.get("ARTICLEDB_CLIENT_IP_HEADER", "").strip().lower()

# Where the Claude connector's sign-in may send people back to (host names; subdomains included).
OAUTH_REDIRECT_HOSTS = [
    h.strip().lower()
    for h in os.environ.get("ARTICLEDB_OAUTH_REDIRECT_HOSTS", "claude.ai,claude.com,localhost,127.0.0.1,::1").split(",")
    if h.strip()
]

# Look up title/authors/year on Crossref (by DOI) or arXiv (by arXiv id).
# Only the identifier is sent; set to 0 to keep ingestion fully offline.
ONLINE_METADATA = os.environ.get("ARTICLEDB_ONLINE_METADATA", "1") != "0"

# Who can save web pages: account names separated by commas, or * for everyone. Empty: nobody
# (the feature is being tried out). The command line can always add them.
WEB_PAGES_USERS = {u.strip().lower() for u in os.environ.get("ARTICLEDB_WEB_PAGES", "").split(",") if u.strip()}

# Who can use shared project libraries: account names separated by commas, or * for everyone.
# Empty: nobody (the feature is being tried out).
PROJECTS_USERS = {u.strip().lower() for u in os.environ.get("ARTICLEDB_PROJECTS", "").split(",") if u.strip()}

"""Command line: `articledb serve | add | mcp | search | reindex | migrate | account | backup | after-restore | claude-config`."""

import argparse
import json
import logging
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

from . import config, libraries

CLAUDE_CONFIG = Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
SERVER_NAME = "article-library"


def _mcp_entry(user: str) -> dict:
    exe = Path(sys.prefix) / "bin" / "articledb"
    return {
        "command": str(exe),
        "args": ["mcp"],
        "env": {
            "ARTICLEDB_DATA": str(config.DATA_DIR),
            "ARTICLEDB_USER": user,
            "ARTICLEDB_PORT": str(config.WEB_PORT),
            "ARTICLEDB_OLLAMA_URL": config.OLLAMA_URL,
        },
    }


def _library(user: str) -> Path:
    libraries.require_no_legacy()
    return libraries.library_dir(user)


def cmd_serve(args):
    import uvicorn

    print(f"Article Library running at http://{args.host}:{args.port}  (data: {config.DATA_DIR})")
    uvicorn.run("articledb.server:app", host=args.host, port=args.port, log_level="warning")


def cmd_add(args):
    from . import db
    from .ingest import add_files, add_url

    library = _library(args.user)
    items: list[Path | str] = []
    for p in args.paths:
        if re.match(r"https?://", p):
            items.append(p)  # a web page
            continue
        path = Path(p).expanduser()
        items += sorted(path.rglob("*.pdf")) if path.is_dir() else [path]

    for p in items:
        name = p if isinstance(p, str) else p.name
        try:
            if isinstance(p, str):
                article_id, new = add_url(library, p), True
            else:
                [(_, article_id, new)] = add_files(library, [str(p)])
        except Exception as e:  # noqa: BLE001 - report the file and go on with the others
            print(f"failed: {name}: {e}", file=sys.stderr)
            continue
        conn = db.connect(library)
        art = conn.execute(
            """SELECT a.title, a.duplicate_of, a.duplicate_reason, d.title AS orig FROM articles a
               LEFT JOIN articles d ON d.id = a.duplicate_of WHERE a.id = ?""",
            (article_id,),
        ).fetchone()
        conn.close()
        if not new:
            print(f"skipped (identical file already in library): {name} = [{article_id}] {art['title']}")
        elif art["duplicate_of"]:
            print(f"added [{article_id}] {art['title']}\n  ⚠ possible duplicate of [{art['duplicate_of']}] "
                  f"{art['orig']} ({art['duplicate_reason']})")
        else:
            print(f"added [{article_id}] {art['title']}")


def cmd_mcp(args):
    from .mcp_server import run

    run(args.user)


def cmd_search(args):
    from . import db
    from .search import search_passages

    library = _library(args.user)
    db.init_db(library)
    conn = db.connect(library)
    hits, err = search_passages(conn, args.query, limit=args.limit)
    if err:
        print(f"(semantic search unavailable: {err})")
    for h in hits:
        sim = f"{h['sim']:.2f}" if h["sim"] is not None else "  - "
        kw = "kw" if h["keyword"] else "  "
        print(f"{sim} {kw} [{h['article_id']}] {h['article']['title'][:50]} | {h['section']} | p.{h['page_start']}")
        print("        " + h["text"][:200].replace("\n", " "))


def cmd_reindex(args):
    from . import db
    from .ingest import embed_missing, ingest_article

    library = _library(args.user)
    db.init_db(library)
    conn = db.connect(library)
    ids = args.ids or [r[0] for r in conn.execute("SELECT id FROM articles ORDER BY id")]
    for article_id in ids:
        try:
            ingest_article(conn, article_id, refresh_metadata=args.metadata)
            print(f"re-indexed [{article_id}]")
        except Exception as e:  # noqa: BLE001 - report the article and go on with the others
            print(f"failed [{article_id}]: {e}", file=sys.stderr)
    n = embed_missing(conn)
    if n:
        print(f"embedded {n} passages that had no vectors")


def cmd_migrate(args):
    dest = libraries.migrate_legacy(args.user)
    print(f"Moved the library into {dest}")


def cmd_account(args):
    from . import accounts

    accounts.init()
    conn = accounts.connect()
    try:
        if args.action == "sign-out-everyone":
            accounts.sign_out_everywhere(conn, None)
            print("Everyone is signed out; connected apps, capture tokens and sign-in links are revoked.")
            return
        if args.action == "list":
            for u in accounts.list_users(conn):
                state = "disabled" if u["disabled"] else ("active" if u["password_hash"] else "invited")
                print(f"{u['username']:<24} {'admin' if u['is_admin'] else 'user':<6} {state}")
            return
        if args.action == "add":
            user = accounts.create_user(conn, args.name, is_admin=args.admin)
        else:
            user = accounts.user_by_name(conn, args.name)
            if user is None:
                raise RuntimeError(f"No account named {args.name}")
        if args.action in ("disable", "enable"):
            accounts.set_disabled(conn, user["id"], args.action == "disable")
            print(f"{user['username']} {args.action}d")
            return
        if user["disabled"]:
            raise RuntimeError(f"{user['username']} is disabled; enable the account first")
        url = accounts.invite_url(accounts.create_invite(conn, user["id"]))
        print(f"Sign-in link for {user['username']} (works once, expires in {accounts.INVITE_DAYS} days):\n{url}")
    except accounts.AccountError as e:
        raise RuntimeError(str(e)) from None
    finally:
        conn.close()


def cmd_claude_config(args):
    entry = _mcp_entry(args.user)
    if not args.install:
        print(json.dumps({"mcpServers": {SERVER_NAME: entry}}, indent=2))
        print(f"\nAdd this to {CLAUDE_CONFIG} (or run `articledb claude-config --install`).")
        return
    data = {}
    if CLAUDE_CONFIG.exists():
        backup = CLAUDE_CONFIG.with_name(f"claude_desktop_config.backup-{datetime.now():%Y%m%d-%H%M%S}.json")
        shutil.copy2(CLAUDE_CONFIG, backup)
        print(f"Backed up existing config to {backup}")
        data = json.loads(CLAUDE_CONFIG.read_text() or "{}")
    data.setdefault("mcpServers", {})[SERVER_NAME] = entry
    CLAUDE_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CLAUDE_CONFIG.write_text(json.dumps(data, indent=2) + "\n")
    print(f"Added '{SERVER_NAME}' to {CLAUDE_CONFIG}. Restart Claude Desktop to load it.")


def cmd_backup(args):
    libraries.require_no_legacy()
    take = libraries.snapshot_with_files if args.with_files else libraries.snapshot
    for copy in take(args.dest):
        print(copy)


def cmd_after_restore(args):
    from . import accounts

    accounts.init()
    moved = libraries.set_aside_unknown()
    for old, new in moved:
        print(f"Set aside: {old} -> {new}")
    if moved:
        print("These libraries are newer than the backup, so no account or project belongs to them. Look whether "
              "you still need them, then delete them.")


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    parser = argparse.ArgumentParser(prog="articledb", description="Personal research-article library")
    sub = parser.add_subparsers(dest="command", required=True)
    user = argparse.ArgumentParser(add_help=False)
    user.add_argument("--user", type=libraries.check_username, default=config.DEFAULT_USER,
                      help=f"whose library to use (default: {config.DEFAULT_USER}, or set ARTICLEDB_USER)")

    p = sub.add_parser("serve", help="run the web interface")
    p.add_argument("--host", default=config.WEB_HOST)
    p.add_argument("--port", type=int, default=config.WEB_PORT)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("add", parents=[user], help="add PDF files (or folders of PDFs) and web pages (by address)")
    p.add_argument("paths", nargs="+")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("mcp", parents=[user],
                       help="run the MCP server over stdio for Claude Desktop (the web app serves it over HTTP at /mcp)")
    p.set_defaults(func=cmd_mcp)

    p = sub.add_parser("search", parents=[user], help="search from the command line")
    p.add_argument("query")
    p.add_argument("--limit", type=int, default=10)
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("reindex", parents=[user], help="re-parse and re-embed articles (all by default)")
    p.add_argument("ids", nargs="*", type=int)
    p.add_argument("--metadata", action="store_true", help="also refresh title/authors/year (overwrites edits)")
    p.set_defaults(func=cmd_reindex)

    p = sub.add_parser("migrate", parents=[user],
                       help="move a single-user library (data/library.db) into a user's library")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("account", help="manage accounts: add, link (new sign-in link), disable, enable, list, "
                                       "sign-out-everyone (after a restore)")
    p.add_argument("action", choices=["add", "link", "disable", "enable", "list", "sign-out-everyone"])
    p.add_argument("name", nargs="?", help="user name (not needed for list and sign-out-everyone)")
    p.add_argument("--admin", action="store_true", help="with add: make the account an administrator")
    p.set_defaults(func=cmd_account)

    p = sub.add_parser("backup", help="copy all databases (accounts and every library) into a folder, safely while serving")
    p.add_argument("dest", type=Path)
    p.add_argument("--with-files", action="store_true",
                   help="also link every PDF and saved page next to them, checked to be complete (dest on the data disk)")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("after-restore", help="set aside the libraries that are newer than a restored accounts.db "
                                             "(articledb-restore does this)")
    p.set_defaults(func=cmd_after_restore)

    p = sub.add_parser("claude-config", parents=[user], help="show or install the Claude Desktop MCP configuration")
    p.add_argument("--install", action="store_true")
    p.set_defaults(func=cmd_claude_config)

    args = parser.parse_args()
    if args.command == "account" and args.action not in ("list", "sign-out-everyone") and not args.name:
        parser.error(f"account {args.action} needs a user name")
    try:
        args.func(args)
    except RuntimeError as e:
        sys.exit(str(e))

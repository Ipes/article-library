# Article Library: the guide

Everything the library does, how to run it, and how it works inside. For a quick look, start with the [README](../README.md).

## Features

- **Hybrid search.** Keyword search (SQLite FTS5) and semantic search (local `bge-m3` embeddings via Ollama, stored in sqlite-vec) are combined into one ranking. The results list shows which articles match, with section, page and snippet for each hit.
- **Highlighted reading.** Articles open in a pdf.js viewer. The words you searched for are highlighted in **yellow**, and the sentences that best match the *meaning* of your query in **light blue**. Your own annotations show in green.
- **Annotations and notes.** Select text in a PDF and attach a note, or keep free-form notes per article. Both are indexed, so they turn up in search and in Claude's answers.
- **Folders.**
  - File articles in nested folders, shown as a tree beside the library list. An article can be in several folders at once, like labels, and **All articles** still lists everything.
  - To file articles in bulk, filter the list, tick **Select all**, and pick a folder under **Move to** or **Add to**. You can also drag articles, or a whole selection, onto a folder.
  - **Moving** takes articles out of the folder you're viewing (from **All articles**: out of every folder) and into the new one. **Adding** keeps them in their other folders: hold Alt (⌥ on a Mac) while dropping, or use **Add to**. **Remove from** takes them out of the folder you're viewing, and dropping on **Unfiled** takes them out of every folder.
  - Deleting a folder moves its articles and subfolders up one level and never deletes an article; articles stay in their other folders. PDFs added while a folder is open go into that folder.
  - Claude can list a folder's articles, including those in its subfolders.
  - Claude can also do the filing: ask it to come up with a folder structure, adjust its proposal, and tell it to apply it. It creates the folders and files all the articles in one step, which you approve in Claude, and tells you how to undo it. It can put an article in several folders, or add articles to a folder without taking them out of the ones they're in.
- **Downloads** are named after the article, e.g. `Vaswani et al. - 2017 - Attention Is All You Need.pdf`.
- **Tags and citations.**
  - Tag articles straight from the library list with the tag icon on each row. It suggests tags you already use, and clicking a tag filters the list.
  - The **Info** tab of an article has a **Cite** box (APA, ACS, Vancouver, Harvard, IEEE, Chicago, BibTeX) with a copy button.
  - Articles with a DOI are formatted by doi.org, so the citation includes volume, issue and pages; only the DOI is sent. arXiv preprints and articles without a DOI are formatted from the library's own details.
- **Duplicate protection.**
  - Adding a byte-identical file is refused.
  - A different file of an article already in the library (another download, preprint vs. published version, an annotated copy) is flagged as a *possible duplicate* once it has been processed.
  - The check matches on DOI, arXiv ID or title, plus a fingerprint of the text: the share of identical 5-word phrases.
  - The flag shows in the library list and as a banner in the article, where you choose **Keep both** or **Delete this copy**.
  - Claude is never shown the same text twice: search skips the text of flagged copies, though your notes on them still count.
- **Claude integration.** Claude can search and read your library and cite its sources down to section and page, with a link that opens the PDF at the highlighted passage. It can also help keep the library in order. It can file articles into folders, and fill in missing or wrong details (title, authors, year, journal, DOI, abstract) from the article's own pages. It can also highlight passages with a note; these are marked *Claude* in the article. Everything it changes is recorded and can be undone. It works two ways:
  - as a **connector** in Claude on the web, desktop and mobile, when the library runs on a server;
  - as a local **MCP server** for Claude Desktop on your own computer.
- **Accounts.** Password sign-in with invite links, an admin page, and one separate library per user.
- **Web pages** *(switched on with `ARTICLEDB_WEB_PAGES`, for everyone (`*`) or per account)*.
  - **Add web page** in the library (or drop a link from another tab onto the list) saves a page.
  - The page is cleaned up: the article and its images are kept; menus, ads, trackers and newsletter boxes go.
  - It is laid out as a PDF with narrow pages that read well on a phone, and from there on it is an article like
    any other: searchable, highlighted, annotatable, in folders, visible to Claude. Author, date and site are
    read from the page.
  - What was captured stays in the library too (`web/<id>/`), so the page survives when it moves or disappears.
  - Saving the same address again is flagged as a possible duplicate. A link to a PDF adds the PDF.
  - Sites that block servers (Reuters, X, LinkedIn, ...), cookie walls and logins: save the page from your
    browser instead, as you see it. The Account page sets this up: a **Save to library** bookmark for desktop
    browsers, and a Shortcut for Safari's share menu (iPhone, iPad, Mac) with a personal *capture token*, a
    key that can only save pages into its owner's library (`POST /api/capture`). Sending a page that the
    server failed to fetch completes that entry.

Search, embeddings and storage all run on your own machine or server. The only outside calls are optional metadata lookups (title, authors, year) on Crossref or arXiv, which send just the article's DOI or arXiv ID. Saving a web page fetches that page and its images, only from public internet addresses (never the server's own network).

## Requirements

- [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you)
- [Ollama](https://ollama.com) with the embedding model: `ollama pull bge-m3`

For a server, Docker is enough; see [DEPLOY.md](../DEPLOY.md).

## Usage on your own computer

```bash
uv sync                                    # install
uv run articledb account add anna --admin  # first account; prints a sign-in link
uv run articledb serve                     # web UI at http://localhost:8484
uv run articledb add ~/Papers              # bulk-add PDFs (files or folders); or drag & drop in the web UI
uv run articledb add https://example.com/a # save a web page
uv run articledb search "why do deeper networks train worse?"
uv run articledb reindex                   # re-parse + re-embed everything (keeps your metadata edits)
```

Search tips: plain questions work best for semantic search. A query made only of `"quoted phrases"` runs as an exact keyword search.

### One library per user

Each user has a separate library in `data/users/<name>/` (its own `library.db` and `pdfs/`). Nothing is shared between libraries.
- The web UI and the Claude connector show the library of whoever is signed in.
- Command-line tools use your login name by default; pick another library with `--user anna` or `ARTICLEDB_USER=anna`.

### Shared projects *(switched on with `ARTICLEDB_PROJECTS`, for everyone (`*`) or per account)*

A project is a library that several accounts work in together, in `data/projects/<id>/`. It works like a
personal library, and personal libraries stay private: articles get into a project by being added to it.
- **Switching:** the menu at the top of the library switches between *My library* and your projects, and
  leads to *New project…* and a project's *Members and settings* (also on **Shared projects**, `/projects`,
  linked from your account page). Pages and API calls take `?project=<id>`. Only members can open a project;
  to anyone else it looks the same as one that doesn't exist.
- **Copying in (and back):** tick articles and choose **Copy to…**, or use the copy button on a folder to copy
  it with its subfolders and articles. Copies are independent of the originals. An article that is in
  several of the copied folders is copied once and filed in each; one that is already there is only filed.
  Text, sections and search vectors are copied as they are (nothing is indexed again) and the PDF is
  hard-linked. *Also copy my highlights and notes* is off by default, and only ever copies your own; they
  are searchable by keyword at once, and by meaning once the background worker has embedded them (moments
  later). Articles that are still being processed are skipped. Copies into the same library take turns, so
  a double-click or two people copying the same articles can't store anything twice.
- **Owners** add and remove members (existing accounts; administrators make accounts), make others owner,
  rename and delete the project, and can remove any article. A project always keeps at least one owner.
- **Members** add, file, highlight, annotate and edit articles, and remove the articles they added.
  Someone who leaves or is removed keeps their name on what they added.
- **Highlights** carry the name of the member who made them (or asked Claude to). Everyone sees all of
  them; only the member whose highlight it is can change or remove it, owners included.
- **Notes:** every member has their own notes box per article, which the other members can read. Each
  member's notes are searchable, under *Notes by &lt;name&gt;*.
- The Admin page lists the projects by number, with their owners, number of members and size; not their names.
- In an article, each highlight shows whose it is, with a colour per person; other people's open read-only.
  The Notes tab has your own notes box, with the other members' notes below it.
- **Claude** works in projects too: every connector tool takes a `library` (a project's name or number), and
  `list_libraries` lists them. Claude reads everyone's highlights and notes there, but changes only the
  user's own (and the ones it added for them). It can't manage members or delete projects.

New PDFs are indexed one at a time by a background worker that takes turns between libraries (users' and
projects'), so a large import in one library doesn't hold up the others.

Libraries made by the first, single-user version live directly in `data/`. Move one into a user's library once with:

```bash
uv run articledb migrate --user anna
```

### Accounts

The web UI requires signing in. An administrator creates each account and gets a one-time sign-in link to send to the new user, who opens it and chooses a password. Create the first (administrator) account from the command line:

```bash
uv run articledb account add anna --admin   # prints a sign-in link
uv run articledb account add anna           # more users: here, or on the Admin page (/admin)
uv run articledb account link anna          # new link, e.g. for a forgotten password
uv run articledb account disable anna       # signs out at once and cuts off Claude; `enable` undoes it
uv run articledb account list
```

- An account named like an existing library folder (for example one made by `migrate`) gets that library.
- Administrators manage users on the **Admin** page (`/admin`). The page shows how many articles each library holds and how much space it takes, not what is in it. A *Reset password* link opens the account for whoever uses it, so send it only to its owner.
- Everyone can change their password, find their Claude connector address, and disconnect apps on **Your account** (`/account`).

How sign-in is protected:
- **What is stored:** passwords as scrypt hashes; sign-in links and sessions only as SHA-256 hashes. All of this lives in `data/accounts.db`.
- **Lifetimes:** sign-in links work once and expire after 7 days. Sessions last 30 days.
- **Wrong passwords:** after five wrong passwords from one address, sign-in from that address is paused for 15 minutes. An account is only paused for everyone after 100 wrong passwords from all addresses together.
- **Cookies and forms:** cookies are HttpOnly, `SameSite=Lax`, and *Secure* when `ARTICLEDB_PUBLIC_URL` starts with `https://`. Requests from other sites that would change something are refused.
- **The public address:** set `ARTICLEDB_PUBLIC_URL` to the address people use, since sign-in links are built from it.

## Connect to Claude

### Connector (web, desktop and mobile)

The web app serves the library as a remote MCP connector at `<ARTICLEDB_PUBLIC_URL>/mcp`. Each person adds it to Claude themselves and signs in with their own account, so Claude only ever sees that person's library:

1. In Claude: **Settings → Connectors → Add custom connector**. Enter the address shown on your account page, for example `https://library.yourdomain.com/mcp`. Keep the defaults: *Sign in now* and *Register automatically*.
2. Claude opens the library's sign-in page; sign in and click **Allow**.
3. The connector syncs to Claude Desktop and the mobile app. Disconnect it any time under **Connected apps** on your account page.
   Lost a device? **Sign out everywhere and disconnect apps** on the account page ends every session, disconnects Claude and revokes capture tokens. Changing your password signs out your other devices.

If Claude says *Account mismatch*, the browser is signed in to a different Claude account than the app. Sign in to claude.ai in the browser with the same account and try again.

How it works:
- **Sign-in:** Claude registers itself (OAuth dynamic client registration with PKCE), the user approves on a consent page, and Claude receives an access token and a refresh token.
- **Tokens:**
  - Lifetimes: access tokens last 1 hour; refresh tokens last 90 days and are replaced each time they're used.
  - Scope: tokens are valid only for this server's `/mcp` address and are stored as hashes.
  - Ownership: they belong to the user who approved them. Disabling an account cuts off its connectors too.
- **Who can connect:** only apps that send users back to `claude.ai` or `claude.com` (or a local address) can register. Set `ARTICLEDB_OAUTH_REDIRECT_HOSTS` to change that.

Claude's servers make these calls, so the library must be reachable from the internet over HTTPS ([DEPLOY.md](../DEPLOY.md)). To test from your own computer, a temporary Cloudflare tunnel works:

```bash
cloudflared tunnel --url http://localhost:8484        # prints https://<random>.trycloudflare.com
ARTICLEDB_PUBLIC_URL=https://<random>.trycloudflare.com uv run articledb serve
```

### Local MCP server (Claude Desktop, same computer)

```bash
uv run articledb claude-config            # print the config snippet
uv run articledb claude-config --install  # add it to Claude Desktop (backs up the existing config)
```

Restart Claude Desktop afterwards.
- Claude Desktop starts this server itself. It reads the local library directly (of `--user`, default your login name) and only needs Ollama to be running.
- The "Open" links in its answers go to the local web UI, so keep `articledb serve` running for them to work.
- Don't use it next to the connector for the same person: they would be two separate libraries.

### What Claude can do

Ask things like *"What do my articles say about residual connections? Cite sections and pages."*, *"Suggest folders for my unfiled articles."*, *"Copy my Methods folder into the Ageing project."* or *"Fill in the missing details of my articles from their first pages."*

Claude can change nearly everything, because every change is recorded and can be undone (see **History, undo and the trash** below). Its instructions ask it to say what it is about to do before larger changes, and to report afterwards what it changed and how to undo it. It can't manage accounts or project members, delete a project, or empty the trash. In a shared project it reads everyone's highlights and notes, but changes only the user's own, like the web app.

Every tool takes an optional `library`: the user's own (the default) or a shared project they are in, by name or number. Claude gets these tools:

| Tool | Purpose |
| --- | --- |
| `list_libraries` | The user's own library and the shared projects they are in |
| `search_library` | Hybrid search. Returns passages with article, authors, year, section path, page, passage ID and link |
| `list_articles` | Browse or filter the library |
| `get_article` | Metadata, abstract, section outline with pages, notes (in a project: every member's) |
| `read_section` | Full text of a section, e.g. `"3.2"` or `"Methods"`, with page markers |
| `get_passage` | One passage plus its surrounding context |
| `find_similar_passages` | Passages elsewhere in the library closest in meaning to a given passage, optionally focused on one idea in it |
| `read_pages` | The raw text of PDF pages, title block and footers included, to find an article's details |
| `get_annotations` | Highlights and notes, each saying whose it is |
| `list_folders` | The folder tree, with article counts |
| `organize_articles` | Applies a folder plan in one go: creates missing folders and files articles into them. All or nothing |
| `rename_folder` / `delete_folder` | Rename or move a folder; delete one (its articles move up, none is deleted) |
| `update_article_info` | Corrects or completes title, authors, year, journal, DOI, arXiv ID, abstract or tags, and shows the old values |
| `add_annotation` | Highlights a quoted passage with a note, marked as added by Claude |
| `update_annotation` / `delete_annotation` | Change the note or colour of a highlight, or remove one (the user's own or Claude's; in a project, never another member's) |
| `write_notes` | Writes or adds to the user's own notes on an article (in a project: their own notes box) |
| `delete_articles` | Moves articles to the trash |
| `list_trash` / `restore_articles` | What is in the trash; bring articles back with their highlights, notes and folders |
| `copy_articles` | Copies articles or whole folders between the user's own library and their projects |
| `resolve_duplicate` | Keep both, or move the duplicate copy to the trash |
| `save_web_page` | Saves a web page by its address (accounts trying out web pages) |
| `show_history` / `undo_change` | Recent changes to the library, and undoing one |

`list_articles` can also show the start of each abstract, filter on a folder or on **Unfiled**, and list the articles with missing details. Claude normally asks you to approve the tools that make changes; in its connector settings you can allow them always.

### History, undo and the trash

- **History:** every change to a library is recorded: details, notes, highlights, folders and filing, articles added and deleted. That covers people in the web app and Claude through the connector. One click, or one Claude action, is one step, however many articles it touched. The **History & undo** link under the folders shows the last 30 days, filterable to Claude's changes.
- **Undo** puts a step's changes back and rebuilds the search data.
  - When something was changed again since, it explains and offers **Undo anyway**.
  - An undo is itself a step, so it can be undone.
  - Claude can do the same with `show_history` and `undo_change`.
  - In a shared project, undo follows the same rules as editing: nobody can undo into another member's highlights or notes, and only an owner or whoever added an article can undo it into the trash.
- **Trash:** deleting an article moves it to the library's trash for 30 days.
  - **Restore** (or undoing the deletion) brings it back under its old number with its highlights, notes and folders. Restoring is instant: its text and search data are kept in the trash.
  - Only people can remove articles from the trash for good, not Claude. In a shared project, only an owner or whoever deleted an article can remove it for good, and only owners can empty the trash; any member can restore.
- **Storage:** each library's trash is a small library in `trash/` next to it, included in the backups. History and trash older than 30 days are tidied away daily.
- **How it works:** while a request or a Claude call is running, temporary SQLite triggers copy every changed row, before and after, into the library's `history_changes` table (`journal.py`). So no code path can forget to record a change.

## Running it on a server

[DEPLOY.md](../DEPLOY.md) sets up the library for a team on one server:
- **The server:** an Oracle Cloud *Always Free* ARM server, running Docker Compose.
- **The public address:** a Cloudflare Tunnel, so the server needs no open ports.
- **Backups:** nightly to Cloudflare R2.

`articledb backup <folder>` makes consistent copies of all databases while the server keeps running.

## Configuration (environment variables)

| Variable | Default |
| --- | --- |
| `ARTICLEDB_DATA` | `./data` (holds `accounts.db`, `users/<name>/` and `projects/<id>/`, each with `library.db` + `pdfs/`; back up this folder) |
| `ARTICLEDB_USER` | your login name (the library used by the command line and the local MCP server) |
| `ARTICLEDB_HOST` / `ARTICLEDB_PORT` | `127.0.0.1` / `8484` (where `articledb serve` listens; the Docker image uses `0.0.0.0`) |
| `ARTICLEDB_PUBLIC_URL` | `http://localhost:8484` (the address people and Claude use: links in answers, sign-in links, the connector) |
| `ARTICLEDB_OLLAMA_URL` | `http://localhost:11434` |
| `ARTICLEDB_EMBED_MODEL` / `ARTICLEDB_EMBED_DIM` | `bge-m3` / `1024` |
| `ARTICLEDB_OAUTH_REDIRECT_HOSTS` | `claude.ai,claude.com,localhost,127.0.0.1` (apps allowed to connect) |
| `ARTICLEDB_CLIENT_IP_HEADER` | empty. Behind a proxy, name the header holding the visitor's address (`cf-connecting-ip` for Cloudflare, `x-forwarded-for`), so failed sign-ins count per visitor. Set it only when the server can't be reached without that proxy |
| `ARTICLEDB_ONLINE_METADATA` | `1` (set to `0` to skip Crossref/arXiv lookups) |
| `ARTICLEDB_WEB_PAGES` | empty: nobody. Accounts that can save web pages, comma-separated, or `*` for everyone. The command line (`articledb add <address>`) always can |
| `ARTICLEDB_PROJECTS` | empty: nobody. Accounts that can use shared projects, comma-separated, or `*` for everyone |

## How it works

### Search and highlights

- **Parsing:** `pdfparse.py` uses PyMuPDF to rebuild each article's structure:
  - It finds the title, the section hierarchy (from the PDF outline, or else from numbering, font size and weight), figure and table captions, and running headers. Figure labels are dropped.
  - It splits the text into passages of about 200 words and records the position of every line, so any sentence can be highlighted on the page.
  - Reference lists are left out of the index.
- **Ranking:**
  - Each passage is embedded together with its article title and section path.
  - Searches combine BM25 and vector rankings using reciprocal rank fusion.
  - A keyword hit must contain at least half of the query terms, so long questions don't match on one common word.
- **Highlights:** light-blue highlights are chosen by embedding the sentences of the best-matching passages (cached) and painting the ones closest to your query.
- **Limits:**
  - Figures themselves aren't analysed; only their captions and surrounding text are indexed.
  - Scanned PDFs without a text layer would need OCR first.
- **PDF caching:** a stored PDF never changes, so browsers keep it and only check whether it is still current when an article is opened again.

### Code layout (`src/articledb/`)

| Module | Role |
| --- | --- |
| `server.py` | Web UI and JSON API (FastAPI). Mounts the sign-in pages, the OAuth endpoints and the MCP connector |
| `webauth.py` | Login, invite, account and admin pages; `current_user`; the same-origin check and the login throttle |
| `accounts.py` | Users, sign-in links, sessions and the OAuth tables in `accounts.db` |
| `oauth.py` | OAuth authorization server for the Claude connector, the consent page, connected apps |
| `mcp_server.py` | The Claude tools; served over HTTP at `/mcp` (connector) or over stdio (`articledb mcp`) |
| `libraries.py` | One folder per user's library, migration from the single-user layout, usage, `snapshot` for backups |
| `db.py` | SQLite schema (articles, sections, passages, annotations, FTS5 and sqlite-vec indexes) |
| `ingest.py` | Adding and deleting articles; the round-robin `IngestWorker` |
| `pdfparse.py` | PDF → sections, passages and line positions |
| `webpages.py` | Saving web pages: guarded fetching, cleaning (trafilatura plus an image pass), the reading PDF |
| `capture.py` | Saving a page from the browser: the Shortcut's endpoint, the bookmarklet's window, capture tokens on the Account page |
| `embed.py` | Embeddings through Ollama, with a cache |
| `search.py` | Hybrid search and in-article highlights |
| `metadata.py` / `citations.py` / `duplicates.py` | Bibliographic details, citation styles, duplicate detection |
| `cli.py` | The `articledb` command |
| `static/` | Browser code (`library.js`, `viewer.js`, `common.js`, pdf.js in `vendor/`) |

Deployment files: `Dockerfile`, `compose.yaml`, `.env.example`, `deploy/backup.sh`, `deploy/restore.sh` (see [DEPLOY.md](../DEPLOY.md)).

## Development

```bash
uv run pytest            # tests (Ollama and the metadata lookups are faked)
uvx ruff check src tests # lint
```

The tests run the connector's full OAuth flow the way Claude does. They also check that libraries stay separate and that the login throttle and the cross-site check work.

To update the server after a change, see *Update to a new version* in [DEPLOY.md](../DEPLOY.md).

## Licence

AGPL-3.0-or-later; see the [README](../README.md#licence) and [LICENSE](../LICENSE).

# Running the library on a server

One server runs everything with Docker Compose (`compose.yaml`):

| Service | What it does |
| --- | --- |
| `app` | The web app, the Claude connector (`/mcp`) and the ingest queue. It listens only on `127.0.0.1:8484` of the server |
| `ollama` (+ `ollama-model`) | The bge-m3 embedding model, downloaded on the first start |
| `tunnel` | Cloudflare Tunnel. It connects *out* to Cloudflare, which serves `https://library.yourdomain.com`; the server needs no open ports and no certificates |
| `backup` | Copies every library to Cloudflare R2 each night; it stays idle until the R2 settings are filled in |

All data (accounts and every user's library) lives in the Docker volume `library`. The settings, including secrets, are in `.env` next to `compose.yaml`; that file is never committed.

The guide uses an Oracle Cloud *Always Free* ARM server, which is enough for dozens of users. Any Linux server with Docker works the same way. A Hetzner CAX21, at about €7/month, is an option if Oracle has no free capacity.

## 1. The server (Oracle Cloud)

1. In the Oracle Cloud console: **Compute → Instances → Create instance**.
   - **Image:** Canonical Ubuntu 24.04 (the full image, not *Minimal*). Oracle picks the ARM build for the Ampere shape.
   - **Shape:** **Ampere** → `VM.Standard.A1.Flex`, 4 OCPUs and 24 GB memory.
     - A new free-tier account may be limited to 2 OCPUs and 12 GB; the form shows a *Service limits* warning then.
     - Upgrading to Pay As You Go raises the limit. Check **Billing → Cost analysis** afterwards to confirm it stays at €0.
   - **Networking:** create a new virtual cloud network with a public subnet. The form may not let you turn on a public IPv4 address while the network is still being created; add one after the instance has started (step 2).
   - **SSH keys:** paste a public key. We use a dedicated key, made with `ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_articledb`.
   - **Boot volume:** 100 GB (the free allowance is 200 GB in total).
2. **Public IP:**
   - **Add one:** if the instance has no public IP, open it → **Networking** → the VNIC → **IPv4 addresses** → edit the primary address → *Ephemeral public IP*.
   - **Make it permanent:** an ephemeral IP changes when the instance is stopped, and can't be converted. First create one under **Networking → IP management → Reserved public IPs → Reserve public IP address**. Then edit the primary address: choose *No public IP* and **Update**, edit it again, choose *Reserved public IP* with the new address, and **Update**. In between the server has no internet, so the tunnel drops for a minute. Only SSH uses this address; the website goes through the tunnel.
3. **"Out of capacity"** means no free ARM servers are available in that availability domain right now. Try the other ADs, or try again later; it often works after a while, and sooner on Pay As You Go.
4. **Pay As You Go:** free-tier accounts can lose a server that sits nearly idle for a week. Upgrading prevents that, and the server still costs nothing while you stay within the Always Free limits. Set a budget alert (for example €1) to be sure.
5. Log in and install Docker:

   ```sh
   ssh -i ~/.ssh/id_ed25519_articledb ubuntu@<server-ip>
   sudo apt update && sudo apt install -y docker.io docker-compose-v2 git
   sudo usermod -aG docker ubuntu && exit    # log in again so this takes effect
   ```

6. Copy the code to the server:

   ```sh
   git clone https://github.com/Ipes/article-library.git && cd article-library
   git config pull.ff only
   ```

   If you change the code, clone your own repository instead (for a private one, give the server a read-only deploy key).

## 2. The address (Cloudflare Tunnel)

1. **Domain:** add your domain to a free Cloudflare account and point the domain's nameservers at Cloudflare (at the registrar where you bought it). Wait until Cloudflare shows the domain as active.
2. **Create the tunnel:** **Zero Trust → Networks → Tunnels** (sometimes called *Connectors*) → **Create a tunnel** → *Cloudflared*. Name it, for example `articledb`; the name is only a label.
3. **Token:** choose **Docker** as the environment and copy the **token**: the long string (starting with `eyJ`) after `--token` in the command shown. You don't need to run that command.
   - The short `xxxxxxxx-xxxx-…` code is the tunnel *ID*, not the token.
   - Treat the token as a password: anyone who has it can serve your address.
4. **Route the address:** on the tunnel, open **Routes** (*Published application routes*) → **Add route** → **Published application**, and fill in:
   - Subdomain: `library`
   - Domain: your domain
   - Path: empty
   - **Service URL: `http://app:8484`**, including `http://`
   - Saving creates the DNS record.

## 3. Backups (Cloudflare R2, recommended)

1. **R2 → Create bucket**, for example `articledb-backup`.
2. **R2 → Manage API tokens → Create API token** with *Object Read & Write*, limited to that bucket. Note the **Access Key ID**, the **Secret Access Key** and your **Account ID**, which is shown on the R2 overview page.

On a newly activated R2 account the endpoint can refuse connections (`tls: handshake failure`) for the first minute or so; just run the backup again.

What gets backed up:
- **Databases:** each night (at `BACKUP_TIME`, UTC) the `backup` service stores consistent copies of all databases under `databases/<date>/`. It keeps those of the last `KEEP_DAILY` days (7), and before that the newest of each week, up to `KEEP_DAYS` days (30). Every copy is a full one, so together they can take more space than the PDFs.
- **PDFs:** `users/<name>/pdfs/` mirrors the PDFs in the library. A PDF that was deleted from the library moves to `deleted/<date>/` and is kept there `KEEP_DAYS` days too, so every kept database can be restored completely; the restore script brings those PDFs back as well.
- **Shared projects:** the same, with `projects/<id>/` and `deleted-projects/<date>/`. Deleting a project removes its folder from the server; its PDFs then wait in `deleted-projects/<date>/` and its database in the dated database copies.
- **One moment in time:** the databases are copied first, then every PDF and saved page they refer to is hard-linked next to them (`data/.backup-stage/`, no extra space) and checked against them. If an article is deleted in between, it is all taken again. Files go up first and the dated database folder last, so a database folder is only there once its files are. A file that is missing from the library itself is listed in `databases/<date>/missing-files.txt` (and in the backup log) rather than stopping the backup.
- **After a restore** everyone is signed out, and Claude connections, capture tokens and sign-in links are revoked (an older `accounts.db` could otherwise bring back access that was taken away since). People sign in again and reconnect Claude.
- **Newer than the backup:** libraries of accounts and projects that were made after the day you restore are moved to `/data/set-aside/<time>/`, because a new project could otherwise open them. The restore script lists them. Look whether you still need them, then delete them; they are not in the backups.
- **Who has access** goes back to that day too. Accounts you disabled since are active again, and people who left a project are back in it. Check both.
- **Space:** the bucket holds the current PDFs plus about 11 database copies; older copies are deleted on each run. Check with `docker compose exec backup rclone size r2:articledb-backup`.

## 4. Start

On the server, in `article-library/`:

```sh
cp .env.example .env && chmod 600 .env
nano .env          # PUBLIC_URL=https://library.yourdomain.com, TUNNEL_TOKEN, and the R2 settings
docker compose up -d --build
docker compose ps  # app, ollama, tunnel and backup "running"/"healthy"
```

The first start builds the app and downloads the embedding model, which takes a few minutes. Then create your administrator account:

```sh
docker compose exec app articledb account add <name> --admin
```

It prints a sign-in link. Open it, choose a password, and you're in. Next:

- **Colleagues:** invite them from the **Admin** page. Each gets a link that works once and expires in 7 days.
- **Claude:** add `https://library.yourdomain.com/mcp` as a custom connector (see [the guide](docs/GUIDE.md#connect-to-claude)). Each colleague does the same with their own account.
- **Backups:** check them once with `docker compose exec backup articledb-backup --now`.

### Moving an existing library to the server

Make consistent copies of the databases on the old machine, add the PDFs, copy everything over and load it into the volume. Do this **before** the first start, or with `app` stopped:

```sh
# on the old machine, in the project folder
uv run articledb backup /tmp/move/data
rsync -a --include '*/' --include '*.pdf' --exclude '*' data/users/ /tmp/move/data/users/
rsync -a -e "ssh -i ~/.ssh/id_ed25519_articledb" /tmp/move/data/ ubuntu@<server-ip>:import/

# on the server, in article-library/
docker compose run --rm --no-deps -v $HOME/import:/import:ro backup sh -c 'cp -a /import/. /data/'
docker compose up -d && rm -rf ~/import
```

Accounts and passwords come along with `accounts.db`. Claude connectors must be added again, because tokens are tied to the old address.

## A large collection at once

Uploading works for any number of PDFs, but the server indexes about 100 an hour: 10,000 articles take 3 to 5 days. Searches go first, so others hardly notice. A Mac with Apple silicon is several times faster, and PDFs over 95 MB (too large for Cloudflare) can come along too:

1. On the Admin page, create the account and set its storage limit (in GB). The user must not have signed in yet, as signing in creates an empty library.
2. On the Mac, with Ollama running, index the PDFs into a separate folder. It can be stopped and started again; files that are in already are skipped:

   ```sh
   ARTICLEDB_DATA=~/import-library uv run articledb add --user <name> /path/to/the/pdfs
   sqlite3 ~/import-library/users/<name>/library.db "PRAGMA wal_checkpoint(TRUNCATE)"
   rsync -a --progress ~/import-library/users/<name>/ ubuntu@<server-ip>:import/<name>/
   ```

3. On the server, put the library in place, then send the sign-in link:

   ```sh
   docker compose run --rm --no-deps -v $HOME/import:/import:ro backup \
     sh -c 'test ! -e /data/users/<name>/library.db && mkdir -p /data/users && cp -a /import/<name> /data/users/'
   ```

   Remove `~/import/<name>` once the library works. Until then it is on the disk twice, so check the free space first (`df -h`).

## Offering it to others

- **Storage limits:** `QUOTA_GB` in `.env` (5) applies to every account; the Admin page sets a different limit for one. The trash and the shared projects an account created count too.
- **Terms and privacy policy:** fill in the `OPERATOR_` settings in `.env` and they are online at `/terms` and `/privacy`, linked from the pages; new users agree when they choose their password. Read them first (`src/articledb/legal.py`): they describe how this program works, but they are not legal advice.
- **Source code:** the program uses PyMuPDF, which is licensed under the AGPL, and so is this program. Everyone who uses your server must be able to get the source of the version it runs. Put that version in a public repository and its address in `SOURCE_URL`; the pages then link to it. `deploy/publish-source.sh` copies the current commit into a checkout of that repository, without the files marked `export-ignore` in `.gitattributes`.

## Day-to-day

| Task | Command (on the server, in `article-library/`) |
| --- | --- |
| Update to a new version | On the Mac, test in the server's image first (its SQLite is older than the Mac's): `docker build -t articledb . && deploy/test-in-image.sh`. Then merge into `main` and push, and on the server `git pull && docker compose up -d --build` |
| See what's happening | `docker compose logs -f app` (or `tunnel`, `backup`, `ollama`) |
| New sign-in link (forgotten password) | Admin page → *Reset password*, or `docker compose exec app articledb account link <name>` |
| Accounts | `docker compose exec app articledb account list` |
| Search from the command line | `docker compose exec app articledb search --user <name> "query"` |
| Back up now | `docker compose exec backup articledb-backup --now` |
| Restore (latest, or a date) | `docker compose stop app tunnel`<br>`docker compose run --rm --no-deps backup articledb-restore [YYYY-MM-DD]`<br>`docker compose up -d` |
| Change a setting in `.env` | `docker compose up -d` (recreates the containers whose settings changed) |
| Web UI without the tunnel | `ssh -i ~/.ssh/id_ed25519_articledb -L 8484:127.0.0.1:8484 ubuntu@<server-ip>`, then open http://localhost:8484 (sign-in links still use `PUBLIC_URL`) |
| Disk use | `docker system df -v` and the Admin page (space per library) |

## Good to know

- **Uploads** through Cloudflare are limited to 100 MB per request. The web UI sends dropped files in batches of at most 5 files or 40 MB, so only a single PDF over 100 MB is refused.
- **Speed:**
  - Pages take about 0.1 s through Cloudflare, and a search about a second.
  - The server indexes new PDFs on its CPU, which is slower than a Mac's GPU. Uploads go into a queue that takes turns between users, so one person's large upload doesn't hold up everyone else.
  - On a slow connection the first opening of an article is the slow part: PDFs average a few MB. Browsers keep them afterwards.
- **Security:**
  - Only Cloudflare reaches the app, and the server accepts SSH only.
  - After 5 wrong passwords only that visitor's internet address is paused, for 15 minutes, thanks to `ARTICLEDB_CLIENT_IP_HEADER=cf-connecting-ip` in `compose.yaml`. An account itself is only paused after 100 wrong passwords from all addresses together. So someone with 20 or more addresses can still lock a person out for a while.
  - Requests have a maximum size, and apps can only register so often (`src/articledb/limits.py`). As a last resort the `app` service may use 4 GB of memory; `APP_MEMORY` in `.env` changes that.
  - Keep Ubuntu updated with `sudo apt upgrade`, or turn on unattended upgrades.
- **The address doesn't resolve right after you add the route.** If you looked it up *before* the route existed, your computer or DNS service may remember "doesn't exist" for up to 30 minutes. Tailscale's DNS (100.100.100.100) does this too. Wait, reconnect Tailscale, or try from a phone on mobile data.
- **If Claude can't connect** while the web UI works:
  - Check that `PUBLIC_URL` matches the address exactly (`https://`, no trailing slash).
  - In Cloudflare, make sure bot protection (*Bot Fight Mode*) doesn't block requests to `/mcp`.

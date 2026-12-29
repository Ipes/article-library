#!/bin/sh
# Restores all libraries from the R2 backup of a day (default: the latest). Stop the app first:
#   docker compose stop app tunnel
#   docker compose run --rm --no-deps backup articledb-restore [YYYY-MM-DD]
#   docker compose up -d
set -eu
DATA=${ARTICLEDB_DATA:-/data}
APP=${APP_URL:-http://app:8484}

if python -c "import urllib.request; urllib.request.urlopen('$APP/login', timeout=3)" 2>/dev/null; then
  echo "The app is still running. Stop it first: docker compose stop app tunnel" >&2
  exit 1
fi

day=${1:-$(rclone lsf "r2:$R2_BUCKET/databases" --dirs-only | sort | tail -n 1 | tr -d /)}
if [ -z "$day" ]; then
  echo "No backups found in r2:$R2_BUCKET/databases" >&2
  exit 1
fi

if ! rclone lsf "r2:$R2_BUCKET/databases" --dirs-only | grep -qx "$day/"; then
  echo "There is no backup of $day. These days can be restored:" >&2
  rclone lsf "r2:$R2_BUCKET/databases" --dirs-only | tr -d / >&2
  exit 1
fi

echo "Restoring the backup of $day ..."
rclone copy "r2:$R2_BUCKET/users" "$DATA/users"
rclone copy "r2:$R2_BUCKET/projects" "$DATA/projects"  # empty before the first shared project
# PDFs deleted after that day's backup are still in that day's database; they wait under
# deleted/<date>/ (deleted-projects/<date>/ for shared projects), from that same day on.
restore_deleted() {
  rclone lsf "r2:$R2_BUCKET/$1" --dirs-only 2>/dev/null | tr -d / | while read -r gone; do
    if [ "$(echo "$gone" | tr -d -)" -ge "$(echo "$day" | tr -d -)" ]; then
      rclone copy "r2:$R2_BUCKET/$1/$gone" "$DATA/$2"
    fi
  done
}
restore_deleted deleted users
restore_deleted deleted-projects projects
# A write-ahead log left from the current database would be applied to the restored one.
find "$DATA" \( -name '*.db-wal' -o -name '*.db-shm' \) -delete
rclone copy --ignore-times "r2:$R2_BUCKET/databases/$day" "$DATA" --include "*.db"
# Users and projects made after that day are not in the restored accounts.db, but their folders are still
# here (or came along from the bucket). A new project would get the number, and so the articles, of one of them.
articledb after-restore
# The restored accounts.db may hold sessions, Claude connections and capture tokens that were
# revoked after that day: end them all. Everyone signs in again and reconnects Claude.
articledb account sign-out-everyone
echo "Restored. Everyone has to sign in again (and reconnect Claude)."
echo "Accounts you disabled and people who left a project after $day have their access back: look at the"
echo "Admin page and ask the owners of the projects to check their members. Start the app: docker compose up -d"

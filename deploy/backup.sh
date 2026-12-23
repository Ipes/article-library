#!/bin/sh
# Backs up every library to Cloudflare R2, nightly at BACKUP_TIME (UTC), or once with --now.
#   r2:<bucket>/databases/<date>/  consistent copies of accounts.db and each library.db, uploaded last:
#                                  once it is there, every file those databases refer to is too
#   r2:<bucket>/users/<name>/pdfs/ the PDFs as they are now
#   r2:<bucket>/users/<name>/web/  saved web pages: the page as captured, its images, its details
#   r2:<bucket>/projects/<id>/     the same for each shared project: pdfs/ and web/
#   (each library's trash/ too: deleted articles wait there 30 days with their PDF and web page)
#   r2:<bucket>/deleted/<date>/    PDFs and web pages deleted from the library since the previous backup
#   r2:<bucket>/deleted-projects/<date>/  the same for shared projects
# Databases are kept for each of the last KEEP_DAILY days, and before that one a week (the newest of
# each week), up to KEEP_DAYS days. Each daily copy is a full one, so this keeps large libraries
# affordable. Deleted files are kept KEEP_DAYS days, so every kept database can still be restored with
# all its PDFs, and nothing piles up for longer than that.
# The files are uploaded from a staged copy (hard links, so no extra space) taken right after the
# databases and checked against them, not from the live folders, which may change meanwhile.
set -eu
DATA=${ARTICLEDB_DATA:-/data}
KEEP_DAYS=${KEEP_DAYS:-30}
KEEP_DAILY=${KEEP_DAILY:-7}

if [ -z "${R2_BUCKET:-}" ] || [ -z "${RCLONE_CONFIG_R2_ACCESS_KEY_ID:-}" ]; then
  echo "Backups are off: fill in the R2_ settings in .env to turn them on."
  [ "${1:-}" = "--now" ] && exit 0
  exec sleep infinity
fi

# Deletes the dated folders under r2:<bucket>/$1 that are older than KEEP_DAYS days.
prune() {
  cutoff=$(date -u -d "-$KEEP_DAYS days" +%Y%m%d)
  rclone lsf "r2:$R2_BUCKET/$1" --dirs-only 2>/dev/null | tr -d / | while read -r day; do
    case $day in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;; *) continue ;; esac
    if [ "$(echo "$day" | tr -d -)" -lt "$cutoff" ]; then
      rclone delete "r2:$R2_BUCKET/$1/$day"  # R2 has no real folders, so they go with their files
    fi
  done
}

# Of the databases older than KEEP_DAILY days, keeps only the newest of each week.
thin_databases() {
  cutoff=$(date -u -d "-$KEEP_DAILY days" +%Y%m%d)
  last_week=""
  rclone lsf "r2:$R2_BUCKET/databases" --dirs-only 2>/dev/null | tr -d / | sort -r | while read -r day; do
    case $day in [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]) ;; *) continue ;; esac
    week=$(date -u -d "$day" +%G-%V)
    if [ "$(echo "$day" | tr -d -)" -lt "$cutoff" ] && [ "$week" = "$last_week" ]; then
      rclone delete "r2:$R2_BUCKET/databases/$day"
    fi
    last_week=$week
  done
}

if [ "${1:-}" = "--prune" ]; then  # only the clearing up (used by the tests)
  prune databases
  thin_databases
  exit 0
fi

if [ "${1:-}" = "--now" ]; then
  stage="$DATA/.backup-stage"  # on the data disk, for the hard links
  rm -rf "$stage"
  trap 'rm -rf "$stage"' EXIT
  day=$(date -u +%F)
  articledb backup --with-files "$stage" >/dev/null
  mkdir -p "$stage/users" "$stage/projects"
  rclone sync "$stage/users" "r2:$R2_BUCKET/users" --include "*/pdfs/*.pdf" --include "*/web/**" \
    --include "*/trash/pdfs/*.pdf" --include "*/trash/web/**" \
    --backup-dir "r2:$R2_BUCKET/deleted/$day"
  rclone sync "$stage/projects" "r2:$R2_BUCKET/projects" --include "*/pdfs/*.pdf" --include "*/web/**" \
    --include "*/trash/pdfs/*.pdf" --include "*/trash/web/**" \
    --backup-dir "r2:$R2_BUCKET/deleted-projects/$day"
  rclone copy "$stage" "r2:$R2_BUCKET/databases/$day" --include "*.db" --include "missing-files.txt"
  prune databases
  thin_databases
  prune deleted
  prune deleted-projects
  echo "$(date -u '+%F %T') backed up to r2:$R2_BUCKET/databases/$day"
  exit 0
fi

echo "Backing up to r2:$R2_BUCKET every day at ${BACKUP_TIME:-02:30} UTC, keeping $KEEP_DAILY days and then one a week, up to $KEEP_DAYS days."
while true; do
  now=$(date -u +%s)
  next=$(date -u -d "$(date -u +%F) ${BACKUP_TIME:-02:30}" +%s)
  [ "$next" -gt "$now" ] || next=$((next + 86400))
  sleep $((next - now))
  "$0" --now || echo "$(date -u '+%F %T') backup FAILED" >&2
done

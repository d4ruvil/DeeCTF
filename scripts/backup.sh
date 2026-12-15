#!/usr/bin/env bash
# DeeCTF backup: database dump + uploads (challenge files, author submissions), kept outside the repo.
#   scripts/backup.sh                  make one backup now
#   scripts/backup.sh --install-cron   also run it every day at 03:00 (crontab of the current user)
#   scripts/backup.sh --remove-cron    stop the daily run
# Env: BACKUP_DIR (default ~/deectf-backups), KEEP (how many of each to keep, default 14).
# Restore DB:   gunzip -c db-*.sql.gz | docker compose exec -T db sh -c 'mariadb -uroot -p"$MARIADB_ROOT_PASSWORD"'
# Restore files: docker compose exec -T ctfd tar xzf - -C /var/uploads < uploads-*.tar.gz
set -euo pipefail
cd "$(dirname "$0")/.."
BACKUP_DIR="${BACKUP_DIR:-$HOME/deectf-backups}"
KEEP="${KEEP:-14}"
LINE="0 3 * * * $(pwd)/scripts/backup.sh >> $BACKUP_DIR/backup.log 2>&1"

case "${1:-}" in
  --install-cron) mkdir -p "$BACKUP_DIR"
    { crontab -l 2>/dev/null | grep -vF "$(pwd)/scripts/backup.sh" || true; echo "$LINE"; } | crontab -
    echo "daily backup at 03:00 installed (crontab -l to see it)";;
  --remove-cron) { crontab -l 2>/dev/null | grep -vF "$(pwd)/scripts/backup.sh" || true; } | crontab -
    echo "daily backup removed"; exit 0;;
esac

umask 077
mkdir -p "$BACKUP_DIR"
ts=$(date +%F-%H%M)
db="$BACKUP_DIR/db-$ts.sql.gz" up="$BACKUP_DIR/uploads-$ts.tar.gz"

# The password is read inside the db container: it never appears on this host's command line.
docker compose exec -T db sh -c 'mariadb-dump -uroot -p"$MARIADB_ROOT_PASSWORD" --single-transaction --routines --all-databases' \
  | gzip > "$db.part"
# uploads are owned by the ctfd user (uid 1001): read them from inside the ctfd container
docker compose exec -T ctfd tar czf - -C /var/uploads . > "$up.part"

# a broken dump must never replace a good one
[ "$(gunzip -c "$db.part" | head -c 100000 | grep -c 'INSERT INTO\|CREATE TABLE')" -gt 0 ] || { echo "DB dump looks empty, kept old backups" >&2; rm -f "$db.part" "$up.part"; exit 1; }
gzip -t "$up.part"
mv "$db.part" "$db"; mv "$up.part" "$up"

for p in db uploads; do  # keep the newest $KEEP of each
  ls -1t "$BACKUP_DIR"/$p-*.gz 2>/dev/null | tail -n +"$((KEEP + 1))" | xargs -r rm -f
done
echo "$(date '+%F %T') backup ok: $(du -h "$db" | cut -f1) db, $(du -h "$up" | cut -f1) uploads -> $BACKUP_DIR"

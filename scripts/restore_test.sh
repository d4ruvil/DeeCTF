#!/usr/bin/env bash
# Verify a backup pair in a disposable MariaDB container.
set -euo pipefail
set +x  # Keep the generated credential out of shell traces.

usage() { echo "Usage: $0 [--db FILE --uploads FILE]"; }
die() { printf 'RESTORE TEST FAIL: %s\n' "$1" >&2; exit 1; }

db_backup=
uploads_backup=
while (( $# )); do
  case "$1" in
    --db|--uploads)
      [[ $# -ge 2 && -n "$2" && "$2" != --* ]] || die "$1 requires a file path"
      case "$1" in
        --db) db_backup=$2 ;;
        --uploads) uploads_backup=$2 ;;
      esac
      shift 2
      ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done

if [[ -z "$db_backup" && -z "$uploads_backup" ]]; then
  backup_dir=${BACKUP_DIR:-$HOME/deectf-backups}
  shopt -s nullglob
  for candidate in "$backup_dir"/db-*.sql.gz; do
    [[ -f "$candidate" ]] || continue
    if [[ -z "$db_backup" || ! "$db_backup" -nt "$candidate" ]]; then
      db_backup=$candidate
    fi
  done
  [[ -n "$db_backup" ]] || die "no database backups in $backup_dir"
  timestamp=${db_backup##*/db-}
  timestamp=${timestamp%.sql.gz}
  uploads_backup=$backup_dir/uploads-$timestamp.tar.gz
elif [[ -z "$db_backup" || -z "$uploads_backup" ]]; then
  die "specify --db and --uploads together"
fi

[[ -f "$db_backup" && -r "$db_backup" ]] || die "database backup is not readable: $db_backup"
[[ -f "$uploads_backup" && -r "$uploads_backup" ]] || die "uploads backup is not readable: $uploads_backup"
gzip -t -- "$db_backup" || die "invalid database gzip: $db_backup"
gzip -t -- "$uploads_backup" || die "invalid uploads gzip: $uploads_backup"
tar_entries=$(tar -tzf "$uploads_backup" | wc -l) || die "invalid uploads tar: $uploads_backup"
if (( tar_entries == 0 )); then
  # GNU tar also accepts inputs shorter than a header. An empty tar starts with two zero blocks.
  gzip -dc -- "$uploads_backup" | {
    cmp -s -n 1024 - /dev/zero && cat >/dev/null
  } || die "invalid empty uploads tar: $uploads_backup"
fi

# Read the literal db image from the checked-in Compose file.
repo_dir=$(cd -- "$(dirname -- "$0")/.." && pwd) || die "could not locate the Compose file"
image=$(awk '
  /^  db:[[:space:]]*($|#)/ { in_db = 1; next }
  in_db && /^[^[:space:]#]|^  [^[:space:]#]/ { exit }
  in_db && /^    image:[[:space:]]/ { print $2; exit }
' "$repo_dir/docker-compose.yml") || die "could not read the Compose db image"
image=${image//\"/}
image=${image//\'/}
[[ "$image" =~ ^[a-zA-Z0-9][a-zA-Z0-9._/:@-]*$ ]] || die "could not find a literal db image in docker-compose.yml"

container_id=
network_id=
temp_dir=
cleanup() {
  local status=$?
  trap - EXIT
  trap '' HUP INT TERM
  if [[ -n "$container_id" ]] && ! docker rm -fv "$container_id" >/dev/null; then
    echo "RESTORE TEST FAIL: could not remove test container $container_id" >&2
    status=1
  fi
  if [[ -n "$network_id" ]] && ! docker network rm "$network_id" >/dev/null; then
    echo "RESTORE TEST FAIL: could not remove test network $network_id" >&2
    status=1
  fi
  if [[ -n "$temp_dir" ]] && ! rm -rf -- "$temp_dir"; then
    echo "RESTORE TEST FAIL: could not remove temporary directory $temp_dir" >&2
    status=1
  fi
  if (( status == 0 )); then
    echo "RESTORE TEST PASS"
  fi
  exit "$status"
}
trap cleanup EXIT
trap 'die "interrupted"' HUP INT TERM
trap 'die "unexpected error on line $LINENO"' ERR

umask 077
temp_dir=$(mktemp -d) || die "could not create a temporary directory"
root_password=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n') || die "could not generate a root password"
[[ ${#root_password} -eq 64 ]] || die "could not generate a root password"

name=deectf-restoretest-$$
network_id=$(docker network create --internal "$name") || die "could not create the test network"
# Create and start separately so a startup failure still leaves an ID for cleanup.
container_id=$(MARIADB_ROOT_PASSWORD="$root_password" docker create --name "$name" \
  --network "$network_id" --env MARIADB_ROOT_PASSWORD "$image") || die "could not create the test container"
unset root_password
docker start "$container_id" >/dev/null || die "could not start the test container"

mariadb=(docker exec -i "$container_id" sh -c '
  export MYSQL_PWD="$MARIADB_ROOT_PASSWORD"
  exec mariadb --user=root --batch --skip-column-names --skip-reconnect "$@"
' sh)
ready_by=$((SECONDS + 120))
# Use TCP to avoid connecting to the socket-only MariaDB initialization server.
until "${mariadb[@]}" --protocol=TCP --host=127.0.0.1 --connect-timeout=2 \
  --execute='SELECT 1' </dev/null >/dev/null 2>&1; do
  (( SECONDS < ready_by )) || die "test MariaDB did not become ready within 120 seconds"
  sleep 2
done

# Keep the import and checks in one session because the dump includes MariaDB's account tables.
# Suppress client errors that could quote statements containing backup data.
db_check=$temp_dir/db-check
if ! {
  gzip -dc -- "$db_backup" && cat <<'SQL'

SELECT 'restore_import_complete';
SELECT
  (SELECT COUNT(*) FROM information_schema.tables
   WHERE table_schema = 'ctfd' AND table_type = 'BASE TABLE'
     AND table_name IN ('users', 'challenges', 'solves', 'config', 'alembic_version')),
  (SELECT COUNT(*) FROM ctfd.users),
  (SELECT COUNT(*) FROM ctfd.teams),
  (SELECT COUNT(*) FROM ctfd.challenges),
  (SELECT COUNT(*) FROM ctfd.solves),
  (SELECT COUNT(*) FROM ctfd.submissions),
  (SELECT COUNT(*) FROM ctfd.alembic_version);
SQL
} | "${mariadb[@]}" > "$db_check" 2>/dev/null; then
  if grep -Fxq 'restore_import_complete' "$db_check"; then
    die "could not query the restored ctfd tables"
  fi
  die "could not import the database backup into test MariaDB"
fi

counts=$(tail -n 1 -- "$db_check")
IFS=$'\t' read -r core_tables users teams challenges solves submissions versions <<< "$counts"
[[ "$core_tables" == 5 ]] || die "restored ctfd database is missing one or more core tables"
[[ "$versions" =~ ^[1-9][0-9]*$ ]] || die "restored alembic_version table has no rows"

mkdir -- "$temp_dir/uploads"
tar -xzf "$uploads_backup" -C "$temp_dir/uploads" --no-same-owner --no-same-permissions || die "could not extract the uploads backup"
uploads_count=$(find "$temp_dir/uploads" -type f -printf '.' | wc -c) || die "could not count restored uploads"
printf 'Rows in ctfd: users=%s teams=%s challenges=%s solves=%s submissions=%s\n' \
  "$users" "$teams" "$challenges" "$solves" "$submissions"
printf 'Alembic version rows: %s\n' "$versions"
printf 'Upload files: %s\n' "$uploads_count"

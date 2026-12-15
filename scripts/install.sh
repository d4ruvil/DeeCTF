#!/usr/bin/env bash
# DeeCTF one-shot installer. Safe to run again: it never overwrites existing secrets or certs.
#
#   scripts/install.sh [--host NAME_OR_IP]
#
# Optional env: HTTP_PORT (default 80), HTTPS_PORT (default 443). They are saved to .env.
# Steps: check Docker -> .env (random secrets, docker gid) -> TLS cert -> build -> db/cache first -> start.
set -euo pipefail
cd "$(dirname "$0")/.."

HOST=""
while [ $# -gt 0 ]; do
    case "$1" in
        --host) HOST="${2:?--host needs a value}"; shift 2 ;;
        -h|--help) sed -n '2,7p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
done

say() { printf '\n==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

say "Checking Docker"
command -v docker >/dev/null || die "Docker is not installed (see README: Prerequisites)"
docker compose version >/dev/null 2>&1 || die "Docker Compose v2 is missing ('docker compose')"
docker info >/dev/null 2>&1 || die "cannot talk to Docker: add your user to the 'docker' group or use sudo"
GID=$(getent group docker | cut -d: -f3)
[ -n "$GID" ] || die "no 'docker' group on this host"

say "Secrets (.env)"
rand() { python3 -c 'import secrets;print(secrets.token_urlsafe(32))' 2>/dev/null || openssl rand -hex 32; }
touch .env && chmod 600 .env
set_env() {  # set_env KEY VALUE [force]: add KEY if missing (or replace it when forced)
    if ! grep -q "^$1=" .env; then
        echo "$1=$2" >> .env
    elif [ "${3:-}" = force ]; then
        sed -i "s|^$1=.*|$1=$2|" .env
    fi
}
for key in SECRET_KEY MARIADB_ROOT_PASSWORD MARIADB_PASSWORD DOCKER_GUARD_TOKEN; do
    set_env "$key" "$(rand)"
done
set_env DOCKER_GID "$GID" force
if [ -n "${HTTP_PORT:-}" ]; then set_env HTTP_PORT "$HTTP_PORT" force; fi
if [ -n "${HTTPS_PORT:-}" ]; then set_env HTTPS_PORT "$HTTPS_PORT" force; fi
echo ".env ready (chmod 600, values not shown); docker gid $GID"

say "TLS certificate"
if [ -f conf/nginx/certs/cert.pem ] && [ -f conf/nginx/certs/key.pem ]; then
    echo "keeping existing conf/nginx/certs/"
else
    [ -n "$HOST" ] || HOST=$(hostname -I 2>/dev/null | awk '{print $1}')
    scripts/gen_cert.sh "${HOST:-localhost}" >/dev/null 2>&1 || die "certificate generation failed"
    echo "self-signed certificate for ${HOST:-localhost} (use Let's Encrypt for a real domain)"
fi

say "Building images (first time takes a few minutes)"
if ! docker compose build; then
    # Typical cause: no DNS inside build containers (docker0 overlapping the LAN). Retry on the host network
    # with the classic builder, tagging the images the way compose names them.
    echo "compose build failed; retrying with the host network"
    PROJECT=$(docker compose config | sed -n 's/^name: //p')
    DOCKER_BUILDKIT=0 docker build --network host -t "$PROJECT-ctfd" . \
        && DOCKER_BUILDKIT=0 docker build --network host -t "$PROJECT-docker-guard" ./guard \
        || die "image build failed (see the output above)"
fi

say "Starting database and cache"
docker compose up -d db cache
for _ in $(seq 1 60); do
    if docker compose exec -T db sh -c 'mariadb-admin ping -uroot -p"$MARIADB_ROOT_PASSWORD" --silent' >/dev/null 2>&1; then
        break
    fi
    sleep 2
done
docker compose exec -T db sh -c 'mariadb-admin ping -uroot -p"$MARIADB_ROOT_PASSWORD" --silent' >/dev/null 2>&1 \
    || die "MariaDB did not come up: docker compose logs db"

say "Starting DeeCTF"
docker compose up -d
PORT=$(grep -s '^HTTPS_PORT=' .env | cut -d= -f2)
PORT=${PORT:-443}
URL="https://127.0.0.1:$PORT/"
for _ in $(seq 1 90); do
    code=$(curl -sk -o /dev/null -w '%{http_code}' "$URL" || true)
    case "$code" in 200|302) break ;; esac
    sleep 2
done
case "${code:-}" in
    200|302) ;;
    *) die "site not answering on $URL (got '${code:-none}'): docker compose logs ctfd" ;;
esac

SHOWN=${HOST:-$(hostname -I 2>/dev/null | awk '{print $1}')}
[ "$PORT" = 443 ] && SUFFIX="" || SUFFIX=":$PORT"
cat <<EOF

DeeCTF is running.
  Open https://${SHOWN:-127.0.0.1}${SUFFIX}/setup to create the admin account.
  Then read docs/ADMIN_GUIDE.md. Health check: scripts/check_all.sh
  Daily backups: scripts/backup.sh --install-cron
EOF

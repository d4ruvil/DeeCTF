#!/bin/sh
# Self-signed TLS cert for nginx -> conf/nginx/certs/{cert.pem,key.pem} (gitignored).
# SAN: localhost, 127.0.0.1, plus an optional hostname or IP (e.g. the laptop's LAN IP).
#   scripts/gen_cert.sh [hostname-or-ip]
# Then: docker compose restart nginx. Browsers will warn until you trust cert.pem.
set -eu
cd "$(dirname "$0")/.."
OUT=conf/nginx/certs
mkdir -p "$OUT"

SAN="DNS:localhost,IP:127.0.0.1"
if [ -n "${1:-}" ]; then
    case "$1" in
        *[!0-9.]*) SAN="$SAN,DNS:$1" ;;  # contains non-digit/dot -> hostname
        *) SAN="$SAN,IP:$1" ;;
    esac
fi
CN=${1:-localhost}

ARGS="req -x509 -newkey rsa:2048 -sha256 -nodes -days 825 -keyout /out/key.pem -out /out/cert.pem -subj /CN=$CN -addext subjectAltName=$SAN"

if command -v openssl >/dev/null 2>&1; then
    # shellcheck disable=SC2086
    openssl $(echo "$ARGS" | sed "s#/out/#$OUT/#g")
else
    # shellcheck disable=SC2086
    docker run --rm -v "$PWD/$OUT:/out" -u "$(id -u):$(id -g)" --entrypoint openssl nginx:stable $ARGS
fi
chmod 600 "$OUT/key.pem"
chmod 644 "$OUT/cert.pem"
echo "Wrote $OUT/cert.pem and $OUT/key.pem (SAN: $SAN)"

#!/usr/bin/env bash
# Issue local HTTPS certificates with OpenSSL; trust-store changes remain manual.
set -euo pipefail
usage() {
    cat <<'EOF'
Usage: scripts/trust_cert.sh [hostname-or-IP ...]
Issue a local-CA-signed certificate for localhost, 127.0.0.1, this machine's
hostname, and every supplied DNS name / IPv4 / IPv6 address. Reuse the local CA.
Back up the current nginx certificate/key as .bak, then test and reload nginx.
Print manual trust instructions; never install into a trust store automatically.
EOF
}
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
case "${1:-}" in -h|--help) usage; exit 0 ;; esac
for command in openssl docker hostname; do command -v "$command" >/dev/null || die "Missing command: $command"; done
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
ROOT=$(pwd -P)
OUT=$ROOT/conf/nginx/certs
CA_KEY=$OUT/deectf-local-ca.key
CA_CERT=$OUT/deectf-local-ca.crt
CERT=$OUT/cert.pem
KEY=$OUT/key.pem
SAN=DNS:localhost,IP:127.0.0.1
add_san() {
    local name=$1 label
    local -a labels
    if [[ "$name" == *:* ]]; then
        [[ "$name" =~ ^[0-9A-Fa-f:.]+$ ]] || die "Invalid IPv6 address: $name"
        SAN+=",IP:$name"
    elif [[ "$name" =~ ^[0-9.]+$ ]]; then
        SAN+=",IP:$name"
    else
        [[ ${#name} -le 253 && "$name" =~ ^[A-Za-z0-9.-]+$ && "$name" != .* && "$name" != *. && "$name" != *..* ]] \
            || die "Invalid DNS name: $name"
        IFS=. read -r -a labels <<<"$name"
        for label in "${labels[@]}"; do
            [[ ${#label} -le 63 && "$label" != -* && "$label" != *- ]] || die "Invalid DNS label: $label"
        done
        SAN+=",DNS:$name"
    fi
}
add_san "$(hostname)"
for name in "$@"; do add_san "$name"; done
for dir in "$ROOT/conf" "$ROOT/conf/nginx" "$OUT"; do
    [[ ! -L "$dir" ]] || die "Certificate directory must not be a symlink: $dir"
done
for file in "$CA_KEY" "$CA_CERT" "$CERT" "$KEY" "$CERT.bak" "$KEY.bak"; do
    [[ ! -L "$file" && ( ! -e "$file" || -f "$file" ) ]] || die "Unsafe certificate path: $file"
    if [[ -f "$file" ]]; then
        [[ "$(stat -c %h -- "$file")" == 1 ]] || die "Certificate file must not be hard-linked: $file"
    fi
done
if [[ -e "$CA_KEY" || -e "$CA_CERT" ]]; then
    [[ -f "$CA_KEY" && -f "$CA_CERT" ]] || die 'Incomplete local CA pair: restore its matching key/certificate before retrying'
fi
if [[ -e "$CERT" || -e "$KEY" ]]; then
    [[ -f "$CERT" && -f "$KEY" ]] || die 'Incomplete nginx certificate pair: restore its matching key/certificate before retrying'
fi
umask 077
mkdir -p -- "$OUT"
TMP=$(mktemp -d "$OUT/.trust-cert.XXXXXXXX")
trap 'rm -rf -- "$TMP"' EXIT
# OpenSSL validates IP syntax and ranges when parsing this extension file.
cat > "$TMP/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid,issuer
subjectAltName=$SAN
EOF
SIGN_KEY=$CA_KEY
SIGN_CERT=$CA_CERT
NEW_CA=0
if [[ ! -f "$CA_KEY" ]]; then
    NEW_CA=1
    SIGN_KEY=$TMP/ca.key
    SIGN_CERT=$TMP/ca.crt
    openssl req -x509 -newkey rsa:3072 -sha256 -nodes -days 3650 \
        -keyout "$SIGN_KEY" -out "$SIGN_CERT" -subj /CN=DeeCTF-local-CA \
        -addext 'basicConstraints=critical,CA:TRUE,pathlen:0' \
        -addext 'keyUsage=critical,keyCertSign,cRLSign' \
        -addext 'subjectKeyIdentifier=hash'
else
    openssl x509 -in "$CA_CERT" -checkend 0 -noout || die 'Local CA has expired; replace it and retrust the new CA on every device'
    openssl x509 -in "$CA_CERT" -noout -ext basicConstraints | grep -q 'CA:TRUE' || die 'Existing certificate is not a CA'
    openssl pkey -in "$CA_KEY" -passin pass: -pubout -out "$TMP/key.pub"
    openssl x509 -in "$CA_CERT" -pubkey -noout > "$TMP/cert.pub"
    cmp -s "$TMP/key.pub" "$TMP/cert.pub" || die 'Local CA key and certificate do not match'
fi
openssl req -new -newkey rsa:2048 -sha256 -nodes -keyout "$TMP/key.pem" \
    -out "$TMP/server.csr" -subj /CN=localhost
openssl x509 -req -in "$TMP/server.csr" -CA "$SIGN_CERT" -CAkey "$SIGN_KEY" \
    -set_serial "0x$(openssl rand -hex 16)" -days 397 -sha256 \
    -extfile "$TMP/server.ext" -out "$TMP/cert.pem"
openssl verify -purpose sslserver -CAfile "$SIGN_CERT" "$TMP/cert.pem"
if (( NEW_CA )); then
    cp -- "$SIGN_KEY" "$CA_KEY"
    cp -- "$SIGN_CERT" "$CA_CERT"
fi
chmod 600 "$CA_KEY"
chmod 644 "$CA_CERT"
HAD_CERT=0
if [[ -f "$CERT" ]]; then
    HAD_CERT=1
    cp -- "$CERT" "$CERT.bak"
    cp -- "$KEY" "$KEY.bak"
    chmod 600 "$KEY.bak"
fi
rollback() {
    local status=$?
    trap - ERR
    if (( HAD_CERT )); then
        cp -- "$CERT.bak" "$CERT"
        cp -- "$KEY.bak" "$KEY"
        chmod 600 "$KEY"
        echo 'Certificate update failed; restored the previous nginx certificate and key.' >&2
    else
        rm -f -- "$CERT" "$KEY"
        echo 'Certificate update failed; removed the new nginx certificate and key.' >&2
    fi
    exit "$status"
}
trap rollback ERR
cp -- "$TMP/cert.pem" "$CERT"
cp -- "$TMP/key.pem" "$KEY"
chmod 600 "$KEY"
chmod 644 "$CERT"
docker compose exec -T nginx nginx -t
docker compose exec -T nginx nginx -s reload
trap - ERR
printf '\nHTTPS certificate installed (SAN: %s).\n' "$SAN"
echo 'Trust the public CA certificate on each client. Keep the CA private key on this server.'
printf '\nUbuntu system trust store (run on the client; copy the .crt there first if remote):\n'
printf 'sudo cp -- %q /usr/local/share/ca-certificates/deectf-local-ca.crt && sudo update-ca-certificates\n' "$CA_CERT"
printf '\nChrome / Brave / Chromium NSS store (requires libnss3-tools; restart the browser):\n'
echo 'If certutil is missing: sudo apt install libnss3-tools'
cat <<'EOF'
If the NSS database does not exist: mkdir -p "$HOME/.pki/nssdb" && certutil -N --empty-password -d "sql:$HOME/.pki/nssdb"
EOF
printf "certutil -d \"sql:\$HOME/.pki/nssdb\" -A -t C,, -n DeeCTF-local-CA -i %q\n" "$CA_CERT"
printf '\nFirefox: Settings > Privacy & Security > Certificates > View Certificates > Authorities > Import.\n'
echo 'Select deectf-local-ca.crt and allow it to identify websites; restart Firefox.'
printf '\nAndroid: copy deectf-local-ca.crt to the device; Settings > Security > Encryption & credentials > Install a certificate > CA certificate.\n'
echo 'iOS: copy/open deectf-local-ca.crt, install its profile in Settings > General > VPN & Device Management,'
echo 'then enable full trust in Settings > General > About > Certificate Trust Settings.'
echo 'Use one of the certificate SAN names/IPs in the browser URL. No trust stores were changed by this script.'

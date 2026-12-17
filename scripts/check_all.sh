#!/usr/bin/env bash
# DeeCTF pre-deploy check. Usage: scripts/check_all.sh [--pytest] [--restore-test]
set -euo pipefail
cd "$(dirname "$0")/.."

PYTEST=0
RESTORE_TEST=0
for arg in "$@"; do
  case "$arg" in
    --pytest) PYTEST=1 ;;
    --restore-test) RESTORE_TEST=1 ;;
  esac
done
RESULTS=()
FAILED=0
pass() { RESULTS+=("PASS  $1"); echo "[PASS] $1"; }
fail() { RESULTS+=("FAIL  $1${2:+ ($2)}"); echo "[FAIL] $1${2:+: $2}"; FAILED=1; }

# 1. compose services up
running=$(docker compose ps --status running --services 2>/dev/null || true)
for s in ctfd db cache nginx docker-guard; do
  if grep -qx "$s" <<<"$running"; then pass "service $s up"; else fail "service $s up" "not running"; fi
done

# 2. https 200, http 301 (ports from .env, as scripts/install.sh writes them; only these two keys are read)
HTTPS_PORT=$(grep -s '^HTTPS_PORT=' .env | cut -d= -f2 || true); HTTPS_PORT=${HTTPS_PORT:-443}
HTTP_PORT=$(grep -s '^HTTP_PORT=' .env | cut -d= -f2 || true); HTTP_PORT=${HTTP_PORT:-80}
code=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 10 "https://127.0.0.1:$HTTPS_PORT/" || true)
[[ "$code" == 200 ]] && pass "https / -> 200" || fail "https / -> 200" "got $code"
code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "http://127.0.0.1:$HTTP_PORT/" || true)
[[ "$code" == 301 ]] && pass "http / -> 301" || fail "http / -> 301" "got $code"

# 3. every package selfcheck (auto-discovered)
for f in CTFd/*/selfcheck*.py; do
  last=$(docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python "$f" 2>&1 | tail -1 || true)
  [[ "$last" == *"ALL OK"* ]] && pass "selfcheck $f" || fail "selfcheck $f" "${last:0:120}"
done

# 4. optional full pytest suite in a throwaway container (host network: container DNS is broken here)
if (( PYTEST )); then
  image=$(docker compose images ctfd --format json 2>/dev/null | python3 -c 'import json,sys; d=json.load(sys.stdin); d=d if isinstance(d,list) else [d]; print(next(f"{x[\"Repository\"]}:{x[\"Tag\"]}" for x in d if x.get("Tag")=="latest"))' 2>/dev/null || echo ctfd-ctfd:latest)
  out=$(docker run --rm --network host -u root --entrypoint sh -v "$PWD":/src:ro "$image" -c 'mkdir /w && cd /src && tar cf - --exclude=./.data --exclude=./node_modules --exclude=./.env --exclude=./conf/nginx/certs --exclude=__pycache__ . | tar xf - -C /w && cd /w && pip install -q pytest==8.4.2 pytest-xdist==3.8.0 moto==4.2.14 Faker==4.18.0 freezegun==1.5.5 psycopg2-binary==2.9.13 2>&1 | tail -2; python -m pytest -q -p no:cacheprovider -n 8 -W ignore::sqlalchemy.exc.SADeprecationWarning -W ignore::sqlalchemy.exc.SAWarning tests 2>&1 | tail -15' || true)
  echo "$out"
  summary=$(grep -E '[0-9]+ passed' <<<"$out" | tail -1 || true)
  if [[ -n "$summary" ]] && ! grep -qE '[0-9]+ (failed|error)' <<<"$summary"; then
    pass "pytest: $summary"
  else
    fail "pytest" "${summary:-no summary}"
  fi
fi

# 5. no tracebacks in the last 10 minutes of logs
n=$(docker compose logs --since 10m 2>&1 | grep -c Traceback || true)
[[ "$n" == 0 ]] && pass "no Traceback in logs (10m)" || fail "no Traceback in logs (10m)" "$n found"

# 6. disk free > 10%
for p in / .data; do
  used=$(df -P "$p" 2>/dev/null | awk 'NR==2{gsub("%","",$5); print $5}')
  if [[ -n "$used" ]] && (( 100 - used > 10 )); then pass "disk free $p ($((100 - used))%)"; else fail "disk free $p" "${used:-?}% used"; fi
done

# 7. latest backup < 26 h old
latest=$(ls -t "$HOME"/deectf-backups/* 2>/dev/null | head -1 || true)
if [[ -n "$latest" ]]; then
  age=$(( ($(date +%s) - $(stat -c %Y "$latest")) / 3600 ))
  (( age < 26 )) && pass "latest backup ${age}h old" || fail "latest backup < 26h" "${age}h old"
else
  fail "latest backup < 26h" "no backups in ~/deectf-backups"
fi

if (( RESTORE_TEST )); then
  if scripts/restore_test.sh; then pass "backup restore"; else fail "backup restore"; fi
fi

echo; echo "===== SUMMARY ====="
printf '%s\n' "${RESULTS[@]}"
if (( FAILED )); then echo "RESULT: FAIL"; exit 1; fi
echo "RESULT: PASS"

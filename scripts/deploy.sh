#!/usr/bin/env bash
# Sync committed code into an existing DeeCTF Compose installation.
set -euo pipefail

usage() {
    cat <<'EOF'
Usage: scripts/deploy.sh [options]
  --source DIR     Clean Git checkout (DEECTF_SOURCE; default: script's repo)
  --live DIR       Existing installation (DEECTF_LIVE; default: /home/ubuntu/ctfd)
  --ref REF        Commit to deploy (DEECTF_REF; default: main)
  --from REF       Previous deployment; required if the live marker is absent
  --url URL        HTTPS login URL (DEECTF_LOGIN_URL; default: discover Compose port)
  --force          Overwrite conflicting live files after taking a snapshot
  --dry-run        Show files and service actions; write nothing
  --resume         Verify an already-applied tree, then finish service/health checks
  -h, --help       Show this help

Dockerfile/requirements changes are copied but require a manual image rebuild.
Run the printed rebuild command, then repeat this command with --resume.
The deployed-ref marker advances only after every health check passes.
EOF
}
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
say() { printf '\n==> %s\n' "$*"; }
SOURCE=${DEECTF_SOURCE:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)}
LIVE=${DEECTF_LIVE:-/home/ubuntu/ctfd}
REF=${DEECTF_REF:-main}
LOGIN_URL=${DEECTF_LOGIN_URL:-}
FROM= FORCE=0 DRY_RUN=0 RESUME=0
while (( $# )); do
    case "$1" in
        --source|--live|--ref|--from|--url)
            (( $# >= 2 )) && [[ -n "$2" ]] || die "$1 needs a value"
            case "$1" in
                --source) SOURCE=$2 ;; --live) LIVE=$2 ;; --ref) REF=$2 ;;
                --from) FROM=$2 ;; --url) LOGIN_URL=$2 ;;
            esac
            shift 2 ;;
        --force) FORCE=1; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --resume) RESUME=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "Unknown option: $1" ;;
    esac
done
[[ -z "$LOGIN_URL" || "$LOGIN_URL" == https://* ]] || die '--url must use HTTPS'
[[ -d "$SOURCE" && -d "$LIVE" ]] || die 'Source and live directories must already exist'
SOURCE=$(cd -- "$SOURCE" && pwd -P)
LIVE=$(cd -- "$LIVE" && pwd -P)
[[ "$LIVE" != / && "$SOURCE" != "$LIVE" && "$LIVE/" != "$SOURCE/"* && "$SOURCE/" != "$LIVE/"* ]] \
    || die 'Source and live must be separate, non-nested directories; live cannot be /'
export GIT_OPTIONAL_LOCKS=0
git_source() { git -C "$SOURCE" "$@"; }
[[ "$(git_source rev-parse --show-toplevel)" == "$SOURCE" ]] || die 'Source must be a Git checkout root'
[[ -z "$(git_source status --porcelain=v1 --untracked-files=all --ignore-submodules=none)" ]] \
    || die 'Source has uncommitted changes (including untracked files); commit or stash first'
TARGET=$(git_source rev-parse --verify --end-of-options "$REF^{commit}")
MARKER=$LIVE/.deectf-deployed-ref
[[ ! -L "$MARKER" && ( ! -e "$MARKER" || -f "$MARKER" ) ]] || die 'Unsafe deployed-ref marker'
if [[ -f "$MARKER" ]]; then
    [[ "$(stat -c %h -- "$MARKER")" == 1 ]] || die 'Deployed-ref marker must not be hard-linked'
fi
if [[ -z "$FROM" ]]; then
    [[ -f "$MARKER" ]] || die 'No deployed-ref marker; supply --from <previous-ref>'
    FROM=$(cat -- "$MARKER")
fi
OLD=$(git_source rev-parse --verify --end-of-options "$FROM^{commit}")

# Exclusions apply to BOTH sides of renames, before any blob or live file is read.
protected() {
    case "$1" in
        .env|.env/*|.data|.data/*|conf/nginx/certs|conf/nginx/certs/*|CTFd/tracks/approved.csv|CTFd/tracks/approved.csv/*|SERVER_SETUP_PROMPT.md|SERVER_SETUP_PROMPT.md/*|.git|.git/*|.deectf-deployed-ref|.deectf-deployed-ref/*) return 0 ;;
        *) return 1 ;;
    esac
}
declare -a PATHS=() ACTIONS=() MODES=() CONFLICTS=()
RESTART=0 RELOAD=0 REBUILD=0 GUARD=0
add_path() {
    local action=$1 path=$2
    if protected "$path"; then printf 'SKIP protected: %q\n' "$path"; return; fi
    [[ "$path" != /* && "/$path/" != */../* && "/$path/" != */./* ]] || die "Unsafe Git path: $path"
    PATHS+=("$path"); ACTIONS+=("$action")
    case "$path" in CTFd/*|requirements*|Dockerfile|docker-compose.yml) RESTART=1 ;; esac
    case "$path" in Dockerfile|requirements*) REBUILD=1 ;; esac
    case "$path" in guard/*|docker-compose.yml) GUARD=1 ;; esac
    case "$path" in conf/nginx/*) RELOAD=1 ;; esac
}
say "Planning $OLD -> $TARGET"
# NUL-delimited records handle spaces, tabs and newlines in Git filenames.
# Verify diff succeeds separately: failures in process substitutions do not propagate.
git_source diff --no-ext-diff --name-status "$OLD" "$TARGET" -- >/dev/null
while IFS= read -r -d '' status; do
    IFS= read -r -d '' path
    case "$status" in
        R*) IFS= read -r -d '' new_path; add_path D "$path"; add_path A "$new_path" ;;
        A|M|T|D) add_path "$status" "$path" ;;
        *) die "Unsupported Git change: $status $path" ;;
    esac
done < <(git_source diff --no-ext-diff --name-status -z --no-renames "$OLD" "$TARGET" --)
# Represent renames as delete/add, including moves across protected boundaries.

assert_safe_path() {
    local path=$1 parent=$1
    while [[ "$parent" == */* ]]; do
        parent=${parent%/*}
        [[ ! -L "$LIVE/$parent" ]] || die "Symlink parent is unsafe: $parent"
        [[ ! -e "$LIVE/$parent" || -d "$LIVE/$parent" ]] || die "Parent is not a directory: $parent"
    done
    [[ ! -L "$LIVE/$path" ]] || die "Live symlinks are not supported: $path"
    [[ ! -e "$LIVE/$path" || -f "$LIVE/$path" ]] || die "Live path is not a regular file: $path"
    if [[ -f "$LIVE/$path" ]]; then
        [[ "$(stat -c %h -- "$LIVE/$path")" == 1 ]] || die "Live hard-linked file is unsafe: $path"
    fi
}
matches_ref() {
    local ref=$1 path=$2 entry mode oid
    entry=$(git_source ls-tree "$ref" -- ":(literal)$path")
    if [[ -z "$entry" ]]; then [[ ! -e "$LIVE/$path" ]]; return; fi
    read -r mode _ oid _ <<<"$entry"
    [[ "$mode" == 100644 || "$mode" == 100755 ]] || die "Only regular Git files are supported: $path"
    [[ -f "$LIVE/$path" ]] || return 1
    [[ "$(git_source hash-object --no-filters -- "$LIVE/$path")" == "$oid" ]] || return 1
    if [[ "$mode" == 100755 ]]; then [[ -x "$LIVE/$path" ]]; else [[ ! -x "$LIVE/$path" ]]; fi
}
for i in "${!PATHS[@]}"; do
    path=${PATHS[$i]}
    assert_safe_path "$path"
    mode=100644
    if [[ "${ACTIONS[$i]}" != D ]]; then
        entry=$(git_source ls-tree "$TARGET" -- ":(literal)$path")
        read -r mode _ <<<"$entry"
        [[ "$mode" == 100644 || "$mode" == 100755 ]] || die "Only regular Git files are supported: $path"
    fi
    MODES+=("$mode")
    compare_ref=$OLD
    (( ! RESUME )) || compare_ref=$TARGET
    if ! matches_ref "$compare_ref" "$path"; then CONFLICTS+=("$path"); fi
    printf '  %s %q\n' "${ACTIONS[$i]}" "$path"
done
if (( ${#CONFLICTS[@]} )); then
    say 'Live files differ from the expected ref:'
    printf '  %q\n' "${CONFLICTS[@]}"
    (( ! RESUME )) || die '--resume requires every affected live path to match the target commit'
    (( FORCE )) || die 'Refusing local edits or added-file collisions; review them before using --force'
    echo '--force: these files will be overwritten/deleted after the snapshot.'
fi
printf 'Plan: %s file changes; restart ctfd=%s; test/reload nginx=%s; manual rebuild=%s; resume=%s\n' \
    "${#PATHS[@]}" "$RESTART" "$RELOAD" "$REBUILD" "$RESUME"
echo 'Then: clear only get_asset_json memoization, wait for HTTPS /login=200, run scripts/check_all.sh, record ref.'
if (( REBUILD )); then
    printf 'Required manual rebuild: cd %q && docker compose up -d --build ctfd\n' "$LIVE"
fi
if (( DRY_RUN )); then echo 'Dry run: no files, snapshots, services or markers changed.'; exit 0; fi
for command in docker curl tar; do command -v "$command" >/dev/null || die "Missing command: $command"; done
[[ -f "$LIVE/scripts/check_all.sh" || -n "$(git_source ls-tree "$TARGET" -- scripts/check_all.sh)" ]] \
    || die 'scripts/check_all.sh is required in the live deployment'
STAGING= MARKER_TMP=
cleanup() {
    if [[ -n "$STAGING" ]]; then rm -rf -- "$STAGING"; fi
    if [[ -n "$MARKER_TMP" ]]; then rm -f -- "$MARKER_TMP"; fi
}
trap cleanup EXIT
trap 'echo "Deployment did not finish; the deployed-ref marker has not advanced." >&2' ERR
cd -- "$LIVE"
if (( ! RESUME )); then
    STAGING=$(mktemp -d)
    # Materialize only the allowed blobs, never an archive of secrets from Git.
    for i in "${!PATHS[@]}"; do
        [[ "${ACTIONS[$i]}" == D ]] && continue
        git_source cat-file blob "$TARGET:${PATHS[$i]}" > "$STAGING/$i"
    done
    SNAPSHOT=$HOME/deectf-code-snapshot-before-deploy-$(date -u +%Y%m%d-%H%M%S)-$$.tar.gz
    [[ "$SNAPSHOT" != "$LIVE/"* && "$SNAPSHOT" != "$SOURCE/"* ]] || die 'HOME must be outside source and live folders for the snapshot'
    [[ ! -e "$SNAPSHOT" && ! -L "$SNAPSHOT" ]] || die 'Snapshot path already exists'
    say "Snapshot: $SNAPSHOT"
    (umask 077; tar -czf "$SNAPSHOT" --exclude='./.data' --exclude=node_modules \
        --exclude='./.env' --exclude='./conf/nginx/certs' --exclude='./CTFd/tracks/approved.csv' \
        --exclude='./SERVER_SETUP_PROMPT.md' --exclude='./.git' -C "$LIVE" .)
    say 'Applying committed files'
    for i in "${!PATHS[@]}"; do
        path=${PATHS[$i]}
        assert_safe_path "$path"
        if [[ "${ACTIONS[$i]}" == D ]]; then
            rm -f -- "$LIVE/$path"
        else
            mkdir -p -- "$(dirname -- "$LIVE/$path")"
            # Preserve existing inodes: nginx's config is a single-file bind mount.
            cat -- "$STAGING/$i" > "$LIVE/$path"
            chmod "${MODES[$i]#100}" -- "$LIVE/$path"
        fi
    done
    if (( REBUILD )); then
        say 'Code copied; rebuild required before deployment can be marked successful'
        printf 'Run: cd %q && docker compose up -d --build ctfd\n' "$LIVE"
        echo 'Then repeat your deploy command with --resume (and the same --from if supplied).'
        echo 'The deployed-ref marker is unchanged. Exit status 2 means manual rebuild required.'
        exit 2
    fi
fi
if (( GUARD )); then say "Rebuilding docker-guard"; docker compose up -d --build docker-guard; fi
if (( RESTART )); then say 'Restarting ctfd'; docker compose restart ctfd; fi
if (( RELOAD )); then
    say 'Testing and reloading nginx'
    docker compose exec -T nginx nginx -t
    docker compose exec -T nginx nginx -s reload
fi
say 'Clearing the memoized asset manifest (sessions are preserved)'
docker compose exec -T ctfd python -c 'from CTFd import create_app; from CTFd.cache import cache; from CTFd.utils import get_asset_json; app=create_app(); ctx=app.app_context(); ctx.push(); cache.delete_memoized(get_asset_json)'
if [[ -z "$LOGIN_URL" ]]; then
    binding=$(docker compose port nginx 443)
    port=${binding##*:}
    [[ "$port" =~ ^[0-9]+$ ]] || die 'Cannot discover HTTPS port; supply --url https://host:port/login'
    LOGIN_URL=https://127.0.0.1:$port/login
fi
say "Waiting for $LOGIN_URL"
code=
for (( attempt=0; attempt<60; attempt++ )); do
    # Local health probe: the existing install may still use a self-signed cert.
    code=$(curl --insecure --silent --output /dev/null --write-out '%{http_code}' --max-time 5 "$LOGIN_URL" || true)
    [[ "$code" != 200 ]] || break
    sleep 2
done
[[ "$code" == 200 ]] || die "HTTPS login did not return 200 (got $code); marker unchanged"
say 'Running scripts/check_all.sh'
bash scripts/check_all.sh
MARKER_TMP=$(mktemp "$LIVE/.deectf-deployed-ref.XXXXXXXX")
printf '%s\n' "$TARGET" > "$MARKER_TMP"
mv -f -- "$MARKER_TMP" "$MARKER"
say "Deployed $TARGET successfully (${#PATHS[@]} changed paths)"
if [[ -n "${SNAPSHOT:-}" ]]; then printf 'Code snapshot: %s\n' "$SNAPSHOT"; fi

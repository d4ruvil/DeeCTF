#!/usr/bin/env bash
# Host-side maintenance. Never force image removal or prune unlabelled dangling images.
set -euo pipefail
export LC_ALL=C

usage() {
    cat <<'HELP'
Usage: scripts/prune_images.sh [--keep N] [--older-than DAYS] [--dry-run | --yes]
Keep the newest N tags per deectf-* repository (default 1) and all images in use.
Optionally restrict cleanup to images older than DAYS whole days.
Preview by default. --yes also prunes dangling images labelled deectf.build=1.
HELP
}

die() { echo "Error: $*" >&2; exit 2; }
keep=1
days=
mode=
while (( $# )); do
    case "$1" in
        --keep|--older-than)
            [[ ${2:-} =~ ^[0-9]{1,9}$ ]] || die "$1 needs a non-negative integer"
            if [[ $1 == --keep ]]; then keep=$((10#$2)); else days=$((10#$2)); fi
            shift 2 ;;
        --dry-run|--yes)
            [[ -z $mode || $mode == "$1" ]] || die 'choose --dry-run or --yes'
            mode=$1
            shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown option: $1" ;;
    esac
done

# A bare prune would also delete dangling images belonging to unrelated projects.
prune=(docker image prune -f --filter label=deectf.build=1)
if [[ -n $days ]]; then
    cutoff=$(( $(date +%s) - days * 86400 ))
    (( cutoff > 0 )) || die 'age cutoff predates the Unix epoch'
    prune+=(--filter "until=$cutoff")
fi

# Build the complete plan before removing anything. Docker records the image's
# creation time, not when a tag was attached. Break ties by tag name.
inventory=$(
    docker image ls --format '{{.Repository}} {{.Tag}}' |
    while read -r repo tag; do
        [[ $repo == deectf-* && -n $tag && $tag != '<none>' ]] || continue
        meta=$(docker image inspect --format '{{.Id}} {{.Created}}' "$repo:$tag") || exit 1
        read -r id created <<< "$meta"
        [[ -n $id && -n $created ]] || die "missing metadata for $repo:$tag"
        stamp=$(date -d "$created" +%s.%N) || exit 1
        printf '%s %s %s %s\n' "$repo" "$stamp" "$tag" "$id"
    done | sort -k1,1 -k2,2nr -k3,3
)

previous=
while read -r repo stamp tag id; do
    [[ -n $repo ]] || continue
    if [[ $repo != "$previous" ]]; then
        previous=$repo
        rank=0
    fi
    rank=$((rank + 1))
    (( rank > keep )) || continue
    if [[ -n $days ]] && (( ${stamp%%.*} >= cutoff )); then continue; fi

    ref="$repo:$tag"
    # Match by immutable ID, including stopped containers and users of other tags.
    users=$(docker container ls --all --quiet --filter "ancestor=$id")
    if [[ -n $users ]]; then
        echo "Keep $ref (in use)"
    elif [[ $mode == --yes ]]; then
        current=$(docker image inspect --format '{{.Id}}' "$ref")
        [[ $current == "$id" ]] || die "$ref changed during cleanup, run again"
        docker image rm --no-prune "$ref"
    else
        echo "Would remove $ref"
    fi
done <<< "$inventory"

if [[ $mode == --yes ]]; then
    "${prune[@]}"
else
    echo "Would run ${prune[*]}"
fi

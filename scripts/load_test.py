#!/usr/bin/env python3
"""
Load test: N fake teams x 3 players log in and all Fetch Instance on one container challenge.

  export CTFD_URL=https://127.0.0.1 CTFD_TOKEN=<admin token>
  export CTFD_VERIFY=conf/nginx/certs/cert.pem   # self-signed cert (or 0 = don't verify)
  python3 scripts/load_test.py setup   --teams 350 --track Beginner  # create teams/users (in that track)
  python3 scripts/load_test.py run     --challenge 4                 # everyone logs in + requests the instance
  python3 scripts/load_test.py cleanup                               # stop instances, delete teams/users/list lines

Before `run`: put RATELIMIT_DISABLE=true in the ctfd service environment and
`docker compose up -d ctfd` (all requests come from ONE IP; CTFd allows 10 instance
requests per IP per minute). Remove it again after the test.

Test accounts: lt-team-NNN / lt-NNN-K, emails @example.com, all IDs saved in
loadtest_state.json (cleanup uses only that file, never touches real teams).
"""

import argparse
import json
import os
import re
import secrets
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import requests

STATE = "loadtest_state.json"
TEST_LINE = re.compile(r"lt-\d+-\d@example\.com,")
URL = os.environ.get("CTFD_URL", "https://127.0.0.1").rstrip("/")
# CTFD_VERIFY: path to a CA/cert file (e.g. conf/nginx/certs/cert.pem), or 0 to skip TLS checks.
VERIFY = os.environ.get("CTFD_VERIFY") or True
if VERIFY == "0":
    VERIFY = False
    print("WARNING: CTFD_VERIFY=0, TLS certificate NOT verified", file=sys.stderr)
    requests.packages.urllib3.disable_warnings()


def die(msg):
    sys.exit(f"ERROR: {msg}")


def admin():
    tok = os.environ.get("CTFD_TOKEN") or die("set CTFD_TOKEN (admin access token)")
    s = requests.Session()
    s.verify = VERIFY
    s.headers.update(
        {"Authorization": f"Token {tok}", "Content-Type": "application/json"}
    )
    return s


def api(s, method, path, **kw):
    r = s.request(
        method, f"{URL}/api/v1{path}", timeout=60, allow_redirects=False, **kw
    )
    if r.is_redirect or r.status_code == 401:
        die(f"{method} {path}: token invalid/expired or not admin")
    try:
        j = r.json()
    except ValueError:
        die(f"{method} {path}: HTTP {r.status_code}, not JSON")
    if not j.get("success", r.ok):
        raise RuntimeError(f"{method} {path}: {j.get('errors') or j}")
    return j.get("data")


def pct(xs, p):
    return sorted(xs)[min(len(xs) - 1, int(len(xs) * p))] if xs else 0


# ---------------------------------------------------------------- setup
def config(s, key):
    try:
        return api(s, "GET", f"/configs/{key}")["value"] or ""
    except Exception:  # noqa: BLE001  never set
        return ""


def setup(a):
    if os.path.exists(STATE):
        die(f"{STATE} exists: run cleanup first")
    s, pw = admin(), secrets.token_urlsafe(12)
    api(
        s, "GET", "/configs"
    )  # admin-only: fail on a bad token BEFORE changing anything
    teams = [
        {
            "name": f"lt-team-{t:03d}",
            "users": [
                {"name": f"lt-{t:03d}-{k}", "email": f"lt-{t:03d}-{k}@example.com"}
                for k in (1, 2, 3)
            ],
        }
        for t in range(1, a.teams + 1)
    ]
    state = {"password": pw, "teams": teams}

    bracket = None
    if a.track:  # Admin -> Tracks: the team picks it; in email-list mode the emails are listed too
        brackets = {
            b["name"].strip().lower(): b["id"] for b in api(s, "GET", "/brackets")
        }
        bracket = brackets.get(a.track.strip().lower()) or die(
            f"no track {a.track!r} (Admin -> Tracks)"
        )
        if config(s, "tracks_mode") == "list":
            rows = "".join(
                f"\n{u['email']},{a.track}" for t in teams for u in t["users"]
            )
            api(
                s,
                "PATCH",
                "/configs",
                json={"tracks_list": config(s, "tracks_list").rstrip("\n") + rows},
            )
            print(
                f"added {a.teams * 3} lines to the track email list (track {a.track})"
            )

    def make(t):
        t["id"] = api(
            s,
            "POST",
            "/teams",
            json={
                "name": t["name"],
                "password": pw,
                **({"bracket_id": bracket} if bracket else {}),
            },
        )["id"]
        for u in t["users"]:
            u["id"] = api(
                s,
                "POST",
                "/users",
                json={
                    "name": u["name"],
                    "email": u["email"],
                    "password": pw,
                    "verified": True,
                },
            )["id"]
            api(s, "POST", f"/teams/{t['id']}/members", json={"user_id": u["id"]})
        api(s, "PATCH", f"/teams/{t['id']}", json={"captain_id": t["users"][0]["id"]})

    t0, errors = time.time(), []
    with ThreadPoolExecutor(a.workers) as ex:
        for t, f in [(t, ex.submit(make, t)) for t in teams]:
            try:
                f.result()
            except Exception as e:  # noqa: BLE001
                errors.append(f"{t['name']}: {e}")
    json.dump(
        state, open(STATE, "w"), indent=1
    )  # saved even on errors, so cleanup finds partial work
    print(
        f"created {sum('id' in t for t in teams)} teams in {time.time() - t0:.0f}s -> {STATE}"
    )
    for e in errors[:10]:
        print("  ✗", e)


# ---------------------------------------------------------------- run
def login(name, pw):
    s = requests.Session()
    s.verify = VERIFY
    r = s.get(f"{URL}/login", timeout=60)
    nonce = re.search(r'name="nonce"(?:[^>]*?)value="([^"]+)"', r.text) or re.search(
        r"csrfNonce': \"([^\"]+)", r.text
    )
    r = s.post(
        f"{URL}/login",
        data={"name": name, "password": pw, "nonce": nonce.group(1)},
        timeout=60,
        allow_redirects=False,
    )
    if r.status_code == 429:
        raise RuntimeError(
            "429 on login: set RATELIMIT_DISABLE=true (see top of script)"
        )
    if r.status_code != 302:
        raise RuntimeError(f"login failed (HTTP {r.status_code})")
    page = s.get(f"{URL}/challenges", timeout=60).text  # real page load, like a player
    s.headers["CSRF-Token"] = re.search(r"csrfNonce': \"([^\"]+)", page).group(1)
    return s


def player(u, pw, cid):
    """One player: login, list challenges, Fetch Instance. Returns timings + result."""
    r = {"user": u["name"]}
    t = time.time()
    try:
        s = login(u["name"], pw)
        r["login"] = time.time() - t
        s.get(f"{URL}/api/v1/challenges", timeout=60)
        t = time.time()
        resp = s.post(
            f"{URL}/api/v1/containers/request", json={"challenge_id": cid}, timeout=120
        )
        r["request"] = time.time() - t
        j = resp.json()
        if resp.status_code == 429:
            raise RuntimeError("429 on instance request: set RATELIMIT_DISABLE=true")
        if "error" in j:
            raise RuntimeError(f"HTTP {resp.status_code}: {j['error']}")
        r["result"], r["uuid"] = j.get("status"), j.get("instance_uuid")
        r["session"] = s
    except Exception as e:  # noqa: BLE001
        r["error"] = str(e)
    return r


def run(a):
    state = json.load(open(STATE))
    pw, teams = state["password"], [t for t in state["teams"] if "id" in t]
    users = [(t, u) for t in teams for u in t["users"]]
    print(
        f"{len(users)} players ({len(teams)} teams) hitting challenge {a.challenge} with {a.workers} workers…"
    )

    t0 = time.time()
    with ThreadPoolExecutor(a.workers) as ex:
        res = list(
            ex.map(
                lambda tu: dict(player(tu[1], pw, a.challenge), team=tu[0]["name"]),
                users,
            )
        )
    took = time.time() - t0

    ok = [r for r in res if "error" not in r]
    errs = {}
    for r in res:
        if "error" in r:
            errs[r["error"]] = errs.get(r["error"], 0) + 1
    per_team = {}
    for r in ok:
        per_team.setdefault(r["team"], set()).add(r["uuid"])
    dup = [t for t, u in per_team.items() if len(u) > 1]

    print(
        f"\ndone in {took:.0f}s: {len(ok)}/{len(res)} players OK, {len(per_team)} teams got an instance"
    )
    for name in ("login", "request"):
        xs = [r[name] for r in ok]
        if xs:
            print(
                f"  {name:8s} p50 {statistics.median(xs):.2f}s  p95 {pct(xs, 0.95):.2f}s  max {max(xs):.2f}s"
            )
    print(
        f"  results: created {sum(r['result'] == 'created' for r in ok)}, existing {sum(r['result'] == 'existing' for r in ok)}"
    )
    if dup:
        print(
            f"  ⚠ {len(dup)} team(s) got MORE THAN ONE instance (teammates raced): {', '.join(dup[:5])}"
        )
    for e, n in sorted(errs.items(), key=lambda x: -x[1])[:10]:
        print(f"  ✗ {n} × {e}")

    # wait until containers are actually running (one poll per team)
    first = {}
    for r in ok:
        first.setdefault(r["team"], r["session"])
    deadline, status = time.time() + a.wait, {}
    while time.time() < deadline:
        with ThreadPoolExecutor(a.workers) as ex:
            got = ex.map(
                lambda kv: (
                    kv[0],
                    kv[1]
                    .get(f"{URL}/api/v1/containers/info/{a.challenge}", timeout=60)
                    .json()
                    .get("status"),
                ),
                [kv for kv in first.items() if status.get(kv[0]) != "running"],
            )
            status.update(got)
        n = sum(v == "running" for v in status.values())
        print(f"  running: {n}/{len(first)}  ({time.time() - t0:.0f}s since start)")
        if n == len(first):
            break
        time.sleep(5)
    print(
        "\nNow check the server:  docker ps --filter label=ctfd.managed=true | wc -l ; docker stats --no-stream ; free -g"
    )


# ---------------------------------------------------------------- cleanup
def cleanup(a):
    if not os.path.exists(STATE):
        die(f"no {STATE}: nothing to clean")
    state = json.load(open(STATE))
    s, pw = admin(), state["password"]
    teams = [t for t in state["teams"] if "id" in t]

    def stop(t):
        try:
            sess = login(t["users"][0]["name"], pw)
            if a.challenge:
                sess.post(
                    f"{URL}/api/v1/containers/stop",
                    json={"challenge_id": a.challenge},
                    timeout=120,
                )
        except Exception:  # noqa: BLE001
            pass
        try:
            api(s, "DELETE", f"/teams/{t['id']}")
        except Exception as e:  # noqa: BLE001
            print(f"  ✗ team {t['name']}: {e}")
        for u in t["users"]:
            if "id" in u:
                try:
                    api(s, "DELETE", f"/users/{u['id']}")
                except Exception as e:  # noqa: BLE001
                    print(f"  ✗ user {u['name']}: {e}")

    with ThreadPoolExecutor(a.workers) as ex:
        list(ex.map(stop, teams))
    lines = config(s, "tracks_list").splitlines()
    keep = [ln for ln in lines if not TEST_LINE.match(ln)]
    if len(keep) != len(lines):
        api(s, "PATCH", "/configs", json={"tracks_list": "\n".join(keep)})
        print(f"removed {len(lines) - len(keep)} test lines from the track email list")
    os.remove(STATE)
    print(f"deleted {len(teams)} test teams and their users")
    if not a.challenge:
        print(
            "note: no --challenge given, instances were not stopped; they expire on their own timeout"
        )


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("phase", choices=["setup", "run", "cleanup"])
    ap.add_argument("--teams", type=int, default=350)
    ap.add_argument(
        "--track",
        help="put the test teams in this track (Admin -> Tracks), e.g. Beginner",
    )
    ap.add_argument(
        "--challenge",
        type=int,
        help="container challenge id (run, and cleanup to stop instances)",
    )
    ap.add_argument("--workers", type=int, default=50, help="parallel players at once")
    ap.add_argument(
        "--wait",
        type=int,
        default=300,
        help="seconds to wait for instances to be running",
    )
    a = ap.parse_args()
    if a.phase == "run" and not a.challenge:
        die("run needs --challenge <id>")
    {"setup": setup, "run": run, "cleanup": cleanup}[a.phase](a)


if __name__ == "__main__":
    main()

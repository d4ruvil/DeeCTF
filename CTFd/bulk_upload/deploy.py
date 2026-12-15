#!/usr/bin/env python3
"""
Deploy challenges from challenge.yml folders (shared by the CLI and Admin -> Challenges -> Bulk Upload).

CLI: python3 scripts/deploy_challenges.py ...   (that file just runs this one)

For every folder with a challenge.yml (see Challenges/sample-challenge-2.0/):
  1. validate:  required fields, track exists, flag rules, files exist   (nothing is changed if this fails)
  2. build:     docker build the image of every `type: container` challenge
  3. upload:    create the challenge in CTFd, or update it if one with the same name exists
                (files, hints, tags, flags), and put it in its track's Module
  4. --check:   run solution/solve.py against a throwaway local copy and confirm it gets the flag

Setup (once):
  pip install requests pyyaml          (or: sudo apt install python3-requests python3-yaml)
  CTFd -> Settings -> Access Tokens -> Generate (as an ADMIN), then:
  export CTFD_URL=https://127.0.0.1  CTFD_TOKEN=ctfd_xxx
  export CTFD_VERIFY=conf/nginx/certs/cert.pem   # self-signed cert: CA/cert file, or 0 = don't verify

Use:
  python3 scripts/deploy_challenges.py "/path/to/Challenges"            # everything below that folder
  python3 scripts/deploy_challenges.py "/path/to/Challenges/web-x"      # one challenge
  ... --check            also test each challenge with its solve.py before uploading
  ... --dry-run          validate (and --check) only, upload nothing
  ... --state visible    override the state in challenge.yml (default: what the yml says)

challenge.yml extras this script reads (on top of the sample's fields):
  track: <a track name from Admin -> Tracks> | All    (All or empty = visible to every team)
"""

import argparse
import os
import re
import secrets
import socket
import subprocess
import sys
import time

import yaml

TRACK_ALL = "all"


class DeployError(Exception):
    pass


def die(msg):
    raise DeployError(msg)


# ---------------------------------------------------------------- discovery + validation


def find_challenges(root):
    if os.path.isfile(os.path.join(root, "challenge.yml")):
        return [root]
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d
            for d in dirnames
            if not d.startswith(".")
            and d not in ("node_modules", "solution", "src", "dist")
        ]
        if "challenge.yml" in filenames:
            found.append(dirpath)
            dirnames[:] = []  # don't descend into a challenge
    return sorted(found)


def load(path):
    with open(os.path.join(path, "challenge.yml")) as f:
        c = yaml.safe_load(f) or {}
    c["_dir"] = path
    c.setdefault("extra", {})
    return c


def validate(c, tracks):
    """Return a list of problems (empty = OK)."""
    p, ex, t = [], c["extra"], c.get("type")
    for k in ("name", "category", "description", "type"):
        if not c.get(k):
            p.append(f"missing `{k}`")
    track = str(c.get("track") or TRACK_ALL).strip().lower()
    if track != TRACK_ALL and tracks is not None and track not in tracks:
        p.append(
            f"track {c.get('track')!r} has no module linked to an audience of that name "
            f"(known: {', '.join(sorted(tracks)) or 'none'})"
        )
    if t == "container":
        for k in ("image", "internal_ports", "connection_type", "flag_pattern"):
            if not ex.get(k):
                p.append(f"container: missing extra.{k}")
        if ex.get("flag_pattern") and not re.search(r"<ran_\d+>", ex["flag_pattern"]):
            p.append(
                "container: flag_pattern has no <ran_N>: every team would get the SAME flag"
            )
        if c.get("flags"):
            p.append(
                "container: `flags` must be empty (they'd be a shared flag for all teams)"
            )
        if not os.path.isfile(os.path.join(c["_dir"], "Dockerfile")):
            p.append("container: no Dockerfile")
    elif t in ("dynamic", "standard"):
        if not c.get("flags"):
            p.append("file-only: `flags` is empty")
        if t == "standard" and c.get("value") is None:
            p.append("standard: missing `value`")
        if t == "dynamic" and not all(k in ex for k in ("initial", "decay", "minimum")):
            p.append("dynamic: extra needs initial, decay, minimum")
    elif t:
        p.append(f"unknown type {t!r} (container / dynamic / standard)")
    can = c.get("canaries")
    if can is not None and not (
        isinstance(can, list) and all(isinstance(x, str) and x.strip() for x in can)
    ):
        p.append("`canaries` must be a list of fake flags (text)")
    elif can:
        real = {
            str(f if isinstance(f, str) else (f or {}).get("content", "")).strip()
            for f in c.get("flags") or []
        }
        if real & {x.strip() for x in can}:
            p.append("a canary is the same as the real flag")
    root = os.path.realpath(c["_dir"])
    for f in c.get("files") or []:
        if not os.path.realpath(os.path.join(root, str(f))).startswith(root + os.sep):
            p.append(f"file {f} points outside the challenge folder")
        elif not os.path.isfile(os.path.join(c["_dir"], f)):
            p.append(f"file not found: {f}")
        elif not f.replace("\\", "/").startswith("dist/"):
            p.append(f"file {f} is not in dist/ (only dist/ is meant for players)")
    return p


# ---------------------------------------------------------------- docker build + check


def build(c, log=print):
    img = c["extra"]["image"]
    log(f"  build  {img}")
    r = subprocess.run(
        ["docker", "build", "-q", "-t", img, c["_dir"]], capture_output=True, text=True
    )
    if r.returncode:
        die(f"docker build failed for {c['name']}:\n{r.stderr[-2000:]}")


def _wait_port(port, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.5)
    return False


def check(c):
    """Run solution/solve.py; True if it prints the expected flag."""
    solver = os.path.join(c["_dir"], "solution", "solve.py")
    if not os.path.isfile(solver):
        print("  check  SKIPPED (no solution/solve.py)")
        return True
    if c["type"] != "container":
        flags = [f if isinstance(f, str) else f.get("content", "") for f in c["flags"]]
        out = subprocess.run(
            [sys.executable, solver], capture_output=True, text=True, timeout=120
        ).stdout
        ok = any(f and f in out for f in flags)
        print(f"  check  {'OK' if ok else 'FAILED'} (file-only solver)")
        return ok
    ex = c["extra"]
    want = f"{str(ex['flag_pattern']).split('{')[0] or 'flag'}{{deploy_check_{secrets.token_hex(6)}}}"
    port = str(ex["internal_ports"]).split(",")[0].strip()
    cid = subprocess.run(
        [
            "docker",
            "run",
            "-d",
            "--rm",
            "--memory",
            "256m",
            "-e",
            f"FLAG={want}",
            "-p",
            f"127.0.0.1::{port}",
            ex["image"],
        ],
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not cid:
        print("  check  FAILED (container did not start)")
        return False
    try:
        host_port = int(
            subprocess.run(
                ["docker", "port", cid, port], capture_output=True, text=True
            ).stdout.split(":")[-1]
        )
        if not _wait_port(host_port):
            print("  check  FAILED (port never opened)")
            return False
        time.sleep(1)
        conn = str(ex["connection_type"]).lower()
        args = (
            [f"http{'s' if conn == 'https' else ''}://127.0.0.1:{host_port}"]
            if conn in ("http", "https", "web")
            else ["127.0.0.1", str(host_port)]
        )
        out = subprocess.run(
            [sys.executable, solver, *args], capture_output=True, text=True, timeout=180
        ).stdout
        ok = want in out
        print(
            f"  check  {'OK' if ok else 'FAILED'} (solve.py vs. a local instance with a test flag)"
        )
        return ok
    finally:
        subprocess.run(["docker", "rm", "-f", cid], capture_output=True)


# ---------------------------------------------------------------- CTFd API


class CTFd:
    """HTTP client for the CLI. The web page uses an in-process client with the same call()."""

    def __init__(self, url, token):
        import requests

        self.url = url.rstrip("/")
        self.s = requests.Session()
        # CTFD_VERIFY: path to a CA/cert file, or 0 to skip TLS checks. Default: verify normally.
        verify = os.environ.get("CTFD_VERIFY") or True
        if verify == "0":
            verify = False
            print(
                "WARNING: CTFD_VERIFY=0, TLS certificate NOT verified", file=sys.stderr
            )
            requests.packages.urllib3.disable_warnings()
        self.s.verify = verify
        self.s.headers["Authorization"] = f"Token {token}"

    def call(self, method, path, **kw):
        # CTFd only honours the token on JSON requests (and multipart file uploads),
        # so send the JSON content type on EVERY request, GETs included; requests
        # sets multipart itself when files= is given.
        if "files" not in kw:
            kw.setdefault("headers", {})["Content-Type"] = "application/json"
        # A redirect means CTFd ignored the token and sent us to the login page.
        r = self.s.request(
            method, f"{self.url}/api/v1{path}", timeout=60, allow_redirects=False, **kw
        )
        if r.is_redirect:
            die(
                f"{method} {path}: redirected to login: token invalid/expired or not an admin token"
            )
        try:
            body = r.json()
        except ValueError:
            die(
                f"{method} {path}: HTTP {r.status_code}, not JSON (wrong CTFD_URL or token?)"
            )
        if not r.ok or body.get("success") is False:
            die(
                f"{method} {path}: HTTP {r.status_code} {body.get('errors') or body.get('message')}"
            )
        return body.get("data")


def tracks(api):
    """track name (lowercase) -> module id, via the audience each module is linked to."""
    aud = {a["id"]: a["name"].strip().lower() for a in api.call("GET", "/audiences")}
    out = {}
    for m in api.call("GET", "/modules"):
        for link in api.call("GET", f"/modules/{m['id']}/audiences"):
            if link["audience_id"] in aud:
                out[aud[link["audience_id"]]] = m["id"]
    return out


def existing(api):
    return {
        ch["name"]: ch
        for ch in api.call("GET", "/challenges", params={"view": "admin"})
    }


def payload(c, state):
    ex, t = c["extra"], c["type"]
    d = {
        "name": c["name"],
        "category": c["category"],
        "description": c["description"],
        "type": t,
        "state": state or c.get("state", "hidden"),
        "max_attempts": int(c.get("attempts") or 0),
    }
    if c.get("connection_info"):
        d["connection_info"] = c["connection_info"]
    if t == "container":
        for k in (
            "image",
            "internal_ports",
            "connection_type",
            "flag_pattern",
            "command",
        ):
            if ex.get(k) is not None:
                d[k] = str(ex[k])
        d["scoring_type"] = ex.get("scoring_type", "dynamic")
        if d["scoring_type"] == "dynamic":
            d.update(
                initial=ex["initial"],
                decay=ex["decay"],
                minimum=ex["minimum"],
                decay_function=ex.get("decay_function", "linear"),
            )
        else:
            d["value"] = c.get("value") or ex.get("initial") or 100
    elif t == "dynamic":
        d.update(
            initial=ex["initial"],
            decay=ex["decay"],
            minimum=ex["minimum"],
            function=ex.get("decay_function", ex.get("function", "linear")),
        )
    else:
        d["value"] = c["value"]
    return d


def upload(api, c, tracks, existing, state, log=print):
    name, t = c["name"], c["type"]
    data = payload(c, state)
    if name in existing:
        cid = existing[name]["id"]
        data.pop("type")  # the type of an existing challenge can't change
        api.call("PATCH", f"/challenges/{cid}", json=data)
        log(f"  update challenge #{cid}")
        # replace children so the yml stays the single source of truth
        for kind in ("hints", "tags", "files") + (
            () if t == "container" else ("flags",)
        ):
            for item in api.call("GET", f"/challenges/{cid}/{kind}"):
                api.call("DELETE", f"/{kind}/{item['id']}")
    else:
        cid = api.call("POST", "/challenges", json=data)["id"]
        log(f"  create challenge #{cid}")
        for topic in c.get("topics") or []:  # admin-only labels; only set on creation
            api.call(
                "POST",
                "/topics",
                json={"challenge_id": cid, "value": str(topic), "type": "challenge"},
            )

    if t != "container":
        for f in c["flags"]:
            f = {"type": "static", "content": f} if isinstance(f, str) else f
            data = "case_insensitive" if f.get("data") == "case_insensitive" else ""
            api.call(
                "POST",
                "/flags",
                json={
                    "challenge_id": cid,
                    "type": f.get("type", "static"),
                    "content": f["content"],
                    "data": data,
                },
            )
    for h in c.get("hints") or []:
        h = {"content": h, "cost": 0} if isinstance(h, str) else h
        api.call(
            "POST",
            "/hints",
            json={
                "challenge_id": cid,
                "content": h["content"],
                "cost": int(h.get("cost", 0)),
            },
        )
    for tag in c.get("tags") or []:
        api.call("POST", "/tags", json={"challenge_id": cid, "value": str(tag)})
    for rel in c.get("files") or []:
        with open(os.path.join(c["_dir"], rel), "rb") as fh:
            api.call(
                "POST",
                "/files",
                files={"file": (os.path.basename(rel), fh)},
                data={"challenge_id": cid, "type": "challenge"},
            )

    track = str(c.get("track") or TRACK_ALL).strip().lower()
    if track == TRACK_ALL:
        api.call("PATCH", f"/challenges/{cid}", json={"module_id": None})
        log("  track  All (no module: visible to every track)")
    else:
        api.call(
            "POST", f"/modules/{tracks[track]}/challenges", json={"challenge_id": cid}
        )
        log(f"  track  {c['track']} (module #{tracks[track]})")


# ---------------------------------------------------------------- main


def main():
    try:
        _main()
    except DeployError as e:
        sys.exit(f"ERROR: {e}")


def _main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("path", help="Challenges folder, or one challenge folder")
    ap.add_argument(
        "--check",
        action="store_true",
        help="test each challenge with solution/solve.py first",
    )
    ap.add_argument(
        "--dry-run", action="store_true", help="validate (and --check), upload nothing"
    )
    ap.add_argument(
        "--state",
        choices=["hidden", "visible"],
        help="override state from challenge.yml",
    )
    a = ap.parse_args()

    url, token = os.environ.get("CTFD_URL"), os.environ.get("CTFD_TOKEN")
    if not (url and token) and not a.dry_run:
        die(
            "set CTFD_URL and CTFD_TOKEN (admin access token from CTFd -> Settings -> Access Tokens)"
        )
    api = (
        CTFd(url, token) if url and token else None
    )  # authors can --dry-run without CTFd

    dirs = find_challenges(a.path)
    if not dirs:
        die(f"no challenge.yml found under {a.path}")
    chals = [load(d) for d in dirs]
    known = tracks(api) if api else None
    if known is None:
        print("(no CTFD_URL/CTFD_TOKEN: track names not checked against CTFd)")

    # 1. validate everything first: one bad yml stops the whole run before anything changes
    bad = 0
    names = {}
    for c in chals:
        probs = validate(c, known)
        if c.get("name") in names:
            probs.append(f"same name as {names[c['name']]}")
        names[c.get("name")] = c["_dir"]
        if probs:
            bad += 1
            print(f"✗ {c['_dir']}")
            for pr in probs:
                print(f"    - {pr}")
    if bad:
        die(f"{bad} challenge(s) have problems. Fix them; nothing was changed.")
    print(f"✓ {len(chals)} challenge(s) valid\n")

    have = {} if a.dry_run else existing(api)
    failed = []
    for c in chals:
        print(f"▶ {c['name']}  [{c['type']}, {c.get('track') or 'All'}]  {c['_dir']}")
        if c["type"] == "container":
            build(c)
        if a.check and not check(c):
            failed.append(c["name"])
            print("  SKIPPED upload (check failed)\n")
            continue
        if not a.dry_run:
            upload(api, c, known, have, a.state)
        print()

    done = len(chals) - len(failed)
    print(
        f"Done: {done}/{len(chals)} {'checked' if a.dry_run else 'deployed'}."
        + (f" FAILED checks: {', '.join(failed)}" if failed else "")
    )
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()

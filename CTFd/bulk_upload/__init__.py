"""
Admin -> Challenges -> Bulk Upload.

1. Admin drops a zip with one or many challenge folders.
2. Every folder is validated with the same rules as scripts/deploy_challenges.py and shown in a table.
   A folder without challenge.yml gets a fixed-field form that writes one (ymlform.convert).
3. Import runs in the background: docker build (container challenges) + create/update through
   CTFd's own API in-process (deploy.upload), with a live log. Job state lives in Redis, so any
   gunicorn worker can answer the progress polls; the extracted zip lives in a shared temp dir.

"Test with solve.py" runs the author's solve.py in throwaway containers (never inside CTFd):
files are copied in with put_archive, the instance sits on an internal (no internet) network.
"""

import hashlib
import hmac as _hmac
import io
import json
import logging
import os
import re
import secrets
import shutil
import tarfile
import tempfile
import threading
import time
import uuid
import zipfile
from contextlib import contextmanager

import yaml
from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

from CTFd.cache import cache
from CTFd.models import Audiences, Challenges, Configs, ModuleAudienceAccess, Users, db
from CTFd.utils import get_config, set_config
from CTFd.utils.config import can_send_mail
from CTFd.utils.decorators import admins_only, ratelimit
from CTFd.utils.email import sendmail
from CTFd.utils.security.signing import hmac

from . import deploy, ymlform

log = logging.getLogger(__name__)
bulk = Blueprint("bulk_upload", __name__)

WORK = os.path.join(tempfile.gettempdir(), "deectf-bulk")
MAX_MEMBERS = 20000
KEEP_SECONDS = 24 * 3600
ID_RE = re.compile(r"^[a-f0-9]{32}$")
MARKERS = (
    "Dockerfile",
    "dist",
    "solution",
    "src",
)  # what a challenge folder without a yml looks like
# Admin-settable limits (config bulk_limit_<name>, stored in bytes/seconds; unset = the default).
# Author-link limits: the link is public-ish, so one author (or a leaked link) can't fill the disk.
# docker build of a container challenge: network stays on (pip/apt), memory/CPU/time are capped.
UNITS = {"": 1, "MB": 1024**2, "GB": 1024**3, "s": 1, "min": 60}
LIMITS = {  # name: (default in bytes/seconds/count, form unit, max in that unit, label)
    "max_unzipped": (2 * 1024**3, "GB", 1024, "Admin zip, extracted"),
    "max_pending_per_link": (25, "", 10000, "Pending submissions per author link"),
    "max_subs_bytes": (5 * 1024**3, "GB", 1024, "All author submissions on disk"),
    "max_author_request": (
        500 * 1024**2,
        "MB",
        100 * 1024,
        "One author upload (request size)",
    ),
    "max_author_unzipped": (
        500 * 1024**2,
        "MB",
        100 * 1024,
        "One author zip, extracted",
    ),
    "build_memory": (2 * 1024**3, "MB", 64 * 1024, "docker build memory (and swap)"),
    "build_cpushares": (512, "", 262144, "docker build CPU shares"),
    "build_timeout": (15 * 60, "min", 24 * 60, "docker build time"),
    "solve_timeout": (180, "s", 3600, "solve.py run time"),
    "solve_concurrency": (2, "", 64, "Solve checks at once (others wait)"),
}
SOLVE_SLOTS = "deectf_bulk:solve_slots"
SLOT_POLL = 2  # seconds between tries for a free solve-check slot
# atomic: drop slots older than the TTL (crashed jobs), then take one if fewer than the limit are held
ACQUIRE_SLOT = """
redis.call('zremrangebyscore', KEYS[1], 0, tonumber(ARGV[1]) - tonumber(ARGV[2]))
if redis.call('zcard', KEYS[1]) < tonumber(ARGV[3]) then
  redis.call('zadd', KEYS[1], ARGV[1], ARGV[4])
  redis.call('expire', KEYS[1], ARGV[2])
  return 1
end
return 0
"""
_canary_lock = threading.Lock()  # used only without Redis (one process)
VIEW_MAX = 1024**2  # file viewer: show at most 1 MB of text
# form options (admin settings), defaults when unset
DEFAULT_CATEGORIES = ["Web", "Crypto", "Pwn", "Reverse", "Forensics", "OSINT", "Misc"]
DEFAULT_DIFFICULTIES = ["Easy", "Medium", "Hard"]
# solve check: author code only ever runs in these throwaway containers
SOLVER_IMAGE = "deectf-solver:latest"
SOLVER_DOCKERFILE = (
    b"FROM python:3.12-slim\nRUN pip install --no-cache-dir requests pycryptodome\n"
)
SOLVE_MAX_COPY = 200 * 1024**2  # bytes copied into the solver container
LABELS = {"deectf.solvecheck": "1"}
BUILD_LABELS = {
    "deectf.build": "1"
}  # docker-guard lets a build overwrite only tags DeeCTF built
# runs in the solver container: wait for the instance port, then exec solve.py with the same args
WAIT_THEN_SOLVE = (
    "import os,socket,sys,time\n"
    "h,p=sys.argv[1],int(sys.argv[2]);a=sys.argv[3:];end=time.time()+30\n"
    "while time.time()<end:\n"
    " try: socket.create_connection((h,p),2).close();break\n"
    " except OSError: time.sleep(0.5)\n"
    "else: print('instance port never opened');sys.exit(3)\n"
    "time.sleep(1);os.execvp('python',['python','solution/solve.py',*a])\n"
)


# ---------------------------------------------------------------- helpers
def limit(name):
    """Admin-set limit in bytes/seconds/count, or the default when unset or out of range."""
    default, unit, hi, _ = LIMITS[name]
    try:
        v = int(get_config(f"bulk_limit_{name}"))
    except (TypeError, ValueError):
        return default
    return v if 0 < v <= hi * UNITS[unit] else default


def _redis():
    """The raw Redis client behind CTFd's cache, or None (simple cache in tests)."""
    return getattr(getattr(cache, "cache", None), "_write_client", None)


def _nginx_limit():
    """client_max_body_size of conf/nginx/http.conf in bytes (0 = unlimited), or None if unreadable."""
    conf = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))),
        "conf",
        "nginx",
        "http.conf",
    )
    try:
        m = re.search(
            r"^\s*client_max_body_size\s+(\d+)([kKmMgG]?)\s*;", open(conf).read(), re.M
        )
    except OSError:
        return None
    if not m:
        return 1024**2  # nginx default: 1 MB
    return (
        int(m.group(1))
        * {"": 1, "k": 1024, "m": 1024**2, "g": 1024**3}[m.group(2).lower()]
    )


def _limit_hints():
    """Request-size settings that a proxy or Flask would cut off before DeeCTF sees them."""
    caps = [
        ("nginx client_max_body_size", _nginx_limit()),
        ("Flask MAX_CONTENT_LENGTH", current_app.config.get("MAX_CONTENT_LENGTH")),
    ]
    return [
        f"{LIMITS[k][3]} ({limit(k) // 1024**2} MB) is more than {what} ({cap // 1024**2} MB): "
        f"bigger uploads are refused before they reach DeeCTF"
        for k in ("max_author_request", "max_unzipped")
        for what, cap in caps
        if cap and limit(k) > cap
    ]


@contextmanager
def _solve_slot(out):
    """Wait for one of `solve_concurrency` slots, shared by all gunicorn workers through Redis.
    A slot older than build + solve time + 5 min is dropped, so a crashed job can't hold one forever."""
    r = _redis()
    if r is None:  # ponytail: no Redis = single-process test setup, no cap
        yield
        return
    token, told = uuid.uuid4().hex, False
    ttl = limit("build_timeout") + limit("solve_timeout") + 300
    while not r.eval(
        ACQUIRE_SLOT,
        1,
        SOLVE_SLOTS,
        time.time(),
        ttl,
        limit("solve_concurrency"),
        token,
    ):
        if not told:
            out(
                f"  waiting for a free slot (at most {limit('solve_concurrency')} solve checks at once)"
            )
            told = True
        time.sleep(SLOT_POLL)
    try:
        yield
    finally:
        r.zrem(SOLVE_SLOTS, token)


def _subs():
    """Author submissions waiting for an admin: kept on the uploads volume (survive restarts)."""
    return os.path.join(current_app.config["UPLOAD_FOLDER"], "submissions")


def _upload_dir(upload_id):
    if ID_RE.match(upload_id or ""):
        for base in (WORK, _subs()):
            if os.path.isdir(os.path.join(base, upload_id)):
                return os.path.join(base, upload_id)
    abort(404, description="Upload expired or not found: upload the zip again")


def _clean_old():
    if not os.path.isdir(WORK):
        return
    for name in os.listdir(WORK):
        p = os.path.join(WORK, name)
        if time.time() - os.path.getmtime(p) > KEEP_SECONDS:
            shutil.rmtree(p, ignore_errors=True)


def _inside(root, rel):
    """realpath of root/rel, or 404 if it escapes root (../, absolute paths, symlinks)."""
    root = os.path.realpath(root)
    p = os.path.realpath(os.path.join(root, rel or ""))
    if p != root and not p.startswith(root + os.sep):
        abort(404)
    return p


def _unpack(files, dest, max_bytes=None):
    """Uploaded files -> challenge folder(s) in dest. Either ONE .zip, or ONE challenge.yml (any name ending
    .yml/.yaml) plus optional player files, which go to its dist/. Raises ValueError with a readable message."""
    files = [f for f in files if f and f.filename]
    zips = [f for f in files if f.filename.lower().endswith(".zip")]
    ymls = [f for f in files if f.filename.lower().endswith((".yml", ".yaml"))]
    if len(zips) == 1 and len(files) == 1:
        try:
            _extract(zips[0].stream, dest, max_bytes)
        except zipfile.BadZipFile as e:
            raise ValueError(f"Bad zip: {e}")
        return
    if len(ymls) != 1 or zips:
        raise ValueError(
            "Upload ONE .zip, or ONE challenge.yml (plus its player files)"
        )
    raw = ymls[0].read(1024**2 + 1)
    if len(raw) > 1024**2:
        raise ValueError("challenge.yml is bigger than 1 MB")
    try:
        name = (yaml.safe_load(raw) or {}).get("name")
    except Exception:  # noqa: BLE001  broken YAML: still saved, the check below reports it
        name = None
    d = os.path.join(dest, _slug(str(name or "challenge")))
    os.makedirs(os.path.join(d, "dist"))
    with open(os.path.join(d, "challenge.yml"), "wb") as fh:
        fh.write(raw)
    for f in files:
        if f is not ymls[0]:
            n = secure_filename(f.filename)
            if n:
                f.save(os.path.join(d, "dist", n))


def _extract(fileobj, dest, max_bytes=None):
    max_bytes = max_bytes or limit("max_unzipped")
    with zipfile.ZipFile(fileobj) as z:
        infos = z.infolist()
        if len(infos) > MAX_MEMBERS:
            raise ValueError(f"zip has more than {MAX_MEMBERS} files")
        if sum(i.file_size for i in infos) > max_bytes:
            raise ValueError(
                f"zip is bigger than {max_bytes // 1024**2} MB when extracted"
            )
        root = os.path.realpath(dest)
        for i in infos:
            target = os.path.realpath(os.path.join(root, i.filename))
            if target != root and not target.startswith(root + os.sep):
                raise ValueError(f"unsafe path in zip: {i.filename}")
        z.extractall(root)  # noqa: S202 - every member path was checked above
    for junk in ("__MACOSX",):
        shutil.rmtree(os.path.join(dest, junk), ignore_errors=True)


def _tracks():
    """lowercase track -> module id, plus display names, from modules linked to audiences."""
    out, names = {}, {}
    for link, aud in (
        ModuleAudienceAccess.query.join(
            Audiences, ModuleAudienceAccess.audience_id == Audiences.id
        )
        .add_entity(Audiences)
        .all()
    ):
        key = aud.name.strip().lower()
        out[key], names[key] = link.module_id, aud.name.strip()
    return out, sorted(names.values())


def _form_opts():
    """Admin-set choices for the challenge form (Bulk Upload page and author page)."""

    def num(k, d):
        try:
            return int(get_config(k))
        except (TypeError, ValueError):
            return d

    return {
        "categories": ymlform.lines(str(get_config("bulk_categories") or ""))
        or DEFAULT_CATEGORIES,
        "difficulties": ymlform.lines(str(get_config("bulk_difficulties") or ""))
        or DEFAULT_DIFFICULTIES,
        "points_min": num("bulk_points_min", 10),
        "points_max": num("bulk_points_max", 1000),
    }


def _opt_problems(r):
    """Form answers vs. the admin's form options (FORM paths only, never uploaded challenge.yml)."""
    o, p = _form_opts(), []
    low = lambda xs: [x.lower() for x in xs]  # noqa: E731
    if r.get("category") and r["category"].lower() not in low(o["categories"]):
        p.append(
            f"Category {r['category']!r} is not allowed (choose: {', '.join(o['categories'])})"
        )
    if r.get("difficulty") and r["difficulty"].lower() not in low(o["difficulties"]):
        p.append(
            f"Difficulty {r['difficulty']!r} is not allowed (choose: {', '.join(o['difficulties'])})"
        )
    pts = ymlform.to_int(r.get("initial"))
    if pts is not None and not o["points_min"] <= pts <= o["points_max"]:
        p.append(f"Points must be between {o['points_min']} and {o['points_max']}")
    return p


def _add_honeypots(canaries):
    """Merge a challenge's canary flags into config honeypot_flags (read by scripts/cheat_report.py).
    Read-modify-write under a Redis lock: parallel imports must not drop each other's entries."""
    r = _redis()
    with (
        r.lock("deectf_bulk:honeypot_lock", timeout=30, blocking_timeout=60)
        if r is not None
        else _canary_lock
    ):
        db.session.commit()  # new transaction: see what another worker just committed (not a cached snapshot)
        row = Configs.query.filter_by(key="honeypot_flags").first()
        have = ymlform.lines(str((row.value if row else "") or ""))
        new = list(
            dict.fromkeys(
                have + [str(x).strip() for x in canaries or [] if str(x).strip()]
            )
        )
        if new != have:
            set_config("honeypot_flags", "\n".join(new))
    return len(new) - len(have)


def _slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "challenge"


def _platform_images():
    """Image tags used by non-challenge containers (CTFd, DB, ...): a yml must never overwrite them."""
    try:
        from CTFd.containers.models.config import ContainerConfig
        from CTFd.containers.services.docker_service import make_client

        # sparse: no per-container inspect (docker-guard only lets DeeCTF inspect its own containers)
        client = make_client(ContainerConfig.get("docker_socket"), timeout=10)
        refs = {
            c.attrs.get("Image", "")
            for c in client.containers.list(all=True, sparse=True)
            if "ctfd.managed" not in (c.attrs.get("Labels") or {})
        }
        return {r if ":" in r.rsplit("/", 1)[-1] else f"{r}:latest" for r in refs if r}
    except Exception:  # noqa: BLE001  docker unreachable: the build step will say so
        return set()


def _scan(root):
    """Validate every challenge in the extracted zip -> rows for the table."""
    tracks, _ = _tracks()
    have = {c.name: c.id for c in Challenges.query.all()}
    protected = _platform_images()
    found, rows, names = deploy.find_challenges(root), [], {}
    for d in found:
        rel = os.path.relpath(d, root)
        try:
            c = deploy.load(d)
            probs = deploy.validate(c, tracks)
        except Exception as e:  # noqa: BLE001  broken YAML etc.
            rows.append(
                {"dir": rel, "status": "error", "problems": [f"challenge.yml: {e}"]}
            )
            continue
        has_solver = os.path.isfile(os.path.join(d, "solution", "solve.py"))
        img = str(c["extra"].get("image") or "")
        if c.get("type") == "container" and (
            img in protected or f"{img}:latest" in protected
        ):
            probs.append(
                f"image name {img!r} is used by the platform itself: pick another name"
            )
        if c.get("name") in names:
            probs.append(f"same name as {names[c['name']]}")
        names[c.get("name")] = rel
        rows.append(
            {
                "dir": rel,
                "name": c.get("name"),
                "type": c.get("type"),
                "track": c.get("track") or "All",
                "category": c.get("category"),
                "status": "error" if probs else "ok",
                "problems": probs,
                "action": f"update #{have[c['name']]}"
                if c.get("name") in have
                else "new",
                "has_solver": has_solver,
            }
        )

    # folders that look like a challenge but have no challenge.yml -> fill the form
    inside = [os.path.realpath(d) + os.sep for d in found]
    for dirpath, dirnames, filenames in os.walk(root):
        real = os.path.realpath(dirpath) + os.sep
        if any(real.startswith(i) for i in inside):
            dirnames[:] = []
            continue
        dirnames[:] = [x for x in dirnames if not x.startswith(".")]
        if any(m in filenames or m in dirnames for m in MARKERS):
            dist = os.path.join(dirpath, "dist")
            files = (
                sorted(
                    os.path.relpath(os.path.join(p, f), dirpath).replace(os.sep, "/")
                    for p, _, fs in os.walk(dist)
                    for f in fs
                )
                if os.path.isdir(dist)
                else []
            )
            base = os.path.basename(os.path.abspath(dirpath))
            rows.append(
                {
                    "dir": os.path.relpath(dirpath, root),
                    "status": "needs_form",
                    "problems": [],
                    "suggested_name": base.replace("-", " ").replace("_", " ").title(),
                    "has_dockerfile": "Dockerfile" in filenames,
                    "dist_files": files,
                }
            )
            dirnames[:] = []
    return sorted(rows, key=lambda r: r["dir"])


class LocalAPI:
    """CTFd's own REST API, called in-process as the admin who started the import (same as the CLI)."""

    def __init__(self, app, user_id):
        self.c = app.test_client()
        user = Users.query.filter_by(id=user_id, type="admin").first()
        nonce = secrets.token_hex(16)
        with self.c.session_transaction() as s:
            s["id"], s["hash"], s["nonce"] = user.id, hmac(user.password), nonce
        self.nonce, self.h = nonce, {"CSRF-Token": nonce}

    def call(self, method, path, json=None, files=None, data=None, params=None):
        kw = {"headers": self.h, "query_string": params}
        if files:
            form = dict(
                data or {}, nonce=self.nonce
            )  # CTFd reads the CSRF nonce from the form on multipart
            form.update({k: (fh, name) for k, (name, fh) in files.items()})
            kw.update(data=form, content_type="multipart/form-data")
        elif json is not None:
            kw["json"] = json
        else:  # GET/DELETE: still JSON, or CTFd checks the CSRF nonce in a (missing) form body
            kw["content_type"] = "application/json"
        r = self.c.open(f"/api/v1{path}", method=method, **kw)
        body = r.get_json(silent=True)
        if body is None or r.status_code >= 400 or body.get("success") is False:
            msg = (
                (body or {}).get("errors")
                or (body or {}).get("message")
                or f"HTTP {r.status_code}"
            )
            raise deploy.DeployError(f"{method} {path}: {msg}")
        return body.get("data")


def _build(c, out):
    from CTFd.containers.models.config import ContainerConfig
    from CTFd.containers.services.docker_service import make_client

    img, timeout, mem = (
        c["extra"]["image"],
        limit("build_timeout"),
        limit("build_memory"),
    )
    out(f"  build  {img} (a few minutes for big images)")
    # build(timeout=) caps a silent step, the loop caps the total; closing the connection cancels the build.
    client = make_client(
        ContainerConfig.get("docker_socket"), timeout=timeout, low_level=True
    )
    end, tail = time.time() + timeout, ""
    try:
        for x in client.build(
            path=c["_dir"],
            tag=img,
            rm=True,
            forcerm=True,
            decode=True,
            timeout=timeout,
            container_limits={
                "memory": mem,
                "memswap": mem,
                "cpushares": limit("build_cpushares"),
            },
            labels=BUILD_LABELS,
        ):
            tail = (tail + str(x.get("stream") or ""))[-1500:]
            if x.get("error"):
                raise deploy.DeployError(f"docker build failed: {x['error']}\n{tail}")
            if time.time() > end:
                raise deploy.DeployError(
                    f"docker build took over {timeout // 60} minutes: stopped\n{tail}"
                )
    except deploy.DeployError:
        raise
    except Exception as e:  # noqa: BLE001  read timeout, daemon error, ...
        raise deploy.DeployError(f"docker build failed: {e}\n{tail}")
    finally:
        client.close()


def _job_key(job):
    return f"bulk_upload:{job}"


def _job_log(job, status):
    """-> out(line): appends to the job's log in Redis (any worker answers the polls)."""
    lines = []

    def out(line):
        lines.append(line)
        cache.set(_job_key(job), dict(status, log=lines), timeout=KEEP_SECONDS)

    return out


def _run(app, job, root, dirs, state, user_id):
    status = {"state": "running", "ok": 0, "failed": 0}
    out = _job_log(job, status)

    with app.app_context():
        try:
            api = LocalAPI(app, user_id)
            tracks, have = deploy.tracks(api), deploy.existing(api)
            chals = [deploy.load(os.path.join(root, d)) for d in dirs]
            for c in chals:  # re-check: the files may have changed since the preview
                probs = deploy.validate(c, tracks)
                if probs:
                    raise deploy.DeployError(f"{c.get('name')}: {'; '.join(probs)}")
            for c in chals:
                out(f"▶ {c['name']}  [{c['type']}, {c.get('track') or 'All'}]")
                try:
                    if c["type"] == "container":
                        _build(c, out)
                    deploy.upload(api, c, tracks, have, state, out)
                    if c.get("canaries"):
                        out(
                            f"  canary {_add_honeypots(c['canaries'])} new honeypot flag(s) for the cheat report"
                        )
                    status["ok"] += 1
                    out("  ✓ done")
                except Exception as e:  # noqa: BLE001  one broken challenge must not stop the rest
                    status["failed"] += 1
                    out(f"  ✗ {e}")
        except Exception as e:  # noqa: BLE001
            log.exception("bulk upload job %s failed", job)
            status["failed"] += 1
            out(f"✗ {e}")
        status["state"] = "done"
        out(f"Finished: {status['ok']} imported, {status['failed']} failed.")
        if not status["failed"]:
            shutil.rmtree(root, ignore_errors=True)


def _tar(items):
    """In-memory tar of [(path, name in archive)] for put_archive (container paths aren't host paths)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for path, arc in items:
            t.add(
                path, arcname=arc
            )  # symlinks stay links: nothing outside the folder is read
    return buf.getvalue()


def _solvecheck(c, out):
    """Run solution/solve.py in throwaway containers. -> True if it printed the expected flag."""
    import docker

    from CTFd.containers.models.config import ContainerConfig

    if _folder_bytes(c["_dir"]) > SOLVE_MAX_COPY:
        raise deploy.DeployError(
            f"folder is over {SOLVE_MAX_COPY // 1024**2} MB: too big to copy into the solver"
        )
    from CTFd.containers.services.docker_service import make_client

    client = make_client(ContainerConfig.get("docker_socket"), timeout=60)
    made, net, tag = [], None, f"deectf-solvecheck-{secrets.token_hex(4)}"
    limits = {
        "mem_limit": "256m",
        "nano_cpus": 500_000_000,
        "pids_limit": 100,
        "labels": LABELS,
    }
    try:
        try:
            client.images.get(SOLVER_IMAGE)
        except docker.errors.ImageNotFound:
            out(f"  build  {SOLVER_IMAGE} (once)")
            client.images.build(
                fileobj=io.BytesIO(SOLVER_DOCKERFILE),
                tag=SOLVER_IMAGE,
                rm=True,
                forcerm=True,
                labels=BUILD_LABELS,
            )
        d = c["_dir"]
        if c["type"] == "container":
            _build(c, out)
            ex = c["extra"]
            want = [
                f"{str(ex['flag_pattern']).split('{')[0] or 'flag'}{{deploy_check_{secrets.token_hex(6)}}}"
            ]
            port = str(ex["internal_ports"]).split(",")[0].strip()
            net = client.networks.create(
                tag, driver="bridge", internal=True, labels=LABELS
            )
            out(
                f"  start  instance on internal network {tag} (no internet), test flag {want[0]}"
            )
            made.append(
                client.containers.run(
                    ex["image"],
                    detach=True,
                    name=f"{tag}-app",
                    network=net.name,
                    environment={"FLAG": want[0]},
                    **limits,
                )
            )
            conn = str(ex["connection_type"]).lower()
            args = (
                [f"http{'s' if conn == 'https' else ''}://{tag}-app:{port}"]
                if conn in ("http", "https", "web")
                else [f"{tag}-app", port]
            )
            cmd = ["python", "-c", WAIT_THEN_SOLVE, f"{tag}-app", port, *args]
            files = [
                (os.path.join(d, x), f"chal/{x}")
                for x in ("solution", "dist")
                if os.path.isdir(os.path.join(d, x))
            ]
            net_kw = {"network": net.name}
        else:
            want = [
                f if isinstance(f, str) else (f or {}).get("content", "")
                for f in c.get("flags") or []
            ]
            want = [w for w in want if w]
            cmd, files, net_kw = (
                ["python", "solution/solve.py"],
                [(d, "chal")],
                {"network_mode": "none"},
            )
        s = client.containers.create(
            SOLVER_IMAGE,
            command=cmd,
            name=f"{tag}-solver",
            working_dir="/chal",
            **dict(limits, mem_limit="512m", nano_cpus=1_000_000_000),
            **net_kw,
        )
        made.append(s)
        s.put_archive("/", _tar(files))
        timeout = limit("solve_timeout")
        out(f"  run    solution/solve.py (max {timeout}s)")
        s.start()
        try:
            s.wait(timeout=timeout)
        except Exception:  # noqa: BLE001  requests timeout
            out(f"  solve.py ran over {timeout}s: stopped")
        stdout = s.logs(stdout=True, stderr=False).decode("utf-8", "replace")
        both = s.logs(stdout=True, stderr=True).decode("utf-8", "replace")
        for line in both.splitlines()[-30:]:
            out("  | " + line)
        return any(w in stdout for w in want)
    finally:
        for x in made:
            try:
                x.remove(force=True)
            except Exception:  # noqa: BLE001
                log.exception("solve check: could not remove container %s", x.name)
        if net is not None:
            try:
                net.remove()
            except Exception:  # noqa: BLE001
                log.exception("solve check: could not remove network %s", tag)
        client.close()


def _solve_job(app, job, d):
    status = {"state": "running", "ok": 0, "failed": 0}
    out = _job_log(job, status)
    with app.app_context():
        try:
            c = deploy.load(d)
            out(f"▶ Test {c.get('name')} with solve.py  [{c.get('type')}]")
            with _solve_slot(out):
                ok = _solvecheck(c, out)
        except Exception as e:  # noqa: BLE001
            log.exception("solve check job %s failed", job)
            out(f"  ✗ {e}")
            ok = False
        status["ok" if ok else "failed"] += 1
        status["state"] = "done"
        out(
            "PASS: solve.py printed the flag"
            if ok
            else "FAIL: the flag was not in solve.py's output"
        )


# ---------------------------------------------------------------- routes
def _metas():
    """Every pending submission's meta.json, with its id."""
    out = []
    for sid in os.listdir(_subs()) if os.path.isdir(_subs()) else []:
        try:
            with open(os.path.join(_subs(), sid, "meta.json")) as f:
                out.append(dict(json.load(f), id=sid))
        except (OSError, ValueError):
            continue
    return out


def _pending_count():
    """Nav badge: count the submission dirs, no file reads."""
    return (
        sum(1 for x in os.listdir(_subs()) if ID_RE.match(x))
        if os.path.isdir(_subs())
        else 0
    )


def _links():
    """author_links config: {token: {"label", "created"}}."""
    try:
        return json.loads(get_config("author_links") or "{}")
    except ValueError:
        return {}


def _link_id(token):
    return hashlib.sha256(token.encode()).hexdigest()[
        :12
    ]  # stored with submissions instead of the token


@bulk.route("/admin/challenges/bulk")
@admins_only
def page():
    if get_config("author_link_token"):  # old single link: no longer accepted, drop it
        set_config("author_link_token", "")
    subs = _metas()
    links = [
        dict(
            v,
            id=_link_id(t),
            url=url_for("bulk_upload.submit", token=t, _external=True),
            pending=sum(1 for x in subs if x.get("link_id") == _link_id(t)),
        )
        for t, v in sorted(_links().items(), key=lambda kv: kv[1].get("created", 0))
    ]
    return render_template(
        "admin/challenges/bulk.html",
        tracks=_tracks()[1],
        links=links,
        notify=get_config("author_notify_email") or "",
        can_mail=can_send_mail(),
        opts=_form_opts(),
        subs=sorted(subs, key=lambda x: x.get("time", 0), reverse=True),
        limits=[
            (k, limit(k) // UNITS[u], d // UNITS[u], u, hi, label)
            for k, (d, u, hi, label) in LIMITS.items()
        ],
        limit_hints=_limit_hints(),
    )


@bulk.route("/admin/challenges/bulk/author-link", methods=["POST"])
@admins_only
def author_link():
    links, action = _links(), request.form.get("action")
    if action == "add" and request.form.get("label", "").strip():
        links[secrets.token_urlsafe(24)] = {
            "label": request.form["label"].strip()[:100],
            "created": int(time.time()),
        }
    elif action == "revoke":  # its submissions stay
        links = {
            t: v for t, v in links.items() if _link_id(t) != request.form.get("id")
        }
    elif action == "email":
        set_config("author_notify_email", request.form.get("email", "").strip()[:200])
    set_config("author_links", json.dumps(links))
    return redirect(url_for("bulk_upload.page") + "#authors")


@bulk.route("/admin/challenges/bulk/form-options", methods=["POST"])
@admins_only
def form_options():
    """Choices of the challenge form. Empty = defaults. CSRF: CTFd checks the form nonce on every POST."""
    cats, diffs = (
        ymlform.lines(request.form.get(k, ""))[:50]
        for k in ("categories", "difficulties")
    )
    lo, hi = (ymlform.to_int(request.form.get(k)) for k in ("points_min", "points_max"))
    if (
        lo is None
        or hi is None
        or not 0 <= lo <= hi
        or any(len(x) > 50 for x in cats + diffs)
    ):
        abort(
            400,
            description="Points: two whole numbers, 0 <= min <= max; options at most 50 characters each",
        )
    set_config("bulk_categories", "\n".join(cats))
    set_config("bulk_difficulties", "\n".join(diffs))
    set_config("bulk_points_min", str(lo))
    set_config("bulk_points_max", str(hi))
    return redirect(url_for("bulk_upload.page") + "#form-options")


@bulk.route("/admin/challenges/bulk/limits", methods=["POST"])
@admins_only
def limits():
    """Limits card: whole numbers in the shown unit, 1..max; empty = default. All checked before any is saved."""
    vals = {}
    for k, (_, unit, hi, label) in LIMITS.items():
        raw = request.form.get(k, "").strip()
        v = int(raw) if re.fullmatch(r"\d{1,9}", raw) else None
        if raw and (v is None or not 1 <= v <= hi):
            abort(
                400,
                description=f"{label}: a whole number from 1 to {hi}{' ' + unit if unit else ''}",
            )
        vals[k] = str(v * UNITS[unit]) if raw else ""
    for k, v in vals.items():
        set_config(f"bulk_limit_{k}", v)
    return redirect(url_for("bulk_upload.page") + "#limits")


@bulk.route("/admin/challenges/bulk/submissions/<sid>/delete", methods=["POST"])
@admins_only
def delete_submission(sid):
    if ID_RE.match(sid):
        shutil.rmtree(os.path.join(_subs(), sid), ignore_errors=True)
    return redirect(url_for("bulk_upload.page") + "#authors")


@bulk.route("/admin/challenges/bulk/api/<upload_id>/rows")
@admins_only
def scan_rows(upload_id):
    return jsonify({"upload_id": upload_id, "rows": _scan(_upload_dir(upload_id))})


# ---------------------------------------------------------------- author submission page (secret link)
def _token_ok(token):
    """The author link for `token` ({"label", "created", "id"}), or None."""
    for t, v in _links().items():
        if _hmac.compare_digest(t.encode(), (token or "").encode()):
            return dict(v, id=_link_id(t))
    return None


def _folder_bytes(path):
    return sum(
        os.path.getsize(os.path.join(p, f))
        for p, _, fs in os.walk(path)
        for f in fs
        if not os.path.islink(os.path.join(p, f))
    )


def _author_gate(token):
    """Link check + limits, before any file of the request is read. -> (link, error response or None)"""
    link = _token_ok(token)
    if not link:
        abort(404)
    size = request.content_length
    if size is None or size > limit("max_author_request"):
        return link, (
            jsonify(
                {
                    "problems": [
                        f"Upload too big: at most {limit('max_author_request') // 1024**2} MB at once"
                    ]
                }
            ),
            413,
        )
    if _folder_bytes(_subs()) + size > limit("max_subs_bytes"):
        return link, (
            jsonify(
                {
                    "problems": [
                        "The organizers' submission storage is full: contact them"
                    ]
                }
            ),
            507,
        )
    return link, None


def _pending_problem(link, name):
    """A new name past the per-link cap is refused (re-submitting an existing name only replaces it)."""
    mine = [x for x in _metas() if x.get("link_id") == link["id"]]
    cap = limit("max_pending_per_link")
    if len(mine) >= cap and name.strip().lower() not in {
        x.get("name", "").lower() for x in mine
    }:
        return f"{cap} submissions are already waiting for review: ask the organizers to review them first"


def _save_meta(sid, c, contact, link, notes=""):
    """Register submission `sid`; an earlier one with the same challenge name from the same link is replaced."""
    name = str(c.get("name") or "").strip()
    for old in _metas():
        if (
            old["id"] != sid
            and old.get("link_id") == link["id"]
            and old.get("name", "").strip().lower() == name.lower()
        ):
            shutil.rmtree(os.path.join(_subs(), old["id"]), ignore_errors=True)
    with open(os.path.join(_subs(), sid, "meta.json"), "w") as fh:
        json.dump(
            {
                "name": name,
                "author": c.get("author") or "",
                "contact": contact,
                "type": c.get("type"),
                "track": c.get("track") or "All",
                "time": int(time.time()),
                "notes": notes,
                "link": link.get("label", ""),
                "link_id": link["id"],
            },
            fh,
        )


def _notify(link, names):
    """Optional email to the admin; a mail problem never fails the submission."""
    to = get_config("author_notify_email")
    if not (to and names):
        return
    try:
        if can_send_mail():
            sendmail(
                to,
                f'New challenge submission(s) via the author link "{link.get("label")}":\n\n'
                + "\n".join(f"- {n}" for n in names)
                + f"\n\nReview: {url_for('bulk_upload.page', _external=True)}#authors",
                subject="{ctf_name}: new challenge submission",
            )
    except Exception:  # noqa: BLE001
        log.exception("author submission email failed")


@bulk.route("/submit/<token>", methods=["GET"])
def submit(token):
    if not _token_ok(token):
        abort(404)
    return render_template(
        "admin/challenges/submit.html", tracks=_tracks()[1], opts=_form_opts()
    )


@bulk.route("/submit/<token>", methods=["POST"])
@ratelimit(method="POST", limit=20, interval=300)
def submit_post(token):
    link, err = _author_gate(token)
    if err:
        return err
    r = {k: str(v).strip() for k, v in request.form.items() if k != "nonce"}
    if not r.get("name"):
        return jsonify({"problems": ["empty: Challenge name"]}), 400
    full = _pending_problem(link, r["name"])
    if full:
        return jsonify({"problems": [full]}), 429
    sid = secrets.token_hex(16)
    root = os.path.join(_subs(), sid)
    folder = _slug(r["name"])
    d = os.path.join(root, folder)
    try:
        os.makedirs(os.path.join(d, "dist"))
        z = request.files.get("source")
        if z and z.filename:
            if not z.filename.lower().endswith(".zip"):
                raise ValueError("Source must be a .zip")
            tmp = os.path.join(root, "_zip")
            os.makedirs(tmp)
            _extract(z.stream, tmp, limit("max_author_unzipped"))
            top = [x for x in os.listdir(tmp) if not x.startswith(".")]
            src = (
                os.path.join(tmp, top[0])
                if len(top) == 1 and os.path.isdir(os.path.join(tmp, top[0]))
                else tmp
            )
            shutil.copytree(src, d, dirs_exist_ok=True, symlinks=True)
            shutil.rmtree(tmp)
        for f in request.files.getlist("files"):
            name = secure_filename(f.filename or "")
            if name:
                f.save(os.path.join(d, "dist", name))
        dist = os.path.join(d, "dist")
        r["folder"] = folder
        r["kind"] = (
            r.get("kind") if r.get("kind") in ("container", "standard") else "dynamic"
        )
        r["files"] = "\n".join(
            sorted(
                "dist/" + os.path.relpath(os.path.join(p, f), dist).replace(os.sep, "/")
                for p, _, fs in os.walk(dist)
                for f in fs
            )
        )
        c, probs, canaries, notes = ymlform.convert(r, check_folder=False)
        probs += _opt_problems(r)
        if c["type"] == "container" and not os.path.isfile(
            os.path.join(d, "Dockerfile")
        ):
            probs.append("Container challenge: upload a .zip that has the Dockerfile")
        if probs:
            raise ValueError(probs)
        with open(os.path.join(d, "challenge.yml"), "w") as fh:
            ymlform.dump(
                c, fh, "# Submitted by the author through the DeeCTF author link.\n"
            )
        _save_meta(sid, c, r.get("contact", ""), link, notes)
    except (ValueError, zipfile.BadZipFile) as e:
        shutil.rmtree(root, ignore_errors=True)
        probs = (
            e.args[0]
            if e.args and isinstance(e.args[0], list)
            else [f"Bad upload: {e}"]
        )
        return jsonify({"problems": probs}), 400
    except Exception:
        shutil.rmtree(root, ignore_errors=True)
        raise
    _notify(link, [c["name"]])
    return jsonify({"ok": True})


@bulk.route("/admin/challenges/bulk/api/upload", methods=["POST"])
@admins_only
def upload_zip():
    _clean_old()
    upload_id = secrets.token_hex(16)
    dest = os.path.join(WORK, upload_id)
    os.makedirs(dest)
    try:
        _unpack(request.files.getlist("file"), dest)
    except ValueError as e:
        shutil.rmtree(dest, ignore_errors=True)
        return jsonify({"error": str(e)}), 400
    rows = _scan(dest)
    if not rows:
        shutil.rmtree(dest, ignore_errors=True)
        return jsonify(
            {
                "error": "No challenge folders found (need challenge.yml, or a Dockerfile / dist/ folder)"
            }
        ), 400
    return jsonify({"upload_id": upload_id, "rows": rows})


@bulk.route("/admin/challenges/bulk/api/new", methods=["POST"])
@admins_only
def new_without_zip():
    """One challenge from the form alone: an empty folder (+ optional player files in dist/)."""
    _clean_old()
    upload_id = secrets.token_hex(16)
    dist = os.path.join(WORK, upload_id, "challenge", "dist")
    os.makedirs(dist)
    for f in request.files.getlist("files"):
        name = secure_filename(f.filename or "")
        if name:
            f.save(os.path.join(dist, name))
    return jsonify(
        {"upload_id": upload_id, "rows": _scan(os.path.join(WORK, upload_id))}
    )


@bulk.route("/admin/challenges/bulk/api/<upload_id>/form", methods=["POST"])
@admins_only
def fill_form(upload_id):
    root = _upload_dir(upload_id)
    data = request.get_json(silent=True) or {}
    d = _inside(root, data.get("dir", ""))
    if not os.path.isdir(d):
        abort(400)
    r = {
        k: str(v).strip()
        for k, v in (data.get("fields") or {}).items()
        if v is not None
    }
    r["folder"] = _slug(os.path.basename(d))
    r["kind"] = (
        r.get("kind") if r.get("kind") in ("container", "standard") else "dynamic"
    )
    r["files"] = "\n".join(data.get("files") or [])
    c, probs, _, _ = ymlform.convert(r, check_folder=False)
    probs += _opt_problems(r)
    if c["type"] == "container" and not os.path.isfile(os.path.join(d, "Dockerfile")):
        probs.append("Container challenge, but the folder has no Dockerfile")
    if probs:
        return jsonify({"problems": probs}), 400
    with open(os.path.join(d, "challenge.yml"), "w") as fh:
        ymlform.dump(
            c,
            fh,
            "# Generated by DeeCTF Bulk Upload. Keep it with the challenge for re-imports.\n",
        )
    return jsonify({"rows": _scan(root)})


@bulk.route("/admin/challenges/bulk/api/<upload_id>/yml")
@admins_only
def get_yml(upload_id):
    root = _upload_dir(upload_id)
    p = _inside(root, os.path.join(request.args.get("dir", ""), "challenge.yml"))
    if not os.path.isfile(p):
        abort(404)
    return open(p).read(), 200, {"Content-Type": "text/plain; charset=utf-8"}


@bulk.route("/admin/challenges/bulk/api/<upload_id>/files")
@admins_only
def list_files(upload_id):
    """Every file of one challenge folder with its size, Dockerfile first: see what you import."""
    d = _inside(_upload_dir(upload_id), request.args.get("dir", ""))
    if not os.path.isdir(d):
        abort(404)
    files = [
        {
            "path": os.path.relpath(os.path.join(p, f), d).replace(os.sep, "/"),
            "size": os.lstat(os.path.join(p, f)).st_size,
        }
        for p, _, fs in os.walk(d)
        for f in fs
    ]
    return jsonify(
        {"files": sorted(files, key=lambda x: (x["path"] != "Dockerfile", x["path"]))}
    )


@bulk.route("/admin/challenges/bulk/api/<upload_id>/file")
@admins_only
def view_file(upload_id):
    root = _upload_dir(upload_id)
    p = _inside(
        root, os.path.join(request.args.get("dir", ""), request.args.get("path", ""))
    )
    if not os.path.isfile(p):
        abort(404)
    size = os.path.getsize(p)
    with open(p, "rb") as fh:
        raw = fh.read(VIEW_MAX + 1)
    text = None  # None -> the page says "binary file, N bytes"
    if len(raw) <= VIEW_MAX:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            pass
    return jsonify({"text": text, "size": size})


@bulk.route("/admin/challenges/bulk/api/<upload_id>/import", methods=["POST"])
@admins_only
def start_import(upload_id):
    root = _upload_dir(upload_id)
    data = request.get_json(silent=True) or {}
    rows = {r["dir"]: r for r in _scan(root)}
    dirs = [d for d in data.get("dirs") or [] if rows.get(d, {}).get("status") == "ok"]
    if not dirs or len(dirs) != len(data.get("dirs") or []):
        return jsonify({"error": "Select only challenges marked Ready"}), 400
    state = "visible" if data.get("state") == "visible" else "hidden"
    job = secrets.token_hex(8)
    cache.set(
        _job_key(job),
        {"state": "running", "ok": 0, "failed": 0, "log": ["Starting…"]},
        timeout=KEEP_SECONDS,
    )
    threading.Thread(
        target=_run,
        daemon=True,
        args=(current_app._get_current_object(), job, root, dirs, state, session["id"]),
    ).start()
    return jsonify({"job": job})


@bulk.route("/admin/challenges/bulk/api/<upload_id>/solvecheck", methods=["POST"])
@admins_only
def start_solvecheck(upload_id):
    root = _upload_dir(upload_id)
    rel = (request.get_json(silent=True) or {}).get("dir", "")
    row = {r["dir"]: r for r in _scan(root)}.get(rel) or {}
    if row.get("status") != "ok" or not row.get("has_solver"):
        return jsonify(
            {"error": "Only a Ready challenge with solution/solve.py can be tested"}
        ), 400
    job = secrets.token_hex(8)
    cache.set(
        _job_key(job),
        {"state": "running", "ok": 0, "failed": 0, "log": ["Starting…"]},
        timeout=KEEP_SECONDS,
    )
    threading.Thread(
        target=_solve_job,
        daemon=True,
        args=(current_app._get_current_object(), job, _inside(root, rel)),
    ).start()
    return jsonify({"job": job})


@bulk.route("/admin/challenges/bulk/api/job/<job>")
@admins_only
def job_status(job):
    j = cache.get(_job_key(job))
    if j is None:
        abort(404)
    return jsonify(j)


def load(app):
    app.register_blueprint(bulk)
    app.jinja_env.globals["bulk_pending_count"] = _pending_count


@bulk.route("/submit/<token>/bulk", methods=["POST"])
@ratelimit(method="POST", limit=20, interval=300)
def submit_bulk(token):
    """Many challenges at once: a zip of folders that each have a challenge.yml -> one submission per folder."""
    link, err = _author_gate(token)
    if err:
        return err
    os.makedirs(WORK, exist_ok=True)
    os.makedirs(_subs(), exist_ok=True)
    tmp = tempfile.mkdtemp(dir=WORK)
    try:
        try:
            _unpack(request.files.getlist("zip"), tmp, limit("max_author_unzipped"))
        except ValueError as e:
            return jsonify({"problems": [str(e)]}), 400
        results = []
        for row in _scan(tmp):
            if row["status"] == "needs_form":
                results.append(
                    {
                        "folder": row["dir"],
                        "ok": False,
                        "problems": [
                            "no challenge.yml: submit this one with the form instead"
                        ],
                    }
                )
            elif row["status"] == "error":
                results.append(
                    {
                        "folder": row["dir"],
                        "ok": False,
                        "problems": [
                            p.replace(tmp + os.sep, "") for p in row["problems"]
                        ],
                    }
                )
            elif _pending_problem(link, row["name"]):
                results.append(
                    {
                        "folder": row["dir"],
                        "ok": False,
                        "problems": [_pending_problem(link, row["name"])],
                    }
                )
            else:
                sid = secrets.token_hex(16)
                src = os.path.join(tmp, row["dir"])
                shutil.copytree(
                    src,
                    os.path.join(_subs(), sid, os.path.basename(os.path.abspath(src))),
                    symlinks=True,
                )
                _save_meta(
                    sid,
                    deploy.load(src),
                    str(request.form.get("contact") or "").strip()[:200],
                    link,
                )
                results.append({"folder": row["dir"], "ok": True, "name": row["name"]})
        if not results:
            return jsonify({"problems": ["No challenge folders found in the zip"]}), 400
        _notify(link, [r["name"] for r in results if r["ok"]])
        return jsonify({"results": results})
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- sample challenges + format file (public, no secrets)
SAMPLES = os.path.join(os.path.dirname(__file__), "samples")


def _zip_dir(src, top, extra=None):
    """Folder -> in-memory zip under `top/` (skips __pycache__); extra = {arcname: path} added as is."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, dirnames, filenames in os.walk(src):
            dirnames[:] = [d for d in dirnames if d not in ("__pycache__", "_template")]
            for f in filenames:
                full = os.path.join(dirpath, f)
                z.write(full, os.path.join(top, os.path.relpath(full, src)))
        for arc, path in (extra or {}).items():
            z.write(path, arc)
    buf.seek(0)
    return buf


@bulk.route("/deectf/samples/sample-challenges.zip")
def sample_zip():
    """Sample zip: two complete, working challenges (container + file-only) and the format file."""
    return send_file(
        _zip_dir(SAMPLES, "deectf-samples"),
        mimetype="application/zip",
        as_attachment=True,
        download_name="deectf-sample-challenges.zip",
    )


@bulk.route("/deectf/samples/challenge-template.zip")
def template_zip():
    """Zip format: an empty challenge folder to fill in (layout + challenge.yml with every field explained)."""
    buf = _zip_dir(
        os.path.join(SAMPLES, "_template"),
        "",
        {"my-challenge/challenge.yml": os.path.join(SAMPLES, "challenge-format.yml")},
    )
    return send_file(
        buf,
        mimetype="application/zip",
        as_attachment=True,
        download_name="deectf-challenge-template.zip",
    )


@bulk.route("/deectf/samples/sample-challenge.yml")
def sample_yml():
    """Sample yml: a complete, filled-in challenge.yml (the file-only sample)."""
    return send_file(
        os.path.join(SAMPLES, "crypto-message-in-a-bottle", "challenge.yml"),
        mimetype="text/plain",
        as_attachment=True,
        download_name="sample-challenge.yml",
    )


@bulk.route("/deectf/samples/challenge-format.yml")
def sample_format():
    return send_file(
        os.path.join(SAMPLES, "challenge-format.yml"),
        mimetype="text/plain",
        as_attachment=True,
        download_name="challenge-format.yml",
    )

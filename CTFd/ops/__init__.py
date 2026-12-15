"""
ops: peak-load guards and the admin Live ops dashboard (Admin -> DeeCTF -> Live ops).

- Request metrics: one Redis pipeline per non-static request (after_request) writes a per-minute
  latency histogram per endpoint and 4xx/5xx counters; the last 5xx are kept in a short list.
- /admin/ops renders the page; /admin/ops/data is the JSON it polls every 10 s.
- limits.py guards container starts (see CTFd/containers/routes/user.py).

Config key: ops_max_concurrent_starts (8; 0 = no cap).
"""

import json
import os
import shutil
import time
from bisect import bisect_left
from collections import Counter
from datetime import datetime, timedelta

from flask import Blueprint, current_app, g, jsonify, render_template, request
from sqlalchemy import func

from CTFd.models import Submissions, Tracking, db
from CTFd.ops.limits import max_starts, redis
from CTFd.utils import set_config
from CTFd.utils.decorators import admins_only

bp = Blueprint("ops", __name__, template_folder="templates")

K = "deectf_ops:"
BUCKETS = (
    5,
    10,
    25,
    50,
    100,
    250,
    500,
    1000,
    2500,
    5000,
    10000,
    30000,
)  # ms upper bounds
SKIP = {"views.themes", "views.themes_beta", "views.files", "static"}


# ---------------------------------------------------------------- request metrics
def _start():
    g.ops_t0 = time.perf_counter()


def _record(resp):
    t0 = g.pop("ops_t0", None)
    ep = request.endpoint
    if (
        t0 is None
        or ep in SKIP
        or (ep or "").endswith(".static")
        or (ep or "").endswith("assets")
    ):
        return resp
    try:
        r = redis()
        if r is None:
            return resp
        ms = (time.perf_counter() - t0) * 1000
        minute, status = int(time.time() // 60), resp.status_code
        p = r.pipeline(transaction=False)
        lat = f"{K}lat:{minute}"
        p.hincrby(
            lat,
            f"{ep or 'unmatched'}|{BUCKETS[min(bisect_left(BUCKETS, ms), len(BUCKETS) - 1)]}",
            1,
        )
        p.expire(lat, 900)
        st = f"{K}st:{minute}"
        p.hincrby(st, "all", 1)
        if status >= 400:
            p.hincrby(st, "5xx" if status >= 500 else "4xx", 1)
        if status >= 500:
            p.lpush(
                K + "err",
                json.dumps(
                    [int(time.time()), request.method, request.path[:200], status]
                ),
            )
            p.ltrim(K + "err", 0, 49)
        p.expire(st, 3600)
        p.execute()
    except Exception:  # noqa: BLE001, S110
        pass
    return resp


# ---------------------------------------------------------------- dashboard data
def _p95(hist):
    total, seen = sum(hist.values()), 0
    for b in sorted(hist):
        seen += hist[b]
        if seen >= 0.95 * total:
            return b
    return 0


def _host():
    load = open("/proc/loadavg").read().split()[:3]
    mem = {}
    for line in open("/proc/meminfo"):
        k, v = line.split(":", 1)
        mem[k] = int(v.split()[0]) * 1024
    disks = {}
    for label, path in (
        ("uploads", current_app.config.get("UPLOAD_FOLDER") or "/"),
        ("/", "/"),
    ):
        d = shutil.disk_usage(path)
        disks[label] = {
            "path": path,
            "free": d.free,
            "total": d.total,
            "free_pct": round(100 * d.free / d.total, 1),
        }
    total, avail = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
    return {
        "view": "ctfd container view",
        "cpus": os.cpu_count(),
        "loadavg": [float(x) for x in load],
        "mem_total": total,
        "mem_available": avail,
        "mem_used_pct": round(100 * (total - avail) / total, 1) if total else None,
        "disks": disks,
    }


def _instances():
    from CTFd.containers.models import ContainerInstance
    from CTFd.models import Challenges

    ci = ContainerInstance
    rows = (
        db.session.query(ci.challenge_id, Challenges.name, ci.status, func.count())
        .join(Challenges, Challenges.id == ci.challenge_id)
        .filter(ci.status.in_(["pending", "provisioning", "running"]))
        .group_by(ci.challenge_id, Challenges.name, ci.status)
        .all()
    )
    per = {}
    for cid, name, status, n in rows:
        per.setdefault(
            cid, {"challenge_id": cid, "name": name, "running": 0, "starting": 0}
        )
        per[cid]["running" if status == "running" else "starting"] += n
    since = datetime.utcnow() - timedelta(minutes=30)
    failed = ci.query.filter(ci.status == "error", ci.created_at >= since).count()
    failed10 = ci.query.filter(
        ci.status == "error", ci.created_at >= datetime.utcnow() - timedelta(minutes=10)
    ).count()
    return {
        "running": sum(p["running"] for p in per.values()),
        "starting": sum(p["starting"] for p in per.values()),
        "per_challenge": sorted(per.values(), key=lambda p: -p["running"]),
        "failed_30m": failed,
        "failed_10m": failed10,
        "max_concurrent_starts": max_starts(),
    }


def _docker():
    from CTFd.containers import get_services

    d = get_services().get("docker")
    if not d or not d.client:
        return {"ok": False, "error": "docker not connected"}
    try:
        i = d.client.info()  # GET /info is on the docker-guard allowlist (read-only)
        return {
            "ok": True,
            "containers": i.get("Containers"),
            "running": i.get("ContainersRunning"),
            "images": i.get("Images"),
        }
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)[:200]}


def _ping():
    out = {}
    t = time.perf_counter()
    try:
        db.session.execute(db.text("SELECT 1"))
        out["db_ms"] = round((time.perf_counter() - t) * 1000, 2)
    except Exception as e:  # noqa: BLE001
        out["db_error"] = str(e)[:200]
    r = redis()
    t = time.perf_counter()
    try:
        r.ping()
        out["redis_ms"] = round((time.perf_counter() - t) * 1000, 2)
    except Exception as e:  # noqa: BLE001
        out["redis_error"] = "no redis cache" if r is None else str(e)[:200]
    return out


def _activity(now_min):
    since = datetime.utcnow() - timedelta(minutes=30)
    online = (
        db.session.query(func.count(func.distinct(Tracking.user_id)))
        .filter(Tracking.date >= datetime.utcnow() - timedelta(minutes=5))
        .scalar()
    )
    per = Counter()
    for typ, date in db.session.query(Submissions.type, Submissions.date).filter(
        Submissions.date >= since
    ):
        per[(typ, int((date - datetime(1970, 1, 1)).total_seconds() // 60))] += 1
    mins = range(now_min - 29, now_min + 1)
    return {
        "online_5m": online,
        "solves_per_min": [per[("correct", m)] for m in mins],
        "fails_per_min": [per[("incorrect", m)] for m in mins],
    }


def _errors(now_min):
    r = redis()
    if r is None:
        return {"available": False}
    p = r.pipeline(transaction=False)
    for m in range(now_min - 29, now_min + 1):
        p.hgetall(f"{K}st:{m}")
    for m in range(now_min - 9, now_min + 1):
        p.hgetall(f"{K}lat:{m}")
    p.lrange(K + "err", 0, 19)
    res = p.execute()
    st = [{k.decode(): int(v) for k, v in h.items()} for h in res[:30]]
    hists = {}
    for h in res[30:40]:
        for k, v in h.items():
            ep, b = k.decode().rsplit("|", 1)
            hists.setdefault(ep, Counter())[int(b)] += int(v)
    slow = sorted(
        (
            {"endpoint": ep, "p95_ms": _p95(h), "count": sum(h.values())}
            for ep, h in hists.items()
        ),
        key=lambda x: -x["p95_ms"],
    )[:10]
    last5 = st[-5:]
    return {
        "available": True,
        "req_per_min": [s.get("all", 0) for s in st],
        "e4xx_per_min": [s.get("4xx", 0) for s in st],
        "e5xx_per_min": [s.get("5xx", 0) for s in st],
        "busy_per_min": [s.get("busy", 0) for s in st],
        "e5xx_5m": sum(s.get("5xx", 0) for s in last5),
        "req_5m": sum(s.get("all", 0) for s in last5),
        "recent_5xx": [
            dict(zip(("ts", "method", "path", "status"), json.loads(x)))
            for x in res[40]
        ],
        "slow_endpoints": slow,
    }


def _warnings(d):
    w = []
    for label, disk in d["host"]["disks"].items():
        if disk["free_pct"] < 10:
            w.append(
                (
                    "danger",
                    f"Disk {label} ({disk['path']}) only {disk['free_pct']}% free",
                )
            )
    if (d["host"]["mem_used_pct"] or 0) > 90:
        w.append(("danger", f"RAM {d['host']['mem_used_pct']}% used"))
    e = d["errors"]
    if (
        e.get("available")
        and e["e5xx_5m"] >= 10
        and e["e5xx_5m"] >= 0.05 * max(e["req_5m"], 1)
    ):
        w.append(("danger", f"{e['e5xx_5m']} server errors (5xx) in the last 5 min"))
    elif e.get("available") and e["e5xx_5m"] >= 3:
        w.append(("warning", f"{e['e5xx_5m']} server errors (5xx) in the last 5 min"))
    inst = d["instances"]
    if inst.get("failed_10m", 0) >= 3:
        w.append(
            (
                "danger",
                f"{inst['failed_10m']} instance starts failed in the last 10 min",
            )
        )
    elif inst.get("failed_10m", 0):
        w.append(
            (
                "warning",
                f"{inst['failed_10m']} instance start(s) failed in the last 10 min",
            )
        )
    if e.get("available") and sum(e["busy_per_min"][-5:]):
        w.append(
            (
                "warning",
                f"{sum(e['busy_per_min'][-5:])} instance starts refused as busy in the last 5 min",
            )
        )
    return [{"level": lv, "text": t} for lv, t in w]


def collect():
    now_min = int(time.time() // 60)
    d = {"generated_at": int(time.time())}
    for key, fn in (
        ("activity", lambda: _activity(now_min)),
        ("instances", _instances),
        ("host", _host),
        ("docker", _docker),
        ("errors", lambda: _errors(now_min)),
        ("infra", _ping),
    ):
        try:
            d[key] = fn()
        except Exception as e:  # noqa: BLE001 - one broken panel must not blank the page
            db.session.rollback()
            d[key] = {"error": str(e)[:200]}
    d.setdefault("host", {}).setdefault("disks", {})
    d["warnings"] = _warnings(
        {
            **d,
            "host": {"disks": {}, "mem_used_pct": None, **d["host"]},
            "errors": d.get("errors", {}),
            "instances": d.get("instances", {}),
        }
    )
    return d


@bp.route("/admin/ops", methods=["GET", "POST"])
@admins_only
def live():
    msg = None
    if request.method == "POST":
        try:
            set_config(
                "ops_max_concurrent_starts",
                max(0, int(request.form.get("max_starts", 8))),
            )
            msg = "Saved."
        except ValueError:
            msg = "Not a number."
    return render_template("ops/live.html", max_starts=max_starts(), msg=msg)


@bp.route("/admin/ops/data")
@admins_only
def data():
    return jsonify(collect())


def load(app):
    app.register_blueprint(bp)
    app.before_request(_start)
    app.after_request(_record)
    app.jinja_env.globals["deectf_admin_links"].append(("ops.live", "Live ops"))

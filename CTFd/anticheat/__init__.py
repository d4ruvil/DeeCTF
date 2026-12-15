"""
anticheat: incidents dashboard at Admin -> DeeCTF -> Anti-cheat. Read-only detection, NO auto-ban.

Detection runs on demand (page open or "Scan"), result cached ANTICHEAT_TTL seconds. Each
incident has a stable key (detector + ids); table anticheat_cases keeps the admin's status/note
per key, so a re-scan keeps them. Same signals as scripts/cheat_report.py, aggregated in SQL.

Config keys (anticheat_<name>): fast_seconds 60, ip_min 2, ignore_ips "", hint_min 5, hint_minutes 10,
wrong_min_len 6, wrong_min_accs 2, wrong_max_accs 5.
"""

import csv
import hashlib
import io
import ipaddress
import statistics
from collections import defaultdict
from datetime import datetime

from flask import Blueprint, Response, redirect, render_template, request, url_for
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError

from CTFd.cache import cache
from CTFd.containers.models import (
    ContainerAuditLog,
    ContainerFlag,
    ContainerFlagAttempt,
    ContainerInstance,
)
from CTFd.models import Challenges, Submissions, Teams, Tracking, Unlocks, Users, db
from CTFd.utils import get_config, set_config
from CTFd.utils.decorators import admins_only

bp = Blueprint("anticheat", __name__, template_folder="templates")

ANTICHEAT_TTL = 60
CACHE_KEY = "anticheat_incidents"
NAT_ACCS = 5  # an IP shared by more accounts than this is probably a NAT: severity low
# int settings: key -> (default, minimum). wrong_*: shorter answers are typos/"test", more accounts a common mistake.
INTS = {
    "fast_seconds": (60, 1),
    "ip_min": (2, 2),
    "hint_min": (5, 2),
    "hint_minutes": (10, 1),
    "wrong_min_len": (6, 1),
    "wrong_min_accs": (2, 2),
    "wrong_max_accs": (5, 2),
}
SEVERITIES = {"high": 3, "med": 2, "low": 1}
TYPES = {
    "flag_share": "Shared instance flag",
    "honeypot": "Honeypot flag",
    "shared_ip": "Shared IP",
    "fast_solve": "Too-fast solve",
    "same_wrong": "Same wrong flag",
    "hint_farm": "Hint farming",
    "no_instance": "Solve without instance",
}


class Case(db.Model):
    __tablename__ = "anticheat_cases"
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(255), unique=True, nullable=False)
    status = db.Column(db.String(16), default="pending", nullable=False)
    note = db.Column(db.Text, default="")
    updated_at = db.Column(
        db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow
    )


def settings():
    out = {
        k: max(lo, int(get_config("anticheat_" + k) or d))
        for k, (d, lo) in INTS.items()
    }
    out["ignore_ips"] = str(get_config("anticheat_ignore_ips") or "")
    return out


def teams_mode():
    return get_config("user_mode") == "teams"


def _acc(model):
    """Account column of a table with user_id/team_id: the team in teams mode, else the user."""
    return model.team_id if teams_mode() else model.user_id


def _user_acc():
    return Users.team_id if teams_mode() else Users.id


def _names():
    M = Teams if teams_mode() else Users
    return dict(db.session.query(M.id, M.name))


def _h(s):
    return hashlib.sha1(s.encode()).hexdigest()[:12]  # noqa: S324


def _ignored(ignore_text):
    nets = []
    for tok in ignore_text.replace(",", " ").split():
        try:
            nets.append(ipaddress.ip_network(tok, strict=False))
        except ValueError:
            pass
    return lambda ip: any(_in(ip, n) for n in nets)


def _in(ip, net):
    try:
        return ipaddress.ip_address(ip) in net
    except ValueError:
        return False


def _subs(kind=None):
    """Non-admin submissions, as a query of (acc, ...)."""
    q = db.session.query(_acc(Submissions).label("acc")).join(
        Users, Users.id == Submissions.user_id
    )
    q = q.filter(Users.type != "admin", _acc(Submissions).isnot(None))
    return q.filter(Submissions.type == kind) if kind else q


def scan(cfg=None):
    """-> list of incident dicts: key, type, severity, accounts [(id, name)], text, links, time."""
    cfg = cfg or settings()
    names = _names()
    chal = {
        c.id: (c.name, c.value or 0, c.type)
        for c in db.session.query(
            Challenges.id, Challenges.name, Challenges.value, Challenges.type
        )
    }
    out = []

    def add(key, type_, sev, accs, text, time, links=()):
        accs = sorted(set(accs))
        links = list(links) + [
            ("timeline " + names.get(a, str(a)), url_for("anticheat.account", acc=a))
            for a in accs
        ]
        if len(accs) == 2:
            links.append(
                ("compare", url_for("anticheat.compare", a=accs[0], b=accs[1]))
            )
        out.append(
            {
                "key": key,
                "type": type_,
                "severity": sev,
                "accounts": [(a, names.get(a, f"#{a}")) for a in accs],
                "text": text,
                "links": links,
                "time": time,
            }
        )

    def cname(cid):
        return chal.get(cid, (f"challenge {cid}",))[0]

    def clink(cid):
        return (
            "challenge " + cname(cid),
            url_for("admin.challenges_detail", challenge_id=cid),
        )

    # 1. another account's per-instance flag (containers records it in container_flag_attempts)
    A = ContainerFlagAttempt
    for cid, acc, owner, n, last, ip in (
        db.session.query(
            A.challenge_id,
            A.account_id,
            A.flag_owner_account_id,
            func.count(),
            func.max(A.timestamp),
            func.max(A.ip_address),
        )
        .filter(A.is_cheating.is_(True))
        .group_by(A.challenge_id, A.account_id, A.flag_owner_account_id)
    ):
        add(
            f"flag_share:{cid}:{acc}:{owner}",
            "flag_share",
            "high",
            [acc, owner],
            f"{names.get(acc, acc)} submitted the instance flag of {names.get(owner, owner)} on {cname(cid)} "
            f"({n}x, ip {ip})",
            last,
            [clink(cid)],
        )

    # 2. honeypot / canary flags
    traps = sorted(
        {
            t.strip().lower()
            for t in str(get_config("honeypot_flags") or "").splitlines()
            if t.strip()
        }
    )
    if traps:
        for acc, cid, n, last, ans in (
            _subs()
            .add_columns(
                Submissions.challenge_id,
                func.count(),
                func.max(Submissions.date),
                func.max(Submissions.provided),
            )
            .filter(func.lower(func.trim(Submissions.provided)).in_(traps))
            .group_by("acc", Submissions.challenge_id)
        ):
            add(
                f"honeypot:{acc}:{cid}",
                "honeypot",
                "high",
                [acc],
                f"{names.get(acc, acc)} submitted honeypot flag {ans!r} on {cname(cid)} ({n}x)",
                last,
                [clink(cid)],
            )

    # 3. shared IPs: (ip, acc) -> first/last seen, from tracking and submissions
    ignored = _ignored(cfg["ignore_ips"])
    seen = defaultdict(dict)
    tq = (
        db.session.query(
            Tracking.ip, _user_acc(), func.min(Tracking.date), func.max(Tracking.date)
        )
        .join(Users, Users.id == Tracking.user_id)
        .filter(Users.type != "admin", _user_acc().isnot(None))
        .group_by(Tracking.ip, _user_acc())
    )
    sq = (
        _subs()
        .add_columns(
            Submissions.ip, func.min(Submissions.date), func.max(Submissions.date)
        )
        .group_by(Submissions.ip, "acc")
    )
    for ip, acc, lo, hi in list(tq) + [(ip, acc, lo, hi) for acc, ip, lo, hi in sq]:
        if not ip:
            continue
        old = seen[ip].get(acc)
        seen[ip][acc] = (min(lo, old[0]), max(hi, old[1])) if old else (lo, hi)
    for ip, accs in seen.items():
        if len(accs) < cfg["ip_min"] or ignored(ip):
            continue
        ids = sorted(accs)
        windows = "; ".join(
            f"{names.get(a, a)} {accs[a][0]:%m-%d %H:%M}..{accs[a][1]:%m-%d %H:%M}"
            for a in ids
        )
        add(
            f"shared_ip:{ip}:{_h(','.join(map(str, ids)))}",
            "shared_ip",
            "low" if len(ids) > NAT_ACCS else "med",
            ids,
            f"IP {ip} used by {len(ids)} accounts: {windows}",
            max(w[1] for w in accs.values()),
            [("users on this IP", url_for("admin.users_listing", field="ip", q=ip))],
        )

    # instance starts per (acc, chal), from every place containers leaves a trace
    starts = {}
    for M, col in (
        (ContainerInstance, ContainerInstance.created_at),
        (ContainerFlag, ContainerFlag.created_at),
        (ContainerAuditLog, ContainerAuditLog.timestamp),
    ):
        q = db.session.query(M.account_id, M.challenge_id, func.min(col)).group_by(
            M.account_id, M.challenge_id
        )
        if M is ContainerAuditLog:
            q = q.filter(M.event_type.in_(("instance_created", "instance_started")))
        for acc, cid, t in q:
            if t:
                starts[(acc, cid)] = min(t, starts.get((acc, cid), t))

    # 4. too-fast solves and 7. container solves without an instance
    views = {
        (a, c): t
        for a, c, t in db.session.query(
            _user_acc(), Tracking.target, func.min(Tracking.date)
        )
        .join(Users, Users.id == Tracking.user_id)
        .filter(Tracking.type == "challenges.open")
        .group_by(_user_acc(), Tracking.target)
    }
    values = [v for _, v, _ in chal.values() if v > 0]
    median = statistics.median(values) if values else 1
    prev = {}
    for acc, cid, t in (
        _subs("correct")
        .add_columns(Submissions.challenge_id, Submissions.date)
        .order_by(Submissions.date)
    ):
        name, value, ctype = chal.get(cid, ("?", 0, ""))
        if ctype == "container" and (acc, cid) not in starts:
            add(
                f"no_instance:{acc}:{cid}",
                "no_instance",
                "med",
                [acc],
                f"{names.get(acc, acc)} solved container challenge {name} without ever starting its instance",
                t,
                [clink(cid)],
            )
        view = views.get((acc, cid))
        if view and view <= t:
            ref, what = view, "first view"
        else:
            cands = [
                (x, w)
                for x, w in (
                    (prev.get(acc), "previous solve"),
                    (starts.get((acc, cid)), "instance start"),
                )
                if x and x <= t
            ]
            ref, what = max(cands) if cands else (None, None)
        prev[acc] = t
        if ref is None or value < median:
            continue
        gap, limit = (t - ref).total_seconds(), cfg["fast_seconds"] * value / median
        if gap < limit:
            add(
                f"fast_solve:{acc}:{cid}",
                "fast_solve",
                "high" if gap < limit / 3 else "med",
                [acc],
                f"{names.get(acc, acc)} solved {name} ({value} pts) {int(gap)}s after {what} "
                f"(limit {int(limit)}s): possible AI/sharing",
                t,
                [clink(cid)],
            )

    # 5. same unusual wrong answer from several accounts
    groups = defaultdict(dict)
    for acc, cid, ans, t in (
        _subs("incorrect")
        .add_columns(
            Submissions.challenge_id,
            func.lower(func.trim(Submissions.provided)),
            func.min(Submissions.date),
        )
        .filter(func.length(func.trim(Submissions.provided)) >= cfg["wrong_min_len"])
        .group_by(
            "acc", Submissions.challenge_id, func.lower(func.trim(Submissions.provided))
        )
    ):
        if ans not in traps:
            groups[(cid, ans)][acc] = t
    for (cid, ans), accs in groups.items():
        if cfg["wrong_min_accs"] <= len(accs) <= cfg["wrong_max_accs"]:
            order = ", ".join(
                f"{names.get(a, a)} {t:%m-%d %H:%M:%S}"
                for a, t in sorted(accs.items(), key=lambda kv: kv[1])
            )
            add(
                f"same_wrong:{cid}:{_h(ans)}",
                "same_wrong",
                "high" if len(accs) == cfg["wrong_min_accs"] else "med",
                list(accs),
                f"Same wrong answer {ans!r} on {cname(cid)} from {len(accs)} accounts: {order}",
                max(accs.values()),
                [clink(cid)],
            )

    # 6. hint farming: hint_min unlocks within hint_minutes
    HINT_MIN, HINT_WINDOW = cfg["hint_min"], cfg["hint_minutes"] * 60
    by_acc = defaultdict(list)
    for acc, uid, t in (
        db.session.query(_acc(Unlocks), Unlocks.id, Unlocks.date)
        .filter(Unlocks.type == "hints", _acc(Unlocks).isnot(None))
        .order_by(Unlocks.date)
    ):
        by_acc[acc].append((t, uid))
    for acc, ul in by_acc.items():
        i = 0
        while i + HINT_MIN <= len(ul):
            j = i
            while (
                j + 1 < len(ul)
                and (ul[j + 1][0] - ul[i][0]).total_seconds() <= HINT_WINDOW
            ):
                j += 1
            if j - i + 1 >= HINT_MIN:
                add(
                    f"hint_farm:{acc}:{ul[i][1]}",
                    "hint_farm",
                    "low",
                    [acc],
                    f"{names.get(acc, acc)} unlocked {j - i + 1} hints in {int((ul[j][0] - ul[i][0]).total_seconds())}s",
                    ul[j][0],
                )
                i = j + 1
            else:
                i += 1

    _store(out)
    return out


def _store(incidents):
    """Upsert one case row per incident key (new keys only: status and note are never overwritten)."""
    keys = {i["key"] for i in incidents}
    have = {k for (k,) in db.session.query(Case.key)}
    for k in keys - have:
        db.session.add(Case(key=k, status="pending", note=""))
    try:
        db.session.commit()
    except IntegrityError:  # a concurrent scan inserted the same key
        db.session.rollback()


def incidents(force=False):
    data = None if force else cache.get(CACHE_KEY)
    if data is None:
        data = scan()
        cache.set(CACHE_KEY, data, timeout=ANTICHEAT_TTL)
    cases = {c.key: c for c in Case.query}
    for i in data:
        c = cases.get(i["key"])
        i["status"], i["note"] = (c.status, c.note or "") if c else ("pending", "")
    return data


def _filtered(data, args):
    rows = [
        i
        for i in data
        if all(
            not args.get(f) or i[f] == args.get(f)
            for f in ("status", "type", "severity")
        )
    ]
    sort = args.get("sort", "time")
    if sort == "severity":
        rows.sort(
            key=lambda i: (SEVERITIES[i["severity"]], i["time"] or datetime.min),
            reverse=True,
        )
    elif sort == "type":
        rows.sort(key=lambda i: (i["type"], i["time"] or datetime.min))
    else:
        rows.sort(key=lambda i: i["time"] or datetime.min, reverse=True)
    return rows


@bp.route("/admin/anticheat", methods=["GET", "POST"])
@admins_only
def index():
    if request.method == "POST":
        f = request.form
        if f.get("action") == "settings":
            for k in INTS:
                if f.get(k, "").isdigit():
                    set_config("anticheat_" + k, int(f[k]))
            set_config("anticheat_ignore_ips", f.get("ignore_ips", "").strip())
            cache.delete(CACHE_KEY)
        elif f.get("action") == "case" and f.get("key"):
            c = Case.query.filter_by(key=f["key"][:255]).first() or Case(
                key=f["key"][:255]
            )
            if f.get("status") in ("pending", "confirmed", "dismissed"):
                c.status = f["status"]
            c.note = f.get("note", c.note or "")[:5000]
            db.session.add(c)
            db.session.commit()
        return redirect(
            url_for(".index", **{k: v for k, v in request.args.items() if k != "scan"})
        )
    data = incidents(force=bool(request.args.get("scan")))
    counts = defaultdict(int)
    for i in data:
        counts[i["type"]] += 1
    return render_template(
        "anticheat/index.html",
        rows=_filtered(data, request.args),
        counts=counts,
        total=len(data),
        types=TYPES,
        args={k: v for k, v in request.args.items() if k != "scan"},
        cfg=settings(),
    )


@bp.route("/admin/anticheat.csv")
@admins_only
def export():
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(
        ["time", "type", "severity", "status", "accounts", "evidence", "note", "key"]
    )
    for i in _filtered(incidents(), request.args):
        cells = [
            i["time"],
            i["type"],
            i["severity"],
            i["status"],
            "; ".join(n for _, n in i["accounts"]),
            i["text"],
            i["note"],
            i["key"],
        ]
        w.writerow(
            [("'" + s) if s[:1] in "=+-@" else s for s in map(str, cells)]
        )  # no spreadsheet formulas
    return Response(
        buf.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=anticheat_incidents.csv"},
    )


def _members(acc):
    return [u for (u,) in db.session.query(Users.id).filter(_user_acc() == acc)]


def _ips(acc):
    """ip -> (first, last) seen for one account."""
    out = {}
    rows = list(
        db.session.query(Tracking.ip, func.min(Tracking.date), func.max(Tracking.date))
        .filter(Tracking.user_id.in_(_members(acc) or [-1]))
        .group_by(Tracking.ip)
    )
    rows += list(
        db.session.query(
            Submissions.ip, func.min(Submissions.date), func.max(Submissions.date)
        )
        .filter(_acc(Submissions) == acc)
        .group_by(Submissions.ip)
    )
    for ip, lo, hi in rows:
        if ip:
            old = out.get(ip)
            out[ip] = (min(lo, old[0]), max(hi, old[1])) if old else (lo, hi)
    return out


def _admin_url(acc):
    return (
        url_for("admin.teams_detail", team_id=acc)
        if teams_mode()
        else url_for("admin.users_detail", user_id=acc)
    )


@bp.route("/admin/anticheat/account/<int:acc>")
@admins_only
def account(acc):
    chal = dict(db.session.query(Challenges.id, Challenges.name))
    users = dict(db.session.query(Users.id, Users.name).filter(_user_acc() == acc))
    ev = []
    for t, kind, cid, uid, ip, prov in db.session.query(
        Submissions.date,
        Submissions.type,
        Submissions.challenge_id,
        Submissions.user_id,
        Submissions.ip,
        Submissions.provided,
    ).filter(_acc(Submissions) == acc):
        ev.append(
            (
                t,
                "solve" if kind == "correct" else "fail",
                f"{chal.get(cid, cid)}" + ("" if kind == "correct" else f": {prov!r}"),
                users.get(uid, ""),
                ip,
            )
        )
    for t, kind, target, uid, ip in db.session.query(
        Tracking.date, Tracking.type, Tracking.target, Tracking.user_id, Tracking.ip
    ).filter(Tracking.user_id.in_(list(users) or [-1])):
        ev.append(
            (t, "view", chal.get(target, target), users.get(uid, ""), ip)
            if kind == "challenges.open"
            else (t, "ip seen", "last seen from this IP", users.get(uid, ""), ip)
        )
    for t, kind, target, uid, ip in db.session.query(
        Unlocks.date, Unlocks.type, Unlocks.target, Unlocks.user_id, Unlocks.ip
    ).filter(_acc(Unlocks) == acc):
        ev.append((t, "unlock", f"{kind} #{target}", users.get(uid, ""), ip))
    for t, cid, status in db.session.query(
        ContainerInstance.created_at,
        ContainerInstance.challenge_id,
        ContainerInstance.status,
    ).filter(ContainerInstance.account_id == acc):
        ev.append((t, "instance", f"{chal.get(cid, cid)} ({status})", "", ""))
    ev.sort(key=lambda e: e[0] or datetime.min)
    return render_template(
        "anticheat/account.html",
        acc=acc,
        name=_names().get(acc, f"#{acc}"),
        admin_url=_admin_url(acc),
        users=users,
        events=ev,
        ips=sorted(_ips(acc).items()),
    )


@bp.route("/admin/anticheat/compare")
@admins_only
def compare():
    a, b = request.args.get("a", type=int), request.args.get("b", type=int)
    names = _names()
    common, overlap = [], []
    if a and b:
        ia, ib = _ips(a), _ips(b)
        common = [(ip, ia[ip], ib[ip]) for ip in sorted(set(ia) & set(ib))]
        solves = defaultdict(dict)
        for acc, cid, t in (
            _subs("correct")
            .add_columns(Submissions.challenge_id, Submissions.date)
            .filter(_acc(Submissions).in_((a, b)))
        ):
            solves[cid][acc] = t
        chal = dict(db.session.query(Challenges.id, Challenges.name))
        overlap = sorted(
            (
                (chal.get(c, c), s[a], s[b], int(abs((s[a] - s[b]).total_seconds())))
                for c, s in solves.items()
                if a in s and b in s
            ),
            key=lambda r: r[3],
        )
    return render_template(
        "anticheat/compare.html",
        a=a,
        b=b,
        names=names,
        common=common,
        overlap=overlap,
        url_a=a and _admin_url(a),
        url_b=b and _admin_url(b),
    )


def load(app):
    app.db.create_all()
    app.register_blueprint(bp)
    app.jinja_env.globals["deectf_admin_links"].append(
        ("anticheat.index", "Anti-cheat")
    )

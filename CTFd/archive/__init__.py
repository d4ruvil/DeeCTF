"""
archive (C5): Admin -> DeeCTF -> Archive. "Build static archive" makes a zip of a standalone HTML site
(event, final scoreboard, challenges, solves timeline, optionally accepted writeups) that opens offline.

Public data only: visible challenges, non-hidden non-banned accounts, the public (freeze-aware) scoreboard.
No flags, emails or IPs are read into it; as a safety net every flag text and every email is also redacted
from the generated HTML. Builds run in a background thread; progress uses the Bulk Upload job store/poll.
Zips live in UPLOAD_FOLDER/archives/ (never a Files row, so /files/ cannot serve them).
"""

import datetime
import os
import re
import secrets
import threading
import time
import zipfile

import jinja2
from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)

from CTFd.bulk_upload import KEEP_SECONDS, _job_key, _job_log
from CTFd.cache import cache
from CTFd.models import ChallengeFiles, Challenges, Flags, Solves, Users
from CTFd.utils import get_config
from CTFd.utils.config import is_teams_mode
from CTFd.utils.config.pages import build_markdown
from CTFd.utils.decorators import admins_only
from CTFd.utils.modes import get_model
from CTFd.utils.scores import get_standings
from CTFd.utils.uploads import get_uploader

log = __import__("logging").getLogger(__name__)
bp = Blueprint("archive", __name__, template_folder="templates")
NAME_RE = re.compile(r"^[a-z0-9-]+\.zip$")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
SITE = jinja2.Environment(
    loader=jinja2.FileSystemLoader(os.path.join(os.path.dirname(__file__), "site")),
    autoescape=True,
)


def _dir():
    return os.path.join(current_app.config["UPLOAD_FOLDER"], "archives")


def _ts(v):
    if isinstance(v, datetime.datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S UTC")
    v = int(v or 0)
    return (
        datetime.datetime.fromtimestamp(v, datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
        if v
        else ""
    )


def _slug(s):
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").lower()).strip("-") or "ctf"


def collect(with_writeups):
    """Everything the static site shows, public data only."""
    Model = get_model()
    ok = {a.id: a for a in Model.query.filter_by(banned=False, hidden=False)}
    members = {}
    if is_teams_mode():
        for t in ok.values():
            members[t.id] = [u.name for u in t.members if not u.banned and not u.hidden]
    board = [
        {
            "rank": i + 1,
            "name": s.name,
            "score": s.score,
            "bracket": s.bracket_name,
            "members": members.get(s.account_id, []),
        }
        for i, s in enumerate(get_standings())
    ]
    chals = (
        Challenges.query.filter_by(state="visible")
        .order_by(Challenges.category, Challenges.value, Challenges.name)
        .all()
    )
    visible = {c.id: c for c in chals}
    q = Solves.query.order_by(Solves.date, Solves.id)
    freeze = get_config("freeze")
    if freeze:  # same cut as the public scoreboard
        q = q.filter(Solves.date < datetime.datetime.utcfromtimestamp(int(freeze)))
    solves = [s for s in q if s.account_id in ok and s.challenge_id in visible]
    by_chal = {}
    for s in solves:
        by_chal.setdefault(s.challenge_id, []).append(ok[s.account_id].name)
    out = {
        "name": get_config("ctf_name") or "CTF",
        "start": _ts(get_config("start")),
        "end": _ts(get_config("end")),
        "built": _ts(int(time.time())),
        "board": board,
        "timeline": [
            {
                "time": _ts(s.date),
                "who": ok[s.account_id].name,
                "chal": visible[s.challenge_id].name,
            }
            for s in solves
        ],
        "challenges": [
            {
                "id": c.id,
                "name": c.name,
                "category": c.category,
                "value": c.value,
                "html": build_markdown(c.description or "", sanitize=True),
                "solves": len(by_chal.get(c.id, [])),
                "first": by_chal.get(c.id, [])[:3],
                "files": [
                    (f.location, os.path.basename(f.location))
                    for f in ChallengeFiles.query.filter_by(challenge_id=c.id)
                ],
            }
            for c in chals
        ],
        "writeups": [],
    }
    if with_writeups:
        try:
            from CTFd.writeups import Writeups
        except ImportError:
            Writeups = None
        for w in Writeups.query.filter_by(status="accepted") if Writeups else []:
            if (
                w.account_id in ok
                and (w.challenge_id is None or w.challenge_id in visible)
                and w.content
            ):
                out["writeups"].append(
                    {
                        "id": w.id,
                        "who": ok[w.account_id].name,
                        "html": w.html,
                        "chal": visible[w.challenge_id].name
                        if w.challenge_id
                        else "Team writeup",
                    }
                )
    return out


def _secrets():
    """Strings that must never appear in the archive: every flag and every email."""
    flags = {
        str(f.content) for f in Flags.query if f.content and len(str(f.content)) >= 4
    }
    return sorted(
        flags | {u.email for u in Users.query if u.email}, key=len, reverse=True
    )


def _redact(text, secret):
    for s in secret:
        text = text.replace(s, "[redacted]")
    return EMAIL_RE.sub("[redacted]", text)


def build(app, job, with_writeups):
    status = {"state": "running", "ok": 0, "failed": 0}
    out = _job_log(job, status)
    with app.app_context():
        part = None
        try:
            out("Collecting scoreboard, challenges and solves…")
            data, secret = collect(with_writeups), _secrets()
            os.makedirs(_dir(), exist_ok=True)
            name = f"{_slug(data['name'])}-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}.zip"
            part = os.path.join(_dir(), name + ".part")
            uploader = get_uploader()
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as z:

                def page(tpl, **kw):
                    return _redact(SITE.get_template(tpl).render(**kw), secret)

                z.writestr("index.html", page("index.html", d=data))
                out(
                    f"  index.html: {len(data['board'])} accounts, {len(data['challenges'])} challenges, "
                    f"{len(data['timeline'])} solves"
                )
                for w in data["writeups"]:
                    z.writestr(
                        f"writeups/{w['id']}.html", page("writeup.html", d=data, w=w)
                    )
                out(f"  {len(data['writeups'])} writeup(s)")
                n = 0
                for c in data["challenges"]:
                    for loc, base in c["files"]:
                        try:
                            with uploader.open(loc) as fh:
                                z.writestr(f"files/{c['id']}/{base}", fh.read())
                            n += 1
                        except Exception as e:  # noqa: BLE001  a missing file must not stop the archive
                            out(f"  ✗ file {base} of {c['name']}: {e}")
                out(f"  {n} challenge file(s)")
            os.replace(part, os.path.join(_dir(), name))
            status["ok"] = 1
            out(f"Archive ready: {name}")
        except Exception as e:  # noqa: BLE001
            log.exception("archive build %s failed", job)
            if part and os.path.exists(part):
                os.remove(part)
            status["failed"] = 1
            out(f"✗ {e}")
        status["state"] = "done"
        out("Finished.")


def start_build(with_writeups):
    job = secrets.token_hex(8)
    cache.set(
        _job_key(job),
        {"state": "running", "ok": 0, "failed": 0, "log": ["Starting…"]},
        timeout=KEEP_SECONDS,
    )
    threading.Thread(
        target=build,
        daemon=True,
        args=(current_app._get_current_object(), job, with_writeups),
    ).start()
    return job


def _path(name):
    if not NAME_RE.match(name or ""):
        abort(404)
    p = os.path.join(_dir(), name)
    if not os.path.isfile(p):
        abort(404)
    return p


@bp.route("/admin/deectf/archive", methods=["GET", "POST"])
@admins_only
def admin():
    if request.method == "POST":
        if request.form.get("action") == "delete":
            os.remove(_path(request.form.get("name")))
            return redirect(url_for("archive.admin"))
        return redirect(
            url_for("archive.admin", job=start_build("writeups" in request.form))
        )
    d = _dir()
    files = sorted(
        (
            (
                n,
                os.path.getsize(os.path.join(d, n)),
                _ts(int(os.path.getmtime(os.path.join(d, n)))),
            )
            for n in (os.listdir(d) if os.path.isdir(d) else [])
            if NAME_RE.match(n)
        ),
        key=lambda x: x[2],
        reverse=True,
    )
    return render_template(
        "archive/admin.html", files=files, job=request.args.get("job", "")
    )


@bp.route("/admin/deectf/archive/<name>")
@admins_only
def download(name):
    return send_file(_path(name), as_attachment=True, download_name=name)


def load(app):
    app.register_blueprint(bp)
    app.jinja_env.globals["deectf_admin_links"].append(("archive.admin", "Archive"))

"""
writeups (C3): optional writeups per CTF. Admin -> DeeCTF -> Writeups. OFF by default.

Players submit a writeup per solved challenge (or one per team): markdown text (rendered with CTFd's
sanitizer) and/or a file (pdf/md/zip) stored with CTFd's uploader, NOT as a Files row, so /files/ never
serves it. Only the owner account and admins can read a writeup; accepted ones become public after the
event if the admin turns that on. The admin page highlights top-N teams that have not submitted.
"""

import datetime
import io
import os
import time

from flask import Blueprint, abort, redirect, render_template, request, url_for

from CTFd.models import Challenges, Solves, db
from CTFd.utils import get_config, set_config
from CTFd.utils.config import is_teams_mode
from CTFd.utils.config.pages import build_markdown
from CTFd.utils.dates import ctf_ended
from CTFd.utils.decorators import admins_only, authed_only
from CTFd.utils.modes import get_model
from CTFd.utils.scores import get_standings
from CTFd.utils.uploads import get_uploader
from CTFd.utils.user import authed, get_current_user, is_admin

bp = Blueprint("writeups", __name__, template_folder="templates")
EXTS = ("pdf", "md", "zip")
STATUSES = ("pending", "reviewed", "accepted", "rejected")
MAX_TEXT = 200 * 1024
# config key -> default
DEFAULTS = {
    "writeups_enabled": False,
    "writeups_top_n": 0,
    "writeups_deadline": 0,
    "writeups_scope": "challenge",
    "writeups_formats": "both",
    "writeups_max_mb": 10,
    "writeups_public": False,
}


class Writeups(db.Model):
    __tablename__ = "deectf_writeups"
    id = db.Column(db.Integer, primary_key=True)
    account_id = db.Column(
        db.Integer, index=True, nullable=False
    )  # team id (teams mode) or user id
    user_id = db.Column(db.Integer)  # who submitted it last
    challenge_id = db.Column(
        db.Integer, db.ForeignKey("challenges.id", ondelete="CASCADE"), index=True
    )  # None = per team
    content = db.Column(db.Text, default="")
    file_location = db.Column(db.String(255))
    file_name = db.Column(db.String(255))
    status = db.Column(db.String(16), default="pending")
    note = db.Column(db.Text, default="")
    date = db.Column(db.DateTime, default=datetime.datetime.utcnow)

    challenge = db.relationship("Challenges", lazy="joined")

    @property
    def html(self):
        return build_markdown(self.content or "", sanitize=True)


def conf(key):
    v = get_config(key)
    d = DEFAULTS[key]
    if v is None or v == "":
        return d
    if isinstance(d, bool):
        return v in (True, 1, "1", "true", "True", "y")
    if isinstance(d, int):
        try:
            return int(v)
        except (TypeError, ValueError):
            return d
    return str(v)


def enabled():
    return conf("writeups_enabled")


def _account_id():
    u = get_current_user()
    return u.team_id if is_teams_mode() else u.id


def _account_name(account_id):
    a = get_model().query.filter_by(id=account_id).first()
    return a.name if a else f"#{account_id}"


def top_ids():
    n = conf("writeups_top_n")
    return [s.account_id for s in get_standings(count=n)] if n > 0 else []


def public_open():
    return enabled() and conf("writeups_public") and ctf_ended()


def _can_view(w):
    if is_admin():
        return True
    if not enabled():
        return False
    if authed() and _account_id() == w.account_id:
        return True
    if public_open() and w.status == "accepted":
        a = get_model().query.filter_by(id=w.account_id).first()
        return bool(a and not a.banned and not a.hidden)
    return False


def _fmt(ts):
    return (
        datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime(
            "%Y-%m-%d %H:%M UTC"
        )
        if ts
        else ""
    )


def _deadline_passed():
    d = conf("writeups_deadline")
    return bool(d) and time.time() > d


def _save(w, form, files):
    """Apply a player's submission to writeup w. -> error text or None."""
    formats = conf("writeups_formats")
    text = (
        (form.get("content") or "").replace("\r\n", "\n").strip()
        if formats in ("text", "both")
        else ""
    )
    f = files.get("file") if formats in ("file", "both") else None
    if len(text) > MAX_TEXT:
        return f"Text is longer than {MAX_TEXT // 1024} KB"
    data = None
    if f and f.filename:
        ext = f.filename.rsplit(".", 1)[-1].lower() if "." in f.filename else ""
        if ext not in EXTS:
            return f"File must be one of: {', '.join(EXTS)}"
        limit = conf("writeups_max_mb") * 1024**2
        data = f.stream.read(limit + 1)
        if len(data) > limit:
            return f"File is bigger than {conf('writeups_max_mb')} MB"
    if not text and data is None and not w.file_location:
        return "Write some text or upload a file"
    uploader = get_uploader()
    if data is not None:
        if w.file_location:
            uploader.delete(w.file_location)
        w.file_location = uploader.upload(
            file_obj=io.BytesIO(data), filename=f.filename
        )
        w.file_name = os.path.basename(w.file_location)
    w.content = text
    w.status, w.date, w.user_id = (
        "pending",
        datetime.datetime.utcnow(),
        get_current_user().id,
    )
    return None


# ---------------------------------------------------------------- player
@bp.route("/writeups", methods=["GET", "POST"])
@authed_only
def player():
    if not enabled():
        abort(404)
    acc = _account_id()
    if acc is None:  # teams mode, no team yet
        return redirect(url_for("teams.private"))
    per_chal = conf("writeups_scope") == "challenge"
    solved = (
        Challenges.query.join(Solves, Solves.challenge_id == Challenges.id)
        .filter(Solves.account_id == acc)
        .order_by(Challenges.category, Challenges.name)
        .all()
        if per_chal
        else []
    )
    mine = {w.challenge_id: w for w in Writeups.query.filter_by(account_id=acc)}
    msg = err = None
    if request.method == "POST":
        cid = request.form.get("challenge_id", type=int) if per_chal else None
        if _deadline_passed():
            err = "The writeup deadline has passed"
        elif per_chal and cid not in {c.id for c in solved}:
            abort(403)  # only for a challenge this account solved
        else:
            w = mine.get(cid) or Writeups(account_id=acc, challenge_id=cid)
            err = _save(w, request.form, request.files)
            if not err:
                db.session.add(w)
                db.session.commit()
                mine[cid] = w
                msg = "Writeup saved"
    rows = (
        [(c, mine.get(c.id)) for c in solved] if per_chal else [(None, mine.get(None))]
    )
    top = top_ids()
    return render_template(
        "writeups/player.html",
        rows=rows,
        per_chal=per_chal,
        msg=msg,
        err=err,
        formats=conf("writeups_formats"),
        max_mb=conf("writeups_max_mb"),
        top_n=conf("writeups_top_n"),
        in_top=acc in top,
        deadline=_fmt(conf("writeups_deadline")),
        closed=_deadline_passed(),
        public=public_open(),
    )


@bp.route("/writeups/<int:wid>")
def view(wid):
    w = Writeups.query.filter_by(id=wid).first_or_404()
    if not _can_view(w):
        abort(404)
    return render_template("writeups/view.html", w=w, team=_account_name(w.account_id))


@bp.route("/writeups/<int:wid>/file")
def download(wid):
    w = Writeups.query.filter_by(id=wid).first_or_404()
    if not (w.file_location and _can_view(w)):
        abort(404)
    return get_uploader().download(w.file_location)


@bp.route("/writeups/public")
def public():
    if not (public_open() or (is_admin() and enabled())):
        abort(404)
    Model = get_model()
    ok = {a.id: a.name for a in Model.query.filter_by(banned=False, hidden=False)}
    ws = [
        w
        for w in Writeups.query.filter_by(status="accepted").order_by(
            Writeups.challenge_id
        )
        if w.account_id in ok
    ]
    return render_template("writeups/public.html", ws=ws, names=ok)


# ---------------------------------------------------------------- admin
@bp.route("/admin/deectf/writeups", methods=["GET", "POST"])
@admins_only
def admin():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "settings":
            f = request.form
            set_config("writeups_enabled", "1" if "enabled" in f else "0")
            set_config("writeups_public", "1" if "public" in f else "0")
            set_config("writeups_top_n", max(0, f.get("top_n", 0, type=int)))
            set_config(
                "writeups_max_mb", min(500, max(1, f.get("max_mb", 10, type=int)))
            )
            set_config(
                "writeups_scope", "team" if f.get("scope") == "team" else "challenge"
            )
            set_config(
                "writeups_formats",
                f.get("formats") if f.get("formats") in ("text", "file") else "both",
            )
            try:
                d = datetime.datetime.strptime(f.get("deadline", ""), "%Y-%m-%dT%H:%M")
                set_config(
                    "writeups_deadline",
                    int(d.replace(tzinfo=datetime.timezone.utc).timestamp()),
                )
            except ValueError:
                set_config("writeups_deadline", 0)
        elif action == "review":
            w = Writeups.query.filter_by(
                id=request.form.get("id", type=int)
            ).first_or_404()
            if request.form.get("status") in STATUSES:
                w.status = request.form["status"]
            w.note = (request.form.get("note") or "")[:5000]
            db.session.commit()
        return redirect(url_for("writeups.admin", **request.args))

    q = Writeups.query
    acc, chal = (
        request.args.get("account", type=int),
        request.args.get("challenge", type=int),
    )
    if acc:
        q = q.filter_by(account_id=acc)
    if chal:
        q = q.filter_by(challenge_id=chal)
    ws = q.order_by(Writeups.date.desc()).all()
    Model = get_model()
    names = {a.id: a.name for a in Model.query.all()}
    have = {a for (a,) in db.session.query(Writeups.account_id).distinct()}
    missing = (
        [
            (i + 1, s.account_id, s.name)
            for i, s in enumerate(get_standings(count=conf("writeups_top_n")))
            if s.account_id not in have
        ]
        if conf("writeups_top_n") > 0
        else []
    )
    d = conf("writeups_deadline")
    return render_template(
        "writeups/admin.html",
        ws=ws,
        names=names,
        missing=missing,
        acc=acc,
        chal=chal,
        chals=Challenges.query.order_by(Challenges.name).all(),
        c={k: conf(k) for k in DEFAULTS},
        deadline=datetime.datetime.fromtimestamp(d, datetime.timezone.utc).strftime(
            "%Y-%m-%dT%H:%M"
        )
        if d
        else "",
        statuses=STATUSES,
    )


class _NavLink:
    """Player navbar entry: shown (as "Writeups") only while the feature is on; empty label otherwise."""

    def __iter__(self):
        try:
            on = enabled()
        except Exception:  # noqa: BLE001  no app context / DB yet
            on = False
        return iter(("writeups.player", "Writeups" if on else "", True))


def load(app):
    app.db.create_all()
    app.register_blueprint(bp)
    app.jinja_env.globals["deectf_admin_links"].append(("writeups.admin", "Writeups"))
    app.jinja_env.globals["deectf_user_links"].append(_NavLink())

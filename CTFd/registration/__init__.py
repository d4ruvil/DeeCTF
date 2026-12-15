"""
registration: who may join. Admin -> DeeCTF -> Registration.

Modes (config reg_mode): open (default, stock behaviour) | approval | invite.
Caps: reg_max_users / reg_max_teams (0 = off). Over the cap a new signup is put on the waitlist.

A signup (auth.register, MLC oauth, social login) that must wait gets a row in reg_status
(state pending | waitlist; "ok" = approved/promoted, exempt from the team cap). An after_insert
hook on Users creates it, so every signup path is covered and admin-created users never are.
A before_request hook sends a non-admin with a pending/waitlist row to /registration/waiting
(API: 403). We use our own table instead of banned/hidden/verified: those already mean something
(ban message, scoreboard hiding, email confirmation) and admins toggle them for other reasons.
Custom signup questions: CTFd's own user Fields (Admin -> Config -> Custom Fields).
Auto-promote (reg_autopromote, default on): promote() moves the oldest waitlisted signups off the waitlist
while their cap has room. It recounts after admin user/team DELETE/PATCH (bulk deletes call those per id),
on the admin page and on the waiting page, so any path that frees room (delete, ban, hide, cap raised) is seen.
"""

import functools
import secrets
from datetime import datetime, timedelta

from flask import (
    Blueprint,
    has_request_context,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from sqlalchemy import event, func, select

from CTFd.cache import cache
from CTFd.models import Configs, Teams, Users, db
from CTFd.utils import email, get_config, set_config
from CTFd.utils.config import can_send_mail
from CTFd.utils.decorators import admins_only
from CTFd.utils.user import authed, is_admin

bp = Blueprint("registration", __name__, template_folder="templates")

MODES = ("open", "approval", "invite")
SIGNUP_ENDPOINTS = {"auth.register", "auth.oauth_redirect", "twofa.oauth_callback"}
OPEN_ENDPOINTS = {
    "registration.waiting",
    "auth.logout",
    "auth.login",
    "views.themes",
    "views.themes_beta",
    "static",
    "views.static_html",
    "twofa.verify",
    "twofa.settings",
}


class RegStatus(db.Model):
    __tablename__ = "reg_status"
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    state = db.Column(db.String(16), nullable=False)  # pending | waitlist | ok
    reason = db.Column(db.String(32), default="")
    created = db.Column(db.DateTime, default=datetime.utcnow)


class InviteCode(db.Model):
    __tablename__ = "reg_invites"
    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(64), unique=True, nullable=False)
    max_uses = db.Column(db.Integer, default=1, nullable=False)
    uses = db.Column(db.Integer, default=0, nullable=False)
    expires = db.Column(db.DateTime, nullable=True)
    created = db.Column(db.DateTime, default=datetime.utcnow)


us, rs, cfg = Users.__table__, RegStatus.__table__, Configs.__table__


def mode():
    m = get_config("reg_mode") or "open"
    return m if m in MODES else "open"


def invite_only():
    return mode() == "invite"


def state(uid):
    v = cache.get(f"reg_state_{uid}")
    if v is None:
        row = RegStatus.query.filter_by(user_id=uid).first()
        v = row.state if row else ""
        cache.set(f"reg_state_{uid}", v, timeout=3600)
    return v


def _set_state(uid, new, reason=""):
    row = RegStatus.query.filter_by(user_id=uid).first()
    if row:
        row.state, row.reason = new, reason or row.reason
    else:
        db.session.add(RegStatus(user_id=uid, state=new, reason=reason))
    db.session.commit()
    cache.delete(f"reg_state_{uid}")


# ---------------- signup hook ----------------
def _cfg(conn, key):
    return conn.execute(select(cfg.c.value).where(cfg.c.key == key)).scalar()


@event.listens_for(Users, "after_insert", propagate=True)
def _on_signup(mapper, conn, target):
    if (
        not has_request_context()
        or request.endpoint not in SIGNUP_ENDPOINTS
        or target.type != "user"
    ):
        return
    new = None
    cap = int(_cfg(conn, "reg_max_users") or 0)
    if cap:
        waiting = select(rs.c.user_id).where(rs.c.state == "waitlist")
        n = conn.execute(
            select(func.count())
            .select_from(us)
            .where(
                us.c.type == "user",
                us.c.banned.is_(False),
                us.c.hidden.is_(False),
                us.c.id != target.id,
                us.c.id.notin_(waiting),
            )
        ).scalar()
        if n >= cap:
            new = ("waitlist", "user cap")
    if not new and (_cfg(conn, "reg_mode") or "open") == "approval":
        new = ("pending", "approval")
    if new:
        conn.execute(
            rs.insert().values(
                user_id=target.id,
                state=new[0],
                reason=new[1],
                created=datetime.utcnow(),
            )
        )


# ---------------- invite codes ----------------
def consume(code):
    """Atomically use one slot of a valid code. -> True if it was valid."""
    if not code:
        return False
    now = datetime.utcnow()
    n = InviteCode.query.filter(
        InviteCode.code == code,
        InviteCode.uses < InviteCode.max_uses,
        (InviteCode.expires.is_(None)) | (InviteCode.expires > now),
    ).update({InviteCode.uses: InviteCode.uses + 1}, synchronize_session=False)
    db.session.commit()
    return n == 1


def refund(code):
    InviteCode.query.filter_by(code=code).update(
        {InviteCode.uses: InviteCode.uses - 1}, synchronize_session=False
    )
    db.session.commit()


def wrap_register(orig):
    @functools.wraps(orig)
    def register(*args, **kwargs):
        if request.method != "POST" or not invite_only() or authed():
            return orig(*args, **kwargs)
        code = request.form.get("invite_code", "").strip()
        if not consume(code):
            return render_template(
                "register.html",
                errors=["A valid invite code is required to register."],
                name=request.form.get("name"),
                email=request.form.get("email"),
            )
        resp = orig(*args, **kwargs)
        if not session.get("id"):  # validation failed, no account was created
            refund(code)
        return resp

    return register


# ---------------- blocking ----------------
def block():
    if request.endpoint in OPEN_ENDPOINTS or not authed() or is_admin():
        return
    uid = session["id"]
    st = state(uid)
    if (
        st not in ("pending", "waitlist")
        and request.endpoint == "teams.new"
        and request.method == "POST"
        and st != "ok"
    ):
        cap = int(get_config("reg_max_teams") or 0)
        if cap and Teams.query.filter_by(banned=False, hidden=False).count() >= cap:
            _set_state(uid, "waitlist", "team cap")
            st = "waitlist"
    if st in ("pending", "waitlist"):
        if request.path.startswith("/api/"):
            return jsonify(
                success=False, errors=["Your account is waiting for approval"]
            ), 403
        return redirect(url_for("registration.waiting"))


@bp.route("/registration/waiting")
def waiting():
    st = state(session["id"]) if authed() else ""
    if st == "waitlist" and session["id"] in promote():
        st = state(session["id"])
    if st not in ("pending", "waitlist"):
        return redirect(
            url_for("challenges.listing") if authed() else url_for("auth.login")
        )
    return render_template("registration/waiting.html", st=st)


# ---------------- admin ----------------
def _mail(uid, text, subject):
    user = Users.query.filter_by(id=uid).first()
    if user and user.email and can_send_mail():
        name = get_config("ctf_name") or "the CTF"
        email.sendmail(
            user.email, f"Your account on {name} {text}", f"{name}: {subject}"
        )


def _approve(uid):
    _set_state(uid, "ok")
    _mail(uid, "has been approved. You can now log in and play.", "account approved")


def autopromote_on():
    return str(get_config("reg_autopromote", default=1)) not in ("0", "False", "false")


def promote():
    """Promote the oldest waitlisted signups while their cap has room (cap 0 = no cap). -> promoted user ids.
    User cap: approval mode sends them on to the pending queue. Team cap: promoted users become "ok"
    (exempt from the cap) and keep holding a slot until they make or join a team."""
    if not autopromote_on():
        return []
    out = []
    waiting = RegStatus.query.filter_by(state="waitlist").order_by(
        RegStatus.created, RegStatus.user_id
    )
    # ponytail: two promote() at the same instant may overshoot a cap by one; add a lock if that ever matters
    rows = waiting.filter_by(reason="user cap").all()
    if rows:
        cap = int(get_config("reg_max_users") or 0)
        active = Users.query.filter(
            Users.type == "user",
            Users.banned.is_(False),
            Users.hidden.is_(False),
            Users.id.notin_(
                db.session.query(RegStatus.user_id).filter(
                    RegStatus.state == "waitlist"
                )
            ),
        ).count()
        for r in rows[: max(0, cap - active) if cap else None]:
            if mode() == "approval":
                _set_state(r.user_id, "pending", "approval")
                _mail(
                    r.user_id,
                    "is off the waitlist and now waits for approval by an organizer.",
                    "off the waitlist",
                )
            else:
                _approve(r.user_id)
            out.append(r.user_id)
    rows = waiting.filter_by(reason="team cap").all()
    if rows:
        cap = int(get_config("reg_max_teams") or 0)
        held = (
            RegStatus.query.join(Users, Users.id == RegStatus.user_id)
            .filter(
                RegStatus.state == "ok",
                RegStatus.reason == "team cap",
                Users.team_id.is_(None),
            )
            .count()
        )
        used = Teams.query.filter_by(banned=False, hidden=False).count() + held
        for r in rows[: max(0, cap - used) if cap else None]:
            _approve(r.user_id)
            out.append(r.user_id)
    return out


PROMOTE_ON = {"api.users_user_public", "api.teams_team_public"}


def _after_admin_change(response):
    if (
        request.endpoint in PROMOTE_ON
        and request.method in ("DELETE", "PATCH")
        and response.status_code < 300
    ):
        promote()
    return response


def _reject(uid):
    from CTFd.api.v1.users import UserPublic  # reuse the admin API's full user delete

    RegStatus.query.filter_by(user_id=uid).delete()
    db.session.commit()
    cache.delete(f"reg_state_{uid}")
    UserPublic().delete(uid)


@bp.route("/admin/registration", methods=["GET", "POST"])
@admins_only
def admin():
    msg = err = None
    if request.method == "POST":
        action = request.form.get("action")
        ids = [int(i) for i in request.form.getlist("ids") if i.isdigit()]
        # only users that are actually in the queue can be approved/rejected here
        ids = [
            r.user_id
            for r in RegStatus.query.filter(
                RegStatus.user_id.in_(ids or [0]),
                RegStatus.state.in_(("pending", "waitlist")),
            )
        ]
        if action == "settings":
            set_config(
                "reg_mode",
                request.form.get("mode")
                if request.form.get("mode") in MODES
                else "open",
            )
            set_config(
                "reg_max_users", max(0, request.form.get("max_users", 0, type=int))
            )
            set_config(
                "reg_max_teams", max(0, request.form.get("max_teams", 0, type=int))
            )
            set_config("reg_autopromote", 1 if request.form.get("autopromote") else 0)
            msg = "Saved."
        elif action == "approve":
            for uid in ids:
                _approve(uid)
            msg = f"Approved {len(ids)}."
        elif action == "reject":
            for uid in ids:
                _reject(uid)
            msg = f"Rejected and deleted {len(ids)}."
        elif action == "add_code":
            code = request.form.get("code", "").strip()[:64] or secrets.token_urlsafe(9)
            exp = request.form.get("expires", "").strip()
            try:
                expires = (
                    datetime.strptime(exp, "%Y-%m-%d") + timedelta(days=1)
                    if exp
                    else None
                )
            except ValueError:
                expires, err = None, "Bad expiry date."
            if InviteCode.query.filter_by(code=code).first():
                err = "That code already exists."
            elif not err:
                db.session.add(
                    InviteCode(
                        code=code,
                        max_uses=max(1, request.form.get("max_uses", 1, type=int)),
                        expires=expires,
                    )
                )
                db.session.commit()
                msg = f"Code {code} created."
        elif action == "del_code":
            InviteCode.query.filter_by(id=request.form.get("id", type=int)).delete()
            db.session.commit()
            msg = "Code deleted."

    n = promote()
    if n:
        msg = (msg + " " if msg else "") + f"Auto-promoted {len(n)} from the waitlist."

    def queue(st):
        return (
            db.session.query(RegStatus, Users)
            .join(Users, Users.id == RegStatus.user_id)
            .filter(RegStatus.state == st)
            .order_by(RegStatus.created)
            .all()
        )

    return render_template(
        "registration/admin.html",
        msg=msg,
        err=err,
        mode=mode(),
        max_users=int(get_config("reg_max_users") or 0),
        max_teams=int(get_config("reg_max_teams") or 0),
        autopromote=autopromote_on(),
        pending=queue("pending"),
        waitlist=queue("waitlist"),
        codes=InviteCode.query.order_by(InviteCode.id.desc()).all(),
        now=datetime.utcnow(),
        users=Users.query.filter_by(type="user", banned=False, hidden=False).count(),
        teams=Teams.query.filter_by(banned=False, hidden=False).count(),
    )


def load(app):
    app.db.create_all()
    app.register_blueprint(bp)
    app.before_request(block)
    app.after_request(_after_admin_change)
    app.view_functions["auth.register"] = wrap_register(
        app.view_functions["auth.register"]
    )
    app.jinja_env.globals["deectf_reg_mode"] = mode
    app.jinja_env.globals["deectf_admin_links"].append(
        ("registration.admin", "Registration")
    )

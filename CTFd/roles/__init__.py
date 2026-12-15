"""
roles: scoped DeeCTF staff (Admin -> DeeCTF -> Roles). Staff are normal type="user" accounts with a
staff_roles row; real type="admin" users are owners and are never touched by this module.

One choke point: a before_request hook checks (role, endpoint, method [, owned challenge]) against
RULES below. If it passes, g.staff_ok = True for THIS request only, and CTFd.utils.user.is_admin()
returns True for it (so admins_only and the admin views of allowed resources work). Every other
request by a staff user is an ordinary player request; a denied /admin page gives 403.
Allowed writes are written to staff_audit.
"""

import datetime
import json

from flask import (
    Blueprint,
    abort,
    g,
    has_app_context,
    redirect,
    render_template,
    request,
    url_for,
)

from CTFd.models import (
    Challenges,
    ChallengeTopics,
    Files,
    Flags,
    Hints,
    Solutions,
    Tags,
    Users,
    db,
)
from CTFd.utils.decorators import admins_only
from CTFd.utils.user import authed, get_current_user_attrs


class StaffRoles(db.Model):
    __tablename__ = "staff_roles"
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    role = db.Column(db.String(16), nullable=False)


class ChallengeOwners(db.Model):
    __tablename__ = "challenge_owners"
    challenge_id = db.Column(
        db.Integer, db.ForeignKey("challenges.id", ondelete="CASCADE"), primary_key=True
    )
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), index=True
    )


class StaffAudit(db.Model):
    __tablename__ = "staff_audit"
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer, index=True
    )  # no FK: keep history after a user is deleted
    role = db.Column(db.String(16))
    method = db.Column(db.String(8))
    endpoint = db.Column(db.String(128))
    object_id = db.Column(db.String(64))
    status = db.Column(db.Integer)
    date = db.Column(db.DateTime, default=datetime.datetime.utcnow)


ROLES = ("author", "support", "judge")
R = "GET"
CHAL_SUBS = (
    "files",
    "flags",
    "hints",
    "requirements",
    "solution",
    "solves",
    "tags",
    "topics",
    "ratings",
)

# role -> endpoint -> allowed methods. Blueprint wildcards ("anticheat.*") are matched in _methods().
RULES = {
    "author": {
        "admin.view": R,
        "admin.challenges_listing": R,  # view replaced below: only own challenges
        "admin.challenges_new": R,
        "admin.challenges_detail": R,
        "admin.challenges_preview": R,
        "api.challenges_challenge_list": "GET POST",  # GET only with ?view=admin, filtered to own
        "api.challenges_challenge": "GET PATCH DELETE",
        **{f"api.challenges_challenge_{s}": R for s in CHAL_SUBS},
        "api.challenges_challenge_types": R,
        "api.flags_flag_types": R,
        "api.flags_flag_type": R,
        "api.flags_flag_list": "GET POST",
        "api.flags_flag": "GET PATCH DELETE",
        "api.hints_hint_list": "GET POST",
        "api.hints_hint": "GET PATCH DELETE",
        "api.tags_tag_list": "GET POST",
        "api.tags_tag": "GET PATCH DELETE",
        "api.topics_topic_list": "GET POST DELETE",
        "api.files_files_list": "POST",
        "api.files_files_detail": "GET DELETE",
        "api.solutions_solution_list": "POST",
        "api.solutions_solution": "GET PATCH DELETE",
        "api.submissions_submissions_list": R,  # solves + fails, ?challenge_id=<own> required
        "api.modules_module_list": R,
    },
    "support": {
        "admin.view": R,
        "admin.users_listing": R,
        "admin.users_detail": R,
        "admin.teams_listing": R,
        "admin.teams_detail": R,
        "admin.submissions_listing": R,
        "admin.notifications": R,
        "admin.scoreboard_listing": R,
        "api.users_user_list": R,
        "api.users_user_public": "GET PATCH",  # PATCH: password only, plain users only
        "api.users_user_public_solves": R,
        "api.users_user_public_fails": R,
        "api.users_user_public_awards": R,
        "api.teams_team_list": R,
        "api.teams_team_public": R,
        "api.teams_team_members": R,
        "api.teams_team_public_solves": R,
        "api.teams_team_public_fails": R,
        "api.teams_team_public_awards": R,
        "api.submissions_submissions_list": R,
        "api.submissions_submission": R,
        "api.notifications_notificantion_list": "GET POST",
        "api.notifications_notification": R,
    },
    "judge": {
        "admin.view": R,
        "admin.scoreboard_listing": R,
        "admin.submissions_listing": R,
        "api.submissions_submissions_list": R,
        "api.submissions_submission": R,
        "api.scoreboard_scoreboard_list": R,
        "api.scoreboard_scoreboard_detail": R,
        "anticheat.*": R,
        "anticheat.index": "GET POST",  # POST only with action=case (case status/note), never settings
        "writeups.*": R,
    },
}
LANDING = {
    "author": "admin.challenges_listing",
    "support": "admin.users_listing",
    "judge": "admin.submissions_listing",
}
# author endpoints that need no owned-challenge check (endpoint or endpoint:METHOD)
NO_OBJ = {
    "admin.view",
    "admin.challenges_listing",
    "admin.challenges_new",
    "api.challenges_challenge_list",
    "api.challenges_challenge_types",
    "api.flags_flag_types",
    "api.flags_flag_type",
    "api.topics_topic_list:GET",
    "api.modules_module_list",
}
# author endpoints whose URL id is a child object: view arg -> model with challenge_id
CHILD = {
    "flag_id": Flags,
    "hint_id": Hints,
    "tag_id": Tags,
    "file_id": Files,
    "solution_id": Solutions,
}
SAFE = ("GET", "HEAD", "OPTIONS")


def role_of(user_id):
    r = StaffRoles.query.filter_by(user_id=user_id).first()
    return r.role if r else None


def owned_ids(user_id):
    return {
        c
        for (c,) in db.session.query(ChallengeOwners.challenge_id).filter_by(
            user_id=user_id
        )
    }


def _current_role():
    """Role of the logged-in non-admin user, cached on g. Owners (type=admin) never have one."""
    if "staff_role" not in g:
        u = get_current_user_attrs() if authed() else None
        g.staff_role = role_of(u.id) if u and u.type != "admin" else None
    return g.staff_role


def _methods(role, endpoint, method):
    rules = RULES.get(role, {})
    m = rules.get(endpoint)
    if m is None and endpoint and "." in endpoint:
        bp = endpoint.split(".", 1)[0]
        m = rules.get(bp + ".*")
    return bool(m) and method in m.split() + (["HEAD"] if "GET" in m.split() else [])


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return False  # never an owned id


def _request_challenge_ids():
    """Every challenge id this request touches (URL, child object, query, body); False = unresolvable."""
    ids = []
    va = request.view_args or {}
    if "challenge_id" in va:
        ids.append(_int(va["challenge_id"]))
    for arg, model in CHILD.items():
        if arg in va:
            obj = model.query.filter_by(id=_int(va[arg])).first()
            ids.append(getattr(obj, "challenge_id", None) or False)
    body = request.get_json(silent=True) if request.is_json else request.form
    sources = [request.args] + (
        [body] if isinstance(body, dict) or hasattr(body, "getlist") else []
    )
    for src in sources:
        for key in ("challenge_id", "challenge"):
            if src.get(key) not in (None, ""):
                ids.append(_int(src.get(key)))
        for key in ("solution_id", "solution"):  # file upload for a solution
            if src.get(key) not in (None, ""):
                s = Solutions.query.filter_by(id=_int(src.get(key))).first()
                ids.append(s.challenge_id if s else False)
        if src.get("page_id") or src.get("page"):
            ids.append(False)  # authors never touch pages
    if request.endpoint == "api.topics_topic_list" and request.method == "DELETE":
        if request.args.get("type") != "challenge":
            return [False]
        t = ChallengeTopics.query.filter_by(
            id=_int(request.args.get("target_id"))
        ).first()
        ids.append(t.challenge_id if t else False)
    return ids


def _author_ok(user_id):
    ep, m = request.endpoint, request.method
    if ep == "api.challenges_challenge_list" and m == "GET":
        return (
            request.args.get("view") == "admin"
        )  # the player board stays a player request
    if ep in NO_OBJ or f"{ep}:{m}" in NO_OBJ:
        return True
    ids = _request_challenge_ids()
    return bool(ids) and set(ids) <= owned_ids(user_id)


def _support_ok():
    if request.endpoint != "api.users_user_public" or request.method != "PATCH":
        return True
    target = Users.query.filter_by(id=(request.view_args or {}).get("user_id")).first()
    if not target or target.type != "user" or role_of(target.id):
        return False  # never another staff member or an owner
    body = request.get_json(silent=True) or {}
    if not isinstance(body, dict) or not body.get("password"):
        return False
    # The admin edit form sends every field: keep only the password.
    only = {"password": body["password"]}
    request._cached_json = (only, only)
    return True


def is_staff_allowed():
    """True if the current staff user may use this endpoint+method (+object) right now."""
    role = _current_role()
    if not role or not _methods(role, request.endpoint, request.method):
        return False
    uid = get_current_user_attrs().id
    if role == "author":
        return _author_ok(uid)
    if role == "support":
        return _support_ok()
    if request.endpoint == "anticheat.index" and request.method == "POST":
        return request.form.get("action") == "case"
    return True


def staff_can(endpoint):
    """Jinja: show an admin nav link? Owners: always. Staff: if the role may GET it."""
    u = get_current_user_attrs() if authed() else None
    if u and u.type == "admin":
        return True
    role = _current_role()
    return bool(role) and _methods(role, endpoint, "GET")


def _gate():
    g.staff_ok = False
    g.pop(
        "staff_role", None
    )  # g can outlive a request when an app context is already pushed
    if not request.endpoint or not _current_role():
        return
    g.staff_ok = is_staff_allowed()
    # Denied /admin page: 403 instead of a login redirect. Denied API calls fall through to the
    # resource as an ordinary player request (admins_only answers 403 to JSON).
    if not g.staff_ok and request.blueprint == "admin":
        abort(403)


def _after(response):
    if not g.get("staff_ok"):
        return response
    uid, role = get_current_user_attrs().id, g.staff_role
    ep, m = request.endpoint, request.method
    data = response.get_json(silent=True) if response.is_json else None
    if (
        role == "author"
        and ep == "api.challenges_challenge_list"
        and isinstance(data, dict)
    ):
        if m == "GET" and isinstance(data.get("data"), list):
            mine = owned_ids(uid)
            data["data"] = [c for c in data["data"] if c.get("id") in mine]
            response.set_data(json.dumps(data))
        elif m == "POST" and data.get("success") and isinstance(data.get("data"), dict):
            db.session.add(
                ChallengeOwners(challenge_id=data["data"]["id"], user_id=uid)
            )
            db.session.commit()
    if m not in SAFE:
        va = request.view_args or {}
        obj = next(iter(va.values()), None)
        if (
            obj is None
            and isinstance(data, dict)
            and isinstance(data.get("data"), dict)
        ):
            obj = data["data"].get("id")
        db.session.add(
            StaffAudit(
                user_id=uid,
                role=role,
                method=m,
                endpoint=ep,
                object_id=None if obj is None else str(obj)[:64],
                status=response.status_code,
            )
        )
        db.session.commit()
    return response


def _author_context(context):
    """Authors never see other challenges' names: filter any `challenges` the admin views pass to a template
    (e.g. the id->name map challenges_detail renders for requirements). Runs inside every render_template
    (blinker is not installed, so no before_render_template signal)."""
    if not (g.get("staff_ok") and g.get("staff_role") == "author"):
        return
    chals = context.get("challenges")
    if chals is None or isinstance(chals, str):
        return
    mine = owned_ids(get_current_user_attrs().id)
    if isinstance(chals, dict):
        context["challenges"] = {k: v for k, v in chals.items() if k in mine}
    else:
        context["challenges"] = [c for c in chals if getattr(c, "id", None) in mine]


roles_bp = Blueprint("roles", __name__, template_folder="templates")


def _find_user(who):
    who = (who or "").strip()
    return (
        Users.query.filter((Users.name == who) | (Users.email == who)).first()
        if who
        else None
    )


@roles_bp.route("/admin/roles", methods=["GET", "POST"])
@admins_only
def page():
    msg = err = None
    if request.method == "POST":
        f = request.form
        a = f.get("action")
        if a == "add":
            u = _find_user(f.get("user"))
            if not u:
                err = "No such user."
            elif u.type == "admin":
                err = "Admins are owners and keep full access; they cannot get a role."
            elif f.get("role") not in ROLES:
                err = "Unknown role."
            else:
                db.session.merge(StaffRoles(user_id=u.id, role=f["role"]))
                db.session.commit()
                msg = f"{u.name} is now {f['role']}."
        elif a == "remove":
            StaffRoles.query.filter_by(user_id=_int(f.get("user_id"))).delete()
            db.session.commit()
            msg = "Role removed."
        elif a == "own":
            u, c = (
                _find_user(f.get("user")),
                Challenges.query.filter_by(id=_int(f.get("challenge_id"))).first(),
            )
            if not u or not c:
                err = "No such user or challenge."
            else:
                db.session.merge(ChallengeOwners(challenge_id=c.id, user_id=u.id))
                db.session.commit()
                msg = f"{c.name} now belongs to {u.name}."
        elif a == "unown":
            ChallengeOwners.query.filter_by(
                challenge_id=_int(f.get("challenge_id"))
            ).delete()
            db.session.commit()
            msg = "Owner removed."
    staff = (
        db.session.query(StaffRoles, Users)
        .join(Users, Users.id == StaffRoles.user_id)
        .order_by(Users.name)
        .all()
    )
    owners = (
        db.session.query(ChallengeOwners, Challenges, Users)
        .join(Challenges, Challenges.id == ChallengeOwners.challenge_id)
        .join(Users, Users.id == ChallengeOwners.user_id)
        .order_by(Challenges.id)
        .all()
    )
    audit = StaffAudit.query.order_by(StaffAudit.id.desc()).limit(200).all()
    names = dict(
        db.session.query(Users.id, Users.name)
        .filter(Users.id.in_({x.user_id for x in audit}))
        .all()
    )
    return render_template(
        "roles_admin.html",
        staff=staff,
        owners=owners,
        audit=audit,
        names=names,
        roles=ROLES,
        rules=RULES,
        msg=msg,
        err=err,
    )


def load(app):
    app.db.create_all()
    app.register_blueprint(roles_bp)
    app.before_request(_gate)
    app.after_request(_after)

    @app.teardown_request
    def _clear_staff(exc):
        if has_app_context():
            g.pop("staff_ok", None)
            g.pop("staff_role", None)

    app.jinja_env.globals["staff_can"] = staff_can
    orig_update = app.update_template_context

    def update_template_context(context):
        orig_update(context)
        _author_context(context)

    app.update_template_context = update_template_context
    app.jinja_env.globals["deectf_admin_links"].append(("roles.page", "Roles"))

    orig_listing = app.view_functions["admin.challenges_listing"]
    orig_view = app.view_functions["admin.view"]

    def challenges_listing(*a, **kw):
        if g.get("staff_ok") and g.staff_role == "author":
            mine = Challenges.query.filter(
                Challenges.id.in_(owned_ids(get_current_user_attrs().id))
            )
            rows = mine.order_by(Challenges.id.asc()).all()
            return render_template(
                "admin/challenges/challenges.html",
                challenges=rows,
                total=len(rows),
                q=None,
                field=None,
            )
        return orig_listing(*a, **kw)

    def admin_view(*a, **kw):
        if g.get("staff_ok"):
            return redirect(url_for(LANDING[g.staff_role]))
        return orig_view(*a, **kw)

    app.view_functions["admin.challenges_listing"] = challenges_listing
    app.view_functions["admin.view"] = admin_view

"""
twofa: TOTP two-factor auth + Google/GitHub/CTFtime social login. Admin -> DeeCTF -> Login & 2FA.

2FA is enforced without touching the login code: whenever a request ends (after_request) or starts
(before_request) with session["id"] set for a user who has 2FA but whose session is not marked
verified (session["twofa_uid"] != id), the session is demoted: id/hash removed, user id parked in
session["twofa_pending"], and the user is sent to /twofa/verify. That covers password login, the MLC
oauth, the preset admin, social login and the API (cookie sessions). API tokens are exempt: they can
only be created by a fully logged-in user.

Config: twofa_require_admins (False), twofa_allow_players (True),
        social_<google|github|ctftime>_id / _secret ("" = provider off).
"""

import hashlib
import json
import secrets
import time
from datetime import datetime
from urllib.parse import urlencode

import requests
from flask import (
    Blueprint,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from markupsafe import Markup
from sqlalchemy.exc import IntegrityError

from CTFd.cache import cache
from CTFd.models import Users, db
from CTFd.utils import email, get_config, set_config, validators
from CTFd.utils.config.visibility import registration_visible
from CTFd.utils.decorators import admins_only, authed_only, ratelimit
from CTFd.utils.logging import log
from CTFd.utils.security.auth import login_user
from CTFd.utils.user import authed, get_current_user, is_admin

from . import otp

bp = Blueprint("twofa", __name__, template_folder="templates")

MAX_FAILS, FAIL_WINDOW, PENDING_TTL = (
    10,
    600,
    600,
)  # per-user code failures / window (s); pending login lifetime
PROVIDERS = {
    "google": {
        "name": "Google",
        "auth": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "user": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email profile",
    },
    "github": {
        "name": "GitHub",
        "auth": "https://github.com/login/oauth/authorize",
        "token": "https://github.com/login/oauth/access_token",
        "user": "https://api.github.com/user",
        "scope": "read:user user:email",
    },
    "ctftime": {
        "name": "CTFtime",
        "auth": "https://oauth.ctftime.org/authorize",
        "token": "https://oauth.ctftime.org/token",
        "user": "https://oauth.ctftime.org/user",
        "scope": "profile:read team:read",
    },
}


class TwoFactor(db.Model):
    __tablename__ = "twofa_users"
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    secret = db.Column(db.String(64), nullable=False)
    enabled = db.Column(
        db.Boolean, default=False, nullable=False
    )  # False = enrolment started, not confirmed
    last_step = db.Column(db.BigInteger, default=0, nullable=False)  # replay guard
    recovery = db.Column(db.Text, default="[]")  # json list of sha256(code)
    created = db.Column(db.DateTime, default=datetime.utcnow)


class SocialIdentity(db.Model):
    __tablename__ = "twofa_social"
    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(16), nullable=False)
    subject = db.Column(db.String(128), nullable=False)
    user_id = db.Column(
        db.Integer, db.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    __table_args__ = (db.UniqueConstraint("provider", "subject"),)


# ---------------- helpers ----------------
def flag(key, default):
    v = get_config(key, default=default)
    return v if isinstance(v, bool) else str(v).lower() in ("1", "true", "y", "on")


def has_2fa(uid):
    v = cache.get(f"twofa_on_{uid}")
    if v is None:
        v = int(bool(TwoFactor.query.filter_by(user_id=uid, enabled=True).count()))
        cache.set(f"twofa_on_{uid}", v, timeout=3600)
    return bool(v)


def _changed(uid):
    cache.delete(f"twofa_on_{uid}")


def _hash(code):
    return hashlib.sha256(
        code.replace("-", "").replace(" ", "").lower().encode()
    ).hexdigest()


def new_recovery_codes(row):
    codes = [
        "-".join(secrets.token_hex(8)[i : i + 4] for i in range(0, 16, 4))
        for _ in range(10)
    ]
    row.recovery = json.dumps([_hash(c) for c in codes])
    return codes


def check_code(row, code):
    """TOTP or one-time recovery code -> 'totp' / 'recovery' / None. Commits on success."""
    step = otp.match(row.secret, code, row.last_step)
    if step:
        row.last_step = step
        db.session.commit()
        return "totp"
    hashes = json.loads(row.recovery or "[]")
    h = _hash(str(code))
    if h in hashes:
        hashes.remove(h)
        row.recovery = json.dumps(hashes)
        db.session.commit()
        return "recovery"
    return None


def too_many_fails(uid, failed=False):
    key = f"twofa_fail_{uid}"
    if failed:
        cache.set(key, int(cache.get(key) or 0) + 1, timeout=FAIL_WINDOW)
    return int(cache.get(key) or 0) >= MAX_FAILS


def providers_on():
    return [
        (p, v["name"])
        for p, v in PROVIDERS.items()
        if get_config(f"social_{p}_id") and get_config(f"social_{p}_secret")
    ]


def _token_request():
    return (
        bool(request.headers.get("Authorization")) and request.is_json
    )  # same test as CTFd's tokens() hook


def _needs_second_step():
    uid = session.get("id")
    return (
        uid
        and session.get("twofa_uid") != uid
        and not _token_request()
        and has_2fa(uid)
    )


def _demote():
    session["twofa_pending"] = session.pop("id")
    session["twofa_since"] = time.time()
    session.pop("hash", None)


def _verify_url(next_url=None):
    return (
        url_for("twofa.verify", next=next_url)
        if next_url and validators.is_safe_url(next_url)
        else url_for("twofa.verify")
    )


# ---------------- request hooks ----------------
def gate():
    if request.endpoint in ("views.themes", "views.themes_beta", "static"):
        return
    if _needs_second_step():
        _demote()
        if request.path.startswith("/api/"):
            return jsonify(
                success=False, errors=["Two-factor verification required"]
            ), 401
        return redirect(
            _verify_url(request.full_path if request.method == "GET" else None)
        )
    # admins must enrol when required (sent to enrolment, never locked out)
    if (
        authed()
        and flag("twofa_require_admins", False)
        and request.endpoint not in ("twofa.settings", "twofa.verify", "auth.logout")
        and not _token_request()
        and is_admin()
        and not has_2fa(session["id"])
    ):
        if request.path.startswith("/api/"):
            return jsonify(
                success=False,
                errors=["Admins must enable two-factor authentication first"],
            ), 403
        return redirect(url_for("twofa.settings", required=1))


def gate_after(response):
    if _needs_second_step():
        _demote()
        if response.status_code in (301, 302, 303):
            loc = response.headers.get("Location")
            return redirect(
                _verify_url(
                    loc if loc and not loc.endswith(url_for("twofa.verify")) else None
                )
            )
    return response


# ---------------- player pages ----------------
@bp.route("/twofa/verify", methods=["GET", "POST"])
@ratelimit(method="POST", limit=20, interval=300, key_prefix="twofa")
def verify():
    uid = session.get("twofa_pending")
    if not uid or time.time() - session.get("twofa_since", 0) > PENDING_TTL:
        session.pop("twofa_pending", None)
        return redirect(url_for("auth.login"))
    err = None
    if request.method == "POST":
        row = TwoFactor.query.filter_by(user_id=uid, enabled=True).first()
        user = Users.query.filter_by(id=uid).first()
        if not row or not user:
            session.pop("twofa_pending", None)
            return redirect(url_for("auth.login"))
        if too_many_fails(uid):
            err = "Too many wrong codes. Wait 10 minutes and try again."
        else:
            kind = check_code(row, request.form.get("code", "").strip())
            if kind:
                session.pop("twofa_pending", None)
                session.regenerate()
                login_user(user)
                session["twofa_uid"] = user.id
                log(
                    "logins",
                    "[{date}] {ip} - {name} passed 2FA ({kind})",
                    name=user.name,
                    kind=kind,
                )
                nxt = request.args.get("next")
                return redirect(
                    nxt
                    if nxt and validators.is_safe_url(nxt)
                    else url_for("challenges.listing")
                )
            too_many_fails(uid, failed=True)
            log("logins", "[{date}] {ip} - wrong 2FA code for {name}", name=user.name)
            err = "Wrong code."
    return render_template("twofa/verify.html", err=err)


@bp.route("/twofa", methods=["GET", "POST"])
@authed_only
def settings():
    user = get_current_user()
    allowed = user.type == "admin" or flag("twofa_allow_players", True)
    row = TwoFactor.query.filter_by(user_id=user.id).first()
    msg = err = codes = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "start" and allowed and not (row and row.enabled):
            if not row:
                row = TwoFactor(user_id=user.id, secret="")
                db.session.add(row)
            row.secret = otp.new_secret()
            db.session.commit()
        elif action == "confirm" and row and not row.enabled:
            step = otp.match(row.secret, request.form.get("code", ""))
            if step:
                row.enabled, row.last_step = True, step
                codes = new_recovery_codes(row)
                db.session.commit()
                _changed(user.id)
                session["twofa_uid"] = (
                    user.id
                )  # this session stays logged in; other sessions must verify
                msg = "Two-factor authentication is on. Save your recovery codes now: they are shown only once."
            else:
                err = "Wrong code. Check the time on your phone and try again."
        elif action == "disable" and row and row.enabled:
            if too_many_fails(user.id):
                err = "Too many wrong codes. Wait 10 minutes and try again."
            elif check_code(row, request.form.get("code", "").strip()):
                db.session.delete(row)
                db.session.commit()
                _changed(user.id)
                row, msg = None, "Two-factor authentication is off."
            else:
                too_many_fails(user.id, failed=True)
                err = "Wrong code."
    qr = uri = None
    if row and not row.enabled:
        uri = otp.uri(
            row.secret, user.email or user.name, get_config("ctf_name") or "DeeCTF"
        )
        try:
            qr = Markup(otp.qr_svg(uri))  # noqa: S704 - our own SVG of rects, no user text
        except ValueError:
            qr = None  # URI too long for the built-in encoder: manual entry still works
    left = len(json.loads(row.recovery or "[]")) if row and row.enabled else 0
    return render_template(
        "twofa/settings.html",
        row=row,
        allowed=allowed,
        qr=qr,
        uri=uri,
        codes=codes,
        left=left,
        msg=msg,
        err=err,
        required=request.args.get("required"),
        identities=SocialIdentity.query.filter_by(user_id=user.id).all(),
        providers=providers_on(),
        names=PROVIDERS,
    )


# ---------------- social login ----------------
@bp.route("/oauth2/<provider>/login")
def oauth_login(provider):
    p = PROVIDERS.get(provider)
    if not p or (provider, p["name"]) not in providers_on():
        abort(404)
    state = secrets.token_urlsafe(24)
    session["oauth2_state"] = f"{provider}:{state}"
    q = {
        "response_type": "code",
        "client_id": get_config(f"social_{provider}_id"),
        "redirect_uri": url_for(
            "twofa.oauth_callback", provider=provider, _external=True
        ),
        "scope": p["scope"],
        "state": state,
    }
    return redirect(p["auth"] + "?" + urlencode(q))


def _profile(provider, token):
    """-> (subject, name, email, email_verified)"""
    h = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    d = requests.get(PROVIDERS[provider]["user"], headers=h, timeout=5).json()
    if provider == "google":
        return (
            d["sub"],
            d.get("name") or d.get("email", "").split("@")[0],
            d.get("email"),
            bool(d.get("email_verified")),
        )
    if provider == "github":
        emails = requests.get(
            "https://api.github.com/user/emails", headers=h, timeout=5
        ).json()
        prim = next((e for e in emails if e.get("primary") and e.get("verified")), None)
        return (
            str(d["id"]),
            d.get("login") or d.get("name"),
            prim and prim["email"],
            bool(prim),
        )
    # ctftime: email (if any) is not known to be verified -> never used to take over an existing account
    return str(d["id"]), d.get("name"), d.get("email"), False


def _fail(message):
    log("logins", "[{date}] {ip} - social login failed: {m}", m=message)
    return render_template("twofa/oauth_error.html", err=message), 400


def _new_user(name, mail):
    from CTFd.registration import invite_only  # local import: avoids an import cycle

    if not registration_visible():
        return None, "Registration is closed."
    if invite_only():
        return (
            None,
            "Registration needs an invite code: register with the form first, then link this account from the Two-factor page.",
        )
    if not mail or not validators.validate_email(mail):
        return None, "The provider did not give us an email address."
    if Users.query.filter_by(email=mail.lower()).first():
        return (
            None,
            "An account with this email already exists: log in with your password, then link this provider from the Two-factor page.",
        )
    if (
        email.check_email_is_whitelisted(mail) is False
        or email.check_email_is_blacklisted(mail) is True
    ):
        return None, "Your email address is not from an allowed domain."
    limit = int(get_config("num_users", default=0) or 0)
    if limit and Users.query.filter_by(banned=False, hidden=False).count() >= limit:
        return None, f"Reached the maximum number of users ({limit})."
    name = (name or mail.split("@")[0])[:100].strip() or "player"
    if validators.validate_email(name):
        name = name.split("@")[0]
    while Users.query.filter_by(name=name).first():
        name = f"{name[:100]}-{secrets.token_hex(2)}"
    user = Users(name=name, email=mail.lower(), verified=True)
    db.session.add(user)
    db.session.commit()
    log(
        "registrations", "[{date}] {ip} - {name} registered via social login", name=name
    )
    return user, None


@bp.route("/oauth2/<provider>/callback")
@ratelimit(method="GET", limit=20, interval=60, key_prefix="oauth2")
def oauth_callback(provider):
    if (
        provider not in PROVIDERS
        or (provider, PROVIDERS[provider]["name"]) not in providers_on()
    ):
        abort(404)
    expected = session.pop("oauth2_state", "")
    state = request.args.get("state", "")
    if not state or not secrets.compare_digest(expected, f"{provider}:{state}"):
        return _fail("Login state mismatch (CSRF check failed). Please try again.")
    code = request.args.get("code")
    if not code:
        return _fail("The provider did not return an authorization code.")
    try:
        r = requests.post(
            PROVIDERS[provider]["token"],
            data={
                "code": code,
                "client_id": get_config(f"social_{provider}_id"),
                "client_secret": get_config(f"social_{provider}_secret"),
                "redirect_uri": url_for(
                    "twofa.oauth_callback", provider=provider, _external=True
                ),
                "grant_type": "authorization_code",
            },
            headers={"Accept": "application/json"},
            timeout=5,
        )
        token = r.json().get("access_token") if r.status_code == 200 else None
        if not token:
            return _fail("Could not get an access token from the provider.")
        subject, name, mail, verified = _profile(provider, token)
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return _fail("The provider gave an unexpected answer.")

    ident = SocialIdentity.query.filter_by(provider=provider, subject=subject).first()
    if authed():  # logged-in user linking a provider to their account
        if ident and ident.user_id != session["id"]:
            return _fail("This account is already linked to another user.")
        if not ident:
            db.session.add(
                SocialIdentity(
                    provider=provider, subject=subject, user_id=session["id"]
                )
            )
            db.session.commit()
        return redirect(url_for("twofa.settings"))
    user = Users.query.filter_by(id=ident.user_id).first() if ident else None
    if not user and mail and verified:
        user = Users.query.filter_by(email=mail.lower()).first()
    if not user:
        user, err = _new_user(name, mail)
        if err:
            return _fail(err)
    if not ident:
        try:
            db.session.add(
                SocialIdentity(provider=provider, subject=subject, user_id=user.id)
            )
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
    session.regenerate()
    login_user(
        user
    )  # the 2FA gate (after_request) turns this into a pending login if the user has 2FA
    log(
        "logins", "[{date}] {ip} - {name} logged in via {p}", name=user.name, p=provider
    )
    return redirect(url_for("challenges.listing"))


@bp.route("/twofa/unlink/<provider>", methods=["POST"])
@authed_only
def unlink(provider):
    SocialIdentity.query.filter_by(provider=provider, user_id=session["id"]).delete()
    db.session.commit()
    return redirect(url_for("twofa.settings"))


# ---------------- admin ----------------
@bp.route("/admin/twofa", methods=["GET", "POST"])
@admins_only
def admin():
    msg = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "settings":
            set_config("twofa_require_admins", bool(request.form.get("require_admins")))
            set_config("twofa_allow_players", bool(request.form.get("allow_players")))
            msg = "Saved."
        elif action == "provider" and request.form.get("provider") in PROVIDERS:
            p = request.form["provider"]
            set_config(f"social_{p}_id", request.form.get("client_id", "").strip())
            if (
                request.form.get("client_secret", "").strip()
                or not request.form.get("client_id", "").strip()
            ):
                set_config(
                    f"social_{p}_secret", request.form.get("client_secret", "").strip()
                )
            msg = f"{PROVIDERS[p]['name']} saved."
        elif action == "reset":
            uid = request.form.get("user_id", type=int)
            TwoFactor.query.filter_by(user_id=uid).delete()
            db.session.commit()
            _changed(uid)
            msg = "2FA reset: the user can log in with the password alone and enrol again."
    rows = (
        db.session.query(TwoFactor, Users)
        .join(Users, Users.id == TwoFactor.user_id)
        .filter(TwoFactor.enabled.is_(True))
        .all()
    )
    provs = [
        {
            "key": p,
            "name": v["name"],
            "client_id": get_config(f"social_{p}_id") or "",
            "has_secret": bool(get_config(f"social_{p}_secret")),
            "callback": url_for("twofa.oauth_callback", provider=p, _external=True),
        }
        for p, v in PROVIDERS.items()
    ]
    return render_template(
        "twofa/admin.html",
        msg=msg,
        rows=rows,
        provs=provs,
        require_admins=flag("twofa_require_admins", False),
        allow_players=flag("twofa_allow_players", True),
    )


def load(app):
    app.db.create_all()
    app.register_blueprint(bp)
    app.before_request(gate)
    app.after_request(gate_after)
    app.jinja_env.globals["deectf_social_providers"] = providers_on
    app.jinja_env.globals["deectf_admin_links"].append(("twofa.admin", "Login & 2FA"))
    app.jinja_env.globals["deectf_user_links"].append(
        ("twofa.settings", "Two-factor", True)
    )

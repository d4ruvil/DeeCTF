"""
certificates: printable A4-landscape certificate per team (user in users mode) after the event.
Admin -> DeeCTF -> Certificates turns it on (OFF by default). The browser's "Save as PDF" makes the PDF.
Rank and score come from get_standings (hidden/banned excluded); with tracks, rank is within the track.
/certificate/verify/<code> shows name, rank and event only; the code is an HMAC of the account id.
"""

import datetime
import hashlib
import hmac as _hmac
import re

from flask import Blueprint, abort, redirect, render_template, request, url_for

from CTFd.models import Teams, Users
from CTFd.utils import get_config, set_config
from CTFd.utils.decorators import admins_only, authed_only
from CTFd.utils.scores import get_standings
from CTFd.utils.security.signing import hmac
from CTFd.utils.user import get_current_team, get_current_user

DEFAULTS = {
    "cert_enabled": "0",
    "cert_title": "Certificate of Achievement",
    "cert_sig_name": "",
    "cert_sig_title": "",
    "cert_min_score": "0",
    "cert_wording": "rank",
    "cert_winner": "1",
}
bp = Blueprint("certificates", __name__, template_folder="templates")


def conf(key):
    v = get_config(key)
    return DEFAULTS[key] if v is None else str(v)


def _teams():
    return get_config("user_mode") != "users"


def code(aid):
    kind = "t" if _teams() else "u"
    return f"{kind}{aid}-" + hmac(f"cert:{kind}:{aid}", digest=hashlib.sha256)[:20]


def info(aid):
    """Certificate data for an account, or None if it does not qualify."""
    teams = _teams()
    acct = (Teams if teams else Users).query.get(aid)
    if not acct or acct.hidden or acct.banned or getattr(acct, "type", None) == "admin":
        return None
    standings = get_standings(bracket_id=acct.bracket_id)  # bracket_id None = everyone
    rank, score = next(
        ((i, s.score) for i, s in enumerate(standings, 1) if s.account_id == aid),
        (None, 0),
    )
    try:
        minimum = int(conf("cert_min_score"))
    except ValueError:
        minimum = 0
    if (score or 0) < minimum:
        return None
    end = get_config("end")
    date = (
        datetime.datetime.utcfromtimestamp(int(end))
        if end
        else datetime.datetime.utcnow()
    )
    return {
        "name": acct.name,
        "rank": rank,
        "total": len(standings),
        "score": int(score or 0),
        "track": acct.bracket.name if acct.bracket_id and acct.bracket else None,
        "members": [m.name for m in acct.members if not m.hidden and not m.banned]
        if teams
        else [],
        "winner": conf("cert_winner") == "1" and rank is not None and rank <= 3,
        "date": date.strftime("%d %B %Y"),
        "code": code(aid),
    }


def _render(certs):
    return render_template(
        "certificates/cert.html",
        certs=certs,
        title_text=conf("cert_title"),
        wording=conf("cert_wording"),
        sig_name=conf("cert_sig_name"),
        sig_title=conf("cert_sig_title"),
        event=get_config("ctf_name"),
        logo=get_config("ctf_logo"),
    )


@bp.route("/certificate")
@authed_only
def mine():
    acct = get_current_team() if _teams() else get_current_user()
    cert = info(acct.id) if acct and conf("cert_enabled") == "1" else None
    if not cert:
        why = (
            "Certificates are not available yet."
            if conf("cert_enabled") != "1"
            else ("Your account does not qualify for a certificate.")
        )
        return render_template("certificates/none.html", why=why)
    return _render([cert])


@bp.route("/certificate/verify/<string:c>")
def verify(c):
    m = re.fullmatch(r"([tu])(\d+)-[0-9a-f]{20}", c)
    if conf("cert_enabled") != "1" or not m or m.group(1) != ("t" if _teams() else "u"):
        abort(404)
    aid = int(m.group(2))
    if not _hmac.compare_digest(code(aid), c):
        abort(404)
    cert = info(aid)
    if not cert:
        abort(404)
    return render_template(
        "certificates/verify.html", cert=cert, event=get_config("ctf_name")
    )


@bp.route("/admin/certificates", methods=["GET", "POST"])
@admins_only
def admin():
    if request.method == "POST":
        f = request.form
        set_config("cert_enabled", "1" if f.get("enabled") else "0")
        set_config("cert_winner", "1" if f.get("winner") else "0")
        set_config(
            "cert_wording",
            "participation" if f.get("wording") == "participation" else "rank",
        )
        for k in ("cert_title", "cert_sig_name", "cert_sig_title"):
            set_config(k, (f.get(k) or "").strip()[:200])
        m = (f.get("cert_min_score") or "").strip()
        set_config("cert_min_score", m if m.isdigit() else "0")
        return redirect(url_for("certificates.admin", msg="Saved"))
    rows = [(s.account_id, s.name, s.score, s.bracket_name) for s in get_standings()]
    return render_template(
        "certificates/admin.html",
        c={k: conf(k) for k in DEFAULTS},
        rows=rows,
        msg=request.args.get("msg"),
    )


@bp.route("/admin/certificates/<int:aid>")
@admins_only
def admin_view(aid):
    cert = info(aid)
    if not cert:
        abort(404)
    return _render([cert])


@bp.route("/admin/certificates/all")
@admins_only
def admin_all():
    return _render([c for c in (info(s.account_id) for s in get_standings()) if c])


def load(app):
    app.register_blueprint(bp)
    app.jinja_env.globals["deectf_admin_links"].append(
        ("certificates.admin", "Certificates")
    )
    app.jinja_env.globals["deectf_user_links"].append(
        ("certificates.mine", "Certificate", True)
    )

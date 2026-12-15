"""
blood: first/second/third-blood bonus + announcements. Admin -> DeeCTF -> First blood. OFF by default.

The truth is the DB: after a commit that inserted or deleted solves, each touched challenge is rebuilt in a
fresh transaction that first locks the challenge row (SELECT ... FOR UPDATE), then takes the first 3 solves by
Solves.id from accounts that count on the scoreboard (not hidden/banned; users mode also skips admins).
Admin changes that move places (settings save, submission/user/team/award delete, hide/ban PATCH) trigger a
full rebuild from an after_request hook; rebuilds never announce.
Places are rows in `blood_awards` (unique per challenge+place); each with a bonus > 0 links an Awards row
("First blood: <chal>"), so the normal scoreboard counts it. Rebuilding is idempotent: rows that already match
are kept. Bonus = pct of the challenge's *initial* value (default; stable while dynamic challenges decay) or,
with blood_base=current, of the value the solver saw: the decay formula re-run with the number of earlier
counted solves (place - 1). Accounts hidden/banned later shift it, like the live value.
"""

import logging
import threading
from types import SimpleNamespace

import requests
from flask import Blueprint, current_app, redirect, render_template, request, url_for
from markupsafe import escape
from sqlalchemy import event, select
from sqlalchemy.orm import Session, object_session

from CTFd.cache import clear_standings
from CTFd.models import (
    Awards,
    Challenges,
    Configs,
    Notifications,
    Solves,
    Teams,
    Users,
    db,
)
from CTFd.plugins.dynamic_challenges import decay
from CTFd.utils import set_config
from CTFd.utils.decorators import admins_only

log = logging.getLogger("blood")
PLACES = ("First", "Second", "Third")
DEFAULTS = {
    "blood_enabled": "0",
    "blood_pct1": "30",
    "blood_pct2": "20",
    "blood_pct3": "10",
    "blood_announce_all": "0",
    "blood_notify": "0",
    "blood_discord": "",
    "blood_tg_token": "",
    "blood_tg_chat": "",
    "blood_base": "initial",
}
# admin endpoint:METHOD whose success can change who holds a place -> rebuild everything
REBUILD_ON = {
    "api.submissions_submission:DELETE",
    "api.users_user_public:DELETE",
    "api.teams_team_public:DELETE",
    "api.awards_award:DELETE",
}
ACCOUNT_PATCH = {"api.users_user_public", "api.teams_team_public"}


class BloodAwards(db.Model):
    __tablename__ = "blood_awards"
    __table_args__ = (db.UniqueConstraint("challenge_id", "place"),)
    id = db.Column(db.Integer, primary_key=True)
    challenge_id = db.Column(db.Integer, index=True)
    place = db.Column(db.Integer)
    solve_id = db.Column(db.Integer)
    award_id = db.Column(
        db.Integer, db.ForeignKey("awards.id", ondelete="CASCADE")
    )  # NULL when bonus is 0
    announced = db.Column(db.Boolean, default=False)


def _conf(s):
    rows = dict(
        s.execute(
            select(Configs.key, Configs.value).where(Configs.key.in_(DEFAULTS))
        ).all()
    )
    return {
        k: (rows.get(k) if rows.get(k) is not None else d) for k, d in DEFAULTS.items()
    }


def _on(v):
    return str(v).lower() in ("1", "true", "y", "on")


def _pct(v):
    try:
        return max(0, min(1000, int(v)))
    except (TypeError, ValueError):
        return 0


def _users_mode(s):
    return (
        s.execute(select(Configs.value).where(Configs.key == "user_mode")).scalar()
        == "users"
    )


def _eligible(s, cid, users):
    q = s.query(Solves).filter(Solves.challenge_id == cid)
    if users:
        q = q.join(Users, Users.id == Solves.user_id).filter(Users.type != "admin")
        acct = Users
    else:
        q = q.join(Teams, Teams.id == Solves.team_id)
        acct = Teams
    q = q.filter(acct.hidden.isnot(True), acct.banned.isnot(True))
    return q.order_by(Solves.id).limit(len(PLACES)).all()


def _name(s, solve, users):
    m = s.get(Users, solve.user_id) if users else s.get(Teams, solve.team_id)
    return m.name if m else "?"


def _base(chal, place, how):
    if (
        how != "current"
        or chal.function not in decay.DECAY_FUNCTIONS
        or not chal.initial
    ):
        return (
            chal.initial or chal.value or 0
        )  # dynamic: initial value, not the decayed one
    ns = SimpleNamespace(
        initial=chal.initial, minimum=chal.minimum or 0, decay=chal.decay or 0
    )  # f may write decay
    orig = decay.get_solve_count
    decay.get_solve_count = lambda c: place - 1  # no I/O in between: safe under gevent
    try:
        return decay.DECAY_FUNCTIONS[chal.function](ns)
    finally:
        decay.get_solve_count = orig


def recompute(cid, mode="rebuild", fresh=()):
    """Rebuild one challenge's places. mode: insert (fresh = new solve ids) | delete | rebuild.
    Returns announcement texts for fresh solves that got a place. Safe to call any number of times."""
    out, notes = [], []
    with Session(db.engine, expire_on_commit=False) as s, s.begin():
        # Serialise all workers on this challenge; reads after the lock see every committed solve.
        s.execute(select(Challenges.id).where(Challenges.id == cid).with_for_update())
        conf = _conf(s)
        on = _on(conf["blood_enabled"])
        if not on and mode != "rebuild":
            return out
        users = _users_mode(s)
        chal = s.get(Challenges, cid)
        want = {}
        if chal and on:
            for place, solve in enumerate(_eligible(s, cid, users), 1):
                base = _base(chal, place, conf["blood_base"])
                want[place] = (
                    solve,
                    round(base * _pct(conf[f"blood_pct{place}"]) / 100),
                )
        for b in s.query(BloodAwards).filter_by(challenge_id=cid).all():
            w = want.get(b.place)
            award = s.get(Awards, b.award_id) if b.award_id else None
            if w and b.solve_id == w[0].id and (award.value if award else 0) == w[1]:
                del want[b.place]
                continue
            s.delete(b)
            s.flush()
            if award:
                s.delete(award)
        s.flush()
        for place, (solve, value) in sorted(want.items()):
            award_id = None
            if value > 0:
                a = Awards(
                    user_id=solve.user_id,
                    team_id=solve.team_id,
                    value=value,
                    date=solve.date,
                    name=f"{PLACES[place - 1]} blood: {chal.name}"[:80],
                    category="Blood",
                    description=f"{PLACES[place - 1]} solver of {chal.name}",
                )
                s.add(a)
                s.flush()
                award_id = a.id
            s.add(
                BloodAwards(
                    challenge_id=cid,
                    place=place,
                    solve_id=solve.id,
                    award_id=award_id,
                    announced=mode != "insert",
                )
            )
        s.flush()
        if fresh:
            # Claim announcements under the lock: exactly one worker announces each place.
            for b in s.query(BloodAwards).filter(
                BloodAwards.challenge_id == cid,
                BloodAwards.solve_id.in_(fresh),
                BloodAwards.announced.is_(False),
            ):
                b.announced = True
                if b.place == 1 or _on(conf["blood_announce_all"]):
                    out.append(
                        f"🩸 {PLACES[b.place - 1]} blood on {chal.name} by {_name(s, s.get(Solves, b.solve_id), users)}"
                    )
            if out and _on(conf["blood_notify"]):
                notes = [
                    Notifications(
                        title="First blood" if "First" in t else "Blood", content=t
                    )
                    for t in out
                ]
                s.add_all(notes)
    clear_standings()
    if out:
        _announce(out, conf, notes)
    return out


def rebuild_all():
    with Session(db.engine) as s:
        ids = {i for (i,) in s.execute(select(Challenges.id))} | {
            i for (i,) in s.execute(select(BloodAwards.challenge_id))
        }
    for cid in sorted(ids):
        recompute(cid)


# ---------------------------------------------------------------- announcements
def send(text, conf):
    """Post to Discord/Telegram. Returns a list of errors (empty = all fine or nothing configured)."""
    errors = []
    targets = []
    if conf.get("blood_discord"):
        targets.append(("Discord", conf["blood_discord"], {"json": {"content": text}}))
    if conf.get("blood_tg_token") and conf.get("blood_tg_chat"):
        targets.append(
            (
                "Telegram",
                f"https://api.telegram.org/bot{conf['blood_tg_token']}/sendMessage",
                {"data": {"chat_id": conf["blood_tg_chat"], "text": text}},
            )
        )
    for name, url, kw in targets:
        try:
            r = requests.post(url, timeout=5, **kw)
            if r.status_code >= 300:
                errors.append(f"{name}: HTTP {r.status_code}")
        except requests.RequestException as e:
            errors.append(f"{name}: {type(e).__name__}")
    for e in errors:
        log.warning("blood announce failed: %s", e)
    return errors


def _announce(texts, conf, notes):
    for n in notes:
        try:
            current_app.events_manager.publish(
                type="notification",
                data={
                    "id": n.id,
                    "title": n.title,
                    "content": n.content,
                    "html": str(escape(n.content)),
                    "date": n.date.isoformat(),
                    "user_id": None,
                    "team_id": None,
                    "type": "toast",
                    "sound": True,
                },
            )
        except Exception:  # no app context etc.: the notification row still exists
            log.exception("blood notification publish failed")
    # gevent workers patch threading, so this is a greenlet: never blocks the solve.
    threading.Thread(target=lambda: [send(t, conf) for t in texts], daemon=True).start()


# ---------------------------------------------------------------- hooks
def _note(target, fresh):
    sess = object_session(target)
    if sess is not None and target.challenge_id:
        pending = sess.info.setdefault("blood", {})
        ids = pending.setdefault(target.challenge_id, set())
        if fresh:
            ids.add(target.id)


def _after_commit(sess):
    pending = sess.info.pop("blood", None)
    for cid, fresh in (pending or {}).items():
        try:
            recompute(cid, "insert" if fresh else "delete", fresh)
        except Exception:  # never break a solve
            log.exception("blood recompute failed for challenge %s", cid)


def _after_rollback(sess):
    sess.info.pop("blood", None)


# ---------------------------------------------------------------- admin page
bp = Blueprint("blood", __name__, template_folder="templates")


@bp.route("/admin/blood", methods=["GET", "POST"])
@admins_only
def page():
    msg = err = None
    if request.method == "POST":
        f, action = request.form, request.form.get("action")
        if action == "settings":
            set_config("blood_enabled", "1" if f.get("enabled") else "0")
            set_config("blood_announce_all", "1" if f.get("announce_all") else "0")
            set_config("blood_notify", "1" if f.get("notify") else "0")
            for i in (1, 2, 3):
                set_config(f"blood_pct{i}", str(_pct(f.get(f"pct{i}"))))
            url = (f.get("discord") or "").strip()
            if url and not url.startswith("https://"):
                err = "Discord webhook URL must start with https://"
            else:
                set_config("blood_discord", url)
            set_config("blood_tg_token", (f.get("tg_token") or "").strip())
            set_config("blood_tg_chat", (f.get("tg_chat") or "").strip())
            set_config(
                "blood_base", "current" if f.get("base") == "current" else "initial"
            )
            rebuild_all()
            msg = "Saved and applied to existing solves."
        elif action == "recalc":
            rebuild_all()
            msg = "All blood awards rebuilt"
        elif action == "test":
            with Session(db.engine) as s:
                conf = _conf(s)
            if not (
                conf["blood_discord"]
                or (conf["blood_tg_token"] and conf["blood_tg_chat"])
            ):
                err = "No Discord webhook or Telegram bot configured"
            else:
                errors = send("🩸 Test message from DeeCTF first blood", conf)
                err = "; ".join(errors) or None
                msg = None if errors else "Test message sent"
        if not err:
            return redirect(url_for("blood.page", msg=msg))
    with Session(db.engine) as s:
        conf = _conf(s)
        users = _users_mode(s)
        rows = []
        for b in s.query(BloodAwards).order_by(
            BloodAwards.challenge_id, BloodAwards.place
        ):
            chal, solve = s.get(Challenges, b.challenge_id), s.get(Solves, b.solve_id)
            award = s.get(Awards, b.award_id) if b.award_id else None
            rows.append(
                {
                    "chal": chal.name if chal else f"#{b.challenge_id}",
                    "place": PLACES[b.place - 1],
                    "who": _name(s, solve, users) if solve else "?",
                    "value": award.value if award else 0,
                }
            )
    return render_template(
        "blood/admin.html",
        conf=conf,
        on=_on,
        rows=rows,
        msg=msg or request.args.get("msg"),
        err=err,
    )


def _touches_flags():
    body = request.get_json(silent=True)
    return isinstance(body, dict) and bool({"hidden", "banned"} & set(body))


def _after_admin_change(response):
    """Rebuild after admin changes that can move places. Idempotent, never announces."""
    ep = f"{request.endpoint}:{request.method}"
    if response.status_code < 300 and (
        ep in REBUILD_ON
        or (
            request.method == "PATCH"
            and request.endpoint in ACCOUNT_PATCH
            and _touches_flags()
        )
    ):
        with Session(db.engine) as s:
            on = _on(_conf(s)["blood_enabled"]) or s.query(BloodAwards.id).first()
        if on:
            try:
                rebuild_all()
            except Exception:  # never break the admin action
                log.exception("blood rebuild failed")
    return response


def load(app):
    app.db.create_all()
    app.after_request(_after_admin_change)
    event.listen(Solves, "after_insert", lambda m, c, t: _note(t, True))
    event.listen(Solves, "after_delete", lambda m, c, t: _note(t, False))
    event.listen(Session, "after_commit", _after_commit)
    event.listen(Session, "after_rollback", _after_rollback)
    app.register_blueprint(bp)
    app.jinja_env.globals["deectf_admin_links"].append(("blood.page", "First blood"))

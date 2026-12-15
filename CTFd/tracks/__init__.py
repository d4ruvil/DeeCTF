"""
tracks: optional groups of teams (e.g. Beginner / Advanced) that each see their own challenges.
Managed at Admin -> Tracks. No track = a normal CTF where everyone sees everything.

A track named T is a Bracket T (scoreboard) + an Audience T + a Module T linked to that
audience; the Tracks page creates, renames and deletes the three together. A challenge put in
Module T is visible only to teams in track T; a challenge in no module is visible to all.

Who decides a team's track (config `tracks_mode`):
  choice  the team's own Bracket pick at registration (default)
  list    the admin's email list (config `tracks_list`, lines `email,track`): a team gets T only
          if EVERY member's email is listed with T; its bracket is then forced to T. Otherwise
          (unlisted member, mixed tracks) it gets no track: only challenges that are in no track.

Audiences whose names are not track names (e.g. "VIP") are never touched.
"""

import csv
import io
import logging

from flask import Blueprint, redirect, render_template, request, url_for
from sqlalchemy import event, func, select

from CTFd.cache import clear_accessible_module_ids, clear_challenges, clear_standings
from CTFd.models import (
    AudienceMembers,
    Audiences,
    Brackets,
    Challenges,
    Configs,
    ModuleAudienceAccess,
    Modules,
    Teams,
    Users,
    db,
)
from CTFd.utils import get_config, set_config
from CTFd.utils.decorators import admins_only

log = logging.getLogger("tracks")
am, aud, br = AudienceMembers.__table__, Audiences.__table__, Brackets.__table__
tm, us, cfg = Teams.__table__, Users.__table__, Configs.__table__


def parse_list(text):
    """'email,track' lines (header optional) -> {email: track}, both lowercased."""
    out = {}
    for row in csv.reader(io.StringIO(text or "")):
        if len(row) >= 2 and "@" in row[0] and row[1].strip():
            out[row[0].strip().lower()] = row[1].strip().lower()
    return out


def _config(conn, key):
    # Read with the flush's own connection: get_config() would query the session mid-flush.
    return conn.execute(select(cfg.c.value).where(cfg.c.key == key)).scalar()


def decide(mode, picked, emails, approved, tracks):
    """-> (track, None) or (None, why not). picked: the account's bracket name; emails: its members'
    lowercased emails (the user's own in users mode); tracks: lowercased track names."""
    if mode != "list":
        return (picked, None) if picked in tracks else (None, "no track picked")
    if not emails:
        return None, "team has no members yet"
    for e in emails:
        if e not in approved:
            return None, f"member {e} not on the list"
    got = sorted({approved[e] for e in emails})
    if len(got) > 1:
        return None, f"members on different tracks ({', '.join(got)})"
    if got[0] not in tracks:
        return None, f"track {got[0]} on the list does not exist"
    return got[0], None


def _users_mode(conn):
    return _config(conn, "user_mode") == "users"


def sync(conn, account_id, users):
    """Set a team's (or, in users mode, a user's) track audience and, in list mode, its bracket."""
    if not account_id:
        return
    owner, col = (us, am.c.user_id) if users else (tm, am.c.team_id)
    brackets = {
        r.name.strip().lower(): r.id for r in conn.execute(br.select()) if r.name
    }
    audiences = {
        r.name.strip().lower(): r.id for r in conn.execute(aud.select()) if r.name
    }
    managed = [a for n, a in audiences.items() if n in brackets]
    if managed:
        conn.execute(
            am.delete().where(col == account_id).where(am.c.audience_id.in_(managed))
        )
    clear_accessible_module_ids()

    current = conn.execute(
        select(owner.c.bracket_id).where(owner.c.id == account_id)
    ).scalar()
    mode = _config(conn, "tracks_mode")
    emails = []
    if mode == "list":
        member = us.c.id if users else us.c.team_id
        emails = [
            (e or "").strip().lower()
            for (e,) in conn.execute(select(us.c.email).where(member == account_id))
        ]
    picked = next((n for n, i in brackets.items() if i == current), None)
    track, why = decide(
        mode, picked, emails, parse_list(_config(conn, "tracks_list")), brackets
    )
    if not track:
        log.info("%s %s gets no track: %s", owner.name, account_id, why)
        return
    if current != brackets[track]:
        conn.execute(
            owner.update()
            .where(owner.c.id == account_id)
            .values(bracket_id=brackets[track])
        )
        clear_standings()
    if track in audiences:
        conn.execute(
            am.insert().values({"audience_id": audiences[track], col.name: account_id})
        )
    else:
        log.warning("track %r has no audience with that name", track)


def _changed(target, *attrs):
    state = db.inspect(target).attrs
    return any(getattr(state, a).history.has_changes() for a in attrs)


def _on_team(mapper, conn, target):
    if not _users_mode(conn):
        sync(conn, target.id, False)


def _on_team_update(mapper, conn, target):
    if _changed(target, "bracket_id") and not _users_mode(conn):
        sync(conn, target.id, False)


def _on_user(mapper, conn, target):
    if _users_mode(conn):
        sync(conn, target.id, True)
    else:
        sync(conn, target.team_id, False)


def _on_user_update(mapper, conn, target):
    if _users_mode(conn):
        if _changed(target, "bracket_id", "email"):
            sync(conn, target.id, True)
    elif _changed(target, "team_id", "email"):
        old = db.inspect(target).attrs.team_id.history.deleted
        for tid in {target.team_id, *(old or [])}:
            sync(conn, tid, False)


def backfill():
    with db.engine.begin() as conn:
        users = _users_mode(conn)
        for (aid,) in conn.execute(select((us if users else tm).c.id)):
            sync(conn, aid, users)
    clear_standings()
    clear_challenges()


def _without_track():
    """[(name, why)] for every team (user in users mode) that gets no track: 2-3 queries."""
    users, mode = get_config("user_mode") == "users", get_config("tracks_mode")
    approved = parse_list(get_config("tracks_list"))
    brackets = {b.id: b.name.strip().lower() for b in Brackets.query if b.name}
    model = Users if users else Teams
    q = db.session.query(model.id, model.name, model.bracket_id)
    if users:
        q = q.filter(Users.type != "admin")
    emails = {}
    if mode == "list":
        owner = Users.id if users else Users.team_id
        for aid, e in db.session.query(owner, Users.email).filter(owner.isnot(None)):
            emails.setdefault(aid, []).append((e or "").strip().lower())
    names, out = set(brackets.values()), []
    for a in q.order_by(model.id):
        track, why = decide(
            mode, brackets.get(a.bracket_id), emails.get(a.id, []), approved, names
        )
        if not track:
            out.append((a.name, why))
    return out


# ---------------------------------------------------------------- admin page
bp = Blueprint("tracks", __name__)


def _find(model, name):
    return model.query.filter(func.lower(model.name) == name.strip().lower()).all()


def _track_rows():
    rows = []
    for b in Brackets.query.order_by(Brackets.id):
        mods = _find(Modules, b.name)
        rows.append(
            {
                "name": b.name,
                "teams": (Users if get_config("user_mode") == "users" else Teams)
                .query.filter_by(bracket_id=b.id)
                .count(),
                "challenges": Challenges.query.filter(
                    Challenges.module_id.in_([m.id for m in mods])
                ).count()
                if mods
                else 0,
                "complete": bool(mods and _find(Audiences, b.name)),
            }
        )
    return rows


def _rename_in_list(old, new):
    text = get_config("tracks_list") or ""
    lines = [
        f"{e},{new if t == old.lower() else t}" for e, t in parse_list(text).items()
    ]
    set_config("tracks_list", "\n".join(lines))


@bp.route("/admin/tracks", methods=["GET", "POST"])
@admins_only
def page():
    msg, err = None, None
    if request.method == "POST":
        f, action = request.form, request.form.get("action")
        name = (f.get("name") or "").strip()[:80]
        if action == "add":
            if not name or "," in name:
                err = "Track name is empty or has a comma"
            elif (
                _find(Brackets, name) or _find(Audiences, name) or _find(Modules, name)
            ):
                err = f"A bracket, audience or module named {name!r} already exists"
            else:
                a, m = Audiences(name=name), Modules(name=name)
                user_mode = "teams" if get_config("user_mode") == "teams" else "users"
                db.session.add_all([Brackets(name=name, type=user_mode), a, m])
                db.session.flush()
                db.session.add(ModuleAudienceAccess(module_id=m.id, audience_id=a.id))
                db.session.commit()
                msg = f"Track {name} added"
        elif action == "rename":
            new = (f.get("new") or "").strip()[:80]
            if not new or "," in new:
                err = "New name is empty or has a comma"
            elif new.lower() != name.lower() and _find(Brackets, new):
                err = f"Track {new!r} already exists"
            else:
                for model in (Brackets, Audiences, Modules):
                    for row in _find(model, name):
                        row.name = new
                db.session.commit()
                _rename_in_list(name, new)
                msg = f"Track {name} renamed to {new}"
        elif action == "delete":
            mods = _find(Modules, name)
            n = (
                Challenges.query.filter(
                    Challenges.module_id.in_([m.id for m in mods])
                ).count()
                if mods
                else 0
            )
            if n:
                err = f"Track {name} still has {n} challenge(s): move them to another track or delete them first"
            else:
                for model in (Modules, Audiences, Brackets):
                    for row in _find(model, name):
                        db.session.delete(row)
                db.session.commit()
                msg = f"Track {name} deleted"
        elif action == "settings":
            set_config("tracks_mode", "list" if f.get("mode") == "list" else "choice")
            set_config("tracks_list", f.get("list") or "")
            msg = "Saved"
        backfill()
        if not err:
            return redirect(url_for("tracks.page", msg=msg))
    approved = parse_list(get_config("tracks_list"))
    rows = _track_rows()
    names = {r["name"].lower() for r in rows}
    without = _without_track() if rows else []
    per_track = {}
    for t in approved.values():
        per_track[t] = per_track.get(t, 0) + 1
    return render_template(
        "admin/tracks.html",
        rows=rows,
        mode=get_config("tracks_mode") or "choice",
        list_text=get_config("tracks_list") or "",
        per_track=per_track,
        without=without[:200],
        without_count=len(without),
        who="Users" if get_config("user_mode") == "users" else "Teams",
        unknown=sorted(t for t in per_track if t not in names),
        msg=msg or request.args.get("msg"),
        err=err,
    )


def load(app):
    event.listen(Teams, "after_insert", _on_team)
    event.listen(Teams, "after_update", _on_team_update)
    event.listen(Users, "after_insert", _on_user)
    event.listen(Users, "after_update", _on_user_update)
    app.register_blueprint(bp)
    with app.app_context():
        try:
            backfill()
        except Exception as e:  # fresh DB before setup etc.
            log.warning("tracks backfill skipped: %s", e)

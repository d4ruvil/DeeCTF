# Start-of-event load benchmark (in-process). Seeds t_ops_* users/teams/challenges/solves in the
# real DB, times the hot endpoints and counts SQL queries, then deletes everything it created.
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/ops/bench.py [teams] [samples]
import random
import statistics
import sys
import time
from datetime import datetime

from sqlalchemy import event

from CTFd import create_app
from CTFd.cache import clear_challenges, clear_standings
from CTFd.utils.crypto import hash_password

P = "t_ops_"


def make_app():
    """create_app(), tolerating sibling DeeCTF packages that are half-built (no load() yet)."""
    import importlib

    import CTFd

    for name in CTFd.DEECTF_FEATURES:
        try:
            m = importlib.import_module("CTFd." + name)
        except Exception:  # noqa: BLE001
            continue
        if not hasattr(m, "load"):
            m.load = lambda app: None
    return create_app()


def seed(db, n_teams, n_chals=20, per_user=4):
    from CTFd.models import (
        Brackets,
        Challenges,
        Flags,
        Solves,
        Submissions,
        Tags,
        Teams,
        Users,
    )

    pw = hash_password("t_ops_pw")
    tb = Brackets.query.filter_by(type="teams").first()
    ub = Brackets.query.filter_by(type="users").first()
    now = datetime.utcnow()
    cids = []
    for i in range(n_chals):
        c = db.session.execute(
            Challenges.__table__.insert().values(
                name=f"{P}chal{i}",
                description="x",
                value=100,
                category=f"{P}cat{i % 4}",
                type="standard",
                state="visible",
            )
        ).inserted_primary_key[0]
        db.session.execute(
            Flags.__table__.insert().values(
                challenge_id=c, type="static", content=f"{P}flag{i}"
            )
        )
        db.session.execute(
            Tags.__table__.insert().values(challenge_id=c, value=f"{P}tag")
        )
        cids.append(c)
    users = []
    for t in range(n_teams):
        tid = db.session.execute(
            Teams.__table__.insert().values(
                name=f"{P}team{t}",
                email=f"{P}team{t}@x.invalid",
                password=pw,
                hidden=False,
                banned=False,
                created=now,
                bracket_id=tb and tb.id,
            )
        ).inserted_primary_key[0]
        for k in range(2):
            uid = db.session.execute(
                Users.__table__.insert().values(
                    name=f"{P}user{t}_{k}",
                    email=f"{P}user{t}_{k}@x.invalid",
                    password=pw,
                    type="user",
                    verified=True,
                    hidden=False,
                    banned=False,
                    team_id=tid,
                    created=now,
                    bracket_id=ub and ub.id,
                )
            ).inserted_primary_key[0]
            users.append((uid, tid))
        db.session.execute(
            Teams.__table__.update()
            .where(Teams.id == tid)
            .values(captain_id=users[-2][0])
        )
    rnd = random.Random(1)
    done = set()
    for uid, tid in users:
        for c in rnd.sample(cids, per_user):
            if (tid, c) in done:
                continue
            done.add((tid, c))
            sid = db.session.execute(
                Submissions.__table__.insert().values(
                    challenge_id=c,
                    user_id=uid,
                    team_id=tid,
                    ip="10.0.0.1",
                    provided="x",
                    type="correct",
                    date=now,
                )
            ).inserted_primary_key[0]
            db.session.execute(
                Solves.__table__.insert().values(
                    id=sid, challenge_id=c, user_id=uid, team_id=tid
                )
            )
    db.session.commit()
    return users, cids


def cleanup(db):
    from CTFd.models import Awards, Challenges, Teams, Tracking, Users

    uids = [u.id for u in Users.query.filter(Users.name.like(P + "%"))]
    tids = [t.id for t in Teams.query.filter(Teams.name.like(P + "%"))]
    cids = [c.id for c in Challenges.query.filter(Challenges.name.like(P + "%"))]
    for model, col, ids in (
        (Awards, Awards.user_id, uids),
        (Tracking, Tracking.user_id, uids),
    ):
        if ids:
            model.query.filter(col.in_(ids)).delete(synchronize_session=False)
    sub = db.Table("submissions", db.metadata, autoload_with=db.engine)
    if uids:
        db.session.execute(
            db.text("DELETE FROM solves WHERE user_id IN :i").bindparams(
                db.bindparam("i", expanding=True)
            ),
            {"i": uids},
        )
        db.session.execute(sub.delete().where(sub.c.user_id.in_(uids)))
    from CTFd.models import Flags, Tags

    Flags.query.filter(Flags.content.like(P + "%")).delete(synchronize_session=False)
    Tags.query.filter(Tags.value.like(P + "%")).delete(synchronize_session=False)
    for c in Challenges.query.filter(Challenges.id.in_(cids)):
        db.session.delete(c)
    Users.query.filter(Users.id.in_(uids)).update(
        {"team_id": None}, synchronize_session=False
    )
    if tids:
        Teams.query.filter(Teams.id.in_(tids)).update(
            {"captain_id": None}, synchronize_session=False
        )
    Users.query.filter(Users.id.in_(uids)).delete(synchronize_session=False)
    Teams.query.filter(Teams.id.in_(tids)).delete(synchronize_session=False)
    db.session.commit()
    clear_standings()
    clear_challenges()


def run(app, users, cids, samples):
    from CTFd.models import db

    counter = {"n": 0}
    event.listen(
        db.engine,
        "before_cursor_execute",
        lambda *a: counter.__setitem__("n", counter["n"] + 1),
    )

    def hit(c, method, url, **kw):
        counter["n"] = 0
        t = time.perf_counter()
        r = getattr(c, method)(url, **kw)
        return (time.perf_counter() - t) * 1000, counter["n"], r.status_code

    rows = {}
    picks = random.Random(2).sample(users, samples)
    for phase in ("cold", "warm"):
        for i, (uid, _) in enumerate(picks):
            if (
                phase == "cold"
            ):  # cold = right after a solve: what the attempt path invalidates
                clear_standings()
                clear_challenges(listing=False)
            c = app.test_client()
            ip = {"REMOTE_ADDR": f"10.9.{i // 250}.{i % 250 + 1}"}
            name = (
                f"{P}user"
                + str(users.index((uid, _)) // 2)
                + "_"
                + str(users.index((uid, _)) % 2)
            )
            c.get("/login", environ_base=ip)
            with c.session_transaction() as s:
                nonce = s.get("nonce")
            tests = [
                (
                    "login",
                    "post",
                    "/login",
                    {"data": {"name": name, "password": "t_ops_pw", "nonce": nonce}},
                ),
                ("/challenges page", "get", "/challenges", {}),
                ("/api/v1/challenges", "get", "/api/v1/challenges", {}),
                (
                    "challenge detail",
                    "get",
                    f"/api/v1/challenges/{random.choice(cids)}",
                    {},
                ),
                ("/api/v1/scoreboard", "get", "/api/v1/scoreboard", {}),
                ("/api/v1/scoreboard/top/10", "get", "/api/v1/scoreboard/top/10", {}),
                ("/scoreboard page", "get", "/scoreboard", {}),
                (
                    "instance request (cheap path)",
                    "post",
                    "/api/v1/containers/request",
                    {"json": {"challenge_id": cids[0]}},
                ),
            ]
            for label, method, url, kw in tests:
                kw.setdefault("environ_base", ip)
                if method == "post" and url != "/login":
                    with c.session_transaction() as s:
                        kw["headers"] = {"CSRF-Token": s.get("nonce")}
                ms, q, st = hit(c, method, url, **kw)
                rows.setdefault((phase, label), []).append((ms, q, st))
    print(
        f"{'phase':5} {'endpoint':32} {'p50 ms':>7} {'max ms':>7} {'queries':>7}  status"
    )
    for (phase, label), v in rows.items():
        ms = [x[0] for x in v]
        print(
            f"{phase:5} {label:32} {statistics.median(ms):7.1f} {max(ms):7.1f} "
            f"{statistics.median([x[1] for x in v]):7.0f}  {sorted({x[2] for x in v})}"
        )


if __name__ == "__main__":
    n_teams = int(sys.argv[1]) if len(sys.argv) > 1 else 100
    samples = int(sys.argv[2]) if len(sys.argv) > 2 else 15
    app = make_app()
    app.config.update(SESSION_COOKIE_SECURE=False, RATELIMIT_DISABLE=True)
    with app.app_context():
        from CTFd.models import db

        cleanup(db)
        try:
            users, cids = seed(db, n_teams)
            clear_standings()
            clear_challenges()
            print(
                f"seeded {len(users)} users / {n_teams} teams / {len(cids)} challenges"
            )
            run(app, users, cids, samples)
        finally:
            db.session.rollback()
            cleanup(db)
            print("cleaned up")

# Self-check for first blood against a throwaway SQLite DB. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/blood/selfcheck.py
import os
import tempfile
import time
from unittest import mock

os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ.pop("REDIS_URL", None)

from CTFd import create_app  # noqa: E402
from CTFd.config import TestingConfig  # noqa: E402


class C(TestingConfig):
    SQLALCHEMY_DATABASE_URI = os.environ["DATABASE_URL"]
    CACHE_TYPE = "simple"
    SAFE_MODE = False


app = create_app(C)
with app.app_context():
    from CTFd.blood import BloodAwards, send
    from CTFd.models import Awards, Challenges, Notifications, Solves, Teams, Users, db
    from CTFd.plugins.dynamic_challenges import DynamicChallenge
    from CTFd.utils import set_config
    from CTFd.utils.scores import get_standings
    from CTFd.utils.security.signing import hmac

    set_config("user_mode", "teams")
    set_config("setup", True)
    admin = Users(
        name="admin", email="admin@x.x", password="p", type="admin", hidden=True
    )
    db.session.add(admin)
    db.session.commit()
    client = app.test_client()
    with client.session_transaction() as s:
        s["id"], s["hash"], s["nonce"] = admin.id, hmac(admin.password), "n"

    def post(**form):
        r = client.post("/admin/blood", data=dict(form, nonce="n"))
        assert r.status_code in (200, 302), r.status_code
        db.session.expire_all()
        return r

    teams = []
    for i in range(5):
        u = Users(name=f"t_blood_u{i}", email=f"u{i}@x.x", password="p")
        t = Teams(
            name=f"t_blood_t{i}",
            email=f"t{i}@x.x",
            password="p",
            hidden=(i == 0),
            banned=(i == 4),
        )
        db.session.add_all([u, t])
        db.session.commit()
        u.team_id = t.id
        db.session.commit()
        teams.append((u.id, t.id))
    chal = Challenges(name="t_blood_c", category="x", description="x", value=100)
    dyn = DynamicChallenge(
        name="t_blood_d",
        category="x",
        description="x",
        value=50,
        initial=500,
        minimum=50,
        decay=5,
    )
    db.session.add_all([chal, dyn])
    db.session.commit()

    def solve(c, i):
        uid, tid = teams[i]
        db.session.add(
            Solves(
                challenge_id=c.id, user_id=uid, team_id=tid, ip="1.1.1.1", provided="f"
            )
        )
        db.session.commit()

    def awards(c):
        return sorted(
            (a.value, a.team_id)
            for a in Awards.query.filter(Awards.name.like(f"%{c.name}"))
        )

    # ---- off by default: nothing created
    solve(chal, 1)
    assert not Awards.query.count() and not BloodAwards.query.count()
    Solves.query.delete()
    db.session.commit()

    # ---- on: hidden team 0 and banned team 4 do not count
    assert client.get("/admin/blood").status_code == 200
    post(
        action="settings",
        enabled="y",
        pct1="30",
        pct2="20",
        pct3="10",
        notify="y",
        discord="https://discord.example/hook",
        tg_token="tok",
        tg_chat="42",
    )
    calls = []  # requests.post is mocked for the whole run: never post for real
    mock.patch(
        "CTFd.blood.requests.post",
        side_effect=lambda url, **kw: (
            calls.append((url, kw)) or mock.Mock(status_code=204)
        ),
    ).start()
    if True:
        for i in (0, 4, 1, 2, 3):
            solve(chal, i)
        for _ in range(50):
            if calls:
                break
            time.sleep(0.05)
        tids = [t for _, t in teams]
        assert awards(chal) == sorted([(30, tids[1]), (20, tids[2]), (10, tids[3])]), (
            awards(chal)
        )
        assert (
            Awards.query.filter_by(name="First blood: t_blood_c").one().team_id
            == tids[1]
        )
        # one announcement (2nd/3rd off), to Discord + Telegram
        assert len(calls) == 2, calls
        assert (
            calls[0][1]["json"]["content"]
            == "🩸 First blood on t_blood_c by t_blood_t1"
        ), calls
        assert (
            calls[1][0] == "https://api.telegram.org/bottok/sendMessage"
            and calls[1][1]["data"]["chat_id"] == "42"
        )
        assert (
            Notifications.query.filter_by(
                content="🩸 First blood on t_blood_c by t_blood_t1"
            ).count()
            == 1
        )
        # test button
        calls.clear()
        assert (
            b"Test message sent"
            in client.post(
                "/admin/blood",
                data={"nonce": "n", "action": "test"},
                follow_redirects=True,
            ).data
        )
        assert len(calls) == 2
    with mock.patch(
        "CTFd.blood.requests.post", side_effect=__import__("requests").Timeout()
    ):
        assert send("x", {"blood_discord": "https://d"}) == ["Discord: Timeout"]

    # ---- scoreboard counts the bonus
    standings = {s.account_id: s.score for s in get_standings()}
    assert standings[tids[1]] == 130 and standings[tids[3]] == 110, standings

    # ---- dynamic challenge: bonus from the initial value
    solve(dyn, 2)
    assert awards(dyn) == [(150, tids[2])], awards(dyn)

    # ---- deleting the first solve moves everyone up; recalc is idempotent
    s1 = Solves.query.filter_by(challenge_id=chal.id, team_id=tids[1]).one()
    db.session.delete(s1)
    db.session.commit()
    assert awards(chal) == sorted([(30, tids[2]), (20, tids[3])]), awards(chal)
    ids = sorted(a.id for a in Awards.query)
    post(action="recalc")
    post(action="recalc")
    assert sorted(a.id for a in Awards.query) == ids, (
        "recalculate must keep matching awards"
    )
    assert b"t_blood_t2" in client.get("/admin/blood").data

    # ---- admin changes rebuild automatically, never announce
    calls.clear()
    notes = Notifications.query.count()
    H = {"CSRF-Token": "n"}

    def api(method, url, **kw):
        r = getattr(client, method)(url, headers=H, **({"json": {}} | kw))
        assert r.status_code == 200, (method, url, r.status_code, r.data[:200])
        db.session.add_all(
            [chal, dyn, admin]
        )  # the request's commit expired and detached them
        db.session.expire_all()

    solve(chal, 1)  # t1 solves again: third
    assert awards(chal) == sorted([(30, tids[2]), (20, tids[3]), (10, tids[1])]), (
        awards(chal)
    )
    api(
        "patch", f"/api/v1/teams/{tids[2]}", json={"banned": True}
    )  # ban -> t3 first, t1 second
    assert awards(chal) == sorted([(30, tids[3]), (20, tids[1])]), awards(chal)
    api("patch", f"/api/v1/teams/{tids[2]}", json={"banned": False})
    assert awards(chal) == sorted([(30, tids[2]), (20, tids[3]), (10, tids[1])]), (
        awards(chal)
    )
    sid = Solves.query.filter_by(challenge_id=chal.id, team_id=tids[2]).one().id
    api("delete", f"/api/v1/submissions/{sid}")
    assert awards(chal) == sorted([(30, tids[3]), (20, tids[1])]), awards(chal)
    aid = Awards.query.filter_by(name="First blood: t_blood_c").one().id
    api(
        "delete", f"/api/v1/awards/{aid}"
    )  # deleting a blood award: the place is rebuilt
    assert awards(chal) == sorted([(30, tids[3]), (20, tids[1])]), awards(chal)
    api(
        "delete", f"/api/v1/teams/{tids[3]}"
    )  # team delete (bulk query deletes) -> t1 first
    assert awards(chal) == [(30, tids[1])], awards(chal)
    time.sleep(0.2)
    assert not calls and Notifications.query.count() == notes, (
        "rebuilds must never announce"
    )

    # ---- saving settings applies them (no Recalculate needed); disabling removes all
    post(action="settings", pct1="50", pct2="0", pct3="0")  # unchecked "enabled" -> off
    assert not Awards.query.count() and not BloodAwards.query.count()
    solve(chal, 2)
    assert not Awards.query.count(), "off: no new awards"
    post(action="settings", enabled="y", pct1="50", pct2="0", pct3="0")
    assert awards(chal) == [(50, tids[1])], awards(chal)
    assert (
        BloodAwards.query.filter_by(challenge_id=chal.id).count() == 2
    )  # places kept, 0-bonus ones without award

    # ---- bonus on the current value at solve time (dynamic: decayed by earlier solves)
    post(
        action="settings", enabled="y", pct1="30", pct2="20", pct3="10", base="current"
    )
    solve(dyn, 1)
    assert awards(dyn) == sorted([(150, tids[2]), (100, tids[1])]), awards(
        dyn
    )  # 2nd solver still saw 500
    Solves.query.filter_by(challenge_id=dyn.id).delete()  # bulk: no ORM event
    db.session.commit()
    for i in (2, 1):
        solve(dyn, i)
    db.session.add(
        Solves(
            challenge_id=dyn.id,
            user_id=teams[0][0],
            team_id=tids[0],
            ip="1.1.1.1",
            provided="f",
        )
    )
    db.session.commit()  # hidden team: no place
    Teams.query.get(tids[0]).hidden = False
    db.session.commit()
    post(action="recalc")  # manual fallback still there
    # 3rd counted solve saw ceil(500 - 450/25 * 1) = 482 -> 10% = 48
    assert awards(dyn) == sorted([(150, tids[2]), (100, tids[1]), (48, tids[0])]), (
        awards(dyn)
    )
    post(action="settings", enabled="y", pct1="30", pct2="20", pct3="10")
    assert awards(dyn) == sorted([(150, tids[2]), (100, tids[1]), (50, tids[0])]), (
        awards(dyn)
    )
    post(action="settings")
    assert not Awards.query.count() and not BloodAwards.query.count()

    # ---- users mode: admins and hidden users skipped
    set_config("user_mode", "users")
    Solves.query.delete()
    db.session.commit()
    post(action="settings", enabled="y", pct1="30", pct2="20", pct3="10")
    db.session.add(
        Solves(challenge_id=chal.id, user_id=admin.id, ip="1.1.1.1", provided="f")
    )
    db.session.commit()
    Users.query.get(teams[3][0]).hidden = True
    db.session.commit()
    for i in (3, 2):
        uid = teams[i][0]
        db.session.add(
            Solves(challenge_id=chal.id, user_id=uid, ip="1.1.1.1", provided="f")
        )
        db.session.commit()
    assert [(a.value, a.user_id) for a in Awards.query] == [(30, teams[2][0])], [
        (a.value, a.user_id) for a in Awards.query
    ]
    print("ALL OK")

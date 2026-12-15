# Self-check for the tracks feature against a throwaway SQLite DB. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/tracks/selfcheck.py
import os
import tempfile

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
    from CTFd.models import (
        AudienceMembers,
        Audiences,
        Brackets,
        Challenges,
        Modules,
        Teams,
        Users,
        db,
    )
    from CTFd.tracks import _without_track
    from CTFd.utils import get_config, set_config

    set_config("user_mode", "teams")
    set_config("setup", True)
    admin = Users(name="admin", email="admin@x.x", password="p", type="admin")
    db.session.add(admin)
    db.session.commit()
    admin_id = admin.id

    # ---- admin page: add / rename / delete
    client = app.test_client()
    with client.session_transaction() as s:
        from CTFd.utils.security.signing import hmac

        s["id"], s["hash"], s["nonce"] = admin_id, hmac(admin.password), "n"

    def post(**form):
        r = client.post("/admin/tracks", data=dict(form, nonce="n"))
        assert r.status_code in (200, 302), r.status_code
        db.session.expire_all()
        return r

    r = client.get("/admin/tracks")
    assert r.status_code == 200, (
        r.status_code,
        r.headers.get("Location"),
        r.data[:300],
    )
    for n in ("Student", "Pro", "LEA", "Temp"):
        post(action="add", name=n)
    assert b"already exists" in post(action="add", name="student").data
    post(action="rename", name="Pro", new="Professional")
    assert {m.name for m in Modules.query} == {"Student", "Professional", "LEA", "Temp"}
    post(action="delete", name="Temp")
    assert (
        not Brackets.query.filter_by(name="Temp").count()
        and not Audiences.query.filter_by(name="Temp").count()
    )
    mod = Modules.query.filter_by(name="LEA").first()
    db.session.add(
        Challenges(name="c", category="x", description="x", value=1, module_id=mod.id)
    )
    db.session.commit()
    assert b"still has 1 challenge" in post(action="delete", name="LEA").data
    assert b"<b>LEA</b>" in client.get("/admin/tracks").data

    S, P, L = (
        Brackets.query.filter_by(name=n).first()
        for n in ("Student", "Professional", "LEA")
    )
    vip = Audiences(name="VIP")
    db.session.add(vip)
    db.session.commit()

    def user(email):
        u = Users(name=email, email=email, password="p")
        db.session.add(u)
        db.session.commit()
        return u

    def team(name, bracket, *members):
        t = Teams(
            name=name,
            email=name + "@t.t",
            password="p",
            bracket_id=bracket and bracket.id,
        )
        db.session.add(t)
        db.session.commit()
        for m in members:  # same order as CTFd: team created, then members join
            m.team_id = t.id
            db.session.commit()
        db.session.expire_all()
        return t

    def tracks(t):
        return sorted(
            m.audience.name for m in AudienceMembers.query.filter_by(team_id=t.id)
        )

    # ---- choice mode (default): the team's own bracket pick
    c1 = team("c1", P, user("c1@x.x"))
    assert tracks(c1) == ["Professional"], tracks(c1)

    # ---- list mode
    post(
        action="settings",
        mode="list",
        list="Email,Track\nd2@college.edu,Student\ns2@college.edu,student\n"
        "lea1@gov.in,LEA\nlea2@gov.in,LEA\nc1@x.x,Pro\n",
    )
    post(action="rename", name="Professional", new="Pro")  # list follows the rename
    assert "c1@x.x,pro" in get_config("tracks_list"), get_config("tracks_list")
    c1 = Teams.query.get(c1.id)
    assert tracks(c1) == ["Pro"], tracks(c1)
    P = Brackets.query.filter_by(name="Pro").first()

    d2, s2, l1, l2, x = (
        user(e)
        for e in (
            "D2@college.edu",
            "s2@college.edu",
            "lea1@gov.in",
            "lea2@gov.in",
            "x@evil.com",
        )
    )

    t1 = team("t1", L, d2)  # student D2 picks LEA
    assert tracks(t1) == ["Student"] and t1.bracket_id == S.id, (
        tracks(t1),
        t1.bracket_id,
    )

    t2 = team("t2", L, l1, l2)  # genuine LEA team
    assert tracks(t2) == ["LEA"] and t2.bracket_id == L.id

    s2.team_id = t2.id  # student joins the LEA team -> team loses its track
    db.session.commit()
    db.session.expire_all()
    assert tracks(t2) == [], tracks(t2)
    assert ("t2", "members on different tracks (lea, student)") in _without_track(), (
        _without_track()
    )
    s2.team_id = t1.id  # moves to the student team -> both fixed
    db.session.commit()
    db.session.expire_all()
    assert tracks(t2) == ["LEA"] and tracks(t1) == ["Student"]

    t3 = team("t3", P, x)  # unlisted email -> no track
    assert tracks(t3) == []
    team("empty", P)
    page = client.get("/admin/tracks").data.decode()
    assert 'Without a track <span class="badge badge-secondary">2</span>' in page, page
    assert (
        "member x@evil.com not on the list" in page
        and "team has no members yet" in page
    )

    db.session.add(AudienceMembers(audience_id=vip.id, team_id=t2.id))
    db.session.commit()
    t2.bracket_id = S.id  # admin tries to change it -> list wins, VIP kept
    db.session.commit()
    db.session.expire_all()
    assert tracks(t2) == ["LEA", "VIP"] and t2.bracket_id == L.id, (
        tracks(t2),
        t2.bracket_id,
    )

    # ---- back to choice mode: t3 gets the track it picked
    post(action="settings", mode="choice", list="")
    assert tracks(Teams.query.get(t3.id)) == ["Pro"]
    team("nopick", None)
    assert _without_track() == [("nopick", "no track picked")], _without_track()

    # ---- users mode: each user is their own account
    from CTFd.utils.modules import get_accessible_module_ids

    set_config("user_mode", "users")
    post(action="settings", mode="choice", list="")

    def utracks(u):
        return sorted(
            m.audience.name for m in AudienceMembers.query.filter_by(user_id=u.id)
        )

    u1 = Users(name="u1", email="u1@x.x", password="p", bracket_id=S.id)
    u2 = Users(name="u2", email="u2@x.x", password="p")
    db.session.add_all([u1, u2])
    db.session.commit()
    assert utracks(u1) == ["Student"] and utracks(u2) == [], (utracks(u1), utracks(u2))
    u1.bracket_id = L.id
    db.session.commit()
    db.session.expire_all()
    assert utracks(u1) == ["LEA"] and get_accessible_module_ids(u1) == {mod.id}
    assert (
        "u2",
        "no track picked",
    ) in _without_track() and b"<th>Users</th>" in client.get("/admin/tracks").data

    post(action="settings", mode="list", list="u1@x.x,Pro\nnew2@x.x,LEA\n")
    u1, u2 = Users.query.get(u1.id), Users.query.get(u2.id)
    assert utracks(u1) == ["Pro"] and u1.bracket_id == P.id, (
        utracks(u1),
        u1.bracket_id,
    )
    assert ("u2", "member u2@x.x not on the list") in _without_track()
    u2.email = "New2@x.x"  # email change re-syncs, bracket forced
    db.session.commit()
    db.session.expire_all()
    assert utracks(u2) == ["LEA"] and u2.bracket_id == L.id, (
        utracks(u2),
        u2.bracket_id,
    )
    assert tracks(Teams.query.get(t2.id)) == ["LEA", "VIP"]  # team rows left alone
    print("ALL OK")

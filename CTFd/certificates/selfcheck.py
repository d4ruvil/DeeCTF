# Self-check for certificates against a throwaway SQLite DB. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/certificates/selfcheck.py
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
    from CTFd.cache import clear_standings
    from CTFd.certificates import code
    from CTFd.models import Brackets, Challenges, Solves, Teams, Users, db
    from CTFd.utils import set_config
    from CTFd.utils.security.signing import hmac

    set_config("user_mode", "teams")
    set_config("setup", True)
    set_config("ctf_name", "t_cert Event")
    admin = Users(
        name="admin", email="admin@x.x", password="p", type="admin", hidden=True
    )
    br = Brackets(name="Student", type="teams")
    db.session.add_all([admin, br])
    db.session.commit()

    def login(u):
        c = app.test_client()
        with c.session_transaction() as s:
            s["id"], s["hash"], s["nonce"] = u.id, hmac(u.password), "n"
        return c

    chal = Challenges(name="t_cert_c", category="x", description="x", value=100)
    chal2 = Challenges(name="t_cert_c2", category="x", description="x", value=50)
    db.session.add_all([chal, chal2])
    db.session.commit()
    users, teams = [], []
    for i in range(4):
        u = Users(name=f"t_cert_u{i}", email=f"u{i}@x.x", password="p")
        t = Teams(name=f"t_cert_t{i}", email=f"t{i}@x.x", password="p", hidden=(i == 3))
        db.session.add_all([u, t])
        db.session.commit()
        u.team_id = t.id
        db.session.commit()
        users.append(u)
        teams.append(t)
        db.session.add(
            Solves(
                challenge_id=chal.id, user_id=u.id, team_id=t.id, ip="1", provided="f"
            )
        )
    db.session.add(
        Solves(
            challenge_id=chal2.id,
            user_id=users[1].id,
            team_id=teams[1].id,
            ip="1",
            provided="f",
        )
    )
    db.session.commit()
    clear_standings()

    ac = login(admin)
    p0, p1, p3 = login(users[0]), login(users[1]), login(users[3])
    # off by default
    assert b"not available yet" in p1.get("/certificate").data
    assert ac.get("/certificate/verify/" + code(teams[1].id)).status_code == 404
    assert ac.get("/admin/certificates").status_code == 200
    r = ac.post(
        "/admin/certificates",
        data={
            "nonce": "n",
            "enabled": "y",
            "winner": "y",
            "wording": "rank",
            "cert_title": "Certificate of <Excellence>",
            "cert_sig_name": "Dee",
            "cert_sig_title": "Organizer",
            "cert_min_score": "0",
        },
    )
    assert r.status_code == 302

    page = p1.get("/certificate").data.decode()
    assert (
        "placed <b>1</b> of 3 with 150 points" in page
        and "t_cert_t1" in page
        and "t_cert_u1" in page
    ), page
    assert (
        "Certificate of &lt;Excellence&gt;" in page
        and "Winner" in page
        and "t_cert Event" in page
    )
    assert "size: A4 landscape" in page and "Organizer" in page
    link = "/certificate/verify/" + code(teams[1].id)
    assert link in page
    v = app.test_client().get(link)  # public, no login
    assert v.status_code == 200 and b"t_cert_t1" in v.data and b"1 of 3" in v.data
    assert b"u1@x.x" not in v.data and b"t_cert_u1" not in v.data  # no private data
    tampered = link[:-1] + ("0" if link[-1] != "0" else "1")
    assert app.test_client().get(tampered).status_code == 404
    assert app.test_client().get("/certificate/verify/t1-zz").status_code == 404

    # hidden team: nothing
    assert b"does not qualify" in p3.get("/certificate").data
    assert ac.get(f"/admin/certificates/{teams[3].id}").status_code == 404
    assert (
        app.test_client().get("/certificate/verify/" + code(teams[3].id)).status_code
        == 404
    )

    # admin list, view, print all
    assert (
        b"t_cert_t2" in ac.get("/admin/certificates").data
        and b"t_cert_t3" not in ac.get("/admin/certificates").data
    )
    assert ac.get(f"/admin/certificates/{teams[0].id}").status_code == 200
    allp = ac.get("/admin/certificates/all").data.decode()
    assert allp.count('class="cert"') == 3, allp.count('class="cert"')

    # min score + participation wording + tracks (rank within the track)
    ac.post(
        "/admin/certificates",
        data={
            "nonce": "n",
            "enabled": "y",
            "wording": "participation",
            "cert_min_score": "120",
        },
    )
    assert b"does not qualify" in p0.get("/certificate").data
    page = p1.get("/certificate").data.decode()
    assert "participated in" in page and "Winner" not in page
    teams[2].bracket_id = br.id
    db.session.commit()
    clear_standings()
    ac.post(
        "/admin/certificates",
        data={"nonce": "n", "enabled": "y", "wording": "rank", "cert_min_score": "0"},
    )
    page = login(users[2]).get("/certificate").data.decode()
    assert "placed <b>1</b> of 1 in the <b>Student</b> track" in page, page
    print("ALL OK")

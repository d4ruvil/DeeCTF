# Self-check for the anti-cheat dashboard against a throwaway SQLite DB. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/anticheat/selfcheck.py
import os
import tempfile
from datetime import datetime, timedelta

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
    from CTFd.anticheat import Case, incidents
    from CTFd.cache import cache
    from CTFd.containers.models import ContainerChallenge, ContainerFlagAttempt
    from CTFd.models import (
        Challenges,
        Fails,
        Hints,
        Solves,
        Teams,
        Tracking,
        Unlocks,
        Users,
        db,
    )
    from CTFd.utils import set_config
    from CTFd.utils.security.signing import hmac

    set_config("user_mode", "teams")
    set_config("setup", True)
    set_config("honeypot_flags", "DeeCTF{t_anticheat_trap}")
    admin = Users(name="admin", email="admin@x.x", password="p", type="admin")
    db.session.add(admin)
    db.session.commit()

    def add(*objs):
        db.session.add_all(objs)
        db.session.commit()
        return objs[0]

    U, T = {}, {}
    for i in (1, 2, 3):
        T[i] = add(Teams(name=f"t_anticheat_team{i}", email=f"t{i}@t.t", password="p"))
        U[i] = add(
            Users(
                name=f"t_anticheat_user{i}",
                email=f"u{i}@t.t",
                password="p",
                team_id=T[i].id,
            )
        )
    c1 = add(
        Challenges(name="t_anticheat_easy", category="x", description="x", value=100)
    )
    c2 = add(
        Challenges(name="t_anticheat_hard", category="x", description="x", value=500)
    )
    c3 = add(
        ContainerChallenge(
            name="t_anticheat_box", category="x", description="x", value=500, image="x"
        )
    )
    t0 = datetime.utcnow() - timedelta(hours=1)

    def sub(model, i, chal, provided, dt, ip="10.9.9.9"):
        add(
            model(
                user_id=U[i].id,
                team_id=T[i].id,
                challenge_id=chal.id,
                provided=provided,
                ip=ip,
                date=t0 + timedelta(seconds=dt),
            )
        )

    sub(Fails, 1, c1, "DeeCTF{t_anticheat_trap}", 0)  # 2. honeypot
    add(
        Tracking(ip="198.51.100.9", user_id=U[1].id, date=t0),
        Tracking(ip="198.51.100.9", user_id=U[2].id, date=t0),
    )  # 3.
    add(
        Tracking(
            type="challenges.open", target=c2.id, ip="1.1.1.1", user_id=U[2].id, date=t0
        )
    )  # 4. viewed, solved 10s later
    sub(Solves, 2, c2, "flag", 10, ip="1.1.1.1")
    sub(Fails, 1, c2, "flag{t_anticheat_almost}", 100)  # 5. same unusual wrong answer
    sub(Fails, 3, c2, "flag{t_anticheat_almost}", 200, ip="3.3.3.3")
    add(
        ContainerFlagAttempt(
            challenge_id=c3.id,
            account_id=T[1].id,
            user_id=U[1].id,
            is_correct=False,  # 1.
            is_cheating=True,
            flag_owner_account_id=T[2].id,
            timestamp=t0,
        )
    )
    sub(Solves, 3, c3, "flag", 300, ip="3.3.3.3")  # 7. no instance ever started
    for n in range(5):  # 6. hint farming
        h = add(Hints(challenge_id=c1.id, content="h", cost=0))
        add(
            Unlocks(
                user_id=U[3].id,
                team_id=T[3].id,
                target=h.id,
                type="hints",
                date=t0 + timedelta(seconds=n * 20),
            )
        )

    client = app.test_client()
    with client.session_transaction() as s:
        s["id"], s["hash"], s["nonce"] = admin.id, hmac(admin.password), "n"

    r = client.get("/admin/anticheat?scan=1")
    assert r.status_code == 200, r.status_code
    with app.test_request_context():
        found = {
            (i["type"], tuple(a for a, _ in i["accounts"])): i for i in incidents()
        }
    a1, a2, a3 = T[1].id, T[2].id, T[3].id
    for want in [
        ("flag_share", (a1, a2)),
        ("honeypot", (a1,)),
        ("shared_ip", (a1, a2)),
        ("fast_solve", (a2,)),
        ("same_wrong", (a1, a3)),
        ("no_instance", (a3,)),
        ("hint_farm", (a3,)),
    ]:
        assert want in found, (want, sorted(found))
    assert found[("fast_solve", (a2,))]["severity"] == "high"
    assert not any(t == "fast_solve" and a == (a3,) for t, a in found), (
        "container solve with no reference time"
    )

    # status + note survive a re-scan
    key = found[("honeypot", (a1,))]["key"]
    r = client.post(
        "/admin/anticheat",
        data={
            "nonce": "n",
            "action": "case",
            "key": key,
            "status": "confirmed",
            "note": "t_anticheat note",
        },
    )
    assert r.status_code == 302, r.status_code
    page = client.get("/admin/anticheat?scan=1&status=confirmed").get_data(as_text=True)
    db.session.expire_all()
    assert Case.query.filter_by(key=key).one().status == "confirmed"
    with app.test_request_context():
        assert {i["key"]: i["status"] for i in incidents(force=True)}[
            key
        ] == "confirmed"
    assert "t_anticheat note" in page and "Honeypot flag" in page

    # settings: ignore the shared IP
    r = client.post(
        "/admin/anticheat",
        data={
            "nonce": "n",
            "action": "settings",
            "fast_seconds": "60",
            "ip_min": "2",
            "ignore_ips": "198.51.100.0/24",
        },
    )
    assert r.status_code == 302
    with app.test_request_context():
        assert not any(i["type"] == "shared_ip" for i in incidents())
    # thresholds are settings: 6 hints needed -> no farming; min length 99 -> no same-wrong; back to defaults
    client.post(
        "/admin/anticheat",
        data={
            "nonce": "n",
            "action": "settings",
            "hint_min": "6",
            "wrong_min_len": "99",
            "ignore_ips": "198.51.100.0/24",
        },
    )
    with app.test_request_context():
        types = {i["type"] for i in incidents()}
    assert "hint_farm" not in types and "same_wrong" not in types, types
    assert (
        b'name="hint_minutes" type="number" min="1" value="10"'
        in client.get("/admin/anticheat").data
    )
    client.post(
        "/admin/anticheat",
        data={
            "nonce": "n",
            "action": "settings",
            "hint_min": "5",
            "wrong_min_len": "6",
            "ignore_ips": "198.51.100.0/24",
        },
    )
    with app.test_request_context():
        assert {"hint_farm", "same_wrong"} <= {i["type"] for i in incidents()}

    # other pages
    for url in (
        f"/admin/anticheat/account/{a1}",
        f"/admin/anticheat/compare?a={a1}&b={a2}",
        "/admin/anticheat/compare",
    ):
        r = client.get(url)
        assert r.status_code == 200, (url, r.status_code)
    assert "198.51.100.9" in client.get(
        f"/admin/anticheat/compare?a={a1}&b={a2}"
    ).get_data(as_text=True)
    csv_text = client.get("/admin/anticheat.csv").get_data(as_text=True)
    assert csv_text.startswith("time,type") and "same_wrong" in csv_text

    # users mode: accounts are users
    set_config("user_mode", "users")
    cache.delete("anticheat_incidents")
    with app.test_request_context():
        found = {
            (i["type"], tuple(a for a, _ in i["accounts"]))
            for i in incidents(force=True)
        }
    assert ("honeypot", (U[1].id,)) in found and (
        "same_wrong",
        (U[1].id, U[3].id),
    ) in found, sorted(found)
    assert client.get(f"/admin/anticheat/account/{U[1].id}").status_code == 200

    # non-admins are kept out
    anon = app.test_client()
    assert anon.get("/admin/anticheat").status_code in (302, 403)

    db.session.remove()
os.unlink(os.environ["DATABASE_URL"][len("sqlite:///") :])
print("ALL OK")

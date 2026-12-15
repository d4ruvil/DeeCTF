from tests.deectf import admin
from tests.helpers import create_ctfd, destroy_ctfd, gen_tracking, gen_user


def test_anticheat_page_renders_empty():
    app = create_ctfd()
    with app.app_context():
        r = admin(app).get("/admin/anticheat?scan=1")
        assert r.status_code == 200
        assert b"Shared IP" in r.data
    destroy_ctfd(app)


def test_anticheat_shared_ip_incident():
    app = create_ctfd()
    with app.app_context():
        a = gen_user(app.db, name="alice", email="alice@examplectf.com").id
        b = gen_user(app.db, name="bob", email="bob@examplectf.com").id
        gen_user(app.db, name="carol", email="carol@examplectf.com")
        gen_tracking(app.db, user_id=a, ip="10.9.8.7")
        gen_tracking(app.db, user_id=b, ip="10.9.8.7")
        c = admin(app)
        r = c.get("/admin/anticheat?scan=1")
        assert r.status_code == 200
        assert b"IP 10.9.8.7 used by 2 accounts" in r.data
        csv = c.get("/admin/anticheat.csv").get_data(as_text=True)
        assert "shared_ip" in csv and "alice; bob" in csv and "carol" not in csv
        assert c.get(f"/admin/anticheat/compare?a={a}&b={b}").status_code == 200
        assert c.get(f"/admin/anticheat/account/{a}").status_code == 200
    destroy_ctfd(app)


def test_anticheat_ignored_ip_and_admin_only():
    app = create_ctfd()
    with app.app_context():
        a = gen_user(app.db, name="alice", email="alice@examplectf.com")
        b = gen_user(app.db, name="bob", email="bob@examplectf.com")
        gen_tracking(app.db, user_id=a.id, ip="10.9.8.7")
        gen_tracking(app.db, user_id=b.id, ip="10.9.8.7")
        from CTFd.utils import set_config

        set_config("anticheat_ignore_ips", "10.9.0.0/16")
        assert b"10.9.8.7 used by" not in admin(app).get("/admin/anticheat?scan=1").data
        anon = app.test_client()
        assert anon.get("/admin/anticheat").status_code in (302, 403)
    destroy_ctfd(app)

from CTFd.models import Users
from CTFd.utils import set_config
from tests.deectf import admin
from tests.helpers import create_ctfd, destroy_ctfd, login_as_user, register_user


def test_open_mode_by_default():
    app = create_ctfd()
    with app.app_context():
        register_user(app)
        assert login_as_user(app).get("/challenges").status_code == 200
    destroy_ctfd(app)


def test_approval_mode_blocks_then_approve():
    app = create_ctfd()
    with app.app_context():
        c = admin(app)
        with c.session_transaction() as s:
            nonce = s["nonce"]
        assert (
            c.post(
                "/admin/registration",
                data={"action": "settings", "mode": "approval", "nonce": nonce},
            ).status_code
            == 200
        )
        register_user(app)
        uid = Users.query.filter_by(name="user").first().id

        u = login_as_user(app)
        r = u.get("/challenges")
        assert r.status_code == 302 and "/registration/waiting" in r.location
        assert u.get("/registration/waiting").status_code == 200
        assert u.get("/api/v1/challenges").status_code == 403
        assert b"user@examplectf.com" in c.get("/admin/registration").data

        r = c.post(
            "/admin/registration",
            data={"action": "approve", "ids": [str(uid)], "nonce": nonce},
        )
        assert r.status_code == 200 and b"Approved 1" in r.data
        assert u.get("/challenges").status_code == 200
        assert u.get("/api/v1/challenges").status_code == 200
    destroy_ctfd(app)


def test_admin_created_users_are_never_queued():
    app = create_ctfd()
    with app.app_context():
        set_config("reg_mode", "approval")
        r = admin(app).post(
            "/api/v1/users",
            json={
                "name": "made",
                "email": "made@examplectf.com",
                "password": "password",
            },
        )
        assert r.status_code == 200
        assert login_as_user(app, name="made").get("/challenges").status_code == 200
    destroy_ctfd(app)

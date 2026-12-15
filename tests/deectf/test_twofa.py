import time

from CTFd.models import Users
from CTFd.twofa import TwoFactor, otp
from tests.helpers import create_ctfd, destroy_ctfd, login_as_user, register_user

# RFC 6238 appendix B, SHA1 seed "12345678901234567890" (6-digit = last 6 of the 8-digit vectors)
RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
VECTORS = {
    59: "287082",
    1111111109: "081804",
    1111111111: "050471",
    1234567890: "005924",
    2000000000: "279037",
    20000000000: "353130",
}


def test_totp_rfc6238_vectors():
    for t, code in VECTORS.items():
        assert otp.totp(RFC_SECRET, t=t) == code, t
    # RFC 4226 HOTP vectors
    key = b"12345678901234567890"
    assert [otp.hotp(key, i) for i in range(3)] == ["755224", "287082", "359152"]


def test_totp_match_window_and_replay():
    t = 1234567890
    step = t // 30
    assert otp.match(RFC_SECRET, "005924", t=t) == step
    assert otp.match(RFC_SECRET, "005 924", t=t) == step  # spaces ignored
    assert (
        otp.match(RFC_SECRET, otp.totp(RFC_SECRET, t=t - 30), t=t) == step - 1
    )  # one step of drift
    assert otp.match(RFC_SECRET, otp.totp(RFC_SECRET, t=t - 90), t=t) is None
    assert (
        otp.match(RFC_SECRET, "005924", last_step=step, t=t) is None
    )  # replay refused
    assert otp.match(RFC_SECRET, "12345", t=t) is None


def test_login_requires_totp_code():
    app = create_ctfd()
    with app.app_context():
        register_user(app)
        uid = Users.query.filter_by(name="user").first().id
        # enrol through the settings page
        c = login_as_user(app)
        with c.session_transaction() as s:
            nonce = s["nonce"]
        assert (
            c.post("/twofa", data={"action": "start", "nonce": nonce}).status_code
            == 200
        )
        secret = TwoFactor.query.filter_by(user_id=uid).one().secret
        r = c.post(
            "/twofa",
            data={
                "action": "confirm",
                "code": otp.totp(secret, t=time.time() - 30),
                "nonce": nonce,
            },
        )
        assert b"Two-factor authentication is on" in r.data
        assert TwoFactor.query.filter_by(user_id=uid).one().enabled
        assert (
            c.get("/challenges").status_code == 200
        )  # the enrolling session stays logged in

        c = app.test_client()
        c.get("/login")
        with c.session_transaction() as s:
            nonce = s["nonce"]
        r = c.post(
            "/login", data={"name": "user", "password": "password", "nonce": nonce}
        )
        assert r.status_code == 302 and "/twofa/verify" in r.location
        with c.session_transaction() as s:
            assert "id" not in s and s["twofa_pending"] == uid
            nonce = s["nonce"]
        assert c.get("/api/v1/users/me").status_code in (302, 401, 403)

        r = c.post(
            "/twofa/verify",
            data={
                "code": "000000" if otp.totp(secret) != "000000" else "111111",
                "nonce": nonce,
            },
        )
        assert r.status_code == 200 and b"Wrong code" in r.data
        r = c.post(
            "/twofa/verify",
            data={"code": otp.totp(secret, t=time.time()), "nonce": nonce},
        )
        assert r.status_code == 302
        with c.session_transaction() as s:
            assert s["id"] == uid and s["twofa_uid"] == uid
        assert c.get("/challenges").status_code == 200
    destroy_ctfd(app)


def test_login_without_2fa_unchanged():
    app = create_ctfd()
    with app.app_context():
        register_user(app)
        assert login_as_user(app).get("/challenges").status_code == 200
        assert login_as_user(app).get("/twofa").status_code == 200
    destroy_ctfd(app)

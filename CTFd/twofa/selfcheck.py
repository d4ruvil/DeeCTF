# Self-check for twofa (TOTP 2FA + social login) and registration (approval / invites / caps),
# against a throwaway SQLite DB. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/twofa/selfcheck.py
import base64
import os
import re
import tempfile
import time
from urllib.parse import parse_qs, urlparse

os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ.pop("REDIS_URL", None)

from CTFd import create_app  # noqa: E402
from CTFd.config import TestingConfig  # noqa: E402


class C(TestingConfig):
    SQLALCHEMY_DATABASE_URI = os.environ["DATABASE_URL"]
    CACHE_TYPE = "simple"
    SAFE_MODE = False
    RATELIMIT_DISABLE = (
        True  # per-IP limits; the per-user 2FA failure limit is still tested
    )


app = create_app(C)
with app.app_context():
    import CTFd.twofa as tf
    from CTFd.models import Users, db
    from CTFd.registration import InviteCode, RegStatus
    from CTFd.twofa import SocialIdentity, TwoFactor, otp
    from CTFd.utils import get_config, set_config
    from CTFd.utils.security.signing import hmac

    # ---- TOTP: RFC 6238 appendix B vectors (8 digits)
    k1 = base64.b32encode(b"12345678901234567890").decode()
    for t, code in [
        (59, "94287082"),
        (1111111109, "07081804"),
        (1111111111, "14050471"),
        (1234567890, "89005924"),
        (2000000000, "69279037"),
        (20000000000, "65353130"),
    ]:
        assert otp.totp(k1, t, digits=8) == code, t
    assert (
        otp.totp(
            base64.b32encode(b"12345678901234567890123456789012").decode(),
            59,
            digits=8,
            digest="sha256",
        )
        == "46119246"
    )
    assert (
        otp.totp(
            base64.b32encode(b"1234567890" * 6 + b"1234").decode(),
            59,
            digits=8,
            digest="sha512",
        )
        == "90693936"
    )
    assert otp.match(k1, otp.totp(k1, 1000), t=1000) and not otp.match(
        k1, otp.totp(k1, 1000), last_step=1000 // 30, t=1000
    )
    assert len(otp.qr_matrix(otp.uri(otp.new_secret(), "t_auth@x.x", "DeeCTF"))) in (
        45,
        49,
        53,
    )

    set_config("setup", True)
    set_config("user_mode", "users")
    set_config("registration_visibility", "public")
    set_config("challenge_visibility", "private")
    admin = Users(
        name="t_auth_admin", email="t_auth_admin@x.x", password="pw_admin", type="admin"
    )
    db.session.add(admin)
    db.session.commit()
    admin_id = admin.id

    def client(uid=None):
        c = app.test_client()
        with c.session_transaction() as s:
            s["nonce"] = "n"
            if uid:
                u = Users.query.get(uid)
                s["id"], s["hash"] = uid, hmac(u.password)
        return c

    def sess(c):
        with c.session_transaction() as s:
            return dict(s)

    def post(c, url, **form):
        form.setdefault("nonce", sess(c).get("nonce"))
        return c.post(url, data=form)

    def register(name, **extra):
        c = client()
        r = post(
            c, "/register", name=name, email=f"{name}@x.x", password="pw12345", **extra
        )
        return c, r

    A = client(admin_id)

    # ---- player enables 2FA
    c, r = register("t_auth_u1")
    assert r.status_code == 302 and sess(c).get("id"), r.status_code
    u1 = Users.query.filter_by(name="t_auth_u1").first().id
    assert client(u1).get("/twofa").status_code == 200
    post(c, "/twofa", action="start")
    row = TwoFactor.query.get(u1)
    page = c.get("/twofa").data.decode()
    assert row.secret in page and "<svg" in page and "otpauth://totp/" in page
    r = post(
        c,
        "/twofa",
        action="confirm",
        code="000000" if otp.totp(row.secret) != "000000" else "111111",
    )
    assert b"Wrong code" in r.data
    r = post(c, "/twofa", action="confirm", code=otp.totp(row.secret))
    codes = re.findall(rb"\b[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}\b", r.data)
    assert len(codes) == 10, len(codes)
    db.session.expire_all()
    row = TwoFactor.query.get(u1)
    assert (
        row.enabled
        and len(set(eval(row.recovery))) == 10
        and codes[0].decode() not in row.recovery
    )
    assert (
        c.get("/api/v1/users/me").status_code == 200
    )  # the enrolling session stays logged in

    # ---- login with 2FA
    def pw_login(name, pw="pw12345"):
        c = client()
        r = post(c, "/login", name=name, password=pw)
        return c, r

    c, r = pw_login("t_auth_u1")
    assert "/twofa/verify" in r.headers["Location"], r.headers.get("Location")
    assert not sess(c).get("id") and sess(c).get("twofa_pending") == u1
    assert c.get("/api/v1/users/me").status_code != 200  # not logged in yet
    assert c.get("/twofa/verify").status_code == 200
    r = post(
        c,
        "/twofa/verify",
        code="123456" if otp.totp(row.secret) != "123456" else "654321",
    )
    assert b"Wrong code" in r.data and not sess(c).get("id")
    r = post(c, "/twofa/verify", code=otp.totp(row.secret, time.time() + 30))
    assert r.status_code == 302 and sess(c).get("id") == u1
    assert c.get("/api/v1/users/me").status_code == 200
    # recovery code works once
    c, _ = pw_login("t_auth_u1")
    assert (
        post(c, "/twofa/verify", code=codes[1].decode().upper()).status_code == 302
        and sess(c).get("id") == u1
    )
    c, _ = pw_login("t_auth_u1")
    assert b"Wrong code" in post(
        c, "/twofa/verify", code=codes[1].decode()
    ).data and not sess(c).get("id")
    # an old session that never passed 2FA is demoted on its next request
    old = client(u1)
    assert old.get("/api/v1/users/me").status_code == 401 and not sess(old).get("id")
    # rate limit: after 10 failures even a right code is refused
    c, _ = pw_login("t_auth_u1")
    for _ in range(10):
        post(c, "/twofa/verify", code="999999")
    r = post(c, "/twofa/verify", code=codes[2].decode())
    assert b"Too many" in r.data and not sess(c).get("id")
    from CTFd.cache import cache

    cache.delete(f"twofa_fail_{u1}")

    # ---- social login with a mocked provider (GitHub)
    class Resp:
        def __init__(self, data, status=200):
            self.data, self.status_code = data, status

        def json(self):
            return self.data

    fake_user = {"id": 4242, "login": "t_auth_gh"}
    fake_emails = [{"email": "t_auth_gh@x.x", "primary": True, "verified": True}]
    seen = []

    def fake_post(url, data=None, headers=None, timeout=None):
        seen.append(("post", url, data))
        return Resp(
            {"access_token": "tok"} if data.get("code") == "good" else {"error": "bad"}
        )

    def fake_get(url, headers=None, timeout=None):
        assert headers["Authorization"] == "Bearer tok"
        return Resp(fake_emails if url.endswith("/emails") else fake_user)

    real_post, real_get = tf.requests.post, tf.requests.get
    tf.requests.post, tf.requests.get = fake_post, fake_get
    try:
        assert (
            client().get("/oauth2/github/login").status_code == 404
        )  # off until configured
        assert b"Continue with GitHub" not in client().get("/login").data
        set_config("social_github_id", "cid")
        set_config("social_github_secret", "csecret")
        assert b"Continue with GitHub" in client().get("/login").data

        def start(c):
            r = c.get("/oauth2/github/login")
            q = parse_qs(urlparse(r.headers["Location"]).query)
            assert q["client_id"] == ["cid"] and q["redirect_uri"][0].endswith(
                "/oauth2/github/callback"
            )
            return q["state"][0]

        c = client()
        start(c)
        r = c.get("/oauth2/github/callback?code=good&state=forged")
        assert r.status_code == 400 and b"state" in r.data and not sess(c).get("id")
        c = client()
        st = start(c)
        assert c.get(f"/oauth2/github/callback?code=bad&state={st}").status_code == 400
        c = client()
        st = start(c)
        r = c.get(f"/oauth2/github/callback?code=good&state={st}")
        assert r.status_code == 302 and sess(c).get("id"), r.data[:300]
        gh = Users.query.filter_by(email="t_auth_gh@x.x").first()
        assert (
            gh
            and gh.password is None
            and SocialIdentity.query.filter_by(provider="github", subject="4242")
            .first()
            .user_id
            == gh.id
        )
        assert seen[-1][2]["client_secret"] == "csecret"
        # same identity again -> same account; state cannot be replayed
        r = c.get(f"/oauth2/github/callback?code=good&state={st}")
        assert r.status_code == 400
        # verified email of an existing 2FA user -> linked, and the 2FA step still applies
        fake_user, fake_emails = (
            {"id": 777, "login": "x"},
            [{"email": "t_auth_u1@x.x", "primary": True, "verified": True}],
        )
        c = client()
        st = start(c)
        r = c.get(f"/oauth2/github/callback?code=good&state={st}")
        assert (
            "/twofa/verify" in r.headers["Location"]
            and not sess(c).get("id")
            and sess(c)["twofa_pending"] == u1
        )
        # unverified email of an existing user -> no takeover
        fake_user, fake_emails = (
            {"id": 778, "login": "y"},
            [{"email": "t_auth_u1@x.x", "primary": True, "verified": False}],
        )
        c = client()
        st = start(c)
        assert c.get(f"/oauth2/github/callback?code=good&state={st}").status_code == 400
    finally:
        tf.requests.post, tf.requests.get = real_post, real_get

    # ---- admin: settings page, reset a user's 2FA
    assert (
        A.get("/admin/twofa").status_code == 200
        and b"/oauth2/google/callback" in A.get("/admin/twofa").data
    )
    post(A, "/admin/twofa", action="reset", user_id=u1)
    assert not TwoFactor.query.get(u1)
    c, r = pw_login("t_auth_u1")
    assert sess(c).get("id") == u1

    # ---- "require 2FA for admins": a test admin is sent to enrolment, not locked out
    admin2 = Users(
        name="t_auth_admin2",
        email="t_auth_admin2@x.x",
        password="pw_admin2",
        type="admin",
    )
    db.session.add(admin2)
    db.session.commit()
    post(A, "/admin/twofa", action="settings", allow_players="y", require_admins="y")
    assert tf.flag("twofa_require_admins", False) is True
    c, r = pw_login("t_auth_admin2", "pw_admin2")
    assert sess(c).get("id") == admin2.id
    r = c.get("/admin/statistics")
    assert r.status_code == 302 and "/twofa?required=1" in r.headers["Location"], (
        r.headers.get("Location")
    )
    assert c.get("/api/v1/users/me", json=None).status_code == 403
    assert c.get("/twofa?required=1").status_code == 200
    post(c, "/twofa", action="start")
    s2 = TwoFactor.query.get(admin2.id).secret
    post(c, "/twofa", action="confirm", code=otp.totp(s2))
    assert c.get("/admin/statistics").status_code == 200
    assert (
        A.get("/admin/statistics").status_code == 302
    )  # the other admin (no 2FA) is sent to enrolment too
    # players disallowed -> no enrolment for players (saved by the admin who has 2FA)
    post(c, "/admin/twofa", action="settings")
    assert (
        tf.flag("twofa_require_admins", False) is False
        and tf.flag("twofa_allow_players", True) is False
    )
    pc = client(u1)
    post(pc, "/twofa", action="start")
    assert not TwoFactor.query.get(u1) and b"not offered" in pc.get("/twofa").data
    post(A, "/admin/twofa", action="settings", allow_players="y")

    # ---- registration: approval mode blocks, approving unblocks
    assert A.get("/admin/registration").status_code == 200
    post(
        A,
        "/admin/registration",
        action="settings",
        mode="approval",
        max_users=0,
        max_teams=0,
    )
    c, r = register("t_auth_p1")
    p1 = Users.query.filter_by(name="t_auth_p1").first().id
    assert RegStatus.query.get(p1).state == "pending"
    r = c.get("/challenges")
    assert r.status_code == 302 and "/registration/waiting" in r.headers["Location"]
    assert (
        c.get("/api/v1/challenges", headers={"Accept": "application/json"}).status_code
        == 403
    )
    assert b"Waiting for approval" in c.get("/registration/waiting").data
    assert b"t_auth_p1" in A.get("/admin/registration").data
    c2, _ = register("t_auth_p2")
    p2 = Users.query.filter_by(name="t_auth_p2").first().id
    admin_made = Users(name="t_auth_byadmin", email="t_auth_byadmin@x.x", password="x")
    db.session.add(admin_made)
    db.session.commit()
    assert not RegStatus.query.get(
        admin_made.id
    )  # only signups wait, not admin-created users
    post(A, "/admin/registration", action="approve", ids=str(p1))
    r = c.get("/challenges")
    assert "/registration/waiting" not in (r.headers.get("Location") or ""), (
        r.headers.get("Location")
    )
    post(A, "/admin/registration", action="reject", ids=str(p2))
    assert not Users.query.get(p2)
    post(
        A, "/admin/registration", action="reject", ids=str(u1)
    )  # not in the queue: ignored
    assert Users.query.get(u1)

    # ---- invite codes: max uses
    post(
        A,
        "/admin/registration",
        action="settings",
        mode="invite",
        max_users=0,
        max_teams=0,
    )
    assert b'name="invite_code"' in client().get("/register").data
    post(
        A,
        "/admin/registration",
        action="add_code",
        code="t_auth_code",
        max_uses=2,
        expires="",
    )
    c, r = register("t_auth_i0")
    assert b"valid invite code" in r.data and not sess(c).get("id")
    c, r = register("t_auth_i1", invite_code="t_auth_code")
    assert sess(c).get("id")
    c, r = register(
        "t_auth_i1", invite_code="t_auth_code"
    )  # name taken -> fails, code use refunded
    assert not sess(c).get("id")
    c, r = register("t_auth_i2", invite_code="t_auth_code")
    assert sess(c).get("id")
    c, r = register("t_auth_i3", invite_code="t_auth_code")
    assert b"valid invite code" in r.data and not sess(c).get("id")
    assert InviteCode.query.filter_by(code="t_auth_code").first().uses == 2
    post(
        A,
        "/admin/registration",
        action="add_code",
        code="t_auth_old",
        max_uses=5,
        expires="2001-01-01",
    )
    assert (
        b"valid invite code" in register("t_auth_i4", invite_code="t_auth_old")[1].data
    )

    # ---- cap: over the user cap -> waitlist, admin promotes
    n = Users.query.filter_by(type="user", banned=False, hidden=False).count()
    post(
        A,
        "/admin/registration",
        action="settings",
        mode="open",
        max_users=n,
        max_teams=0,
    )
    c, r = register("t_auth_w1")
    w1 = Users.query.filter_by(name="t_auth_w1").first().id
    assert RegStatus.query.get(w1).state == "waitlist"
    assert b"waitlist" in c.get("/registration/waiting").data
    assert "/registration/waiting" in c.get("/challenges").headers["Location"]
    post(A, "/admin/registration", action="approve", ids=str(w1))
    assert RegStatus.query.get(w1).state == "ok" and "/registration/waiting" not in (
        c.get("/challenges").headers.get("Location") or ""
    )

    # ---- auto-promote: a deleted or banned account frees room -> oldest waitlisted promoted + emailed
    from unittest import mock

    import CTFd.registration as reg
    from CTFd.models import Teams

    victim = Users(name="t_auth_victim", email="t_auth_victim@x.x", password="x")
    victim2 = Users(name="t_auth_victim2", email="t_auth_victim2@x.x", password="x")
    db.session.add_all([victim, victim2])
    db.session.commit()
    v1, v2 = victim.id, victim2.id
    n = Users.query.filter_by(type="user", banned=False, hidden=False).count()
    post(
        A,
        "/admin/registration",
        action="settings",
        mode="open",
        max_users=n,
        max_teams=0,
        autopromote="y",
    )
    assert (
        b'id="autopromote" name="autopromote" checked'
        in A.get("/admin/registration").data
    )
    (c2, _), (c3, _) = register("t_auth_w2"), register("t_auth_w3")
    w2, w3 = (
        Users.query.filter_by(name=x).first().id for x in ("t_auth_w2", "t_auth_w3")
    )
    assert RegStatus.query.get(w2).state == RegStatus.query.get(w3).state == "waitlist"
    mails = []
    with (
        mock.patch.object(reg, "can_send_mail", lambda: True),
        mock.patch.object(
            reg.email, "sendmail", lambda to, text, subject: mails.append(to)
        ),
    ):
        assert A.get("/admin/registration").status_code == 200  # recount: still full
        assert RegStatus.query.get(w2).state == "waitlist" and not mails
        r = A.delete(f"/api/v1/users/{v1}", json={}, headers={"CSRF-Token": "n"})
        assert r.status_code == 200, r.data
        db.session.expire_all()
        assert (
            RegStatus.query.get(w2).state == "ok"
            and RegStatus.query.get(w3).state == "waitlist"
        )
        assert mails == ["t_auth_w2@x.x"], mails
        assert "/registration/waiting" not in (
            c2.get("/challenges").headers.get("Location") or ""
        )
        assert "/registration/waiting" in c3.get("/challenges").headers["Location"]
        r = A.patch(
            f"/api/v1/users/{v2}", json={"banned": True}, headers={"CSRF-Token": "n"}
        )
        assert r.status_code == 200, r.data
        db.session.expire_all()
        assert RegStatus.query.get(w3).state == "ok" and mails == [
            "t_auth_w2@x.x",
            "t_auth_w3@x.x",
        ], mails
        # cap raised: the waiting page itself recounts and lets the user in
        c4, _ = register("t_auth_w4")
        w4 = Users.query.filter_by(name="t_auth_w4").first().id
        assert RegStatus.query.get(w4).state == "waitlist"
        set_config("reg_max_users", n + 10)
        assert (
            c4.get("/registration/waiting").status_code == 302
            and RegStatus.query.get(w4).state == "ok"
        )
        # team cap: room for one more team -> only the oldest, and a promoted teamless user keeps the slot
        t1, t2 = (
            Users(name=x, email=x + "@x.x", password="x")
            for x in ("t_auth_tc1", "t_auth_tc2")
        )
        db.session.add_all([t1, t2])
        db.session.commit()
        tc1, tc2 = t1.id, t2.id
        db.session.add_all(
            [
                RegStatus(user_id=tc1, state="waitlist", reason="team cap"),
                RegStatus(user_id=tc2, state="waitlist", reason="team cap"),
            ]
        )
        db.session.commit()
        set_config("reg_max_teams", Teams.query.count() + 1)
        assert reg.promote() == [tc1] and reg.promote() == []
        set_config("reg_autopromote", 0)
        set_config("reg_max_teams", 0)
        assert reg.promote() == []
    for uid in (tc1, tc2):
        RegStatus.query.filter_by(user_id=uid).delete()
    w5 = Users(name="t_auth_w5", email="t_auth_w5@x.x", password="x")
    db.session.add(w5)
    db.session.commit()
    w5 = w5.id
    db.session.add(RegStatus(user_id=w5, state="waitlist", reason="team cap"))
    db.session.commit()

    # ---- every bundled player theme: social buttons, invite field, 2FA verify and waiting pages
    themes = [
        t
        for t in os.listdir(os.path.join(app.root_path, "themes"))
        if t != "admin"
        and os.path.exists(
            os.path.join(app.root_path, "themes", t, "templates", "login.html")
        )
    ]
    assert "core-deprecated" in themes, themes
    for theme in themes:
        set_config("ctf_theme", theme)
        set_config("reg_mode", "invite")
        for url in ("/login", "/register"):
            r = client().get(url)
            assert r.status_code == 200 and b"Continue with GitHub" in r.data, (
                theme,
                url,
                r.status_code,
            )
        assert b'name="invite_code"' in client().get("/register").data, theme
        assert (
            theme != "core-deprecated"
            or b"btn-outlined float-right" in client().get("/login").data
        )  # its own template
        c = client()
        with c.session_transaction() as sx:
            sx["twofa_pending"], sx["twofa_since"] = u1, time.time()
        r = c.get("/twofa/verify")
        assert r.status_code == 200 and b"Two-factor check" in r.data, (
            theme,
            r.status_code,
        )
        r = client(w5).get("/registration/waiting")
        assert r.status_code == 200 and b"You are on the waitlist" in r.data, (
            theme,
            r.status_code,
        )
    set_config("ctf_theme", "core")

    # ---- restore defaults
    post(
        A,
        "/admin/registration",
        action="settings",
        mode="open",
        max_users=0,
        max_teams=0,
        autopromote="y",
    )
    post(A, "/admin/twofa", action="settings", allow_players="y")
    for p in ("github",):
        set_config(f"social_{p}_id", "")
        set_config(f"social_{p}_secret", "")
    assert (
        get_config("reg_mode") == "open"
        and tf.flag("twofa_require_admins", False) is False
        and tf.flag("twofa_allow_players", True)
    )

os.remove(os.environ["DATABASE_URL"][len("sqlite:///") :])
print("ALL OK")

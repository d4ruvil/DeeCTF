# Self-check for writeups (C3) against a throwaway SQLite DB + temp upload folder. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/writeups/selfcheck.py
import io
import os
import shutil
import tempfile
import time

os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ.pop("REDIS_URL", None)
UP = tempfile.mkdtemp()

from CTFd import create_app  # noqa: E402
from CTFd.config import TestingConfig  # noqa: E402


class C(TestingConfig):
    SQLALCHEMY_DATABASE_URI = os.environ["DATABASE_URL"]
    CACHE_TYPE = "simple"
    SAFE_MODE = False
    UPLOAD_FOLDER = UP


app = create_app(C)
try:
    with app.app_context():
        from CTFd.models import Challenges, Solves, Teams, Users, db
        from CTFd.utils import set_config
        from CTFd.utils.security.signing import hmac
        from CTFd.writeups import Writeups

        set_config("user_mode", "teams")
        set_config("setup", True)
        admin = Users(
            name="t_writeups_admin", email="a@x.x", password="p", type="admin"
        )
        t1 = Teams(name="t_writeups_team1", email="t1@x.x", password="p")
        t2 = Teams(name="t_writeups_team2", email="t2@x.x", password="p")
        chal = Challenges(
            name="t_writeups_chal",
            category="web",
            description="d",
            value=100,
            state="visible",
        )
        db.session.add_all([admin, t1, t2, chal])
        db.session.commit()
        u1, u2, u3 = (
            Users(
                name=f"t_writeups_u{i}", email=f"u{i}@x.x", password="p", team_id=t.id
            )
            for i, t in ((1, t1), (2, t1), (3, t2))
        )
        db.session.add_all([u1, u2, u3])
        db.session.commit()
        db.session.add(
            Solves(
                user_id=u1.id,
                team_id=t1.id,
                challenge_id=chal.id,
                ip="1.1.1.1",
                provided="x",
            )
        )
        db.session.commit()

        def client(u):
            c = app.test_client()
            with c.session_transaction() as s:
                s["id"], s["hash"], s["nonce"] = u.id, hmac(u.password), "n"
            return c

        A, P1, P2, P3 = (client(u) for u in (admin, u1, u2, u3))
        assert P1.get("/writeups").status_code == 404, "disabled must be 404"
        assert A.get("/admin/deectf/writeups").status_code == 200
        r = A.post(
            "/admin/deectf/writeups",
            data={
                "nonce": "n",
                "action": "settings",
                "enabled": "y",
                "top_n": "3",
                "scope": "challenge",
                "formats": "both",
                "max_mb": "1",
                "deadline": "",
            },
        )
        assert r.status_code == 302
        r = P1.get("/writeups")
        assert (
            r.status_code == 200 and b"t_writeups_chal" in r.data and b"top 3" in r.data
        ), r.data[:500]
        r = A.get(
            "/admin/deectf/writeups"
        )  # top-N team without a writeup is highlighted
        assert (
            b"Missing writeups in the top" in r.data
            and b"#1 t_writeups_team1" in r.data
        )
        # submit: markdown + pdf
        r = P1.post(
            "/writeups",
            data={
                "nonce": "n",
                "challenge_id": chal.id,
                "content": "# Hi\n<script>alert(1)</script>",
                "file": (io.BytesIO(b"%PDF-1.4 x"), "w.pdf"),
            },
            content_type="multipart/form-data",
        )
        assert r.status_code == 200 and b"Writeup saved" in r.data, r.data[:800]
        w = Writeups.query.one()
        assert w.file_location and w.status == "pending"
        # bad ext, unsolved challenge
        r = P1.post(
            "/writeups",
            data={
                "nonce": "n",
                "challenge_id": chal.id,
                "file": (io.BytesIO(b"x"), "a.exe"),
            },
            content_type="multipart/form-data",
        )
        assert b"File must be" in r.data
        assert (
            P3.post(
                "/writeups",
                data={"nonce": "n", "challenge_id": chal.id, "content": "x"},
            ).status_code
            == 403
        )
        # view: owner team yes, other team no, html sanitized
        r = P2.get(f"/writeups/{w.id}")
        assert (
            r.status_code == 200
            and b"<h1>Hi</h1>" in r.data
            and b"<script>alert" not in r.data
        )
        assert P2.get(f"/writeups/{w.id}/file").status_code == 200
        assert (
            P3.get(f"/writeups/{w.id}").status_code == 404
            and P3.get(f"/writeups/{w.id}/file").status_code == 404
        )
        assert P3.get("/writeups/public").status_code == 404
        # never reachable via /files/
        assert P2.get(f"/files/{w.file_location}").status_code == 404
        # admin: list, filter, top-N missing highlight, review
        r = A.get(f"/admin/deectf/writeups?account={t1.id}")
        assert r.status_code == 200 and b"t_writeups_chal" in r.data
        A.post(
            "/admin/deectf/writeups",
            data={
                "nonce": "n",
                "action": "review",
                "id": w.id,
                "status": "accepted",
                "note": "nice",
            },
        )
        db.session.expire_all()
        assert Writeups.query.one().status == "accepted"
        # public after the event
        A.post(
            "/admin/deectf/writeups",
            data={
                "nonce": "n",
                "action": "settings",
                "enabled": "y",
                "public": "y",
                "top_n": "0",
                "scope": "challenge",
                "formats": "both",
                "max_mb": "1",
            },
        )
        set_config("end", int(time.time()) - 60)
        assert (
            P3.get("/writeups/public").status_code == 200
            and P3.get(f"/writeups/{w.id}").status_code == 200
        )
        # disabled again -> 404 for players
        A.post(
            "/admin/deectf/writeups",
            data={"nonce": "n", "action": "settings", "top_n": "0", "max_mb": "1"},
        )
        assert (
            P1.get("/writeups").status_code == 404
            and P1.get(f"/writeups/{w.id}").status_code == 404
        )
        assert P3.get("/writeups/public").status_code == 404
        print("ALL OK")
finally:
    shutil.rmtree(UP, ignore_errors=True)
    os.remove(os.environ["DATABASE_URL"][len("sqlite:///") :])

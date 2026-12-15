# Self-check for the archive (C5) against a throwaway SQLite DB + temp upload folder. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/archive/selfcheck.py
import io
import os
import shutil
import tempfile
import time
import zipfile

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
        from CTFd.models import Challenges, Flags, Solves, Teams, Users, db
        from CTFd.utils import set_config
        from CTFd.utils.security.signing import hmac
        from CTFd.utils.uploads import upload_file

        set_config("user_mode", "teams")
        set_config("setup", True)
        set_config("ctf_name", "t_archive CTF")
        FLAG = "t_archive{s3cret_flag_value}"
        admin = Users(
            name="t_archive_admin",
            email="t_archive_admin@x.x",
            password="p",
            type="admin",
        )
        good = Teams(name="t_archive_good", email="good@team.x", password="p")
        hid = Teams(
            name="t_archive_hidden", email="hid@team.x", password="p", hidden=True
        )
        ban = Teams(
            name="t_archive_banned", email="ban@team.x", password="p", banned=True
        )
        # the description leaks the flag + an email: the archive must redact both
        chal = Challenges(
            name="t_archive_chal",
            category="web",
            value=100,
            state="visible",
            description=f"Find it. Contact author@example.com. (oops: {FLAG})",
        )
        secret_chal = Challenges(
            name="t_archive_hiddenchal",
            category="web",
            value=50,
            state="hidden",
            description="x",
        )
        db.session.add_all([admin, good, hid, ban, chal, secret_chal])
        db.session.commit()
        db.session.add(Flags(challenge_id=chal.id, type="static", content=FLAG))
        us = [
            Users(
                name=f"t_archive_u{i}",
                email=f"t_archive_u{i}@mail.x",
                password="p",
                team_id=t.id,
            )
            for i, t in enumerate((good, hid, ban))
        ]
        db.session.add_all(us)
        db.session.commit()
        for u in us:
            db.session.add(
                Solves(
                    user_id=u.id,
                    team_id=u.team_id,
                    challenge_id=chal.id,
                    ip="10.9.8.7",
                    provided=FLAG,
                )
            )
        db.session.commit()
        f = io.BytesIO(b"handout")
        f.filename = "handout.txt"
        upload_file(file=f, challenge_id=chal.id, type="challenge")

        c = app.test_client()
        with c.session_transaction() as s:
            s["id"], s["hash"], s["nonce"] = admin.id, hmac(admin.password), "n"
        assert c.get("/admin/deectf/archive").status_code == 200
        r = c.post("/admin/deectf/archive", data={"nonce": "n", "writeups": "y"})
        assert r.status_code == 302 and "job=" in r.headers["Location"], r.status_code
        job = r.headers["Location"].split("job=")[1]
        assert c.get(f"/admin/deectf/archive?job={job}").status_code == 200
        for _ in range(100):
            j = c.get(f"/admin/challenges/bulk/api/job/{job}").get_json()
            if j["state"] == "done":
                break
            time.sleep(0.1)
        assert j["state"] == "done" and j["ok"] == 1, j
        names = os.listdir(os.path.join(UP, "archives"))
        assert len(names) == 1 and names[0].endswith(".zip"), names
        r = c.get(f"/admin/deectf/archive/{names[0]}")
        assert r.status_code == 200
        z = zipfile.ZipFile(io.BytesIO(r.data))
        idx = z.read("index.html").decode()
        assert (
            "Final scoreboard" in idx
            and "t_archive_good" in idx
            and "t_archive_u0" in idx
            and "t_archive CTF" in idx
        )
        assert "t_archive_chal" in idx and "files/%d/handout.txt" % chal.id in idx
        assert z.read(f"files/{chal.id}/handout.txt") == b"handout"
        everything = b"".join(z.read(n) for n in z.namelist())
        for bad in (
            FLAG,
            "@",
            "10.9.8.7",
            "t_archive_hidden",
            "t_archive_banned",
            "t_archive_hiddenchal",
        ):
            assert bad.encode() not in everything, f"archive leaks {bad!r}"
        # delete + bad names
        assert c.get("/admin/deectf/archive/..%2F..%2Fetc%2Fpasswd").status_code == 404
        c.post(
            "/admin/deectf/archive",
            data={"nonce": "n", "action": "delete", "name": names[0]},
        )
        assert not os.listdir(os.path.join(UP, "archives"))
        print("ALL OK")
finally:
    shutil.rmtree(UP, ignore_errors=True)
    os.remove(os.environ["DATABASE_URL"][len("sqlite:///") :])

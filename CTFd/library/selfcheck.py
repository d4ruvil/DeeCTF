# Self-check for the challenge library (D4) against a throwaway SQLite DB + temp upload folder. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/library/selfcheck.py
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
        from CTFd.models import Challenges, Flags, Tags, Users, db
        from CTFd.utils import set_config
        from CTFd.utils.security.signing import hmac
        from CTFd.utils.uploads import upload_file

        set_config("setup", True)
        set_config("ctf_name", "t_library Event")
        admin = Users(name="t_library_admin", email="a@x.x", password="p", type="admin")
        chal = Challenges(
            name="t_library_chal",
            category="crypto",
            value=321,
            state="visible",
            description="**desc**",
        )
        db.session.add_all([admin, chal])
        db.session.commit()
        db.session.add_all(
            [
                Flags(
                    challenge_id=chal.id,
                    type="static",
                    content="t_library{flag}",
                    data="case_insensitive",
                ),
                Tags(challenge_id=chal.id, value="easy"),
            ]
        )
        db.session.commit()
        f = io.BytesIO(b"cipher")
        f.filename = "cipher.txt"
        upload_file(file=f, challenge_id=chal.id, type="challenge")

        c = app.test_client()
        with c.session_transaction() as s:
            s["id"], s["hash"], s["nonce"] = admin.id, hmac(admin.password), "n"
        assert c.get("/admin/deectf/library").status_code == 200
        assert (
            c.post(
                "/admin/deectf/library/save", data={"nonce": "n", "ids": [chal.id]}
            ).status_code
            == 302
        )
        d = os.path.join(UP, "library", "t-library-chal")
        assert (
            os.path.isfile(os.path.join(d, "challenge.yml"))
            and open(os.path.join(d, "dist", "cipher.txt"), "rb").read() == b"cipher"
        )
        yml = open(os.path.join(d, "challenge.yml")).read()
        assert (
            "t_library{flag}" in yml
            and "t_library Event" in yml
            and "difficulty: easy" in yml
        ), yml
        r = c.get("/admin/deectf/library?q=t_library")
        assert (
            r.status_code == 200
            and b"Already exists" in r.data
            and b"contains flags" in r.data
        )
        # a library file is never reachable through /files/
        for p in (
            "library/t-library-chal/challenge.yml",
            "library/t-library-chal/dist/cipher.txt",
        ):
            assert c.get(f"/files/{p}").status_code == 404, p

        # delete from the event, import back from the library
        assert c.delete(
            f"/api/v1/challenges/{chal.id}", headers={"CSRF-Token": "n"}, json={}
        ).get_json()["success"]
        assert Challenges.query.filter_by(name="t_library_chal").count() == 0
        r = c.post(
            "/admin/deectf/library/import",
            data={"nonce": "n", "slugs": ["t-library-chal"], "state": "visible"},
        )
        assert r.status_code == 302 and "job=" in r.headers["Location"], r.headers.get(
            "Location"
        )
        job = r.headers["Location"].split("job=")[1].split("&")[0]
        for _ in range(200):
            j = c.get(f"/admin/challenges/bulk/api/job/{job}").get_json()
            if j["state"] == "done":
                break
            time.sleep(0.1)
        assert j["state"] == "done" and j["ok"] == 1 and not j["failed"], j
        db.session.expire_all()
        new = Challenges.query.filter_by(name="t_library_chal").one()
        assert new.value == 321 and new.category == "crypto"
        fl = Flags.query.filter_by(challenge_id=new.id).one()
        assert fl.content == "t_library{flag}" and fl.data == "case_insensitive"
        assert os.path.isdir(d), "import must not delete the library entry"
        # conflict: importing again without overwrite is skipped
        r = c.post(
            "/admin/deectf/library/import",
            data={"nonce": "n", "slugs": ["t-library-chal"]},
        )
        assert "Skipped" in r.headers["Location"] or "Skipped" in c.get(
            r.headers["Location"]
        ).get_data(as_text=True)

        # whole library as zip -> upload as a pack -> same entry back
        r = c.get("/admin/deectf/library/download")
        assert (
            r.status_code == 200
            and "deectf-library/t-library-chal/challenge.yml"
            in zipfile.ZipFile(io.BytesIO(r.data)).namelist()
        )
        shutil.rmtree(os.path.join(UP, "library"))
        c.post(
            "/admin/deectf/library/upload",
            data={"nonce": "n", "pack": (io.BytesIO(r.data), "lib.zip")},
            content_type="multipart/form-data",
        )
        assert os.path.isfile(os.path.join(d, "challenge.yml"))
        c.post(
            "/admin/deectf/library/delete",
            data={"nonce": "n", "slug": "t-library-chal"},
        )
        assert not os.path.exists(d)
        print("ALL OK")
finally:
    shutil.rmtree(UP, ignore_errors=True)
    os.remove(os.environ["DATABASE_URL"][len("sqlite:///") :])

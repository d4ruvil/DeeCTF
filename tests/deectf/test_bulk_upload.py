import io
import os
import zipfile
from unittest.mock import patch

from flask.testing import FlaskClient

from CTFd.models import ChallengeFiles, Challenges, Flags, Hints
from tests.deectf import SyncThread, admin
from tests.helpers import create_ctfd, destroy_ctfd

SAMPLE = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "CTFd",
    "bulk_upload",
    "samples",
    "crypto-message-in-a-bottle",
)


def _zip(folder):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p, _, fs in os.walk(folder):
            for f in fs:
                full = os.path.join(p, f)
                z.write(
                    full,
                    os.path.join(
                        "crypto-message-in-a-bottle", os.path.relpath(full, folder)
                    ),
                )
    buf.seek(0)
    return buf


def _nonce(c):
    with c.session_transaction() as s:
        return s["nonce"]


def test_sample_yml_imports(tmp_path):
    app = create_ctfd(
        enable_plugins=True
    )  # the sample is a "dynamic" challenge: a plugin, off in SAFE_MODE
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    with (
        app.app_context(),
        patch("CTFd.bulk_upload._platform_images", return_value=set()),
    ):  # no Docker
        c = admin(app)
        assert c.get("/admin/challenges/bulk").status_code == 200
        r = c.post(
            "/admin/challenges/bulk/api/upload",
            data={"file": (_zip(SAMPLE), "sample.zip"), "nonce": _nonce(c)},
            content_type="multipart/form-data",
        )
        assert r.status_code == 200, r.data
        up = r.get_json()
        rows = [x for x in up["rows"] if x.get("name") == "Message in a Bottle"]
        assert len(rows) == 1 and rows[0]["status"] == "ok", up["rows"]

        app.test_client_class = (
            FlaskClient  # the import's LocalAPI sets its own CSRF header
        )
        with patch("CTFd.bulk_upload.threading.Thread", SyncThread):
            r = c.post(
                f"/admin/challenges/bulk/api/{up['upload_id']}/import",
                json={"dirs": [rows[0]["dir"]]},
            )
        job = r.get_json()["job"]
        status = c.get(f"/admin/challenges/bulk/api/job/{job}").get_json()
        assert (
            status["state"] == "done" and status["ok"] == 1 and status["failed"] == 0
        ), status["log"]

        chal = Challenges.query.filter_by(name="Message in a Bottle").one()
        assert (chal.category, chal.type, chal.state) == ("Crypto", "dynamic", "hidden")
        assert [f.content for f in Flags.query.filter_by(challenge_id=chal.id)] == [
            "DeeCTF{r0t13_th3n_b4s364_ahoy}"
        ]
        assert Hints.query.filter_by(challenge_id=chal.id).count() == 2
        assert [
            os.path.basename(f.location)
            for f in ChallengeFiles.query.filter_by(challenge_id=chal.id)
        ] == ["bottle.txt"]
    destroy_ctfd(app)


def test_sample_downloads_are_served():
    app = create_ctfd()
    with app.app_context():
        c = admin(app)
        r = c.get("/deectf/samples/sample-challenge.yml")
        assert r.status_code == 200 and b"name:" in r.data
    destroy_ctfd(app)

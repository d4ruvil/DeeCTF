import os
from unittest.mock import patch

import yaml
from flask.testing import FlaskClient

from CTFd.models import Challenges, Flags, Hints, Tags
from tests.deectf import SyncThread, admin, post_form
from tests.helpers import create_ctfd, destroy_ctfd, gen_challenge, gen_flag, gen_hint


def test_library_save_then_import_round_trip(tmp_path):
    app = create_ctfd()
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    with app.app_context():
        cid = gen_challenge(
            app.db,
            name="Round Trip",
            category="Crypto",
            value=150,
            description="Decode me",
        ).id
        gen_flag(app.db, challenge_id=cid, content="DeeCTF{round_trip}")
        gen_hint(app.db, challenge_id=cid, content="try base64", cost=10)
        app.db.session.add(Tags(challenge_id=cid, value="easy"))
        app.db.session.commit()

        c = admin(app)
        r = post_form(c, "/admin/deectf/library/save", ids=str(cid))
        assert r.status_code == 302
        yml = tmp_path / "library" / "round-trip" / "challenge.yml"
        y = yaml.safe_load(yml.read_text())
        assert (
            y["name"] == "Round Trip"
            and y["flags"][0]["content"] == "DeeCTF{round_trip}"
        )
        assert c.get("/admin/deectf/library").status_code == 200

        # same name exists: skipped unless overwrite
        r = c.post(
            "/admin/deectf/library/import?json=1",
            data={"slugs": "round-trip", "nonce": _n(c)},
        )
        assert r.get_json() == {"job": None, "skipped": ["Round Trip"]}

        # delete the event copy, import it back from the library
        c.delete(f"/api/v1/challenges/{cid}", json={})
        assert Challenges.query.count() == 0
        app.test_client_class = (
            FlaskClient  # the import's LocalAPI sets its own CSRF header
        )
        with patch("CTFd.library.threading.Thread", SyncThread):
            r = c.post(
                "/admin/deectf/library/import?json=1",
                data={"slugs": "round-trip", "nonce": _n(c)},
            )
        assert r.get_json()["job"]
        new = Challenges.query.filter_by(name="Round Trip").one()
        assert (new.category, new.value, new.state) == ("Crypto", 150, "hidden")
        assert [f.content for f in Flags.query.filter_by(challenge_id=new.id)] == [
            "DeeCTF{round_trip}"
        ]
        assert [h.content for h in Hints.query.filter_by(challenge_id=new.id)] == [
            "try base64"
        ]
        assert os.path.isfile(yml)  # library entry kept after import
    destroy_ctfd(app)


def test_library_rejects_bad_slug(tmp_path):
    app = create_ctfd()
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    with app.app_context():
        c = admin(app)
        assert (
            post_form(c, "/admin/deectf/library/delete", slug="../etc").status_code
            == 404
        )
    destroy_ctfd(app)


def _n(c):
    with c.session_transaction() as s:
        return s["nonce"]

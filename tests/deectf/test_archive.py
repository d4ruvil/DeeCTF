import io
import os
import re
import zipfile
from unittest.mock import patch

from tests.deectf import SyncThread, admin, post_form
from tests.helpers import (
    create_ctfd,
    destroy_ctfd,
    gen_challenge,
    gen_flag,
    gen_solve,
    register_user,
)

FLAG = "DeeCTF{t_check_never_in_archive}"


def test_archive_built_without_flags_or_emails(tmp_path):
    app = create_ctfd()
    app.config["UPLOAD_FOLDER"] = str(tmp_path)
    with app.app_context():
        cid = gen_challenge(
            app.db, name="Visible One", description=f"Leaked by mistake: {FLAG}"
        ).id
        gen_flag(app.db, challenge_id=cid, content=FLAG)
        gen_challenge(app.db, name="Hidden One", state="hidden")
        register_user(app, name="solver", email="solver@examplectf.com")
        gen_solve(app.db, user_id=2, challenge_id=cid, provided=FLAG)

        c = admin(app)
        with patch("CTFd.archive.threading.Thread", SyncThread):
            r = post_form(c, "/admin/deectf/archive", action="build")
        assert r.status_code == 302
        names = [n for n in os.listdir(tmp_path / "archives") if n.endswith(".zip")]
        assert len(names) == 1
        page = c.get("/admin/deectf/archive")
        assert page.status_code == 200 and names[0].encode() in page.data

        r = c.get(f"/admin/deectf/archive/{names[0]}")
        assert r.status_code == 200
        z = zipfile.ZipFile(io.BytesIO(r.data))
        text = "".join(z.read(n).decode("utf-8", "replace") for n in z.namelist())
        assert "Visible One" in text and "solver" in text
        assert "Hidden One" not in text
        assert FLAG not in text and "DeeCTF{" not in text
        assert not re.search(r"[\w.+-]+@examplectf\.com", text)
        assert c.get("/admin/deectf/archive/..%2Fx.zip").status_code == 404
    destroy_ctfd(app)

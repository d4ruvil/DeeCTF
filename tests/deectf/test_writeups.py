from CTFd.utils import set_config
from tests.deectf import admin, post_form
from tests.helpers import (
    create_ctfd,
    destroy_ctfd,
    gen_challenge,
    gen_solve,
    login_as_user,
    register_user,
)


def test_writeups_disabled_gives_404():
    app = create_ctfd()
    with app.app_context():
        register_user(app)
        c = login_as_user(app)
        assert c.get("/writeups").status_code == 404
        assert c.get("/writeups/public").status_code == 404
        assert c.get("/writeups/1").status_code == 404
        assert admin(app).get("/admin/deectf/writeups").status_code == 200
    destroy_ctfd(app)


def test_writeups_enabled_submit_only_for_solved():
    app = create_ctfd()
    with app.app_context():
        solved = gen_challenge(app.db, name="solved").id
        unsolved = gen_challenge(app.db, name="unsolved").id
        register_user(app)
        register_user(app, name="other", email="other@examplectf.com")
        gen_solve(app.db, user_id=2, challenge_id=solved)
        set_config("writeups_enabled", "1")
        c = login_as_user(app)
        assert c.get("/writeups").status_code == 200
        assert (
            post_form(
                c, "/writeups", challenge_id=str(unsolved), content="x"
            ).status_code
            == 403
        )
        r = post_form(
            c, "/writeups", challenge_id=str(solved), content="my **writeup**"
        )
        assert r.status_code == 200 and b"Writeup saved" in r.data
        from CTFd.writeups import Writeups

        w = Writeups.query.one()
        assert c.get(f"/writeups/{w.id}").status_code == 200
        assert (
            login_as_user(app, name="other").get(f"/writeups/{w.id}").status_code == 404
        )
    destroy_ctfd(app)

from CTFd.models import Users
from CTFd.utils import set_config
from tests.helpers import (
    create_ctfd,
    destroy_ctfd,
    gen_challenge,
    gen_solve,
    register_user,
)


def test_certificate_verify_valid_vs_tampered():
    app = create_ctfd()
    with app.app_context():
        register_user(app, name="player", email="player@examplectf.com")
        uid = Users.query.filter_by(name="player").first().id
        gen_solve(app.db, user_id=uid, challenge_id=gen_challenge(app.db).id)
        from CTFd.certificates import code

        good = code(uid)
        c = app.test_client()
        assert c.get(f"/certificate/verify/{good}").status_code == 404  # off by default
        set_config("cert_enabled", "1")
        r = c.get(f"/certificate/verify/{good}")
        assert r.status_code == 200 and b"player" in r.data
        bad = good[:-1] + ("0" if good[-1] != "0" else "1")
        assert c.get(f"/certificate/verify/{bad}").status_code == 404
        assert (
            c.get(f"/certificate/verify/u{uid + 1}-{good.split('-')[1]}").status_code
            == 404
        )  # other account
        assert (
            c.get(f"/certificate/verify/t{uid}-{good.split('-')[1]}").status_code == 404
        )  # wrong kind
    destroy_ctfd(app)

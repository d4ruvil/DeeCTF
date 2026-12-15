from CTFd.models import Awards
from tests.deectf import admin, post_form
from tests.helpers import (
    create_ctfd,
    destroy_ctfd,
    gen_challenge,
    gen_flag,
    login_as_user,
    register_user,
)


def _solve(app, user, cid):
    c = login_as_user(app, name=user)
    r = c.post(
        "/api/v1/challenges/attempt", json={"challenge_id": cid, "submission": "flag"}
    )
    assert r.get_json()["data"]["status"] == "correct"


def _setup(app):
    cid = gen_challenge(app.db, value=100).id
    gen_flag(app.db, challenge_id=cid, content="flag")
    for n in ("first", "second"):
        register_user(app, name=n, email=f"{n}@examplectf.com")
    return cid


def test_blood_off_by_default():
    app = create_ctfd()
    with app.app_context():
        cid = _setup(app)
        _solve(app, "first", cid)
        assert Awards.query.count() == 0
        assert admin(app).get("/admin/blood").status_code == 200
    destroy_ctfd(app)


def test_blood_enabled_gives_30_percent_to_first_solver():
    app = create_ctfd()
    with app.app_context():
        cid = _setup(app)
        r = post_form(
            admin(app),
            "/admin/blood",
            action="settings",
            enabled="1",
            pct1="30",
            pct2="20",
            pct3="10",
        )
        assert r.status_code == 302
        _solve(app, "first", cid)
        _solve(app, "second", cid)
        got = {(a.user.name, a.value) for a in Awards.query}
        assert got == {("first", 30), ("second", 20)}
        assert Awards.query.filter_by(value=30).first().name.startswith("First blood")
        # the scoreboard counts it
        board = admin(app).get("/api/v1/scoreboard").get_json()["data"]
        assert {e["name"]: e["score"] for e in board}["first"] == 130
    destroy_ctfd(app)

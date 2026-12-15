from CTFd.models import Users
from tests.deectf import admin, post_form
from tests.helpers import (
    create_ctfd,
    destroy_ctfd,
    gen_challenge,
    login_as_user,
    register_user,
)


def test_author_only_reaches_own_challenge():
    app = create_ctfd()
    with app.app_context():
        mine = gen_challenge(app.db, name="mine").id
        other = gen_challenge(app.db, name="other").id
        register_user(app, name="author")
        a = admin(app)
        assert (
            b"now author"
            in post_form(
                a, "/admin/roles", action="add", user="author", role="author"
            ).data
        )
        post_form(
            a, "/admin/roles", action="own", user="author", challenge_id=str(mine)
        )

        c = login_as_user(app, name="author")
        assert c.get(f"/admin/challenges/{mine}").status_code == 200
        assert c.get(f"/admin/challenges/{other}").status_code == 403
        assert c.get("/admin/users").status_code == 403
        assert (
            c.patch(f"/api/v1/challenges/{other}", json={"name": "pwned"}).status_code
            == 403
        )
        assert (
            c.patch(f"/api/v1/challenges/{mine}", json={"name": "renamed"}).status_code
            == 200
        )
        listed = c.get("/api/v1/challenges?view=admin").get_json()["data"]
        assert [x["id"] for x in listed] == [mine]
        from CTFd.roles import StaffAudit

        assert (
            StaffAudit.query.filter_by(
                method="PATCH", object_id=str(mine), status=200
            ).count()
            == 1
        )
        assert a.get("/admin/roles").status_code == 200
    destroy_ctfd(app)


def test_admins_cannot_get_a_role_and_players_stay_players():
    app = create_ctfd()
    with app.app_context():
        register_user(app)
        a = admin(app)
        assert (
            b"cannot get a role"
            in post_form(
                a, "/admin/roles", action="add", user="admin", role="judge"
            ).data
        )
        assert login_as_user(app).get("/admin/challenges").status_code in (302, 403)
        assert Users.query.filter_by(name="admin").first().type == "admin"
    destroy_ctfd(app)

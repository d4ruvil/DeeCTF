from CTFd.models import AudienceMembers, Brackets, Modules, Users
from tests.deectf import admin, post_form
from tests.helpers import (
    create_ctfd,
    destroy_ctfd,
    gen_challenge,
    login_as_user,
    register_user,
)


def test_tracks_admin_page_add_rename_delete():
    app = create_ctfd()
    with app.app_context():
        c = admin(app)
        assert c.get("/admin/tracks").status_code == 200
        assert (
            post_form(c, "/admin/tracks", action="add", name="Student").status_code
            == 302
        )
        assert (
            b"already exists"
            in post_form(c, "/admin/tracks", action="add", name="student").data
        )
        post_form(c, "/admin/tracks", action="rename", name="Student", new="Beginner")
        assert Brackets.query.filter_by(name="Beginner").count() == 1
        assert Modules.query.filter_by(name="Beginner").count() == 1
        post_form(c, "/admin/tracks", action="delete", name="Beginner")
        assert Brackets.query.count() == 0
        assert c.get("/admin/tracks").status_code == 200
    destroy_ctfd(app)


def test_tracks_player_choice_sets_audience_and_visibility():
    app = create_ctfd()
    with app.app_context():
        a = admin(app)
        post_form(a, "/admin/tracks", action="add", name="Student")
        post_form(
            a, "/admin/tracks", action="add", name="Pro"
        )  # once brackets exist, CTFd makes everyone pick one
        bracket = Brackets.query.filter_by(name="Student").first()
        pro_bracket = Brackets.query.filter_by(name="Pro").first().id
        module = Modules.query.filter_by(name="Student").first()
        gen_challenge(app.db, name="student_only", module_id=module.id)
        gen_challenge(app.db, name="for_all")

        register_user(
            app, name="stu", email="stu@examplectf.com", bracket_id=bracket.id
        )
        register_user(
            app, name="pro", email="pro@examplectf.com", bracket_id=pro_bracket
        )
        stu = Users.query.filter_by(name="stu").first()
        assert stu.bracket_id == bracket.id
        assert AudienceMembers.query.filter_by(user_id=stu.id).count() == 1

        def names(user):
            r = login_as_user(app, name=user).get("/api/v1/challenges")
            assert r.status_code == 200
            return {c["name"] for c in r.get_json()["data"]}

        assert names("stu") == {"student_only", "for_all"}
        assert names("pro") == {"for_all"}
    destroy_ctfd(app)

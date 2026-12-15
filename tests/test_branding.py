import re
from html import unescape

from CTFd.cache import clear_pages
from CTFd.models import Pages, db
from CTFd.utils.config.pages import _LEGACY_HOME
from tests.helpers import create_ctfd, destroy_ctfd, login_as_user, setup_ctfd


def check_brand(client, path):
    response = client.get(path)
    assert response.status_code == 200, path
    html = response.get_data(as_text=True)
    html = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", html, flags=re.S)
    text = unescape(re.sub(r"<[^>]*>", "", html))
    assert "DeeCTF" in text, path
    assert "ctfd" not in text.lower(), path
    assert "docs.ctfd.io" not in html, path


def test_deectf_pages():
    app = create_ctfd(setup=False)
    try:
        check_brand(app.test_client(), "/setup")
        setup_ctfd(app, ctf_name="CTFd")
        with app.app_context():
            client = app.test_client()
            for path in ("/", "/login", "/register", "/scoreboard", "/users"):
                check_brand(client, path)
            for asset in ("dee.css", "dee.svg", "summit.svg"):
                assert client.get("/themes/core/static/" + asset).status_code == 200

            page = Pages.query.filter_by(route="index").one()
            page_id = page.id
            page.content = _LEGACY_HOME.format(
                banner="/themes/core/static/img/logo.png?d=old"
            )
            db.session.commit()
            clear_pages()
            check_brand(client, "/")
            with login_as_user(app, "admin") as admin:
                for path in (
                    "/admin/help",
                    "/admin/config",
                    "/admin/pages",
                    "/admin/pages/new",
                    f"/admin/pages/{page_id}",
                    "/admin/reset",
                    "/admin/challenges",
                    "/admin/users",
                    "/challenges",
                    "/settings",
                ):
                    check_brand(admin, path)
            page = Pages.query.filter_by(route="index").one()
            page.content = "<p>Custom event welcome</p>"
            db.session.commit()
            clear_pages()
            assert b"Custom event welcome" in client.get("/").data
    finally:
        destroy_ctfd(app)

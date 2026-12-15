from urllib.parse import urlsplit

from flask import current_app, url_for

from CTFd.cache import cache
from CTFd.models import Pages, db
from CTFd.utils import get_config, markdown
from CTFd.utils.dates import isoformat, unix_time_to_utc
from CTFd.utils.formatters import safe_format
from CTFd.utils.security.sanitize import sanitize_html


def format_variables(content):
    ctf_name = get_config("ctf_name")
    ctf_description = get_config("ctf_description")
    ctf_start = get_config("start")
    if ctf_start:
        ctf_start = isoformat(unix_time_to_utc(int(ctf_start)))

    ctf_end = get_config("end")
    if ctf_end:
        ctf_end = isoformat(unix_time_to_utc(int(ctf_end)))

    ctf_freeze = get_config("freeze")
    if ctf_freeze:
        ctf_freeze = isoformat(unix_time_to_utc(int(ctf_freeze)))

    content = safe_format(
        content,
        ctf_name=ctf_name,
        ctf_description=ctf_description,
        ctf_start=ctf_start,
        ctf_end=ctf_end,
        ctf_freeze=ctf_freeze,
    )
    return content


def build_html(html, sanitize=False):
    html = format_variables(html)
    if (
        current_app.config["HTML_SANITIZATION"] is True
        or bool(get_config("html_sanitization")) is True
        or sanitize is True
    ):
        html = sanitize_html(html)
    return html


def build_markdown(md, sanitize=False):
    html = markdown(md)
    html = format_variables(html)
    if (
        current_app.config["HTML_SANITIZATION"] is True
        or bool(get_config("html_sanitization")) is True
        or sanitize is True
    ):
        html = sanitize_html(html)
    return html


@cache.memoize()
def get_pages():
    db_pages = Pages.query.filter(
        Pages.route != "index", Pages.draft.isnot(True), Pages.hidden.isnot(True)
    ).all()
    return db_pages


@cache.memoize()
def get_page(route):
    page = db.session.execute(
        Pages.__table__.select()
        .where(Pages.route == route)
        .where(Pages.draft.isnot(True))
    ).fetchone()
    if page:
        # Convert the row into a transient ORM object so this change isn't commited accidentally
        p = Pages(**page)
        apply_home_branding(p)
        return p
    return None


def home_content(banner=None):
    artwork = banner or url_for("views.themes_beta", theme="core", path="summit.svg")
    challenges = url_for("challenges.listing")
    return f"""<div class="dee-home">
    <div>
        <p class="dee-label">Capture the flag</p>
        <h1>Dee<span>CTF</span></h1>
        <p>Choose a challenge, find the flag and submit it to earn points.</p>
        <a class="btn btn-primary" href="{challenges}">View challenges &rarr;</a>
    </div>
    <img src="{artwork}" alt="">
</div>"""


# Only replace the untouched starter page. Keep edited pages and custom banners.
_LEGACY_HOME = """<div class="row">
    <div class="col-md-6 offset-md-3">
        <img class="w-100 mx-auto d-block" style="max-width: 500px;padding: 50px;padding-top: 14vh;" src="{banner}" />
        <h3 class="text-center">
            <p>A cool CTF platform from <a href="https://ctfd.io">ctfd.io</a></p>
            <p>Follow us on social media:</p>
            <a href="https://twitter.com/ctfdio"><i class="fab fa-twitter fa-2x" aria-hidden="true"></i></a>&nbsp;
            <a href="https://facebook.com/ctfdio"><i class="fab fa-facebook fa-2x" aria-hidden="true"></i></a>&nbsp;
            <a href="https://github.com/ctfd"><i class="fab fa-github fa-2x" aria-hidden="true"></i></a>
        </h3>
        <br>
        <h4 class="text-center">
            <a href="admin">Click here</a> to login and setup your CTF
        </h4>
    </div>
</div>"""


def apply_home_branding(page):
    """Adapt only the original index on detached page objects."""
    if page.route != "index":
        return
    if (page.title or "").strip().lower() == "ctfd":
        page.title = "DeeCTF"
    location = get_config("ctf_banner")
    banner = url_for("views.files", path=location) if location else None
    # The asset cache key can change across deployments and theme switches.
    prefix, suffix = _LEGACY_HOME.split("{banner}")
    content = page.content or ""
    if not (content.startswith(prefix) and content.endswith(suffix)):
        return
    src = content[len(prefix) : -len(suffix)]
    paths = {
        urlsplit(url_for("views.themes", theme=theme, path="img/logo.png")).path
        for theme in ("core", "core-deprecated")
    }
    if banner:
        paths.add(urlsplit(banner).path)
    if (
        src.startswith("/")
        and not src.startswith("//")
        and src.partition("?")[0] in paths
    ):
        page.content = home_content(banner)

"""
library (D4): Admin -> DeeCTF -> Library. Reuse challenges across events.

Library = UPLOAD_FOLDER/library/<slug>/, each folder in the SAME format Bulk Upload imports
(challenge.yml + dist/ + Dockerfile/src when known). Import reuses the Bulk Upload pipeline
(bulk_upload._run: docker build + create/update through CTFd's API) on a temp copy, because
_run deletes its folder after a clean import. The library holds FLAGS: admin-only, and it is
never a Files row, so /files/ cannot serve it.
"""

import os
import secrets
import shutil
import tempfile
import threading
import time
import zipfile

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from CTFd import bulk_upload as bu
from CTFd.bulk_upload import deploy, ymlform
from CTFd.cache import cache
from CTFd.models import ChallengeFiles, Challenges, ChallengeTopics, Flags, Hints, Tags
from CTFd.utils import get_config
from CTFd.utils.config.pages import build_markdown
from CTFd.utils.decorators import admins_only
from CTFd.utils.uploads import get_uploader

bp = Blueprint("library", __name__, template_folder="templates")
KEEP = (
    "Dockerfile",
    "src",
    "solution",
)  # kept on re-save: the event DB doesn't know them


def lib():
    return os.path.join(current_app.config["UPLOAD_FOLDER"], "library")


def _entry(slug):
    if not slug or slug != bu._slug(slug):
        abort(404)
    d = os.path.join(lib(), slug)
    if not os.path.isfile(os.path.join(d, "challenge.yml")):
        abort(404)
    return d


# ---------------------------------------------------------------- export (event -> library)
def to_yml(c, author=""):
    """Challenge row -> challenge.yml dict that deploy.load/validate/upload accept."""
    tags = [t.value for t in Tags.query.filter_by(challenge_id=c.id)]
    diffs = {x.lower() for x in bu._form_opts()["difficulties"]}
    y = {
        "version": "0.1",
        "name": c.name,
        "author": author,
        "category": c.category,
        "description": ymlform.Block(
            (c.description or "").replace("\r\n", "\n").strip() + "\n"
        ),
        "type": c.type,
    }
    if c.type == "dynamic":
        y["extra"] = {
            "initial": c.initial,
            "decay": c.decay,
            "minimum": c.minimum,
            "decay_function": c.function,
        }
    elif c.type == "container":
        from CTFd.containers.utils import build_flag_pattern

        dyn = (c.container_decay or 0) > 0
        y["extra"] = {
            "scoring_type": "dynamic" if dyn else "standard",
            "initial": c.container_initial,
            "decay": c.container_decay,
            "minimum": c.container_minimum,
            "decay_function": c.decay_function or "linear",
            "image": c.image,
            "internal_ports": str(c.internal_ports or c.internal_port),
            "connection_type": c.container_connection_type,
            "flag_pattern": build_flag_pattern(
                c.flag_mode, c.flag_prefix, c.flag_suffix, c.random_flag_length
            ),
        }
        if c.command:
            y["extra"]["command"] = c.command
        if not dyn:
            y["value"] = c.value
    else:
        y["value"] = c.value
    y["flags"] = (
        []
        if c.type == "container"
        else [
            {"type": f.type, "content": f.content, "data": f.data or "case_sensitive"}
            for f in Flags.query.filter_by(challenge_id=c.id)
        ]
    )
    y["files"] = []
    y["hints"] = [
        {"content": h.content, "cost": h.cost or 0}
        for h in Hints.query.filter_by(challenge_id=c.id)
    ]
    y["tags"] = tags
    y["topics"] = [
        t.topic.value for t in ChallengeTopics.query.filter_by(challenge_id=c.id)
    ]
    y["attempts"] = c.max_attempts or 0
    if c.connection_info:
        y["connection_info"] = c.connection_info
    y["state"], y["track"] = (
        "hidden",
        "All",
    )  # a track name may not exist on the next server
    y["library"] = {
        "event": get_config("ctf_name") or "",
        "date": time.strftime(
            "%Y-%m-%d", time.gmtime(int(get_config("start") or time.time()))
        ),
        "category": c.category,
        "difficulty": next((t for t in tags if t.lower() in diffs), ""),
        "author": author,
    }
    return y


def save(c):
    """Export one challenge to the library. -> slug"""
    slug = bu._slug(c.name)
    d = os.path.join(lib(), slug)
    author = ""
    if os.path.isfile(os.path.join(d, "challenge.yml")):
        author = str(deploy.load(d).get("author") or "")
    os.makedirs(d, exist_ok=True)
    if not any(
        os.path.exists(os.path.join(d, k)) for k in KEEP
    ):  # source known from an author submission?
        for m in bu._metas():
            if m.get("name", "").strip().lower() == c.name.strip().lower():
                author = author or m.get("author", "")
                sub = os.path.join(bu._subs(), m["id"])
                for src in [os.path.join(sub, x) for x in os.listdir(sub)]:
                    for k in KEEP:
                        p = os.path.join(src, k)
                        if os.path.isdir(p):
                            shutil.copytree(p, os.path.join(d, k), symlinks=True)
                        elif os.path.isfile(p):
                            shutil.copy(p, os.path.join(d, k))
                break
    y = to_yml(c, author)
    dist = os.path.join(d, "dist")
    shutil.rmtree(dist, ignore_errors=True)
    os.makedirs(dist)
    uploader = get_uploader()
    for f in ChallengeFiles.query.filter_by(challenge_id=c.id):
        base = os.path.basename(f.location)
        with (
            uploader.open(f.location) as src,
            open(os.path.join(dist, base), "wb") as dst,
        ):
            shutil.copyfileobj(src, dst)
        y["files"].append(f"dist/{base}")
    with open(os.path.join(d, "challenge.yml"), "w") as fh:
        ymlform.dump(
            y, fh, "# DeeCTF challenge library. CONTAINS THE FLAG: keep private.\n"
        )
    return slug


# ---------------------------------------------------------------- browse
def entries():
    have = {c.name for c in Challenges.query.with_entities(Challenges.name)}
    out = []
    for slug in sorted(os.listdir(lib())) if os.path.isdir(lib()) else []:
        d = os.path.join(lib(), slug)
        if not os.path.isfile(os.path.join(d, "challenge.yml")):
            continue
        try:
            c = deploy.load(d)
            probs = deploy.validate(c, None)
        except Exception as e:  # noqa: BLE001  broken yml
            out.append(
                {
                    "slug": slug,
                    "name": slug,
                    "problems": [f"challenge.yml: {e}"],
                    "meta": {},
                    "tags": [],
                    "files": [],
                }
            )
            continue
        files = sorted(
            os.path.relpath(os.path.join(p, f), d)
            for p, _, fs in os.walk(d)
            for f in fs
            if f != "challenge.yml"
        )
        out.append(
            {
                "slug": slug,
                "name": c.get("name"),
                "category": c.get("category"),
                "type": c.get("type"),
                "value": c.get("value") or c["extra"].get("initial"),
                "tags": [str(t) for t in c.get("tags") or []],
                "meta": c.get("library") or {},
                "problems": probs,
                "conflict": c.get("name") in have,
                "description": str(c.get("description") or ""),
                "files": files,
            }
        )
    return out


@bp.route("/admin/deectf/library")
@admins_only
def page():
    rows = entries()
    q, cat, tag, ev = (
        request.args.get(k, "").strip() for k in ("q", "category", "tag", "event")
    )
    shown = [
        r
        for r in rows
        if (
            not q
            or q.lower() in (str(r["name"]) + " " + r.get("description", "")).lower()
        )
        and (not cat or r.get("category") == cat)
        and (not tag or tag in r["tags"])
        and (not ev or r["meta"].get("event") == ev)
    ]
    for r in shown:
        r["html"] = build_markdown(r.get("description", ""), sanitize=True)
    opts = lambda f: sorted({x for r in rows for x in f(r) if x})  # noqa: E731
    return render_template(
        "library/page.html",
        rows=shown,
        total=len(rows),
        q=q,
        cat=cat,
        tag=tag,
        ev=ev,
        cats=opts(lambda r: [r.get("category")]),
        tags=opts(lambda r: r["tags"]),
        events=opts(lambda r: [r["meta"].get("event")]),
        chals=Challenges.query.order_by(Challenges.category, Challenges.name).all(),
        job=request.args.get("job", ""),
        msg=request.args.get("msg", ""),
    )


# ---------------------------------------------------------------- actions
@bp.route("/admin/deectf/library/save", methods=["POST"])
@admins_only
def save_route():
    q = Challenges.query
    if "all" not in request.form:
        q = q.filter(
            Challenges.id.in_(
                [int(x) for x in request.form.getlist("ids") if x.isdigit()]
            )
        )
    n = sum(1 for c in q.all() if save(c))
    return redirect(
        url_for("library.page", msg=f"{n} challenge(s) saved to the library")
    )


@bp.route("/admin/deectf/library/delete", methods=["POST"])
@admins_only
def delete():
    shutil.rmtree(_entry(request.form.get("slug")))
    return redirect(url_for("library.page", msg="Deleted from the library"))


def start_import(slugs, state, overwrite, user_id):
    """Copy the chosen entries to a Bulk Upload work dir and run its import job. -> (job, skipped names)"""
    have = {c.name for c in Challenges.query.with_entities(Challenges.name)}
    root = os.path.join(bu.WORK, secrets.token_hex(16))
    os.makedirs(root)
    dirs, skipped = [], []
    for slug in slugs:
        d = _entry(slug)
        name = deploy.load(d).get("name")
        if name in have and not overwrite:
            skipped.append(name)
            continue
        shutil.copytree(d, os.path.join(root, slug), symlinks=True)
        dirs.append(slug)
    if not dirs:
        shutil.rmtree(root)
        return None, skipped
    job = secrets.token_hex(8)
    cache.set(
        bu._job_key(job),
        {"state": "running", "ok": 0, "failed": 0, "log": ["Starting…"]},
        timeout=bu.KEEP_SECONDS,
    )
    threading.Thread(
        target=bu._run,
        daemon=True,
        args=(current_app._get_current_object(), job, root, dirs, state, user_id),
    ).start()
    return job, skipped


@bp.route("/admin/deectf/library/import", methods=["POST"])
@admins_only
def import_route():
    job, skipped = start_import(
        request.form.getlist("slugs"),
        "visible" if request.form.get("state") == "visible" else "hidden",
        "overwrite" in request.form,
        session["id"],
    )
    msg = (
        f"Skipped (same name exists, tick overwrite to update it): {', '.join(skipped)}"
        if skipped
        else ""
    )
    if request.is_json or request.args.get("json"):
        return jsonify({"job": job, "skipped": skipped})
    return redirect(
        url_for(
            "library.page",
            job=job or "",
            msg=msg or ("" if job else "Nothing selected"),
        )
    )


@bp.route("/admin/deectf/library/upload", methods=["POST"])
@admins_only
def upload():
    """A zip of many challenge folders (a library pack) -> library entries (same name = replaced)."""
    f = request.files.get("pack")
    if not (f and f.filename.lower().endswith(".zip")):
        return redirect(url_for("library.page", msg="Upload a .zip"))
    os.makedirs(bu.WORK, exist_ok=True)
    tmp = tempfile.mkdtemp(dir=bu.WORK)
    try:
        try:
            bu._extract(f.stream, tmp)
        except (ValueError, zipfile.BadZipFile) as e:
            return redirect(url_for("library.page", msg=f"Bad zip: {e}"))
        n = 0
        for d in deploy.find_challenges(tmp):
            try:
                name = deploy.load(d).get("name")
            except Exception:  # noqa: BLE001, S112
                continue
            dest = os.path.join(lib(), bu._slug(str(name or os.path.basename(d))))
            shutil.rmtree(dest, ignore_errors=True)
            shutil.copytree(d, dest, symlinks=True)
            n += 1
        return redirect(
            url_for("library.page", msg=f"{n} challenge(s) added to the library")
        )
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@bp.route("/admin/deectf/library/download")
@admins_only
def download_all():
    os.makedirs(lib(), exist_ok=True)
    return send_file(
        bu._zip_dir(lib(), "deectf-library"),
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"deectf-library-{time.strftime('%Y%m%d')}.zip",
    )


def load(app):
    app.register_blueprint(bp)
    app.jinja_env.globals["deectf_admin_links"].append(("library.page", "Library"))

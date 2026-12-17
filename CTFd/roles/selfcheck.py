# Self-check for staff roles against a throwaway SQLite DB. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/roles/selfcheck.py
import os
import tempfile

os.environ["DATABASE_URL"] = "sqlite:///" + tempfile.mktemp(suffix=".db")
os.environ.pop("REDIS_URL", None)

from CTFd import create_app  # noqa: E402
from CTFd.config import TestingConfig  # noqa: E402


class C(TestingConfig):
    SQLALCHEMY_DATABASE_URI = os.environ["DATABASE_URL"]
    CACHE_TYPE = "simple"
    SAFE_MODE = False


app = create_app(C)
with app.app_context():
    from CTFd.models import Challenges, Flags, Users, db
    from CTFd.roles import CHAL_SUBS, ChallengeOwners, StaffAudit, StaffRoles
    from CTFd.utils import set_config
    from CTFd.utils.security.signing import hmac

    set_config("user_mode", "users")
    set_config("setup", True)

    def mk(name, type="user", role=None):
        u = Users(name=name, email=name + "@x.x", password="p", type=type)
        db.session.add(u)
        db.session.commit()
        if role:
            db.session.add(StaffRoles(user_id=u.id, role=role))
            db.session.commit()
        return u.id

    admin, author, author2, support, judge, player = (
        mk("t_roles_admin", "admin"),
        mk("t_roles_author", role="author"),
        mk("t_roles_author2", role="author"),
        mk("t_roles_support", role="support"),
        mk("t_roles_judge", role="judge"),
        mk("t_roles_player"),
    )
    other = Challenges(
        name="t_roles_other", category="x", description="x", value=1, state="hidden"
    )
    db.session.add(other)
    db.session.commit()
    other_id = other.id
    db.session.add(Flags(challenge_id=other_id, type="static", content="flag{other}"))
    db.session.commit()

    def client(uid):
        c = app.test_client()
        u = Users.query.get(uid)
        with c.session_transaction() as s:
            s["id"], s["hash"], s["nonce"] = uid, hmac(u.password), "n"
        return c

    H = {"CSRF-Token": "n"}
    J = {
        "Content-Type": "application/json"
    }  # admins_only answers 403 (not a login redirect) to JSON

    def st(r, want, what):
        assert r.status_code == want, (what, r.status_code, r.data[:300])

    # ---- author
    a = client(author)
    r = a.post(
        "/api/v1/challenges",
        json={
            "name": "t_roles_mine",
            "category": "x",
            "description": "d",
            "value": 10,
            "state": "hidden",
            "type": "standard",
        },
        headers=H,
    )
    st(r, 200, "author creates")
    mine = r.get_json()["data"]["id"]
    assert ChallengeOwners.query.get(mine).user_id == author
    st(
        a.patch(f"/api/v1/challenges/{mine}", json={"value": 20}, headers=H),
        200,
        "author edits own",
    )
    st(
        a.post(
            "/api/v1/flags",
            json={"challenge": mine, "type": "static", "content": "flag{x}"},
            headers=H,
        ),
        200,
        "own flag",
    )
    st(a.get(f"/api/v1/challenges/{mine}"), 200, "author views own hidden")
    st(a.get(f"/admin/challenges/{mine}"), 200, "author opens own page")
    st(a.get(f"/api/v1/submissions?challenge_id={mine}"), 200, "own submissions")
    st(
        a.patch(f"/api/v1/challenges/{other_id}", json={"value": 99}, headers=H),
        403,
        "author edits other",
    )
    st(a.get(f"/admin/challenges/{other_id}"), 403, "author opens other page")
    st(a.get(f"/api/v1/challenges/{other_id}/flags", headers=J), 403, "other's flags")
    st(a.get("/api/v1/flags", headers=J), 403, "all flags")
    st(
        a.post(
            "/api/v1/flags",
            json={"challenge": other_id, "type": "static", "content": "z"},
            headers=H,
        ),
        403,
        "flag on other",
    )
    fid = Flags.query.filter_by(challenge_id=other_id).first().id
    st(a.get(f"/api/v1/flags/{fid}", headers=J), 403, "other's flag by id")
    st(a.get("/api/v1/submissions", headers=J), 403, "all submissions")
    st(
        a.get("/api/v1/users", headers={"Accept": "application/json"}),
        200,
        "player user list still public",
    )
    st(a.get("/admin/users"), 403, "author lists users")
    st(a.get("/admin/config"), 403, "author opens config")
    st(a.get("/admin/roles"), 302, "author opens roles (denied: login redirect)")
    page = a.get("/admin/challenges")
    st(page, 200, "author challenge list")
    assert b"t_roles_mine" in page.data and b"t_roles_other" not in page.data
    lst = a.get("/api/v1/challenges?view=admin").get_json()["data"]
    assert [c["id"] for c in lst] == [mine], lst
    assert b"Config" not in page.data.split(b"</nav>")[0]
    st(
        client(author2).patch(
            f"/api/v1/challenges/{mine}", json={"value": 1}, headers=H
        ),
        403,
        "other author",
    )
    # another challenge's name never reaches an author: not in any page or API response, nor in a template context
    # (own challenge requires the other one, so the requirements editor has a reason to name it)
    Challenges.query.get(mine).requirements = {"prerequisites": [other_id]}
    db.session.commit()
    contexts, orig_update = [], app.update_template_context
    app.update_template_context = lambda ctx: (
        orig_update(ctx) or contexts.append(ctx.get("challenges"))
    )
    for url in [
        "/admin/challenges",
        f"/admin/challenges/{mine}",
        "/admin/challenges/new",
        f"/admin/challenges/preview/{mine}",
        "/admin",
        "/challenges",
        "/api/v1/challenges",
        "/api/v1/challenges?view=admin",
        f"/api/v1/challenges/{mine}",
        "/api/v1/challenges/types",
        "/api/v1/topics",
        "/api/v1/modules",
        f"/api/v1/submissions?challenge_id={mine}",
        "/api/v1/flags/types",
    ] + [f"/api/v1/challenges/{mine}/{s}" for s in CHAL_SUBS]:
        r = a.get(url, headers=J if url.startswith("/api/") else {})
        assert b"t_roles_other" not in r.data, (url, r.status_code)
    app.update_template_context = orig_update
    assert any(contexts) and all("t_roles_other" not in repr(c) for c in contexts), (
        contexts
    )
    nav = a.get(f"/admin/challenges/{mine}").data.split(b"</nav>")[0]
    assert b">DeeCTF</a>" not in nav, "empty DeeCTF dropdown shown to an author"

    # ---- support
    s = client(support)
    st(s.get("/admin/users"), 200, "support lists users")
    st(s.get(f"/admin/users/{player}"), 200, "support user page")
    st(s.get(f"/api/v1/users/{player}"), 200, "support user api")
    r = s.patch(
        f"/api/v1/users/{player}",
        json={"name": "t_roles_player", "type": "admin", "password": "newpass123"},
        headers=H,
    )
    st(r, 200, "support resets password")
    db.session.expire_all()
    assert Users.query.get(player).type == "user"  # only the password went through
    st(
        s.patch(f"/api/v1/users/{admin}", json={"password": "pwned1234"}, headers=H),
        403,
        "support resets admin",
    )
    st(
        s.patch(f"/api/v1/users/{judge}", json={"password": "pwned1234"}, headers=H),
        403,
        "support resets staff",
    )
    st(
        s.patch(f"/api/v1/users/{player}", json={"banned": True}, headers=H),
        403,
        "support bans",
    )
    st(s.get("/admin/submissions"), 200, "support submissions")
    st(
        s.post(
            "/api/v1/notifications",
            json={"title": "t_roles", "content": "hi"},
            headers=H,
        ),
        200,
        "support notifies",
    )
    st(s.get("/admin/config"), 403, "support config")
    st(
        s.patch(f"/api/v1/challenges/{mine}", json={"value": 5}, headers=H),
        403,
        "support edits challenge",
    )
    st(s.get("/admin/challenges"), 403, "support challenge list")

    # ---- judge
    j = client(judge)
    st(j.get("/admin/scoreboard"), 200, "judge scoreboard")
    if "anticheat.index" in app.view_functions:
        assert (
            b'href="/admin/anticheat"'
            in j.get("/admin/scoreboard").data.split(b"</nav>")[0]
        ), "judge: sidebar shows allowed DeeCTF links"
    st(j.get("/admin/submissions"), 200, "judge submissions")
    st(j.get("/api/v1/submissions"), 200, "judge submissions api")
    st(
        j.patch(f"/api/v1/challenges/{mine}", json={"value": 5}, headers=H),
        403,
        "judge edits challenge",
    )
    st(
        j.post("/api/v1/challenges", json={"name": "t_roles_j"}, headers=H),
        403,
        "judge creates challenge",
    )
    st(j.get("/admin/users"), 403, "judge users")
    st(j.get("/admin"), 302, "judge /admin redirect")
    if "anticheat.index" in app.view_functions:
        st(j.get("/admin/anticheat"), 200, "judge anticheat")
        st(
            j.post(
                "/admin/anticheat",
                data={
                    "nonce": "n",
                    "action": "case",
                    "key": "t_roles_case",
                    "status": "dismissed",
                },
            ),
            302,
            "judge case status",
        )
        st(
            j.post(
                "/admin/anticheat",
                data={"nonce": "n", "action": "settings", "fast_seconds": "1"},
            ),
            302,
            "judge settings denied (login redirect)",
        )
        from CTFd.utils import get_config

        assert str(get_config("anticheat_fast_seconds")) != "1"

    # ---- normal user and owner admin
    p = client(player)
    st(p.get("/api/v1/flags", headers=J), 403, "player api")
    st(p.get("/admin/config"), 302, "player admin page redirects to login")
    st(p.get("/admin/challenges"), 302, "player admin challenges")
    ad = client(admin)
    st(ad.get("/admin/config"), 200, "admin config")
    st(ad.get("/admin/roles"), 200, "admin roles page")
    st(
        ad.patch(f"/api/v1/challenges/{other_id}", json={"value": 3}, headers=H),
        200,
        "admin edits any",
    )
    assert len(ad.get("/api/v1/challenges?view=admin").get_json()["data"]) == 2
    assert b"Config" in ad.get("/admin/challenges").data
    r = ad.post(
        "/admin/roles",
        data={"nonce": "n", "action": "add", "user": "t_roles_admin", "role": "judge"},
    )
    assert b"cannot get a role" in r.data and not StaffRoles.query.get(admin)
    ad.post(
        "/admin/roles",
        data={
            "nonce": "n",
            "action": "own",
            "user": "t_roles_author2",
            "challenge_id": other_id,
        },
    )
    st(
        client(author2).patch(
            f"/api/v1/challenges/{other_id}", json={"value": 4}, headers=H
        ),
        200,
        "assigned author",
    )

    # ---- audit log
    log = {(x.user_id, x.method, x.endpoint) for x in StaffAudit.query}
    assert (author, "PATCH", "api.challenges_challenge") in log
    assert (author, "POST", "api.challenges_challenge_list") in log
    assert (support, "PATCH", "api.users_user_public") in log
    assert (support, "POST", "api.notifications_notificantion_list") in log
    assert {x[2] for x in log if x[0] == judge} <= {
        "anticheat.index"
    }  # judge writes: case status only
    assert b"api.users_user_public" in ad.get("/admin/roles").data

    db.session.remove()
os.remove(os.environ["DATABASE_URL"][len("sqlite:///") :])
print("ALL OK")

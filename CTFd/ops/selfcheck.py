# Self-check for ops (live dashboard, request metrics, start guards, cache invalidation). Uses the real
# DB + Redis with t_ops_* rows, removed at the end. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/ops/selfcheck.py
import time

from CTFd.ops.bench import cleanup, make_app, seed

app = make_app()
app.config.update(SESSION_COOKIE_SECURE=False, RATELIMIT_DISABLE=True)


@app.route("/t_ops_boom")
def boom():
    raise RuntimeError("t_ops test 500")


with app.app_context():
    from CTFd.cache import clear_challenges, clear_standings
    from CTFd.models import Configs, Users, db
    from CTFd.ops import K
    from CTFd.ops.limits import redis, start_guard
    from CTFd.utils import get_config, set_config
    from CTFd.utils.security.signing import hmac

    cleanup(db)
    saved_max = get_config("ops_max_concurrent_starts")
    try:
        users, cids = seed(db, 5, n_chals=4, per_user=1)

        def client(user):
            c = app.test_client()
            with c.session_transaction() as s:
                s["id"], s["hash"], s["nonce"] = user.id, hmac(user.password), "n"
            return c

        admin = client(Users.query.filter_by(type="admin").first())

        # ---- dashboard page + JSON
        assert admin.get("/admin/ops").status_code == 200
        d = admin.get("/admin/ops/data").get_json()
        for k in (
            "activity",
            "instances",
            "host",
            "docker",
            "errors",
            "infra",
            "warnings",
        ):
            assert k in d, k
        for k in ("online_5m", "solves_per_min", "fails_per_min"):
            assert k in d["activity"], (k, d["activity"])
        for k in ("running", "per_challenge", "failed_30m"):
            assert k in d["instances"], (k, d["instances"])
        assert (
            d["host"]["view"] == "ctfd container view" and "/" in d["host"]["disks"]
        ), d["host"]
        assert "uploads" in d["host"]["disks"] and d["host"]["mem_used_pct"] is not None
        assert "db_ms" in d["infra"] and "redis_ms" in d["infra"], d["infra"]
        assert d["errors"]["available"] and len(d["errors"]["e5xx_per_min"]) == 30
        assert d["docker"].get("ok") or d["docker"].get("error"), d["docker"]
        assert admin.get("/admin/ops", headers={}).status_code == 200
        r = admin.post("/admin/ops", data={"nonce": "n", "max_starts": "3"})
        assert r.status_code == 200 and get_config("ops_max_concurrent_starts") == 3

        # ---- metrics counters on 404 / 500
        rd = redis()

        def counts():
            m = int(time.time() // 60)
            out = {"4xx": 0, "5xx": 0}
            for mm in (m - 1, m):
                h = rd.hgetall(f"{K}st:{mm}")
                for k in out:
                    out[k] += int(h.get(k.encode(), 0))
            return out

        before = counts()
        assert admin.get("/t_ops_no_such_page").status_code == 404
        assert admin.get("/t_ops_boom").status_code == 500
        after = counts()
        assert (
            after["4xx"] >= before["4xx"] + 1 and after["5xx"] >= before["5xx"] + 1
        ), (before, after)
        assert b"/t_ops_boom" in rd.lindex(K + "err", 0)
        d = admin.get("/admin/ops/data").get_json()
        assert any(e["path"] == "/t_ops_boom" for e in d["errors"]["recent_5xx"])
        assert d["errors"]["slow_endpoints"], d["errors"]

        # ---- start guards: duplicate lock and global cap
        with start_guard(999999, 1) as r1:
            assert r1 is None
            with start_guard(999999, 1) as r2:
                assert r2 and r2[0] == 409, r2
        with start_guard(999999, 1) as r3:
            assert r3 is None, "lock was not released"
        set_config("ops_max_concurrent_starts", 1)
        with start_guard(999999, 1) as r1, start_guard(999999, 2) as r2:
            assert r1 is None and r2 and r2[0] == 429, (r1, r2)
        with start_guard(999999, 2) as r4:
            assert r4 is None, "slot was not released"

        # route level: while a twin start holds the lock, the request must be refused, not started
        from CTFd.cache import cache
        from CTFd.containers.models import ContainerChallenge
        from CTFd.containers.routes import user as cu

        chal = ContainerChallenge.query.filter_by(state="visible").first()
        if chal is not None and cu.container_service is not None:
            u = Users.query.get(users[0][0])
            started = []
            orig = cu.container_service.create_instance
            cu.container_service.create_instance = lambda **kw: (
                started.append(kw) or (_ for _ in ()).throw(RuntimeError("t_ops stub"))
            )
            lock = f"deectf_ops_start_lock:{u.team_id}:{chal.id}"
            try:
                cache.add(lock, 1, timeout=30)
                set_config("ops_max_concurrent_starts", 8)
                r = client(u).post(
                    "/api/v1/containers/request",
                    json={"challenge_id": chal.id},
                    headers={"CSRF-Token": "n"},
                )
                assert r.status_code in (409, 403, 404), (
                    r.status_code,
                    r.data,
                )  # 403/404: track/time gating
                assert not started, "duplicate start was not blocked"
                print("route-level duplicate start refused with", r.status_code)
            finally:
                cache.delete(lock)
                cu.container_service.create_instance = orig

        # ---- cached == uncached, and a solve invalidates
        u = Users.query.get(users[0][0])
        c = client(u)
        warm = c.get("/api/v1/challenges").get_json()
        warm = c.get("/api/v1/challenges").get_json()
        top = c.get("/api/v1/scoreboard/top/10").get_json()
        clear_challenges()
        clear_standings()
        assert c.get("/api/v1/challenges").get_json() == warm
        assert c.get("/api/v1/scoreboard/top/10").get_json() == top

        mine = {x["id"] for x in warm["data"] if x["solved_by_me"]}
        target = next(i for i in cids if i not in mine)
        solves_before = {x["id"]: x["solves"] for x in warm["data"]}[target]
        score_before = c.get("/api/v1/scoreboard").get_json()
        r = c.post(
            "/api/v1/challenges/attempt",
            json={"challenge_id": target, "submission": "t_ops_wrong"},
            headers={"CSRF-Token": "n"},
        )
        assert r.get_json()["data"]["status"] == "incorrect", r.data
        assert (
            c.get("/api/v1/scoreboard").get_json() == score_before
        )  # a fail changes nothing
        idx = cids.index(target)
        r = c.post(
            "/api/v1/challenges/attempt",
            json={"challenge_id": target, "submission": f"t_ops_flag{idx}"},
            headers={"CSRF-Token": "n"},
        )
        assert r.get_json()["data"]["status"] == "correct", r.data
        after = {x["id"]: x for x in c.get("/api/v1/challenges").get_json()["data"]}
        assert (
            after[target]["solved_by_me"]
            and after[target]["solves"] == solves_before + 1
        ), after[target]
        top2 = c.get("/api/v1/scoreboard/top/10").get_json()["data"]
        assert any(
            s["challenge_id"] == target for e in top2.values() for s in e["solves"]
        ), "top10 stale"
        sb = {
            e["account_id"]: e["score"]
            for e in c.get("/api/v1/scoreboard").get_json()["data"]
        }
        sb0 = {e["account_id"]: e["score"] for e in score_before["data"]}
        assert sb[u.team_id] > sb0[u.team_id], (sb0.get(u.team_id), sb[u.team_id])
    finally:
        db.session.rollback()
        if saved_max is None:
            Configs.query.filter_by(key="ops_max_concurrent_starts").delete()
            db.session.commit()
            from CTFd.cache import clear_config

            clear_config()
        else:
            set_config("ops_max_concurrent_starts", saved_max)
        cleanup(db)
    print("ALL OK")

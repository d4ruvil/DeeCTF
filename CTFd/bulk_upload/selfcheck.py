# Self-check for the Bulk Upload limits (settings card, author-link caps, solve-check slots, canary merge).
# Uses the real DB + Redis with t_a10_* data, removed at the end. Run inside the ctfd container:
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/bulk_upload/selfcheck.py
import io
import json
import os
import shutil
import tempfile
import threading
import time
import zipfile

from CTFd import create_app

app = create_app()
app.config.update(SESSION_COOKIE_SECURE=False, RATELIMIT_DISABLE=True)

with app.app_context():
    import CTFd.bulk_upload as bu
    from CTFd.cache import cache
    from CTFd.models import Configs, Users, db
    from CTFd.utils import _get_config, set_config
    from CTFd.utils.security.signing import hmac

    def raw(key):
        row = Configs.query.filter_by(key=key).first()
        return None if row is None else row.value

    saved = {k: raw(k) for k in ("author_links", "honeypot_flags")}
    token, made = "t_a10_" + "x" * 30, []
    real_solvecheck = bu._solvecheck
    try:
        # ---- defaults unchanged when nothing is set
        assert not Configs.query.filter(Configs.key.like("bulk_limit_%")).count(), (
            "bulk_limit_* keys already set"
        )
        want = {
            "max_pending_per_link": 25,
            "max_subs_bytes": 5 * 1024**3,
            "max_author_request": 500 * 1024**2,
            "max_author_unzipped": 500 * 1024**2,
            "max_unzipped": 2 * 1024**3,
            "build_memory": 2 * 1024**3,
            "build_cpushares": 512,
            "build_timeout": 900,
            "solve_timeout": 180,
            "solve_concurrency": 2,
        }
        assert {k: bu.limit(k) for k in want} == want, {k: bu.limit(k) for k in want}

        admin = app.test_client()
        a = Users.query.filter_by(type="admin").first()
        with admin.session_transaction() as s:
            s["id"], s["hash"], s["nonce"] = a.id, hmac(a.password), "n"

        # ---- settings form: page renders, bad values are refused (nothing saved), good ones saved
        r = admin.get("/admin/challenges/bulk")
        assert (
            r.status_code == 200
            and b'id="limits"' in r.data
            and b"bigger uploads are refused" not in r.data
        )
        for bad in ("-5", "0", "abc", "1.5", "99999"):
            r = admin.post(
                "/admin/challenges/bulk/limits",
                data={"nonce": "n", "max_pending_per_link": bad},
            )
            assert r.status_code == 400, (bad, r.status_code)
        assert not Configs.query.filter(Configs.key.like("bulk_limit_%")).count()
        assert (
            admin.post(
                "/admin/challenges/bulk/limits", data={"max_pending_per_link": "3"}
            ).status_code
            == 403
        )  # no nonce
        r = admin.post(
            "/admin/challenges/bulk/limits",
            data={
                "nonce": "n",
                "max_pending_per_link": "1",
                "max_author_request": "1",
                "max_author_unzipped": "1",
                "max_unzipped": "5",
                "solve_timeout": "60",
            },
        )
        assert r.status_code == 302, r.status_code
        assert (
            bu.limit("max_pending_per_link") == 1
            and bu.limit("max_author_request") == 1024**2
        )
        assert (
            bu.limit("max_unzipped") == 5 * 1024**3 and bu.limit("solve_timeout") == 60
        )
        assert bu.limit("build_timeout") == 900  # left empty = default
        r = admin.get("/admin/challenges/bulk")
        assert (
            b"bigger uploads are refused" in r.data
            and b"nginx client_max_body_size" in r.data
        )  # 5 GB > nginx 4G

        # ---- author link with one pending submission
        set_config(
            "author_links",
            json.dumps(
                dict(
                    json.loads(saved["author_links"] or "{}"),
                    **{token: {"label": "t_a10", "created": 0}},
                )
            ),
        )
        sid = "a10" + "0" * 29
        os.makedirs(os.path.join(app.config["UPLOAD_FOLDER"], "submissions", sid))
        made.append(os.path.join(app.config["UPLOAD_FOLDER"], "submissions", sid))
        with open(os.path.join(made[-1], "meta.json"), "w") as fh:
            json.dump(
                {"name": "t_a10_old", "link_id": bu._link_id(token), "time": 0}, fh
            )
        anon = app.test_client()
        with anon.session_transaction() as s:
            s["nonce"] = "n"

        # upload size: request over 1 MB -> 413; zip over 1 MB extracted -> 400
        r = anon.post(
            f"/submit/{token}",
            data={
                "nonce": "n",
                "name": "t_a10_big",
                "files": (io.BytesIO(b"x" * (1024**2 + 10)), "a.bin"),
            },
        )
        assert r.status_code == 413 and "at most 1 MB" in r.get_json()["problems"][0], (
            r.status_code,
            r.data,
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("c/challenge.yml", "name: t_a10\n" + "#" * (2 * 1024**2))
        buf.seek(0)
        r = anon.post(
            f"/submit/{token}/bulk", data={"nonce": "n", "zip": (buf, "c.zip")}
        )
        assert (
            r.status_code == 400 and "bigger than 1 MB" in r.get_json()["problems"][0]
        ), (r.status_code, r.data)

        # pending-per-link = 1: a new name is refused on the submit route
        r = anon.post(f"/submit/{token}", data={"nonce": "n", "name": "t_a10_new"})
        assert (
            r.status_code == 429
            and "1 submissions are already waiting" in r.get_json()["problems"][0]
        ), r.data

        # ---- solve-check slots: limit 1, the second job waits (build/run mocked)
        set_config("bulk_limit_solve_concurrency", "1")
        bu.SLOT_POLL = 0.2
        d = tempfile.mkdtemp(prefix="t_a10_")
        made.append(d)
        with open(os.path.join(d, "challenge.yml"), "w") as fh:
            fh.write("name: t_a10_solve\ntype: dynamic\n")
        running, peak, go = [0], [0], threading.Event()

        def fake(c, out):
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            go.wait(10)
            time.sleep(0.3)
            running[0] -= 1
            return True

        bu._solvecheck = fake
        jobs = ["t_a10_j1", "t_a10_j2"]
        th = [threading.Thread(target=bu._solve_job, args=(app, j, d)) for j in jobs]
        th[0].start()
        time.sleep(0.5)
        th[1].start()
        time.sleep(1)
        log2 = cache.get(bu._job_key(jobs[1]))["log"]
        assert running[0] == 1 and any("waiting for a free slot" in x for x in log2), (
            running,
            log2,
        )
        go.set()
        for t in th:
            t.join(15)
        assert peak[0] == 1, peak
        for j in jobs:
            st = cache.get(bu._job_key(j))
            assert st["state"] == "done" and st["ok"] == 1, st
            cache.delete(bu._job_key(j))
        r = bu._redis()
        assert r is not None and not any(
            b"t_a10" in x for x in r.zrange(bu.SOLVE_SLOTS, 0, -1)
        )

        # ---- canary merge from two threads keeps every entry
        def merge(tag):
            with app.app_context():
                for i in range(8):
                    bu._add_honeypots([f"DeeCTF{{t_a10_{tag}_{i}}}"])

        th = [threading.Thread(target=merge, args=(t,)) for t in ("a", "b")]
        for t in th:
            t.start()
        for t in th:
            t.join(60)
        db.session.commit()
        have = set(bu.ymlform.lines(raw("honeypot_flags") or ""))
        lost = {f"DeeCTF{{t_a10_{t}_{i}}}" for t in "ab" for i in range(8)} - have
        assert not lost, lost
        assert (
            set(bu.ymlform.lines(saved["honeypot_flags"] or "")) <= have
        )  # old entries kept too
    finally:
        bu._solvecheck = real_solvecheck
        for p in made:
            shutil.rmtree(p, ignore_errors=True)
        Configs.query.filter(Configs.key.like("bulk_limit_%")).delete(
            synchronize_session=False
        )
        for k, v in saved.items():
            if v is None:
                Configs.query.filter_by(key=k).delete()
            else:
                Configs.query.filter_by(key=k).first().value = v
        db.session.commit()
        for k in list(saved) + [f"bulk_limit_{k}" for k in bu.LIMITS]:
            cache.delete_memoized(_get_config, k)
    assert not Configs.query.filter(Configs.key.like("bulk_limit_%")).count()
    assert (
        raw("author_links") == saved["author_links"]
        and raw("honeypot_flags") == saved["honeypot_flags"]
    )
    assert bu.limit("max_pending_per_link") == 25 and bu.limit("solve_concurrency") == 2
    print("ALL OK")

# Self-check for per-member container instances, on a throwaway SQLite DB with Docker mocked.
#   docker compose exec -T -w /opt/CTFd -e PYTHONPATH=/opt/CTFd ctfd python CTFd/containers/selfcheck_permember.py
import itertools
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
    RATELIMIT_DISABLE = True


class FakeDocker:
    """Stands in for DockerService: every call succeeds, nothing touches Docker."""

    ids = itertools.count(1)

    def __init__(self):
        self.running = {}

    def create_network(self, **kw):
        pass

    def pull_image(self, image):
        pass

    def list_managed_containers(self):
        return []

    def create_container(self, **kw):
        cid = f"fake{next(self.ids):060d}"
        self.running[cid] = kw
        return {"container_id": cid}

    def stop_container(self, cid):
        self.running.pop(cid, None)
        return True


app = create_app(C)
with app.app_context():
    import CTFd.containers as plugin
    from CTFd.containers.models import (
        ContainerChallenge,
        ContainerConfig,
        ContainerFlag,
        ContainerFlagAttempt,
        ContainerInstance,
    )
    from CTFd.models import Teams, Users, db
    from CTFd.utils import set_config
    from CTFd.utils.security.signing import hmac

    fake = FakeDocker()
    plugin.container_service.docker = fake
    set_config("setup", True)
    set_config("user_mode", "teams")
    H = {"CSRF-Token": "n"}

    admin = Users(name="t_permember_admin", email="a@x.x", password="p", type="admin")
    db.session.add(admin)
    db.session.commit()

    def team(name, n):
        t = Teams(name=name, email=name + "@x.x", password="p")
        db.session.add(t)
        db.session.commit()
        ids = []
        for i in range(n):
            u = Users(
                name=f"{name}_u{i}", email=f"{name}{i}@x.x", password="p", team_id=t.id
            )
            db.session.add(u)
            db.session.commit()
            ids.append(u.id)
        t.captain_id = ids[0]
        db.session.commit()
        return t.id, ids

    def client(uid):
        c = app.test_client()
        c.environ_base["REMOTE_ADDR"] = f"10.0.0.{uid}"
        u = Users.query.get(uid)
        with c.session_transaction() as s:
            s["id"], s["hash"], s["nonce"] = uid, hmac(u.password), "n"
        return c

    def chal(name):
        c = ContainerChallenge(
            name=name,
            category="x",
            description="x",
            value=100,
            state="visible",
            image="t_permember:latest",
            internal_port=80,
            internal_ports="80",
            container_connection_type="tcp",
            flag_mode="random",
            flag_prefix="CTF{",
            flag_suffix="}",
            random_flag_length=12,
        )
        db.session.add(c)
        db.session.commit()
        return c.id

    def start(c, cid):
        return c.post(
            "/api/v1/containers/request", json={"challenge_id": cid}, headers=H
        )

    def flag_of(uuid):
        i = ContainerInstance.query.filter_by(uuid=uuid).first()
        return plugin.flag_service.decrypt_flag(i.flag_encrypted)

    t1, (a, b, x) = team("t_permember_one", 3)
    t2, (z,) = team("t_permember_two", 1)
    A, B, X, Z = client(a), client(b), client(x), client(z)
    c1, c2, c3 = chal("t_permember_c1"), chal("t_permember_c2"), chal("t_permember_c3")

    # --- N = 1 (default): the second member gets the same shared instance and may control it
    r1, r2 = start(A, c1), start(B, c1)
    assert r1.status_code == 200 and r1.get_json()["status"] == "created", r1.data
    assert (
        r2.get_json()["status"] == "existing"
        and r2.get_json()["instance_uuid"] == r1.get_json()["instance_uuid"]
    )
    assert r1.get_json()["team"] is None
    assert (
        B.post(
            "/api/v1/containers/stop", json={"challenge_id": c1}, headers=H
        ).status_code
        == 200
    )
    assert len(fake.running) == 0
    print("ok N=1 shared instance unchanged")

    # --- N = 2 globally: own instances, same flag, 3rd refused, no cross control
    ContainerConfig.set("instances_per_team", "2")
    ra, rb = start(A, c2), start(B, c2)
    ja, jb = ra.get_json(), rb.get_json()
    assert ra.status_code == rb.status_code == 200, (ra.data, rb.data)
    assert (
        ja["instance_uuid"] != jb["instance_uuid"]
        and ja["connection"]["port"] != jb["connection"]["port"]
    )
    assert flag_of(ja["instance_uuid"]) == flag_of(jb["instance_uuid"]), (
        "team flag must be shared"
    )
    assert ContainerFlag.query.filter_by(challenge_id=c2).count() == 1
    assert (
        jb["team"]["used"] == 2
        and jb["team"]["slots"] == 2
        and jb["team"]["teammates"][0]["owner"] == "t_permember_one_u0"
    )
    assert (
        len(fake.running) == 2 and len({k["name"] for k in fake.running.values()}) == 2
    )
    assert (
        start(A, c2).get_json()["status"] == "existing"
    )  # a member never gets a 2nd one
    rx = start(X, c2)
    assert (
        rx.status_code == 409
        and "t_permember_one_u0" in rx.get_json()["error"]
        and "t_permember_one_u1" in rx.get_json()["error"]
    ), rx.data
    info = X.get(f"/api/v1/containers/info/{c2}").get_json()
    assert (
        info["status"] == "not_found"
        and info["team"]["used"] == 2
        and len(info["team"]["teammates"]) == 2
    )
    r = A.post(
        "/api/v1/containers/stop",
        json={"challenge_id": c2, "instance_uuid": jb["instance_uuid"]},
        headers=H,
    )
    assert r.status_code == 403, r.data
    r = A.post(
        "/api/v1/containers/renew",
        json={"challenge_id": c2, "instance_uuid": jb["instance_uuid"]},
        headers=H,
    )
    assert r.status_code == 403, r.data
    assert (
        A.post(
            "/api/v1/containers/renew", json={"challenge_id": c2}, headers=H
        ).status_code
        == 200
    )
    assert (
        ContainerInstance.query.filter_by(uuid=ja["instance_uuid"])
        .first()
        .renewal_count
        == 1
    )
    assert (
        ContainerInstance.query.filter_by(uuid=jb["instance_uuid"])
        .first()
        .renewal_count
        == 0
    )
    print("ok N=2 own instances, same flag, 3rd refused, no cross control")

    # stopping A keeps the shared flag alive for B; X can now start and gets the same flag
    assert (
        A.post(
            "/api/v1/containers/stop", json={"challenge_id": c2}, headers=H
        ).status_code
        == 200
    )
    f = ContainerFlag.query.filter_by(challenge_id=c2).one()
    assert (
        f.flag_status == "temporary"
        and f.instance_id
        == ContainerInstance.query.filter_by(uuid=jb["instance_uuid"]).first().id
    )
    jx = start(X, c2).get_json()
    assert flag_of(jx["instance_uuid"]) == flag_of(jb["instance_uuid"])
    print("ok stop keeps team flag for the teammate")

    # per-member cap: container_max_concurrent_count=1 counts per member when N > 1
    ContainerConfig.set("container_max_concurrent_count", "1")
    assert start(B, c3).status_code == 403  # B already runs c2
    assert (
        start(A, c3).status_code == 200
    )  # A runs nothing: allowed although the team runs 2
    ContainerConfig.set("container_max_concurrent_count", "3")
    print("ok max concurrent count is per member")

    # --- anti-cheat: A submits the flag from B's instance -> correct, no cheat; solve stops all team instances
    flag = flag_of(jb["instance_uuid"])
    r = A.post(
        "/api/v1/challenges/attempt",
        json={"challenge_id": c2, "submission": flag},
        headers=H,
    )
    assert r.get_json()["data"]["status"] == "correct", r.data
    assert ContainerFlagAttempt.query.filter_by(is_cheating=True).count() == 0
    assert (
        ContainerInstance.query.filter_by(challenge_id=c2)
        .filter(ContainerInstance.status.in_(("pending", "provisioning", "running")))
        .count()
        == 0
    )
    # a real cross-team share is still caught: team two submits team one's flag
    ContainerConfig.set("instances_per_team", "1")
    jz = start(A, c1).get_json()
    r = Z.post(
        "/api/v1/challenges/attempt",
        json={"challenge_id": c1, "submission": flag_of(jz["instance_uuid"])},
        headers=H,
    )
    assert r.get_json()["data"]["status"] == "incorrect"
    assert (
        ContainerFlagAttempt.query.filter_by(
            is_cheating=True, account_id=t2, flag_owner_account_id=t1
        ).count()
        == 1
    )
    from CTFd import anticheat

    with app.test_request_context():
        kinds = {
            (i["type"], tuple(a for a, _ in i["accounts"])) for i in anticheat.scan()
        }
    assert ("flag_share", tuple(sorted((t1, t2)))) in kinds, kinds
    assert not any(k == "no_instance" and t1 in accs for k, accs in kinds), (
        kinds
    )  # B/A solve: team had instances
    print("ok anti-cheat: teammate flag accepted, cross-team share detected")

    # --- per-challenge override wins over the global value; blank clears it
    st = admin.id
    adm = client(st)
    r = adm.patch(
        f"/api/v1/challenges/{c3}", json={"instances_per_team": "2"}, headers=H
    )
    assert r.status_code == 200, r.data
    assert plugin.container_service.team_instances(c3, t1)  # A's c3 instance from above
    assert (
        start(B, c3).get_json()["instance_uuid"]
        != plugin.container_service.team_instances(c3, t1)[0].uuid
    )
    assert start(X, c3).status_code == 409
    assert start(A, c1).get_json()["status"] == "existing"  # c1 still shared (global 1)
    r = adm.patch(
        f"/api/v1/challenges/{c1}", json={"instances_per_team": "1"}, headers=H
    )
    ContainerConfig.set("instances_per_team", "2")
    assert (
        start(B, c1).get_json()["status"] == "existing"
    )  # override 1 forces shared despite global 2
    r = adm.patch(
        f"/api/v1/challenges/{c1}", json={"instances_per_team": ""}, headers=H
    )
    assert ContainerConfig.get(f"instances_per_team:{c1}") is None
    r = adm.patch(
        f"/api/v1/challenges/{c1}", json={"instances_per_team": "x"}, headers=H
    )
    assert r.status_code != 200
    assert adm.get(f"/admin/challenges/{c3}").status_code == 200
    r = B.get(f"/api/v1/challenges/{c3}")
    assert r.status_code == 200 and "team-instances" in r.get_json()["data"]["view"], (
        r.data[:300]
    )
    print("ok per-challenge override")

    # --- users mode ignores the setting
    ContainerConfig.set("instances_per_team", "3")
    from CTFd.containers.services.container_service import instances_per_team

    set_config("user_mode", "users")
    assert instances_per_team(c1) == 1 and instances_per_team(c3) == 1
    set_config("user_mode", "teams")
    assert instances_per_team(c3) == 2 and instances_per_team(c1) == 3
    set_config("team_size", 2)
    assert instances_per_team(c1) == 2  # clamped to the team size limit
    print("ok users mode ignores it, clamped to team size")

    # --- admin: settings page, dashboard owner, emergency stop
    r = adm.get("/admin/containers/settings")
    assert r.status_code == 200 and b"Instances per team per challenge" in r.data
    r = adm.post(
        "/admin/containers/api/config", json={"instances_per_team": "5"}, headers=H
    )
    assert ContainerConfig.get("instances_per_team") == "3"  # 5 > team_size 2: rejected
    r = adm.get("/admin/containers/dashboard")
    assert r.status_code == 200 and b"started by" in r.data
    assert adm.post(
        "/admin/containers/api/bulk/emergency-stop", json={}, headers=H
    ).get_json()["success"]
    assert len(fake.running) == 0
    print("ok admin pages, emergency stop")

    # cleanup of expired per-member instances
    from datetime import datetime, timedelta

    ContainerConfig.set("instances_per_team", "2")
    set_config("team_size", None)
    j1, j2 = start(A, c3).get_json(), start(B, c3).get_json()
    ContainerInstance.query.filter_by(challenge_id=c3).update(
        {"expires_at": datetime.utcnow() - timedelta(minutes=1)}
    )
    db.session.commit()
    assert (
        plugin.container_service.cleanup_expired_instances() == 2
        and len(fake.running) == 0
    )
    assert (
        ContainerFlag.query.filter_by(challenge_id=c3, flag_status="temporary").count()
        == 0
    )
    print("ok expiry cleanup")

    from CTFd.ops.limits import start_guard

    with start_guard(t1, c3, user_id=a) as r1, start_guard(t1, c3, user_id=b) as r2:
        assert r1 is None and r2 is None
        with start_guard(t1, c3, user_id=a) as r3:
            assert r3 and r3[0] == 409
    print("ok start_guard per member")

os.unlink(os.environ["DATABASE_URL"][len("sqlite:///") :])
print("ALL OK")

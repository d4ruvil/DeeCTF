"""Container instances with Docker replaced by a fake: nothing here talks to a Docker daemon."""

import itertools

import pytest

from CTFd.models import Teams, Users
from CTFd.utils.security.signing import hmac
from tests.helpers import create_ctfd, destroy_ctfd


class FakeDocker:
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


@pytest.fixture
def ctx():
    def make(user_mode):
        app = create_ctfd(user_mode=user_mode)
        actx = app.app_context()
        actx.push()
        apps.append((app, actx))
        import CTFd.containers as plugin

        fake = FakeDocker()
        plugin.container_service.docker = fake
        return app, plugin, fake

    apps = []
    yield make
    for app, actx in apps:
        actx.pop()
        destroy_ctfd(app)


def _client(app, uid):
    c = app.test_client()  # CTFdTestClient: adds the CSRF-Token header to JSON requests
    c.environ_base["REMOTE_ADDR"] = f"10.0.0.{uid}"
    u = Users.query.get(uid)
    with c.session_transaction() as s:
        s["id"], s["hash"], s["nonce"] = uid, hmac(u.password), "n"
    return c


def _chal(db, name):
    from CTFd.containers.models import ContainerChallenge

    c = ContainerChallenge(
        name=name,
        category="x",
        description="x",
        value=100,
        state="visible",
        image="t_check:latest",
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


def _start(c, cid):
    return c.post("/api/v1/containers/request", json={"challenge_id": cid})


def _flag(plugin, uuid):
    from CTFd.containers.models import ContainerInstance

    return plugin.flag_service.decrypt_flag(
        ContainerInstance.query.filter_by(uuid=uuid).first().flag_encrypted
    )


def test_instance_request_with_docker_mocked(ctx):
    app, plugin, fake = ctx("users")
    db = app.db
    u = Users(name="player", email="player@examplectf.com", password="password")
    db.session.add(u)
    db.session.commit()
    c, cid = _client(app, u.id), _chal(db, "t_check_c1")

    r = _start(c, cid)
    assert r.status_code == 200, r.data
    j = r.get_json()
    assert j["status"] == "created" and len(fake.running) == 1
    spec = next(iter(fake.running.values()))
    assert spec["image"] == "t_check:latest"
    assert _start(c, cid).get_json()["status"] == "existing"
    assert c.get(f"/api/v1/containers/info/{cid}").status_code == 200

    flag = _flag(plugin, j["instance_uuid"])
    assert flag.startswith("CTF{") and flag.endswith("}")
    r = c.post(
        "/api/v1/challenges/attempt", json={"challenge_id": cid, "submission": flag}
    )
    assert r.get_json()["data"]["status"] == "correct"
    assert len(fake.running) == 0  # a solve stops the instance


def test_instance_stop_and_hidden_challenge(ctx):
    app, plugin, fake = ctx("users")
    db = app.db
    u = Users(name="player", email="player@examplectf.com", password="password")
    db.session.add(u)
    db.session.commit()
    c, cid = _client(app, u.id), _chal(db, "t_check_c1")
    _start(c, cid)
    assert (
        c.post("/api/v1/containers/stop", json={"challenge_id": cid}).status_code == 200
    )
    assert fake.running == {}
    from CTFd.containers.models import ContainerChallenge

    ContainerChallenge.query.get(cid).state = "hidden"
    db.session.commit()
    assert _start(c, cid).status_code == 403
    assert app.test_client().post(
        "/api/v1/containers/request", json={"challenge_id": cid}
    ).status_code in (302, 401, 403)


def test_per_member_instances_n2(ctx):
    app, plugin, fake = ctx("teams")
    db = app.db
    from CTFd.containers.models import ContainerConfig, ContainerFlag

    t = Teams(name="t_check_team", email="team@examplectf.com", password="password")
    db.session.add(t)
    db.session.commit()
    ids = []
    for i in range(3):
        u = Users(
            name=f"member{i}",
            email=f"m{i}@examplectf.com",
            password="password",
            team_id=t.id,
        )
        db.session.add(u)
        db.session.commit()
        ids.append(u.id)
    t.captain_id = ids[0]
    db.session.commit()
    a, b, x = (_client(app, i) for i in ids)
    c1, c2 = _chal(db, "t_check_shared"), _chal(db, "t_check_own")

    # N = 1 (default): one shared team instance
    r1, r2 = _start(a, c1).get_json(), _start(b, c1).get_json()
    assert r2["status"] == "existing" and r2["instance_uuid"] == r1["instance_uuid"]

    # N = 2: two members get their own instance with the same team flag, the third is refused
    ContainerConfig.set("instances_per_team", "2")
    ja, jb = _start(a, c2).get_json(), _start(b, c2).get_json()
    assert ja["instance_uuid"] != jb["instance_uuid"]
    assert _flag(plugin, ja["instance_uuid"]) == _flag(plugin, jb["instance_uuid"])
    assert ContainerFlag.query.filter_by(challenge_id=c2).count() == 1
    assert jb["team"]["used"] == 2 and jb["team"]["slots"] == 2
    rx = _start(x, c2)
    assert rx.status_code == 409 and "member0" in rx.get_json()["error"]
    # no cross control of a teammate's instance
    r = a.post(
        "/api/v1/containers/stop",
        json={"challenge_id": c2, "instance_uuid": jb["instance_uuid"]},
    )
    assert r.status_code == 403
    assert (
        a.post("/api/v1/containers/stop", json={"challenge_id": c2}).status_code == 200
    )
    assert _start(x, c2).get_json()["status"] == "created"  # a slot is free again

"""docker-guard policy, unit-tested without a Docker socket."""

import importlib.util
import os

import pytest

PATH = os.path.join(os.path.dirname(__file__), "..", "..", "guard", "guard.py")


@pytest.fixture
def guard(monkeypatch):
    spec = importlib.util.spec_from_file_location("deectf_guard", PATH)
    g = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(g)
    monkeypatch.setattr(
        g, "inspect", lambda path: None
    )  # no daemon: nothing exists, nothing is labelled
    return g


def denied(g, method, path, q=None, body=None):
    try:
        g.policy(method, path, q or {}, body)
        return False
    except g.Deny:
        return True


OK = {
    "Image": "chal:latest",
    "Labels": {"ctfd.managed": "true"},
    "HostConfig": {
        "Memory": 256 * 1024**2,
        "NetworkMode": "none",
        "CapDrop": ["ALL"],
        "CapAdd": ["CHOWN"],
        "SecurityOpt": ["no-new-privileges"],
        "PortBindings": {"80/tcp": [{"HostPort": "30001"}]},
    },
}


def test_labelled_create_allowed(guard):
    assert not denied(guard, "POST", "/containers/create", body=OK)
    assert not denied(
        guard,
        "POST",
        "/containers/create",
        body=dict(OK, Labels={"deectf.solvecheck": "1"}),
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"Privileged": True},
        {"privileged": True},
        {"Binds": ["/:/host"]},
        {"NetworkMode": "host"},
        {"PidMode": "host"},
        {"CapAdd": ["SYS_ADMIN"]},
        {"Memory": 0},
        {"SecurityOpt": ["seccomp=unconfined"]},
        {"PortBindings": {"22/tcp": [{"HostPort": "22"}]}},
        {"Devices": [{"PathOnHost": "/dev/sda"}]},
    ],
)
def test_dangerous_create_denied(guard, bad):
    assert denied(
        guard,
        "POST",
        "/containers/create",
        body=dict(OK, HostConfig=dict(OK["HostConfig"], **bad)),
    )


def test_unlabelled_create_denied(guard):
    assert denied(guard, "POST", "/containers/create", body=dict(OK, Labels={}))
    assert denied(
        guard, "POST", "/containers/create", body=dict(OK, Volumes={"/x": {}})
    )


def test_prune_and_other_admin_endpoints_denied(guard):
    for method, path in [
        ("POST", "/containers/prune"),
        ("POST", "/images/prune"),
        ("POST", "/volumes/prune"),
        ("POST", "/system/prune"),
        ("POST", "/swarm/init"),
        ("POST", "/containers/abc/exec"),
        ("GET", "/secrets"),
        ("POST", "/plugins/pull"),
    ]:
        assert denied(guard, method, path), (method, path)


def test_reads_and_unlabelled_container_ops(guard, monkeypatch):
    for path in ("/_ping", "/version", "/info", "/containers/json"):
        assert not denied(guard, "GET", path)
    assert denied(
        guard, "POST", "/containers/abc/stop"
    )  # not a DeeCTF container (inspect -> None)
    monkeypatch.setattr(
        guard, "inspect", lambda p: {"Config": {"Labels": {"ctfd.managed": "true"}}}
    )
    assert not denied(guard, "POST", "/containers/abc/stop")
    assert not denied(guard, "DELETE", "/containers/abc")
    assert denied(guard, "POST", "/containers/abc/exec")


def test_build_and_images(guard):
    assert not denied(guard, "POST", "/build", q={"t": ["deectf-x:1"], "memory": ["1"]})
    assert denied(guard, "POST", "/build", q={"networkmode": ["host"]})
    assert denied(guard, "POST", "/build", q={"extrahosts": ["a:1.2.3.4"]})
    assert not denied(guard, "POST", "/images/create", q={"fromImage": ["alpine"]})
    assert denied(guard, "POST", "/images/create", q={"fromSrc": ["-"]})
    assert denied(guard, "DELETE", "/images/postgres")
    assert not denied(guard, "DELETE", "/images/deectf-chal")


def test_duplicate_json_keys_rejected(guard):
    with pytest.raises(guard.Deny):
        guard.no_dupes([("Image", "a"), ("image", "b")])

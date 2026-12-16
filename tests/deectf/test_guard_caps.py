"""Exercise the guard and host cleanup without a Docker daemon."""

import importlib.util
import io
import json
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
MANAGED = {"ctfd.managed": "true"}
SOLVER = {"deectf.solvecheck": "1"}
CREATE = {"Labels": MANAGED, "HostConfig": {"Memory": 1024}}


def load_guard():
    spec = importlib.util.spec_from_file_location("guard", ROOT / "guard/guard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.inspect = lambda path: {"Config": {"Labels": MANAGED}}

    def forward(handler, *args):
        handler.send_response(204)
        handler.end_headers()

    module.Handler.forward = forward
    return module


@pytest.fixture
def guard(monkeypatch):
    monkeypatch.setenv("DOCKER_GUARD_TOKEN", "")
    monkeypatch.setenv("GUARD_MAX_CONTAINERS", "2")
    monkeypatch.setenv("GUARD_MAX_BUILDS", "1")
    monkeypatch.setenv("GUARD_MAX_PULLS", "1")
    return load_guard()


def post(guard, path, body=None):
    """Pass a versioned HTTP request through the real handler, with in-memory I/O."""
    data = json.dumps(body).encode() if body is not None else b""
    request = io.BytesIO(
        f"POST /v1.45{path} HTTP/1.1\r\nContent-Length: {len(data)}\r\n\r\n".encode()
        + data
    )
    response = io.BytesIO()
    sock = SimpleNamespace(makefile=lambda *args: request, sendall=response.write)
    guard.Handler(sock, ("client", 123), None)
    headers, payload = response.getvalue().split(b"\r\n\r\n", 1)
    return int(headers.split()[1]), json.loads(payload)["message"] if payload else ""


@pytest.mark.parametrize(
    "path, body",
    [
        ("/containers/create", CREATE),
        ("/containers/app/start", None),
        ("/containers/app/restart", None),
    ],
)
def test_count_both_labels_and_leave_cleanup_available(guard, capsys, path, body):
    running = [{"Labels": None}, {"Labels": {"other": "1"}}, {"Labels": MANAGED}]
    inspect = guard.inspect
    guard.inspect = lambda p: running if p == "/containers/json" else inspect(p)
    assert post(guard, path, body)[0] == 204
    running.append({"Labels": SOLVER})
    status, message = post(guard, path, body)
    assert status == 429
    assert "running container limit reached (2)" in message
    assert "DENY client" in capsys.readouterr().err
    assert post(guard, "/containers/app/stop")[0] == 204
    assert post(guard, "/containers/create", {})[0] == 403


@pytest.mark.parametrize("result", [None, {"message": "unavailable"}])
def test_cannot_count_fails_closed(guard, result):
    guard.inspect = lambda p: result
    assert post(guard, "/containers/create", CREATE)[0] == 502


def test_parallel_starts_share_last_slot(guard):
    running = [{"Labels": SOLVER}]
    inspect = guard.inspect
    guard.inspect = lambda p: running if p == "/containers/json" else inspect(p)
    forward = guard.Handler.forward
    started = threading.Event()
    finish = threading.Event()

    def start(handler, *args):
        started.set()
        assert finish.wait(5)
        running.append({"Labels": MANAGED})
        forward(handler, *args)

    guard.Handler.forward = start
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(post, guard, "/containers/one/start")
        try:
            assert started.wait(5)
            second = pool.submit(post, guard, "/containers/two/restart")
            assert guard.CONTAINER_LOCK.locked()
        finally:
            finish.set()
        assert first.result()[0] == 204
        assert second.result()[0] == 429
    assert len(running) == 2


BUILD = "/build?t=deectf-test"
PULL = "/images/create?fromImage=deectf-test"


def test_cap_defaults_and_zero_disables_operations(monkeypatch):
    names = ("GUARD_MAX_CONTAINERS", "GUARD_MAX_BUILDS", "GUARD_MAX_PULLS")
    monkeypatch.setenv("DOCKER_GUARD_TOKEN", "")
    for name in names:
        monkeypatch.delenv(name, raising=False)
    guard = load_guard()
    assert (guard.MAX_CONTAINERS, guard.MAX_BUILDS, guard.MAX_PULLS) == (200, 2, 2)
    for name in names:
        monkeypatch.setenv(name, "0")
    guard = load_guard()
    guard.inspect = lambda path: []
    assert post(guard, "/containers/create", CREATE)[0] == 429
    assert post(guard, BUILD)[0] == 429
    assert post(guard, PULL)[0] == 429


@pytest.mark.parametrize(
    "path,other,kind", [(BUILD, PULL, "build"), (PULL, BUILD, "pull")]
)
def test_streams_have_independent_slots_and_release_on_error(guard, path, other, kind):
    forward = guard.Handler.forward
    started = threading.Event()
    finish = threading.Event()

    def stream(handler, *args):
        if handler.path.endswith(path):
            started.set()
            assert finish.wait(5)
            raise OSError("disconnected")
        forward(handler, *args)

    guard.Handler.forward = stream
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(post, guard, path)
        try:
            assert started.wait(5)
            status, message = post(guard, path)
            assert status == 429
            assert f"concurrent {kind} limit reached (1)" in message
            assert post(guard, other)[0] == 204
        finally:
            finish.set()
        assert first.result()[0] == 502
    guard.Handler.forward = forward
    assert post(guard, path)[0] == 204


# Source the script with a shell function in place of the Docker CLI. The fake
# refuses any unrecognized operation, including inspecting unrelated projects.
FAKE_DOCKER = r"""
docker() {
    case "$1 $2" in
        'image ls')
            printf '%s\n' 'deectf-a old' 'other latest' 'deectf-b only' \
                'deectf-a newest' 'deectf-a stopped' 'deectf-a live' \
                'registry/deectf-a old' '<none> <none>' 'deectf-a recent'
            [[ $failure != list ]] ;;
        'image inspect')
            case "$5" in
                deectf-a:old) id=old; created=2001-01-01 ;;
                deectf-b:only) id=only; created=2000-01-01 ;;
                deectf-a:newest) id=new; created=$(date -u +%FT%TZ) ;;
                deectf-a:recent) id=recent; created=$(date -ud yesterday +%FT%TZ) ;;
                deectf-a:stopped) id=stopped; created=2002-01-01 ;;
                deectf-a:live) id=live; created=2003-01-01 ;;
                *) return 1 ;;
            esac
            if [[ $4 == '{{.Id}}' ]]; then
                if [[ $failure == retag ]]; then echo changed; else echo "$id"; fi
            else
                echo "$id $created"
            fi ;;
        'container ls')
            [[ "$3 $4 $5" == '--all --quiet --filter' && $failure != containers ]] || return 1
            case "$6" in
                ancestor=live|ancestor=stopped) echo container-id ;;
            esac ;;
        'image rm'|'image prune') echo "WRITE $*" ;;
        *) return 1 ;;
    esac
}
source "$0"
"""


def prune(*args, failure=""):
    return subprocess.run(
        ["bash", "-c", FAKE_DOCKER, ROOT / "scripts/prune_images.sh", *args],
        env={"failure": failure, "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
    )


def test_cleanup_preview_keeps_newest_per_repository_and_in_use():
    result = prune()
    assert result.returncode == 0, result.stderr
    assert "WRITE" not in result.stdout
    assert [s for s in result.stdout.splitlines() if s.startswith("Would remove")] == [
        "Would remove deectf-a:recent",
        "Would remove deectf-a:old",
    ]
    assert (
        "Would run docker image prune -f --filter label=deectf.build=1" in result.stdout
    )


@pytest.mark.parametrize("options", [("--keep", "2"), ("--older-than", "7")])
def test_cleanup_applies_limits_and_scopes_dangling_prune(options):
    result = prune("--yes", *options)
    assert result.returncode == 0, result.stderr
    remove, final = [s for s in result.stdout.splitlines() if s.startswith("WRITE")]
    assert remove == "WRITE image rm --no-prune deectf-a:old"
    assert final.startswith("WRITE image prune -f --filter label=deectf.build=1")
    assert ("--filter until=" in final) == ("--older-than" in options)


@pytest.mark.parametrize("failure", ["list", "containers", "retag"])
def test_cleanup_aborts_when_inventory_is_unreliable(failure):
    result = prune("--yes", failure=failure)
    assert result.returncode != 0
    assert "WRITE" not in result.stdout


@pytest.mark.parametrize(
    "options", [("--keep", "-1"), ("--older-than", "bad"), ("--dry-run",)]
)
def test_cleanup_invalid_options_do_not_write(options):
    result = prune("--yes", *options)
    assert result.returncode == 2
    assert "WRITE" not in result.stdout

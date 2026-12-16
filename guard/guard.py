#!/usr/bin/env python3
"""docker-guard: deny-by-default policy proxy for the Docker API (DeeCTF).

ctfd talks HTTP to this service; only this service mounts /var/run/docker.sock.
Allowed requests are relayed byte-for-byte (bodies and streamed responses are never
buffered, except the small JSON bodies the policy has to read). Everything else gets
403 + a JSON message, and is logged. Requests over a resource cap get 429.

Docker decodes JSON keys case-insensitively (last one wins), so every JSON body the
policy reads is checked against exact-key allowlists: any other key must be null.
"""

import hmac
import http.client
import json
import os
import re
import socket
import sys
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

SOCK = os.environ.get("DOCKER_SOCK", "/var/run/docker.sock")
TOKEN = os.environ.get("DOCKER_GUARD_TOKEN", "")
TOKEN_HEADER = "X-Docker-Guard-Token"
MAX_JSON = 1024 * 1024
MAX_CONTAINERS = int(os.environ.get("GUARD_MAX_CONTAINERS", "200"))
MAX_BUILDS = int(os.environ.get("GUARD_MAX_BUILDS", "2"))
MAX_PULLS = int(os.environ.get("GUARD_MAX_PULLS", "2"))
if MAX_CONTAINERS < 0:
    raise ValueError("GUARD_MAX_CONTAINERS must be non-negative")
CONTAINER_LOCK = threading.Lock()
BUILD_SLOTS = threading.BoundedSemaphore(MAX_BUILDS)
PULL_SLOTS = threading.BoundedSemaphore(MAX_PULLS)
HOP = {
    "connection",
    "keep-alive",
    "proxy-connection",
    "te",
    "trailer",
    "upgrade",
    TOKEN_HEADER.lower(),
}
NAME = r"([A-Za-z0-9][A-Za-z0-9_.-]*)"
IMAGE = r"([A-Za-z0-9][A-Za-z0-9_./:@-]*)"

# Challenge containers do cap_drop ALL and add back these three (all in Docker's default set).
CAPS_OK = {"CHOWN", "SETUID", "SETGID"}
NNP = {"no-new-privileges", "no-new-privileges:true", "no-new-privileges=true"}
CREATE_KEYS = {
    "Hostname",
    "Domainname",
    "ExposedPorts",
    "User",
    "Tty",
    "OpenStdin",
    "StdinOnce",
    "AttachStdin",
    "AttachStdout",
    "AttachStderr",
    "Env",
    "Cmd",
    "Image",
    "NetworkDisabled",
    "Entrypoint",
    "WorkingDir",
    "HostConfig",
    "NetworkingConfig",
    "Labels",
    "StopSignal",
    "StopTimeout",
    "Healthcheck",
}
HOST_KEYS = {
    "Memory",
    "MemorySwap",
    "NetworkMode",
    "CapAdd",
    "CapDrop",
    "SecurityOpt",
    "PortBindings",
    "CpuQuota",
    "CpuPeriod",
    "NanoCpus",
    "PidsLimit",
    "AutoRemove",
}
NET_KEYS = {"Name", "Driver", "Options", "CheckDuplicate", "Labels", "Internal"}
NET_OPTS = {"com.docker.network.bridge.enable_icc"}
BUILD_PARAMS = {
    "t",
    "q",
    "nocache",
    "rm",
    "forcerm",
    "pull",
    "dockerfile",
    "memory",
    "memswap",
    "cpushares",
    "cpusetcpus",
    "cpuperiod",
    "cpuquota",
    "buildargs",
    "shmsize",
    "labels",
    "cachefrom",
    "target",
    "networkmode",
    "platform",
}


class Deny(Exception):
    pass


class AtCapacity(Exception):
    pass


class UnixConn(http.client.HTTPConnection):
    def __init__(self):
        super().__init__("docker", timeout=30)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(SOCK)


def inspect(path):
    """GET a JSON object from the daemon, None on any non-200."""
    c = UnixConn()
    try:
        c.request("GET", path)
        r = c.getresponse()
        body = r.read()
        return json.loads(body) if r.status == 200 else None
    finally:
        c.close()


def deectf(labels):
    labels = labels or {}
    return (
        labels.get("ctfd.managed") == "true" or labels.get("deectf.solvecheck") == "1"
    )


@contextmanager
def capacity(method, path):
    """Hold admission through the daemon response, including streamed builds/pulls."""
    if method == "POST" and (
        path == "/containers/create"
        or re.fullmatch("/containers/" + NAME + "/(start|restart)", path)
    ):
        # Docker lists only running containers by default. Serialize the check
        # and start so the next request sees the previous start in Docker.
        with CONTAINER_LOCK:
            running = inspect("/containers/json")
            if not isinstance(running, list):
                raise RuntimeError("cannot list running containers")
            count = sum(deectf(c["Labels"]) for c in running)
            if count >= MAX_CONTAINERS:
                raise AtCapacity(f"running container limit reached ({MAX_CONTAINERS})")
            yield
    elif method == "POST" and path in ("/build", "/images/create"):
        if path == "/build":
            slots, limit, operation = BUILD_SLOTS, MAX_BUILDS, "build"
        else:
            slots, limit, operation = PULL_SLOTS, MAX_PULLS, "pull"
        if not slots.acquire(blocking=False):
            raise AtCapacity(f"concurrent {operation} limit reached ({limit})")
        try:
            yield
        finally:
            slots.release()
    else:
        yield


def container_ok(cid):
    d = inspect(f"/containers/{quote(str(cid), safe='')}/json")
    return d is not None and deectf((d.get("Config") or {}).get("Labels"))


def network_ok(name):
    if name in ("default", "bridge", "none"):
        return True
    d = inspect(f"/networks/{quote(str(name), safe='')}")
    return d is not None and deectf(d.get("Labels"))


def need(cond, msg):
    if not cond:
        raise Deny(msg)


def only(obj, allowed, where):
    """Keys outside `allowed` may only be null (Docker matches JSON keys case-insensitively)."""
    need(isinstance(obj, dict), f"{where} must be an object")
    for k, v in obj.items():
        need(k in allowed or v is None, f"{where}.{k} is not allowed")


def no_dupes(pairs):
    keys = [k for k, _ in pairs]
    if len(set(k.lower() for k in keys)) != len(keys):
        raise Deny("duplicate JSON keys")
    return dict(pairs)


def check_create(body):
    only(body, CREATE_KEYS, "body")
    need(
        deectf(body.get("Labels")),
        "container needs a DeeCTF label (ctfd.managed=true or deectf.solvecheck=1)",
    )
    hc = body.get("HostConfig") or {}
    only(hc, HOST_KEYS, "HostConfig")
    need(
        isinstance(hc.get("Memory"), int) and hc["Memory"] > 0,
        "a memory limit is required",
    )
    caps = {str(c).upper().removeprefix("CAP_") for c in hc.get("CapAdd") or []}
    need(caps <= CAPS_OK, f"CapAdd {sorted(caps - CAPS_OK)} is not allowed")
    need(
        all(str(s).lower() in NNP for s in hc.get("SecurityOpt") or []),
        "SecurityOpt is not allowed",
    )
    for binds in (hc.get("PortBindings") or {}).values():
        for b in binds or []:
            only(b, {"HostIp", "HostPort"}, "PortBindings")
            port = str(b.get("HostPort") or "0")
            need(
                port.isdigit() and (port == "0" or int(port) >= 1024),
                "host ports below 1024 are not allowed",
            )
    need(
        network_ok(hc.get("NetworkMode") or "default"),
        f"network {hc.get('NetworkMode')!r} is not allowed",
    )
    nc = body.get("NetworkingConfig") or {}
    only(
        nc, {"EndpointsConfig"}, "NetworkingConfig"
    )  # the SDK sends {"<net>": null}, which Docker ignores
    for net, ep in (nc.get("EndpointsConfig") or {}).items():
        need(network_ok(net), f"network {net!r} is not allowed")
        only(ep or {}, {"Aliases"}, "EndpointsConfig")


def check_network_create(body):
    only(body, NET_KEYS, "body")
    need(deectf(body.get("Labels")), "network needs a DeeCTF label")
    need(
        body.get("Driver") in (None, "", "bridge"), "only the bridge driver is allowed"
    )
    need(set(body.get("Options") or {}) <= NET_OPTS, "network options are not allowed")


def check_connect(net, body):
    only(body, {"Container", "Force"}, "body")
    need(
        network_ok(net) and net not in ("default", "bridge", "none"),
        "network is not a DeeCTF network",
    )
    need(container_ok(body.get("Container")), "container is not a DeeCTF container")


def tag_ok(tag):
    """A build may only (over)write a tag that is new, deectf-*, or was built by DeeCTF."""
    if tag.startswith("deectf-"):
        return True
    d = inspect(f"/images/{quote(tag, safe='/:@')}/json")
    return (
        d is None
        or ((d.get("Config") or {}).get("Labels") or {}).get("deectf.build") == "1"
    )


def check_build(q):
    need(
        set(q) <= BUILD_PARAMS,
        f"build parameters {sorted(set(q) - BUILD_PARAMS)} are not allowed",
    )
    need(
        all(v in ("", "default", "bridge") for v in q.get("networkmode", [])),
        "build networkmode is not allowed",
    )
    for t in q.get("t", []):
        need(tag_ok(t), f"tag {t!r} belongs to an image DeeCTF did not build")


def policy(method, path, q, body):
    """Raise Deny unless the request is allowed. `body` is parsed JSON where the policy needs it."""

    def m(rx):
        return re.fullmatch(rx, path)

    if (method, path) in {
        ("GET", "/_ping"),
        ("HEAD", "/_ping"),
        ("GET", "/version"),
        ("GET", "/info"),
        ("GET", "/images/json"),
        ("GET", "/networks"),
        ("GET", "/containers/json"),
    }:
        return
    if method == "GET" and (m(r"/images/" + IMAGE + "/json") or m("/networks/" + NAME)):
        return
    if method == "POST" and path == "/containers/create":
        return check_create(body)
    r = m(
        "/containers/"
        + NAME
        + r"(?:/(json|logs|archive|start|stop|kill|restart|wait|update|rename))?"
    )
    if r:
        allowed = {
            None: {"DELETE"},
            "json": {"GET"},
            "logs": {"GET"},
            "archive": {"GET", "HEAD", "PUT"},
        }
        need(method in allowed.get(r[2], {"POST"}), "endpoint is not allowed")
        return need(container_ok(r[1]), "container is not a DeeCTF container")
    if method == "POST" and path == "/networks/create":
        return check_network_create(body)
    r = m("/networks/" + NAME + "/(connect|disconnect)")
    if method == "POST" and r:
        return check_connect(r[1], body)
    r = m("/networks/" + NAME)
    if method == "DELETE" and r:
        return need(
            r[1] not in ("default", "bridge", "none") and network_ok(r[1]),
            "not a DeeCTF network",
        )
    if method == "POST" and path == "/build":
        return check_build(q)
    if method == "POST" and path == "/images/create":
        return need(
            q.get("fromImage") and "fromSrc" not in q,
            "only pulls (fromImage) are allowed",
        )
    r = m("/images/" + IMAGE)
    if method == "DELETE" and r:
        return need(r[1].startswith("deectf-"), "only deectf-* images may be deleted")
    r = m("/images/" + IMAGE + "/tag")
    if method == "POST" and r:
        return need(
            all(x.startswith("deectf-") for x in q.get("repo", [""])),
            "only deectf-* repos may be tagged",
        )
    raise Deny("endpoint is not allowed")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # only denies and errors are logged
        pass

    def deny(self, code, msg):
        print(
            f"DENY {self.client_address[0]} {self.command} {self.path}: {msg}",
            file=sys.stderr,
            flush=True,
        )
        data = json.dumps({"message": f"docker-guard: {msg}"}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)

    def handle_any(self):
        self.close_connection = (
            True  # one request per connection: nothing unchecked can follow a body
        )
        h = self.headers
        url = urlsplit(self.path)
        path = re.sub(r"^/v[0-9.]+(?=/)", "", unquote(url.path))
        q = parse_qs(url.query, keep_blank_values=True)
        te, cl = h.get("Transfer-Encoding"), h.get("Content-Length")
        try:
            need(
                path.startswith("/")
                and "//" not in path
                and not re.search(r"/\.\.?(/|$)", path),
                "bad path",
            )
            if TOKEN and path not in (
                "/_ping",
                "/version",
            ):  # the SDK asks /version before headers can be set
                need(
                    hmac.compare_digest(
                        h.get(TOKEN_HEADER, "").encode(), TOKEN.encode()
                    ),
                    "bad or missing token",
                )
            need(not (te and cl) and te in (None, "chunked"), "bad body framing")
            need(
                "upgrade" not in h.get("Connection", "").lower()
                and not h.get("Upgrade"),
                "upgrades are not allowed",
            )
            # Docker merges form-encoded bodies into the query: never let a body carry parameters.
            need(
                "form" not in h.get("Content-Type", "").lower(),
                "form bodies are not allowed",
            )
            body = None
            if self.command == "POST" and re.fullmatch(
                r"/(containers|networks)/create|/networks/[^/]+/(dis)?connect", path
            ):
                raw = self.read_all(te, cl)
                try:
                    body = json.loads(raw or b"{}", object_pairs_hook=no_dupes)
                except ValueError:
                    raise Deny("body is not valid JSON")
            policy(self.command, path, q, body)
            with capacity(self.command, path):
                self.forward(te, cl, raw if body is not None else None)
        except AtCapacity as e:
            return self.deny(429, str(e))
        except Deny as e:
            return self.deny(403, str(e))
        except Exception as e:  # noqa: BLE001  daemon unreachable during an inspect, ...
            return self.deny(502, f"policy check failed: {e}")

    def read_all(self, te, cl):
        if te:
            out = b""
            while True:
                size = int(self.rfile.readline(100).split(b";")[0], 16)
                need(len(out) + size <= MAX_JSON, "body too large")
                out += self.rfile.read(size)
                self.rfile.readline(10)
                if not size:
                    while self.rfile.readline(1000) not in (b"\r\n", b"\n", b""):
                        pass
                    return out
        n = int(cl or 0)
        need(n <= MAX_JSON, "body too large")
        return self.rfile.read(n)

    def forward(self, te, cl, body):
        up = socket.socket(socket.AF_UNIX)
        up.settimeout(
            3600
        )  # ponytail: an abandoned silent stream holds a thread up to 1h
        try:
            up.connect(SOCK)
            head = [f"{self.command} {self.path} HTTP/1.1"]
            head += [
                f"{k}: {v}"
                for k, v in self.headers.items()
                if k.lower() not in HOP | {"content-length", "transfer-encoding"}
            ]
            if body is not None:
                head.append(f"Content-Length: {len(body)}")
            elif te:
                head.append("Transfer-Encoding: chunked")
            elif cl:
                head.append(f"Content-Length: {int(cl)}")
            up.sendall(
                ("\r\n".join(head + ["Connection: close", "", ""])).encode("latin-1")
            )
            if body is not None:
                up.sendall(body)
            elif te:  # relay the chunked framing exactly, stop at the last chunk
                while True:
                    line = self.rfile.readline(100)
                    size = int(line.split(b";")[0], 16)
                    up.sendall(line)
                    self.copy(size + 2, up)
                    if not size:
                        break
            elif cl:
                self.copy(int(cl), up)
            while (
                True
            ):  # stream the response as it comes (build output, logs, wait, pull)
                try:
                    data = up.recv(65536)
                except (
                    ConnectionResetError
                ):  # /build leaves tar padding unread: reset comes after all data
                    break
                if not data:
                    break
                self.wfile.write(data)
        except (OSError, ValueError) as e:
            print(f"ERROR {self.command} {self.path}: {e}", file=sys.stderr, flush=True)
        finally:
            up.close()

    def copy(self, n, up):
        while n > 0:
            data = self.rfile.read(min(n, 65536))
            if not data:
                raise OSError("client closed mid-body")
            up.sendall(data)
            n -= len(data)

    do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = handle_any


if __name__ == "__main__":
    if "--selftest" in sys.argv:

        def denied(*a):
            try:
                policy(*a)
                return False
            except Deny:
                return True

        globals()["inspect"] = lambda p: None  # no daemon: nothing is labelled
        assert not denied("GET", "/_ping", {}, None)
        assert denied("POST", "/swarm/init", {}, None)
        assert denied("POST", "/containers/prune", {}, None)
        assert denied("POST", "/containers/x/exec", {}, None)
        assert denied("POST", "/containers/x/stop", {}, None)
        ok = {
            "Image": "i",
            "Labels": {"ctfd.managed": "true"},
            "HostConfig": {"Memory": 1, "NetworkMode": "none"},
        }
        assert not denied("POST", "/containers/create", {}, ok)
        for bad in (
            {"Privileged": True},
            {"privileged": True},
            {"Binds": ["/:/host"]},
            {"Memory": 0},
            {"NetworkMode": "host"},
            {"PidMode": "host"},
            {"CapAdd": ["SYS_ADMIN"]},
        ):
            assert denied(
                "POST",
                "/containers/create",
                {},
                dict(ok, HostConfig=dict(ok["HostConfig"], **bad)),
            ), bad
        assert denied("POST", "/containers/create", {}, dict(ok, Labels={}))
        assert denied("POST", "/build", {"networkmode": ["host"]}, None)
        assert denied("POST", "/build", {"extrahosts": ["a:1.2.3.4"]}, None)
        assert not denied(
            "POST", "/build", {"t": ["anything:new"], "memory": ["1"]}, None
        )
        print("selftest OK")
        sys.exit(0)
    port = int(os.environ.get("PORT", "2375"))
    print(
        f"docker-guard on :{port} -> {SOCK} (token {'on' if TOKEN else 'OFF'})",
        file=sys.stderr,
        flush=True,
    )
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()

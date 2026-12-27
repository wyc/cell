"""Root stages only opaque files. All package parsing and HTTP run as the worker."""

from collections import deque
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import time

MIB = 1024**2
MAX_PREVIEW = 256 * 1024


def frame(stream, limit):
    length = int.from_bytes(stream.read(4), "big")
    if not 0 < length <= limit:
        raise ValueError("Invalid replay frame")
    data = stream.read(length)
    if len(data) != length:
        raise ValueError("Truncated replay frame")
    return data


def stage(work, stream):
    header = json.loads(frame(stream, 2 * MIB))
    root = work / "project" if (work / "project").is_dir() else work / "input"
    if header["locks"]:
        actual = {}
        for name in ("Cargo.lock", "package-lock.json"):
            path = root / name
            if path.is_symlink():
                raise ValueError("Invalid replay lock")
            if path.exists():
                if not path.is_file() or path.stat().st_size > 4 * MIB:
                    raise ValueError("Invalid replay lock")
                actual[name] = hashlib.sha256(path.read_bytes()).hexdigest()
        if actual != header["locks"]:
            raise ValueError("Replay does not match project lockfiles")
    folder = work / "replay"
    folder.mkdir(mode=0o755)
    total = 0
    if len(header["kinds"]) > 2000:
        raise ValueError("Replay artifact limit")
    for d in header["kinds"]:
        data = frame(stream, 16 * MIB)
        total += len(data)
        if (
            total > 128 * MIB
            or hashlib.new("sha256" if len(d) == 64 else "sha512", data).hexdigest()
            != d
        ):
            raise ValueError("Invalid replay content")
        path = folder / ("resource.bin" if header["kinds"][d] == "resource" else d)
        path.write_bytes(data)
        path.chmod(0o444)
    if stream.read(1):
        raise ValueError("Trailing replay data")
    (folder / "plan").write_text(json.dumps(header))
    (folder / "plan").chmod(0o444)
    if header.get("reads"):
        helper = folder / "cell-read"
        helper.write_text("""#!/usr/bin/python3 -I
import runpy, sys
from pathlib import Path
if len(sys.argv) != 2:
    sys.exit("Usage: cell-read NAME")
try:
    data=runpy.run_path("/run/replay.py")["read_client"](Path("/replay"),sys.argv[1])
    sys.stdout.buffer.write(data)
except (OSError,ValueError):
    sys.exit("Read denied or unavailable. Check cell inspect on the host.")
""")
        helper.chmod(0o555)
    folder.chmod(0o755)


def environment(folder):
    plan = json.loads((folder / "plan").read_bytes())
    env = {
        k.upper() + "_URL": (
            f"https://{r['host']}:{r['port']}"
            if "host" in r
            else f"http://127.0.0.1:{r['port']}"
        )
        for k, r in plan["fixtures"].items()
    }
    if any("host" in r for r in plan["fixtures"].values()):
        env.update(
            SSL_CERT_FILE="/etc/ssl/certs/ca-certificates.crt",
            REQUESTS_CA_BUNDLE="/etc/ssl/certs/ca-certificates.crt",
            NODE_EXTRA_CA_CERTS="/run/fixture-ca.crt",
        )
    if "Cargo.lock" in plan["locks"]:
        env.update(
            CARGO_HOME="/home/agent/.cache/cargo",
            CARGO_NET_OFFLINE="true",
            CARGO_TARGET_DIR="/home/agent/.cache/target",
        )
    if "package-lock.json" in plan["locks"]:
        env.update(
            npm_config_cache="/home/agent/.cache/npm",
            npm_config_offline="true",
            npm_config_audit="false",
            npm_config_fund="false",
            npm_config_update_notifier="false",
        )
    if "resource" in plan["kinds"].values():
        env["REPLAY_RESOURCE"] = "/replay/resource.bin"
    return env


def vendor(path, folder, digest, budget):
    import gzip
    import io
    import tarfile

    # Bound even metadata and padding before asking tarfile to parse the tar.
    with gzip.open(path, "rb") as compressed:
        data = compressed.read(min(budget[0], 64 * MIB) + 1)
    budget[0] -= len(data)
    if budget[0] < 0 or len(data) > 64 * MIB:
        raise ValueError("Crate expansion limit")
    checks = {}
    folder.mkdir(parents=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for entry in tar:
            budget[1] -= 1
            parts = entry.name.split("/")
            if (
                budget[1] < 0
                or len(parts) > 48
                or parts[0] != folder.name
                or any(p in ("", ".", "..") or "\\" in p for p in parts)
                or not (
                    entry.isdir() or entry.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                )
                or entry.issparse()
                or not 0 <= entry.size <= 16 * MIB
            ):
                raise ValueError("Unsupported crate entry")
            if entry.isdir():
                continue
            relative = "/".join(parts[1:])
            dest = folder / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(entry) as src, dest.open("xb") as out:
                content = src.read()
                out.write(content)
            checks[relative] = hashlib.sha256(content).hexdigest()
            if entry.mode & 0o111:
                dest.chmod(0o700)
    with (folder / ".cargo-checksum.json").open("x") as out:
        json.dump(dict(files=checks, package=digest), out)


def materialize(folder, cache, plan):
    import shutil

    budget = [256 * MIB, 60000]
    for d, kind in plan["kinds"].items():
        if kind == "resource":
            continue
        if kind == "npm":
            # Pacote first looks up a tarball by its lockfile SRI.
            path = cache / "npm/_cacache/content-v2/sha512" / d[:2] / d[2:4] / d[4:]
            path.parent.mkdir(parents=True, exist_ok=True)
            with (folder / d).open("rb") as src, path.open("xb") as out:
                shutil.copyfileobj(src, out)
        else:
            if not re.fullmatch("[a-zA-Z0-9_+-][a-zA-Z0-9_.+-]{0,170}", kind):
                raise ValueError("Invalid vendor path")
            vendor(folder / d, cache / "vendor" / kind, d, budget)
    if "Cargo.lock" in plan["locks"]:
        (cache / "vendor").mkdir(exist_ok=True)
        (cache / "cargo").mkdir(exist_ok=True)
        with (cache / "cargo/config.toml").open("x") as config:
            config.write(
                '[net]\noffline=true\n[source.crates-io]\nreplace-with="prepared"\n[source.prepared]\ndirectory='
                + json.dumps(str(cache / "vendor"))
                + "\n"
            )


def fixture_trust(work, uid, gid, *, openssl="/usr/bin/openssl"):
    """Guest bootstrap. Build an isolated worker trust bundle entirely in tmpfs."""
    import secrets
    import subprocess
    import tempfile

    plan = json.loads((work / "replay/plan").read_bytes())
    hosts = [r["host"] for r in plan["fixtures"].values() if "host" in r]
    if not hosts:
        return []
    if len(hosts) > 4 or not all(
        re.fullmatch(r"[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?\.test", h) for h in hosts
    ):
        raise ValueError("Invalid test hostname")
    # Never reuse a directory the worker could have modified on a previous launch.
    root = Path(tempfile.mkdtemp(dir=work))
    keys = root / "keys"
    keys.mkdir(mode=0o700)
    (root / "hosts").write_bytes(
        (work / "etc/hosts").read_bytes()
        + b"".join(f"127.0.0.1 {h}\n".encode("ascii") for h in hosts)
    )
    (root / "hosts").chmod(0o444)
    with tempfile.TemporaryDirectory(dir=root) as tmp:

        def issue(*args):
            subprocess.run(
                [openssl, *args],
                cwd=tmp,
                check=True,
                timeout=8,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin"},
            )

        directory = Path(tmp)
        (directory / "cert.cnf").write_text(
            "[req]\ndistinguished_name=dn\n[dn]\n[ca]\n"
            "basicConstraints=critical,CA:TRUE,pathlen:0\n"
            "keyUsage=critical,keyCertSign,cRLSign\n"
            "subjectKeyIdentifier=hash\n"
            "nameConstraints=critical,permitted;DNS:.test\n"
            "[server]\nbasicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n"
            "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid:always\n"
            "subjectAltName=" + ",".join("DNS:" + h for h in hosts) + "\n"
        )
        for role in ("ca", "server"):
            issue(
                "ecparam",
                "-name",
                "prime256v1",
                "-genkey",
                "-noout",
                "-out",
                role + ".key",
            )
        issue(
            "req",
            "-new",
            "-x509",
            "-sha256",
            "-days",
            "7",
            "-config",
            "cert.cnf",
            "-extensions",
            "ca",
            "-subj",
            "/CN=Cell fixture " + secrets.token_hex(8),
            "-key",
            "ca.key",
            "-out",
            "ca.crt",
        )
        issue(
            "req",
            "-new",
            "-config",
            "cert.cnf",
            "-subj",
            "/CN=" + hosts[0],
            "-key",
            "server.key",
            "-out",
            "server.csr",
        )
        issue(
            "x509",
            "-req",
            "-in",
            "server.csr",
            "-CA",
            "ca.crt",
            "-CAkey",
            "ca.key",
            "-set_serial",
            "0x" + secrets.token_hex(16),
            "-sha256",
            "-days",
            "7",
            "-extfile",
            "cert.cnf",
            "-extensions",
            "server",
            "-out",
            "server.crt",
        )
        ca = (directory / "ca.crt").read_bytes()
        (root / "bundle").write_bytes(
            (work / "etc/ssl/certs/ca-certificates.crt").read_bytes() + b"\n" + ca
        )
        (root / "ca").write_bytes(ca)
        leaf = keys / "server.pem"
        leaf.write_bytes(
            (directory / "server.crt").read_bytes()
            + (directory / "server.key").read_bytes()
        )
    # The signing key has already been removed. Bootstrap consumes the leaf
    # before the first command. The controller never mounts any of these files.
    for path in (root / "bundle", root / "ca"):
        path.chmod(0o444)
    leaf.chmod(0o400)
    os.chown(leaf, uid, gid)
    os.chown(keys, uid, gid)
    return [
        "--ro-bind",
        str(root / "hosts"),
        "/etc/hosts",
        "--ro-bind",
        str(root / "bundle"),
        "/etc/ssl/certs/ca-certificates.crt",
        "--ro-bind",
        str(root / "ca"),
        "/run/fixture-ca.crt",
        "--bind",
        str(keys),
        "/run/fixture-keys",
    ]


def fixture_context(keys):
    import ssl

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    key = keys / "server.pem"
    try:
        context.load_cert_chain(str(key))
    finally:
        key.unlink()

    def remember_name(conn, name, _context):
        conn.fixture_name = name

    context.sni_callback = remember_name
    return context


def request(conn, authority):
    """One small HTTP/1.x request. No forwarding, raw request logs or connection reuse."""
    end = time.monotonic() + 3

    def read(size):
        conn.settimeout(max(0.001, end - time.monotonic()))
        block = conn.recv(size)
        if not block or time.monotonic() > end:
            raise ValueError("Incomplete request")
        return block

    data = bytearray()
    while b"\r\n\r\n" not in data:
        if len(data) >= 8192:
            raise ValueError("Headers too long")
        data.extend(read(min(1024, 8192 - len(data))))
    header, body = bytes(data).split(b"\r\n\r\n", 1)
    first, *lines = header.split(b"\r\n")
    method, path, version = first.decode("ascii").split(" ")
    if version not in ("HTTP/1.0", "HTTP/1.1") or not path.startswith("/"):
        raise ValueError("Invalid HTTP request")
    fields = {}
    for line in lines:
        name, sep, value = line.partition(b":")
        name = name.lower()
        if not sep or not re.fullmatch(rb"[a-z0-9_-]+", name) or name in fields:
            raise ValueError("Invalid or repeated header")
        fields[name] = value.strip(b" \t")
    if (
        fields.get(b"host", b"").lower() != authority.encode()
        or {b"transfer-encoding", b"upgrade", b"expect"} & fields.keys()
    ):
        raise ValueError("Invalid fixture request")
    size = fields.get(b"content-length", b"0")
    if not re.fullmatch(rb"[0-9]{1,5}", size) or not len(body) <= int(size) <= 65536:
        raise ValueError("Invalid body size")
    remain = int(size) - len(body)
    while remain:
        remain -= len(read(min(remain, 4096)))
    return method, path


class FixtureActivity:
    """One bounded, worker-local recorder per listener. Never retain request strings."""

    def __init__(self, trace):
        self.start = time.monotonic()
        self.events = deque(maxlen=64 if trace else 0)
        self.stats = dict(requests=0, matched=0, missed=0, rejected=0, last_ms=0)

    def record(self, outcome, start, status=0, route=None):
        now = time.monotonic()
        elapsed = round((now - start) * 1000)
        self.stats[outcome] += 1
        if outcome != "rejected":
            self.stats["requests"] += 1
            self.stats["last_ms"] = elapsed
        if self.events.maxlen:
            self.events.append(
                dict(
                    at_ms=round((now - self.start) * 1000),
                    outcome=outcome,
                    status=status,
                    route=route,
                    elapsed_ms=elapsed,
                )
            )

    def report(self, path):
        if path == "/_cell/stats":
            data = self.stats
        elif not self.events.maxlen:
            return dict(status=404, body='{"error":"network trace disabled"}\n')
        else:
            data = dict(
                limit=self.events.maxlen,
                events=list(self.events),
                overwritten=self.stats["requests"]
                + self.stats["rejected"]
                - len(self.events),
            )
        return dict(status=200, body=json.dumps(data, separators=(",", ":")) + "\n")


def fixture_response(activity, route, start, routes, default=None):
    if route is None:
        activity.record("rejected", start, 400)
        return dict(status=400, body='{"error":"invalid fixture request"}')
    if route in (("GET", "/_cell/stats"), ("GET", "/_cell/trace")):
        return activity.report(route[1])
    if default is not None:
        slot, response = 1, default
    elif route in routes:
        slot, response = routes[route]
    else:
        activity.record("missed", start, 404)
        return dict(status=404, body='{"error":"no matching fixture"}')
    time.sleep(response.get("delay_ms", 0) / 1000)
    activity.record("matched", start, response["status"], slot)
    return response


def send_fixture(conn, response):
    body = response["body"].encode()
    conn.settimeout(2)
    conn.sendall(
        (
            f"HTTP/1.1 {response['status']} Fixture\r\n"
            f"Content-Type: {response.get('type', 'application/json')}\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Cache-Control: no-store\r\nConnection: close\r\n\r\n"
        ).encode()
        + body
    )


def https_fixture(server, row, context, trace=False):
    import contextlib

    routes = {(r["method"], r["path"]): (i, r) for i, r in enumerate(row["routes"], 1)}
    authority = f"{row['host']}:{row['port']}"
    activity = FixtureActivity(trace)
    while True:
        raw, _ = server.accept()
        start = time.monotonic()
        with raw:
            raw.settimeout(3)
            try:
                with context.wrap_socket(raw, server_side=True) as conn:
                    try:
                        if getattr(conn, "fixture_name", None) != row["host"]:
                            raise ValueError("Unexpected TLS name")
                        route = request(conn, authority)
                    except ValueError:
                        route = None
                    response = fixture_response(activity, route, start, routes)
                    # Count the policy decision once even if the client disconnected.
                    with contextlib.suppress(OSError):
                        send_fixture(conn, response)
                        conn.settimeout(0.2)
                        conn.unwrap()
            except (ValueError, OSError):
                activity.record("rejected", start)


def fixture(server, row, trace=False):
    import contextlib

    activity = FixtureActivity(trace)
    while True:
        conn, _ = server.accept()
        start = time.monotonic()
        with conn:
            conn.settimeout(2)
            try:
                data = bytearray()
                while b"\r\n\r\n" not in data and len(data) < 8192:
                    chunk = conn.recv(min(1024, 8192 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
                if not data.startswith(b"GET /") or b"\r\n\r\n" not in data:
                    activity.record("rejected", start)
                    continue
                path = data.split(b" ", 2)[1].decode("ascii")
            except (ValueError, OSError):
                activity.record("rejected", start)
                continue
            response = fixture_response(activity, ("GET", path), start, {}, row)
            with contextlib.suppress(OSError):
                send_fixture(conn, response)


def page(port):
    import http.client

    client = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        client.request(
            "GET", "/", headers={"Connection": "close", "Accept-Encoding": "identity"}
        )
        with client.getresponse() as reply:
            if (
                reply.status != 200
                or reply.getheader("Content-Encoding", "identity") != "identity"
            ):
                raise ValueError("Preview needs a direct 200 response")
            data = reply.read(MAX_PREVIEW + 1)
            if len(data) > MAX_PREVIEW or reply.length:
                raise ValueError("Invalid preview size")
            data.decode("utf8")
            return data
    finally:
        client.close()


def previews(path, port):
    import http.client

    while True:
        if path.exists():
            try:
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                    client.settimeout(3)
                    client.connect(str(path))
                    data = page(port)
                    client.sendall(len(data).to_bytes(4, "big") + data)
            except (http.client.HTTPException, ValueError, OSError):
                pass
        time.sleep(0.15)


def capture(work):
    # Guest root owns a short-lived rendezvous in a read-only worker mount.
    # The worker supplies only opaque bytes and never chooses a host endpoint.
    folder = work / "replay"
    if not json.loads((folder / "plan").read_bytes())["preview"]:
        raise ValueError("No preview requested")
    path = folder / "request"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        try:
            server.listen(1)
            server.settimeout(2)
            path.chmod(0o666)
            conn, _ = server.accept()
            path.unlink()
            with conn:
                deadline = time.monotonic() + 3
                body = bytearray()
                size = 0
                while len(body) < 4 + size:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise TimeoutError("Preview timed out")
                    conn.settimeout(left)
                    part = conn.recv(65536)
                    if not part:
                        raise ValueError("Incomplete preview")
                    body.extend(part)
                    if len(body) >= 4:
                        size = int.from_bytes(body[:4], "big")
                        if not 0 < size <= MAX_PREVIEW or len(body) > size + 4:
                            raise ValueError("Invalid preview")
                return bytes(body[4:])
        finally:
            path.unlink(missing_ok=True)


def worker():
    import threading

    folder = Path("/replay")
    plan = json.loads((folder / "plan").read_bytes())
    cache = Path("/home/agent/.cache")
    # A failed save may reopen the shell in this same sandbox.
    if not (cache / "replay-ready").exists():
        materialize(folder, cache, plan)
        (cache / "replay-ready").touch()
    if not plan["fixtures"] and not plan["preview"]:
        return
    context = None
    if any("host" in r for r in plan["fixtures"].values()):
        context = fixture_context(Path("/run/fixture-keys"))
    servers = [
        (socket.create_server(("127.0.0.1", row["port"])), row)
        for row in plan["fixtures"].values()
    ]
    # The namespace init owns the lifetime of this unprivileged helper.
    if os.fork():
        for server, _ in servers:
            server.close()
        return
    with open(os.devnull, "r+b", buffering=0) as idle:
        for fd in range(3):
            os.dup2(idle.fileno(), fd)
    try:
        trace = plan.get("network_trace") is True
        for server, row in servers:
            if "host" in row:
                threading.Thread(
                    target=https_fixture,
                    args=(server, row, context, trace),
                    daemon=True,
                ).start()
            else:
                threading.Thread(
                    target=fixture, args=(server, row, trace), daemon=True
                ).start()
        if plan["preview"]:
            previews(folder / "request", plan["preview"])
        else:
            while True:
                time.sleep(3600)
    finally:
        os._exit(0)


def read_bridge(work, source, sink):
    """Guest root converts a worker request into one fixed operation slot."""
    folder = work / "replay"
    names = json.loads((folder / "plan").read_bytes())["reads"]
    path = folder / "broker"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
        try:
            server.listen(4)
            path.chmod(0o666)
            sink.write(b"1")
            sink.flush()
            import select

            while True:
                readable, _, _ = select.select([server, source], [], [])
                if source in readable:
                    return
                client, _ = server.accept()
                with client:
                    deadline = time.monotonic() + 2
                    try:
                        name = b""
                        while len(name) < 33 and b"\n" not in name:
                            client.settimeout(max(0, deadline - time.monotonic()))
                            chunk = client.recv(33 - len(name))
                            if not chunk:
                                break
                            name += chunk
                    except OSError:
                        continue
                    number = next(
                        (
                            i
                            for i, key in enumerate(names, 1)
                            if name == key.encode() + b"\n"
                        ),
                        0,
                    )
                    sink.write(bytes([number]))
                    sink.flush()
                    header = source.read(4)
                    size = int.from_bytes(header, "big")
                    if len(header) != 4 or size > MIB:
                        return
                    data = source.read(size)
                    if len(data) != size:
                        return
                    try:
                        client.settimeout(2)
                        client.sendall(header + data)
                    except OSError:
                        continue
        finally:
            path.unlink(missing_ok=True)


def read_client(folder, name):
    if not re.fullmatch("[a-z][a-z0-9-]{0,30}", name):
        raise ValueError("Invalid read name")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.settimeout(35)
        client.connect(str(folder / "broker"))
        client.sendall(name.encode() + b"\n")
        with client.makefile("rb") as stream:
            return frame(stream, MIB)

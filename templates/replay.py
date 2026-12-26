"""Root stages only opaque files. All package parsing and HTTP run as the worker."""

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
    folder.chmod(0o755)


def environment(folder):
    plan = json.loads((folder / "plan").read_bytes())
    env = {
        k.upper() + "_URL": f"http://127.0.0.1:{r['port']}"
        for k, r in plan["fixtures"].items()
    }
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


def fixture(server, row):
    body = row["body"].encode()
    while True:
        conn, _ = server.accept()
        with conn:
            conn.settimeout(2)
            try:
                data = bytearray()
                while b"\r\n\r\n" not in data and len(data) < 8192:
                    chunk = conn.recv(1024)
                    if not chunk:
                        break
                    data.extend(chunk)
                if not data.startswith(b"GET /") or b"\r\n\r\n" not in data:
                    continue
                time.sleep(row["delay_ms"] / 1000)
                conn.sendall(
                    f"HTTP/1.1 {row['status']} Fixture\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                    + body
                )
            except OSError:
                continue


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
        for server, row in servers:
            threading.Thread(target=fixture, args=(server, row), daemon=True).start()
        if plan["preview"]:
            previews(folder / "request", plan["preview"])
        else:
            while True:
                time.sleep(3600)
    finally:
        os._exit(0)

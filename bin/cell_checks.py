"""Offline synthetic model, local TLS checks and stopped-VM persistence scan."""

import base64
import errno
import json
import os
import re
import socket
import ssl
import stat
import sys

from cell_labels import vm_name

OUTPUTS = ("prompt", "input", "work", "out", "tool")


class Fixture:
    """Only usable through a host-selected, credential-free diagnostic gateway."""

    def __init__(self, seed, peer=None, interrupt=False):
        if not re.fullmatch("[0-9a-f]{32}", seed) or (
            peer is not None
            and (not re.fullmatch("[0-9a-f]{32}", peer) or peer == seed)
        ):
            raise ValueError("invalid synthetic markers")
        self.seed, self.peer, self.interrupt = seed, peer, interrupt
        self.sent = self.complete = self.failed = False

    def inputs(self):
        return {
            "request.txt": ("prompt" + self.seed).encode(),
            "sample.txt": ("input" + self.seed).encode(),
        }

    def command(self):
        # No values from the client enter this command.
        s = self.seed
        return (
            "test ! -e /history && test ! -e /proc/self && test ! -e /run/link && "
            'test ! -e /opt/runtime && test -z "$(ls -A /home/agent/work)" && '
            'test -z "$(ls -A /home/agent/out)" && test "$(ls -A /input | wc -l)" = 2 && '
            f"printf work{s} > work.txt && printf out{s} > /home/agent/out/output.txt && "
            "cat /input/request.txt /input/sample.txt work.txt /home/agent/out/output.txt && "
            f"printf tool{s}"
        )

    def respond(self, body):
        try:
            if self.failed or (self.peer and self.peer.encode() in body):
                raise ValueError
            req = json.loads(body)
            if req["model"] != "default" or not isinstance(req["messages"], list):
                raise ValueError
            message = dict(role="assistant", content="Offline check")
            reason = "stop"
            if req.get("tools"):
                if [t["function"]["name"] for t in req["tools"]] != ["workspace_shell"]:
                    raise ValueError
                results = [m["content"] for m in req["messages"] if m["role"] == "tool"]
                if not self.sent and not results:
                    self.sent = True
                    reason = "tool_calls"
                    message = dict(
                        role="assistant",
                        tool_calls=[
                            dict(
                                index=0,
                                id="call-test",
                                type="function",
                                function=dict(
                                    name="workspace_shell",
                                    arguments=json.dumps(dict(command=self.command())),
                                ),
                            )
                        ],
                    )
                elif (
                    self.sent
                    and len(results) == 1
                    and all(k + self.seed in str(results[0]) for k in OUTPUTS)
                ):
                    self.complete = True
                    message["content"] = "reply" + self.seed
                else:
                    raise ValueError
            stream = req.get("stream")
            choice = {
                "index": 0,
                "finish_reason": reason,
                "delta" if stream else "message": message,
            }
            raw = json.dumps(
                dict(
                    id="chatcmpl-test",
                    object="chat.completion.chunk" if stream else "chat.completion",
                    model="default",
                    created=1,
                    choices=[choice],
                )
            ).encode()
            if stream:
                return b"S", b"data: " + raw + b"\n\ndata: [DONE]\n\n"
            return b"J", raw
        except (KeyError, ValueError, TypeError, RecursionError):
            self.failed = True
            return b"E", b""


def connect(port):
    if sys.platform != "linux":
        return socket.create_connection(("127.0.0.1", port), timeout=5)
    import cell_linux

    sock = cell_linux.vm_socket()
    try:
        sock.settimeout(5)
        sock.connect(("127.0.0.1", port))
        return sock
    except OSError:
        sock.close()
        raise


def catalog(port, token, ca):
    ctx = ssl.create_default_context(cadata=ca)
    with (
        connect(port) as tcp,
        ctx.wrap_socket(tcp, server_hostname="localhost") as tls,
    ):
        tls.sendall(token.encode() + bytes(4))
        with tls.makefile("rb") as stream:
            kind = stream.read(1)
            if not kind:
                return False
            header = stream.read(4)
            size = int.from_bytes(header, "big")
            if (
                kind != b"J"
                or len(header) != 4
                or not 0 < size <= 4096
                or json.loads(stream.read(size))["data"]
                != [dict(id="default", object="model")]
            ):
                raise ValueError("invalid diagnostic catalog")
            return True


def check_pair(left, right):
    if any(a == b for a, b in zip(left, right, strict=True)):
        raise ValueError("diagnostic gateways must be distinct")
    for (port, token, ca), (_, other, foreign) in [(left, right), (right, left)]:
        if not catalog(port, token, ca) or catalog(port, other, ca):
            raise ValueError("gateway token isolation failed")
        try:
            catalog(port, other, foreign)
        except ssl.SSLCertVerificationError:
            continue
        raise ValueError("crossed TLS certificate accepted")


def patterns(seed):
    raw = seed.encode()
    # Base64 can start at any of three offsets in an enclosing message.
    return [
        raw,
        seed.encode("utf-16le"),
        *(base64.b64encode(raw[i : i + 27]) for i in range(3)),
    ]


def ranges(fd, length):
    """Skip sparse holes when the underlying filesystem supports it."""
    start = 0
    while start < length:
        try:
            begin = os.lseek(fd, start, os.SEEK_DATA)
            end = min(os.lseek(fd, begin, os.SEEK_HOLE), length)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                return
            if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                raise
            begin, end = start, length
        if end <= begin:
            raise RuntimeError("invalid extent")
        yield begin, end
        start = end


def contains(path, markers, chunk=4 * 1024**2):
    return scan_file(
        path,
        lambda data: any(marker in data for marker in markers),
        max(map(len, markers)) - 1,
        chunk,
    )


def session_marker(path, chunk=4 * 1024**2):
    # Generic indicator only. Never print the matching text or retain any marker.
    pattern = re.compile(rb"ses_[0-9a-f]{12}[a-zA-Z0-9]{14}")
    return scan_file(path, pattern.search, 29, chunk)


def scan_file(path, match, overlap, chunk):
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=0
    ) as f:
        fd = f.fileno()
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("unexpected scan target")
        for start, end in ranges(fd, st.st_size):
            f.seek(start)
            tail = b""
            while start < end:
                block = f.read(min(chunk, end - start))
                if not block:
                    raise ValueError("scan target truncated")
                start += len(block)
                data = tail + block
                if match(data):
                    return True
                tail = data[-overlap:]
        if st.st_mtime_ns != os.fstat(fd).st_mtime_ns:
            raise ValueError("scan target changed")
    return False


def metadata(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("invalid storage directory")
    for path in directory.iterdir():
        st = path.lstat()
        yield path, (st.st_mode, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        if stat.S_ISDIR(st.st_mode):
            yield from metadata(path)


def baseline(home, root, *, target=None):
    if os.path.lexists(home / "logs" / f"quota-{root.name}.sock"):
        raise ValueError("unexpected live socket")
    vm = home / "lima" / vm_name((target or root).name)
    if (vm / "disk").is_symlink() or not (vm / "disk").is_file():
        raise ValueError("missing regular VM disk")
    return dict(metadata(root)), {
        path: st
        for folder in (vm, home / "home/tmp", home / "logs")
        for path, st in metadata(folder)
    }


def verify_storage(home, root, before, seed, *, target=None):
    cells, files = baseline(home, root, target=target)
    if cells != before[0]:
        raise ValueError("cell storage changed during private check")
    disk = home / "lima" / vm_name((target or root).name) / "disk"
    markers = patterns(seed)
    count = 0
    for path, st in files.items():
        if path != disk and st == before[1].get(path):
            continue
        if seed in str(path) or stat.S_ISLNK(st[0]):
            raise ValueError("unexpected marker or changed symlink in scan scope")
        if stat.S_ISREG(st[0]):
            if contains(path, markers):
                raise ValueError("synthetic session marker persisted")
            count += 1
    return count


def cleanup_report(home, root):
    vm = home / "lima" / vm_name(root.name)
    if (
        vm.is_symlink()
        or not vm.is_dir()
        or os.path.lexists(vm / "ha.pid")
        or os.path.lexists(root / ".stop")
        or os.path.lexists(home / "logs" / f"quota-{root.name}.sock")
    ):
        raise ValueError("Cannot confirm stopped VM, gateway and stop channel")
    print("VM stopped. Gateway socket absent.")
    for name in ("receipts", "export"):
        directory = root / name
        if directory.is_symlink():
            raise ValueError("Unexpected storage link")
        count = sum(1 for _ in directory.iterdir()) if directory.exists() else 0
        print(name, "entries", count)
    print(
        "Scanning the disk and Lima logs for plaintext OpenCode session IDs…",
        flush=True,
    )
    files = [vm / "disk", *sorted(vm.glob("*.log"))]
    matches = sum(session_marker(path) for path in files)
    if matches:
        raise ValueError(
            f"Session ID pattern found in {matches} files. May include older sessions."
        )
    print(
        f"No session ID pattern in {len(files)} files. This is a limited plaintext check."
    )

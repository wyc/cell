"""Run-scoped fixed HTTPS reads over the existing Lima management channel."""

from collections import deque
import contextlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import threading
import time

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from cell_directory import Fetch
import cell_replay


def credential(home, profile, name, url):
    directory = home / "read-keys" / profile / Fetch(url).host
    for path in (directory.parent.parent, directory.parent, directory):
        info = path.lstat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise ValueError("Invalid read key directory")
    with os.fdopen(
        os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        st = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_uid != os.getuid()
            or st.st_nlink != 1
            or st.st_mode & 0o077
        ):
            raise ValueError("Invalid read key file")
        token = f.read(4098).removesuffix(b"\n")
    if not re.fullmatch(rb"[a-zA-Z0-9._~+/-]{8,4094}={0,2}", token):
        raise ValueError("Invalid read token")
    return token


def fetch(rule, token):
    target = Fetch(rule["url"])
    target.limit = rule["max_bytes"]
    data = target.read(bearer=token)
    if token and token in data:
        raise ValueError("Reflected credential")
    return data


class Broker:
    def __init__(self, templates, home, profile, rules, *, trace=False):
        self.templates, self.home, self.profile = templates, home, profile
        self.rules = rules
        self.rows = {
            name: dict(
                limit=rule["requests"],
                max_bytes=rule["max_bytes"],
                requests=0,
                failed=0,
                denied=0,
                bytes=0,
                last_ms=0,
                in_progress=0,
            )
            for name, rule in rules.items()
        }
        self.started = time.monotonic()
        self.recent = deque(maxlen=16 if trace else 0)
        self.overwritten = 0
        self.unknown = 0
        self.stopping = threading.Event()
        self.publish = lambda rows, unknown, state: None
        self.lock = threading.Lock()
        self.child = None

    def describe(self):
        for name, row in cell_replay.read_summary({"reads": self.rules}).items():
            mode = "authenticated" if row["authenticated"] else "public"
            print(
                f"Live read {name}  GET {row['host']} ({mode}), up to {row['requests']} calls, {row['max_bytes']} bytes each.",
                file=sys.stderr,
            )
        print(
            "The provider sees request timing. Returned data is available to the worker and may reach the model.",
            file=sys.stderr,
        )

    def allowed(self, name):
        # Revoking or changing an installed read does not expand an open session.
        return (
            not self.stopping.is_set()
            and cell_replay.profile(self.templates, self.profile)
            .get("reads", {})
            .get(name)
            == self.rules[name]
        )

    def download(self, name, rule):
        # An independent process enforces a wall clock bound including DNS and TLS.
        token = (
            credential(self.home, self.profile, name, rule["url"])
            if rule.get("bearer")
            else None
        )
        body = json.dumps([rule, token.decode("ascii") if token else None]).encode()
        with self.lock:
            if self.stopping.is_set():
                raise ValueError("Closed")
            self.child = proc = subprocess.Popen(
                [sys.executable, "-IB", __file__],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        try:
            data, _ = proc.communicate(body, timeout=rule["timeout"])
            if proc.returncode or not 0 < len(data) <= rule["max_bytes"]:
                raise ValueError("Read failed")
            return data
        finally:
            if proc.poll() is None:
                proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()
            with self.lock:
                self.child = None

    def record(self, number, outcome, start):
        if self.recent.maxlen:
            now = time.monotonic()
            if len(self.recent) == self.recent.maxlen:
                self.overwritten += 1
            self.recent.append(
                (
                    number,
                    outcome,
                    round(now - self.started),
                    round((now - start) * 1000),
                )
            )

    def request(self, number):
        # The guest can transmit only a one-byte operation number. There is no
        # URL, header, request body or arbitrary method on this interface.
        began = time.monotonic()
        if not 1 <= number <= len(self.rules):
            self.unknown += 1
            self.record(0, "denied", began)
            return b""
        name = list(self.rules)[number - 1]
        row = self.rows[name]
        try:
            allowed = self.allowed(name)
        except (ValueError, KeyError, TypeError, OSError):
            allowed = False
        if not allowed or row["requests"] >= row["limit"]:
            row["denied"] += 1
            self.record(number, "denied", began)
            return b""
        row["requests"] += 1
        row["in_progress"] = 1
        start = time.monotonic()
        self.publish(self.rows, self.unknown, "open")
        try:
            data = self.download(name, self.rules[name])
            if not self.allowed(name):
                row["denied"] += 1
                self.record(number, "denied", began)
                return b""
            self.record(number, "allowed", began)
            row["bytes"] += len(data)
            return data
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
            self.record(number, "failed", began)
            row["failed"] += 1
            return b""
        finally:
            row["in_progress"] = 0
            row["last_ms"] = max(1, round(1000 * (time.monotonic() - start)))

    def serve(self, channel):
        try:
            while not self.stopping.is_set():
                try:
                    msg = channel.recv(1)
                except socket.timeout:
                    continue
                if not msg:
                    break
                data = self.request(msg[0])
                self.publish(self.rows, self.unknown, "open")
                channel.sendall(len(data).to_bytes(4, "big") + data)
                if self.unknown + sum(r["denied"] for r in self.rows.values()) >= 64:
                    break
        except OSError:
            pass
        finally:
            channel.close()
            self.publish(self.rows, self.unknown, "closed")

    @contextlib.contextmanager
    def connect(self, start, publish):
        self.publish = publish
        self.publish(self.rows, 0, "starting")
        control, peer = socket.socketpair()
        thread = None
        with control, peer:
            proc = start(peer)
            peer.close()
            try:
                control.settimeout(15)
                if control.recv(1) != b"1":
                    raise ValueError("Live read channel unavailable")
                self.publish(self.rows, 0, "open")
                control.settimeout(2)
                thread = threading.Thread(
                    target=self.serve, args=(control,), daemon=True
                )
                thread.start()
                yield
            finally:
                self.stopping.set()
                with self.lock:
                    if self.child and self.child.poll() is None:
                        self.child.kill()
                with contextlib.suppress(OSError):
                    control.shutdown(socket.SHUT_RDWR)
                if thread is not None:
                    thread.join()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()


if __name__ == "__main__":
    try:
        rule, token = json.loads(sys.stdin.buffer.read(16384))
        signal.alarm(rule["timeout"])
        sys.stdout.buffer.write(fetch(rule, token.encode("ascii") if token else None))
    except (ValueError, OSError, KeyError, TypeError):
        sys.exit(1)

"""Per-launch guardian. Parent death is proved by a private socket reaching EOF."""

import contextlib
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import select
import signal
import socket
import subprocess
import sys
import threading
import time

RENEW = 30
_active = None


def active():
    return _active is not None


def booted(identity):
    if _active is not None:
        if not re.fullmatch(r"[1-9][0-9]{0,18}:[0-9]{1,19}", identity):
            raise ValueError("Invalid VM identity")
        _active.command(b"B" + identity.encode().ljust(40, b" "))


def lease():
    """Arm after prepare, before staging the first private byte."""
    if _active is not None:
        _active.command(b"L")
        _active.leased = True


def end_lease():
    if _active is not None and _active.leased:
        _active.command(b"E")
        _active.leased = False


def discarding():
    return _active is not None and _active.discard


def emergency():
    """Only signal our own registered launch. Let terminal cleanup run first."""
    owner = _active
    if owner is None or owner.closing.is_set() or owner.process.poll() is not None:
        return
    # Publish before SIGTERM can unwind the worker context on the main thread.
    owner.discard = True
    os.kill(os.getpid(), signal.SIGTERM)
    if not owner.closing.wait(5) and _active is owner and owner.process.poll() is None:
        os.kill(os.getpid(), signal.SIGKILL)


class Guard:
    def __init__(self, channel=None, process=None):
        self.channel = channel
        self.process = process
        self.closing = threading.Event()
        self.leased = self.handoff = self.discard = False

    def command(self, code):
        if self.channel is None:
            return
        self.channel.sendall(code)
        if self.channel.recv(1) != code[:1]:
            raise ValueError("Session watchdog unavailable")

    def warm(self):
        self.handoff = True

    def monitor(self):
        self.process.wait()
        if not self.closing.is_set() and _active is self:
            # A lost guardian or failed renewal invalidates this launch.
            os.kill(os.getpid(), signal.SIGTERM)


@contextlib.contextmanager
def guard(root, lock_fd, *, private):
    """Share the locked file description until cleanup or warm handoff."""
    global _active
    if lock_fd is None:
        yield Guard()
        return
    if _active is not None:
        raise ValueError("Session watchdog already registered")
    home = root.parent.parent
    lock = home / "logs/locks" / (root.name + ".lock")
    if not os.path.samestat(os.fstat(lock_fd), lock.lstat()):
        raise ValueError("Invalid session lock")
    env = {
        key: os.environ[key]
        for key in (
            "HOME",
            "TMPDIR",
            "PATH",
            "USER",
            "LOGNAME",
            "SHELL",
            "CELL_OPERATOR",
            "CELL_DEDICATED",
        )
        if key in os.environ
    }
    env.update(CELL_HOME=str(home), LIMA_HOME=str(home / "lima"))
    # Only the existing private Linux VM helper. No broker or gateway descriptors.
    linux = sys.modules.get("cell_linux")
    helper = getattr(linux, "_control", None)
    fd = helper.fileno() if helper is not None else -1
    parent, child = socket.socketpair()
    with parent, child:
        parent.settimeout(25)
        proc = subprocess.Popen(
            [
                sys.executable,
                "-IB",
                __file__,
                root.name,
                str(lock_fd),
                str(child.fileno()),
                str(fd),
                str(int(private)),
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            pass_fds=(lock_fd, child.fileno()) + ((fd,) if fd >= 0 else ()),
            env=env,
            cwd="/",
            start_new_session=True,
        )
        child.close()
        owner = Guard(parent, proc)
        monitor = threading.Thread(target=owner.monitor, daemon=True)
        try:
            if parent.recv(1) != b"R":
                raise ValueError("Session watchdog failed to start")
            _active = owner
            monitor.start()
            try:
                yield owner
            finally:
                owner.closing.set()
                _active = None
                if not owner.handoff or sys.exc_info()[0] is not None:
                    owner.command(b"C")
                else:
                    owner.command(b"W")
        finally:
            parent.close()
            if not owner.handoff:
                try:
                    proc.wait(timeout=4)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=4)


def _check_identity(cli, root, generation):
    return cli["cfg"](root)["generation"] == generation


def _expire(cli, root, private, generation, record):
    marker = cli["standby_marker"](root, private)

    def unchanged():
        # A concurrent claim unlinks the marker. It is no longer ours.
        try:
            return cli["read"](marker, 4096) == record
        except FileNotFoundError:
            return False

    deadline = time.monotonic() + 605
    expires = json.loads(record)["expires"]
    while time.time() < expires and time.monotonic() < deadline:
        if not unchanged():
            return
        time.sleep(min(2, max(0, expires - time.time())))
    # The parent can still be unwinding its FIFO and lock after the warm
    # acknowledgement. Retry acquisition only, never repeat recovery.
    until = time.monotonic() + 5
    with contextlib.ExitStack() as stack:
        while True:
            try:
                stack.enter_context(cli["lock"](root.name))
                break
            except cli["CellBusy"]:
                if time.monotonic() >= until or not marker.is_file():
                    return
                time.sleep(0.1)
        if not _check_identity(cli, root, generation) or not unchanged():
            return
        target = cli["private_vm"](root, cli["cfg"](root)) if private else root
        vm = cli["vm_name"](target.name)
        if cli["state"](vm) == "Running" and (
            cli["warm_identity"](vm) != json.loads(record)["identity"]
        ):
            return
        cli["recover_abandoned"](root, private, json.loads(record)["identity"])


def _guest_lease(cli, root, proof, arm):
    target = cli["private_vm"](root, cli["cfg"](root))
    cli["guest"](
        target.name,
        "sudo",
        "-n",
        cli["RUNNER"],
        "lease-arm" if arm else "lease-renew",
        no_start=True,
        input=proof,
        timeout=10,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def _supervise(cli, root, channel, private, identity):
    channel.sendall(b"R")
    proof = None
    used = False
    missed = 0
    while True:
        if proof and not select.select([channel], [], [], RENEW)[0]:
            try:
                _guest_lease(cli, root, proof, False)
            except (OSError, subprocess.SubprocessError):
                # One SSH interruption on wake must not end a live session.
                # Three attempts take at most 120s of the guest's 300s budget.
                missed += 1
                if missed >= 3 and not select.select([channel], [], [], 0)[0]:
                    raise
            else:
                missed = 0
            continue
        try:
            event = channel.recv(1)
        except ConnectionResetError:
            event = b""
        if event in (b"", b"C"):
            return event
        if event == b"W":
            if not identity or used:
                raise ValueError("Standby handoff requires an unused boot")
            return event
        if event == b"B" and not identity:
            value = channel.recv(40, socket.MSG_WAITALL)
            if len(value) < 40:
                return b""
            text = value.decode("ascii").strip()
            if not re.fullmatch(r"[1-9][0-9]{0,18}:[0-9]{1,19}", text):
                raise ValueError("Invalid boot identifier")
            identity.append(text)
        elif event == b"L" and private and identity and not used:
            used = True
            proof = secrets.token_hex(32).encode()
            _guest_lease(cli, root, proof, True)
        elif event == b"E" and proof:
            proof = None
        else:
            raise ValueError("Invalid watchdog request")
        try:
            channel.sendall(event)
        except (BrokenPipeError, ConnectionResetError):
            return b""


def worker(name, lock_fd, endpoint, helper, private):
    for fd in (lock_fd, endpoint, helper):
        if fd >= 0:
            os.set_inheritable(fd, False)
    cli = runpy.run_path(str(Path(__file__).with_name("cell")))
    root = cli["validate"](name)
    path = cli["HOME"] / "logs/locks" / (name + ".lock")
    if not os.path.samestat(os.fstat(lock_fd), path.lstat()):
        raise ValueError("Invalid inherited lock")
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    generation = cli["cfg"](root)["generation"]
    with socket.socket(fileno=endpoint) as channel:
        if helper >= 0:
            cli["cell_linux"]._control = socket.socket(fileno=helper)
        try:
            identity = []
            event = _supervise(cli, root, channel, private, identity)
            if event == b"":
                # Reuse the original namespace helper for Linux inventory and
                # shutdown. A broken helper must never trigger a second boot.
                if _check_identity(cli, root, generation):
                    cli["recover_abandoned"](
                        root, private, identity[0] if identity else None
                    )
                return
        finally:
            if helper >= 0:
                cli["cell_linux"]._control.close()
                cli["cell_linux"]._control = None
        if event == b"C":
            channel.sendall(b"C")
            return
        if not _check_identity(cli, root, generation):
            return
        marker = cli["standby_marker"](root, private)
        record = cli["read"](marker, 4096)
        os.close(lock_fd)
        channel.sendall(b"W")
    _expire(cli, root, private, generation, record)


if __name__ == "__main__":
    worker(sys.argv[1], *map(int, sys.argv[2:]))

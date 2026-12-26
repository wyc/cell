"""Orphan recovery with real owner death, inherited locks, and synthetic VMs."""

import asyncio
import fcntl
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import cell_stop  # noqa: E402
import cell_watchdog  # noqa: E402

# Use a private copy of the watcher next to a tiny launcher. It cannot start Lima.
STUB = """
import contextlib, fcntl, json, os, sys
from pathlib import Path
sys.modules["__main__"].RENEW = 0.08
HOME = Path(os.environ["CELL_HOME"])
RUNNER = "fake-runner"
def validate(name):
    return HOME / "cells" / name
def cfg(root):
    return json.loads((root/"config.json").read_bytes())
def private_vm(root, config):
    return root
def guest(name, *args, **kw):
    root = validate(name)
    assert kw["no_start"]
    if args[-1] == "lease-arm":
        (root/"proof").write_bytes(kw["input"])
    else:
        assert kw["input"] == (root/"proof").read_bytes()
        if (root/"miss-once").exists():
            (root/"miss-once").unlink()
            raise TimeoutError
    (root/args[-1]).touch()
def standby_marker(root, private):
    return root / "marker"
def read(path, max_size):
    return path.read_bytes()
def warm_identity(vm):
    return "11:22"
def vm_name(name):
    return name
def state(vm):
    return "Running"
class CellBusy(Exception): pass
@contextlib.contextmanager
def lock(name):
    with (HOME/"logs/locks"/(name+".lock")).open("a") as f:
        try:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise CellBusy
        yield f.fileno()
def recover_abandoned(root, private, identity):
    assert identity=="11:22"
    assert "CELL_TEST_SECRET" not in os.environ
    assert sys.stdin.buffer.read() == b""
    try:
        with lock(root.name):
            raise RuntimeError("missing cleanup lock")
    except CellBusy:
        pass
    (root / ("discarded" if private else "stopped")).touch()
"""

OWNER = """
import os, runpy, sys, time, subprocess
from pathlib import Path
home = Path(os.environ["CELL_HOME"])
sys.path.insert(0,str(home/"bin"))
import cell_watchdog, cell_stop
cli = runpy.run_path(str(home/"bin/cell"))
name, case = sys.argv[1:]
root = cli["validate"](name)
with cli["lock"](name) as fd, cell_stop.listening(root) as done:
    with cell_watchdog.guard(root, fd, private=case!="normal") as guard:
        assert cell_watchdog.active()
        cell_watchdog.booted("11:22")
        if case=="warm":
            guard.warm()
        elif case=="orderly":
            cell_watchdog.lease()
            cell_watchdog.end_lease()
        elif case=="dead":
            guard.process.kill()
            time.sleep(5)
        elif case=="turn":
            cell_watchdog.lease()
            subprocess.run([sys.executable, "-IB", "-c", "import time; time.sleep(1.5)"],
                           close_fds=False, check=True)
        elif case in ("private","normal","force"):
            if case=="force":
                done.set()
            (root/"ready").touch()
            time.sleep(10)
    if case=="warm":
        # An already expired standby can race its own launch lock.
        time.sleep(0.12)
"""


class Watchdog(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = self.home / "bin"
        folder.mkdir()
        for module in ("cell_watchdog.py", "cell_stop.py"):
            shutil.copyfile(ROOT / "bin" / module, folder / module)
        (folder / "cell").write_text(STUB)
        (self.home / "logs/locks").mkdir(parents=True)
        self.root = self.home / "cells" / "alpha"
        self.root.mkdir(parents=True)
        (self.root / "config.json").write_text(json.dumps({"generation": "1" * 32}))

    def owner(self, case, root=None):
        child = subprocess.Popen(
            [sys.executable, "-IB", "-c", OWNER, (root or self.root).name, case],
            stdin=subprocess.DEVNULL,
            env=dict(
                CELL_HOME=str(self.home), CELL_TEST_SECRET="hidden", PATH=os.defpath
            ),
            start_new_session=True,
        )
        self.addCleanup(self.finish, child)
        return child

    def finish(self, child):
        if child.poll() is None:
            child.kill()
        child.wait(timeout=3)

    def wait_for(self, name, root=None):
        path = (root or self.root) / name
        deadline = time.monotonic() + 4
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(path.exists(), path)

    def test_invalid_lease_transitions(self):
        import socket

        for events in (
            b"L",
            b"W",
            b"E",
            b"B" + b"11:22".ljust(40) + b"LEL",
            b"B" + b"11:22".ljust(40) + b"LEW",
            b"B" + b"11:22".ljust(40) + b"LW",
        ):
            with (
                self.subTest(events=events),
                patch.object(cell_watchdog, "_guest_lease") as lease,
            ):
                left, right = socket.socketpair()
                with left, right:
                    left.settimeout(1)
                    right.sendall(events)
                    right.shutdown(socket.SHUT_WR)
                    with self.assertRaisesRegex(ValueError, "watchdog|handoff"):
                        cell_watchdog._supervise({}, self.root, left, True, [])
                self.assertEqual(lease.call_count, int(events.startswith(b"B")))

    def test_claim_removes_marker_during_expiry(self):
        app = {
            "standby_marker": lambda *_: self.root / "marker",
            "read": lambda *_: (_ for _ in ()).throw(FileNotFoundError()),
        }
        cell_watchdog._expire(
            app,
            self.root,
            True,
            "1" * 32,
            json.dumps(dict(expires=time.time() + 500)).encode(),
        )

    def test_abrupt_loss_only_reclaims_the_correct_session(self):
        beta = self.root.with_name("beta")
        shutil.copytree(self.root, beta)
        a = self.owner("private")
        b = self.owner("normal", beta)
        self.wait_for("ready")
        self.wait_for("ready", beta)
        self.finish(a)
        self.wait_for("discarded")
        self.assertIsNone(b.poll())
        self.assertFalse((beta / "stopped").exists())
        self.finish(b)
        self.wait_for("stopped", beta)

    def test_replaced_generation_never_reclaimed(self):
        child = self.owner("private")
        self.wait_for("ready")
        (self.root / "config.json").write_text(json.dumps({"generation": "2" * 32}))
        self.finish(child)
        with (self.home / "logs/locks/alpha.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertFalse((self.root / "discarded").exists())

    def test_orderly_shutdown_does_not_reclaim(self):
        self.assertEqual(self.owner("orderly").wait(timeout=4), 0)
        self.assertTrue((self.root / "lease-arm").exists())
        self.assertFalse((self.root / "discarded").exists())

    def test_emergency_stop_during_finalization(self):
        proc = self.owner("force")
        self.wait_for("ready")
        self.assertTrue(cell_stop.request(self.root, force=True))
        self.assertNotEqual(proc.wait(timeout=4), 0)
        self.wait_for("discarded")

    def test_expired_warm_handoff_reclaims_exact_marker(self):
        (self.root / "marker").write_text(
            json.dumps(
                dict(expires=int(time.time()) - 1, proof="a" * 64, identity="11:22")
            )
        )
        self.assertEqual(self.owner("warm").wait(timeout=4), 0)
        self.wait_for("discarded")

    def test_slow_turn_renews_through_transient_failure_without_fd_leak(self):
        (self.root / "miss-once").touch()
        child = self.owner("turn")
        self.wait_for("lease-renew")
        self.assertIsNone(child.poll())
        self.finish(child)
        self.wait_for("discarded")

    def test_dead_watcher_interrupts_the_owner(self):
        self.assertNotEqual(self.owner("dead").wait(timeout=3), 0)

    def test_replaced_warm_marker_survives(self):
        marker = self.root / "marker"
        record = dict(expires=time.time() + 0.5, proof="a" * 64, identity="11:22")
        marker.write_text(json.dumps(record))
        self.assertEqual(self.owner("warm").wait(timeout=3), 0)
        marker.write_text(json.dumps(dict(record, proof="b" * 64)))
        time.sleep(0.6)
        self.assertFalse((self.root / "discarded").exists())

    def test_invalid_lock_refused(self):
        (self.home / "logs/locks/alpha.lock").touch()
        with (self.home / "wrong.lock").open("a") as lock:
            with self.assertRaises(ValueError):
                with cell_watchdog.guard(self.root, lock.fileno(), private=True):
                    self.fail("unverified watcher")


class GuestLease(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.runner = runpy.run_path(str(ROOT / "templates/runner.py"))[
            "main"
        ].__globals__
        self.runner["WORK"] = self.work
        self.proof = b"a" * 64

    def test_backup_deadline_tracks_supervision_across_multiple_days(self):
        lease = self.runner["workspace_lease"]
        day = 24 * 3600
        deadline = day
        now = 0
        restarts = 0

        def systemctl(command, **kwargs):
            nonlocal deadline, restarts
            if command == ["/usr/bin/systemctl", "restart", "workspace-expiry.timer"]:
                self.assertTrue(kwargs["check"])
                self.assertLess(now, deadline)
                deadline = now + day
                restarts += 1

        with (
            patch.dict(self.runner, lease_now=lambda: now),
            patch("subprocess.run", new=systemctl),
        ):
            lease("lease-arm", self.proof)
            # Advance a synthetic guest clock just inside the five-minute limit.
            for now in range(290, 2 * day + 290, 290):
                lease("lease-renew", self.proof)
            self.assertGreater(now, 2 * day)
            self.assertEqual(deadline, now + day)
            self.assertEqual(restarts, now // 290)
            now += 1
            with self.assertRaises(ValueError):
                lease("lease-renew", b"b" * 64)
            now += 299
            with self.assertRaises(ValueError):
                lease("lease-renew", self.proof)
            self.assertEqual(deadline, now - 300 + day)

    def test_failed_watcher_check_never_rearms_backup(self):
        lease = self.runner["workspace_lease"]
        with patch("subprocess.run"):
            lease("lease-arm", self.proof)
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(3, "systemctl")) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                lease("lease-renew", self.proof)
            self.assertEqual(run.call_count, 1)
            self.assertIn("is-active", run.call_args.args[0])

    def test_egress_check_rejects_unchanged_timer(self):
        with (
            patch("subprocess.run"),
            patch("subprocess.check_output", return_value=b"100\n"),
            self.assertRaisesRegex(RuntimeError, "did not rearm"),
        ):
            self.runner["check_lease_timer"]()

    def test_lease_is_bound_to_guest_and_cannot_be_revived(self):
        lease = self.runner["workspace_lease"]
        with patch("subprocess.run"), patch("time.clock_gettime", return_value=10):
            lease("lease-arm", self.proof)
            with self.assertRaises((RuntimeError, ValueError)):
                lease("lease-renew", b"b" * 64)
            with self.assertRaises(FileExistsError):
                lease("lease-arm", self.proof)
        with patch("subprocess.run"), patch("time.clock_gettime", return_value=295):
            lease("lease-renew", self.proof)
        with patch("subprocess.run"), patch("time.clock_gettime", return_value=595):
            with self.assertRaises((RuntimeError, ValueError)):
                lease("lease-renew", self.proof)

    def test_expired_lease_stops_inference_before_connect(self):
        marker = self.work / "lease"
        marker.write_text(json.dumps([self.proof.decode(), 300]))
        with (
            marker.open("rb") as lease,
            patch("time.clock_gettime", return_value=300),
            patch("asyncio.open_connection") as connect,
            self.assertRaises(ValueError),
        ):
            asyncio.run(self.runner["forward"](11223, "token", None, b"x", lease=lease))
        connect.assert_not_called()

    def test_expiry_service_requests_shutdown(self):
        marker = self.work / "lease"
        marker.write_text(json.dumps([self.proof.decode(), 300]))
        with (
            patch("time.clock_gettime", return_value=301),
            patch("subprocess.run") as run,
        ):
            self.runner["watch_lease"]()
        self.assertEqual(run.call_args.args[0], ["/usr/bin/systemctl", "poweroff"])

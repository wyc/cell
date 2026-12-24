"""Cross-process session cancellation with simulated guests and real service locks."""

import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
# Occupy the launcher with a blocking client, just like the interactive SSH
# wait. No VM, credential, provider or host process lookup is involved.
SESSION = """
import os, runpy, signal, subprocess, sys
from pathlib import Path
cli = runpy.run_path(sys.argv.pop(1))
def launch(root, a):
    try:
        (root/'running').touch()
        subprocess.run([sys.executable,'-I','-c','import time; time.sleep(40)'], check=True)
    finally:
        (root/'cleaned').touch()
cli['main'].__globals__.update(launch=launch, policy=lambda model: {})
cli["cell_linux"].isolate=lambda *args: None
signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
try:
    cli['main']()
except KeyboardInterrupt:
    sys.exit(130)
"""


class Stop(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cells/purple"
        self.root.mkdir(parents=True)
        (self.root / "config.json").write_text(
            json.dumps(
                dict(schema=3, model="fixture", name="purple", generation="a" * 32)
            )
        )
        self.env = {"CELL_HOME": str(self.home), "PATH": os.defpath}
        with patch.dict(os.environ, self.env):
            self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.lima = Mock()
        self.enterContext(
            patch.dict(
                self.cli["main"].__globals__,
                state=lambda vm: "Stopped",
                disposable_state=lambda root: "missing",
                lima=self.lima,
            )
        )
        self.enterContext(patch.object(self.cli["cell_linux"], "isolate"))

    def stop(self, verb="stop"):
        with (
            patch.object(sys, "argv", ["cell", verb, "purple"]),
            redirect_stdout(io.StringIO()) as out,
        ):
            self.cli["main"]()
        return out.getvalue()

    def test_stop_active_session(self):
        for args in (
            ["open", "purple"],
            ["run", "purple", "--incognito", "--prompt-stdin"],
        ):
            with self.subTest(args=args):
                for name in ("running", "cleaned"):
                    (self.root / name).unlink(missing_ok=True)
                child = subprocess.Popen(
                    [
                        sys.executable,
                        "-IB",
                        "-c",
                        SESSION,
                        str(ROOT / "bin/cell"),
                        *args,
                    ],
                    env=self.env,
                    stdin=subprocess.DEVNULL,
                    start_new_session=True,
                )
                try:
                    end = time.monotonic() + 5
                    while not (self.root / "running").exists():
                        self.assertIsNone(child.poll())
                        self.assertLess(time.monotonic(), end)
                        time.sleep(0.02)
                    self.assertIn(
                        "stopped",
                        self.stop("kill" if args[0] == "open" else "stop").lower(),
                    )
                    self.assertTrue((self.root / "cleaned").exists())
                    self.assertNotEqual(child.wait(timeout=4), 0)
                    self.assertFalse((self.root / ".stop").exists())
                    self.assertIn("stopped", self.stop().lower())
                    self.lima.assert_not_called()
                finally:
                    if child.poll() is None:
                        child.terminate()
                        child.wait(timeout=4)

    def test_queued_stop_across_processes(self):
        # Hold the waiter between its first FIFO write and its lock retry.
        # Use actual kernel locks, a fresh FIFO each round and pipe barriers.
        import select

        code = """
import runpy,sys,time
api=runpy.run_path(sys.argv[1])
root=api["validate"]("purple")
def pause(seconds):
    print("queued",flush=True)
    assert sys.stdin.readline()=="retry\\n"
time.sleep=pause
for _ in range(25):
    assert sys.stdin.readline()=="start\\n"
    with api["stop_lock"](root):
        pass
    print("acquired",flush=True)
"""
        with subprocess.Popen(
            [sys.executable, "-IB", "-c", code, str(ROOT / "bin/cell")],
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ) as other:

            def step(command, expect):
                other.stdin.write(command + "\n")
                other.stdin.flush()
                self.assertTrue(select.select([other.stdout], [], [], 5)[0])
                self.assertEqual(other.stdout.readline().strip(), expect)

            try:
                for _ in range(25):
                    with self.cli["operation_lock"](self.root, "run"):
                        fifo = self.root / ".stop"
                        os.mkfifo(fifo, 0o600)
                        with os.fdopen(
                            os.open(fifo, os.O_RDONLY | os.O_NONBLOCK), "rb"
                        ) as reader:
                            step("start", "queued")
                            self.assertEqual(reader.read(), b"S")
                        fifo.unlink()
                    with self.assertRaisesRegex(self.cli["CellBusy"], "stopping"):
                        with self.cli["operation_lock"](self.root, "run"):
                            self.fail("reopened before stop")
                    step("retry", "acquired")
            finally:
                if other.poll() is None:
                    other.stdin.close()
                self.assertEqual(other.wait(timeout=5), 0)

    def test_waiting_stop_wins_over_reopen(self):
        # Force the old owner to release just after acknowledging the stop.
        # Try another launch before the waiter gets to retry flock.
        old = self.cli["lock"]("purple")
        old.__enter__()
        release = Mock(side_effect=lambda: old.__exit__(None, None, None))

        def contend(delay):
            release()
            for command in ("open", "run", "exec", "shell", "warm", "new"):
                with (
                    self.subTest(command=command),
                    self.assertRaisesRegex(self.cli["CellBusy"], "stopping"),
                ):
                    with self.cli["operation_lock"](self.root, command):
                        self.fail("new owner entered during stop")

        try:
            with (
                patch.object(
                    self.cli["cell_stop"], "request", return_value=True
                ) as send,
                patch("time.sleep", side_effect=contend),
            ):
                self.assertIn("stopped", self.stop())
            send.assert_called_once()
            release.assert_called_once()
            with self.cli["operation_lock"](self.root, "open"):
                pass
        finally:
            if not release.called:
                release()

    def test_pending_stop_suppresses_background_preboot(self):
        with patch.dict(
            self.cli["main"].__globals__,
            queue_warm=Mock(),
            launch=Mock(return_value="ok"),
        ) as env:
            gate = self.cli["stop_intent"](self.root, stopping=True)
            env["launch"].side_effect = lambda *args: self.enterContext(gate)
            args = self.cli["parse"](["run", "purple", "--keep-warm"])
            self.cli["dispatch"](args)
            env["queue_warm"].assert_not_called()

    def test_busy_non_session_is_never_interrupted(self):
        with self.cli["lock"]("purple"):
            with self.assertRaises(self.cli["CellBusy"]):
                self.stop()
        self.lima.assert_not_called()

    def test_does_not_claim_success_while_running(self):
        with patch.dict(self.cli["main"].__globals__, state=lambda vm: "Running"):
            with self.assertRaisesRegex(ValueError, "stop"):
                self.stop()

    def test_stale_fifo_and_symlink(self):
        fifo = self.root / ".stop"
        os.mkfifo(fifo, 0o600)
        self.stop()
        self.assertFalse(fifo.exists())
        other = self.home / "untouched"
        other.write_bytes(b"safe")
        fifo.symlink_to(other)
        with self.assertRaises((OSError, ValueError)):
            self.stop()
        self.assertEqual(other.read_bytes(), b"safe")

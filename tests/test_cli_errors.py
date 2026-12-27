"""Terminal diagnostics with synthetic inputs only. No service account or VM."""

import errno
import io
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
guest = runpy.run_path(str(ROOT / "templates/runner.py"))
surface = cli["cell_cli"]
inspect = cli["cell_inspect"]
SECRET = "sensitive-canary"


class Diagnostics(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for directory in ("cells", "keys", "logs/locks"):
            (self.home / directory).mkdir(parents=True)

    def invoke(self, args, *, operator=False):
        entry = ["bin/cell_opencode.py", "cell", "unused"] if operator else ["bin/cell"]
        result = subprocess.run(
            [sys.executable, "-IB", *entry, "run", "demo", "--incognito", *args],
            cwd=ROOT,
            env=dict(
                PATH=os.environ["PATH"],
                CELL_HOME=str(self.home),
                CELLS_DIR=str(self.home / "cells"),
                CELL_KEY_DIR=str(self.home / "keys"),
            ),
            capture_output=True,
            stdin=subprocess.DEVNULL,
            text=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, 1 if "--shell" in args else 2)
        self.assertFalse(result.stdout)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn(str(self.home), result.stderr)
        self.assertNotIn(SECRET, result.stderr)
        return result.stderr

    def test_launchers_agree_before_setup(self):
        for args, expected in [
            (["--fresh"], "without a saved workspace"),
            (["--prompt", SECRET], "--prompt-stdin"),
            (["--network", SECRET], "cell security network NAME"),
            (["--typo=" + SECRET], "cell run --help"),
            (["--preview", SECRET], "--preview"),
        ]:
            with self.subTest(args=args):
                error = self.invoke(args)
                self.assertIn(expected, error)
                self.assertEqual(error, self.invoke(args, operator=True))

    def test_missing_cell_with_offline_site(self):
        error = self.invoke(["--network", "staging", "--shell"])
        self.assertIn("No cell named demo", error)
        self.assertIn("cell new demo", error)
        self.assertFalse((self.home / "cells/demo").exists())

    def test_phase_hints_cover_runtime(self):
        self.assertEqual(set(inspect._PHASES), set(surface._PHASE_HINTS))

    def test_diagnostics_preserve_first_failing_phase(self):
        error = subprocess.TimeoutExpired(["helper", SECRET], 12)
        with self.assertRaises(subprocess.TimeoutExpired) as result:
            with inspect.progress(self.home, "demo"):
                inspect.phase("Boot and SSH")
                try:
                    raise error
                finally:
                    inspect.phase("Cleanup")
        self.assertIs(result.exception, error)
        advice = surface.failure(error, private=True)
        self.assertIn("Boot and SSH", advice)
        self.assertIn("Timed out", advice)
        self.assertNotIn(SECRET, advice)
        self.assertFalse((self.home / "logs/locks/demo.phase").exists())
        with self.assertRaises(OSError) as caught:
            with inspect.progress(self.home, "demo"):
                inspect.phase("Cleanup")
                raise OSError(errno.ENOSPC, SECRET, SECRET)
        self.assertIn("Cleanup", surface.failure(caught.exception))
        self.assertIn("Storage full", surface.failure(caught.exception))

    def test_redaction(self):
        for exc in (
            FileNotFoundError(errno.ENOENT, SECRET, SECRET),
            PermissionError(errno.EACCES, SECRET, SECRET),
            KeyError(SECRET),
            UnicodeDecodeError("utf8", b"abc", 0, 1, SECRET),
            subprocess.CalledProcessError(1, [SECRET], output=SECRET, stderr=SECRET),
            subprocess.TimeoutExpired([SECRET], 12, stderr=SECRET),
        ):
            for private in (True, False):
                self.assertNotIn(SECRET, surface.failure(exc, private=private))
            self.assertNotIn(SECRET, guest["operation_error"](SECRET, exc))
        self.assertNotIn(SECRET, surface.failure(ValueError(SECRET), private=True))
        self.assertNotIn(
            SECRET, surface.failure(ValueError(SECRET), private=True, stage="Input")
        )
        self.assertEqual(
            surface.failure(surface.UserError("Try again."), private=True), "Try again."
        )
        self.assertEqual(surface.failure(ValueError("one\n\x1b[31m")), r"one\n\x1b[31m")

    def test_private_snapshot_and_prompt_advice(self):
        with self.assertRaises(surface.UserError) as result:
            cli["cell_replay"].payload(Mock(_index=dict), {"dependencies": True}, None)
        self.assertIn(
            "cell workspace prepare", surface.failure(result.exception, private=True)
        )
        from cell_modes import prompt

        for data, expected in [(b"", "nonempty"), (b"\xff", "UTF-8")]:
            with self.assertRaises(surface.UserError) as caught:
                prompt(io.BytesIO(data))
            self.assertIn(expected, surface.failure(caught.exception, private=True))

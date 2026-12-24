"""No VM, administrator rights or actual report needed."""

import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Rescue(unittest.TestCase):
    def setUp(self):
        self.app = runpy.run_path(str(ROOT / "scripts/rescue-report"))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.home / "out").mkdir()
        (self.home / "work").mkdir()

    def read(self):
        code = (
            self.app["GUEST"].split("if __name__")[0]
            + """
print_report(os.open("out", os.O_RDONLY), os.open("work", os.O_RDONLY), os.getuid())
"""
        )
        return subprocess.run(
            [sys.executable, "-IB", "-c", code], cwd=self.home, capture_output=True
        )

    def test_fresh_private_copy(self):
        (self.home / "out/report.md").write_text("first")
        (self.home / "work/report.md").write_text("second")
        result = self.read()
        self.assertEqual(result.returncode, 0, result.stderr)
        file = self.app["publish"](self.home, result.stdout)
        self.assertEqual(file.read_bytes(), b"first")
        self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(file.parent.stat().st_mode & 0o777, 0o700)
        (self.home / "out/report.md").unlink()
        other = self.app["publish"](self.home, self.read().stdout)
        self.assertEqual(other.read_bytes(), b"second")
        self.assertNotEqual(file.parent, other.parent)

    def test_reject_links_permissions_and_bad_frames(self):
        report = self.home / "out/report.md"
        source = self.home / "work/report.md"
        source.write_text("safe")
        report.symlink_to(source)
        self.assertNotEqual(self.read().returncode, 0)
        report.unlink()
        os.link(source, report)
        self.assertNotEqual(self.read().returncode, 0)
        report.unlink()
        report.write_text("test")
        report.chmod(0o700)
        self.assertNotEqual(self.read().returncode, 0)
        report.chmod(0o600)
        data = self.read().stdout
        for raw in (data[:-1], b"junk" + data, data + b"x"):
            with self.assertRaises(ValueError):
                self.app["publish"](self.home, raw)
        for value in (b"", b"\x1b[4m", b"#!bash", b"sk-" + b"a" * 40):
            report.write_bytes(value)
            with self.assertRaises(ValueError):
                self.app["publish"](self.home, self.read().stdout)
        self.assertFalse(list(self.home.glob("Purple-*")))

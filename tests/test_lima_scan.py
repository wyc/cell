"""Read-only marker scan regression for a named, stopped VM."""

import contextlib
import io
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

SCAN = runpy.run_path(str(Path(__file__).with_name("check-lima.py")))


class NamedScan(unittest.TestCase):
    def test_scan_only_selected_stopped_cell(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        vm = root / "lima/cell-personal"
        vm.mkdir(parents=True)
        (root / "cells/personal").mkdir(parents=True)
        (root / "logs/locks").mkdir(parents=True)
        (root / "logs/locks/personal.lock").touch()
        marker = "ses_" + "x" * 22
        for filename in SCAN["FILES"]:
            (vm / filename).write_text(marker if filename == "disk" else "empty")
        out = io.StringIO()
        with (
            patch.dict(SCAN["main"].__globals__, BASE=root),
            patch("getpass.getpass", side_effect=[marker, "example title"]),
            contextlib.redirect_stdout(out),
        ):
            SCAN["main"]("personal")
            self.assertIn("disk ID match True title match False", out.getvalue())
            self.assertNotIn(marker, out.getvalue())
            self.assertIn("Receipt directory present False", out.getvalue())
            (vm / "ha.pid").touch()
            with self.assertRaises(SystemExit):
                SCAN["main"]("personal")
            with self.assertRaises(SystemExit):
                SCAN["main"]("../personal")

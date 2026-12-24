import contextlib
import io
import os
import runpy
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class ReceiptCleanup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        with patch.dict(os.environ, CELL_HOME=str(home), CELLS_DIR=str(home / "cells")):
            self.cli = runpy.run_path(
                str(Path(__file__).resolve().parents[1] / "bin/cell")
            )
        self.root = home / "cells/acme"
        self.tree = self.root / "receipts"
        self.runs = [self.tree / (x * 32) for x in "ab"]
        for folder in self.runs:
            folder.mkdir(parents=True)
            for name in ("head.json", "receipts.jsonl"):
                (folder / name).write_text("fixture")
        (self.runs[0] / "state").mkdir()
        self.keep = self.root / "workspaces"
        self.keep.mkdir()
        (self.root / "config.json").write_text(
            '{"name":"acme","generation":"' + "a" * 32 + '","schema":3}'
        )

    def command(self, *args, status="Stopped"):
        fn = self.cli["main"]
        with (
            patch.dict(fn.__globals__, state=lambda _: status),
            patch.object(sys, "argv", ["cell", "purge-receipts", "acme", *args]),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            fn()
        return out.getvalue()

    def test_preview_and_delete(self):
        self.assertIn("2", self.command())
        self.assertTrue(all(p.exists() for p in self.runs))
        self.command("--run", self.runs[0].name)
        self.assertFalse(self.runs[0].exists())
        self.assertTrue(self.runs[1].exists())
        self.command("--all")
        self.assertFalse(self.tree.exists())
        self.assertTrue(self.keep.is_dir())
        self.assertIn("0", self.command("--all"))

    def test_interrupted_legacy_gateway(self):
        state = self.runs[0] / "state"
        (state / "ready").write_text('{"pid":123,"nonce":"' + "d" * 32 + '"}')
        (self.runs[1] / "state").mkdir()
        self.assertIn("2", self.command())
        self.assertTrue((state / "ready").exists())
        with self.assertRaises(ValueError):
            self.command("--all", status="Running")
        self.assertTrue((state / "ready").exists())
        self.command("--all")
        self.assertFalse(self.tree.exists())

    def test_unexpected_state_contents_identified_before_deletion(self):
        state = self.runs[0] / "state"
        (state / "keep.txt").write_text("unrelated")
        with self.assertRaisesRegex(ValueError, "state/keep.txt"):
            self.command("--all")
        self.assertEqual((state / "keep.txt").read_text(), "unrelated")
        self.assertTrue(all((run / "receipts.jsonl").exists() for run in self.runs))

    def test_legacy_state_rejects_links_and_unrelated_files(self):
        state = self.runs[0] / "state"
        ready = state / "ready"
        ready.symlink_to(self.root / "config.json")
        with self.assertRaises(ValueError):
            self.command("--all")
        ready.unlink()
        for raw in (
            "unrelated",
            '{"pid":1,"nonce":"wrong"}',
            '{"pid":true,"nonce":"' + "0" * 32 + '"}',
            '{"pid":1,"nonce":"' + "0" * 32 + '","other":"keep"}',
        ):
            ready.write_text(raw)
            with self.assertRaisesRegex(ValueError, "state/ready"):
                self.command("--all")
            self.assertEqual(ready.read_text(), raw)
        self.assertTrue((self.root / "config.json").is_file())
        self.assertTrue(all((run / "receipts.jsonl").exists() for run in self.runs))

    def test_refuse_running_or_busy(self):
        with self.assertRaises(ValueError):
            self.command("--all", status="Running")
        with self.cli["lock"]("acme"), self.assertRaises(BlockingIOError):
            self.command("--all")
        self.assertTrue(all(p.exists() for p in self.runs))

    def test_preflight_before_deleting(self):
        with self.assertRaises(ValueError):
            self.command("--run", "../workspaces")
        extra = self.runs[1] / "other"
        extra.write_text("keep")
        with self.assertRaises(ValueError):
            self.command("--all")
        head = self.runs[1] / "head.json"
        extra.unlink()
        head.unlink()
        head.symlink_to(self.root / "config.json")
        with self.assertRaises(ValueError):
            self.command("--all")
        self.assertTrue((self.runs[0] / "head.json").is_file())
        self.assertTrue((self.root / "config.json").is_file())

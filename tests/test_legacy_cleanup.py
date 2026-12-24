import os
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.trash = self.root / "trash"
        self.trash.mkdir()
        self.cli = runpy.run_path(str(ROOT / "scripts/cleanup-legacy-exports.py"))
        self.enterContext(
            patch.dict(self.cli["inspect_folder"].__globals__, CUTOFF=10**12)
        )
        self.folder = self.root / "cell-show.abc123"
        self.folder.mkdir(mode=0o700)
        self.db = self.folder / "export.db"
        self.db.write_bytes(b"SQLite format 3\0fixture")

    def test_reversible_move(self):
        (self.folder / "sandbox.sb").write_text("fixture")
        snapshot = self.cli["inspect_folder"](self.folder)
        self.assertIsNotNone(snapshot)
        moved, target = self.cli["move_to_trash"]({self.folder: snapshot}, self.trash)
        self.assertEqual(moved, 1)
        self.assertFalse(self.folder.exists())
        self.assertEqual(
            (target / self.folder.name / self.db.name).read_bytes(),
            b"SQLite format 3\0fixture",
        )

    def test_skip_changed_or_open(self):
        inspect = self.cli["inspect_folder"]
        snapshot = inspect(self.folder)
        with self.db.open() as handle:
            self.assertIn(
                self.folder, self.cli["busy_folders"]({self.folder: snapshot})
            )
            self.assertTrue(handle.readable())
        self.db.write_bytes(b"SQLite format 3\0changed")
        self.assertEqual(
            self.cli["move_to_trash"]({self.folder: snapshot}, self.trash)[0], 0
        )
        self.assertTrue(self.db.exists())

    def test_skip_foreign_entries(self):
        inspect = self.cli["inspect_folder"]
        with patch.dict(inspect.__globals__, CUTOFF=0):
            self.assertIsNone(inspect(self.folder))
        extra = self.folder / "notes"
        extra.touch()
        self.assertIsNone(inspect(self.folder))
        extra.unlink()
        self.db.write_bytes(b"unrelated")
        self.assertIsNone(inspect(self.folder))
        self.db.unlink()
        self.db.symlink_to(ROOT / "README.md")
        self.assertIsNone(inspect(self.folder))
        self.db.unlink()
        self.db.write_bytes(b"SQLite format 3\0fixture")
        os.link(self.db, self.root / "copy")
        self.assertIsNone(inspect(self.folder))

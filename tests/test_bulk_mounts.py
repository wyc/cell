"""Validate the Darwin fast path against real and synthetic directory entries."""

import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import cell_bulk as bulk
import cell_mounts as mounts


class Bulk(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for i in range(10):
            (self.root / f"項目 {i}").write_bytes(b"")
        self.uid = os.getuid()
        self.device = self.root.stat().st_dev
        self.file = self.root / "項目 1"

    def scan(self):
        mounts.inspect_tree(self.root, self.uid, self.device)

    def test_records_require_every_field_and_name_in_bounds(self):
        item = bytearray(
            bulk.HEADER.pack(
                64, bulk.COMMON, 0, 0, 1, 0, 32, 2, 123, bulk.VREG, 501, 0o100600, 4
            )
            + bulk.LINKS.pack(1)
            + b"x\0"
            + bytes(6)
        )
        self.assertEqual(
            list(bulk.records(item, 1)), [(b"x", 123, bulk.VREG, 501, 0o100600, 4, 1)]
        )
        for offset, value in [
            (0, 0),
            (0, 1024),
            (4, bulk.COMMON ^ bulk.ACCESS),
            (16, 0),
            (24, 4),
            (28, 0),
            (28, 100),
        ]:
            bad = item.copy()
            struct.pack_into("=I", bad, offset, value)
            with (
                self.subTest(offset=offset, value=value),
                self.assertRaises(bulk.Unsupported),
            ):
                list(bulk.records(bad, 1))
        with self.assertRaises(bulk.Unsupported):
            list(bulk.records(item, 2))

    def test_incomplete_batch_rechecks_all_files_and_never_accepts_denials(self):
        with (
            patch.object(sys, "platform", "darwin"),
            patch.object(bulk, "Reader") as reader,
        ):
            collect = reader.return_value.files
            collect.side_effect = bulk.Unsupported()
            self.file.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "shared writes"):
                self.scan()
            collect.assert_called_once()
            self.file.chmod(0o600)
            collect.side_effect = None
            good = [self.device, bulk.VREG, self.uid, 0o100600, os.R_OK, 1]
            for index, bad in enumerate(
                [self.device + 1, 5, self.uid + 1, 0o100620, 0, 2]
            ):
                row = good.copy()
                row[index] = bad
                collect.return_value = [row]
                with self.subTest(index=index), self.assertRaises(ValueError):
                    self.scan()

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin")
    def test_native_multiple_batches_links_and_special_files(self):
        folder = self.root / "folder"
        folder.mkdir()
        for i in range(1500):
            (self.root / f"item-{i:06}-more-than-one-buffer").touch()
        with patch.object(os, "access", wraps=os.access) as access:
            self.scan()
            self.assertEqual(access.call_count, 1)  # only the child directory
        extra = self.root / "extra"
        for create in (
            lambda: extra.symlink_to(self.file),
            lambda: os.link(self.file, extra),
            lambda: os.mkfifo(extra),
        ):
            create()
            with self.assertRaises(ValueError):
                self.scan()
            extra.unlink()
        self.file.chmod(0o666)
        with self.assertRaisesRegex(ValueError, "shared writes"):
            self.scan()
        if os.getuid():
            self.file.chmod(0)
            with self.assertRaisesRegex(ValueError, "read access"):
                self.scan()

    @unittest.skipUnless(sys.platform == "darwin", "requires Darwin")
    def test_partial_enumeration_is_rejected(self):
        reader = bulk.Reader()
        with patch.object(reader, "read", return_value=0):
            with os.scandir(self.root) as entries:
                names = [x.name for x in entries]
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaisesRegex(ValueError, "changed"):
                    list(reader.files(fd, names, []))
            finally:
                os.close(fd)

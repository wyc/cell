import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class Worker(unittest.TestCase):
    def test_worker(self):
        worker = ROOT / "bin/cell_ingest.py"
        self.assertTrue(worker.exists())
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "env-report.md").write_text("synthetic")
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as t:
                t.add(p, arcname="out")
            for marker in (b"synthetic", b"unrelated"):
                payload = json.dumps([marker.hex()]).encode() + b"\n" + buf.getvalue()
                r = subprocess.run(
                    [sys.executable, "-I", worker, "10", "1024"],
                    input=payload,
                    capture_output=True,
                )
                self.assertEqual(r.returncode == 0, marker == b"unrelated", r.stderr)
                if not r.returncode:
                    self.assertIn(b"synthetic", r.stdout)
                else:
                    self.assertEqual(r.returncode, 81)
                    self.assertEqual((r.stdout, r.stderr), (b"", b""))

"""Exercise the directory helper locally with synthetic source and a mock CLI."""

import io
import json
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
review = runpy.run_path(str(ROOT / "scripts/review-purple"))
private_inputs = runpy.run_path(str(ROOT / "bin/cell_modes.py"))["private_inputs"]


class DirectoryReview(unittest.TestCase):
    def test_selection(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for path, body in (
            ("src/main.py", b"example"),
            ("test/main.py", b"tests"),
            ("node_modules/lib.js", b"vendor"),
            (".env", b"token"),
            ("secret.pem", b"key"),
            ("fixture.txt", b"-----BEGIN PRIVATE KEY-----"),
            ("binary", b"\0"),
            ("package.json", b"{}"),
        ):
            f = root / path
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(body)
        (root / "link").symlink_to(root / "src/main.py")
        raw, scope = review["snapshot"](root)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            self.assertEqual(
                set(archive.getnames()), {"src/main.py", "test/main.py", "package.json"}
            )
            self.assertTrue(all(m.isfile() and m.mode == 0o644 for m in archive))
        self.assertIn(b"Excluded 1", scope)

    def test_private_run_and_output(self):
        path = "/opt/cell/cells/purple/export/private-" + "a" * 32 + ".db.enc"
        result = subprocess.CompletedProcess(
            [], 0, stdout=("model output\n" + path + "\n").encode()
        )
        with (
            patch("subprocess.run", return_value=result) as launcher,
            patch.object(Path, "is_file", return_value=True),
            patch("subprocess.check_output") as show,
        ):
            show.return_value = json.dumps(
                [dict(path="report.md", type="file", size=5)]
            )
            self.assertEqual(
                review["run"]("purple", b"data", b"scope", b"focus"), Path(path)
            )
            self.assertEqual(
                launcher.call_args.args[0],
                [
                    "cell",
                    "run",
                    "purple",
                    "--incognito",
                    "--bundle-stdin",
                    "--save-out",
                ],
            )
            files = private_inputs(io.BytesIO(launcher.call_args.kwargs["input"]))
            self.assertEqual(files["source.tar"], b"data")
            self.assertTrue(files["request.txt"].endswith(b"focus"))
            for items in ([], [dict(path="report.md", type="file", size=0)]):
                show.return_value = json.dumps(items)
                with self.assertRaisesRegex(ValueError, "Missing report"):
                    review["run"]("purple", b"data", b"scope", b"focus")

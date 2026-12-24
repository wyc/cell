import contextlib
import io
import shutil
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
STATUS = ROOT / "scripts/install-status.py"
status = runpy.run_path(str(STATUS))


class InstallStatusTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.release = self.root / "bin/cell_release.py"

    def summary(self, old="fresh", **options):
        (self.root / "cells").mkdir(exist_ok=True)
        defaults = dict(
            bin_dir=Path("/usr/local/bin"), name="acme", offline=False, linux=False
        )
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            status["report"](self.root, old, "4.19.2", **(defaults | options))
        return output.getvalue().splitlines()

    def test_mac_first_install(self):
        self.assertEqual(status["previous"](self.root), "fresh")
        self.assertEqual(
            self.summary(),
            [
                "Cell 4.19.2 installed.",
                "Get started with cell new acme",
                "Explore commands with cell --help",
            ],
        )

    def test_upgrade_uses_prior_version_without_executing_old_code(self):
        self.release.parent.mkdir()
        self.release.write_text('raise Exception("do not run")\nVERSION = "4.19.1"\n')
        cmd = [sys.executable, "-IB", str(STATUS), str(self.root)]
        old = subprocess.check_output([*cmd, "--previous"], text=True).strip()
        self.release.write_text('VERSION = "4.19.2"\n')
        (self.root / "cells").mkdir()
        (self.root / "lima/cell-base-workspace-v3").mkdir(parents=True)
        (self.root / "logs").mkdir()
        (self.root / "logs/workspace-v3.ready").write_bytes(b"3\n")
        actual = subprocess.check_output(
            [
                *cmd,
                "--installed",
                "4.19.2",
                "--from-version",
                old,
                "--bin-dir",
                "/usr/local/bin",
            ],
            text=True,
        )
        self.assertEqual(
            actual.splitlines(),
            [
                "Cell updated 4.19.1 → 4.19.2",
                "Existing cells and workspaces preserved.",
            ],
        )
        self.assertEqual(
            self.summary(status["previous"](self.root)), ["Cell 4.19.2 reinstalled."]
        )

    def test_numeric_version_order(self):
        self.assertIn("updated", self.summary("4.9.1")[0])
        self.assertIn("downgraded", self.summary("4.19.10")[0])

    def test_release_candidate_order_and_reinstall(self):
        self.release.parent.mkdir()
        self.release.write_text('VERSION = "4.32.0-rc.1"\n')
        self.assertEqual(status["previous"](self.root), "4.32.0-rc.1")
        versions = ["4.31.9", "4.32.0-rc.1", "4.32.0-rc.12", "4.32.0"]
        self.assertEqual(sorted(reversed(versions), key=status["version"]), versions)

    def test_template_upgrade_prunes_only_retired_files(self):
        src, dest = self.root / "src", self.root / "dest"
        src.mkdir()
        dest.mkdir()
        (src / "runner.py").write_text("new")
        (src / "__pycache__").mkdir()
        for name in ("egress.py", "sniproxy.conf", "runner.py", "local.py"):
            (dest / name).write_text("old")
        install = status["install_templates"]
        with self.assertRaises(ValueError):
            install(src, dest)
        self.assertEqual((dest / "runner.py").read_text(), "old")
        (dest / "local.py").unlink()
        (dest / "egress.py").unlink()
        (dest / "egress.py").symlink_to(src / "runner.py")
        with self.assertRaises(ValueError):
            install(src, dest)
        (dest / "egress.py").unlink()
        (dest / "egress.py").touch()
        for _ in range(2):
            install(src, dest)
            self.assertEqual(list(dest.iterdir()), [dest / "runner.py"])
            self.assertEqual((dest / "runner.py").read_text(), "new")

    def test_source_and_reinstalled_runtime_match_with_retired_templates(self):
        dest = self.root / "share/cells"
        install = status["install_templates"]
        install(ROOT / "templates", dest / "templates", preview=True)
        self.assertFalse(dest.exists())
        shutil.copytree(
            ROOT / "bin",
            self.root / "bin",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        for name in ("acme", "folio", "purple"):
            (dest / "images" / name).mkdir(parents=True)
            shutil.copyfile(
                ROOT / "images" / name / "cell.toml",
                dest / "images" / name / "cell.toml",
            )
        shutil.copyfile(ROOT / "egress-policy.py", dest / "egress-policy.py")
        (dest / "model").mkdir()
        for name in (
            "locked.mjs",
            "wire.mjs",
            "dcap.bundle.js",
            "near.bundle.mjs",
            "package.json",
        ):
            shutil.copyfile(ROOT / "model" / name, dest / "model" / name)
        (dest / "templates").mkdir()
        for retired in ("egress.py", "sniproxy.conf"):
            (dest / "templates" / retired).touch()

        def version(folder):
            return subprocess.check_output(
                [sys.executable, "-IB", folder / "bin/cell", "--version", "--json"]
            )

        expected = version(ROOT)
        for _ in range(2):
            install(ROOT / "templates", dest / "templates")
            self.assertEqual(expected, version(self.root))

    def test_legacy_installation_and_linked_release(self):
        self.release.parent.mkdir()
        target = self.root / "unexpected"
        target.write_text('VERSION = "4.18.1"\n')
        self.release.symlink_to(target)
        (self.root / "cells/private-name").mkdir(parents=True)
        (self.root / "cells/private-name/cell.conf").touch()
        old = status["previous"](self.root)
        self.assertEqual(old, "unknown")
        lines = self.summary(old)
        self.assertIn("cell data export NAME --deliverables-only", lines[-1])
        self.assertNotIn("private-name", str(lines))
        self.assertNotIn("cell new", str(lines))

    def test_platform_and_wrapper_hints(self):
        self.assertIn("cell image build", self.summary(linux=True)[1])
        local = self.summary(
            offline=True, name="solo", bin_dir=Path("/opt/cell-solo/bin-public")
        )
        self.assertIn("image build", local[1])
        self.assertIn("model ls --test", local[2])
        self.assertIn("/opt/cell-solo/bin-public/cell new solo --offline", local[3])
        self.assertEqual(
            self.summary(bin_dir=None),
            ["Cell 4.19.2 installed.", "CLI wrapper skipped."],
        )

    def test_base_rebuild_only_for_unsigned_unready_base(self):
        (self.root / "lima/cell-base-workspace-v3").mkdir(parents=True)
        self.assertIn("cell image build --refresh", self.summary("4.18.0")[-1])
        (self.root / "base.pub").touch()
        lines = self.summary("4.18.0")
        self.assertIn("cell image build --verify", lines[-1])
        self.assertNotIn("--refresh", str(lines))

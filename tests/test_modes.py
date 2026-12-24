import io
import json
import os
import runpy
import sys
import subprocess
import unittest
import tempfile
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
from cell_modes import resolve, validate_label, private_inputs, LaunchPolicy, bundle


ROOT = Path(__file__).resolve().parents[1]


class Modes(unittest.TestCase):
    def setUp(self):
        self.parse = runpy.run_path(str(ROOT / "bin/cell"))["parse"]

    def test_single_scope_per_run(self):
        for flag in ("--input", "--output", "--workspace", "--model", "--chat"):
            with (
                self.subTest(flag=flag),
                self.assertRaisesRegex(ValueError, "only once"),
            ):
                self.parse(["run", "acme", flag, "first", flag + "=second"])
        with self.assertRaisesRegex(ValueError, "cell export"):
            self.parse(["run", "acme", "--output", "folder", "--release", "one.md"])

    def test_normal(self):
        self.assertEqual(resolve(), LaunchPolicy("resume", "default", None, True))
        self.assertEqual(
            self.parse(["acme", "contracts", "--fresh"]).policy.mode, "fresh"
        )
        self.assertEqual(
            self.parse(["acme", "contracts", "--chat", "a" * 32]).policy.chat, "a" * 32
        )
        self.assertEqual(
            self.parse(
                ["run", "acme", "--workspace", "contracts", "task"]
            ).policy.workspace,
            "contracts",
        )
        for label in (
            "run",
            "../test",
            "x/y",
            "open",
            "--incognito",
            "",
            "test-egress",
        ):
            with self.assertRaises(ValueError):
                validate_label(label)

    def test_opt_in_receipts(self):
        for flag in ("--incognito", "--ephemeral"):
            for extra in ([], ["--save-out"]):
                args = ["acme", flag, *extra]
                self.assertFalse(self.parse(args).policy.receipts)
                self.assertTrue(self.parse([*args, "--receipts"]).policy.receipts)
        with self.assertRaises(ValueError):
            self.parse(["acme", "--receipts"])

    def test_run_chooses_mode_from_task(self):
        for extra in (
            [],
            ["--incognito"],
            ["--workspace", "contracts", "--fresh"],
            ["--interactive"],
            ["--input", "."],
            ["--incognito", "--bundle-stdin", "--interactive"],
        ):
            with self.subTest(extra=extra):
                parsed = self.parse(["run", "acme", *extra])
                self.assertEqual(parsed.cmd, "open")
                self.assertFalse(parsed.check_credential)
        for extra in (
            ["write a summary"],
            ["--prompt", "write a summary"],
            ["--prompt-stdin"],
            ["--incognito", "--prompt-stdin"],
            ["--input", ".", "--review"],
            ["--incognito", "--bundle-stdin"],
        ):
            self.assertEqual(self.parse(["run", "acme", *extra]).cmd, "run")
        self.assertEqual(
            self.parse(["run", "acme", "--prompt", "summarize"]).task, ["summarize"]
        )
        self.assertEqual(
            self.parse(["run", "acme", "--workspace", "contracts"]).policy,
            self.parse(["acme", "contracts"]).policy,
        )
        for extra in (
            ["--interactive", "task"],
            ["--review"],
            ["--prompt", ""],
            ["--input", ".", "--review", "task"],
            ["--prompt-stdin", "task"],
            ["--prompt", "secret", "--incognito"],
            ["--prompt-stdin", "--interactive"],
            ["--bundle-stdin", "--prompt-stdin", "--incognito"],
        ):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.parse(["run", "acme", *extra])

    def test_private(self):
        for option in ("--ephemeral", "--incognito"):
            self.assertEqual(
                self.parse(["acme", option]).policy,
                LaunchPolicy("incognito", None, None, False),
            )
        self.assertTrue(
            self.parse(["acme", "--incognito", "--save-out"]).policy.save_out
        )
        for args in [
            ["acme", "contracts", "--incognito"],
            ["acme", "--save-out"],
            ["acme", "--fresh", "--chat", "a" * 32],
            ["acme", "run", "--incognito", "sensitive"],
            ["acme", "--fresh", "--incognito"],
            ["run", "acme", "--incognito", "private task"],
        ]:
            with self.assertRaises(ValueError, msg=args):
                self.parse(args)

    def test_incognito_consumed_before_opencode(self):
        cli = runpy.run_path(str(ROOT / "bin/cell"))
        guest = runpy.run_path(str(ROOT / "templates/runner.py"))
        client = cli["run_client"]

        def dispatch(name, sudo, runner, mode, *args, **kw):
            self.assertEqual(kw.get("interactive", False), not expected)
            self.assertEqual(
                (name, sudo, runner, mode), ("acme", "sudo", cli["RUNNER"], "work")
            )
            cmd = guest["command"](1001, 1001, mode, list(args), "/run/workspace/out")
            opencode = cmd[cmd.index("/opt/runtime/bin/opencode") :]
            self.assertEqual(
                opencode, ["/opt/runtime/bin/opencode", "--standalone", *expected]
            )

        for argv, expected in [
            (["acme", "--incognito"], []),
            (["run", "acme"], []),
            (["run", "acme", "--incognito"], []),
            (["run", "acme", "--prompt-stdin"], guest["PRIVATE_TASK"]),
            (["run", "acme", "--prompt", "summarize"], ["run", "summarize"]),
            (["open", "acme", "--incognito", "--save-out"], []),
            (["acme", "run", "--incognito", "--prompt-stdin"], guest["PRIVATE_TASK"]),
        ]:
            args = cli["parse"](argv)
            with patch.dict(client.__globals__, guest=dispatch):
                client(Path("acme"), args, args.policy.mode == "incognito")

    def test_private_legacy_guest_stops_before_opencode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "cells" / "acme"
            root.mkdir(parents=True)
            (root / "cell.conf").write_text("legacy-content-must-stay-private")
            result = subprocess.run(
                [sys.executable, "-I", ROOT / "bin/cell", "acme", "--incognito"],
                env=dict(os.environ, CELL_HOME=tmp, CELLS_DIR=str(root.parent)),
                capture_output=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"requires a new v3 cell", result.stderr)
            self.assertNotIn(b"legacy-content", result.stderr)
            self.assertNotIn(b"OpenCode", result.stderr)
            self.assertFalse(result.stdout)

    def test_version(self):
        version = subprocess.check_output(
            [sys.executable, "-I", ROOT / "bin/cell", "--version"]
        )
        self.assertRegex(version, rb"^cell 4\.[0-9]+\.[0-9]+(-rc\.[1-9][0-9]{0,2})?\n$")
        report = json.loads(
            subprocess.check_output(
                [sys.executable, "-I", ROOT / "bin/cell", "--version", "--json"]
            )
        )
        self.assertEqual(version, f"cell {report['version']}\n".encode())
        self.assertEqual(report["cell_schema"], 3)
        for field in (
            "runtime_sha256",
            "guest_bootstrap_sha256",
            "workbench_bootstrap_sha256",
        ):
            self.assertRegex(report[field], "^[a-f0-9]{64}$")
        self.assertNotEqual(
            report["guest_bootstrap_sha256"], report["workbench_bootstrap_sha256"]
        )
        self.assertEqual(
            report, runpy.run_path(str(ROOT / "bin/cell"))["version_info"]()
        )

    def test_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a"
            path.write_bytes(b"abc")
            out = io.BytesIO()
            bundle([path], io.BytesIO(b"work"), out)
            message = out.getvalue()
            symlink = Path(tmp) / "link"
            symlink.symlink_to(path)
            with self.assertRaises((ValueError, OSError)):
                bundle([symlink], io.BytesIO(b"work"), io.BytesIO())
            with self.assertRaises(ValueError):
                bundle([path, path], io.BytesIO(b"work"), io.BytesIO())
        self.assertEqual(
            private_inputs(io.BytesIO(message)), {"request.txt": b"work", "a": b"abc"}
        )
        for raw in (
            message[:-1],
            message.replace(b"work", b"play"),
            message.replace(b"abc", b"bad"),
            message + b"extra",
            message.replace(b'"a"', b'"../f"'),
            message.replace(b'"a"', b'"request.txt"'),
            message.replace(b'"a"', b'"AGENTS.md"'),
        ):
            with self.assertRaises(ValueError):
                private_inputs(io.BytesIO(raw))

    def test_wrapper(self):
        with tempfile.TemporaryDirectory() as temp:
            wrapper = Path(temp) / "cell-incognito"
            wrapper.write_bytes((ROOT / "bin/cell-incognito").read_bytes())
            launcher = Path(temp) / "cell"
            launcher.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
            launcher.chmod(0o700)
            legacy = subprocess.run(
                ["/bin/bash", wrapper, "pilot"], capture_output=True
            )
            self.assertNotEqual(legacy.returncode, 0)
            self.assertNotIn(b"--incognito", legacy.stdout)
            launcher.write_text(
                launcher.read_text().replace(
                    "#!/bin/bash",
                    '#!/bin/bash\nif [[ $1 == --version ]]; then echo "cell 3"; exit; fi',
                )
            )
            original = launcher.read_text()
            for version, accepted in (
                ("cell 3", True),
                ("cell 3.1.0", True),
                ("cell 4.0.0", True),
                ("cell 4", False),
                ("cell 3.1", False),
                ("cell 3.1.0 extra", False),
                ("cell 30.1.0", False),
            ):
                launcher.write_text(original.replace("cell 3", version))
                result = subprocess.run(
                    ["/bin/bash", wrapper, "pilot"], capture_output=True
                )
                self.assertEqual(result.returncode == 0, accepted)
            launcher.write_text(original.replace("cell 3", "cell 3.1.0"))
            for options, cmd in (
                ([], "open"),
                (["--prompt-stdin", "--save-out"], "run"),
                (["--bundle-stdin"], "run"),
            ):
                result = subprocess.run(
                    ["/bin/bash", wrapper, "pilot", *options],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertEqual(
                    result.stdout.splitlines(), [cmd, "pilot", "--incognito", *options]
                )
            denied = subprocess.run(
                ["/bin/bash", wrapper, "pilot", "secret"], capture_output=True
            )
            self.assertNotEqual(denied.returncode, 0)
            self.assertNotIn(b"secret", denied.stdout + denied.stderr)


class LauncherErrors(unittest.TestCase):
    def test_invalid_cell_rejected_before_handoff(self):
        for name, expected in (
            ("acme.", b"trailing period"),
            ("broken/name", b"invalid or reserved"),
            ("run", b"invalid or reserved"),
        ):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-IB",
                    ROOT / "bin/cell_opencode.py",
                    "cell",
                    "/missing",
                    "run",
                    name,
                ],
                capture_output=True,
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn(expected, proc.stderr)
            self.assertNotIn(b"credential", proc.stderr)

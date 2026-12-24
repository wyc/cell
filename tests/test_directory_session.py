"""Native directory flow, with synthetic inputs and no live model."""

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import cell_directory as directory
from cell_store import SHA

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))


class DirectorySession(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.root / "project"
        self.dest = self.root / "reports"
        self.source.mkdir()
        self.launcher = str(self.root / "bin/launch")
        self.options = [
            "purple",
            "--incognito",
            "--input",
            str(self.source),
        ]

    def test_directory_usage_errors_reach_operator_before_credentials(self):
        options = self.options[2:]
        for argv, expected, unexpected in (
            (["run", "purple", *options, "--output", "old"], ("cell export",), ()),
            (["run", "purple"], ("interactive", "--prompt-stdin"), ()),
            (
                ["run", "purple", *options],
                ("interactive", "--review"),
                ("Directory files",),
            ),
            (
                ["run", *self.options],
                ("--prompt-stdin", "interactive"),
                ("--bundle-stdin",),
            ),
            (
                ["run", *self.options, "private-task"],
                ("--prompt-stdin",),
                ("private-task",),
            ),
        ):
            with self.subTest(argv=argv):
                result = subprocess.run(
                    [
                        sys.executable,
                        "-IB",
                        ROOT / "bin/cell_opencode.py",
                        "cell",
                        self.launcher,
                        *argv,
                    ],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(result.stdout)
                for value in expected:
                    self.assertIn(value, result.stderr)
                for value in (*unexpected, "credential", str(self.root), "Traceback"):
                    self.assertNotIn(value, result.stderr)
                self.assertFalse(self.dest.exists())

    def test_local_only_is_preserved_on_directory_reentry(self):
        (self.source / "input.txt").write_text("synthetic")
        service, _ = self.normal_frame(["run", *self.options, "--local-only"])
        self.assertTrue(service.local_only)
        for option in (["--allow-remote"], ["--allow-unattested"], ["--model", "kimi"]):
            with self.assertRaises(ValueError):
                cli["parse"](["run", "purple", "--incognito", "--local-only", *option])

    def test_directory_does_not_grant_or_drop_hosted_permission(self):
        (self.source / "input.txt").write_text("synthetic")
        for options in ([], ["--allow-unattested"]):
            service, _ = self.normal_frame(["run", *self.options, *options])
            self.assertEqual(service.allow_unattested, bool(options))

    def test_modes(self):
        for options in (
            self.options,
            ["run", *self.options],
            ["run", *self.options, "--prompt-stdin"],
        ):
            args = cli["parse"](options)
            self.assertEqual(args.policy.mode, "incognito")
            self.assertFalse(args.policy.save_out)
            self.assertTrue(cli["parse"]([*options, "--save-out"]).policy.save_out)
            self.assertFalse(args.policy.receipts)
        for options in (
            ["purple", "--incognito", "--release", "report.md"],
            [*self.options, "--release", "REPORT.md"],
            ["purple", "--input", ".", "--receipts"],
            ["purple", "--output", "."],
            ["run", *self.options, "task"],
            [*self.options, "--bundle-stdin"],
            [*self.options, "--model", "near/one/two", "--save-out"],
            [*self.options, "--key-input", "tty"],
            ["purple", "--directory-stdin", "--input", "."],
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                cli["parse"](options)

    def normal_frame(self, argv, task=b""):
        args = cli["parse"](argv)
        with (
            patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(task))),
            patch(
                "subprocess.run", return_value=subprocess.CompletedProcess([], 1)
            ) as invoked,
        ):
            directory.directory_session("cell", self.launcher, args)
        cmd = invoked.call_args.args[0][5:]
        self.assertEqual("--incognito" in cmd, args.policy.mode == "incognito")
        self.assertNotIn(str(self.root), repr(cmd))
        self.assertNotIn("custom task", repr(cmd))
        service = cli["parse"](cmd)
        self.assertEqual(service.policy, args.policy)
        return service, invoked.call_args.kwargs["input"]

    def test_standard_directory_prompt_and_workspace(self):
        (self.source / "src.txt").write_text("content")
        for command, extra in (
            ("open", []),
            ("run", ["--prompt-stdin"]),
            ("run", ["custom task"]),
        ):
            args, raw = self.normal_frame(
                [
                    command,
                    "purple",
                    *self.options[2:],
                    "--workspace",
                    "example",
                    "--fresh",
                    *extra,
                ],
                b"custom task",
            )
            self.assertEqual(args.policy.workspace, "example")
            self.assertEqual(args.policy.mode, "fresh")
            self.assertNotIn("report.md", str(args))
            self.assertNotIn(str(self.dest).encode(), raw)
            header = json.loads(raw.split(b"\n", 1)[0])
            if command == "open":
                self.assertNotIn("reports", header)
            data = cli["private_inputs"](io.BytesIO(raw), snapshot=True)
            self.assertEqual("request.txt" in data, command == "run")
            if command == "run":
                self.assertIn(b"custom task", data["request.txt"])

    def test_run_input_without_task_opens_prompt(self):
        (self.source / "src.txt").write_text("content")
        for extra in ([], ["--incognito"], ["--keep-warm"]):
            args = cli["parse"](["run", "purple", *self.options[2:], *extra])
            self.assertEqual(args.cmd, "open")
            with patch(
                "subprocess.run", return_value=subprocess.CompletedProcess([], 1)
            ) as invoke:
                directory.directory_session("cell", self.launcher, args)
            service = cli["parse"](invoke.call_args.args[0][5:])
            self.assertEqual(service.cmd, "open")
            self.assertEqual(service.policy, args.policy)
            self.assertEqual(service.keep_warm, args.keep_warm)
            reports = []
            inputs = cli["private_inputs"](
                io.BytesIO(invoke.call_args.kwargs["input"]),
                reports=reports,
                snapshot=True,
            )
            self.assertEqual(reports, [])
            self.assertEqual(set(inputs), {"snapshot.bin"})

    def test_no_release_requested(self):
        (self.source / "src.txt").write_text("content")
        args, raw = self.normal_frame(["run", "purple", "--input", str(self.source)])
        self.assertFalse(hasattr(args, "outbox_pipe"))
        self.assertNotIn(b"/home/agent/out", raw)
        self.assertNotIn("reports", json.loads(raw.split(b"\n", 1)[0]))

    def test_standard_review_saves_outbox_without_publication(self):
        (self.source / "src.txt").write_text("content")
        args, raw = self.normal_frame(["run", "purple", *self.options[2:], "--review"])
        self.assertEqual(args.policy.mode, "resume")
        data = cli["private_inputs"](io.BytesIO(raw), snapshot=True)
        self.assertIn(b"architecture", data["request.txt"])
        self.assertIn(b"/home/agent/out/report.md", data["request.txt"])
        root = self.root / "cells/purple"
        root.mkdir(parents=True)
        (self.root / "purple.provider.json").write_text('[{"value":{"key":"fixture"}}]')
        workspace = Mock(id="b" * 32, path=root / "workspace")
        workspace.trust.return_value = "attested"
        workspace.pending.return_value = None
        workspace.launch_data.return_value = ({}, {"existing.txt": b"prior"}, [])
        cfg = dict(
            schema=3, model="demo", generation="1" * 32, expires=10**10, port=4000
        )
        guest = Mock()

        @contextlib.contextmanager
        def session(*args, **kw):
            yield "a" * 64, "ca"

        gateway = Mock(side_effect=session)

        def collect(target, limits, markers, parent=None, *, live=None):
            if live == "work":
                return [
                    (
                        "existing.txt",
                        "file",
                        0o600,
                        4,
                        0,
                        "text/plain",
                        SHA(b"edit"),
                        None,
                        b"edit",
                    )
                ]
            self.assertIsNone(parent)
            self.assertEqual(live, "out")
            return [
                (
                    "report.md",
                    "file",
                    0o600,
                    2,
                    0,
                    "text/plain",
                    SHA(b"ok"),
                    None,
                    b"ok",
                )
            ]

        with (
            patch.dict(
                cli["launch"].__globals__,
                KEYS=self.root,
                cfg=lambda _: cfg,
                policy=lambda _: dict(profile="locked-v2"),
                execution_vm=lambda *args: contextlib.nullcontext(root),
                lock=lambda _: contextlib.nullcontext(),
                workspace_for=lambda *_: workspace,
                rotation=lambda: [],
                guest=guest,
                gateway=gateway,
                verified_history=lambda *_: b"",
                ingest=collect,
            ),
            patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(raw))),
            contextlib.redirect_stderr(io.StringIO()) as log,
        ):
            self.assertIsNone(cli["launch"](root, args))
        for phase in (
            "Staging",
            "Starting client",
            "Files saved",
            "Encrypted outbox saved",
        ):
            self.assertIn(phase, log.getvalue())
        self.assertNotIn("existing.txt", log.getvalue())
        self.assertFalse(gateway.call_args.kwargs["private"])
        self.assertFalse(gateway.call_args.kwargs["require_response"])
        workspace.launch_data.assert_called_once_with(
            snapshot=True, chat=True, on_capacity=ANY
        )
        workspace.inputs.assert_not_called()
        self.assertEqual(
            workspace.checkpoint.call_args.args[0], {"existing.txt": b"edit"}
        )
        self.assertEqual(
            workspace.checkpoint.call_args.args[-1],
            workspace.save_outbox.call_args.args[0],
        )
        self.assertEqual(
            [call.args[3] for call in guest.call_args_list],
            ["prepare", "snapshot", "receive", "restore", "work", "cleanup"],
        )
        self.assertEqual(guest.call_args_list[-2].args[-1], cli["PRIVATE_REQUEST"])
        workspace.save_outbox.assert_called_once()
        self.assertFalse((root / "export").exists())

    def test_both_modes_reach_guest_without_paths_or_archives(self):
        (self.source / "src").mkdir()
        code = self.source / "src/index.ts"
        code.write_bytes(b"original")
        (self.source / "package.json").write_text("{}")
        (self.source / "link").symlink_to(self.root)
        (self.source / "other").symlink_to(code)
        (self.source / "token.txt").write_bytes(b"github_pat_" + b"x" * 40)
        (self.source / ".env").write_bytes(b"-----BEGIN PRIVATE KEY-----")
        (self.source / "node_modules").mkdir()
        (self.source / "node_modules/data.bin").write_bytes(b"\xff\0")
        (self.source / "hard").write_bytes(b"omit")
        os.link(self.source / "hard", self.root / "outside")
        for batch in (True, False):
            options = (
                ["run", *self.options, "--prompt-stdin"] if batch else self.options
            )
            args = cli["parse"](options)
            task = b"my private task"
            with (
                patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(task))),
                patch(
                    "subprocess.run", return_value=subprocess.CompletedProcess([], 1)
                ) as invoked,
            ):
                self.assertEqual(
                    directory.directory_session("cell", self.launcher, args), 1
                )
                invoked.assert_called_once()
            self.assertFalse(self.dest.exists())
            cmd = invoked.call_args.args[0][5:]
            self.assertNotIn(str(self.root), repr(cmd))
            self.assertNotIn(task.decode(), repr(cmd))
            service = cli["parse"](cmd)
            self.assertTrue(service.bundle_stdin)
            with patch(
                "sys.stdin",
                SimpleNamespace(buffer=io.BytesIO(invoked.call_args.kwargs["input"])),
            ):
                inputs = cli["private_request"](service)
            work = self.root / str(batch)
            guest = runpy.run_path(str(ROOT / "templates/runner.py"))["stage"]
            (work / "input").mkdir(parents=True)
            (work / "input.limits").write_text("[0,0]")
            (work / "access").write_text(
                json.dumps(
                    dict(
                        port=4433,
                        token="a" * 64,
                        ca="ca",
                        mode="incognito",
                        session=None,
                        chat=False,
                    )
                )
            )

            def send(name, sudo, runner, action, input, **kwargs):
                guest(None, action, io.BytesIO(input))

            with (
                patch.dict(guest.__globals__, WORK=work),
                patch.dict(cli["transfer"].__globals__, guest=send),
            ):
                cli["transfer"](
                    self.source,
                    "snapshot",
                    {"snapshot.bin": inputs.pop("snapshot.bin")},
                    [],
                )
                cli["transfer"](self.source, "receive", inputs, [])
            files = {
                f.relative_to(work / "input").as_posix()
                for f in (work / "input").rglob("*")
                if f.is_file()
            }
            self.assertEqual(
                files,
                {
                    "src/index.ts",
                    "package.json",
                    ".env",
                    "token.txt",
                    "node_modules/data.bin",
                }
                | ({"request.txt"} if batch else set()),
            )
            self.assertEqual(
                (work / "input/node_modules/data.bin").read_bytes(), b"\xff\0"
            )
            staged = work / "input/src/index.ts"
            self.assertEqual(staged.stat().st_mode & 0o777, 0o444)
            self.assertEqual(staged.read_bytes(), b"original")
            self.assertFalse((work / "snapshot/snapshot.bin").exists())
            if batch:
                prompt = (work / "input/request.txt").read_bytes()
                self.assertIn(task, prompt)
                self.assertNotIn(b"/home/agent/out/report.md", prompt)

    def test_directory_is_independent_of_git(self):
        subprocess.run(["git", "init", "-q"], cwd=self.source, check=True)
        (self.source / "tracked").write_text("old")
        subprocess.run(["git", "add", "tracked"], cwd=self.source, check=True)
        (self.source / "tracked").write_text("edited")
        (self.source / "extra").write_text("private")
        (self.source / ".git/config").write_text("invalid local config")
        (self.source / ".gitignore").write_text("extra")
        (self.source / "credential-status").mkdir()
        (self.source / "credential-status/status.js").write_text("fixture")
        with patch(
            "subprocess.run", side_effect=AssertionError("unexpected Git command")
        ):
            tree = directory.snapshot(self.source, False)
        for item in (
            b"trackededited",
            b"extraprivate",
            b".git/configinvalid local config",
            b".gitignoreextra",
            b"credential-status/status.jsfixture",
        ):
            self.assertIn(item, tree)

    def test_snapshot_limits_are_separate_and_keep_canaries(self):
        layout = cli["private_inputs"].__globals__["layout"]
        large = [["snapshot.bin", 330 * 1024**2]]
        layout(20, large, snapshot=True)
        with self.assertRaises(ValueError):
            layout(20, large)
        with self.assertRaises(ValueError):
            layout(20, [["snapshot.bin", 512 * 1024**2]], snapshot=True)
        with patch.dict(cli["transfer"].__globals__, guest=self.fail):
            with self.assertRaisesRegex(ValueError, "canary"):
                cli["transfer"](
                    self.source,
                    "snapshot",
                    {"snapshot.bin": b"sentinel"},
                    [b"sentinel"],
                )
            with self.assertRaisesRegex(ValueError, "credential"):
                cli["transfer"](
                    self.source, "receive", {"x": b"-----BEGIN PRIVATE KEY-----"}, []
                )

    def test_path_conflicts_and_unsafe_output(self):
        for path in (
            "../x",
            "/x",
            "x/../../f",
            "x/./config",
            "request.TXT",
            "x//p",
            "foo\\bar",
            "x:y",
            "-option",
        ):
            with self.subTest(path=path), self.assertRaises(ValueError):
                directory.PATHS["snapshot_path"](path, {})
        for path in ("src/a", "src", "Src/b", "src/a/b"):
            entries = {}
            directory.PATHS["snapshot_path"]("src/a", entries)
            with self.assertRaises(ValueError):
                directory.PATHS["snapshot_path"](path, entries)

    def test_run_cannot_publish_to_host(self):
        for flag in ("-o", "--output", "--release"):
            with (
                self.subTest(flag=flag),
                self.assertRaisesRegex(ValueError, "cell export"),
            ):
                cli["parse"](["run", *self.options, flag, "name"])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            cli["parse"](["run", *self.options, "--outbox-pipe"])

    def test_private_save_out_batch_terminal_is_quiet(self):
        args = cli["parse"](
            [
                "run",
                "purple",
                "--incognito",
                "--bundle-stdin",
                "--save-out",
            ]
        )
        with patch.dict(
            cli["run_client"].__globals__,
            guest=lambda *args, **kw: self.assertEqual(
                kw, dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            ),
        ):
            cli["run_client"](self.source, args, True)

    def test_result_pipe_ignores_terminal_output(self):
        code = """
import runpy,sys,subprocess
main = runpy.run_path(sys.argv[1])["main"]
sys.argv = ["cell","export","purple","operator"]
def fake(args):
    subprocess.run([sys.executable,"-c","print('guest')"],check=True)
    print("fake package")
    return b"a" * 32
main.__globals__["dispatch"] = fake
main()
"""
        result = subprocess.run(
            [sys.executable, "-IB", "-c", code, ROOT / "bin/cell"],
            check=True,
            capture_output=True,
        )
        self.assertEqual(result.stdout, b"a" * 32)
        self.assertIn(b"guest", result.stderr)
        self.assertIn(b"fake package", result.stderr)

"""Exercise the operator CLI without a real VM, provider or sudo."""

import contextlib
import io
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
operator = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
parse = cli["parse"]
surface = cli["cell_cli"]


class PublicCLI(unittest.TestCase):
    def help_for(self, *parts):
        with (
            patch.dict(os.environ, COLUMNS="80"),
            contextlib.redirect_stdout(io.StringIO()) as out,
            self.assertRaises(SystemExit) as caught,
        ):
            parse([*parts, "--help"])
        self.assertEqual(caught.exception.code, 0)
        return out.getvalue()

    def test_grouped_help_and_public_usage(self):
        root = self.help_for()
        guide = (ROOT / "docs/CLI.md").read_text()
        self.assertIn(root.strip(), guide)
        # Python 3.12 repeats the metavar on both aliases for an option.
        run_help = self.help_for("run").strip()
        for flag, metavar in (("-t", "TEMPLATE"), ("-m", "[NAME=]DIR[:ro]")):
            run_help = run_help.replace(f"{flag} {metavar}, --", f"{flag}, --")
        self.assertIn(run_help, guide)
        normalized = " ".join(guide.split())

        def check_synopsis(*parts):
            help_text = self.help_for(*parts)
            self.assertTrue(help_text.startswith(f"usage: cell {' '.join(parts)} "))
            synopsis = help_text.split("\n\n", 1)[0].removeprefix("usage: ")
            self.assertIn(" ".join(synopsis.split()), normalized)

        for command in surface.DAILY:
            with self.subTest(command=command):
                check_synopsis(command.split()[0])
        self.assertEqual(len(surface.DAILY), 7)
        self.assertEqual(len(surface.GROUPS), 10)
        self.assertNotIn("purge-receipts", root)
        self.assertNotIn("rekey", root)
        self.assertLessEqual(max(map(len, root.splitlines())), 80)
        self.assertNotIn("--ephemeral", self.help_for("run"))
        self.assertNotIn("receive", self.help_for("image", "ls"))
        for group, actions in surface.GROUPS.items():
            self.assertIn(group, root)
            overview = self.help_for(group)
            for action in actions:
                with self.subTest(group=group, action=action):
                    self.assertIn(action, overview)
                    check_synopsis(group, action)
        with self.assertRaisesRegex(ValueError, "Unknown image action"):
            parse(["image", "receive"])
        with self.assertRaisesRegex(ValueError, "Unknown workspace action"):
            parse(["workspace", "destroy", "pilot", "books"])

    def test_project_is_one_name(self):
        for cmd in (
            "run",
            "export",
            "output ls",
            "output preview",
            "output save",
            "data export",
            "data import",
        ):
            help_text = self.help_for(*cmd.split())
            self.assertNotIn("--workspace", help_text)
        for command in (
            "run reading -t folio",
            "run reading",
            "run reading --shell",
            "run reading --exec true",
            "run reading --fresh",
        ):
            request = parse(command.split())
            self.assertEqual(
                (request.name, request.policy.workspace), ("reading", "default")
            )
        for name, label in (("reading", "default"), ("folio", "reading")):
            target = surface.run_target(name, label)
            self.assertEqual(
                target, "reading" if label == "default" else "folio -w reading"
            )
            run = parse(["run", *target.split()])
            export = parse(["export", *target.split(), "--list"])
            protect = parse(
                [
                    "workspace",
                    "protect",
                    *surface.maintenance_target(name, label).split(),
                ]
            )
            self.assertEqual((run.name, run.policy.workspace), (name, label))
            self.assertEqual(
                (export.name, export.workspace or "default"), (name, label)
            )
            self.assertEqual((protect.name, protect.workspace), (name, label))
        self.assertIsNone(parse(["run", "reading", "--incognito"]).policy.workspace)

    def test_template_run_modes(self):
        for task, mode in [
            ([], "open"),
            (["summarize"], "run"),
            (["--prompt-stdin"], "run"),
        ]:
            a = parse(["run", "reading", "-t", "folio", *task])
            self.assertEqual((a.name, a.template, a.cmd), ("reading", "folio", mode))
        for extra in (
            ["--allow-unattested"],
            ["--model", "kimi", "--incognito"],
            ["-t", "purple"],
        ):
            with (
                self.subTest(extra),
                contextlib.redirect_stderr(io.StringIO()),
                self.assertRaises((ValueError, SystemExit)),
            ):
                parse(["run", "reading", "-t", "folio", *extra])
        with self.assertRaisesRegex(ValueError, "Invalid template request"):
            parse(["new", "reading", "--ensure-template", "folio", "--cpus", "5"])

    def test_template_uses_service_before_route_lookup_without_reading_prompt(self):
        argv = [
            "operator",
            "cell",
            "/fixture/launch",
            "run",
            "reading",
            "-t",
            "folio",
            "--local-only",
        ]
        with (
            patch.object(sys, "argv", argv),
            patch.object(surface, "piped_prompt", return_value=True),
            patch(
                "subprocess.run",
                side_effect=[
                    Mock(returncode=0),
                    Mock(returncode=0, stdout=b'{"model":"local/qwen"}'),
                ],
            ) as service,
            patch("cell_key_operator.prepare", return_value=None),
            patch("cell_key_operator.dispatch", side_effect=SystemExit(0)) as dispatch,
            self.assertRaises(SystemExit) as done,
        ):
            operator["main"]()
        self.assertEqual(done.exception.code, 0)
        setup, route = service.call_args_list
        self.assertEqual(
            setup.args[0][-5:],
            ["new", "reading", "--ensure-template", "folio", "--offline"],
        )
        self.assertEqual(
            setup.kwargs, dict(stdin=operator["subprocess"].DEVNULL, stdout=sys.stderr)
        )
        self.assertEqual(route.args[0][-3:], ["trust", "reading", "--json"])
        self.assertIn("--prompt-stdin", dispatch.call_args.args[1])

    def test_template_never_creates_a_cell_in_incognito(self):
        with (
            patch.object(
                sys,
                "argv",
                [
                    "operator",
                    "cell",
                    "/fixture/launch",
                    "run",
                    "reading",
                    "-t",
                    "folio",
                    "--incognito",
                    "--prompt-stdin",
                ],
            ),
            patch("subprocess.run", return_value=Mock(returncode=1)) as service,
            self.assertRaises(SystemExit),
        ):
            operator["main"]()
        service.assert_called_once()
        self.assertEqual(service.call_args.args[0][-3:], ["trust", "reading", "--json"])

    def test_default_list_and_explicit_dashboard(self):
        self.assertEqual(parse([]), parse(["ls"]))
        self.assertIn("cell -i", self.help_for())
        for terminal in (False, True):
            with (
                self.subTest(terminal=terminal),
                patch("os.isatty", return_value=terminal),
                patch.object(sys, "argv", ["operator", "cell", "/fixture/launch"]),
                patch("cell_dashboard.choose") as choose,
                patch("cell_key_operator.dispatch") as dispatch,
            ):
                operator["main"]()
                choose.assert_not_called()
                self.assertEqual(parse(dispatch.call_args.args[1]).cmd, "ls")
        for flag in ("-i", "--interactive"):
            self.assertEqual(
                parse([flag]), parse(["system", "status", "--interactive"])
            )
            self.assertTrue(parse(["run", "folio", flag]).interactive)
            with self.assertRaisesRegex(ValueError, "alone"):
                parse([flag, "folio"])
            with (
                patch.object(
                    sys, "argv", ["operator", "cell", "/fixture/launch", flag]
                ),
                patch("cell_dashboard.choose", return_value=None) as choose,
            ):
                operator["main"]()
                choose.assert_called_once()
        with (
            patch("os.isatty", return_value=False),
            patch.object(sys, "argv", ["operator", "cell", "/fixture/launch", "-i"]),
            self.assertRaisesRegex(SystemExit, "needs a terminal"),
        ):
            operator["main"]()

    def test_routes_keep_existing_handlers(self):
        for public, legacy in (
            ("model auth pilot --opencode", "credential pilot --opencode"),
            ("model trust pilot --live --json", "trust pilot --live --json"),
            ("test inference pilot --model kimi", "test-inference pilot --model kimi"),
            ("security keys status pilot --json", "keys status pilot --json"),
            ("security receipts pilot --all", "purge-receipts pilot --all"),
            ("system warm pilot --incognito", "warm pilot --incognito"),
            ("workspace backup pilot -w books", "backup pilot --workspace books"),
            ("workspace ls pilot", "workspaces pilot"),
            ("data import pilot file -w books", "import pilot file --workspace books"),
            ("data show a.db --review", "show a.db --review"),
            ("data bundle a.txt", "bundle a.txt"),
            ("image load .folio-build", "images load .folio-build"),
            ("image ls --json", "images --json"),
            ("image verify purple", "images verify purple"),
            ("config set pilot --memory 12GiB", "resize pilot --memory 12GiB"),
            ("config export pilot", "config pilot"),
            ("system upgrade pilot --image folio", "upgrade pilot --image folio"),
        ):
            with self.subTest(command=public):
                self.assertEqual(parse(public.split()), parse(legacy.split()))

    def test_workspace_actions_share_one_positional_selector(self):
        for action in (
            "backup",
            "recovery",
            "checkpoint",
            "chats",
            "protect",
            "unprotect",
        ):
            base = ["workspace", action, "folio"]
            self.assertEqual(parse(base).workspace, "default")
            self.assertEqual(parse([*base, "reading"]).workspace, "reading")
        for action in ("backup", "recovery", "checkpoint"):
            base = ["workspace", action, "folio"]
            self.assertEqual(parse([*base, "reading"]), parse([*base, "-w", "reading"]))
            with self.assertRaises(ValueError):
                parse([*base, "reading", "-w", "books"])
        for bad in ("0", "-1", "01", "1000000000"):
            with self.assertRaises(ValueError):
                parse(["run", "folio", "--chat", bad])

    def test_run_selectors(self):
        a = parse(
            [
                "run",
                "folio",
                "-w",
                "books",
                "--input",
                "input",
                "summarize",
            ]
        )
        self.assertEqual(
            (a.cmd, a.policy.workspace, a.input, a.task),
            ("run", "books", Path("input"), ["summarize"]),
        )
        self.assertEqual(parse(["run", "model"]).cmd, "open")
        self.assertEqual(
            parse(["new", "pilot", "--model", "local"]).model, cli["cell_local"].MODEL
        )
        self.assertTrue(parse(["run", "pilot", "--model", "local"]).local_only)
        for opts in (
            ["-w", "books", "--incognito"],
            ["-w", "books", "--workspace", "two"],
            ["--model", "kimi"],
            ["--incognito", "text"],
        ):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                parse(["run", "pilot", *opts])

    def test_delete_and_stop_do_not_change_legacy_rm(self):
        self.assertEqual(parse(["stop", "pilot"]).cmd, "stop")
        self.assertEqual(parse(["stop", "pilot", "--force"]).cmd, "kill")
        self.assertEqual(parse(["rm", "pilot"]).cmd, "rm")
        self.assertEqual(parse(["delete", "pilot", "--archive"]).cmd, "rm")
        self.assertEqual(parse(["delete", "pilot", "--dry-run"]).cmd, "erase")
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            parse(["delete", "pilot", "--archive", "--confirm", "1" * 32])
        with self.assertRaises(ValueError):
            parse(["workspace", "delete", "pilot", "default"])
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            parse(["delete", "pilot", "--force"])

    def test_scope_and_dedicated_installation(self):
        self.assertEqual(parse(["system", "gc", "pilot"]).name, "pilot")
        with patch.dict(os.environ, CELL_DEDICATED="pilot"):
            for command in (
                "system gc other --apply",
                "export other --list",
                "export other ./results",
                "model set other kimi",
                "workspace delete other books",
                "data import other file",
            ):
                with self.assertRaisesRegex(ValueError, "dedicated"):
                    parse(command.split())

    def test_pipe_is_decided_before_service_handoff(self):
        with tempfile.TemporaryFile() as stream:
            for argv, expected in (
                (["run", "pilot"], True),
                (["run", "pilot", "--incognito"], True),
                (["run", "pilot", "-i"], False),
                (["run", "pilot", "--incognito", "--bundle-stdin", "-i"], False),
                (["run", "pilot", "--directory-stdin"], False),
                (["run", "pilot", "task"], False),
            ):
                args = parse(argv)
                with patch("os.fstat", return_value=os.fstat(stream.fileno())):
                    self.assertEqual(surface.piped_prompt(argv, args), expected)
        read_fd, write_fd = os.pipe()
        with os.fdopen(read_fd, "rb") as reader, os.fdopen(write_fd, "wb") as writer:
            writer.write(b"private prompt")
            writer.close()
            argv = [
                "operator",
                "cell",
                "/fixture/launch",
                "run",
                "pilot",
                "--incognito",
                "--input",
                ".",
            ]
            directory = Mock(return_value=0)
            with (
                patch.object(sys, "argv", argv),
                patch("os.fstat", return_value=os.fstat(reader.fileno())),
                patch("cell_directory.directory_session", directory),
                self.assertRaises(SystemExit) as caught,
            ):
                operator["main"]()
            self.assertEqual(caught.exception.code, 0)
            args = directory.call_args.args[-1]
            self.assertTrue(args.prompt_stdin)
            self.assertEqual(args.cmd, "run")
            self.assertEqual(reader.read(), b"private prompt")
            self.assertFalse(args.task)

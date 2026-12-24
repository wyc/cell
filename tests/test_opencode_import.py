"""Operator-side credential handoff with synthetic OpenCode output only."""

import contextlib
import io
import hashlib
import json
import sys
import tempfile
import runpy
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
FAKE = b'[{"integration":"nearai","value":{"key":"fixture-key"},"metadata":"omit"}]'


class Handoff(unittest.TestCase):
    def setUp(self):
        self.binding = (
            Path(self.enterContext(tempfile.TemporaryDirectory())) / "opencode.json"
        )
        self.app = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.sudo = ["/mock/sudo", "launcher"]

    def tearDown(self):
        self.assertNotIn("fixture-key", self.err.getvalue() + self.out.getvalue())

    def offer(self, answer, raw=FAKE, *, code=0, ready=False, recording=False):
        calls = []

        def run(argv, **kw):
            calls.append((argv, kw))
            if argv[0] == "/mock/opencode":
                self.assertEqual(argv[1:], ["auth", "export", "nearai"])
                self.assertEqual(kw["stdin"], subprocess.DEVNULL)
                self.assertEqual(kw["stderr"], subprocess.DEVNULL)
                self.assertEqual(kw["stdout"], subprocess.PIPE)
                return subprocess.CompletedProcess(argv, code, stdout=raw)
            if "-l" in argv:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=b"log_input" if recording else b"ok"
                )
            if "--check-credential" in argv:
                return subprocess.CompletedProcess(argv, 0 if ready else 78)
            self.assertIn("credential", argv)
            return subprocess.CompletedProcess(argv, 0)

        with (
            patch("sys.stdin", io.StringIO(answer + "\n")),
            patch("resource.setrlimit"),
            patch("subprocess.run", run),
        ):
            self.key = self.app["offer"](
                self.sudo, "acme", "/mock/opencode", self.binding
            )
        return calls

    def test_explicit_link_only_for_missing_key(self):
        calls = self.offer("y")
        self.assertEqual(len(calls), 4)
        argv, kw = calls[-1]
        self.assertEqual(
            argv, self.sudo + ["credential", "acme", "--opencode", "--if-missing"]
        )
        self.assertNotIn("fixture-key", str([a for a, _ in calls]))
        digest = hashlib.sha256(b"fixture-key").hexdigest()
        self.assertEqual(kw["input"], digest.encode() + b"\n")
        self.assertEqual(self.key, b"fixture-key")
        self.assertEqual(
            json.loads(self.binding.read_bytes()),
            dict(executable="/mock/opencode", fingerprint=digest),
        )
        self.assertIn("Billing is shared", self.err.getvalue())
        self.assertIn("acme", self.err.getvalue())

    def test_no_export_without_opt_in(self):
        for answer in ("", "n", "yes please"):
            self.assertEqual(len(self.offer(answer)), 1)
        self.assertEqual(len(self.offer("y", ready=True)), 1)
        with self.assertRaises(SystemExit):
            self.offer("q")

    def test_rejects_other_providers_and_failed_or_ambiguous_exports(self):
        for raw in (
            b"[]",
            b"broken",
            b"[{},{}]",
            FAKE.replace(b"nearai", b"other"),
            b'[{"value":{"refresh":"fixture-key"}}]',
        ):
            with self.assertRaisesRegex(SystemExit, "single NEAR"):
                self.offer("yes", raw)
        with self.assertRaisesRegex(SystemExit, "single NEAR"):
            self.offer("y", code=1)
        self.assertFalse(self.binding.exists())

    def test_recording_prevents_export(self):
        with self.assertRaises(SystemExit):
            self.offer("y", recording=True)

    def test_view_refuses_recording_or_unknown_policy_before_workspace_access(self):
        argv = [
            "operator",
            "cell",
            "/mock/launch",
            "workspace",
            "chats",
            "folio",
            "reading",
            "--view",
        ]
        for code, policy in [
            (0, b"Defaults log_ttyout"),
            (0, b"LOG_OUTPUT:"),
            (1, b""),
        ]:
            with (
                patch.object(sys, "argv", argv.copy()),
                patch("os.isatty", return_value=True),
                patch("os.fstat", return_value=Mock(st_rdev=1)),
                patch(
                    "subprocess.run", return_value=Mock(returncode=code, stdout=policy)
                ) as run,
                self.assertRaisesRegex(SystemExit, "recording"),
            ):
                self.app["main"]()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ["/usr/bin/sudo", "-n", "-l"])

    def test_view_refuses_redirected_streams_before_sudo(self):
        argv = [
            "operator",
            "cell",
            "/mock/launch",
            "workspace",
            "chats",
            "folio",
            "reading",
            "--view",
        ]
        for redirected in (0, 1, 2):
            with (
                patch.object(sys, "argv", argv.copy()),
                patch("os.isatty", side_effect=lambda fd: fd != redirected),
                patch("subprocess.run") as run,
                self.assertRaisesRegex(SystemExit, "without redirection"),
            ):
                self.app["main"]()
            run.assert_not_called()

    def test_host_opencode_default_is_selected_only_for_inheriting_cells(self):
        main = self.app["main"]
        handoff = Mock(return_value=0)
        digest = hashlib.sha256(b"fixture-key").hexdigest()
        launcher = "/mock/launch"

        def service(argv, **kw):
            self.assertNotIn("fixture-key", str(argv))
            if "trust" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    stdout=b'{"model":"example/near","credential_scope":"default"}',
                )
            self.assertEqual(argv[-4:], ["model", "auth", "near", "--opencode"])
            self.assertEqual(kw["input"], digest.encode() + b"\n")
            return subprocess.CompletedProcess(argv, 0)

        def invoke(*argv):
            with patch.object(sys, "argv", ["operator", "cell", launcher, *argv]):
                main()

        with (
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(sys.stderr, "isatty", return_value=True),
            patch("shutil.which", return_value="/mock/opencode"),
            patch("subprocess.run", service),
            patch("pathlib.Path.home", return_value=self.binding.parent),
            patch.dict(
                main.__globals__,
                check_recording=Mock(),
                export_near=Mock(return_value=FAKE),
                handoff=handoff,
            ),
        ):
            invoke("model", "auth", "near", "--opencode")
            for argv in (["run", "demo", "-i"], ["run", "folio", "-i", "--incognito"]):
                with self.assertRaises(SystemExit) as result:
                    invoke(*argv)
                self.assertEqual(result.exception.code, 0)
                self.assertEqual(handoff.call_args.args[1:], (argv, b"fixture-key"))
            override = self.app["binding_path"](launcher, "demo", "opencode")
            self.assertFalse(override.exists())
            override.write_text("{}")
            with self.assertRaisesRegex(SystemExit, "disagree"):
                invoke("run", "demo", "-i")
            main.__globals__["export_near"].return_value = FAKE.replace(
                b"fixture-key", b"changed"
            )
            with self.assertRaisesRegex(SystemExit, "changed"):
                invoke("run", "folio", "-i")
            self.assertEqual(handoff.call_count, 2)

    def test_link_continues_first_run_then_reuses_on_incognito(self):
        handoff = Mock(return_value=0)
        saved = []

        def service(argv, **kw):
            self.assertNotIn("fixture-key", str(argv))
            if "trust" in argv:
                return subprocess.CompletedProcess(
                    argv, 0, stdout=b'{"model":"example/near"}'
                )
            if "--check-credential" in argv:
                return subprocess.CompletedProcess(argv, 78)
            self.assertEqual(
                argv[-4:], ["credential", "folio", "--opencode", "--if-missing"]
            )
            saved.append(kw["input"])
            return subprocess.CompletedProcess(argv, 0)

        main = self.app["main"]
        stdin = io.StringIO("y\n")
        stdin.isatty = lambda: True
        with (
            patch.object(sys, "stdin", stdin),
            patch.object(sys.stderr, "isatty", return_value=True),
            patch("shutil.which", return_value="/mock/opencode"),
            patch("subprocess.run", service),
            patch("pathlib.Path.home", return_value=self.binding.parent),
            patch.dict(
                main.__globals__,
                check_recording=Mock(),
                export_near=Mock(return_value=FAKE),
                handoff=handoff,
            ),
        ):
            for options in (["-w", "reading"], ["--incognito"], []):
                argv = ["run", "folio", "-i", *options]
                with (
                    patch.object(
                        sys, "argv", ["operator", "cell", "/mock/launch", *argv]
                    ),
                    self.assertRaises(SystemExit) as result,
                ):
                    main()
                self.assertEqual(result.exception.code, 0)
                self.assertEqual(handoff.call_args.args[1:], (argv, b"fixture-key"))
                self.assertTrue(handoff.call_args.kwargs["tty"])
        self.assertEqual(handoff.call_count, 3)
        self.assertEqual(
            saved, [hashlib.sha256(b"fixture-key").hexdigest().encode() + b"\n"]
        )
        self.assertEqual(self.err.getvalue().count("Type y to link"), 1)

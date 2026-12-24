"""Synthetic, operator and service credential handoff. No real vault or VM."""

import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
KEY = "synthetic-near-key"
LOCAL = json.dumps([{"value": {"key": KEY}}]).encode()
REF = "op://" + "v" * 26 + "/" + "i" * 26 + "/credential"
ACCOUNT = "a" * 26


class OnePassword(unittest.TestCase):
    def setUp(self):
        d = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, CELL_HOME=str(d), HOME=str(d)))
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.operator = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        self.root = d / "cells/acme"
        self.root.mkdir(parents=True)
        (self.root / "config.json").write_text(
            json.dumps(dict(name="acme", generation="a" * 32, schema=3))
        )
        (d / "keys").mkdir()
        self.saved = d / "keys/acme.provider.json"
        self.cli["credential"]("acme", LOCAL)
        self.enterContext(patch("resource.setrlimit"))

    def migrate(self, key):
        with (
            patch.object(sys, "argv", ["cell", "credential", "acme", "--onepassword"]),
            patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(key.encode() + b"\n"))
            ),
        ):
            self.cli["main"]()

    def test_host_vault_default_is_a_reference_and_fingerprint(self):
        key = b"host-vault-fixture"
        launcher = "/mock/launch"
        default_auth = self.operator["default_auth"]
        args = self.cli["parse"](
            "model auth near --onepassword --vault Personal".split()
        )

        def op(command, *args):
            if command == "read":
                self.assertEqual(args, (REF, "--account", ACCOUNT, "--no-newline"))
                return key
            entries = {
                "account": [dict(account_uuid=ACCOUNT, url="https://example.test")],
                "vault": [dict(id="v" * 26, name="Personal")],
                "item": [
                    dict(id="x" * 26, title="Other", category="LOGIN"),
                    dict(id="i" * 26, title="NEAR", category="API_CREDENTIAL"),
                ],
            }
            return json.dumps(entries[command]).encode()

        def service(argv, *, input):
            self.assertEqual(argv[:-1], [launcher, "model", "auth", "near"])
            self.assertIn(argv[-1], ("--onepassword", "--rebind"))
            with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(input))):
                self.cli["dispatch"](self.cli["parse"](argv[1:]))
            return subprocess.CompletedProcess(argv, 0)

        with (
            patch.object(sys.stderr, "isatty", return_value=True),
            patch("cell_key_operator.ask", return_value="1"),
            patch("subprocess.run", service),
            patch.dict(default_auth.__globals__, check_recording=lambda: None, op=op),
        ):
            default_auth([launcher], launcher, args)
            binding = self.operator["binding_path"](launcher, "_near")
            self.assertEqual(
                json.loads(binding.read_bytes()), dict(account=ACCOUNT, reference=REF)
            )
            self.assertEqual(self.operator["from_binding"](binding), key)
            self.assertEqual(self.cli["near_key_path"]("acme"), self.saved)
            host = self.cli["near_key_path"]("other")
            self.assertEqual(
                json.loads(host.read_bytes()), {"onepassword": self.cli["SHA"](key)}
            )
            with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(key + b"\n"))):
                self.assertEqual(
                    self.cli["session_credential"](host, "pipe"), key.decode()
                )
            key = b"rotated-host-vault-fixture"
            with self.assertRaisesRegex(ValueError, "does not match"):
                default_auth([launcher], launcher, args)
            rebind = self.cli["parse"]("model auth near --rebind".split())
            default_auth([launcher], launcher, rebind)
            self.assertEqual(
                json.loads(host.read_bytes()), {"onepassword": self.cli["SHA"](key)}
            )

    def test_opencode_shared_key_opt_in(self):
        dest = self.saved.with_name("purple.provider.json")
        digest = self.cli["SHA"](KEY.encode())

        def bind(name):
            with patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(digest.encode() + b"\n"))
            ):
                self.cli["bind_opencode"](name)

        bind("purple")
        self.assertEqual(json.loads(dest.read_bytes()), {"opencode": digest})
        with self.assertRaisesRegex(ValueError, "already"):
            bind("acme")
        with self.assertRaisesRegex(ValueError, "assigned"):
            self.cli["credential"]("another", LOCAL)
        for raw in (b"rotated", KEY.encode()):
            with patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(raw + b"\nrequest"))
            ):
                if raw == b"rotated":
                    with self.assertRaisesRegex(ValueError, "OpenCode"):
                        self.cli["session_credential"](dest, "pipe")
                else:
                    self.assertEqual(self.cli["session_credential"](dest, "pipe"), KEY)
                    self.assertEqual(sys.stdin.buffer.read(), b"request")
        with self.assertRaisesRegex(ValueError, "OpenCode"):
            self.cli["session_credential"](dest, None)

    def test_matching_migration_only(self):
        before = self.saved.read_bytes()
        with self.assertRaisesRegex(ValueError, "match"):
            self.migrate("wrong")
        self.assertEqual(self.saved.read_bytes(), before)
        self.migrate(KEY)
        self.assertNotIn(KEY.encode(), self.saved.read_bytes())
        self.assertIn("onepassword", json.loads(self.saved.read_bytes()))
        self.migrate(KEY)
        with self.assertRaisesRegex(ValueError, "already assigned"):
            self.cli["credential"]("second", LOCAL)
        with self.assertRaisesRegex(ValueError, "1Password"):
            self.cli["credential"]("acme", LOCAL)

    def test_key_frame_preserves_private_stdin(self):
        self.migrate(KEY)
        for value in ("wrong", KEY):
            with patch.object(
                sys,
                "stdin",
                io.TextIOWrapper(io.BytesIO((value + "\nprivate prompt").encode())),
            ):
                if value != KEY:
                    with self.assertRaisesRegex(ValueError, "match"):
                        self.cli["session_credential"](self.saved, "pipe")
                else:
                    self.assertEqual(
                        self.cli["session_credential"](self.saved, "pipe"), KEY
                    )
                    self.assertEqual(sys.stdin.buffer.read(), b"private prompt")
        with self.assertRaisesRegex(ValueError, "1Password"):
            self.cli["session_credential"](self.saved, None)

    def test_operator_reads_only_pinned_concealed_field(self):
        with patch(
            "subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, stdout=KEY.encode()),
        ) as call:
            self.assertEqual(self.operator["vault_key"](ACCOUNT, REF), KEY.encode())
            argv = call.call_args.args[0]
            self.assertIn(REF, argv)
            self.assertIn(ACCOUNT, argv)
            self.assertNotIn(KEY, str(argv))
            self.assertEqual(call.call_args.kwargs["stdout"], subprocess.PIPE)
            self.assertEqual(call.call_args.kwargs["stderr"], subprocess.DEVNULL)
            call.reset_mock()
            for ref in (
                "op://Dev/untrusted/password",
                REF + "?reveal",
                "bad",
                REF.replace("credential", "username"),
            ):
                with self.assertRaises(SystemExit):
                    self.operator["vault_key"](ACCOUNT, ref)
            call.assert_not_called()

    def test_no_fallback_on_vault_failure(self):
        for code, out in [(1, b"oops"), (0, b""), (0, b"broken\nkey")]:
            with (
                patch(
                    "subprocess.run",
                    return_value=subprocess.CompletedProcess([], code, stdout=out),
                ),
                self.assertRaises(SystemExit),
            ):
                self.operator["vault_key"](ACCOUNT, REF)

    def test_migration_checks_cell_before_any_vault_write(self):
        calls = []

        def fake_op(*args, payload=None):
            calls.append((args, payload))
            if args[0] == "account":
                return json.dumps(
                    [dict(account_uuid=ACCOUNT, url="my.1password.com")]
                ).encode()
            if args[0] == "vault":
                return json.dumps([dict(name="Dev", id="v" * 26)]).encode()
            if args[:2] == ("item", "list"):
                return b"[]"
            if args[:2] == ("item", "create"):
                return json.dumps({"id": "i" * 26}).encode()
            if args[0] == "read":
                return KEY.encode()
            self.fail("unknown command")

        fn = self.operator["prepare_vault"]
        service = ["sudo-stub"]
        with (
            patch.dict(fn.__globals__, op=fake_op, export_near=lambda _: LOCAL),
            patch("subprocess.run") as run,
        ):
            run.return_value.returncode = 1
            with self.assertRaises(SystemExit):
                fn("acme", ACCOUNT, "Dev", "fake", service)
            self.assertFalse(any(args[:2] == ("item", "create") for args, _ in calls))
            self.assertNotIn(KEY, str(run.call_args.args))
            run.return_value.returncode = 0
            binding, raw = fn("acme", ACCOUNT, "Dev", "fake", service)
            self.assertEqual(raw, KEY.encode())
            self.assertEqual(binding, dict(account=ACCOUNT, reference=REF))
            for args, payload in calls:
                self.assertNotIn(KEY, str(args))
                if args[:2] == ("item", "create"):
                    field = json.loads(payload)["fields"][0]
                    self.assertEqual(field["type"], "CONCEALED")
                    self.assertEqual(field["value"], KEY)
                else:
                    self.assertIsNone(payload)
            target = self.operator["binding_path"]("/test/launch", "acme")
            self.operator["save_binding"](target, binding)
            self.assertNotIn(KEY.encode(), target.read_bytes())
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.operator["from_binding"](target), KEY.encode())

    def test_dry_check_never_replaces_key(self):
        before = self.saved.read_bytes()
        with (
            patch.object(sys, "argv", ["cell", "credential", "acme", "--check-match"]),
            patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(KEY.encode() + b"\n"))
            ),
        ):
            self.cli["main"]()
        self.assertEqual(self.saved.read_bytes(), before)

    def test_real_pipe_preserves_batch_payload_and_no_secret_in_argv(self):
        program = """
import sys
assert 'synthetic-near-key' not in str(sys.argv)
assert '--key-input=pipe' in sys.argv
assert sys.stdin.buffer.readline() == b'synthetic-near-key\\n'
assert sys.stdin.buffer.read() == b'private' * 20000
"""
        data = io.TextIOWrapper(io.BytesIO(b"private" * 20000))
        with patch.object(sys, "stdin", data):
            status = self.operator["handoff"](
                [sys.executable, "-c", program],
                ["acme", "--incognito"],
                KEY.encode(),
                tty=False,
            )
            self.assertEqual(status, 0)

    def test_terminal_input_rejects_pipes(self):
        with patch("os.isatty", return_value=False):
            with self.assertRaisesRegex(self.cli["StartupError"], "terminal"):
                self.cli["terminal_input"]()

    def test_tty_restored_after_handoff(self):
        import pty
        import select
        import time

        self.migrate(KEY)
        program = """
import os,runpy,subprocess,sys,termios
from pathlib import Path
cli=runpy.run_path(sys.argv[1])
termios.tcsetwinsize(2,(46,188))
key=cli["session_credential"](Path(sys.argv[2]),"tty")
assert key=="synthetic-near-key"
assert os.isatty(0)
# Lima's existing SSH master has no controlling terminal of its own.
check = "import os,termios; assert os.get_terminal_size(0)==(188,46); termios.tcgetattr(0)"
def detached(*args, stdin=None):
    if args:
        flags = termios.tcgetattr(stdin)[3]
        assert not flags & (termios.ECHO | termios.ICANON)
    subprocess.run([sys.executable,"-IB","-c",check],stdin=stdin,start_new_session=True,check=True,timeout=4)
detached()
# A separate bundle pipe has replaced stdin for an interactive snapshot.
client=cli["run_client"]
client.__globals__["lima"]=detached
args=cli["parse"](["open","acme","--directory-stdin"])
saved=os.dup(0)
before=termios.tcgetattr(0)
client(Path("acme"),cli["parse"](["run","acme"]),False)
assert termios.tcgetattr(0)==before
with open(os.devnull,"rb") as pipe:
    os.dup2(pipe.fileno(),0)
    client(Path("acme"),args,False)
os.dup2(saved,0)
os.close(saved)
check += "; print('tty-ready',flush=True); assert os.read(0,128)==b'interactive-test'+bytes([10])"
detached()
"""
        pid, fd = pty.fork()
        if pid == 0:
            try:
                code = self.operator["handoff"](
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        program,
                        str(ROOT / "bin/cell"),
                        str(self.saved),
                    ],
                    ["acme"],
                    KEY.encode(),
                    tty=True,
                )
                os._exit(code)
            except BaseException:
                os._exit(1)
        try:
            data = b""
            while b"tty-ready" not in data:
                self.assertTrue(select.select([fd], [], [], 5)[0])
                chunk = os.read(fd, 4096)
                self.assertTrue(chunk, data)
                data += chunk
            self.assertEqual(data.count(b"\x1b[?1003l"), 2)
            self.assertNotIn(KEY.encode(), data)
            os.write(fd, b"interactive-test\n")
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    self.assertEqual(status, 0)
                    return
                if select.select([fd], [], [], 0.05)[0]:
                    # Drain the PTY echo before the child can finish closing it.
                    self.assertNotIn(KEY.encode(), os.read(fd, 4096))
            self.fail("TTY input timed out")
        finally:
            os.close(fd)

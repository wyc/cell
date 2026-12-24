"""Offline control-plane, namespace and quota checks."""

import asyncio
import ctypes
import errno
import io
import json
import runpy
import signal
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Hardening(unittest.TestCase):
    def setUp(self):
        self.runner = runpy.run_path(str(ROOT / "templates/runner.py"))
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))

    def test_repair_only_after_persistent_controller_exit(self):
        repair = self.runner["repair_worker"]
        path = Path(self.enterContext(tempfile.TemporaryDirectory()))
        run_direct = Mock()
        with patch.dict(repair.__globals__, WORK=path, run_direct=run_direct):
            (path / "complete").write_text("out")
            with self.assertRaises(ValueError):
                repair("agent")
            (path / "autosave").touch()
            with self.assertRaises(ValueError):
                repair("agent")
            (path / "complete").write_text("work")
            (path / "access").touch()
            with self.assertRaises(ValueError):
                repair("agent")
            (path / "access").unlink()
            repair("agent")
            run_direct.assert_called_once_with("agent", "shell", True)
            self.assertFalse((path / "complete").exists())

    def test_tools_separate(self):
        cmd = self.runner["command"]
        tools = cmd(1000, 1001, "tools", [], "/data/out")
        control = cmd(65534, 65534, "work", [], "/data/out")
        self.assertIn("--unshare-net", tools)
        self.assertIn("--as-pid-1", tools)
        self.assertNotIn("/usr/bin/tini", tools)
        self.assertIn("/usr/bin/tini", control)
        for role in ("shell", "exec", "preview"):
            self.assertIn("/usr/bin/tini", cmd(1000, 1001, role, [], "/data/out"))
        self.assertIn("/home/agent/work", tools)
        self.assertIn("/home/agent/out", tools)
        for item in (
            "--proc",
            "/opt/runtime",
            "/run/link",
            "/run/worker.py",
            "/run/adapter.py",
            "OPENCODE_CONFIG_CONTENT",
            "/home/agent/AGENTS.md",
        ):
            self.assertNotIn(item, tools)
        self.assertNotIn("--bind", control)
        self.assertNotIn("/data/out", control)
        self.assertIn("/run/link", control)
        cfg = json.loads(control[control.index("OPENCODE_CONFIG_CONTENT") + 1])
        self.assertEqual(
            [r["action"] for r in cfg["permissions"] if r["effect"] == "allow"],
            ["workspace_shell"],
        )
        self.assertEqual(
            cfg["permissions"][0], dict(action="*", resource="*", effect="deny")
        )
        self.assertFalse(cfg["mcp"]["servers"]["workspace"]["codemode"])

    def policy_rules(self, mode):
        policy = Mock()
        with (
            patch.object(socket, "AF_VSOCK", 40, create=True),
            patch.object(socket, "AF_ALG", 38, create=True),
            patch.dict(
                sys.modules, seccomp=Mock(SyscallFilter=Mock(return_value=policy))
            ),
            patch("os.memfd_create", return_value=1, create=True),
            patch("os.fdopen"),
            patch("os.lseek"),
        ):
            self.runner["restrictions"](mode)
        return {c.args[1] for c in policy.add_rule.call_args_list}

    def test_namespace_denials(self):
        denied = self.policy_rules("tools")
        self.assertTrue(
            {
                "clone3",
                "clone",
                "setns",
                "unshare",
                "mount",
                "fsopen",
                "move_mount",
                "mknodat",
                "ptrace",
            }
            <= denied
        )

    def test_role_filters(self):
        for role in ("work", "verify", "tools", "shell", "exec", "preview"):
            denied = self.policy_rules(role)
            self.assertTrue(
                {
                    "keyctl",
                    "request_key",
                    "add_key",
                    "userfaultfd",
                    "quotactl",
                    "quotactl_fd",
                    457,
                    458,
                    "io_uring_register",
                    "io_uring_enter",
                }
                <= denied
            )
            for rule in ("pidfd_open", "get_robust_list", "prlimit64", "kill"):
                self.assertEqual(rule in denied, role not in ("work", "verify"))

    def test_init_reaps_only_between_commands_and_requires_shutdown_byte(self):
        serve = runpy.run_path(str(ROOT / "templates/tool_worker.py"))["serve"]
        server, control, link = Mock(), Mock(), MagicMock()
        server.accept.return_value = (link, None)
        link.makefile.return_value.__enter__.return_value.read.return_value = (
            b"printf ok"
        )
        control.recv.return_value = b"Q"
        events = [([], [], []), ([server], [], []), ([control], [], [])]
        with (
            patch("select.select", side_effect=events),
            patch(
                "os.waitpid",
                side_effect=[ChildProcessError, (0, 0), (23, 0), ChildProcessError],
            ) as reap,
            patch.dict(serve.__globals__, execute=Mock(return_value=b"\0ok")) as env,
        ):
            serve(server, control)
            env["execute"].assert_called_once_with(b"printf ok", control)
            self.assertEqual(reap.call_count, 4)
        link.sendall.assert_called_once_with(b"\0ok")
        control.recv.return_value = b""
        with (
            patch("select.select", return_value=([control, server], [], [])),
            patch("os.waitpid", side_effect=ChildProcessError),
            self.assertRaises(SystemExit) as error,
        ):
            serve(server, control)
        self.assertEqual(error.exception.code, 1)
        server.accept.assert_called_once()

    def test_keyring_replacement_is_required_before_spawn(self):
        spawn = self.runner["spawn"]
        for arch, number in (("aarch64", 219), ("x86_64", 250)):
            with (
                patch("os.uname", return_value=Mock(machine=arch)),
                patch("ctypes.CDLL") as libc,
            ):
                call = libc.return_value.syscall
                call.side_effect = [42, 42]
                self.runner["fresh_keyring"]()
                self.assertEqual(
                    [x.args for x in call.call_args_list],
                    [(number, 1, None, 0, 0, 0), (number, 0, -3, 0, 0, 0)],
                )
                for result in ([-1], [42, 43]):
                    call.side_effect = result
                    with (
                        patch("subprocess.Popen") as start,
                        self.assertRaisesRegex(RuntimeError, "keyring"),
                    ):
                        spawn(Mock(pw_uid=1000, pw_gid=1000), "exec", [], "/out")
                    start.assert_not_called()

    def test_supervisor_requires_verified_privilege_drop(self):
        guard = runpy.run_path(str(ROOT / "templates/tool_worker.py"))[
            "check_privileges"
        ]
        for failure in (
            "none",
            "pid",
            "caps",
            "groups",
            "dump",
            "filter",
            "keyring",
            "core",
            "nnp",
        ):

            def prctl(op, arg, *_):
                if op == 23:
                    if arg == 41:
                        ctypes.set_errno(errno.EINVAL)
                        return -1
                    return int(failure == "caps")
                return {
                    39: int(failure != "nnp"),
                    21: 2 if failure != "filter" else 0,
                    4: 0,
                    3: int(failure == "dump"),
                }[op]

            def syscall(*args):
                ctypes.set_errno(errno.EPERM)
                return 100 if failure == "keyring" else -1

            libc = Mock(prctl=prctl, syscall=syscall, capget=Mock(return_value=0))
            kernel = Mock()
            kernel.getresuid.return_value = kernel.getresgid.return_value = (1000,) * 3
            kernel.geteuid.return_value = kernel.getegid.return_value = 1000
            kernel.getpid.return_value = 2 if failure == "pid" else 1
            kernel.getgroups.return_value = [1] if failure == "groups" else []
            kernel.uname.return_value.machine = "aarch64"
            with (
                self.subTest(failure=failure),
                patch.dict(guard.__globals__, os=kernel),
                patch("ctypes.CDLL", return_value=libc),
                patch("signal.signal") as handler,
                patch("resource.getrlimit", return_value=(0, int(failure == "core"))),
            ):
                if failure == "none":
                    guard(True)
                    handler.assert_called_once_with(signal.SIGINT, signal.SIG_DFL)
                else:
                    with self.assertRaises(RuntimeError):
                        guard(True)

    def test_quota_message(self):
        class Writer(io.BytesIO):
            def is_closing(self):
                return False

            async def drain(self):
                pass

            def close(self):
                pass

        async def exercise():
            r = asyncio.StreamReader()
            r.feed_data(
                b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nContent-Length: 2\r\n\r\n{}"
            )
            r.feed_eof()

            async def send(body):
                return b"Q", b""

            w = Writer()
            await self.runner["relay"](r, w, send)
            self.assertIn(b"429", w.getvalue())
            self.assertIn(b"X-Should-Retry: false", w.getvalue())
            self.assertIn(b"quota", w.getvalue())

            async def cooling(body):
                return b"B", b""

            r = asyncio.StreamReader()
            r.feed_data(
                b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nContent-Length: 2\r\n\r\n{}"
            )
            w = Writer()
            await self.runner["relay"](r, w, cooling)
            self.assertIn(b"429 Too Many Requests", w.getvalue())
            self.assertIn(b"X-Should-Retry: false", w.getvalue())
            self.assertIn(b"temporarily rate limited", w.getvalue())
            for name in (b"quota", b"AMD", b"KDS", b"NEAR"):
                self.assertNotIn(name, w.getvalue())

            async def lost(body):
                raise ConnectionResetError()

            r = asyncio.StreamReader()
            r.feed_data(
                b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nContent-Length: 2\r\n\r\n{}"
            )
            w = Writer()
            await self.runner["relay"](r, w, lost)
            self.assertIn(b"502 Bad Gateway", w.getvalue())
            self.assertIn(b"X-Should-Retry: false", w.getvalue())

            for kind, message in (
                (b"A", b"approval"),
                (b"V", b"verification"),
                (b"Z", b"Could not save"),
                (b"z", b"storage full"),
                (b"o", b"Evidence record too large"),
                (b"T", b"timed out"),
                (b"C", b"connection"),
                (b"D", b"receipt"),
                (b"H", b"temporarily unavailable"),
                (b"N", b"busy"),
                (b"U", b"authorization"),
                (b"F", b"Inference failed"),
                (b"X", b"request rejected"),
                (b"Y", b"server error"),
                (b"I", b"ended early"),
                (b"L", b"request too large"),
                (b"O", b"response too large"),
                (b"K", b"Incomplete inference stream"),
                (b"a", b"Provider aborted the encrypted response."),
                (b"r", b"Connection reset while receiving the response."),
                (b"p", b"Response stream closed prematurely."),
                (b"M", b"response format"),
                (b"G", b"decryption failed"),
                (b"W", b"Receipt verification failed"),
            ):

                async def blocked(body):
                    return kind, b""

                r = asyncio.StreamReader()
                r.feed_data(
                    b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nContent-Length: 2\r\n\r\n{}"
                )
                w = Writer()
                await self.runner["relay"](r, w, blocked)
                self.assertNotIn(b"200 OK", w.getvalue())
                self.assertIn(b"X-Should-Retry: false", w.getvalue())
                self.assertIn(message, w.getvalue())
                self.assertNotIn(b"NEAR", w.getvalue())
                self.assertNotIn(b"cell ", w.getvalue())

        asyncio.run(exercise())

    def test_host_quota(self):
        self.assertEqual(self.cli["parse"](["quota", "acme", "--add", "20"]).add, 20)
        app = runpy.run_path(str(ROOT / "egress-policy.py"))
        cls = app["Gateway"]
        with patch.dict(
            cls.__init__.__globals__, STATE=dict(policy=dict(requests=5), ceiling=7)
        ):
            g = cls()
            self.assertEqual(g.limit, 5)
            for invalid in (-1, True, 8, "1"):
                with self.assertRaises(ValueError):
                    g.adjust(invalid)
            self.assertEqual(g.adjust(2), dict(used=0, limit=7, ceiling=7))
            self.assertEqual(g.adjust(0)["limit"], 7)

    def test_warning_and_paused_session(self):
        from cell_quota import Quota

        with patch("os.write") as write:
            g = Quota(
                dict(
                    policy=dict(requests=500), ceiling=1000, notice_fd=42, name="trial"
                )
            )
            for _ in range(399):
                self.assertTrue(g.take())
            write.assert_not_called()
            self.assertTrue(g.take())
            self.assertIn(b"400/500", write.call_args.args[1])
            for _ in range(100):
                self.assertTrue(g.take())
            self.assertFalse(g.take())
            self.assertEqual(write.call_count, 2)
            self.assertEqual(g.adjust(100)["used"], 500)
            self.assertTrue(g.take())
            self.assertEqual(g.calls, 501)

    def test_default_and_legacy_policy(self):
        from cell_audit import policy_digests, SHA, encode

        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "policy.json"
            model = self.cli["MODEL"]
            policy = self.cli["policy"]
            entry = dict(compose=["a" * 64], gateway=["b" * 64])
            with patch.dict(policy.__globals__, HOME=Path(d)):
                path.write_text(json.dumps({model: entry}))
                current = policy(model)
                self.assertEqual(current["requests"], 500)
                path.write_text(json.dumps({model: dict(entry, requests=100)}))
                previous = policy(model)
                self.assertEqual(previous["requests"], 100)
                accepted = policy_digests(SHA(encode(current)), current)
                self.assertIn(SHA(encode(previous)), accepted)
                self.assertNotIn(
                    SHA(encode(dict(previous, model="different"))), accepted
                )

    def test_tool_output_bounds_and_failure(self):
        worker = runpy.run_path(str(ROOT / "templates/tool_worker.py"))
        execute = worker["execute"]
        self.assertEqual(execute("printf hello"), b"\0hello")
        self.assertIn(b"Exit status 3", execute("exit 3"))
        self.assertTrue(execute("printf '%70000s' x").endswith(b"Output limit reached"))

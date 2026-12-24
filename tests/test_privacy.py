import asyncio
import contextlib
import io
import json
import runpy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Privacy(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "acme"
        (self.root / "in").mkdir(parents=True)
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.runner = runpy.run_path(str(ROOT / "templates/runner.py"))

    def test_inputs(self):
        inbox = self.root / "in"
        (inbox / ".canary").write_text("private-marker")
        (inbox / "budget notes").write_bytes(b"\xff\x00a\nb")
        local = self.root / "received"
        local.mkdir()
        (inbox / ".DS_Store").write_text("unrelated")
        inputs = {"budget notes": (inbox / "budget notes").read_bytes()}
        send = self.cli["transfer"]
        with patch.dict(
            send.__globals__,
            guest=lambda *args, **kw: self.runner["receive"](
                local, io.BytesIO(kw["input"])
            ),
        ):
            send(self.root, "receive", inputs, [])
            self.assertEqual([p.name for p in local.iterdir()], ["budget notes"])
            self.assertEqual((local / "budget notes").read_bytes(), b"\xff\x00a\nb")
        for name in ("../file", "/etc/hosts", ".canary", "nested/file"):
            with self.assertRaises(ValueError):
                self.runner["receive"](
                    local,
                    io.BytesIO(
                        json.dumps([name, 0, self.cli["SHA"](b"")]).encode() + b"\n"
                    ),
                )
        with self.assertRaises(ValueError):
            self.runner["receive"](local, io.BytesIO(b'["file",3]\nx'))

    def test_synthetic_etc(self):
        prepare = self.runner["prepare"]
        ca = self.root / "ca-certificates.crt"
        ca.write_text("system")
        work = self.root / "work"
        token = "de" * 32
        with patch.dict(prepare.__globals__, WORK=work, BUNDLE=ca), patch("os.chown"):
            prepare(
                Mock(pw_uid=1001, pw_gid=1001),
                dict(
                    port=64000,
                    token=token,
                    ca="new CA",
                    mode="test",
                    chat=False,
                    session=None,
                ),
            )
        self.assertEqual((work / "access").stat().st_mode & 0o777, 0o600)
        etc = work / "etc"
        self.assertEqual((etc / "ssl/certs" / ca.name).read_text(), "system")
        self.assertEqual((etc / "hostname").read_text(), "workspace\n")
        self.assertEqual(
            [x.split(":")[0] for x in (etc / "passwd").read_text().splitlines()],
            ["root", "agent"],
        )
        for path in etc.rglob("*"):
            if not path.is_symlink() and path.is_file():
                self.assertNotIn(token, path.read_text())

    def test_launch_boundary(self):
        launch = self.cli["launch"]
        token = "de" * 32
        ca = self.root / "ca"
        ca.write_text("test CA")
        cfg = dict(
            schema=3,
            pilot_chat=True,
            generation="1" * 32,
            model="private-model",
            expires=10**10,
            port=65432,
        )
        guest = Mock()
        w = Mock(path=self.root / "workspace")
        w.trust.return_value = "attested"
        w.pending.return_value = None
        w.launch_data.return_value = ({}, {}, [])
        sessions = set()
        (self.root / "acme.provider.json").write_text('[{"value":{"key":"fixture"}}]')
        with patch.dict(
            launch.__globals__,
            KEYS=self.root,
            gateway=lambda *args, **kwargs: contextlib.nullcontext(
                (token, ca.read_text())
            ),
            execution_vm=lambda root, *_: contextlib.nullcontext(root),
            workspace_for=lambda *_: w,
            ingest=lambda *a, **kw: [],
            verified_history=lambda *_: b"",
            rotation=lambda: [],
            lock=lambda *_: contextlib.nullcontext(),
            cfg=lambda _: cfg,
            policy=lambda _: dict(profile="locked-v2"),
            guest=guest,
        ):
            for argv, expected, mode in [
                (["open", "acme"], ["work"], "resume"),
                (["open", "acme", "--ephemeral"], ["work"], "incognito"),
                (
                    ["run", "acme", "write report"],
                    ["work", "run", "write report"],
                    "resume",
                ),
                (["open", "acme", "--fresh"], ["work"], "fresh"),
                (["test-egress", "acme"], ["test"], "test"),
            ]:
                guest.reset_mock()
                launch(self.root, self.cli["parse"](argv))
                setup, start, cleanup = guest.call_args_list
                conf = json.loads(setup.kwargs["input"])
                session = conf.pop("session")
                if mode in ("test", "incognito"):
                    self.assertIsNone(session)
                else:
                    self.assertEqual(session, w.checkpoint.call_args.args[-1])
                    self.assertNotIn(session, sessions)
                    sessions.add(session)
                self.assertEqual(
                    conf,
                    dict(port=65432, token=token, ca="test CA", mode=mode, chat=False),
                )
                self.assertNotIn(token, str(setup.args))
                self.assertEqual(
                    start.args, ("acme", "sudo", self.cli["RUNNER"], *expected)
                )
                self.assertEqual(
                    start.kwargs,
                    {"interactive": True, "stdin": 0} if argv[0] == "open" else {},
                )
                self.assertEqual(cleanup.args[-1], "cleanup")
            self.assertEqual(w.launch_data.call_count, 3)
            cfg.pop("schema")
            guest.reset_mock()
            with self.assertRaisesRegex(ValueError, "fresh"):
                launch(self.root, self.cli["parse"](["open", "acme"]))
            guest.assert_not_called()

    def test_reject_host_mount(self):
        start = self.cli["start_vm"]
        detail = {
            "config": {
                "vmType": "vz",
                "mounts": [{"location": str(self.root / "in"), "writable": False}],
            }
        }
        with (
            patch.dict(
                start.__globals__,
                state=lambda _: "Stopped",
                lima=Mock(return_value=Mock(stdout=json.dumps(detail))),
            ),
            patch("sys.platform", "darwin"),
        ):
            with self.assertRaisesRegex(ValueError, "mount"):
                start(self.root, {})

    def test_runtime_parents_are_traversable_before_mounts(self):
        for mode in ("verify", "preflight", "test", "work"):
            args = self.runner["command"](1001, 1001, mode, [], "/tmp/out")
            for parent in ("/usr", "/opt"):
                with self.subTest(mode=mode, parent=parent):
                    first_bind = next(
                        i
                        for i, flag in enumerate(args)
                        if flag == "--ro-bind" and args[i + 2].startswith(parent + "/")
                    )
                    before = args[:first_bind]
                    self.assertIn(parent, before)
                    pos = before.index(parent)
                    self.assertEqual(
                        before[pos - 3 : pos], ["--perms", "0755", "--dir"]
                    )
                    self.assertNotIn(parent, args[first_bind:])

    def test_agent_view(self):
        command = self.runner["command"]
        with patch.dict(command.__globals__, __file__="/usr/local/sbin/workspace"):
            args = command(65534, 65534, "work", ["run", "task"], "/run/workspace/out")
        for required in [
            "--clearenv",
            "--unshare-uts",
            "--unshare-pid",
            "--unshare-ipc",
            "--unshare-cgroup",
            "--as-pid-1",
            "--no-new-privs",
            "--bounding-set=-all",
            "workspace",
            "/run/link",
            "/opt/runtime/bin/opencode",
        ]:
            self.assertIn(required, args)
        for i, item in enumerate(args):
            if item in ("--bind", "--ro-bind"):
                self.assertNotIn(
                    args[i + 1],
                    [
                        "/",
                        "/usr",
                        "/etc",
                        "/home",
                        "/var",
                        "/mnt",
                        "/sys",
                        "/run",
                        "/usr/local",
                    ],
                )
                if item == "--bind":
                    self.assertIn(args[i + 2], ("/home/agent/out", "/home/agent/work"))
        self.assertIn(("--tmpfs", "/home/agent"), list(zip(args, args[1:])))
        self.assertIn(
            ("--ro-bind", "/opt/runtime", "/opt/runtime"),
            list(zip(args, args[1:], args[2:])),
        )
        self.assertIn("/home/agent/AGENTS.md", args)
        config = json.loads(args[args.index("OPENCODE_CONFIG_CONTENT") + 1])
        self.assertEqual(config["model"], "local/default")
        self.assertEqual(
            config["providers"]["local"]["settings"]["baseURL"],
            "http://127.0.0.1:8080/v1",
        )
        prompt = (
            (ROOT / "templates/provision.sh")
            .read_text()
            .split("AGENTS.md <<'EOF'")[1]
            .split("EOF")[0]
        )
        self.assertIn("/input", prompt)
        visible = " ".join(args) + prompt
        for forbidden in (
            "192.168.",
            "acme",
            "cell",
            "lima",
            ".canary",
            "host mount",
            "sk-dummy",
            "/start",
            "/check",
            "nearai",
            "near.ai",
            "https_proxy",
            "extra_ca",
            "notes.md",
        ):
            self.assertNotIn(forbidden, visible.lower())

    def test_no_state_reuse(self):
        prep = self.runner["prepare"]
        deliveries = self.root / "output"
        deliveries.mkdir()
        ca = self.root / "ca"
        ca.write_text("public")
        session_ids = ["a" * 32, "b" * 32]
        for session in session_ids:
            work = self.root / session
            with (
                patch.dict(
                    prep.__globals__, WORK=work, BUNDLE=ca, DELIVERIES=deliveries
                ),
                patch("os.chown"),
            ):
                prep(
                    Mock(pw_uid=1001, pw_gid=1001),
                    dict(
                        port=4011,
                        token="f" * 64,
                        ca="public",
                        session=session,
                        mode="resume",
                        chat=False,
                    ),
                )
                out = work / "out"
                self.assertEqual(list(out.iterdir()), [])
                (out / "NOTES.md").write_text("untrusted")
        self.assertFalse(list(deliveries.iterdir()))

    def test_generic_gateway_failure(self):
        async def exercise():
            class Writer(io.BytesIO):
                def is_closing(self):
                    return False

                async def drain(self):
                    pass

                def close(self):
                    pass

            client = Writer()
            r = asyncio.StreamReader()
            r.feed_data(b"GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n")
            r.feed_eof()
            await self.runner["relay"](
                r, client, AsyncMock(side_effect=OSError("sensitive upstream error"))
            )
            self.assertIn(b"502", client.getvalue())
            self.assertNotIn(b"sensitive", client.getvalue())

        asyncio.run(exercise())

    def test_picker_header_is_controller_only_and_unambiguous(self):
        async def exercise():
            sid = b"ses_" + b"A" * 26
            header = b"X-OpenCode-Session-ID: " + sid + b"\r\n"

            async def body(headers, routed=True, content=b'{"model":"default"}'):
                reader = asyncio.StreamReader()
                reader.feed_data(
                    b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n"
                    + headers
                    + b"Content-Length: "
                    + str(len(content)).encode()
                    + b"\r\n\r\n"
                    + content
                )
                reader.feed_eof()
                return json.loads(
                    await self.runner["request_body"](reader, routed=routed)
                )

            self.assertEqual(
                await body(header + b"X-Other: ignored\r\n"),
                dict(model="default", _session=sid.decode()),
            )
            self.assertEqual(await body(header, False), dict(model="default"))
            for bad in (b"", header + header, header.replace(sid, b"invalid")):
                with self.assertRaises(ValueError):
                    await body(bad)
            with self.assertRaises(ValueError):
                await body(header, content=b'{"_session":"other"}')

        asyncio.run(exercise())

    def test_relay_client_disconnect(self):
        async def exercise():
            for stage in ("drain", "write", "before", "during"):
                reader = asyncio.StreamReader()
                reader.feed_data(
                    b"GET /v1/models HTTP/1.1\r\nHost: 127.0.0.1:8080\r\n\r\n"
                )
                reader.feed_eof()
                writer = Mock()
                writer.is_closing.return_value = stage == "before"
                if stage == "during":
                    writer.is_closing.side_effect = [False, True]
                writer.drain = AsyncMock()
                if stage == "write":
                    writer.write.side_effect = BrokenPipeError()
                if stage == "drain":
                    writer.drain.side_effect = ConnectionResetError(
                        104, "Connection reset by peer"
                    )
                send = AsyncMock(return_value=(b"J", b"{}"))
                await self.runner["relay"](reader, writer, send)
                writer.close.assert_called_once()
                if stage == "before":
                    writer.write.assert_not_called()
                    send.assert_not_awaited()
                elif stage == "during":
                    writer.write.assert_not_called()
                    send.assert_awaited_once()
                else:
                    send.assert_awaited_once()
                    writer.write.assert_called_once()

        asyncio.run(exercise())

    def test_relay(self):
        async def exercise():
            class Writer(io.BytesIO):
                def is_closing(self):
                    return False

                async def drain(self):
                    pass

                def close(self):
                    pass

            for line, body, status in [
                (b"GET /v1/models", b"", 200),
                (b"POST /v1/chat/completions", b'{"model":"default"}', 200),
                (b"GET https://github.com/a", b"", 403),
                (b"CONNECT example.org:443", b"", 403),
                (b"GET /v1/models?anything", b"", 403),
                (b"POST /v1/chat/completions", b"", 403),
            ]:
                client = Writer()
                r = asyncio.StreamReader()
                r.feed_data(
                    line
                    + b" HTTP/1.1\r\nHost: 127.0.0.1:8080\r\nAuthorization: hidden\r\nContent-Length: "
                    + str(len(body)).encode()
                    + b"\r\n\r\n"
                    + body
                )
                r.feed_eof()
                send = AsyncMock(return_value=(b"J", b'{"ok":true}'))
                await self.runner["relay"](r, client, send)
                self.assertIn(str(status).encode(), client.getvalue().splitlines()[0])
                if status == 200:
                    send.assert_awaited_once_with(body)
                    self.assertTrue(client.getvalue().endswith(b'{"ok":true}'))
                else:
                    send.assert_not_awaited()

        asyncio.run(exercise())

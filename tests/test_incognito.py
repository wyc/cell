import contextlib
import io
import json
import runpy
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]


class Private(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name) / "acme"
        self.root.mkdir()
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.events = []
        self.calls = []
        self.cfg = dict(
            schema=3, generation="a" * 32, model="private", port=5010, expires=10**10
        )
        self.payload = b"PRIVATE_FIXTURE_9347"

    def execute(self, save=False, fail=None, trial=None, shared=False):
        @contextlib.contextmanager
        def session(*args):
            self.events.append("start")
            try:
                yield self.root
            finally:
                self.events.append("stop")

        @contextlib.contextmanager
        def gateway(root, c, p, **kwargs):
            if trial:
                self.assertEqual(c["model"], trial)
                self.assertEqual(p["model"], trial)
            self.assertIsNone(kwargs["workspace"])
            self.assertIsNone(kwargs["history"])
            self.assertTrue(kwargs["private"])
            if shared:
                self.assertEqual(kwargs["session_key"], "fixture-shared")
            self.assertTrue(kwargs["require_response"])
            self.assertEqual(kwargs["receipts"], fail == "verification")
            ca = root / "ca"
            ca.write_text("fixture")
            try:
                yield ("token", ca.read_text())
            finally:
                self.events.append("close_route")

        def guest(*args, **kw):
            self.events.append(args[3])
            self.calls.append((args, kw))
            if args[3] == fail:
                raise OSError("simulation")

        def ingest(*args, **kw):
            self.events.append("collect")
            if fail == "collect":
                raise OSError("simulation")
            return [
                (
                    "report.txt",
                    "file",
                    0o600,
                    len(self.payload),
                    1,
                    "text/plain",
                    self.cli["SHA"](self.payload),
                    None,
                    self.payload,
                )
            ]

        fn = self.cli["launch"]
        args = ["run", "acme", "--incognito", "--prompt-stdin"] + (
            ["--save-out"] if save else []
        )
        if fail == "verification":
            args.append("--receipts")
        if trial:
            args.extend(["--model", "near/" + trial])
        keys = self.root / "keys"
        keys.mkdir()
        if shared:
            self.cli["save"](
                keys / "_near.provider.json", b'[{"value":{"key":"fixture-shared"}}]'
            )
        else:
            (keys / "acme.provider.json").write_text('[{"value":{"key":"fixture"}}]')
        with (
            patch.dict(
                fn.__globals__,
                cfg=lambda _: self.cfg,
                gateway=gateway,
                execution_vm=session,
                guest=guest,
                KEYS=keys,
                rotation=lambda: [],
                lock=lambda *_: contextlib.nullcontext(),
                policy=lambda model: (
                    dict(model=model, deployments=[{}], profile="locked-v2")
                    if trial
                    else {}
                ),
                ingest=ingest,
                approve_access=lambda *_: None,
                verify_private=Mock(
                    side_effect=(
                        ValueError("rejected") if fail == "verification" else None
                    ),
                    return_value={"verified": 1},
                ),
                workspace_for=Mock(side_effect=AssertionError("workspace accessed")),
            ),
            patch("sys.stdin", Mock(buffer=io.BytesIO(self.payload))),
        ):
            fn(self.root, self.cli["parse"](args))
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(self.payload, path.read_bytes())
        self.assertNotIn(self.payload.decode(), str([c[0] for c in self.calls]))
        self.assertEqual(self.calls[1][1]["input"].split(b"\n", 1)[1], self.payload)
        self.assertIsNone(json.loads(self.calls[0][1]["input"])["session"])

    def test_incognito_inherits_without_copying_shared_key_to_guest_or_cell(self):
        self.execute(shared=True)
        self.assertFalse((self.root / "keys/acme.provider.json").exists())
        self.assertNotIn("fixture-shared", str(self.calls))

    def test_default_does_not_print_receipt_id(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.execute()
        self.assertNotIn("receipt ID", err.getvalue())
        self.assertIn("Private workspace discarded", err.getvalue())
        self.assertFalse((self.root / "receipts").exists())

    def test_trial_is_scoped_to_one_disposable_near_run(self):
        before = self.cfg.copy()
        self.execute(trial="org/another")
        self.assertEqual(self.cfg, before)
        self.assertFalse((self.root / "receipts").exists())

    def test_trial_rejects_persistence_and_provider_changes(self):
        parse = self.cli["parse"]
        for args in [
            ["--model", "near/org/another"],
            ["--model", "near/org/another", "--incognito", "--receipts"],
            ["--model", "near/org/another", "--incognito", "--save-out"],
            ["--model", "near/openai/demo", "--incognito"],
            ["--model", "local/qwen", "--incognito"],
        ]:
            with self.assertRaises(ValueError):
                parse(["acme", *args])
        trial = parse(["acme", "--incognito", "--model", "near/org/another"])
        for current in ["openai/demo", "local/qwen"]:
            with self.assertRaises(ValueError):
                self.cli["trial_policy"](current, trial)
        with patch.dict(
            self.cli["trial_policy"].__globals__,
            policy=lambda _: {"profile": "locked-v2"},
        ):
            with self.assertRaises(ValueError):
                self.cli["trial_policy"]("org/base", trial)

    def test_discard(self):
        self.execute()
        self.assertEqual(
            self.events,
            ["start", "prepare", "receive", "work", "close_route", "cleanup", "stop"],
        )
        self.assertFalse(list(self.root.rglob("*.enc")))

    def test_publish(self):
        self.execute(save=True)
        self.assertEqual(
            self.events[-4:], ["close_route", "collect", "cleanup", "stop"]
        )
        paths = list(self.root.rglob("*.db.enc"))
        self.assertEqual(len(paths), 1)
        self.assertNotEqual(paths[0].name, "deliverables.db.enc")
        key = bytes.fromhex((self.root / "keys/acme.key").read_text().strip())
        raw = self.cli["unseal"](paths[0].read_bytes(), key)
        self.assertIn(self.payload, raw)
        with self.assertRaises(ValueError):
            self.cli["unseal"](paths[0].read_bytes(), bytes(32))
        with contextlib.closing(sqlite3.connect(":memory:")) as db:
            db.deserialize(raw)
            for table in ("trace", "audit", "evidence"):
                self.assertEqual(
                    db.execute("SELECT count(*) FROM " + table).fetchone(), (0,)
                )
            self.assertEqual(
                db.execute("SELECT path,blob FROM files").fetchall(),
                [("report.txt", self.payload)],
            )

    def test_failed_verification(self):
        with self.assertRaisesRegex(ValueError, "rejected"):
            self.execute(save=True, fail="verification")
        self.assertNotIn("collect", self.events)
        self.assertEqual(self.events[-2:], ["cleanup", "stop"])
        self.assertFalse(list(self.root.rglob("*.enc")))

    def test_no_discard_confirmation_on_cleanup_failure(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(OSError):
            self.execute(fail="cleanup")
        self.assertEqual(self.events[-1], "stop")
        self.assertNotIn("Private workspace discarded", err.getvalue())

    def test_failure(self):
        with self.assertRaises(OSError):
            self.execute(save=True, fail="collect")
        self.assertEqual(self.events[-2:], ["cleanup", "stop"])
        self.assertFalse(list(self.root.rglob("*.enc")))

    def test_interrupted(self):
        with self.assertRaises(OSError):
            self.execute(save=True, fail="work")
        self.assertEqual(self.events[-3:], ["close_route", "cleanup", "stop"])
        self.assertFalse(list(self.root.rglob("*.enc")))

    def test_dead_gateway_blocks_publication_and_signals_group(self):
        import signal

        fn = self.cli["gateway"]
        proc = Mock(pid=4422)
        proc.poll.side_effect = [None, 1]
        run = "a" * 32
        (self.root / "acme.provider.json").write_text('[{"value":{"key":"fixture"}}]')

        import socket

        # Stand in for the inherited end of the launcher's private socket.
        pair = socket.socketpair
        endpoints = []

        def sockets():
            host, child = pair()
            endpoints.append(self.enterContext(child.dup()))
            return host, child

        def ready(raw):
            conf = json.loads(raw)
            self.assertEqual(conf["retention"], "memory")
            self.assertNotIn("signer", conf)
            endpoints[0].sendall(
                json.dumps(
                    dict(pid=proc.pid, nonce=conf["nonce"], ca="fixture")
                ).encode()
                + b"\n"
            )

        self.enterContext(patch("socket.socketpair", sockets))
        proc.stdin.write.side_effect = ready
        with (
            patch.dict(
                fn.__wrapped__.__globals__,
                KEYS=self.root,
                lock=lambda *_: contextlib.nullcontext(),
                rotation=lambda: [],
            ),
            patch.object(self.cli["cell_providers"],"broker_channel",return_value=contextlib.nullcontext(99)),
            patch.object(self.cli["cell_linux"],"session_broker",return_value=contextlib.nullcontext(99),create=True),
            patch("subprocess.Popen", return_value=proc) as start,
            patch("os.killpg") as stop,
        ):
            with self.assertRaisesRegex(ValueError, "exited during session"):
                with fn(
                    self.root,
                    self.cfg,
                    {},
                    workspace=None,
                    run_id=run,
                    private=True,
                    history=None,
                ):
                    pass
            self.assertTrue(start.call_args.kwargs["start_new_session"])
            self.assertEqual(
                [call.args for call in stop.call_args_list],
                [(4422, signal.SIGTERM), (4422, signal.SIGKILL)],
            )

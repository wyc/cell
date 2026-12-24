"""Cross-run fixture with real encrypted state, gateway turns and signature checks."""

import asyncio
import contextlib
import io
import base64
import json
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class ModeFlow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "pilot"
        self.root.mkdir()
        keys = Path(tmp.name) / "keys"
        keys.mkdir()
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.turn = runpy.run_path(str(ROOT / "egress-policy.py"))["turn"]
        self.cfg = dict(
            generation="1" * 32,
            schema=3,
            model="fixture",
            port=5031,
            expires=10**10,
        )
        self.policy = dict(
            profile="locked-v2",
            model="fixture",
            compose=["model"],
            gateway=["gateway"],
            ttl=60000,
        )
        key = self.cli["Ed25519PrivateKey"].generate()
        self.provider = self.cli["Ed25519PrivateKey"].generate()
        (keys / "pilot.trace.key").write_bytes(os.urandom(32))
        (keys / "pilot.audit.pub").write_bytes(
            key.public_key().public_bytes(
                self.cli["Encoding"].PEM, self.cli["PublicFormat"].SubjectPublicKeyInfo
            )
        )
        (keys / "pilot.audit.key").write_bytes(
            key.private_bytes(
                self.cli["Encoding"].PEM,
                self.cli["PrivateFormat"].PKCS8,
                self.cli["NoEncryption"](),
            )
        )
        (keys / "markers").write_bytes(b"")
        (keys / "pilot.provider.json").write_bytes(b'[{"value":{"key":"fixture"}}]')
        (keys / "ca").write_bytes(b"test")
        self.keys = keys
        self.launch = self.cli["launch"]
        self.enterContext(
            patch.dict(
                self.launch.__globals__,
                KEYS=keys,
                HOME=keys.parent,
                state=lambda vm: "missing" if vm.startswith("cellp-") else "Stopped",
                vm_states=lambda: {"cell-pilot": "Stopped"},
                cfg=lambda _: self.cfg,
                policy=lambda _: self.policy,
                rotation=lambda: [],
                execution_vm=lambda root, *_: contextlib.nullcontext(root),
                lock=lambda *_: contextlib.nullcontext(),
                gateway=self.gateway,
                guest=self.guest,
                ingest=lambda *args, **kw: (
                    []
                    if kw["live"] == "out"
                    else [("file.txt", "file", b"work marker")]
                ),
            )
        )
        self.enterContext(patch("subprocess.run", self.worker))
        self.w = self.cli["workspace_for"](
            self.root, self.cfg, "contracts", create=True
        )
        self.w.add_input("input.txt", b"input marker")
        self.other = self.cli["workspace_for"](
            self.root, self.cfg, "finance", create=True
        )
        self.views = []

    @contextlib.contextmanager
    def gateway(
        self,
        root,
        c,
        p,
        *,
        workspace,
        history,
        routes=None,
        run_id,
        private,
        receipts,
        require_response,
        mode,
        save_out,
    ):
        self.view = {}
        self.views.append(self.view)
        if private:
            self.assertIsNone(workspace)
            self.assertIsNone(history)
            scope = root / "receipts" / run_id
            if receipts:
                self.assertTrue(require_response)
                scope.mkdir(parents=True)
        else:
            scope = workspace.path
        state = dict(
            root=str(scope),
            signer=self.keys / "pilot.audit.key",
            generation=self.cli["workspace_scope"](c, workspace),
            registry=self.keys / "markers",
            credentials=self.keys / "pilot.provider.json",
            worker="fixture",
            run_id=run_id,
            policy=p,
            retention=("receipts" if receipts else "memory") if private else "full",
            history=history.decode() if history else None,
        )
        if routes is not None:
            state["sessions"] = routes
        if not private:
            state["trace_key_hex"] = workspace.trace_key.hex()
        with patch.dict(self.turn.__globals__, STATE=state):
            yield "a" * 64, "test"

    def worker(self, cmd, *, input, **kwargs):
        self.assertEqual(cmd, ["node", "fixture"])
        request = json.loads(input)["request"]
        self.view["model"] = json.dumps(request)
        signer = self.provider.public_key().public_bytes_raw().hex()
        message = "fixture:" + "0" * 64 + ":" + "1" * 64
        result = dict(
            request=request,
            output=dict(
                choices=[dict(message=dict(role="assistant", content="reply"))]
            ),
            id=uuid.uuid4().hex,
            stream=False,
            evidence=dict(
                model="fixture",
                composeHash="model",
                gpu=dict(verified=True, devices=1),
                tcb="UpToDate",
                gateway=dict(tcb="UpToDate", composeHash="gateway"),
                signer=signer,
                at=int(time.time() * 1000),
            ),
            receipt=dict(
                signature_kind="provider_tee",
                signing_address=signer,
                signing_algo="ed25519",
                text=message,
                signature=self.provider.sign(message.encode()).hex(),
            ),
        )
        return Mock(stdout=json.dumps(result).encode())

    def guest(self, name, sudo, path, action, *args, **kwargs):
        if action == "work":
            tool_result = "tool result"
            message = args[-1] if args else self.interactive_text
            if message == self.cli["PRIVATE_REQUEST"]:
                tool_result = self.view["receive"].split(b"\n", 1)[1].decode()
            extra = {}
            if "sessions" in self.turn.__globals__["STATE"]:
                extra["_session"] = (
                    json.loads(self.view["open-transcript"][64:])["opening"]
                    if "open-transcript" in self.view
                    else "ses_" + "a" * 26
                )
            self.turn(
                self.cli["encode"](
                    dict(
                        **extra,
                        model="default",
                        messages=[
                            dict(role="user", content=message),
                            dict(role="tool", content=tool_result),
                        ],
                    )
                )
            )
        elif action in ("receive-batch", "restore-batch"):
            stream = io.BytesIO(kwargs["input"])
            for _ in range(int(stream.readline())):
                header = stream.readline()
                _, size, _ = json.loads(header)
                self.view[action.removesuffix("-batch")] = header + stream.read(
                    size or 0
                )
            self.assertFalse(stream.read())
        elif action in (
            "receive",
            "restore",
            "history",
            "open-transcript",
        ):
            self.view[action] = kwargs["input"]

    def run_turn(self, text, *args, label="contracts"):
        self.launch(
            self.root,
            self.cli["parse"](["run", "pilot", "--workspace", label, *args, text]),
        )
        return self.views[-1]

    def test_gateway_failure_after_clean_client_recovers_first_draft(self):
        @contextlib.contextmanager
        def failed_gateway(*args, **kwargs):
            with self.gateway(*args, **kwargs) as transport:
                yield transport
            raise ValueError("gateway finalization")

        def collect(*args, live):
            if live == "work":
                return [("final.txt", "file", b"new")]
            return [
                (
                    "report.md",
                    "file",
                    0o600,
                    6,
                    0,
                    "text/plain",
                    self.cli["SHA"](b"result"),
                    None,
                    b"result",
                )
            ]

        with (
            patch.dict(self.launch.__globals__, gateway=failed_gateway, ingest=collect),
            self.assertRaisesRegex(ValueError, "gateway finalization"),
        ):
            self.run_turn("completed")
        self.assertIsNone(self.w.pending())
        self.assertEqual(self.w.files(), {"final.txt": b"new"})
        self.assertIn(b"completed", self.w.history(self.w.chats()[0]))
        (sid,) = self.w.sessions()
        self.assertEqual(self.w.draft_sessions(), {sid})
        _, files, _ = self.cli["cell_output"].select(self.w, sid, [], draft=True)
        self.assertEqual(files, {"report.md": b"result"})
        self.assertFalse((self.root / "export").exists())

    def test_capacity_warning_uses_one_index_and_no_names(self):
        notice = self.cli["workspace_launch_data"]
        with (
            patch("cell_workspace.MAX_PATHS", 1),
            patch.object(self.w, "_index", wraps=self.w._index) as read,
            contextlib.redirect_stderr(io.StringIO()) as log,
        ):
            notice(self.w, snapshot=False, chat=False)
        read.assert_called_once()
        self.assertIn("90%", log.getvalue())
        self.assertNotIn("input.txt", log.getvalue())

    def test_chat_reserve_checked_before_boot(self):
        with (
            patch("cell_workspace.MAX_TOTAL", 20),
            patch.dict(self.launch.__globals__, execution_vm=self.fail),
        ):
            with self.assertRaisesRegex(
                self.cli["StartupError"], "cell run pilot -w contracts --shell"
            ):
                self.run_turn("oversized")
        self.assertIsNone(self.w.pending())
        self.assertFalse(self.views)

    def test_rotation_and_explicit_retention_preserve_work_and_chat(self):
        import cell_audit as audit

        self.run_turn("first")
        path = self.w.path
        original = audit.open_trace(path, self.w.trace_key)
        with patch.object(audit, "SEGMENT_BYTES", 1):
            for text in ("second", "third"):
                self.assertIn("first", self.run_turn(text)["model"])
        self.assertTrue(audit.open_trace(path, self.w.trace_key).startswith(original))
        self.assertEqual(len(audit.segments(path)), 2)

        def traces(*opts):
            args = self.cli["parse"](
                ["workspace", "traces", "pilot", "contracts", *opts]
            )
            with patch.dict(
                self.launch.__globals__, policy_path=lambda *_: path / "head.json"
            ):
                self.cli["recovery_command"](self.root, args)

        for opts in (("--keep", "-1"), ("--apply",)):
            with self.assertRaises(ValueError):
                traces(*opts)
        traces("--keep", "1")
        self.assertEqual(len(audit.segments(path)), 2)
        before = self.w._index()
        traces("--keep", "1", "--apply")
        self.assertEqual(len(audit.segments(path)), 1)
        self.assertEqual(self.w._index(), before)
        self.assertIn("third", self.run_turn("fourth")["model"])
        with self.assertRaisesRegex(ValueError, "pruned"):
            audit.open_trace(path, self.w.trace_key)
        args = self.cli["parse"]("data verify pilot -w contracts".split())
        with self.assertRaisesRegex(ValueError, "pruning"):
            self.cli["verify"](self.root, args)
        audit.segments(path)[0][1].unlink()
        with self.assertRaises(ValueError):
            self.run_turn("missing segment")

    def test_quota_deferred_chat_recovery_after_rotation_is_atomic(self):
        import cell_audit as audit

        self.run_turn("existing chat")
        original = self.w.chats()[0]
        saved = self.w.history(original)
        commit = type(self.w)._commit

        def full(workspace, files, size, chat, history, session, **flags):
            if history:
                raise self.cli["WorkspaceQuota"]("workspace quota exceeded")
            return commit(workspace, files, size, chat, history, session, **flags)

        with (
            patch.object(type(self.w), "_commit", full),
            self.assertRaises(self.cli["WorkspaceQuota"]),
        ):
            self.review()
        sid = self.w.sessions()[-1]
        self.assertEqual(self.w.deferred_chats(), [sid])
        self.assertEqual(self.w.history(original), saved)
        self.assertEqual(self.w.draft_sessions(), {sid})
        self.assertIsNone(self.w.pending())
        self.assertIsNotNone(
            self.cli["cell_chat"].recover_latest(
                self.cli["verified_history"](self.root, self.cfg, self.policy, self.w),
                self.w,
            )
        )

        with patch.object(audit, "SEGMENT_BYTES", 1):
            self.run_turn("unrelated later turn", "--fresh")
        self.assertEqual(len(audit.segments(self.w.path)), 1)
        prior = self.w._index()
        args = self.cli["parse"](
            "workspace traces pilot contracts --keep 0 --apply".split()
        )
        with (
            patch.dict(
                self.launch.__globals__,
                policy_path=lambda *_: self.w.path / "head.json",
            ),
            self.assertRaisesRegex(ValueError, "deferred"),
        ):
            self.cli["recovery_command"](self.root, args)
        self.assertEqual(len(audit.segments(self.w.path)), 1)

        def recover():
            self.cli["recover_workspace_chat"](self.root, self.cfg, self.w)

        with (
            patch("cell_workspace.MAX_TOTAL", 1),
            self.assertRaisesRegex(ValueError, "capacity"),
        ):
            recover()
        self.assertEqual(self.w._index(), prior)
        with (
            patch.object(self.w, "_publish", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            recover()
        self.assertEqual(self.w._index(), prior)
        recover()
        after = self.w._index()
        self.assertEqual(after["files"], prior["files"])
        self.assertEqual(after["outboxes"], prior["outboxes"])
        self.assertEqual(self.w.draft_sessions(), {sid})
        self.assertFalse(self.w.deferred_chats())
        self.assertEqual(self.w.history(original), saved)
        restored = self.w.history(self.w.chats()[0])
        self.assertIn(b"review marker", restored)
        self.assertNotIn(b"unrelated later turn", restored)
        recover()
        self.assertEqual(self.w._index(), after)

    def test_final_tree_can_use_launch_reserve_and_defer_completed_chat(self):
        sid, cid = "a" * 32, "b" * 32
        update = json.dumps([["user", "hello"], ["assistant", "reply"]]).encode()
        latest = {"notes.txt": b"x" * 60}
        rows = [("notes.txt", "file", latest["notes.txt"])]
        with (
            patch("cell_workspace.MAX_TOTAL", 100),
            patch("cell_workspace.MAX_HISTORY", 60),
            patch.dict(self.launch.__globals__, ingest=Mock(side_effect=[rows, []])),
        ):
            self.w.begin_run(sid, cid)
            self.w.autosave(sid, "work", [("notes.txt", "file", b"old")])
            with self.assertRaises(self.cli["WorkspaceQuota"]):
                self.cli["save_work"](
                    self.root, None, [], self.w, cid, {cid: (update, None)}, sid
                )
            self.assertEqual(self.w.files(), latest)
            self.assertEqual(self.w.deferred_chats(), [sid])
            self.assertFalse(self.w.chats())
            self.assertIsNone(self.w.pending())
            # A periodic save must survive interruption under the same limit.
            self.other.begin_run(sid, cid)
            self.other.autosave(sid, "work", rows)
            with self.assertRaisesRegex(ValueError, "quota"):
                self.other.autosave(sid, "work", [("notes.txt", "file", b"x" * 101)])
            self.cli["save_interrupted"](self.other, cid, {cid: (update, None)}, sid)
            self.assertEqual(self.other.files(), latest)
            self.assertEqual(self.other.deferred_chats(), [sid])

    def test_oversized_chat_preserves_work_and_last_good_outbox_draft(self):
        sid, cid = "a" * 32, "b" * 32
        self.w.begin_run(sid, cid)
        data = b"previous draft"
        self.w.autosave(
            sid,
            "out",
            [
                (
                    "report.txt",
                    "file",
                    0o600,
                    len(data),
                    0,
                    "text/plain",
                    self.cli["SHA"](data),
                    None,
                    data,
                )
            ],
        )
        with (
            patch("cell_workspace.MAX_TOTAL", 100),
            patch("cell_workspace.MAX_HISTORY", 60),
            patch.dict(
                self.launch.__globals__,
                ingest=Mock(
                    side_effect=[
                        [("valid.txt", "file", b"kept")],
                        ValueError("bad outbox"),
                    ]
                ),
            ),
            self.assertRaises(self.cli["WorkspaceQuota"]),
        ):
            self.cli["save_work"](
                self.root,
                None,
                [],
                self.w,
                cid,
                {cid: (b"a" * 55, None), "c" * 32: (b"b" * 55, None)},
                sid,
            )
        self.assertFalse(self.w.pending())
        self.assertFalse(self.w.chats())
        self.assertEqual(self.w.files(), {"valid.txt": b"kept"})
        self.assertEqual(
            self.cli["cell_output"].select(self.w, sid, [], draft=True)[1],
            {"report.txt": data},
        )

    def test_repair_requests_a_terminal_without_starting_another_vm(self):
        send = self.cli["guest"]
        lima = Mock()
        with patch.dict(
            send.__globals__,
            lima=lima,
            interactive_terminal=lambda *_: contextlib.nullcontext(),
        ):
            send(
                "pilot", "sudo", "workspace", "repair", interactive=True, no_start=True
            )
        self.assertIn("--start=false", lima.call_args.args)
        self.assertIn("--tty=true", lima.call_args.args)

    def test_open_repair_uses_offline_worker_without_another_model_turn(self):
        self.interactive_text = "completed"
        actions = []

        def guest(*cmd, **kwargs):
            actions.append(cmd[3])
            return self.guest(*cmd, **kwargs)

        with (
            patch.dict(
                self.launch.__globals__,
                guest=guest,
                interactive_setup=lambda: True,
                ingest=Mock(
                    side_effect=[
                        [(".bad", "file", b"bad")],
                        [],
                        [("fixed", "file", b"ok")],
                        [],
                    ]
                ),
            ),
            patch("cell_prompt.ask", side_effect=["n", "y"]),
        ):
            self.launch(self.root, self.cli["parse"]("run pilot -w contracts".split()))
        self.assertEqual(actions.count("repair"), 1)
        self.assertEqual(actions.count("work"), 1)
        self.assertEqual(self.w.files(), {"fixed": b"ok"})
        self.assertIsNone(self.w.pending())

    def test_trace_reserve_blocks_before_boot_and_resume_preserves_history(self):
        import cell_audit as audit

        self.run_turn("saved marker")
        trace = self.w.path / "trace.enc"
        original = trace.read_bytes()
        with (
            patch.object(audit, "MAX_TRACE_LOG", len(original) + 17692),
            patch.dict(self.launch.__globals__, execution_vm=self.fail),
            self.assertRaisesRegex(self.cli["StartupError"], "evidence storage full"),
        ):
            self.run_turn("over cap")
        self.assertIsNone(self.w.pending())
        self.assertEqual(trace.read_bytes(), original)
        self.assertIn("saved marker", self.run_turn("resumed")["model"])
        self.assertTrue(trace.read_bytes().startswith(original))

    def test_outbox_interrupted_after_checkpoint(self):
        with (
            patch.object(
                type(self.w), "save_outbox", side_effect=OSError("private name")
            ),
            self.assertRaisesRegex(
                self.cli["StartupError"], "No reports released"
            ) as error,
        ):
            self.run_turn("completed")
        self.assertNotIn("private name", str(error.exception))
        self.assertIsNone(self.w.pending())
        self.assertEqual(self.w.incomplete_outboxes(), set(self.w.sessions()))
        self.assertEqual(self.w.files(), {"file.txt": b"work marker"})
        self.assertIn("completed", self.run_turn("another")["model"])
        self.assertEqual(len(self.w.incomplete_outboxes()), 1)

    def test_final_commit_waits_for_inflight_autosave(self):
        # A blocked autosave is released only after the client has exited.
        entered, release, final = (
            threading.Event(),
            threading.Event(),
            threading.Event(),
        )
        reports = []

        def report(label):
            reports.append(label)

        def tick(target, limits, markers, w, sid, stamps, done):
            entered.set()
            self.assertTrue(done.wait(3))
            self.assertFalse(final.is_set())
            w.autosave(sid, "work", [("draft", "file", b"older")])
            release.set()
            return set()

        def guest(name, sudo, path, action, *args, **kw):
            if action == "shell":
                self.assertTrue(entered.wait(3))
            if action == "status":
                self.assertTrue(a.stop_event.is_set())
                return Mock(stdout=b"0")

        def ingest(*args, live):
            self.assertTrue(release.is_set())
            final.set()
            return [("new", "file", b"final")] if live == "work" else []

        a = self.cli["parse"](["run", "pilot", "-w", "contracts", "--shell"])
        a.stop_event = threading.Event()
        with (
            patch.dict(
                self.launch.__globals__,
                guest=guest,
                ingest=ingest,
                autosave_tick=tick,
                AUTOSAVE_SECONDS=0.01,
            ),
            patch("resource.setrlimit"),
            patch("cell_inspect.save_reporter", return_value=report),
        ):
            self.assertEqual(self.launch(self.root, a), 0)
        self.assertEqual(reports, ["waiting", None])
        self.assertEqual(self.w.files(), {"new": b"final"})
        self.assertIsNone(self.w.pending())

    def test_first_run_creates_only_requested_workspace(self):
        self.cli["workspace_for"](self.root, self.cfg, create=True)
        self.run_turn("first", label="reading")
        project = self.cli["workspace_for"](self.root, self.cfg, "reading")
        self.assertEqual(len(project.chats()), 1)
        self.run_turn("second", label="reading")
        self.assertEqual(len(project.chats()), 1)
        with self.assertRaisesRegex(ValueError, "unknown workspace"):
            self.run_turn("bad chat", "--chat", "a" * 32, label="missing")
        with self.assertRaisesRegex(ValueError, "unknown workspace"):
            self.cli["workspace_for"](self.root, self.cfg, "missing")

    def test_worker_only_resume_retry_and_private(self):
        self.run_turn("saved conversation")
        before = {cid: self.w.history(cid) for cid in self.w.chats()}
        self.w.set_trust("local")
        calls = []

        def guest(name, sudo, runner, action, *args, **kw):
            calls.append(action)
            if action == "prepare":
                self.assertEqual(set(json.loads(kw["input"])), {"mode", "session"})
            if action == "status":
                return subprocess.CompletedProcess([], 0, b"17\n")

        forbidden = Mock(side_effect=AssertionError("inference path used"))
        with (
            patch.dict(
                self.launch.__globals__,
                guest=guest,
                gateway=forbidden,
                policy=forbidden,
                require_backend=forbidden,
                session_credential=forbidden,
                interactive_setup=lambda: True,
                ingest=Mock(
                    side_effect=[
                        [(".bad-secret", "file", b"x")],
                        [],  # independent final outbox before repair
                        [("ok.txt", "file", b"clean work")],
                        [],
                    ]
                ),
            ),
            patch("resource.setrlimit"),
            patch("cell_prompt.ask", side_effect=["n", "y"]),
            contextlib.redirect_stderr(io.StringIO()) as log,
        ):
            self.assertEqual(
                self.launch(
                    self.root,
                    self.cli["parse"](["run", "pilot", "-w", "contracts", "--shell"]),
                ),
                17,
            )
            self.assertNotIn(".bad-secret", log.getvalue())
            self.assertEqual(calls.count("shell"), 2)
            self.assertEqual(calls.count("prepare"), 1)
            self.assertEqual(calls[-1], "cleanup")
            self.assertEqual(self.w.files(), {"ok.txt": b"clean work"})
            self.assertIsNone(self.w.pending())
            self.assertEqual(
                {cid: self.w.history(cid) for cid in self.w.chats()}, before
            )
            sessions = self.w.sessions()
            calls.clear()
            with patch.dict(
                self.launch.__globals__, workspace_for=forbidden, autosaving=forbidden
            ):
                self.launch(
                    self.root,
                    self.cli["parse"](["run", "pilot", "--incognito", "--shell"]),
                )
            self.assertEqual(calls, ["prepare", "shell", "status", "cleanup"])
            self.assertEqual(self.w.sessions(), sessions)
            self.assertEqual(self.w.files(), {"ok.txt": b"clean work"})

    def test_agentless_interruption_recovers_without_inference(self):
        self.w.begin_run("c" * 32, None)
        self.w.autosave("c" * 32, "work", [("draft", "file", b"retained")])

        def fail(name, sudo, runner, action, *args, **kw):
            if action == "shell":
                raise KeyboardInterrupt

        with (
            patch.dict(
                self.launch.__globals__, guest=fail, policy=self.fail, gateway=self.fail
            ),
            patch("resource.setrlimit"),
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.launch(
                    self.root,
                    self.cli["parse"](["run", "pilot", "-w", "contracts", "--shell"]),
                )
        self.assertIsNone(self.w.pending())
        self.assertEqual(self.w.files(), {"draft": b"retained"})
        self.assertEqual(self.w.chats(), [])

    def test_command_nonzero_preserves_status_and_valid_checkpoint(self):

        def guest(name, sudo, runner, action, *args, **kw):
            if action == "prepare":
                self.assertNotIn("program", json.loads(kw["input"]))
            if action == "exec":
                self.assertTrue(kw["no_start"])
                self.assertEqual(args, ())
            if action == "status":
                return subprocess.CompletedProcess([], 0, b"23\n")

        with (
            patch.dict(self.launch.__globals__, guest=guest, gateway=self.fail),
            patch("resource.setrlimit"),
            patch("stat.S_ISFIFO", return_value=True),
        ):
            result = self.launch(
                self.root,
                self.cli["parse"](["run", "pilot", "-w", "contracts", "--worker-pipe"]),
            )
        self.assertEqual(result, 23)
        self.assertEqual(self.w.files(), {"file.txt": b"work marker"})
        self.assertFalse(self.w.chats())
        self.assertFalse(self.w.pending())

    def test_workspace_prompt_on_stdin(self):
        args = self.cli["parse"](
            ["run", "pilot", "--workspace", "contracts", "--prompt-stdin"]
        )
        with patch("sys.stdin", io.TextIOWrapper(io.BytesIO(b"stdin marker"))):
            self.launch(self.root, args)
        self.assertIn("stdin marker", self.views[-1]["model"])
        self.assertNotIn("request.txt", self.w.inputs())
        self.assertEqual(self.w.inputs()["input.txt"], b"input marker")

    def test_workspace_restriction_checked_before_history_or_vm(self):
        self.w.set_trust("local")
        with patch.dict(
            self.launch.__globals__, verified_history=self.fail, execution_vm=self.fail
        ):
            for options in ([], ["--fresh"]):
                with self.assertRaisesRegex(ValueError, "policy .* blocks"):
                    self.run_turn("blocked", *options)
        self.w.set_trust("attested")
        self.assertIn("allowed", self.run_turn("allowed")["model"])
        self.assertEqual(self.w.trust(), "attested")

    def test_unattested_consent_cannot_override_workspace_lock(self):
        rules = self.cli["cell_providers"].rules("openai/demo", {})
        digest = self.cli["SHA"](self.cli["encode"](rules))
        self.cfg.update(model=rules["model"], remote_digest=digest)
        self.policy = rules
        args = self.cli["parse"](
            [
                "run",
                "pilot",
                "-w",
                "contracts",
                "--allow-unattested",
                "--key-input=pipe",
                "test",
            ]
        )
        approval = self.cli["remote_consent"](args, digest)
        reached = Mock(side_effect=RuntimeError("gateway reached"))
        with patch.dict(
            self.launch.__globals__,
            read_key_frame=lambda: approval + " test-only",
            gateway=reached,
            verified_history=lambda *_: b"",
        ):
            self.w.set_trust("attested,local")
            with self.assertRaisesRegex(ValueError, "policy .* blocks"):
                self.launch(self.root, args)
            reached.assert_not_called()
            self.w.set_trust("configured")
            with self.assertRaisesRegex(RuntimeError, "gateway reached"):
                self.launch(self.root, args)
            self.assertEqual(reached.call_args.kwargs["approved_route"], digest)

    def test_live_probe_excludes_saved_state_and_requires_both_turns(self):
        self.policy["requests"] = 2
        args = self.cli["parse"](["test-inference", "pilot"])
        self.assertIsNone(args.policy.workspace)
        self.assertEqual(args.policy.mode, "incognito")
        self.assertFalse(args.policy.receipts or args.policy.save_out)
        other = self.cli["parse"](["test-inference", "pilot", "--model", "kimi"])
        self.assertEqual(other.trial_model, self.cli["cell_assurance"].KIMI)
        guest = Mock()
        gateway = Mock(return_value=contextlib.nullcontext(("a" * 64, "ca")))
        with (
            patch.dict(self.launch.__globals__, gateway=gateway, guest=guest),
            patch("resource.setrlimit"),
            patch("sys.stdin", None),
        ):
            self.launch(self.root, args)
        self.assertEqual(
            [c.args[3] for c in guest.call_args_list], ["prepare", "probe", "cleanup"]
        )
        self.assertIsNone(gateway.call_args.kwargs["history"])
        self.assertTrue(gateway.call_args.kwargs["private"])
        self.assertEqual(gateway.call_args.kwargs["mode"], "probe")
        self.assertTrue(gateway.call_args.kwargs["require_response"])
        self.assertFalse(self.w.sessions())
        self.assertFalse((self.root / "receipts").exists())

    def test_local_probe_rejects_near_and_exercises_both_turns(self):
        args = self.cli["parse"](["test", "inference", "pilot", "--local-only"])
        guest = Mock()
        gateway = Mock(return_value=contextlib.nullcontext(("a" * 64, "ca")))
        local = self.cli["cell_local"]
        rules = dict(requests=500, model=local.MODEL, profile="local")
        with (
            patch.dict(self.launch.__globals__, gateway=gateway, guest=guest),
            patch.object(local, "policy", return_value=rules),
            patch("resource.setrlimit"),
        ):
            with self.assertRaises(self.cli["ModelSetupError"]):
                self.launch(self.root, args)
            gateway.assert_not_called()
            self.cfg.update(
                model=local.MODEL,
                local_digest=self.cli["SHA"](self.cli["encode"](rules)),
            )
            self.launch(self.root, args)
        self.assertEqual(
            [c.args[3] for c in guest.call_args_list], ["prepare", "probe", "cleanup"]
        )
        self.assertTrue(gateway.call_args.kwargs["require_response"])
        self.assertIsNone(gateway.call_args.kwargs["history"])
        self.assertFalse(self.w.sessions())

    def test_folio_preview_reads_sealed_outbox_and_requires_teardown(self):
        sid = "a" * 32
        data = b"%PDF-1.4 fixture"
        output = self.cli["cell_output"]
        self.w.checkpoint({"notes": b"kept"}, None, None, sid)
        self.w.save_outbox(
            sid,
            [
                (
                    "book.pdf",
                    "file",
                    0o600,
                    len(data),
                    0,
                    "application/pdf",
                    output.SHA(data),
                    None,
                    data,
                )
            ],
        )
        self.cfg["workbench"] = "c" * 64
        args = self.cli["parse"](
            "output save pilot book.pdf -w contracts -o new".split()
        )

        def guest(*cmd, **kwargs):
            if "preview" in cmd:
                self.assertEqual(kwargs["input"], data)
                return Mock(stdout=bytes(output.PIXELS))
            if "cleanup" in cmd and fail:
                raise ValueError("cleanup failed")

        watchdog = self.cli["cell_watchdog"]
        with (
            patch.object(self.cli["cell_workbench"], "family", return_value="folio"),
            patch.dict(self.launch.__globals__, guest=guest),
            patch.object(watchdog, "guard", return_value=contextlib.nullcontext()),
            patch.object(watchdog, "lease"),
            patch.object(watchdog, "end_lease"),
        ):
            fail = True
            with self.assertRaisesRegex(ValueError, "cleanup failed"):
                self.cli["review_output"](self.root, self.cfg, args, 3)
            fail = False
            raw = self.cli["review_output"](self.root, self.cfg, args, 3)
            self.assertEqual(output.unpack(raw, True)[-1], data)
            self.assertEqual(self.w.files(), {"notes": b"kept"})
            self.assertEqual(output.select(self.w, sid, [])[1]["book.pdf"], data)
            for path in self.w.path.rglob("*"):
                if path.is_file():
                    self.assertNotIn(data, path.read_bytes())

    def review(self, *, report=True, invalid_work=False, cleanup_error=False):
        def guest(name, sudo, *args, **kw):
            if cleanup_error and "cleanup" in args:
                raise ValueError("cleanup failed")
            if "collect" in args and "work" in args:
                entries = {"notes.txt": b"new notes"}
                if invalid_work:
                    entries[".hidden"] = b"forbidden"
            elif "collect" in args and "out" in args:
                entries = {"report.md": b"result"} if report else {}
            else:
                return self.guest(name, sudo, *args, **kw)
            with tarfile.open(
                mode="w|", fileobj=kw["stdout"], format=tarfile.USTAR_FORMAT
            ) as archive:
                root = tarfile.TarInfo("out")
                root.type = tarfile.DIRTYPE
                archive.addfile(root)
                for path, data in entries.items():
                    entry = tarfile.TarInfo("out/" + path)
                    entry.size = len(data)
                    archive.addfile(entry, io.BytesIO(data))

        raw = io.BytesIO(b"review marker")
        args = self.cli["parse"](
            ["run", "pilot", "--prompt-stdin", "--workspace", "contracts"]
        )
        with (
            patch.dict(
                self.launch.__globals__,
                gateway=self.gateway,
                guest=guest,
                ingest=self.cli["ingest"],
                profile=lambda: [],
            ),
            patch("sys.stdin", io.TextIOWrapper(io.BytesIO(raw.getvalue()))),
        ):
            return self.launch(self.root, args)

    def test_output_skips_empty_outboxes_and_requires_selection_across_drafts(self):
        self.review()
        first = self.w.sessions()[-1]
        self.run_turn("empty session")
        empty = self.w.sessions()[-1]

        def output(command):
            args = self.cli["parse"](("output " + command + " -w contracts").split())
            return self.cli["review_output"](self.root, self.cfg, args, 0)

        self.assertEqual(
            json.loads(output("ls pilot")), [first, [["report.md", 6]], ["empty"]]
        )
        with self.assertRaisesRegex(ValueError, "empty outbox"):
            output("ls pilot --session " + empty)
        packet = output("preview pilot report.md")
        self.assertEqual(
            self.cli["cell_output"].unpack_text("report.md", packet)[0], first
        )

        with self.assertRaisesRegex(ValueError, "reserved work path"):
            self.review(invalid_work=True)
        draft = self.w.sessions()[-1]
        self.assertEqual(
            json.loads(output("ls pilot")),
            [first, [["report.md", 6]], ["draft", "empty"]],
        )
        self.assertEqual(json.loads(output("ls pilot --draft"))[0], draft)
        for action in ("save pilot report.md -o new", "preview pilot report.md"):
            with self.assertRaisesRegex(ValueError, "--draft.*--session " + first):
                output(action)
            self.assertEqual(output(action + " --session " + first), packet)
            recovered = output(action + " --draft")
            self.assertEqual(
                self.cli["cell_output"].unpack_text("report.md", recovered)[0], draft
            )
        self.w.checkpoint({}, None, None, "4" * 32)
        self.assertIn("incomplete", json.loads(output("ls pilot"))[2])
        with self.assertRaisesRegex(ValueError, "without a confirmed outbox"):
            output("save pilot report.md -o new")

    def test_export_matches_list_across_empty_and_chat_only_sessions(self):
        self.review()
        first = self.w.sessions()[-1]
        self.run_turn("empty session")
        empty = self.w.sessions()[-1]
        (self.root / "config.json").write_text("{}")

        def export(*extra):
            args = self.cli["parse"](
                [
                    "data",
                    "export",
                    "pilot",
                    "-w",
                    "contracts",
                    "--deliverables-only",
                    *extra,
                ]
            )
            with (
                patch.dict(self.launch.__globals__, approve_access=Mock()),
                contextlib.redirect_stdout(io.StringIO()) as result,
            ):
                self.cli["export"](self.root, args)
            return json.loads(result.getvalue().splitlines()[-1])

        self.assertEqual(export()["session"], first)
        with self.assertRaisesRegex(ValueError, "no saved outbox"):
            export("--session", empty)
        self.w.checkpoint_chat("b" * 32, b'[["user","hello"]]', "c" * 32)
        self.assertEqual(export()["session"], first)
        with self.assertRaisesRegex(ValueError, "chat only"):
            export("--session", "c" * 32)
        with self.assertRaisesRegex(ValueError, "reserved work path"):
            self.review(invalid_work=True)
        draft = self.w.sessions()[-1]
        with self.assertRaisesRegex(ValueError, "--session " + first):
            export()
        self.assertEqual(export("--session", draft)["session"], draft)
        self.w.checkpoint({}, None, None, "4" * 32)
        with self.assertRaisesRegex(ValueError, "--session " + first):
            export()
        self.assertEqual(export("--session", first)["session"], first)

    def test_empty_outbox_preserves_verified_chat_and_files(self):
        self.assertIsNone(self.review(report=False))
        self.assertEqual(self.w.files(), {"notes.txt": b"new notes"})
        self.assertEqual(len(self.w.sessions()), 1)
        self.assertFalse((self.root / "export").exists())
        self.assertIn("review marker", self.run_turn("resume")["model"])

    def test_rejected_work_preserves_verified_chat_and_previous_files(self):
        self.run_turn("first")
        before = self.w.files()
        with self.assertRaisesRegex(ValueError, "reserved work path"):
            self.review(invalid_work=True)
        self.assertEqual(self.w.files(), before)
        self.assertFalse((self.root / "export").exists())
        sid = self.w.sessions()[-1]
        self.assertIn(sid, self.w.draft_sessions())
        args = self.cli["parse"](
            "output save pilot report.md -w contracts --draft -o released".split()
        )
        with patch.dict(
            self.launch.__globals__,
            execution_vm=Mock(side_effect=AssertionError("unexpected VM")),
        ):
            data = self.cli["review_output"](self.root, self.cfg, args, 0)
        self.assertEqual(
            self.cli["cell_output"].unpack_text("report.md", data)[-1], b"result"
        )
        self.assertIn("review marker", self.run_turn("resume")["model"])

    def test_cleanup_failure_prevents_release_but_keeps_verified_checkpoint(self):
        with self.assertRaisesRegex(ValueError, "cleanup failed"):
            self.review(cleanup_error=True)
        self.assertFalse((self.root / "export").exists())
        self.assertEqual(self.w.files(), {"notes.txt": b"new notes"})
        self.assertIn("review marker", self.run_turn("resume")["model"])

    def test_normal_exit_with_pending_auxiliary_call_keeps_chat(self):
        real = self.cli["run_client"]

        def finish(*args):
            real(*args)
            # Simulate a gateway dying after its signed start, before completion.
            with patch("subprocess.run", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    self.turn(
                        self.cli["encode"](
                            dict(
                                model="default",
                                messages=[dict(role="user", content="pending marker")],
                            )
                        )
                    )

        with patch.dict(self.launch.__globals__, run_client=finish):
            self.run_turn("completed marker")
        history = self.w.history(self.w.chats()[0])
        self.assertIn(b"completed marker", history)
        self.assertNotIn(b"pending marker", history)
        pub = self.cli["load_pem_public_key"](
            (self.keys / "pilot.audit.pub").read_bytes()
        )
        status = self.cli["cell_recovery"].assess(
            self.w, pub, self.policy, self.cli["workspace_scope"](self.cfg, self.w)
        )
        self.assertTrue(status["healthy"])
        self.assertFalse(status["strict_history"])
        self.assertEqual(status["history"], "incomplete")
        self.assertEqual(status["incomplete"], 1)
        self.assertIn("completed marker", self.run_turn("resume")["model"])

    def test_offline_recover_preserves_files_and_never_duplicates(self):
        self.run_turn("previous")
        before = self.w.files()
        previous = self.w.chats()[0]
        original = self.w.history(previous)
        with patch.dict(
            self.launch.__globals__, save_work=Mock(side_effect=KeyboardInterrupt)
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.run_turn("completed marker")
        self.assertEqual(self.w.chats(), [previous])
        args = self.cli["parse"](
            ["workspace", "chats", "pilot", "contracts", "--recover"]
        )
        self.assertTrue(args.recover)
        with (
            patch.dict(
                self.launch.__globals__,
                CELLS=self.root.parent,
                guest=Mock(side_effect=AssertionError("guest touched")),
            ),
            contextlib.redirect_stdout(io.StringIO()) as output,
            contextlib.redirect_stderr(io.StringIO()) as notices,
        ):
            self.cli["dispatch"](args)
            self.cli["dispatch"](args)
        self.assertEqual(len(self.w.chats()), 2)
        self.assertEqual(output.getvalue().splitlines(), self.w.chats() * 2)
        self.assertIn("Recovered a separate chat", notices.getvalue())
        self.assertIn("No unsaved completed turns", notices.getvalue())
        self.assertNotIn("completed marker", notices.getvalue())
        latest = self.w.history(self.w.chats()[0])
        self.assertIn(b"completed marker", latest)
        self.assertNotIn(b"previous", latest)
        self.assertEqual(self.w.history(previous), original)
        self.assertEqual(self.w.files(), before)
        self.assertEqual(len(self.w.chat_only_sessions()), 1)
        self.assertFalse(self.other.chats())
        self.assertIn("completed marker", self.run_turn("resume")["model"])

    def test_process_exit_mid_audit_recovers_files_and_chat_on_listing(self):
        self.run_turn("before crash")
        (chat,) = self.w.chats()
        # Leave a real workspace transaction and partial signed response on
        # disk. No context manager or exit callback in the child gets to run.
        code = """
import os, sys, json, runpy
from pathlib import Path
from unittest.mock import patch
repo, home, cfg, policy, chat = sys.argv[1:]
sys.path.insert(0, str(Path(repo) / "tests"))
from test_mode_flow import ModeFlow
t = ModeFlow()
t.root, t.keys = Path(home) / "pilot", Path(home) / "keys"
t.cfg, t.policy = json.loads(cfg), json.loads(policy)
t.cli = runpy.run_path(str(Path(repo) / "bin/cell"))
t.turn = runpy.run_path(str(Path(repo) / "egress-policy.py"))["turn"]
t.provider = t.cli["Ed25519PrivateKey"].generate()
t.views = []
w = t.cli["Workspace"](t.root, t.keys, t.cfg["generation"], "contracts")
run = "9" * 32
w.begin_run(run, chat)
w.autosave(run, "work", [("notes.txt", "file", b"survived process exit")])
import cell_audit
append = cell_audit._append_line
def interrupt(path, record):
    if path.name == "host-audit.jsonl" and b'provider_tee' in record:
        with path.open("ab") as f:
            f.write(record[:25])
        os._exit(73)
    append(path, record)
with t.gateway(t.root, t.cfg, t.policy, workspace=w, history=w.history(chat),
               run_id=run, private=False, receipts=False, require_response=False,
               mode="resume", save_out=False), patch("subprocess.run", t.worker), patch.object(cell_audit, "_append_line", interrupt):
    t.guest("pilot", "sudo", "", "work", "interrupted response marker")
"""
        with subprocess.Popen(
            [
                sys.executable,
                "-IB",
                "-c",
                code,
                ROOT,
                self.root.parent,
                json.dumps(self.cfg),
                json.dumps(self.policy),
                chat,
            ]
        ) as child:
            self.assertEqual(child.wait(timeout=10), 73)
        intent = self.w.path / "pending-audit"
        self.assertTrue(intent.exists())
        self.assertNotIn(b"interrupted response marker", intent.read_bytes())
        args = self.cli["parse"](["workspace", "chats", "pilot", "contracts", "--ids"])
        with (
            patch.dict(self.launch.__globals__, CELLS=self.root.parent),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.cli["dispatch"](args)
            self.cli["dispatch"](args)
        self.assertEqual(output.getvalue().splitlines(), [chat, chat])
        self.assertFalse(intent.exists())
        self.assertIsNone(self.w.pending())
        self.assertEqual(self.w.files(), {"notes.txt": b"survived process exit"})
        self.assertEqual(self.w.history(chat).count(b"interrupted response marker"), 1)
        self.assertEqual(len(self.w.sessions()), 2)

    def test_next_launch_recovers_signed_turn_once_in_original_chat(self):
        self.run_turn("first marker")
        (chat,) = self.w.chats()
        with (
            patch.dict(
                self.launch.__globals__, save_work=Mock(side_effect=KeyboardInterrupt)
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_turn("lost marker")
        pending = self.w.pending()
        self.assertEqual(pending["chat"], chat)
        resumed = self.run_turn("next marker")
        self.assertEqual(resumed["model"].count("lost marker"), 1)
        self.assertIn("first marker", resumed["model"])
        self.assertEqual(self.w.chats(), [chat])
        self.assertIsNone(self.w.pending())
        self.assertEqual(self.w.sessions().count(pending["session"]), 1)
        self.assertEqual(len(self.w.sessions()), 3)

    def test_autosave_reasons_and_retry_are_independent_and_private(self):
        tick = self.cli["autosave_tick"]
        session = "b" * 32
        self.w.begin_run(session, None)
        stamps = {}

        def check():
            return tick(self.root, None, [], self.w, session, stamps, threading.Event())

        guest = Mock(return_value=Mock(stdout=b"a" * 64))
        ingest = Mock()
        with patch.dict(self.launch.__globals__, guest=guest, ingest=ingest):
            ingest.side_effect = [[(".private-filename", "file", b"sensitive")], []]
            self.assertEqual(check(), {"work": "reserved"})
            self.assertEqual(stamps, {"out": "a" * 64})
            ingest.side_effect = [[("build", "file", 0o755, b"data")]]
            self.assertEqual(check(), {"work": "executable"})
            ingest.side_effect = self.cli["IngestRejected"](81)
            self.assertEqual(check(), {"work": "protected"})
            ingest.side_effect = subprocess.TimeoutExpired("private", 15)
            self.assertEqual(check(), {"work": "transfer_timeout"})
            guest.side_effect = [
                subprocess.CalledProcessError(72, "private"),
                subprocess.TimeoutExpired("private", 5),
            ]
            self.assertEqual(check(), {"work": "unsupported", "out": "scan_timeout"})
            guest.side_effect = None
            ingest.side_effect = [[("ok", "file", b"ok")]]
            self.assertEqual(check(), {})
            self.assertEqual(stamps, {"work": "a" * 64, "out": "a" * 64})
            self.assertEqual(check(), {})

    def test_timer_survives_client_interrupt_with_encrypted_draft(self):
        # Exercise the real guest walker, decoder subprocess, timer, host
        # encryption and signed model trace. Only the VM transport is local.
        directory = self.root.parent / "guest"
        for kind in ("work", "out"):
            (directory / kind).mkdir(parents=True)
        (directory / "autosave").touch()
        (directory / "work/notes.txt").write_bytes(b"last stable notes")
        (directory / "out/report.md").write_bytes(b"unreleased marker")
        capture = runpy.run_path(str(ROOT / "templates/runner.py"))["autosave"]
        capture.__globals__.update(WORK=directory, drop_privileges=lambda _: None)
        saved = threading.Event()
        requests = []

        def guest(name, sudo, path, action, *args, **kw):
            if action != "autosave":
                return self.guest(name, sudo, path, action, *args, **kw)
            self.assertTrue(kw["no_start"])
            if len(args) == 1:
                buf = io.BytesIO()
                capture(None, args[0], None, buf)
                if args[0] == "out" and requests == ["work", "out"]:
                    saved.set()
                return Mock(stdout=buf.getvalue())
            requests.append(args[0])
            capture(None, *args, kw["stdout"])

        def interrupt(*args):
            self.cli["run_client"](*args)
            self.assertTrue(saved.wait(5))
            raise KeyboardInterrupt

        with (
            patch.dict(
                self.launch.__globals__,
                guest=guest,
                run_client=interrupt,
                ingest=self.cli["ingest"],
                profile=lambda: [],
                AUTOSAVE_SECONDS=0.02,
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_turn("before interruption")
        self.assertEqual(requests, ["work", "out"])
        self.assertIsNone(self.w.pending())
        self.assertEqual(self.w.files(), {"notes.txt": b"last stable notes"})
        self.assertIn(b"before interruption", self.w.history(self.w.chats()[0]))
        (run_id,) = self.w.sessions()
        self.assertEqual(self.w.draft_sessions(), {run_id})
        self.assertFalse((self.root / "export").exists())
        for path in self.w.path.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"unreleased marker", path.read_bytes())
                self.assertNotIn(b"last stable notes", path.read_bytes())
        (self.root / "config.json").write_text("{}")
        for extra in (["--deliverables-only"], ["--session", run_id]):
            args = self.cli["parse"](
                ["data", "export", "pilot", "--workspace", "contracts", *extra]
            )
            with self.assertRaisesRegex(ValueError, "Interrupted draft"):
                self.cli["export"](self.root, args)
        self.assertEqual(self.w.outbox(run_id, args, [])[0][-1], b"unreleased marker")

    def test_recommended_recovery_reconciles_journal_without_active_session(self):
        import cell_audit as audit

        journals = []
        finish = audit._finish_append

        def remember(root):
            journals.append((root / audit.PENDING).read_bytes())
            finish(root)

        with patch.object(audit, "_finish_append", remember):
            self.run_turn("completed")
        index = self.w._index()
        self.assertIsNone(self.w.pending())
        journal = self.w.path / audit.PENDING
        journal.write_bytes(journals[-1])  # Simulate a lost unlink.

        def call(cmd, *, failed=False):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                args = self.cli["parse"](cmd.split())
                if failed:
                    with self.assertRaises(SystemExit) as exc:
                        self.cli["dispatch"](args)
                    self.assertEqual(exc.exception.code, 1)
                else:
                    self.cli["dispatch"](args)
            return output.getvalue()

        with patch.dict(
            self.launch.__globals__,
            CELLS=self.root.parent,
            policy_path=lambda *_: self.w.path / "head.json",
        ):
            check = "workspace recovery pilot contracts --json"
            health = json.loads(call(check, failed=True))
            self.assertEqual(health["audit"], "unfinished append")
            command = health["resume"].removeprefix("cell ")
            call(command)
            self.assertFalse(journal.exists())
            self.assertTrue(json.loads(call(check))["healthy"])
            call(command)
            self.assertEqual(self.w._index(), index)

    def test_offline_recovery_rejects_tampering(self):
        with patch.dict(
            self.launch.__globals__, save_work=Mock(side_effect=KeyboardInterrupt)
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.run_turn("private marker")
        path = self.w.path / "host-audit.jsonl"
        path.write_bytes(path.read_bytes().replace(b'"seq":1', b'"seq":9'))
        with self.assertRaises(ValueError):
            self.cli["recover_workspace_chat"](self.root, self.cfg, self.w)
        self.assertIsNotNone(self.w.pending())
        self.assertFalse(self.w.chats())

    def test_delete_one_chat_confirm_cancel_and_resume(self):
        self.run_turn("keep marker")
        self.run_turn("forget marker", "--fresh")
        remove, keep = self.w.chats()
        history = self.w.history(keep)
        files = self.w.files()
        sessions = self.w.sessions()
        trace = (self.w.path / "trace.enc").read_bytes()

        def delete(selector, answer):
            args = self.cli["parse"](
                ["workspace", "chats", "pilot", "contracts", "--delete", selector]
            )
            with patch("sys.stdin", io.StringIO(answer)):
                self.cli["dispatch"](args)

        with (
            patch.dict(
                self.launch.__globals__,
                CELLS=self.root.parent,
                guest=Mock(side_effect=AssertionError("guest touched")),
                interactive_setup=lambda: True,
            ),
            contextlib.redirect_stderr(io.StringIO()) as notices,
        ):
            with self.assertRaises(SystemExit):
                delete("2", "\n")
            self.assertEqual(self.w.chats(), [remove, keep])
            with self.assertRaises(ValueError):
                delete("3", "delete 3\n")
            delete(remove, "delete 2\n")
            self.cli["recover_workspace_chat"](self.root, self.cfg, self.w)
        self.assertNotIn("forget marker", notices.getvalue())
        self.assertEqual(self.w.chats(), [keep])
        self.assertEqual(self.w.history(keep), history)
        self.assertEqual(self.w.sessions(), sessions)
        self.assertEqual(self.w.files(), files)
        self.assertEqual((self.w.path / "trace.enc").read_bytes(), trace)
        self.assertNotIn("forget marker", self.run_turn("continue")["model"])
        self.run_turn("new", "--fresh")
        self.assertEqual([n for _, n, _ in self.w.chat_rows()], [3, 1])

    def test_offline_view_selects_chat_without_boot_or_stdout(self):
        self.run_turn("book one")
        first = self.w.chats()[0]
        self.run_turn("book two", "--fresh")
        latest = self.w.chats()[0]
        args = ["workspace", "chats", "pilot", "contracts", "--view"]
        with (
            patch.dict(
                self.launch.__globals__,
                CELLS=self.root.parent,
                terminal_input=lambda: 20,
                interactive_terminal=lambda fd: contextlib.nullcontext(),
                guest=Mock(side_effect=AssertionError("guest touched")),
            ),
            patch.object(self.cli["cell_transcript"], "require_terminal"),
            patch.object(self.cli["cell_transcript"], "show") as show,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.cli["dispatch"](self.cli["parse"](args))
            show.assert_called_once_with(20, self.w.history(latest))
            self.cli["dispatch"](self.cli["parse"]([*args, "1"]))
            show.assert_called_with(20, self.w.history(first))
            self.cli["dispatch"](self.cli["parse"]([*args, first]))
            show.assert_called_with(20, self.w.history(first))
            with self.assertRaisesRegex(ValueError, "Unknown workspace chat"):
                self.cli["dispatch"](self.cli["parse"]([*args, "0" * 32]))
        self.assertEqual(self.w.chats(), [latest, first])
        self.assertEqual(output.getvalue(), "")

    def test_interrupted_client_recovers_only_completed_normal_chat(self):
        self.run_turn("initial marker")
        prior = self.w.files()
        real = self.cli["run_client"]

        def interrupt(*args):
            real(*args)
            raise KeyboardInterrupt

        with patch.dict(self.launch.__globals__, run_client=interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.run_turn("completed marker")
        self.assertEqual(self.w.files(), prior)
        self.assertEqual(len(self.w.sessions()), 2)
        self.assertFalse((self.root / "export").exists())
        (self.root / "config.json").write_text("{}")
        for extra in ([], ["--session", self.w.sessions()[-1]]):
            args = self.cli["parse"](
                [
                    "data",
                    "export",
                    "pilot",
                    "--workspace",
                    "contracts",
                    "--deliverables-only",
                    *extra,
                ]
            )
            with patch.dict(
                self.launch.__globals__,
                state=Mock(side_effect=AssertionError("VM accessed")),
            ):
                with self.assertRaisesRegex(ValueError, "chat only"):
                    self.cli["export"](self.root, args)
        resumed = self.run_turn("continue")
        self.assertIn("initial marker", resumed["model"])
        self.assertIn("completed marker", resumed["model"])

    def test_private_interrupt_never_checkpoints(self):
        real = self.cli["run_client"]

        def stop(*args):
            real(*args)
            raise SystemExit(1)

        self.interactive_text = "private marker"
        with (
            patch.dict(
                self.launch.__globals__,
                run_client=stop,
                autosaving=Mock(side_effect=AssertionError("private autosave")),
            ),
            patch("resource.setrlimit"),
            self.assertRaises(SystemExit),
        ):
            self.launch(self.root, self.cli["parse"](["run", "pilot", "--incognito"]))
        self.assertFalse(self.w.chats())
        self.assertFalse(self.w.sessions())
        self.assertFalse((self.root / "receipts").exists())

    def test_interrupted_chat_cannot_recover_from_damaged_trace(self):
        real = self.cli["run_client"]

        def interrupt(*args):
            real(*args)
            (self.w.path / "trace.enc").write_bytes(b"")
            raise KeyboardInterrupt

        with patch.dict(self.launch.__globals__, run_client=interrupt):
            with self.assertRaisesRegex(ValueError, "incomplete audit"):
                self.run_turn("must not be restored")
        self.assertFalse(self.w.chats())
        self.assertFalse(self.w.sessions())

    def test_numbers_follow_the_chat_when_resume_order_changes(self):
        self.run_turn("first marker")
        older = self.w.chats()[0]
        self.run_turn("second marker", "--fresh")
        newer = self.w.chats()[0]
        self.assertEqual(self.w.select_chat("1"), older)
        self.assertEqual(self.w.select_chat("2"), newer)
        selected = self.run_turn("continue", "--chat", "1")
        self.assertIn("first marker", selected["model"])
        self.assertNotIn("second marker", selected["model"])
        self.assertEqual(self.w.chats(), [older, newer])
        self.assertEqual(self.w.select_chat("2"), newer)
        with self.assertRaisesRegex(ValueError, "Unknown workspace chat"):
            self.run_turn("missing", "--chat", "3")

    def test_workspace_typo_does_not_create_on_batch_input(self):
        self.cli["workspace_for"](self.root, self.cfg, create=True)
        with patch.dict(self.launch.__globals__, interactive_setup=lambda: False):
            with self.assertRaisesRegex(ValueError, "Did you mean contracts"):
                self.run_turn("hello", label="contracs")
        with self.assertRaisesRegex(ValueError, "unknown workspace"):
            self.cli["workspace_for"](self.root, self.cfg, "contracs")

    def test_continuity(self):
        first = self.run_turn("chat marker")
        self.assertNotIn("restore", first)
        chat = self.w.chats()[0]
        resumed = self.run_turn("second")
        self.assertIn("chat marker", resumed["model"])
        self.assertIn("tool result", resumed["model"])
        self.assertIn(b"reply", resumed["history"])
        fresh = self.run_turn("new marker", "--fresh")
        self.assertIn(b"work marker", fresh["restore"])
        self.assertIn(b"input marker", fresh["receive"])
        self.assertNotIn("history", fresh)
        self.assertNotIn("chat marker", fresh["model"])
        self.assertEqual(len(self.w.chats()), 2)
        sibling = self.run_turn("sibling", label="finance")
        self.assertEqual(set(sibling), {"model"})
        self.assertNotIn("marker", sibling["model"])
        with self.assertRaisesRegex(ValueError, "unknown workspace chat"):
            self.run_turn("no", "--chat", chat, label="finance")
        explicit = self.run_turn("old", "--chat", chat)
        self.assertIn("chat marker", explicit["model"])
        self.assertNotIn("new marker", explicit["model"])
        self.assertEqual(self.w.chats()[0], chat)
        for path in self.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(b" marker", path.read_bytes())

    def test_existing_files_only_cell_resumes_new_chats(self):
        self.cfg["pilot_chat"] = False
        first = self.run_turn("chat marker")
        self.assertNotIn("history", first)
        next_view = self.run_turn("next")
        self.assertIn(b"work marker", next_view["restore"])
        self.assertIn("chat marker", next_view["model"])
        self.assertEqual(len(self.w.chats()), 1)
        fresh = self.run_turn("fresh marker", "--fresh")
        self.assertNotIn("chat marker", fresh["model"])
        self.assertIn(b"work marker", fresh["restore"])
        following = self.run_turn("follow up")
        self.assertIn("fresh marker", following["model"])
        self.assertNotIn("chat marker", following["model"])

    def test_blocked_turn_saves_files_without_overwriting_chat(self):
        self.run_turn("good marker")
        chat = self.w.chats()[0]
        previous = self.w.history(chat)
        messages = io.StringIO()

        def rejected(*args, **kwargs):
            try:
                self.turn(
                    self.cli["encode"](
                        dict(
                            model="default",
                            messages=[dict(role="user", content="unverified marker")],
                        )
                    )
                )
            except RuntimeError:
                return
            self.fail("expected provider failure")

        with (
            patch.dict(
                self.launch.__globals__,
                run_client=rejected,
                ingest=lambda *a, **k: (
                    [] if k["live"] == "out" else [("file.txt", "file", b"updated")]
                ),
            ),
            patch("subprocess.run", side_effect=RuntimeError("attestation")),
            contextlib.redirect_stderr(messages),
        ):
            self.run_turn("rejected")
        self.assertEqual(self.w.history(chat), previous)
        self.assertEqual(self.w.files()["file.txt"], b"updated")
        self.assertIn("failed", messages.getvalue())
        resumed = self.run_turn("again")
        self.assertIn("good marker", resumed["model"])
        self.assertNotIn("unverified marker", resumed["model"])

    def test_renewal_feeds_next_turn_and_only_normal_session_saves_cache(self):
        async def exercise(private):
            policy = dict(self.policy, requests=5, profile="locked-v2")
            ns = self.turn.__globals__
            with self.gateway(
                self.root,
                self.cfg,
                policy,
                workspace=None if private else self.w,
                history=None,
                run_id=uuid.uuid4().hex,
                private=private,
                receipts=False,
                require_response=False,
                mode="fresh",
                save_out=False,
            ):
                state = ns["STATE"]
                cache = Path(state["root"]) / "state/evidence.json"
                self.turn(b'{"model":"default","messages":[]}')
                previous = None if private else cache.read_bytes()
                old = state["_evidence"]
                fresh = dict(old, renewal="fixture")
                old["at"] -= 49000
                gateway = ns["Gateway"]()
                gateway.last_evidence = old["at"]
                with patch.dict(ns, renew=lambda policy: fresh):
                    gateway.schedule_renewal()
                    await asyncio.wait_for(gateway.renewal_task, 1)
                self.assertEqual(gateway.renewal, "ready")
                self.assertEqual(
                    cache.read_bytes() if cache.exists() else None, previous
                )

                def consume(cmd, *, input, **kwargs):
                    self.assertEqual(json.loads(input)["cached"], fresh)
                    result = json.loads(self.worker(cmd, input=input).stdout)
                    return Mock(
                        stdout=json.dumps(dict(result, evidence=fresh)).encode()
                    )

                with patch("subprocess.run", consume):
                    self.turn(b'{"model":"default","messages":[]}')
                if private:
                    self.assertFalse(cache.exists())
                else:
                    self.assertIn(b'"renewal":"fixture"', cache.read_bytes())
                    self.assertNotIn("_renewed", state)

        for private in (True, False):
            asyncio.run(exercise(private))

    def test_modified_evidence_blocks_reopen(self):
        self.run_turn("first")
        (self.w.path / "trace.enc").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "incomplete audit"):
            self.run_turn("second")
        self.assertEqual(len(self.views), 1)

    def test_interactive_and_batch_share_context_but_incognito_skips_it(self):
        def interactive(text, *options):
            self.interactive_text = text
            with patch("resource.setrlimit"):
                self.launch(self.root, self.cli["parse"](["run", "pilot", *options]))
            return self.views[-1]

        interactive("saved first", "--workspace", "contracts")
        self.assertIn("saved first", self.run_turn("saved second")["model"])
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        private = interactive("private turn", "--incognito")
        self.assertEqual(set(private), {"model"})
        self.assertNotIn("saved first", private["model"])
        self.assertIn("private turn", private["model"])
        self.assertFalse((self.root / "receipts").exists())
        self.assertEqual(
            before, {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        )
        with (
            patch.object(self.cli["cell_transcript"], "show") as show,
            contextlib.redirect_stderr(io.StringIO()) as notices,
        ):
            resumed = interactive("back", "--workspace", "contracts")
        show.assert_not_called()
        self.assertNotIn("saved second", notices.getvalue())
        self.assertIn("saved second", resumed["model"])
        self.assertIn(b"saved second", resumed["open-transcript"])
        self.assertNotIn(b"tool result", resumed["open-transcript"])
        self.assertNotIn(b"private turn", resumed["open-transcript"])
        direct = interactive(
            "continue", "--workspace", "contracts", "--chat", self.w.chats()[0]
        )
        self.assertIn(b"saved second", direct["open-transcript"])
        batch = self.run_turn("batch", "--chat", self.w.chats()[0])
        self.assertNotIn("open-transcript", batch)
        self.assertNotIn("private turn", resumed["model"])
        self.assertEqual(len(self.w.chats()), 1)

    def exercise_picker(self, interrupted):
        self.run_turn("one")
        (first,) = self.w.chats()
        self.run_turn("two", "--fresh")
        second = self.w.chats()[0]
        self.run_turn("other workspace", label="finance")
        before = self.other.chats()

        def guest(name, sudo, path, action, *args, **kwargs):
            if action != "work":
                return self.guest(name, sudo, path, action, *args, **kwargs)
            raw = self.view["open-transcript"][64:]
            self.assertNotIn(b"other workspace", raw)
            self.assertNotIn(first.encode(), raw)
            self.assertNotIn(second.encode(), raw)
            self.assertNotIn("history", self.view)
            doc = json.loads(raw)
            self.assertEqual(len(doc["sessions"]), 2)
            b = doc["opening"]
            (a,) = [
                item["info"]["id"]
                for item in doc["sessions"]
                if item["info"]["id"] != b
            ]
            new = "ses_" + "Z" * 26

            def ask(sid, text, *, title=False):
                msgs = [dict(role="user", content=text)]
                if title:
                    msgs.insert(
                        0,
                        dict(
                            role="system",
                            content="You name conversations so the user can find them",
                        ),
                    )
                self.turn(
                    self.cli["encode"](
                        dict(_session=sid, model="default", messages=msgs)
                    )
                )
                model = self.view["model"]
                self.assertNotIn(sid, model)
                self.assertNotIn("_session", model)
                return model

            result = ask(b, "second update")
            self.assertIn("two", result)
            self.assertNotIn("one", result)
            self.assertNotIn("Prior conversation", ask(new, "brand new topic"))
            self.assertNotIn(
                "Prior conversation", ask(new, "name this chat", title=True)
            )
            result = ask(a, "first update")
            self.assertIn("one", result)
            self.assertNotIn("two", result)
            if interrupted:
                raise KeyboardInterrupt

        with (
            patch.dict(self.launch.__globals__, guest=guest),
            patch("resource.setrlimit"),
        ):

            def launch():
                self.launch(
                    self.root, self.cli["parse"](["run", "pilot", "-w", "contracts"])
                )

            if interrupted:
                with self.assertRaises(KeyboardInterrupt):
                    launch()
            else:
                launch()
        self.assertEqual(self.other.chats(), before)
        self.assertIsNone(self.w.pending())
        latest, third, previous = self.w.chats()
        self.assertEqual((latest, previous), (first, second))
        self.assertEqual([r[1] for r in self.w.chat_rows()], [1, 3, 2])
        for cid, wanted, unwanted in [
            (first, b"first update", b"second update"),
            (second, b"second update", b"first update"),
            (third, b"brand new topic", b"name this chat"),
        ]:
            self.assertEqual(self.w.history(cid).count(wanted), 1)
            self.assertNotIn(unwanted, self.w.history(cid))
        self.assertEqual(self.w._index()["chat_titles"], {third: "reply"})
        self.assertNotIn(b"brand new topic", (self.w.path / "trace.enc").read_bytes())
        self.assertNotIn(b"first update", (self.w.path / "index.enc").read_bytes())
        self.assertIn("first update", self.run_turn("resume latest")["model"])
        self.assertNotIn("second update", self.view["model"])

    def test_picker_switch_and_new_chat_share_one_checkpoint(self):
        self.exercise_picker(False)

    def test_picker_switch_interrupted_recovers_each_completed_thread(self):
        self.exercise_picker(True)

    def test_interactive_resume_opens_most_recent_chat_even_after_switching(self):
        def open_chat(*flags):
            self.interactive_text = "next turn"
            with patch("resource.setrlimit"):
                self.launch(
                    self.root,
                    self.cli["parse"](["run", "pilot", "-w", "contracts", *flags]),
                )
            return self.views[-1]

        self.run_turn("older question")
        older = self.w.chats()[0]
        self.assertNotIn("open-transcript", open_chat("--fresh"))
        latest = self.w.chats()[0]
        self.assertNotEqual(older, latest)
        resumed = open_chat()["open-transcript"]
        self.assertIn(b"next turn", resumed)
        self.assertIn(b"older question", resumed)
        self.assertNotIn("older question", self.view["model"])
        self.assertNotIn("history", self.view)
        open_chat("--chat", older)
        self.assertEqual(self.w.chats(), [older, latest])
        self.assertIn(b"older question", open_chat()["open-transcript"])

    def test_private_between_regular_sessions(self):
        self.run_turn("normal chat marker")

        def retained():
            return {
                p: p.read_bytes()
                for p in (self.root / "workspaces").rglob("*")
                if p.is_file()
            }

        before = retained()
        marker = uuid.uuid4().hex.encode()
        args = self.cli["parse"](
            ["run", "pilot", "--incognito", "--receipts", "--prompt-stdin"]
        )
        with (
            patch("sys.stdin", Mock(buffer=io.BytesIO(marker))),
            patch("resource.setrlimit"),
        ):
            self.launch(self.root, args)
        view = self.views[-1]
        self.assertEqual(set(view), {"model", "receive"})
        self.assertIn(marker.decode(), view["model"])
        self.assertNotIn("marker", view["model"])
        self.assertEqual(retained(), before)
        (run,) = (self.root / "receipts").iterdir()
        verdict = self.cli["verify_private"](self.root, self.cfg, self.policy, run.name)
        self.assertEqual(verdict["verified"], 1)
        self.assertEqual(
            {p.name for p in run.iterdir()}, {"head.json", "receipts.jsonl"}
        )
        for path in run.iterdir():
            for value in (
                marker,
                base64.b64encode(marker),
                marker.hex().encode(),
                b"reply",
                b"request.txt",
            ):
                self.assertNotIn(value, path.read_bytes())
        resumed = self.run_turn("back")
        self.assertIn("normal chat marker", resumed["model"])
        self.assertNotIn(marker.decode(), resumed["model"])

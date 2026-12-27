import contextlib
import os
import runpy
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Lifecycle(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        with patch.dict(
            os.environ,
            {
                "CELL_HOME": str(self.home),
                "CELLS_DIR": str(self.home / "cells"),
                "CELL_KEY_DIR": str(self.home / "keys"),
            },
        ):
            self.p = runpy.run_path(str(ROOT / "bin/cell"))
        self.keys = self.home / "keys"
        self.keys.mkdir()
        for name in ("one", "two"):
            folder = self.home / "cells" / name / "in"
            folder.mkdir(parents=True)
            (folder / ".canary").write_text(name)

    def test_snapshot_restores_outbox_index(self):
        root = self.home / "cells" / "one"
        cfg = {"generation": "f" * 32, "sessions": ["a" * 32], "ssh": 4000}
        fn = self.p["lifecycle"]

        def state(name):
            return "missing" if name.startswith("prior-") else "Stopped"

        with patch.dict(fn.__globals__, cfg=lambda _: cfg, state=state, lima=Mock()):
            fn(root, self.p["parse"](["snap", "one"]))
            cfg["sessions"].append("b" * 32)
            fn(root, self.p["parse"](["roll", "one"]))
            self.assertEqual(cfg["sessions"], ["a" * 32])

    def test_export_session_selection(self):
        root = self.home / "cells" / "one"
        (root / "config.json").write_text("{}")
        cfg = {"generation": "f" * 32, "sessions": ["a" * 32, "b" * 32]}
        export = self.p["export"]
        ingest = Mock(side_effect=RuntimeError("selected"))
        with patch.dict(
            export.__globals__,
            cfg=lambda _: cfg,
            state=lambda *_: "Stopped",
            session=lambda *_: contextlib.nullcontext(),
            ingest=ingest,
        ):
            for options, selected in [
                ([], "b" * 32),
                (["--session", "a" * 32], "a" * 32),
            ]:
                a = self.p["parse"](["data", "export", "one", *options])
                with self.assertRaisesRegex(RuntimeError, "selected"):
                    export(root, a)
                self.assertEqual(
                    ingest.call_args.args[-1], "/var/lib/deliveries/" + selected
                )
            for bad in ["../two", "c" * 32]:
                with self.assertRaisesRegex(ValueError, "unknown work session"):
                    export(
                        root,
                        self.p["parse"](["data", "export", "one", "--session", bad]),
                    )
            self.assertEqual(ingest.call_count, 2)

    def test_retention(self):
        root = self.home / "cells" / "one"
        old = root / "in" / ".canary"
        self.p["rotation"]()
        old.write_text("rotated")
        self.assertEqual(set(self.p["rotation"]()), {b"one", b"two", b"rotated"})

    def test_path(self):
        for i in (
            "../two",
            ".",
            "open",
            "new",
            "case..case",
            "SHOW",
            "test-egress",
            "shim",
            "one/two",
        ):
            with self.assertRaises(ValueError, msg=i):
                self.p["validate"](i)

    def test_policy_missing(self):
        with self.assertRaises(ValueError):
            self.p["policy"]("one")

    def test_lock(self):
        with self.p["lock"]("one"), self.p["lock"]("two"):
            with self.assertRaises(BlockingIOError):
                with self.p["lock"]("one"):
                    pass

    def test_busy_cell_reports_conflict_before_guest_start(self):
        commands = [["test-egress", "one"], ["one", "--incognito"]]
        if sys.platform == "darwin":
            commands.append(["test", "inference", "one", "--model", "1214"])
        with self.p["lock"]("one"):
            for args in commands:
                with self.subTest(args=args):
                    result = subprocess.run(
                        [sys.executable, "-B", "-I", ROOT / "bin/cell", *args],
                        env={"CELL_HOME": str(self.home), "PATH": "/usr/bin:/bin"},
                        capture_output=True,
                        text=True,
                        timeout=5,
                    )
                    self.assertEqual(result.returncode, 1)
                    self.assertEqual(
                        result.stderr.strip(),
                        "cell: one is busy. Check cell inspect one. Retry when the current operation finishes.",
                    )
                    self.assertEqual(result.stdout, "")

    def test_egress_explains_active_session_without_stopping_it(self):
        root = self.home / "cells/one"
        fifo = root / ".stop"
        os.mkfifo(fifo, 0o600)
        self.assertFalse(self.p["cell_stop"].active(root))
        with (
            self.p["lock"]("one"),
            os.fdopen(os.open(fifo, os.O_RDONLY | os.O_NONBLOCK), "rb") as reader,
        ):
            with self.assertRaises(self.p["CellBusy"]) as busy:
                with self.p["operation_lock"](root, "test-egress"):
                    self.fail("overlapped a session")
            message = str(busy.exception)
            self.assertIn("Exit OpenCode", message)
            self.assertIn("cell test egress one", message)
            self.assertIn("cell stop one", message)
            self.assertIn("unsaved", message)
            self.assertEqual(reader.read(), b"")
            (root / "state").mkdir()
            (root / "state/warming").touch()
            with self.assertRaisesRegex(self.p["CellBusy"], "standby VM"):
                with self.p["operation_lock"](root, "test-egress"):
                    self.fail("overlapped standby preparation")
            self.assertEqual(reader.read(), b"")

    def test_parsing(self):
        self.assertEqual(self.p["parse"](["demo", "run", "task"]).task, ["task"])
        self.assertEqual(
            self.p["parse"](
                ["data", "export", "demo", "--max-trace-bytes", "30"]
            ).max_trace_bytes,
            30,
        )
        self.assertEqual(self.p["parse"](["allow", "one", "--remove", "x"]).remove, "x")

    def test_purge_guard(self):
        self.assertTrue("purge" in self.p)
        a = self.p["parse"](["purge", "example"])
        with self.assertRaises(ValueError):
            self.p["purge"](a)

    def test_duplicate_credential(self):
        self.assertTrue("credential" in self.p)
        raw = b'[{"value":{"key":"test"}}]'
        self.p["credential"]("one", raw)
        with self.assertRaises(ValueError):
            self.p["credential"]("two", raw)

    def test_interrupted_workspace_rollback(self):
        root = self.home / "cells" / "one"
        (root / "state").mkdir()
        (self.keys / "one.trace.key").write_bytes(os.urandom(32))
        conf = dict(schema=3, generation="f" * 32, ssh=4000)
        workspaces = [
            self.p["Workspace"](root, self.keys, conf["generation"], label, create=True)
            for label in ("a", "b")
        ]
        for w in workspaces:
            w.checkpoint({"new.txt": b"changed"}, "a" * 32, None, "b" * 32)
        fn = self.p["roll_workspaces"]
        machines = {"vm": "Stopped", "snap": "Stopped"}

        def lima(action, source, target, *args):
            self.assertIn(source, machines)
            self.assertNotIn(target, machines)
            if action == "rename":
                del machines[source]
            machines[target] = "Stopped"

        args = (root, conf, "vm", "snap", workspaces)
        with patch.dict(
            fn.__globals__, state=lambda n: machines.get(n, "missing"), lima=lima
        ):
            with (
                patch.object(
                    workspaces[1], "rollback", side_effect=OSError("interrupted")
                ),
                self.assertRaises(OSError),
            ):
                fn(*args)
            self.assertTrue((root / "state/rollback.json").exists())
            self.assertEqual(workspaces[0].files(), {})
            self.assertTrue(workspaces[1].files())
            main = self.p["main"]
            with (
                patch("sys.argv", ["cell", "workspaces", "one"]),
                self.assertRaisesRegex(ValueError, "interrupted rollback"),
            ):
                main()
            fn(*args)
            self.assertFalse((root / "state/rollback.json").exists())
            for w in workspaces:
                self.assertEqual(w.files(), {})
                self.assertEqual(w._index("prior")["sessions"], ["b" * 32])

    def test_cleanup_requires_positive_evidence(self):
        verdict = self.p["life"].verdict
        self.assertEqual(verdict({}), "unknown")
        self.assertEqual(verdict({"vm": True, "socket": None}), "unknown")
        self.assertEqual(verdict({"vm": False, "socket": None}), "incomplete")
        self.assertEqual(verdict({"vm": True, "socket": True}), "clean")

    def test_deadline_is_shared(self):
        lifecycle = self.p["life"]
        with patch("time.monotonic", return_value=100) as clock, lifecycle.budget():
            self.assertEqual(lifecycle.remaining(15), 15)
            clock.return_value = 125
            with lifecycle.budget():
                self.assertEqual(lifecycle.remaining(15), 5)
            clock.return_value = 131
            with self.assertRaises(TimeoutError):
                lifecycle.remaining(10)

    def test_stop_has_timeout_and_never_force_stops_normal_by_default(self):
        lima = Mock(side_effect=subprocess.TimeoutExpired("limactl", 15))
        with patch.dict(self.p["stop_vm"].__globals__, lima=lima):
            with self.assertRaises(subprocess.TimeoutExpired):
                self.p["stop_vm"]("cell-one")
        self.assertEqual(lima.call_count, 1)
        self.assertLessEqual(lima.call_args.kwargs["timeout"], 15)

    def test_replacement_boot_is_untouched(self):
        from unittest.mock import Mock

        recover = self.p["recover_abandoned"]
        stop = Mock()
        with patch.dict(
            recover.__globals__,
            cfg=lambda root: {},
            state=lambda name: "Running",
            warm_identity=lambda name: "987:123",
            stop_vm=stop,
        ):
            with self.assertRaisesRegex(ValueError, "identity"):
                recover(self.home / "cells/one", False, "321:456")
        stop.assert_not_called()

    def test_force_shutdown_does_not_unmount_beneath_live_worker(self):
        finish = self.p["finish_guest"]
        watchdog = self.p["cell_watchdog"]
        owner = watchdog.Guard(process=Mock())
        owner.process.poll.return_value = None
        owner.leased = True
        root = self.home / "cells/one"
        with (
            patch.object(watchdog, "_active", owner),
            patch.object(owner, "command") as command,
            patch.object(owner.closing, "wait", return_value=True),
            patch.object(
                watchdog.os,
                "kill",
                side_effect=lambda *_: self.assertTrue(watchdog.discarding()),
            ),
            patch.dict(finish.__globals__, guest=Mock()) as ns,
            patch.object(self.p["life"], "begin"),
            patch.object(self.p["life"], "remaining", side_effect=lambda n: n),
        ):
            watchdog.emergency()
            finish(root, True, services=True)
            command.assert_called_once_with(b"E")
            ns["guest"].assert_not_called()
            self.assertFalse(owner.leased)
            # A subsequent launch must still run ordinary guest cleanup.
            with patch.object(watchdog, "_active", watchdog.Guard()):
                finish(root, True, services=True)
                ns["guest"].assert_called_once_with(
                    "one",
                    "sudo",
                    self.p["RUNNER"],
                    "cleanup",
                    no_start=True,
                    timeout=20,
                )

    def test_teardown_checks_both_vms_in_one_inventory(self):
        root = self.home / "cells/one"
        status = self.p["cleanup_status"]
        inventory = Mock(return_value={"cell-one": "Stopped"})
        with patch.dict(
            status.__wrapped__.__globals__,
            vm_states=inventory,
            cfg=lambda _: {"generation": "e" * 32},
        ):
            with status(root, True):
                pass
            inventory.assert_called_once_with()
            inventory.return_value["cellp-" + "e" * 20] = "Stopped"
            with self.assertRaisesRegex(self.p["StartupError"], "disposable VM"):
                with status(root, True):
                    pass

    def test_stopped_vm_with_remaining_socket_blocks_release(self):
        status = self.p["cleanup_status"]
        root = self.home / "cells/one"
        (root / "config.json").touch()
        with (
            patch.dict(
                status.__wrapped__.__globals__,
                vm_states=lambda: {"cell-one": "Stopped"},
            ),
            patch.object(self.p["life"], "absent", return_value=False),
        ):
            with self.assertRaisesRegex(self.p["StartupError"], "gateway socket removal"):
                with status(root, False):
                    pass

    def test_gc_commands_and_existing_names(self):
        parse = self.p["parse"]
        self.assertFalse(parse(["gc"]).apply)
        self.assertFalse(parse(["gc", "--dry-run"]).apply)
        self.assertTrue(parse(["gc", "--apply"]).apply)
        self.assertEqual(parse(["kill", "one"]).name, "one")
        self.assertEqual(parse(["run", "gc"]).name, "gc")
        self.assertEqual(parse(["run", "kill"]).name, "kill")

    def test_stale_socket_and_active_socket(self):
        import socket

        close = self.p["life"].clear_stale_socket
        path = self.home / "test.sock"
        # Model connect results without a filesystem listener.
        import stat

        node = Mock()
        node.lstat.return_value = os.stat_result(
            (stat.S_IFSOCK, 1, 1, 1, os.getuid(), 0, 0, 0, 0, 0)
        )
        with patch.object(socket, "socket") as sock:
            with self.assertRaises(ValueError):
                close(node)
            node.unlink.assert_not_called()
            sock.return_value.__enter__.return_value.connect.side_effect = (
                ConnectionRefusedError()
            )
            close(node)
            node.unlink.assert_called_once()
        path.write_text("do not touch")
        with self.assertRaises(ValueError):
            close(path)
        self.assertTrue(path.exists())

    def test_gc_requires_owned_stale_clone_and_rechecks_after_lock(self):
        import json
        import io

        root = self.home / "cells" / "one"
        config = dict(name="one", schema=3, model="fixture", generation="a" * 32)
        (root / "config.json").write_text(json.dumps(config))
        (root / "state").mkdir()
        vm = "cellp-" + "a" * 20
        path = self.home / "lima" / vm
        path.mkdir(parents=True)
        guest = {vm: "Stopped", "cell-one": "Stopped"}

        def remove(action, *args, **kw):
            self.assertEqual(action, "delete")
            self.assertEqual(args[-1], vm)
            guest.pop(vm)
            (path / ".cell-owner").unlink()
            path.rmdir()

        cmd = self.p["dispatch"]

        def gc(*args):
            with contextlib.redirect_stdout(io.StringIO()) as out:
                cmd(self.p["parse"](["gc", *args]))
            return out.getvalue()

        with patch.dict(
            cmd.__globals__, state=lambda name: guest.get(name, "missing"), lima=remove
        ):
            self.assertIn("unknown", gc("--apply"))
            self.assertIn(vm, guest)
            self.p["life"].claim(path, config["generation"])
            with self.p["lock"]("one"):
                self.assertIn("busy", gc("--apply"))
            self.assertIn("would remove", gc())
            self.assertIn(vm, guest)
            (root / "state/private-warm.json").write_text("bad")
            self.assertIn("unknown", gc("--apply"))
            self.assertIn(vm, guest)
            (root / "state/private-warm.json").unlink()
            self.assertIn("removed", gc("--apply"))
            self.assertNotIn("removed", gc("--apply"))
            self.assertEqual(guest, {"cell-one": "Stopped"})

    def test_copied_owner_marker_does_not_authorize_a_different_directory(self):
        life = self.p["life"]
        a, b = self.home / "a", self.home / "b"
        a.mkdir()
        b.mkdir()
        life.claim(a, "f" * 32)
        (b / ".cell-owner").write_bytes((a / ".cell-owner").read_bytes())
        self.assertTrue(life.owned(a, "f" * 32))
        self.assertFalse(life.owned(b, "f" * 32))
        self.assertFalse(life.owned(a, "b" * 32))

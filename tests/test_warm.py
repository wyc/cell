"""Preboot a synthetic guest. No provider, supervisor, or VM required."""

import contextlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
env = cli["dispatch"].__globals__


class Warm(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cells/purple"
        (self.root / "state").mkdir(parents=True)
        self.c = dict(
            name="purple",
            generation="f" * 32,
            schema=3,
            expires=int(time.time()) + 3600,
            model="fixture",
            ssh=5555,
            port=7777,
            workbench="b" * 64,
        )
        (self.root / "config.json").write_text(json.dumps(self.c))
        self.clone = "cellp-" + self.c["generation"][:20]
        self.inv = {"cell-purple": "Stopped"}
        self.clone_dir = self.home / "lima" / self.clone
        self.running = False
        self.start = Mock()
        self.stop = Mock(side_effect=lambda *a, **kw: setattr(self, "running", False))
        self.check = Mock()
        self.identity = Mock(return_value="123:234")
        self.guest = Mock(
            return_value=subprocess.CompletedProcess([], 0, stdout=b"c" * 64 + b"\n")
        )

        self.share = None

        def lima(action, *args, **kw):
            if action == "clone":
                self.assertEqual(args[:2], (cli["BASE"], self.clone))
                if self.share is None:
                    self.assertIn("--mount-none", args)
                else:
                    self.assertNotIn("--mount-none", args)
                    self.assertIn(self.share.settings(), args)
                self.assertNotIn(self.clone, self.inv)
                self.clone_dir.mkdir(parents=True)
                self.inv[self.clone] = "Stopped"
            else:
                self.assertEqual(action, "delete")
                self.assertEqual(args[-1], self.clone)
                (self.clone_dir / ".cell-owner").unlink()
                self.clone_dir.rmdir()
                del self.inv[self.clone]
                self.running = False

        def state(vm):
            if vm not in self.inv:
                return "missing"
            return "Running" if self.running and vm == self.current else "Stopped"

        self.current = "cell-purple"

        def start(target, *_, **kw):
            self.current = cli["vm_name"](target.name)
            self.running = True

        self.start.side_effect = start
        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.enterContext(
            patch.object(
                cli["cell_watchdog"],
                "guard",
                side_effect=lambda *a, **kw: contextlib.nullcontext(Mock()),
            )
        )
        self.enterContext(
            patch.dict(
                env,
                HOME=self.home,
                CELLS=self.home / "cells",
                state=state,
                vm_states=lambda: {vm: state(vm) for vm in self.inv},
                lima=lima,
                ready_base=lambda **kw: contextlib.nullcontext(),
                start_vm=self.start,
                check_vm_settings=Mock(),
                stop_vm=self.stop,
                check_guest=self.check,
                warm_identity=self.identity,
                guest=self.guest,
                gateway=Mock(side_effect=AssertionError),
            )
        )

    def command(self, *args):
        return cli["dispatch"](cli["parse"](list(args)))

    def warm(self):
        self.command("warm", "purple")
        self.assertTrue(self.running)
        self.assertEqual(self.start.call_count, 1)
        self.check.assert_called_once_with(cli["private_vm"](self.root, self.c), self.c)
        self.assertIn(b"systemd-run", self.guest.call_args.kwargs["input"])
        self.assertIn(b"--on-active=600s", self.guest.call_args.kwargs["input"])
        subprocess.run(
            ["bash", "-n"], input=self.guest.call_args.kwargs["input"], check=True
        )

    def test_live_library_discards_standby_and_cannot_carry_over(self):
        self.warm()
        lib = cli["cell_mounts"]
        source = self.home.resolve() / "books"
        source.mkdir()
        self.share = lib.Shares(
            (lib.Mount("books", source),),
            source.parent,
            os.getuid(),
            (lib.directory_id(source, source.parent, os.getuid()),),
        )
        with cli["execution_vm"](self.root, self.c, self.share) as target:
            self.assertEqual(self.start.call_count, 2)
            self.assertIs(self.start.call_args.kwargs["shares"], self.share)
            self.check.assert_called_with(target, self.c, bindings=self.share.bindings)
        self.assertFalse(self.clone_dir.exists())
        self.share = None
        with cli["execution_vm"](self.root, self.c) as target:
            self.assertEqual(self.start.call_count, 3)
            self.assertNotIn("shares", self.start.call_args.kwargs)
            self.check.assert_called_with(target, self.c)
        self.assertEqual(self.inv, {"cell-purple": "Stopped"})

    def test_service_standby_exact_selection_and_no_launch(self):
        c = dict(self.c, _service_boot=True, _image_set="a" * 64)
        prime = Mock()
        with patch.dict(env, stage_services=prime):
            cli["preboot"](self.root, c, ("snapshot",))
            prime.assert_called_once_with(
                cli["private_vm"](self.root, c), ("snapshot",), prime=True
            )
            with cli["execution_vm"](self.root, c):
                self.assertTrue(c["_images_ready"])
                self.assertEqual(self.start.call_count, 1)
            cli["preboot"](
                self.root,
                dict(self.c, _service_boot=True, _image_set="b" * 64),
                ("snapshot",),
            )
            with cli["execution_vm"](self.root, self.c):
                self.assertNotIn("_images_ready", self.c)
                self.assertEqual(self.start.call_count, 3)
        self.assertFalse(self.clone_dir.exists())

    def test_standby_volume_checked_before_claim_and_detached_after_stop(self):
        disk = Mock(new=False)
        disk.binding.return_value = ["fixture", "d0000000000", 1, 2]
        disk.attach.return_value = contextlib.nullcontext()
        c = dict(self.c, _volume=disk)
        with patch.object(cli["cell_volume"], "recover") as recover:
            cli["preboot"](self.root, c)
            disk.attach.assert_called_once_with(standby=True)
            disk.open.assert_not_called()
            with cli["execution_vm"](self.root, c):
                self.assertEqual(disk.check_standby.call_count, 2)
                recover.assert_not_called()
            recover.assert_called_once_with(self.home, self.root)
        self.assertFalse(self.clone_dir.exists())
        with self.assertRaisesRegex(ValueError, "Incognito"):
            cli["parse"](["system", "warm", "purple", "--volume", "--incognito"])

    def test_normal_run_consumes_one_clean_boot(self):
        self.warm()
        with cli["execution_vm"](self.root, self.c):
            self.assertTrue(self.running)
            self.assertEqual(self.start.call_count, 1)
            self.check.assert_called_with(
                cli["private_vm"](self.root, self.c), self.c, preverified=True
            )
            self.assertIn(b"systemctl stop", self.guest.call_args.kwargs["input"])
            subprocess.run(
                ["bash", "-n"], input=self.guest.call_args.kwargs["input"], check=True
            )
        self.assertFalse(self.running)
        self.assertFalse((self.root / "state/private-warm.json").exists())
        with cli["execution_vm"](self.root, self.c):
            self.assertEqual(self.start.call_count, 2)

    def test_private_clone_uses_valid_distinct_lima_identifier(self):
        self.command("warm", "purple", "--incognito")
        self.assertRegex(self.current, r"^[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*$")
        self.assertFalse(self.current.startswith("cell-"))
        self.assertNotEqual(self.current, "cell-purple")
        self.assertEqual(self.current, self.clone)
        with cli["execution_vm"](self.root, self.c) as target:
            with patch.dict(env, lima=Mock()) as calls:
                cli["guest"](target.name, "true", no_start=True)
                self.assertIn(self.clone, calls["lima"].call_args.args)
        self.assertEqual(self.inv, {"cell-purple": "Stopped"})

    def test_versioned_worker_is_bound_for_private_standby_and_handoff(self):
        self.c.update(
            workbench_slot=True, resources=dict(cpus=4, memory=8, disk=64, scratch=3)
        )
        (self.root / "config.json").write_text(json.dumps(self.c))
        self.command("warm", "purple", "--incognito")
        slot = ("/opt/worker-" + self.c["workbench"]).encode()
        self.assertIn(
            b"mount --bind " + slot + b" " + slot, self.guest.call_args.kwargs["input"]
        )
        with cli["execution_vm"](self.root, self.c):
            self.assertIn(b"--mountpoint " + slot, self.guest.call_args.kwargs["input"])
            self.assertEqual(self.start.call_count, 1)
        self.assertFalse(self.running)

    def test_collection_skips_live_standby_and_rejects_unknown_storage(self):
        self.command("warm", "purple", "--incognito")
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.command("gc", "--apply")
        self.assertIn("standby", output.getvalue())
        self.assertIn(self.clone, self.inv)
        del self.inv[self.clone]
        with self.assertRaisesRegex(ValueError, "storage"):
            self.command("stop", "purple")
        self.assertTrue(self.clone_dir.is_dir())
        self.assertTrue((self.root / "state/private-warm.json").is_file())

    def test_private_standby_can_only_be_consumed_once(self):
        self.command("warm", "purple", "--incognito")
        self.assertEqual(self.current, self.clone)
        self.assertTrue(self.running)
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.command("inspect", "purple", "--json")
        self.assertTrue(json.loads(output.getvalue())["standby"]["private"])
        with cli["execution_vm"](self.root, self.c) as target:
            self.assertEqual(cli["vm_name"](target.name), self.clone)
            self.assertEqual(self.start.call_count, 1)
            self.check.assert_called_with(target, self.c, preverified=True)
        self.assertNotIn(self.clone, self.inv)
        self.assertFalse(self.running)
        with cli["execution_vm"](self.root, self.c):
            self.assertEqual(self.start.call_count, 2)
        self.assertNotIn(self.clone, self.inv)

    def test_private_standby_expiration_replaces_clone(self):
        self.command("warm", "purple", "--incognito")
        with (
            patch("time.time", return_value=time.time() + 601),
            cli["execution_vm"](self.root, self.c),
        ):
            self.assertEqual(self.start.call_count, 2)
        self.assertNotIn(self.clone, self.inv)

    def test_repeated_warm_probes_without_consumption_or_extension(self):
        self.warm()
        marker = self.root / "state/private-warm.json"
        before = marker.read_bytes()
        self.command("system", "warm", "purple", "--incognito")
        self.assertEqual(before, marker.read_bytes())
        self.assertNotIn(b"mv ", self.guest.call_args.kwargs["input"])
        self.assertTrue(self.guest.call_args.kwargs["no_start"])
        with cli["execution_vm"](self.root, self.c):
            self.assertEqual(self.start.call_count, 1)
            self.stop.assert_not_called()

    def test_repeated_warm_replaces_expiring_or_stale_boot(self):
        self.warm()
        marker = self.root / "state/private-warm.json"
        with patch(
            "time.time", return_value=json.loads(marker.read_bytes())["expires"] - 2
        ):
            self.command("warm", "purple")
        self.assertEqual(self.start.call_count, 2)
        with patch.dict(env, warm_binding=lambda c: "e" * 64):
            self.command("warm", "purple")
        self.assertEqual(self.start.call_count, 3)
        self.assertEqual(self.stop.call_count, 2)

    def test_repeated_warm_rejects_changed_boot(self):
        self.warm()
        self.identity.return_value = "456:789"
        with self.assertRaisesRegex(ValueError, "handoff"):
            self.command("warm", "purple")
        self.stop.assert_not_called()
        self.assertEqual(self.start.call_count, 1)

    def test_changed_network_settings_reject_standby_before_claim(self):
        self.command("warm", "purple", "--incognito")
        env["check_vm_settings"].side_effect = cli["StartupError"]("network changed")
        self.guest.reset_mock()
        with (
            self.assertRaisesRegex(cli["StartupError"], "network changed"),
            cli["execution_vm"](self.root, self.c),
        ):
            self.fail("changed network settings accepted")
        self.guest.assert_not_called()
        self.assertNotIn(self.clone, self.inv)

    def test_private_standby_bad_proof_discards_clone(self):
        self.command("warm", "purple", "--incognito")
        self.guest.return_value.stdout = b"d" * 64 + b"\n"
        with (
            self.assertRaises(ValueError),
            cli["execution_vm"](self.root, self.c),
        ):
            self.fail("wrong VM")
        self.assertNotIn(self.clone, self.inv)

    def test_orphan_removed_before_next_launch(self):
        self.clone_dir.mkdir(parents=True)
        cli["life"].claim(self.clone_dir, self.c["generation"])
        self.inv[self.clone] = "Stopped"
        with patch.dict(env, launch=lambda *_: self.assertNotIn(self.clone, self.inv)):
            self.command("run", "purple", "--incognito")
        self.assertEqual(self.inv, {"cell-purple": "Stopped"})

    def test_private_cancellation_removes_only_disposable(self):
        with (
            self.assertRaises(KeyboardInterrupt),
            cli["execution_vm"](self.root, self.c) as target,
        ):
            self.assertNotEqual(target, self.root)
            raise KeyboardInterrupt
        self.assertEqual(self.inv, {"cell-purple": "Stopped"})

    def test_either_mode_consumes_only_a_disposable_standby(self):
        self.warm()
        with cli["execution_vm"](self.root, self.c) as target:
            self.assertNotEqual(target, self.root)
            self.assertEqual(self.start.call_count, 1)
            self.assertEqual(self.stop.call_count, 0)
        self.assertFalse(self.running)
        with self.assertRaises(ValueError):
            cli["parse"](["run", "purple", "--incognito", "--keep-warm"])

    def test_stop_and_expiry(self):
        self.warm()
        self.command("stop", "purple")
        self.stop.assert_called_once_with(self.clone, force=False)
        self.assertFalse(self.running)
        self.assertFalse((self.root / "state/private-warm.json").exists())
        self.command("warm", "purple")
        with (
            patch("time.time", return_value=time.time() + 700),
            cli["execution_vm"](self.root, self.c),
        ):
            self.assertEqual(self.start.call_count, 3)

    def test_forced_standby_stop_requires_same_boot_and_passes_force(self):
        self.warm()
        self.identity.return_value = "999:888"
        with self.assertRaisesRegex(ValueError, "changed"):
            self.command("stop", "purple", "--force")
        self.stop.assert_not_called()
        self.assertTrue(self.running)
        self.identity.return_value = "123:234"
        self.command("stop", "purple", "--force")
        self.stop.assert_called_once_with(self.clone, force=True)
        self.assertFalse(self.running)
        self.assertNotIn(self.clone, self.inv)

    def test_updated_runtime_gets_a_cold_start(self):
        self.warm()
        with (
            patch.dict(env, warm_binding=lambda c: "updated"),
            cli["execution_vm"](self.root, self.c),
        ):
            self.assertEqual(self.start.call_count, 2)
            self.check.assert_called_with(cli["private_vm"](self.root, self.c), self.c)

    def test_guest_timer_failure_stops_vm_and_explains_step(self):
        self.guest.side_effect = subprocess.CalledProcessError(
            1, ["sh"], stderr=b"guest untrusted output"
        )
        with self.assertRaisesRegex(cli["StartupError"], "standby") as raised:
            self.command("warm", "purple")
        self.assertNotIn("untrusted", str(raised.exception))
        self.assertFalse(self.running)

    def test_unmarked_vm_never_used(self):
        self.running = True
        with (
            self.assertRaises(ValueError),
            cli["execution_vm"](self.root, self.c),
        ):
            self.fail("joined a foreign VM")
        self.guest.assert_not_called()

    def test_wrong_boot_must_not_receive_input(self):
        self.warm()
        self.identity.return_value = "456:789"
        with (
            self.assertRaises(ValueError),
            cli["execution_vm"](self.root, self.c),
        ):
            self.fail("joined a replaced VM")
        self.assertEqual(self.guest.call_count, 1)

    def test_replacement_before_and_after_claim_stays_running(self):
        self.warm()
        marker = self.root / "state/private-warm.json"
        before = marker.read_bytes()
        self.identity.return_value = "456:789"
        with (
            self.assertRaisesRegex(ValueError, "changed"),
            cli["execution_vm"](self.root, self.c),
        ):
            self.fail("joined a replacement")
        self.assertTrue(self.running)
        self.assertEqual(marker.read_bytes(), before)
        self.identity.return_value = "123:234"
        self.check.side_effect = lambda *a, **kw: setattr(
            self.identity, "return_value", "987:321"
        )
        with (
            self.assertRaisesRegex(ValueError, "changed"),
            cli["execution_vm"](self.root, self.c),
        ):
            self.fail("staged files on a replacement")
        self.stop.assert_not_called()
        self.assertTrue(self.running)
        self.assertIn(self.clone, self.inv)
        self.assertTrue(json.loads(marker.read_bytes())["claimed"])
        self.assertEqual(cli["clone_action"](self.root, apply=True), "unknown")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.command("stop", "purple")
        self.assertTrue(self.running)
        self.stop.assert_not_called()

    def test_invalid_standby_state_never_claimed(self):
        self.warm()
        path = self.root / "state/private-warm.json"
        record = json.loads(path.read_bytes())
        self.guest.reset_mock()
        for bad in (
            dict(expires=True),
            dict(identity=""),
            dict(proof="untrusted"),
            dict(binding=""),
            dict(extra=1),
        ):
            path.write_text(json.dumps(record | bad))
            self.assertEqual(
                cli["standby_status"](self.root, "Disposable Running"),
                {"phase": "invalid"},
            )
            self.assertEqual(cli["clone_action"](self.root, apply=True), "unknown")
            with (
                self.assertRaisesRegex(ValueError, "Invalid standby"),
                cli["execution_vm"](self.root, self.c),
            ):
                self.fail("claimed invalid standby")
        self.stop.assert_not_called()
        self.guest.assert_not_called()
        self.assertTrue(self.running)

    def test_stopped_clone_restarts_before_removal(self):
        self.warm()
        with self.assertRaisesRegex(ValueError, "changed before removal"):
            cli["remove_clone"](self.clone, self.c["generation"], stopped_only=True)
        self.assertTrue(self.running)

    def test_failed_guest_identity_stops_before_workspace(self):
        self.warm()
        self.guest.return_value.stdout = b"d" * 64 + b"\n"
        with (
            self.assertRaises(ValueError),
            cli["execution_vm"](self.root, self.c),
        ):
            self.fail("accepted a different idle guest")
        self.assertFalse(self.running)

    def test_failed_checks_never_leave_idle_vm(self):
        self.check.side_effect = ValueError("unsafe")
        with self.assertRaisesRegex(ValueError, "unsafe"):
            self.command("warm", "purple")
        self.assertFalse(self.running)
        self.assertFalse((self.root / "state/private-warm.json").exists())

    def test_status_has_no_proof(self):
        self.warm()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.command("inspect", "purple", "--json")
        status = json.loads(out.getvalue())
        self.assertEqual(status["standby"]["phase"], "ready")
        self.assertEqual(status["guest_version"], cli["cell_release"].VERSION)
        self.assertIs(status["guest_modules_locked"], True)
        self.assertTrue(0 < status["standby"]["seconds_left"] <= 600)
        self.assertNotIn("proof", out.getvalue())
        self.assertIsNone(status["gateway"])

    def test_wait_for_preparation_only(self):
        progress = self.root / "state/warming"
        progress.touch()
        real = env["lock"]
        calls = []

        @contextlib.contextmanager
        def busy(name):
            calls.append(name)
            if len(calls) == 1:
                raise cli["CellBusy"]("busy")
            with real(name) as fd:
                yield fd

        with patch.dict(env, lock=busy, launch=Mock(return_value="ok")):
            self.assertEqual(self.command("run", "purple"), "ok")
            calls.clear()
            self.assertFalse(progress.exists())
            with self.assertRaises(cli["CellBusy"]):
                self.command("run", "purple")

    def test_immediate_launch_during_background_handoff(self):
        self.warm()
        owner = cli["lock"]("purple")
        owner.__enter__()
        with patch(
            "time.sleep", side_effect=lambda _: owner.__exit__(None, None, None)
        ) as pause:
            with cli["operation_lock"](self.root, "exec"):
                pause.assert_called_once()
                with cli["execution_vm"](self.root, self.c):
                    self.assertEqual(self.start.call_count, 1)

    def test_background_worker_holds_lock_without_inheriting_private_input(self):
        # Run the actual worker in a fresh interpreter with a stub boot routine.
        folder = self.home / "test-bin"
        folder.mkdir()
        (folder / "cell_warm.py").write_bytes((ROOT / "bin/cell_warm.py").read_bytes())
        (folder / "cell").write_text(
            """
import os, time, sys
from pathlib import Path
HOME=Path(__file__).resolve().parents[1]
sys.path.insert(0, %r)
import cell_stop
def validate(name):
    return HOME/"cells"/name
def preboot(root):
    if sys.stdin.buffer.read() or 'CELL_TEST_SECRET' in os.environ:
        raise RuntimeError('leaked input')
    (root/'waiting').touch()
    for _ in range(100):
        if (root/'release').exists():
            return
        time.sleep(0.05)
    raise RuntimeError('timeout')
"""
            % str(ROOT / "bin")
        )
        children = []
        spawn = subprocess.Popen

        def capture(*args, **kwargs):
            child = spawn(*args, **kwargs)
            children.append(child)
            return child

        with (
            patch.dict(env, BIN=folder),
            patch.dict(os.environ, CELL_TEST_SECRET="private"),
            patch("subprocess.Popen", side_effect=capture),
        ):
            with cli["lock"]("purple") as fd:
                cli["queue_warm"](self.root, fd)
        try:
            deadline = time.monotonic() + 5
            while (
                time.monotonic() < deadline
                and children[0].poll() is None
                and not (self.root / "waiting").exists()
            ):
                time.sleep(0.02)
            self.assertTrue((self.root / "waiting").exists())
            with self.assertRaises(cli["CellBusy"]), cli["lock"]("purple"):
                self.fail("lost lock")
        finally:
            (self.root / "release").touch()
            children[0].wait(timeout=6)
        self.assertEqual(children[0].returncode, 0)
        with cli["lock"]("purple"):
            self.assertFalse((self.root / "state/warming").exists())

    def test_guest_claim_and_expiry_are_mutually_exclusive(self):
        # Run the shell protocol against a temporary /run substitute with
        # fake services. No privileged commands or machine shutdown.
        warm = cli["cell_warm"]
        stubs = rb"""
id() { if test "$2" = agent; then echo 1001; else echo 1002; fi; }
ps() { echo 42; }
systemd-run() { printf '%s' "${!#}" > timer; }
systemctl() { true; }
mount() { return 1; }
"""

        def run(script, ok=True):
            code = script.replace(b"/run/", b"./").replace(
                b"/usr/bin/systemctl poweroff", b"touch expired"
            )
            return subprocess.run(
                ["bash", "-s", "--", "base"],
                cwd=self.home,
                input=stubs + code,
                capture_output=True,
                check=ok,
            )

        first = run(warm.ARM).stdout
        self.assertRegex(first, rb"^[0-9a-f]{64}$")
        self.assertEqual(first, run(warm.PROBE).stdout)
        self.assertEqual(first, run(warm.PROBE).stdout)
        self.assertEqual(first, run(warm.CLAIM).stdout)
        timer = (self.home / "timer").read_bytes()
        self.assertEqual(timer, b"mv ./cell-ready ./cell-expired && touch expired")
        self.assertNotEqual(run(timer, False).returncode, 0)
        self.assertFalse((self.home / "expired").exists())
        self.assertNotEqual(run(warm.CLAIM, False).returncode, 0)
        self.assertNotEqual(first, run(warm.ARM).stdout)
        run(timer)
        self.assertTrue((self.home / "expired").exists())
        self.assertNotEqual(run(warm.CLAIM, False).returncode, 0)

    def test_claim_versus_expiry_under_contention(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        warm = cli["cell_warm"]
        # Both guest actions compete for the exact same rename. Never call
        # a real service or access the system /run directory.
        claim = warm.CLAIM.replace(b"/run/", b"./")
        expiry = b"mv ./cell-ready ./cell-expired && touch expired"
        stubs = b"id() { echo 1000; }; ps() { echo 42; }; systemctl() { true; }\n"

        def compete(script):
            barrier.wait(timeout=3)
            return subprocess.run(
                ["bash", "-s", "--", "base"],
                input=stubs + script,
                cwd=self.home,
                capture_output=True,
                timeout=4,
            )

        with ThreadPoolExecutor(2) as pool:
            for _ in range(20):
                barrier = Barrier(2)
                (self.home / "cell-ready").write_bytes(b"x" * 64)
                a, b = pool.map(compete, [claim, expiry])
                self.assertNotEqual(a.returncode == 0, b.returncode == 0)
                self.assertEqual(a.stdout, b"x" * 64 if a.returncode == 0 else b"")
                self.assertEqual((self.home / "expired").exists(), b.returncode == 0)
                (self.home / "expired").unlink(missing_ok=True)
                (self.home / "cell-expired").unlink(missing_ok=True)

    def test_prepare_next_only_after_success(self):
        with patch.dict(
            env, launch=Mock(return_value="ok"), queue_warm=Mock()
        ) as patched:
            self.command("run", "purple")
            patched["queue_warm"].assert_not_called()
            self.assertEqual(self.command("run", "purple", "--keep-warm"), "ok")
            patched["queue_warm"].assert_called_once()
            patched["launch"].side_effect = RuntimeError
            with self.assertRaises(RuntimeError):
                self.command("run", "purple", "--keep-warm")
            patched["queue_warm"].assert_called_once()

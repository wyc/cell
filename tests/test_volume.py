"""Workspace disk handoff, key lifecycle and guest boundaries. No VM required."""

import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import cell_keys
import cell_network
import cell_volume as disks
from cell_workspace import Workspace, WorkspaceLocked

cli = runpy.run_path(str(ROOT / "bin/cell"))
runtime = runpy.run_path(str(ROOT / "templates/volume.py"))
services = runpy.run_path(str(ROOT / "templates/services.py"))
runner = runpy.run_path(str(ROOT / "templates/runner.py"))


class VolumeTests(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "demo"
        self.keys = self.home / "keys"
        for path in (self.root, self.keys, self.home / "lima"):
            path.mkdir(mode=0o700)
        (self.keys / "demo.trace.key").write_bytes(os.urandom(32))
        self.generation = "d" * 32
        self.w = Workspace(
            self.root, self.keys, self.generation, "default", create=True
        )
        self.target = SimpleNamespace(name="guest")
        self.guest = Mock()
        self.disk = disks.plan(self.w, self.home, True, None)

    def provision(self, plan=None):
        plan = plan or self.disk
        with plan.attach():
            link = plan.registration / "datadisk"
            self.assertTrue(link.samefile(plan.folder / "disk"))
            plan.open(self.guest, self.target, "/runner")
            self.assertTrue(link.samefile(plan.live / "disk"))
            self.assertNotIn(b"key", str(self.guest.call_args.args).encode())
        self.assertFalse(plan.registration.exists())
        return self.guest.call_args.kwargs["input"]

    def test_locked_standby_handoff_and_recovery(self):
        with self.assertRaises(ValueError), self.disk.attach(standby=True):
            self.fail()
        self.provision()
        clone = self.home / "lima/clone"
        clone.mkdir()
        disk = disks.Volume(self.w, self.home)
        before = disk.binding()
        with patch.object(disks, "_unlock", side_effect=AssertionError):
            with disk.attach(standby=True):
                disk.record(clone)
            claimed = disks.Volume(self.w, self.home)
            self.assertEqual(claimed.binding(), before)
            claimed.check_standby(clone)
            raw = clone / ".cell-volume"
            raw.write_bytes(raw.read_bytes().replace(b" 0 ", b" 1 ", 1))
            with self.assertRaises(ValueError):
                claimed.check_standby(clone)
            shutil.rmtree(clone)
            disks.recover(self.home, self.root)
            self.assertFalse(disk.registration.exists())
            with (
                self.assertRaisesRegex(RuntimeError, "interrupted"),
                disk.attach(standby=True),
            ):
                raise RuntimeError("interrupted")
        self.assertFalse(disk.registration.exists())
        disks.verify(self.w)

    def test_create_resume_and_private_separation(self):
        self.assertIsNone(disks.plan(self.w, self.home, False, None))
        self.assertIsNotNone(disks.plan(self.w, self.home, False, ("queue",)))
        key = self.provision()
        self.assertEqual(len(key), 32)
        self.assertTrue(self.guest.call_args.kwargs["no_start"])
        self.assertEqual(self.guest.call_args.args[-1], "init")
        self.assertNotIn(key, (self.disk.live / "key.enc").read_bytes())
        self.assertIsNone(disks.plan(None, self.home, False, ("queue",)))
        next_disk = disks.plan(self.w, self.home, False, None)
        self.assertFalse(next_disk.config()[0]["format"])
        self.assertEqual(self.provision(next_disk), key)
        self.assertEqual(self.guest.call_args.args[-1], "open")
        other = Workspace(self.root, self.keys, self.generation, "second", create=True)
        second = disks.plan(other, self.home, True, None)
        self.assertNotEqual(self.provision(second), key)
        shutil.copyfile(self.disk.live / "key.enc", second.live / "key.enc")
        with self.assertRaises(ValueError), second.attach():
            self.fail()
        other.remove(self.root, self.keys, "second")
        self.assertFalse(second.live.exists())
        self.assertTrue(self.disk.live.exists())

    def test_failed_first_launch_and_failed_unlock(self):
        self.guest.side_effect = subprocess.CalledProcessError(1, ["guest"])
        with self.assertRaises(subprocess.CalledProcessError):
            self.provision()
        self.assertFalse(self.disk.live.exists())
        self.assertFalse(self.disk.pending.exists())
        self.guest.side_effect = None
        key = self.provision()
        self.guest.side_effect = subprocess.CalledProcessError(1, ["guest"])
        with self.assertRaises(subprocess.CalledProcessError):
            self.provision(disks.plan(self.w, self.home, False, None))
        self.assertEqual(self.guest.call_args.args[-1], "open")
        self.assertEqual(disks._unlock(self.w, self.disk.live), key)
        self.assertFalse(self.disk.registration.exists())

    def test_missing_truncated_and_linked_disk_never_reinitialized(self):
        self.provision()
        disk = self.disk.live / "disk"
        disk.unlink()
        for kind in ("missing", "short", "symlink"):
            if kind == "short":
                disk.write_bytes(b"truncated")
            if kind == "symlink":
                disk.unlink()
                disk.symlink_to(self.disk.live / "key.enc")
            plan = disks.plan(self.w, self.home, True, None)
            self.assertFalse(plan.new)
            with self.assertRaises((OSError, ValueError)), plan.attach():
                self.fail()
        self.assertFalse(self.disk.registration.exists())

    def test_wrapped_key_survives_workspace_rekey(self):
        key = self.provision()
        old = self.disk.live
        with (old / "disk").open("rb+") as fp:
            fp.seek(-4, os.SEEK_END)
            fp.write(b"test")
        old_envelope = (old / "key.enc").read_bytes()
        external = os.urandom(32)
        revision = Workspace.key_info(self.root, self.keys, self.generation)["default"][
            "revision"
        ]
        self.w.rekey(self.root, self.keys, "default", revision, "1password", external)
        self.assertFalse(old.exists())
        with self.assertRaises(WorkspaceLocked):
            Workspace(self.root, self.keys, self.generation, "default")
        token = cell_keys.scoped.set({cell_keys.fingerprint(external): external})
        self.addCleanup(cell_keys.scoped.reset, token)
        w = Workspace(self.root, self.keys, self.generation, "default")
        reopened = disks.plan(w, self.home, False, None)
        self.assertEqual(reopened.name, self.disk.name)
        self.assertNotEqual((reopened.live / "key.enc").read_bytes(), old_envelope)
        self.assertEqual(self.provision(reopened), key)
        with (reopened.live / "disk").open("rb") as fp:
            fp.seek(-4, os.SEEK_END)
            self.assertEqual(fp.read(), b"test")

    def test_rekey_interrupted_before_registry_commit_keeps_disk_usable(self):
        key = self.provision()
        revision = Workspace.key_info(self.root, self.keys, self.generation)["default"][
            "revision"
        ]
        publish = self.w.rekey.__globals__["_write"]

        def interrupt(path, *args):
            if path.name == "registry.enc":
                raise OSError("Interrupted publication")
            publish(path, *args)

        with patch("cell_workspace._write", interrupt):
            with self.assertRaisesRegex(OSError, "Interrupted publication"):
                self.w.rekey(self.root, self.keys, "default", revision, "cell")
        w = Workspace(self.root, self.keys, self.generation, "default")
        disks.verify(w)
        self.assertEqual(self.provision(disks.plan(w, self.home, False, None)), key)

    def test_recover_only_exact_registration(self):
        self.provision()
        path = self.disk.registration
        path.mkdir()
        other = path / "datadisk"
        other.write_bytes(b"not my disk")
        disks.recover(self.home, self.root)
        self.assertEqual(other.read_bytes(), b"not my disk")
        other.unlink()
        os.link(self.disk.live / "disk", other)
        lock = path / "in_use_by"
        lock.symlink_to("unrelated")
        with self.assertRaises(ValueError):
            disks.recover(self.home, self.root)
        lock.unlink()
        disks.recover(self.home, self.root)
        self.assertFalse(path.exists())
        self.assertEqual((self.disk.live / "disk").stat().st_nlink, 1)

    def test_only_one_exact_lima_disk(self):
        spec = self.disk.config()[0]

        def allowed(value, disk=self.disk, **kwargs):
            return "shared_disk_or_copy" not in cell_network.sharing_issues(
                dict(additionalDisks=value, **kwargs), disk
            )

        self.assertTrue(allowed([spec]))
        for bad in (
            [],
            [spec, spec],
            [dict(spec, format=1)],
            [dict(spec, format=False)],
            [dict(spec, name="unrelated")],
            [dict(spec, fsArgs=["x"])],
        ):
            self.assertFalse(allowed(bad))
        self.assertFalse(allowed([spec], None))
        self.assertFalse(allowed([spec], copyToHost=[{}]))

    def test_live_report_checks_original_descriptor_and_registered_inode(self):
        clone = self.home / "lima" / "clone"
        clone.mkdir(mode=0o700)
        self.assertIsNone(disks.recorded_disk(clone))
        with self.disk.attach():
            before = self.disk.config()
            self.disk.record(clone)
            self.disk.open(self.guest, self.target, "/runner")
            recorded = disks.recorded_disk(clone)
            self.assertEqual(recorded.config(), before)
            self.assertNotEqual(recorded.config(), self.disk.config())
            config = dict(additionalDisks=before)
            self.assertNotIn(
                "shared_disk_or_copy", cell_network.sharing_issues(config, recorded)
            )
            self.assertIn("shared_disk_or_copy", cell_network.sharing_issues(config))
            # An unrelated registration with the identical name is insufficient.
            link = self.disk.registration / "datadisk"
            link.unlink()
            other = self.home / "other"
            with other.open("xb") as f:
                os.fchmod(f.fileno(), 0o600)
                f.truncate(disks.SIZE)
            os.link(other, link)
            self.assertIsNone(disks.recorded_disk(clone))
            link.unlink()
            os.link(self.disk.live / "disk", link)
        self.assertIsNone(disks.recorded_disk(clone))

    @unittest.skipUnless(shutil.which("limactl"), "Lima unavailable")
    def test_lima_recognizes_registered_disk(self):
        with self.disk.attach():
            result = subprocess.check_output(
                ["limactl", "disk", "list", "--json"],
                env=dict(os.environ, LIMA_HOME=str(self.home / "lima")),
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            item = json.loads(result)
            self.assertEqual(
                (item["name"], item["format"], item["size"]),
                (self.disk.name, "raw", disks.SIZE),
            )

    def test_cli_and_early_module_loading(self):
        for args in (["--shell"], ["--exec", "true"], []):
            self.assertTrue(cli["parse"](["run", "demo", "--volume", *args]).volume)
        with self.assertRaises(ValueError):
            cli["parse"](["run", "demo", "--volume", "--incognito"])
        checks = cli["guest_checks"](config={"_volume": self.disk})
        self.assertLess(checks.index(b"dm_crypt"), checks.index(b" lock-modules"))
        self.assertNotIn(b"dm_crypt", cli["guest_checks"]())

    def test_worker_only_mounts(self):
        cmd = runner["command"]
        with patch.dict(cmd.__globals__, WORK=self.home):

            def mounts(mode):
                return cmd(1000, 1000, mode, [], self.home / "out")

            self.assertNotIn("/data", mounts("exec"))
            (self.home / "volume-ready").touch()
            for mode in ("exec", "shell", "tools"):
                args = mounts(mode)
                self.assertIn("/data", args)
                self.assertIn("/run/cell-volume/cache", args)
                self.assertNotIn("/run/cell-volume/services", args)
            self.assertNotIn("/data", mounts("work"))

    def test_any_catalogued_service(self):
        conf = dict(
            image="docker.io/library/test:v1@sha256:" + "e" * 64,
            ports=[5500],
            user="2000:2000",
            tmpfs={"/srv/store": 64, "/run": 8},
            volumes={"store": "/srv/store"},
        )

        def parse(**changes):
            return services["pins"](
                json.dumps({"services": {"demo": dict(conf, **changes)}})
            )

        parse()
        for invalid in (
            {"x": "../home"},
            {"../x": "/srv/store"},
            {"x": "/var"},
            {"x": "/srv/store", "y": "/srv/store"},
        ):
            with self.assertRaises(ValueError):
                parse(volumes=invalid)
        dest = "/srv/store"
        private = services["run_args"]("demo", "img", None, conf)
        self.assertTrue(any(a.startswith("--tmpfs=" + dest + ":") for a in private))
        public = services["run_args"]("demo", "img", None, conf, {dest: "test"})
        self.assertIn(
            "--mount=type=volume,src=test,dst=/srv/store,volume-nocopy", public
        )
        self.assertFalse(any(a.startswith("--tmpfs=" + dest + ":") for a in public))
        self.assertTrue(any(a.startswith("--tmpfs=/run:") for a in public))

    def test_real_launch_phase_lock_and_secret_handoff(self):
        (self.home / "logs/locks").mkdir(parents=True)
        args = SimpleNamespace(disk_plan=self.disk)
        stage = cli["stage_storage"]
        with (
            self.disk.attach(),
            cli["cell_inspect"].progress(self.home, "demo"),
            patch.dict(stage.__globals__, guest=self.guest),
        ):
            stage(self.target, args, None)
        self.assertEqual(self.guest.call_args.args[3], "volume")
        self.assertEqual(
            self.guest.call_args.kwargs["input"], disks._unlock(self.w, self.disk.live)
        )

    def test_replay_always_gets_fresh_cache(self):
        cmd = runner["command"]
        (self.home / "volume-ready").touch()
        (self.home / "replay").mkdir()
        (self.home / "replay/plan").write_text(
            json.dumps(dict(fixtures={}, locks={}, kinds={}, preview=None))
        )
        with patch.dict(cmd.__globals__, WORK=self.home):
            args = cmd(1000, 1000, "exec", [], self.home / "out")
            self.assertIn(str(self.home / "cache"), args)
            self.assertIn("/data", args)
            self.assertNotIn("/run/cell-volume/cache", args)
            args = cmd(1000, 1000, "preview", [], self.home / "out")
            self.assertNotIn("/data", args)

    def test_wrong_key_cannot_trigger_format(self):
        open_vol = runtime["open_volume"]
        img = self.home / "data.luks"
        img.write_bytes(b"existing")
        img.chmod(0o600)

        def command(*args, secret=None):
            if args[0] == "findmnt":
                return b"ext4 lima-d0123456789"
            if args[:2] == ("cryptsetup", "open"):
                self.assertEqual(secret, b"x" * 32)
                raise subprocess.CalledProcessError(2, args)
            self.fail("unexpected operation")

        real_lstat = Path.lstat

        def info(path):
            st = real_lstat(path)
            if path == img:
                return SimpleNamespace(
                    st_size=st.st_size,
                    st_nlink=st.st_nlink,
                    st_uid=0,
                    st_mode=st.st_mode,
                )
            return st

        with (
            patch.dict(
                open_vol.__globals__,
                ROOT=self.home / "mount",
                DEVICE=self.home / "mapper",
                Path=lambda name: self.home,
                command=command,
                SIZE=8,
            ),
            patch.object(Path, "is_mount", return_value=True),
            patch.object(Path, "lstat", info),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                open_vol(self.home, None, "d0123456789", "open", b"x" * 32)
            self.assertEqual(img.read_bytes(), b"existing")
            with self.assertRaises(FileExistsError):
                open_vol(self.home, None, "d0123456789", "init", b"x" * 32)
            self.assertFalse((self.home / "volume-ready").exists())

    def test_stop_uses_image_stop_signal_before_disk_unmount(self):
        (self.home / "engine").touch()
        (self.home / "volume-ready").touch()
        (self.home / "service-net").write_text(json.dumps([22, 12, ["queue", "db"]]))
        stop = services["stop"]
        docker = Mock(return_value=subprocess.CompletedProcess([], 0))
        with (
            patch.dict(stop.__globals__, docker=docker),
            patch("subprocess.run") as shutdown,
        ):
            stop(self.home)
        self.assertEqual([c.args[0] for c in docker.call_args_list], ["stop", "stop"])
        self.assertEqual(
            [c.args[-1] for c in docker.call_args_list], ["cell-db", "cell-queue"]
        )
        shutdown.assert_called_once()

    def test_missing_whole_volume_blocks_reinitialization_and_reports(self):
        self.provision()
        disks.verify(self.w)
        self.disk.live.rename(self.home / "offline")
        for requested in (False, True):
            with self.assertRaisesRegex(ValueError, "disk missing"):
                disks.plan(self.w, self.home, requested, None)
        result = cli["cell_recovery"].assess(self.w, None, None, None)
        self.assertFalse(result["healthy"])
        self.assertIn("missing", result["volume"])

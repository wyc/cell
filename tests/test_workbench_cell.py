"""Offline pilot boundary tests. No live guest or provider."""

import contextlib
import hashlib
import io
import json
import os
import stat
from pathlib import Path
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Pilot(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.tmp / "home").mkdir()
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.wb = self.cli["cell_workbench"]
        self.index = "9" * 64
        self.data = b"synthetic"
        pin = hashlib.sha256(self.data).hexdigest()
        image = {"tree": "f" * 64, "layers": [[pin, len(self.data)]]}
        (self.tmp / "workbench-images.json").write_text(
            json.dumps({self.index: {"arm64": image, "amd64": image}})
        )
        (self.tmp / "workbench.py").write_text("fixture")
        self.cached = self.tmp / "home" / ("workbench-" + self.index)

    def test_pilot_uses_1214(self):
        helper = runpy.run_path(str(ROOT / "scripts/test-purple-cell"))
        a = self.cli["parse"](
            ["new", "purple", "--model", helper["MODEL"], "--workbench-stdin"]
        )
        self.assertEqual(a.model, self.cli["MODEL"])
        self.assertTrue(a.workbench_stdin)
        self.assertFalse(self.cli["parse"](["new", "ordinary"]).workbench_stdin)
        self.assertIn("1214-abliterated", a.model)
        for wb in (False, True):
            checked = self.cli["guest_checks"](wb)
            subprocess.run(["bash", "-n"], input=checked, check=True)
        self.assertNotEqual(self.cli["guest_checks"](), self.cli["guest_checks"](True))

    def test_stage_checks_exact_pins_before_publication(self):
        def receive(raw):
            return self.wb.receive(self.tmp, self.tmp, io.BytesIO(raw))

        raw = self.index.encode() + self.data
        self.assertEqual(receive(raw), self.index)
        for bad in [b"a" * 64 + self.data, raw[:-1], raw + b"x", raw[:-1] + b"x"]:
            with self.assertRaises(ValueError):
                receive(bad)
            self.assertEqual(self.cached.read_bytes(), self.data)

    def test_boot_measurement_is_bound_to_verifier_mount_boot_and_tree(self):
        api = runpy.run_path(str(ROOT / "templates/workbench.py"))
        script = (ROOT / "templates/workbench.py").read_bytes()
        digest = hashlib.sha256(script).hexdigest()
        root = Path("/opt/worker-" + self.index)
        result = self.tmp / "result"
        unit = self.tmp / "cell-workbench.service"
        (self.tmp / "multi-user.target.wants").mkdir()
        identity = dict(path=str(root), boot="one", mount="12", inode=34, device=56)
        tree = "a" * 64
        with (
            patch.dict(
                api["main"].__globals__,
                UNIT=unit,
                VERIFIER=self.tmp / "measure.py",
                RESULT=result,
                check_root=Mock(),
                check_owner=Mock(),
                measure=Mock(return_value=tree),
                mount_identity=Mock(return_value=identity),
            ) as scope,
            patch("subprocess.run") as command,
        ):
            api["prepare"](root, script)
            self.assertIn("boot " + str(root), unit.read_text())
            self.assertEqual(
                (self.tmp / "multi-user.target.wants" / unit.name).resolve(),
                unit.resolve(),
            )
            self.assertFalse(result.exists())
            api["main"]("boot", str(root))
            self.assertEqual(command.call_args.args[0][2], "remount,bind,ro")
            self.assertEqual(api["checked_tree"](root, digest), (tree, "boot-verified"))
            self.assertEqual(
                command.call_args.args[0], ["/usr/bin/systemctl", "start", unit.name]
            )
            scope["measure"].assert_called_once_with(root)
            for change in (dict(boot="two"), dict(mount="13"), dict(inode=35)):
                scope["mount_identity"].return_value = identity | change
                with self.assertRaisesRegex(ValueError, "boot or mount changed"):
                    api["checked_tree"](root, digest)
            scope["mount_identity"].return_value = identity
            with (
                patch("os.path.lexists", return_value=True),
                self.assertRaisesRegex(ValueError, "Changed Workbench tree"),
            ):
                api["main"]("b" * 64, "slot=" + self.index, "check", digest)
            result.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "Invalid Workbench result"):
                api["checked_tree"](root, digest)
            command.side_effect = subprocess.CalledProcessError(1, "systemctl")
            with self.assertRaises(subprocess.CalledProcessError):
                api["checked_tree"](root, digest)
            self.assertEqual(api["checked_tree"](root, "e" * 64), (tree, "ready"))
            unit.unlink()
            self.assertEqual(api["checked_tree"](root, digest), (tree, "ready"))
            self.assertEqual(scope["measure"].call_count, 3)

    def test_measurement_rejects_writable_or_unexpected_root(self):
        api = runpy.run_path(str(ROOT / "templates/workbench.py"))
        with self.assertRaisesRegex(ValueError, "path"):
            api["boot"](Path("/opt/worker/../other"))
        with (
            patch("os.statvfs", return_value=Mock(f_flag=0)),
            self.assertRaisesRegex(ValueError, "writable"),
        ):
            api["mount_identity"](Path("/opt/worker"))

    def test_guest_hashes_each_layer_before_extraction(self):
        unpack = runpy.run_path(str(ROOT / "templates/workbench.py"))["unpack"]
        data = b"a" * (1024**2 + 17)
        layer = hashlib.sha256(data).hexdigest() + ":" + str(len(data))
        with (
            patch("pwd.getpwnam", return_value=Mock(pw_uid=1000, pw_gid=1000)),
            patch("os.chown"),
            patch("tempfile.TemporaryFile", side_effect=lambda **kw: io.BytesIO()),
            patch("subprocess.run") as tar,
        ):
            for invalid in (data[:-1], data[:-1] + b"x"):
                with self.assertRaises(ValueError):
                    unpack(io.BytesIO(invalid), self.tmp, [layer])
            tar.assert_not_called()
            tar.side_effect = lambda *a, **kw: self.assertEqual(
                kw["stdin"].read(), data
            )
            unpack(io.BytesIO(data), self.tmp, [layer])
            tar.assert_called_once()

    def test_measure_preserves_tree_pin_and_propagates_parallel_errors(self):
        api = runpy.run_path(str(ROOT / "templates/workbench.py"))
        measure = api["measure"]
        root = self.tmp / "fixture"
        root.mkdir()
        (root / "nested").mkdir()
        (root / "link").symlink_to("../missing")
        for n in (0, 1, 65535, *range(65536, 65564)):
            (root / "nested" / str(n)).write_bytes(b"a" * n)
        entries = {}
        for path in root.rglob("*"):
            mode = stat.S_IMODE(path.lstat().st_mode)
            if path.is_symlink():
                kind = "s:" + os.readlink(path)
            elif path.is_dir():
                kind = "d"
            else:
                kind = "f:" + hashlib.sha256(path.read_bytes()).hexdigest()
            entries[path.relative_to(root).as_posix()] = [mode, kind]
        pin = hashlib.sha256(
            json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        for uid, gid in ((1, 0), (0, 1)):
            with self.assertRaisesRegex(ValueError, "ownership"):
                api["check_owner"](Mock(st_uid=uid, st_gid=gid))
        with patch.dict(measure.__globals__, check_owner=Mock()):
            self.assertEqual(measure(root), pin)
            with patch.object(
                hashlib, "file_digest", side_effect=OSError("read failed")
            ):
                with self.assertRaisesRegex(OSError, "read failed"):
                    measure(root)
            large = root / "nested/65536"
            large.write_bytes(b"b" * 65536)
            self.assertNotEqual(measure(root), pin)
            large.chmod(0o666)
            with self.assertRaisesRegex(ValueError, "permissions"):
                measure(root)
            large.chmod(0o600)
            os.link(large, root / "hardlink")
            with self.assertRaisesRegex(ValueError, "Unexpected"):
                measure(root)

    def test_reuse_and_reject_bad_guest(self):
        guest = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=b"ready\n"))
        self.wb.install(self.tmp, self.tmp, guest, "purple", self.index)
        self.assertEqual(guest.call_count, 1)
        guest.return_value.stdout = b"wrong\n"
        with self.assertRaises(ValueError):
            self.wb.install(self.tmp, self.tmp, guest, "purple", self.index)
        guest.return_value.stdout = b"missing\n"
        self.cached.write_bytes(self.data)
        self.wb.install(self.tmp, self.tmp, guest, "purple", self.index)
        self.assertIn("install", guest.call_args.args)
        self.assertEqual(guest.call_count, 4)

    def test_only_tool_process_gets_image(self):
        command = runpy.run_path(str(ROOT / "templates/runner.py"))["command"]
        with patch.dict(command.__globals__, WORKBENCH=True):
            for role in ("work", "verify", "test", "preflight"):
                self.assertNotIn(
                    "/opt/worker/usr", command(1000, 1000, role, [], "/out")
                )
            cmd = command(1000, 1000, "tools", [], "/out")
            for path in ("/usr", "/opt/rust"):
                i = cmd.index("/opt/worker" + path)
                self.assertEqual(cmd[i - 1], "--ro-bind")
                self.assertEqual(cmd[i + 1], path)
            self.assertIn("--unshare-net", cmd)
            self.assertIn("CARGO_NET_OFFLINE", cmd)
            for name in ("CARGO_HOME", "CARGO_TARGET_DIR", "PYTEST_ADDOPTS"):
                value = cmd[cmd.index(name) + 1]
                self.assertIn("/home/agent/.cache/", value)
                self.assertNotIn("/work/", value)
            self.assertEqual(cmd[cmd.index("PYTHONDONTWRITEBYTECODE") + 1], "1")
            for forbidden in (
                "--proc",
                "/opt/runtime",
                "/run/link",
                "OPENCODE_CONFIG_CONTENT",
            ):
                self.assertNotIn(forbidden, cmd)

    def test_release_labels_are_immutable_and_ordered(self):
        version = runpy.run_path(str(ROOT / "scripts/pin-purple"))["pin_version"]
        pins = {"old": {"version": "0.1.9"}, "newer": {"version": "0.1.10"}}
        self.assertEqual(version(pins, "old", None), "0.1.9")
        self.assertEqual(version(pins, "new", None), "0.1.11")
        self.assertEqual(version(pins, "new", "0.2.0"), "0.2.0")
        for index, requested in (
            ("old", "0.2.0"),
            ("new", "0.1.10"),
            ("new", "0.1.8"),
            ("new", "0.02.0"),
            ("new", "latest"),
        ):
            with self.assertRaises(ValueError):
                version(pins, index, requested)

    def test_inspect_stopped_pin(self):
        registry = self.tmp / "workbench-images.json"
        pins = json.loads(registry.read_text())
        pins[self.index]["version"] = "0.1.0"
        registry.write_text(json.dumps(pins))
        version = self.wb.versions(self.tmp)["sha256:" + self.index]
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.cli["cell_inspect"].report(
                "purple",
                "Stopped",
                self.tmp / "no-socket",
                True,
                workbench=self.index,
                workbench_version=version,
                cell_version="3.1.0",
            )
        self.assertEqual(json.loads(out.getvalue())["cell_version"], "3.1.0")
        self.assertEqual(json.loads(out.getvalue())["workbench_version"], "0.1.0")
        pins["a" * 64] = pins[self.index]
        registry.write_text(json.dumps(pins))
        with self.assertRaises(ValueError):
            self.wb.versions(self.tmp)
        self.assertEqual(
            json.loads(out.getvalue())["workbench"], "sha256:" + self.index
        )

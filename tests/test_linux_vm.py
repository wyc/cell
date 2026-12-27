"""Linux VM lifecycle without touching KVM, user cells or the network."""

import contextlib
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch, call

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
linux = cli["cell_linux"]


class LinuxVM(unittest.TestCase):
    def test_kvm_probe_closes_both_fds(self):
        with (
            patch("os.open", return_value=7),
            patch("os.close") as close,
            patch("fcntl.ioctl", side_effect=[12, 8]) as ioctl,
        ):
            linux.check_kvm()
        self.assertEqual(ioctl.call_args_list, [call(7, 0xAE00), call(7, 0xAE01)])
        self.assertEqual(close.call_args_list, [call(8), call(7)])

    def test_qemu_probe_requires_native_acceleration(self):
        for arch in ("aarch64", "x86_64"):
            with (
                patch("platform.machine", return_value=arch),
                patch("shutil.which", return_value="/fixture"),
                patch(
                    "subprocess.run",
                    return_value=Mock(returncode=0, stdout=b"tcg", stderr=b""),
                ) as run,
                patch.object(linux, "check_kvm") as kvm,
            ):
                with self.assertRaisesRegex(ValueError, "acceleration"):
                    linux.preflight()
                kvm.assert_not_called()
                run.return_value.stdout = (
                    b"Accelerators supported in QEMU binary:\ntcg\nkvm\n"
                )
                self.assertEqual(linux.preflight(), arch)
                self.assertEqual(run.call_args.args[0][0], "qemu-system-" + arch)
                kvm.assert_called_once()

    def test_no_emulation_fallback(self):
        for responses in ([11], [12, PermissionError()]):
            with (
                patch("os.open", return_value=7),
                patch("os.close") as close,
                patch("fcntl.ioctl", side_effect=responses),
                self.assertRaisesRegex(ValueError, "KVM"),
            ):
                linux.check_kvm()
            close.assert_called_once_with(7)

    def test_reject_shared_or_routed_network(self):
        for current, names in [("net:[99]", ["lo"]), ("net:[100]", ["lo", "eth0"])]:
            with (
                patch("os.readlink", return_value=current),
                patch("socket.if_nameindex", return_value=list(enumerate(names))),
                self.assertRaisesRegex(ValueError, "namespace|loopback"),
            ):
                linux.private_network("net:[99]")

    def test_gateway_is_a_sibling_with_its_own_network(self):
        flags = linux.gateway(Path("/opt/cell"), dict(policy=None, retention="memory"))
        self.assertIn("--unshare-net", flags)
        self.assertIn("--unshare-pid", flags)
        self.assertNotIn("--bind", flags)
        self.assertNotIn("/dev/kvm", flags)

    def test_vm_helper_has_standard_devices_and_only_kvm_from_host(self):
        flags = linux.vm_sandbox(7)
        self.assertIn("--unshare-net", flags)
        dev = flags.index("--dev")
        self.assertGreater(dev, flags.index("--bind"))
        self.assertEqual(
            flags[dev : dev + 5],
            ["--dev", "/dev", "--dev-bind-try", "/dev/kvm", "/dev/kvm"],
        )
        self.assertNotIn("--dev-bind", flags)

    def test_lab_passes_private_resolver_to_device_probe(self):
        lab = (ROOT / "scripts/linux-lab").read_text()
        code = lab.split("<<'PY'\n", 1)[1].split("\nPY", 1)[0]

        def probe(argv, *, pass_fds, **kwargs):
            (fd,) = pass_fds
            self.assertEqual(argv[argv.index("--ro-bind-data") + 1], str(fd))
            self.assertEqual(os.read(fd, 128), linux.VM_RESOLVER)

        with (
            patch("subprocess.run", side_effect=probe) as run,
            patch.object(sys, "path", sys.path.copy()),
        ):
            exec(code, {})
        run.assert_called_once()

    def test_lima_gets_an_isolated_resolver_after_masking_run(self):
        for target in ("/etc/resolv.conf", "/run/systemd/resolve/stub-resolv.conf",
                       "/run/systemd/resolve/resolv.conf"):
            with self.subTest(target=target), patch.object(
                Path, "resolve", return_value=Path(target)
            ):
                flags = linux.vm_sandbox(9)
                self.assertEqual(flags[-5:], [
                    "--tmpfs", "/run", "--ro-bind-data", "9", target,
                ])
                self.assertEqual(linux.VM_RESOLVER, b"nameserver 127.0.0.1\n")

    def test_first_near_launch_needs_approval_before_broker_binding(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "keys").mkdir()
        model = cli["MODEL"]
        pins = dict(compose=["a" * 64], gateway=["b" * 64])
        with (
            patch("sys.platform", "linux"),
            patch.dict(
                cli["dispatch"].__globals__,
                HOME=home, KEYS=home / "keys", CELLS=home / "cells",
                cfg=lambda root: {"model": model},
                inspect_near=lambda: pins,
                interactive_setup=lambda: True,
            ),
            patch.object(cli["cell_prompt"], "ask", side_effect=["", "trust"]) as ask,
            patch.object(linux, "isolate", side_effect=StopIteration) as start,
        ):
            run = cli["parse_cli"](["run", "demo"])
            with self.assertRaisesRegex(cli["ModelSetupError"], "in a terminal"):
                cli["dispatch"](cli["parse_cli"](["run", "demo", "task"]))
            ask.assert_not_called()
            with self.assertRaisesRegex(cli["ModelSetupError"], "declined"):
                cli["dispatch"](run)
            start.assert_not_called()
            for _ in range(2):
                with self.assertRaises(StopIteration):
                    cli["dispatch"](run)
                self.assertEqual(start.call_args.args[0], cli["policy"](model))
            self.assertEqual(ask.call_count, 2)

    def test_control_channel_passes_sockets_and_command_stdio(self):
        import socket
        import subprocess
        import threading
        from concurrent.futures import ThreadPoolExecutor

        with tempfile.TemporaryDirectory() as d:
            exe = Path(d) / "limactl"
            exe.write_text('#!/bin/sh\ncase "$1" in fail) exit 23;; *) cat;; esac\n')
            exe.chmod(0o700)
            parent, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            with (
                patch.dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"]),
                patch.object(linux, "_control", parent),
            ):
                worker = threading.Thread(
                    target=linux.serve_vm, args=(child,), daemon=True
                )
                worker.start()
                try:
                    with linux.vm_socket() as sock:
                        self.assertEqual(sock.family, socket.AF_INET)
                        self.assertFalse(os.get_inheritable(sock.fileno()))

                    def echo(n):
                        buf = bytes([n]) * 100000
                        return (
                            linux.lima(
                                "shell", input=buf, capture_output=True, timeout=4
                            ).stdout
                            == buf
                        )

                    with ThreadPoolExecutor(2) as pool:
                        self.assertEqual(list(pool.map(echo, (1, 2))), [True, True])
                    with self.assertRaises(subprocess.CalledProcessError) as err:
                        linux.lima("fail", capture_output=True, timeout=3)
                    self.assertEqual(err.exception.returncode, 23)
                finally:
                    parent.send(b"")
                    worker.join(2)
                    parent.close()
                    child.close()
                self.assertFalse(worker.is_alive())

    def test_vm_checks_run_without_model_and_remove_clone(self):
        self.exercise()

    def test_failure_also_removes_clone(self):
        with self.assertRaisesRegex(ValueError, "failed fixture"):
            self.exercise(fail=True)

    def exercise(self, fail=False):
        self.assertEqual(cli["parse"](["test-vm"]).cmd, "test-vm")
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            home = Path(tmp)
            (home / "cells").mkdir()
            (home / "home/tmp").mkdir(parents=True)
            vms = {cli["BASE"]: "Stopped"}

            def lima(cmd, *args, **kw):
                if cmd == "clone":
                    self.assertEqual(args[0], cli["BASE"])
                    self.assertIn("--mount-none", args)
                    (home / "lima" / args[1]).mkdir(parents=True)
                    vms[args[1]] = "Stopped"
                else:
                    self.assertEqual(cmd, "delete")
                    self.assertRegex(args[-1], r"^cellp-[0-9a-f]{20}$")
                    self.assertNotEqual(args[-1], cli["BASE"])
                    (home / "lima" / args[-1] / ".cell-owner").unlink()
                    (home / "lima" / args[-1]).rmdir()
                    del vms[args[-1]]

            checks = Mock(side_effect=ValueError("failed fixture") if fail else None)
            network = Mock()
            stack.enter_context(patch("sys.platform", "linux"))
            stack.enter_context(patch.object(sys, "argv", ["cell", "test-vm"]))
            isolate = stack.enter_context(patch.object(linux, "isolate"))
            stack.enter_context(patch.object(linux, "preflight", return_value="x86_64"))
            stack.enter_context(patch("builtins.print"))
            stack.enter_context(
                patch.dict(
                    cli["main"].__globals__,
                    HOME=home,
                    CELLS=home / "cells",
                    ready_base=lambda *, offline: (
                        contextlib.nullcontext() if offline else self.fail()
                    ),
                    vm_states=vms.copy,
                    lima=lima,
                    check_network=network,
                    check_privacy=checks,
                    policy=Mock(side_effect=AssertionError),
                    port=lambda used: 50000 + len(used),
                )
            )
            try:
                cli["main"]()
            finally:
                isolate.assert_called_once()
                self.assertIsNone(isolate.call_args.args[0])
                network.assert_called_once()
                self.assertEqual(vms, {cli["BASE"]: "Stopped"})
                self.assertEqual(list((home / "cells").iterdir()), [])
            self.assertEqual([c.args[-1] for c in checks.call_args_list], [False, True])

    def test_private_linux_uses_new_clone_and_never_reuses_a_stale_vm(self):
        root = Path("/example/cells/demo")
        c = dict(ssh=50200, port=50100, generation="1" * 32)
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        inventory = {"cell-demo": "Stopped"}
        actions = []

        def lima(action, *args, **kw):
            actions.append(action)
            if action == "clone":
                self.assertEqual(args[0], cli["BASE"])
                (home / "lima" / args[1]).mkdir(parents=True)
                inventory[args[1]] = "Stopped"
            elif action == "delete":
                (home / "lima" / args[-1] / ".cell-owner").unlink()
                (home / "lima" / args[-1]).rmdir()
                inventory.pop(args[-1])

        with (
            patch("sys.platform", "linux"),
            patch.dict(
                cli["main"].__globals__,
                lima=lima,
                HOME=home,
                vm_states=inventory.copy,
                ready_base=lambda *, offline: contextlib.nullcontext(),
                lock=lambda *_: contextlib.nullcontext(),
                session=lambda *_: contextlib.nullcontext(),
            ),
        ):
            with cli["execution_vm"](root, c) as work:
                self.assertNotEqual(work, root)
            with self.assertRaisesRegex(ValueError, "cancel"):
                with cli["execution_vm"](root, c) as work:
                    self.assertNotEqual(work, root)
                    self.assertIn(cli["vm_name"](work.name), inventory)
                    raise ValueError("cancel")
            self.assertEqual(inventory, {"cell-demo": "Stopped"})
            inventory[cli["vm_name"](work.name)] = "Running"
            with self.assertRaisesRegex(ValueError, "in use"):
                with cli["execution_vm"](root, c):
                    self.fail("resumed a stale guest")
            self.assertEqual(actions, ["clone", "delete", "clone", "delete"])

    def test_native_guest_only_and_no_sharing(self):
        config = dict(
            arch="x86_64",
            portForwards=[
                dict(
                    proto="any", ignore=True, guestIP="0.0.0.0", guestIPMustBeZero=False
                )
            ],
        )
        with patch("platform.machine", return_value="x86_64"):
            linux.check_config(config)
            for change in [
                dict(arch="aarch64"),
                dict(portForwards=[]),
                dict(additionalDisks=["data"]),
                dict(portForwards=[dict(ignore=True, proto="tcp", guestPort=80)]),
                dict(ssh=dict(forwardX11=True)),
            ]:
                with self.subTest(change=change), self.assertRaises(ValueError):
                    linux.check_config(config | change)

    def test_guest_rejects_qemu_mounts_and_unprivileged_builder_can_read_cli(self):
        checks = (ROOT / "templates/cell-check").read_text()
        for fs in ("9p", r"fuse\.sshfs", "virtiofs"):
            self.assertIn(fs, checks)
        script = (ROOT / "templates/provision.sh").read_text()
        self.assertNotIn(
            'npm install --prefix /opt/runtime -g --no-audit --no-fund "$STAGE/cli.tgz"',
            script,
        )

    def test_linux_lab_archive_is_source_only(self):
        import io
        import subprocess
        import tarfile

        helper = ROOT / "scripts/test-linux-vm"
        self.assertTrue(helper.is_file())
        data = subprocess.check_output([helper, "--pack"])
        with tarfile.open(fileobj=io.BytesIO(data)) as archive:
            names = archive.getnames()
            for required in (
                "setup-host.sh",
                "bin/cell",
                "bin/near-models.json",
                "bin/cell_linux.py",
                "bin/cell_cli.py",
                "bin/cell_prompt.py",
                "bin/cell_mounts.py",
                "bin/cell_watchdog.py",
                "bin/cell_lifecycle.py",
                "tests/test_watchdog.py",
                "tests/lifecycle_smoke.py",
                "scripts/linux-lab",
                "scripts/linux-development",
                "scripts/check-development",
                "scripts/check-service-startup",
                "tests/test_replay.py",
                "bin/cell_replay.py",
                "bin/cell_preview.py",
                "templates/replay.py",
                "templates/networks.json",
                "templates/services.py",
                "templates/services.json",
                "scripts/linux-deps.sh",
                "scripts/install-linux",
                "scripts/install-linux-node",
                "scripts/validate-linux",
                "scripts/qualify-release",
                "scripts/install-status.py",
                "tests/linux_smoke.py",
                "templates/runner.py",
                "model/near.bundle.mjs",
            ):
                self.assertIn(required, names)
            for f in archive:
                self.assertTrue(f.isfile() and not f.pax_headers)
                self.assertNotIn("node_modules", f.name)
                self.assertFalse(
                    f.name.endswith((".key", ".db", ".pyc", ".jsonl", ".pem"))
                )
                self.assertFalse(f.uname or f.gname)
                self.assertEqual(f.mtime, 0)

    def test_stale_disposable_blocks_success_and_can_be_cleaned(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "demo"
        root.mkdir()
        (root / "config.json").touch()
        c = dict(generation="a" * 32)
        vm = "cellp-" + c["generation"][:20]
        path = root.parent / "lima" / vm
        path.mkdir(parents=True)
        cli["life"].claim(path, c["generation"])
        state = {vm: "Stopped", "cell-demo": "Stopped"}

        def lima(*args, **kw):
            self.assertEqual(args[0], "delete")
            self.assertEqual(args[-1], vm)
            (path / ".cell-owner").unlink()
            path.rmdir()
            del state[vm]

        with (
            patch("sys.platform", "linux"),
            patch.dict(
                cli["main"].__globals__,
                lima=lima,
                HOME=root.parent,
                state=lambda name: state.get(name, "missing"),
                cfg=lambda root: c,
            ),
        ):
            self.assertEqual(cli["display_state"](root), "Disposable Stopped")
            with patch("builtins.print"):
                cli["lifecycle"](root, cli["parse"](["stop", "demo"]))
            self.assertEqual(cli["disposable_state"](root), "missing")
            self.assertEqual(state, {"cell-demo": "Stopped"})

    def test_qemu_and_hostagent_must_run_in_this_network_namespace(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proc = root / "proc"
            ns = root / "net"
            ns.touch()
            self.enterContext(patch.object(linux, "_namespace", str(ns)))
            for pid in ("self", "42", "43"):
                path = proc / pid / "ns"
                path.mkdir(parents=True)
                (path / "net").symlink_to(ns)
            (root / "ha.pid").write_text("42")
            (root / "qemu.pid").write_text("43\n")
            args = proc / "43/cmdline"
            for machine in ("q35", "virt"):
                args.write_bytes(
                    b"qemu\0-machine\0"
                    + machine.encode()
                    + b",accel=kvm,gic-version=3\0-pidfile\0"
                    + bytes(root / "qemu.pid")
                    + b"\0"
                )
                linux.check_running(root, proc)
            for pid in ("42", "43"):
                net = proc / pid / "ns/net"
                net.unlink()
                net.symlink_to(root / "wrong")
                with self.assertRaisesRegex(ValueError, "namespace"):
                    linux.check_running(root, proc)
                net.unlink()
                net.symlink_to(ns)
            args.write_bytes(args.read_bytes().replace(b"accel=kvm", b"accel=tcg"))
            with self.assertRaisesRegex(ValueError, "KVM"):
                linux.check_running(root, proc)

    def partial_fixture(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("archive", "lima", "cells"):
            (home / folder).mkdir()
        generation = "a" * 32
        path = home / "lima" / ("cellp-" + generation[:20])
        self.enterContext(patch("sys.platform", "linux"))
        self.enterContext(
            patch.dict(
                cli["main"].__globals__,
                HOME=home,
                CELLS=home / "cells",
                ARCHIVE=home / "archive",
                state=lambda _: "Broken",
                lima=Mock(side_effect=AssertionError),
            )
        )
        return home, path, generation

    def partial_files(self, path):
        path.mkdir()
        for name in ("cidata.iso", "disk", "cloud-config.yaml"):
            (path / name).write_bytes(b"fixture")

    def test_gc_preserves_incomplete_unregistered_disk_outside_inventory(self):
        home, path, generation = self.partial_fixture()
        self.partial_files(path)
        cli["life"].claim(path, generation)
        before = (path / "disk").stat().st_ino
        with patch("builtins.print") as report:
            cli["dispatch"](cli["parse"](["system", "gc"]))
            self.assertIn("would quarantine", str(report.call_args_list))
            self.assertTrue(path.is_dir())
            with cli["lock"]("_test_vm"):
                cli["collect"](True)
            self.assertTrue(path.is_dir())
            cli["dispatch"](cli["parse"](["system", "gc", "--apply"]))
            cli["collect"](True)
        self.assertFalse(path.exists())
        (target,) = (home / "archive").iterdir()
        self.assertEqual(target.stat().st_mode & 0o777, 0o700)
        self.assertEqual((target / path.name / "disk").stat().st_ino, before)
        self.assertTrue(cli["life"].owned(target / path.name, generation))

    def test_gc_leaves_ambiguous_and_active_entries_alone(self):
        home, path, generation = self.partial_fixture()
        self.partial_files(path)
        with patch("builtins.print"):
            cli["collect"](True)
            self.assertTrue(path.is_dir())
            cli["life"].claim(path, generation)
            for extra in ("lima.yaml", "qemu.pid", "ha.sock", "unknown"):
                (path / extra).touch()
                cli["collect"](True)
                self.assertTrue(path.is_dir())
                (path / extra).unlink()
            (path / "disk").rename(home / "other")
            (path / "disk").symlink_to(home / "other")
            cli["collect"](True)
            self.assertTrue(path.is_dir())
            (path / "disk").unlink()
            (home / "other").rename(path / "disk")
            with patch.dict(cli["main"].__globals__, state=lambda _: "Running"):
                cli["collect"](True)
            self.assertTrue(path.is_dir())
            root = home / "cells/box"
            root.mkdir()
            (root / "config.json").touch()
            with (
                cli["lock"]("box"),
                patch.dict(
                    cli["main"].__globals__, cfg=lambda _: dict(generation=generation)
                ),
            ):
                cli["collect"](True)
            self.assertTrue(path.is_dir())
            self.assertFalse(list((home / "archive").iterdir()))

    def test_failed_clone_without_yaml_preserves_disk_and_original_error(self):
        home, path, generation = self.partial_fixture()
        c = dict(generation=generation, ssh=51234)

        def fail(action, *args, **kw):
            self.assertEqual(action, "clone")
            self.partial_files(path)
            raise ValueError("fixture clone interrupted")

        with (
            patch.dict(
                cli["main"].__globals__,
                lima=fail,
                vm_states=dict,
                ready_base=lambda **kw: contextlib.nullcontext(),
            ),
            self.assertRaisesRegex(ValueError, "fixture clone interrupted"),
            cli["disposable_clone"](cli["private_vm"](home / "box", c), c),
        ):
            self.fail("partial guest was handed off")
        self.assertFalse(path.exists())
        self.assertEqual(len(list((home / "archive").glob("*/*/disk"))), 1)

    def test_clone_failure_after_disk_creation_is_cleaned(self):
        vms = set()
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        c = dict(ssh=50200, generation="6" * 32)

        def lima(cmd, *args, **kw):
            if cmd == "clone":
                (home / "lima" / args[1]).mkdir(parents=True)
                vms.add(args[1])
                raise ValueError("partial clone")
            self.assertEqual(cmd, "delete")
            (home / "lima" / args[-1] / ".cell-owner").unlink()
            (home / "lima" / args[-1]).rmdir()
            vms.remove(args[-1])

        with patch.dict(
            cli["main"].__globals__,
            lima=lima,
            HOME=home,
            vm_states=lambda: dict.fromkeys(vms, "Broken"),
            ready_base=lambda **kw: contextlib.nullcontext(),
            lock=lambda *_: contextlib.nullcontext(),
        ):
            with self.assertRaisesRegex(ValueError, "partial clone"):
                with cli["disposable_clone"](cli["private_vm"](home / "fake", c), c):
                    self.fail()
            self.assertFalse(vms)

    def test_lab_uses_packaged_bwrap_profile_only_for_restricted_ubuntu(self):
        import subprocess

        lab = (ROOT / "scripts/linux-lab").read_text()
        self.assertIn("check_namespaces() {", lab)
        snippet = lab[
            lab.index("check_namespaces() {") : lab.index("\ncheck_namespaces\n")
        ]
        self.assertNotIn("sysctl -w", lab)
        for restricted, existing, initial, after, success, install in [
            (1, False, True, True, True, False),
            (1, False, False, True, True, True),
            (1, False, False, False, False, True),
            (1, True, False, True, False, False),
            (0, False, False, True, False, False),
        ]:
            with tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                (folder / "restricted").write_text(str(restricted))
                if existing:
                    (folder / "profile").touch()
                test = (
                    snippet.replace(
                        "/proc/sys/kernel/apparmor_restrict_unprivileged_userns",
                        str(folder / "restricted"),
                    )
                    .replace(
                        "/etc/apparmor.d/bwrap-userns-restrict", str(folder / "profile")
                    )
                    .replace("/usr/bin/bwrap", "probe")
                )
                script = (
                    """
set -eu
probe() { if [[ -e loaded ]]; then return "$after"; else return "$initial"; fi; }
sudo() {
  echo "$@" >> calls
  case "$1" in
    apparmor_parser) touch loaded ;;
  esac
}
"""
                    + test
                    + "\ncheck_namespaces\n"
                )
                result = subprocess.run(
                    ["bash", "-c", script],
                    cwd=tmp,
                    capture_output=True,
                    env=dict(
                        os.environ,
                        initial=str(int(not initial)),
                        after=str(int(not after)),
                    ),
                )
                self.assertEqual(result.returncode == 0, success, result.stderr)
                calls = (
                    (folder / "calls").read_text()
                    if (folder / "calls").exists()
                    else ""
                )
                self.assertEqual("apparmor_parser" in calls, install)
                if install:
                    self.assertIn("apparmor-profiles", calls)
                    self.assertIn(
                        "/usr/share/apparmor/extra-profiles/bwrap-userns-restrict",
                        calls,
                    )

    def test_native_install_preserves_policy_and_requires_namespace(self):
        import subprocess

        installer = (ROOT / "scripts/install-linux").read_text()
        # Simulate the host and intercept all system commands, including sudo.
        steps = installer[installer.index(". ./scripts/linux-deps.sh") :].replace(
            "/usr/bin/bwrap", "probe"
        ).replace("./scripts/check-linux", "run_checks")
        harness = """
set -eu
review=0
uname() { echo x86_64; }
sudo() { echo "sudo $*"; }
probe() { return "$probe_result"; }
limactl() { echo "limactl version $version_result"; }
cell() { echo "cell $*"; }
run_checks() { echo checks; }
"""
        for probe, version, success in [
            (0, "2.2.1", True), (1, "2.2.1", False), (0, "1.0.0", False)
        ]:
            result = subprocess.run(
                ["bash", "-c", harness + steps],
                cwd=ROOT,
                env=dict(os.environ, probe_result=str(probe), version_result=version),
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode == 0, success, result.stderr)
            self.assertIn("qemu-system-x86 ovmf", result.stdout)
            self.assertNotIn(" -y ", result.stdout)
            self.assertNotIn("apparmor_parser", result.stdout)
            self.assertEqual("sudo ./setup-host.sh" in result.stdout, success)
            self.assertEqual("cell test vm" in result.stdout, success)

    def test_native_profile_review_and_rollback(self):
        import subprocess

        script = (ROOT / "scripts/install-linux").read_text()
        review = script[script.index("review_bwrap() (") : script.index("echo 'Installing QEMU")]
        review = review.replace("! -t 0 || ", "").replace(
            "/etc/apparmor.d/bwrap-userns-restrict", "$PWD/existing"
        ).replace("/etc/.cell-bwrap.", "$PWD/.cell-bwrap.")
        harness = """
set -eu
sysctl() { echo 1; }
apt-get() { echo download; }
dpkg-deb() { echo fixture; }
tar() { cat; }
probe_network() { echo probe; [[ $scenario != denied ]]; }
sudo() {
  case $1 in
    apparmor_parser) echo "parser $3"; [[ $scenario != conflict ]] ;;
    ln) echo persist; [[ $scenario != collision ]] ;;
    mktemp|install|cat|rm|rmdir) "$@" ;;
    *) exit 99 ;;
  esac
}
"""
        for scenario in ("cancel", "existing", "conflict", "denied", "collision", "ok"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as d:
                if scenario == "existing":
                    (Path(d) / "existing").touch()
                proc = subprocess.run(
                    ["bash", "-c", harness + review + "\nreview_bwrap\n"],
                    env=dict(os.environ, scenario=scenario, TMPDIR=d),
                    cwd=d,
                    text=True,
                    input="\n" if scenario == "cancel" else "enable\n",
                    capture_output=True,
                )
                self.assertEqual(proc.returncode == 0, scenario == "ok", proc.stderr)
                self.assertEqual("download" in proc.stdout, scenario != "existing")
                self.assertEqual("parser -a" in proc.stdout, scenario not in ("cancel", "existing"))
                self.assertEqual("parser -R" in proc.stdout, scenario in ("denied", "collision"))
                self.assertEqual("persist" in proc.stdout.splitlines(), scenario in ("collision", "ok"))
                self.assertEqual(sorted(os.listdir(d)), ["existing"] if scenario == "existing" else [])

    def test_linux_service_home_is_managed_by_installer(self):
        installer = (ROOT / "setup-host.sh").read_text()
        self.assertIn('useradd -M -d "$CELL_ROOT/home"', installer)
        self.assertIn('install -d -m 700 "$CELL_ROOT/home"', installer)

    def test_mac_lab_log_survives_teardown_and_records_failures(self):
        import subprocess

        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            scripts = tmp / "scripts"
            scripts.mkdir()
            script = scripts / "test-linux-vm"
            source = (ROOT / "scripts/test-linux-vm").read_text()
            # Only exercise the host wrapper. No Lima or VM on this host.
            script.write_text(
                source.replace("/private/tmp/", str(tmp) + "/").replace(
                    "$EUID != 0", "1 != 0"
                )
            )
            for name, body in {
                "uname": "if [[ $1 == -m ]]; then echo arm64; else echo Darwin; fi",
                "limactl": """
case $1 in
create) mkdir "$LIMA_HOME/lab"; touch "$LIMA_HOME/lab/lima.yaml" ;;
start) echo "test boot"; echo "test failure" >&2; exit 17 ;;
delete) echo "test teardown";;
esac""",
            }.items():
                exe = tmp / name
                exe.write_text("#!/bin/bash\n" + body + "\n")
                exe.chmod(0o700)
            result = subprocess.run(
                ["bash", script],
                env=dict(os.environ, PATH=d + os.pathsep + os.environ["PATH"]),
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode, 17, (result.stdout, result.stderr))
            logs = list(tmp.glob("cell-linux-lab-*"))
            self.assertEqual(len(logs), 1)
            log = logs[0]
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            output = log.read_text()
            self.assertIn("test boot", output)
            self.assertIn("test failure", output)
            self.assertIn("test teardown", output)
            self.assertIn("exit 17", output)
            self.assertIn(str(log), result.stdout)
            self.assertEqual(list(tmp.glob("cell-kvm.*")), [])

    def test_gateway_reuses_closed_witness_address_without_port_sharing(self):
        import socket

        with (
            patch.object(linux, "vm_socket") as factory,
            linux.vm_listener(45670) as listener,
        ):
            self.assertIs(listener, factory.return_value.__enter__.return_value)
            self.assertEqual(
                listener.method_calls,
                [
                    call.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1),
                    call.bind(("127.0.0.1", 45670)),
                    call.listen(),
                ],
            )

    def test_gateway_validates_inherited_listener_before_tls(self):
        import socket

        gateway = runpy.run_path(str(ROOT / "egress-policy.py"))
        self.assertIn("gateway_endpoint", gateway)
        config = dict(listener_fd=8, port=54567)
        with (
            patch.object(linux, "require_network") as check,
            patch("socket.socket") as factory,
        ):
            listener = factory.return_value
            listener.getsockname.return_value = ("127.0.0.1", 54567)
            listener.getsockopt.return_value = 1
            self.assertEqual(gateway["gateway_endpoint"](config), dict(sock=listener))
            check.assert_called_once()
            factory.assert_called_once_with(fileno=8)
            listener.getsockopt.assert_called_once_with(
                socket.SOL_SOCKET, socket.SO_ACCEPTCONN
            )
            for addr, port, accepting in [
                ("0.0.0.0", 54567, 1),
                ("127.0.0.1", 54568, 1),
                ("127.0.0.1", 54567, 0),
            ]:
                listener.getsockname.return_value = (addr, port)
                listener.getsockopt.return_value = accepting
                with self.assertRaisesRegex(ValueError, "gateway listener"):
                    gateway["gateway_endpoint"](config)
        with (
            patch("sys.platform", "linux"),
            self.assertRaisesRegex(ValueError, "missing|Missing"),
        ):
            gateway["gateway_endpoint"](dict(port=54567))
        with patch("sys.platform", "darwin"):
            self.assertEqual(
                gateway["gateway_endpoint"](dict(port=54567)),
                dict(host="127.0.0.1", port=54567),
            )

    def test_missing_virtio_rom_diagnosed_before_base_download(self):
        lab = (ROOT / "scripts/linux-lab").read_text()
        self.assertIn("cell_install_packages", lab.split("cell system doctor")[0])
        self.assertIn("ipxe-qemu", (ROOT / "scripts/linux-deps.sh").read_text())
        for arch, machine in [("aarch64", "virt"), ("x86_64", "q35")]:
            with (
                patch("platform.machine", return_value=arch),
                patch("shutil.which", return_value="/fixture"),
                patch.object(linux, "check_kvm"),
                patch(
                    "subprocess.run",
                    side_effect=[
                        Mock(returncode=0, stdout=b"kvm"),
                        Mock(
                            returncode=1,
                            stderr=b'failed to find romfile "efi-virtio.rom"',
                        ),
                    ],
                ) as probe,
            ):
                with self.assertRaisesRegex(ValueError, "ipxe-qemu"):
                    linux.preflight()
                args = probe.call_args.args[0]
                self.assertIn(machine + ",accel=kvm", args)
                self.assertIn("-S", args)
                self.assertIn("virtio-net-pci,netdev=lab", args)
                self.assertEqual(probe.call_args.kwargs["input"], b"quit\n")

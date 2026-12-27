"""Host policy and guest startup checks. These tests do not boot a VM."""

import contextlib
import io
import json
import os
import platform
import runpy
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
env = cli["dispatch"].__globals__
net = cli["cell_network"]
worker = runpy.run_path(str(ROOT / "templates/tool_worker.py"))
rule = dict(
    guestIP="0.0.0.0",
    guestIPMustBeZero=False,
    proto="any",
    ignore=True,
    guestPortRange=[1, 65535],
    hostPortRange=[1, 65535],
    hostIP="127.0.0.1",
)
valid = dict(
    vmType="vz",
    arch=platform.machine(),
    ssh=dict(
        localPort=55002,
        loadDotSSHPubKeys=False,
        forwardAgent=False,
        forwardX11=False,
        forwardX11Trusted=False,
    ),
    propagateProxyEnv=False,
    portForwards=[rule],
    containerd=dict(system=False, user=False),
)
settings = dict(
    name="demo",
    schema=3,
    generation="f" * 32,
    ssh=55002,
    port=55001,
    model=cli["MODEL"],
)


class Network(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cells/demo"
        (self.root / "state").mkdir(parents=True)
        (self.root / "config.json").write_text(json.dumps(settings))
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.call = Mock()
        self.settings = Mock(return_value=({}, valid))
        self.state = Mock(return_value="Stopped")
        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.enterContext(
            patch.dict(
                env,
                HOME=self.home,
                CELLS=self.home / "cells",
                lima=self.call,
                vm_settings=self.settings,
                state=self.state,
                disposable_state=Mock(return_value="missing"),
            )
        )
        self.enterContext(patch.dict(os.environ, CELL_DEDICATED=""))

    def report(self, *args):
        cli["dispatch"](cli["parse"](["network", "demo", "--json", *args]))
        return json.loads(self.out.getvalue())

    def test_identical_forwarding_policy_on_both_hosts(self):
        for host, driver in (("darwin", "vz"), ("linux", "qemu")):
            conf = dict(valid, vmType=driver)
            self.assertEqual(net.issues(conf, settings, host), [])
            for rules in (
                [],
                None,
                [dict(rule, guestIPMustBeZero=True)],
                [dict(rule, guestIP="127.0.0.1")],
                [dict(rule, guestPortRange=[22, 65535])],
                [dict(rule, proto="tcp")],
                [dict(rule, ignore=1)],
                [dict(rule, hostSocket="/fixture")],
                [rule, dict(rule, ignore=False)],
                [dict(rule, reverse=True)],
            ):
                with self.subTest(host=host, rules=rules):
                    self.assertIn(
                        "forwarding",
                        net.issues(dict(conf, portForwards=rules), settings, host),
                    )

    def test_incompatible_configuration_never_starts(self):
        launch = Mock()
        with patch.dict(env, run=launch):
            for update in (
                dict(networks=["shared"]),
                dict(mounts=[{}]),
                dict(additionalDisks=["data"]),
                dict(copyToHost=[{}]),
                dict(plain=True),
                dict(portForwards=[]),
                dict(containerd=dict(system=True, user=False)),
                dict(propagateProxyEnv=True),
                dict(ssh=dict(valid["ssh"], localPort=9999)),
                *(
                    dict(ssh=dict(valid["ssh"], **{k: True}))
                    for k in (
                        "forwardAgent",
                        "forwardX11",
                        "forwardX11Trusted",
                        "loadDotSSHPubKeys",
                    )
                ),
            ):
                self.settings.return_value = ({}, valid | update)
                with (
                    self.subTest(update=update),
                    self.assertRaisesRegex(ValueError, "isolation"),
                ):
                    cli["start_vm"](self.root, settings)
        launch.assert_not_called()
        self.call.assert_not_called()
        self.assertIn(
            "ports", net.issues(valid, dict(settings, port=settings["ssh"]), "darwin")
        )

    def test_read_only_report_does_not_leak_configuration(self):
        self.settings.return_value = (
            {},
            dict(valid, env=dict(SECRET="should-stay-hidden")),
        )
        result = self.report()
        self.assertEqual(result["configuration"], "pass")
        self.assertEqual(result["inference"], "NEAR")
        self.assertFalse(result["live_tested"])
        self.assertNotIn("should-stay-hidden", self.out.getvalue())
        self.assertNotIn(str(settings["port"]), self.out.getvalue())
        self.call.assert_not_called()

    def test_private_inspection_checks_actual_clone(self):
        def running(root, *, inventory=None):
            self.assertIsNone(inventory)  # Network inspection needs a fresh lookup.
            return "Running"

        with patch.dict(env, disposable_state=running):
            result = self.report()
        self.assertEqual(result["vm"], "Disposable Running")
        self.settings.assert_called_once_with("cellp-" + "f" * 20)
        self.assertNotIn("cellp-", self.out.getvalue())

    def test_blocked_readback_never_reports_success(self):
        self.settings.return_value = ({}, dict(valid, portForwards=[]))
        with self.assertRaises(SystemExit) as error:
            self.report("--repair")
        self.assertEqual(error.exception.code, 1)
        self.assertEqual(json.loads(self.out.getvalue())["configuration"], "blocked")
        self.assertEqual(self.settings.call_count, 2)
        self.call.assert_called_once_with(
            "edit",
            "cell-demo",
            "--tty=false",
            "--start=false",
            "--set",
            net.LOCKDOWN,
            timeout=60,
        )

    def test_repair_requires_idle_and_only_changes_expected_fields(self):
        self.settings.return_value = ({}, dict(valid, portForwards=[]))
        self.state.return_value = "Running"
        with self.assertRaisesRegex(ValueError, "Stop demo"):
            self.report("--repair")
        self.state.return_value = "Stopped"
        self.settings.return_value = ({}, dict(valid, mounts=[{}]))
        with self.assertRaisesRegex(ValueError, "Only forwarding"):
            self.report("--repair")
        self.call.assert_not_called()

    def test_worker_requires_only_loopback_and_separate_bind(self):
        with (
            patch.object(socket, "if_nameindex", return_value=[(1, "lo"), (2, "eth0")]),
            self.assertRaisesRegex(RuntimeError, "loopback"),
        ):
            worker["check_network"]()
        with (
            patch.object(socket, "if_nameindex", return_value=[(1, "lo")]),
            patch.object(socket, "socket") as sock,
        ):
            bound = sock.return_value.__enter__.return_value
            worker["check_network"]()
            bound.bind.assert_called_once_with(("127.0.0.1", 8080))
            bound.listen.assert_not_called()
            bound.bind.side_effect = OSError("shared address")
            with self.assertRaisesRegex(OSError, "shared address"):
                worker["check_network"]()

    def test_linux_route_compares_two_namespaces(self):
        with (
            patch.object(net, "check_route") as route,
            patch.object(net.secrets, "token_bytes", return_value=b"a" * 32),
            patch.object(net.socket, "socket") as sock,
            patch.object(net.select, "select") as select,
        ):
            select.return_value = ([], [], [])
            net.check_linux_route(self.root, settings, "session", "guest", "vm_socket")
            sock.return_value.__enter__.return_value.bind.assert_called_once_with(
                ("127.0.0.1", 55001)
            )
            route.assert_called_once_with(
                self.root,
                settings,
                "session",
                "guest",
                False,
                socket_factory="vm_socket",
                token=b"a" * 32,
            )
            select.return_value = ([object()], [], [])
            outside = sock.return_value.__enter__.return_value
            peer = sock.return_value
            outside.accept.return_value = (peer, None)
            for payload, message in (
                (b"", "closed without data"),
                (b"a" * 32, "challenge reached the host"),
                (b"a", "partial challenge"),
                (b"unrelated", "different data"),
                (TimeoutError(), "could not be classified"),
            ):
                with self.subTest(message=message):
                    peer.recv.side_effect = [payload]
                    with self.assertRaisesRegex(
                        ValueError, "unexpected traffic.*" + message
                    ) as raised:
                        net.check_linux_route(
                            self.root, settings, "session", "guest", "vm_socket"
                        )
                    self.assertNotIn("unrelated", str(raised.exception))
                    peer.sendall.assert_not_called()

    def test_linux_host_witness_runs_even_on_failed_relay(self):
        # A misrouted guest cannot receive the expected private reply.
        for delivered in (True, False):
            expected = (
                "challenge reached the host" if delivered else "private exchange failed"
            )
            peer, client = socket.socketpair()
            with (
                self.subTest(delivered=delivered),
                peer,
                client,
                patch.object(net.socket, "socket") as sock,
                patch.object(net.select, "select") as ready,
                patch.object(net, "check_route") as route,
                self.assertRaisesRegex(ValueError, expected),
            ):
                outside = sock.return_value.__enter__.return_value
                outside.accept.return_value = (peer, None)
                ready.return_value = ([outside] if delivered else [], [], [])

                def failed(*args, token, **kwargs):
                    if delivered:
                        client.sendall(token)
                    raise ValueError("private exchange failed")

                route.side_effect = failed
                net.check_linux_route(self.root, settings, None, None, None)
            ready.assert_called_once_with([outside], [], [], 0.25)

    @unittest.skipUnless(
        shutil.which("limactl") and sys.platform == "darwin", "macOS Lima fixture"
    )
    def test_real_effective_lima_policy_and_repair_without_boot(self):
        vm = self.home / "lima/cell-demo"
        vm.mkdir(parents=True)
        (vm / "lima.yaml").write_text("""vmType: vz
images:
- location: "/unused"
mounts: []
ssh:
  localPort: 55002
  loadDotSSHPubKeys: false
containerd:
  system: false
  user: false
propagateProxyEnv: false
portForwards:
- guestIP: 0.0.0.0
  proto: any
  ignore: true
""")

        def lima(*args, **kw):
            self.assertIn(args[0], ("list", "edit"))
            return subprocess.run(
                ["limactl", *args],
                check=True,
                stderr=subprocess.PIPE,
                env=dict(os.environ, LIMA_HOME=str(vm.parent)),
                **kw,
            )

        with patch.dict(env, lima=lima, vm_settings=cli["vm_settings"]):
            self.assertEqual(
                net.issues(cli["vm_settings"](vm.name)[1], settings, "darwin"),
                ["forwarding"],
            )
            self.assertEqual(self.report("--repair")["configuration"], "pass")
            lib = cli["cell_mounts"]
            source = (self.home / "Synthetic books").resolve()
            source.mkdir()
            other = source.parent / "papers"
            other.mkdir()
            sources = (source, other)
            share = lib.Shares(
                (lib.Mount("books", source), lib.Mount("papers", other)),
                source.parent,
                os.getuid(),
                tuple(lib.directory_id(d, source.parent, os.getuid()) for d in sources),
            )
            lima(
                "edit",
                "--tty=false",
                "--set",
                net.VZ_CLONE,
                "--set",
                share.settings(),
                vm.name,
                stdout=subprocess.PIPE,
            )
            actual = cli["vm_settings"](vm.name)[1]
            self.assertIs(actual["ssh"]["overVsock"], False)
            self.assertEqual(
                net.issues(actual, settings, "darwin", shares=share),
                [],
                actual.get("mounts"),
            )
            self.assertEqual(net.issues(actual, settings, "darwin"), ["host_mounts"])
        self.assertFalse((vm / "disk").exists())

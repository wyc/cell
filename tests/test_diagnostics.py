import base64
import json
from pathlib import Path
import runpy
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
checks = cli["cell_checks"]

SEED = "0123456789abcdef" * 2
PEER = "b" * 32


def request(result=None, stream=False):
    messages = [{"role": "user", "content": "task"}]
    if result is not None:
        messages.append({"role": "tool", "content": result})
    return json.dumps(
        dict(
            model="default",
            stream=stream,
            tools=[{"function": {"name": "workspace_shell"}}],
            messages=messages,
        )
    ).encode()


class Diagnostics(unittest.TestCase):
    def test_cli(self):
        parse = cli["parse"]
        self.assertEqual(
            parse(["test-isolation", "pilot-a", "pilot-b"]).peer, "pilot-b"
        )
        self.assertFalse(parse(["test-privacy", "acme"]).interrupt)
        self.assertTrue(parse(["test-privacy", "pilot-a", "--interrupt"]).interrupt)
        self.assertEqual(parse(["test-network", "pilot-a"]).name, "pilot-a")

    def test_tool_result_required(self):
        probe = checks.Fixture(SEED, PEER)
        kind, body = probe.respond(request())
        self.assertEqual(kind, b"J")
        self.assertIn(b"workspace_shell", body)
        self.assertNotIn(PEER.encode(), body)
        self.assertFalse(probe.complete)
        kind, body = probe.respond(
            request("".join(label + SEED for label in checks.OUTPUTS), True)
        )
        self.assertTrue(probe.complete)
        self.assertEqual(kind, b"S")
        self.assertIn(("reply" + SEED).encode(), body)
        self.assertTrue(body.endswith(b"data: [DONE]\n\n"))

    def test_wrong_or_crossed_results_fail_closed(self):
        for result in ("partial", PEER):
            probe = checks.Fixture(SEED, PEER)
            probe.respond(request())
            self.assertEqual(probe.respond(request(result)), (b"E", b""))
            self.assertFalse(probe.complete)
            self.assertTrue(probe.failed)
        with self.assertRaises(ValueError):
            checks.Fixture("x;" * 16)

    def test_scan_boundaries_and_encodings(self):
        with tempfile.TemporaryDirectory() as tmp:
            disk = Path(tmp) / "disk"
            for mark in (
                SEED.encode(),
                SEED.encode("utf-16le"),
                *[base64.b64encode(b"x" * i + SEED.encode()) for i in range(3)],
            ):
                disk.write_bytes(b"z" * 57 + mark)
                self.assertTrue(checks.contains(disk, checks.patterns(SEED), 64))
            disk.write_bytes(b"plain")
            self.assertFalse(checks.contains(disk, checks.patterns(SEED)))
            link = disk.with_name("link")
            link.symlink_to(disk)
            with self.assertRaises(OSError):
                checks.contains(link, checks.patterns(SEED))

    def test_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cell = home / "cells" / "pilot"
            vm = home / "lima" / "cell-pilot"
            for directory in (cell, vm, home / "home/tmp", home / "logs"):
                directory.mkdir(parents=True)
            (vm / "disk").write_bytes(b"base")
            before = checks.baseline(home, cell)
            self.assertEqual(checks.verify_storage(home, cell, before, SEED), 1)
            for file in (
                vm / "disk",
                vm / "serial.log",
                home / "home/tmp/leftover",
                home / "logs/leftover",
                cell / "receipt",
            ):
                file.write_bytes(SEED.encode())
                with self.assertRaises(ValueError):
                    checks.verify_storage(home, cell, before, SEED)
                file.write_bytes(b"base")

    def test_gates_before_boot(self):
        from unittest.mock import Mock, patch

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for name in ("acme", "pilot-a", "pilot-b"):
                (home / name).mkdir()
            start = Mock()
            with patch.dict(
                cli["main"].__globals__,
                HOME=home,
                KEYS=home,
                CELLS=home,
                start_vm=start,
            ):
                for argv in (
                    ["test-privacy", "acme", "--interrupt"],
                    ["test-isolation", "pilot-a", "pilot-a"],
                    ["test-network", "acme"],
                ):
                    with self.assertRaises(ValueError):
                        cli["diagnostics"](home / argv[1], cli["parse"](argv))
                (home / "pilot-a.provider.json").touch()
                with self.assertRaises(ValueError):
                    cli["diagnostics"](
                        home / "pilot-a",
                        cli["parse"](["test-privacy", "pilot-a", "--interrupt"]),
                    )
                start.assert_not_called()

    def test_fixture_disallows_provider(self):
        app = runpy.run_path(str(ROOT / "egress-policy.py"))
        for fields in (
            dict(worker="path"),
            dict(session_key="key"),
            dict(policy=dict(requests=1)),
        ):
            state = dict(policy=None, fixture=dict(seed=SEED), retention="memory")
            state.update(fields)
            app["turn"].__globals__["STATE"] = state
            with self.assertRaises(ValueError):
                app["Gateway"]()

    def test_interrupt_requires_ack_and_failed_guest(self):
        from unittest.mock import Mock, patch
        import socket
        import threading
        import subprocess

        channel, server = socket.socketpair()
        with channel, server:
            stopped = threading.Event()

            def work(_):
                server.sendall(b"X")
                if stopped.wait(2):
                    raise subprocess.CalledProcessError(1, "guest")

            def stop(*args, **kw):
                self.assertEqual(args[:3], ("stop", "cell-pilot-a", "--force"))
                stopped.set()

            with patch.dict(
                cli["main"].__globals__,
                synthetic_turn=work,
                lima=stop,
                state=lambda vm: "Stopped",
            ):
                cli["interrupt_turn"](Path("pilot-a"), channel)
            stop = Mock()
            server.sendall(b"E")
            with patch.dict(
                cli["main"].__globals__, synthetic_turn=lambda root: None, lima=stop
            ):
                with self.assertRaises(ValueError):
                    cli["interrupt_turn"](Path("pilot-a"), channel)
                stop.assert_not_called()

    def test_privacy_pilot_checks_disposable_disk_before_removal(self):
        import contextlib
        import subprocess
        from unittest.mock import patch

        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            root = home / "cells/demo"
            config = dict(generation="f" * 32)
            target = cli["private_vm"](root, config)
            vm = home / "lima" / cli["vm_name"](target.name)
            for path in (
                root,
                home / "logs",
                home / "home/tmp",
                home / "lima/cell-demo",
            ):
                path.mkdir(parents=True)
            (home / "lima/cell-demo/disk").write_bytes(b"original")

            @contextlib.contextmanager
            def clone(path, c):
                self.assertEqual(path, target)
                with tempfile.TemporaryDirectory(dir=home) as tmp:
                    Path(tmp).rename(vm)
                    (vm / "disk").write_bytes(b"blank")
                    try:
                        yield
                    finally:
                        vm.rename(tmp)

            @contextlib.contextmanager
            def session(path, c, fixture):
                self.assertEqual(path, target)
                (vm / "disk").write_text(fixture["seed"])
                yield None, None

            with (
                patch.dict(
                    cli["main"].__globals__,
                    HOME=home,
                    disposable_clone=clone,
                    offline_session=session,
                    state=lambda name: (
                        "Stopped" if (home / "lima" / name).exists() else "missing"
                    ),
                    synthetic_turn=lambda _: subprocess.CompletedProcess(
                        [], 0, stdout=("reply" + SEED).encode(), stderr=b""
                    ),
                ),
                patch("secrets.token_hex", return_value=SEED),
            ):
                with self.assertRaisesRegex(ValueError, "marker persisted"):
                    cli["check_privacy"](root, config, False)
            self.assertFalse(vm.exists())
            self.assertEqual((home / "lima/cell-demo/disk").read_bytes(), b"original")

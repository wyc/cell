"""Offline tests of the installed policy, CLI, guest bridge and live accounting."""

import base64
import contextlib
import hashlib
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
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import cell_environment as env
import cell_inspect as inspect
import cell_oci_cache
import cell_reads
import cell_replay

cli = runpy.run_path(str(ROOT / "bin/cell"))
guest = runpy.run_path(str(ROOT / "templates/replay.py"))
rule = dict(url="https://example.org/api/fixed", max_bytes=65536, requests=2, timeout=1)


class Environment(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = self.tmp / "compose.yaml"
        self.specs = cell_oci_cache.catalog(ROOT / "templates")[0]
        self.work = self.tmp / "work"
        self.work.mkdir()
        (self.tmp / "logs/locks").mkdir(parents=True)
        self.install(dict(summary=rule))

    def install(self, reads):
        (self.tmp / "networks.json").write_text(
            json.dumps(dict(profiles=dict(isolated={}, test=dict(reads=reads))))
        )

    def test_plan_cli_no_boot_and_no_direct_service_parsing(self):
        out = io.StringIO()
        args = cli["parse"](["run", "demo", "--network", "data", "--plan"])
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as result:
            env.operator(cli, [], args)
        self.assertEqual(result.exception.code, 0)
        plan = json.loads(out.getvalue())
        self.assertEqual([s["name"] for s in plan["services"]], ["postgres", "redis"])
        self.assertEqual(plan["services"][0]["storage"], "workspace")
        with self.assertRaises(ValueError):
            cli["dispatch"](args)
        args = cli["parse"](
            ["run", "demo", "--network", "data", "--incognito", "--plan"]
        )
        self.assertTrue(
            all(
                s["storage"] == "temporary"
                for s in env.plan(ROOT / "templates", args)["services"]
            )
        )

    def test_compose_order_and_exact_pins(self):
        self.file.write_text("""services:
  database:
    image: postgres:16-bookworm
    depends_on: [cache]
    expose: ['5432/tcp']
  cache:
    image: redis:7.4
""")
        argv = [
            "run",
            "demo",
            "--compose",
            str(self.file),
            "--exec",
            "echo",
            "--compose",
            "other",
        ]
        forwarded, args = env.operator(cli, argv, cli["parse"](argv.copy()))
        self.assertNotIn(str(self.file), forwarded)
        self.assertEqual(args.program, ["echo", "--compose", "other"])
        self.assertEqual(
            args.services,
            [
                name + "@" + self.specs[name]["image"].split("@")[1]
                for name in ("redis", "postgres")
            ],
        )
        self.assertEqual(
            env.plan(ROOT / "templates", args)["services"][0]["name"], "redis"
        )
        args.services[0] = "redis@sha256:" + "0" * 64
        with self.assertRaises(ValueError):
            env.plan(ROOT / "templates", args)

    def test_independent_compose_probes_follow_dependency_levels(self):
        self.file.write_text(
            "services:\n  db:\n    image: postgres:16-bookworm\n  cache:\n    image: redis:7.4\n"
        )
        for prefix in (
            ["run", "demo"],
            ["system", "warm", "demo"],
            ["image", "prepare", "demo"],
        ):
            argv = [*prefix, "--compose", str(self.file)]
            if prefix[0] == "run":
                argv.extend(["--exec", "true"])
            forwarded, args = env.operator(cli, argv, cli["parse"](argv.copy()))
            self.assertNotIn(str(self.file), forwarded)
            self.assertEqual(
                [s.split("@")[0] for s in args.services], ["postgres", "redis"]
            )
            if prefix[0] == "run":
                self.assertEqual(args.service_batches, "2")
        with self.assertRaises(ValueError):
            cli["parse"](
                ["run", "demo", "--service", "redis", "--service-batches", "2"]
            )

    def test_compose_refuses_extra_authority(self):
        for text in [
            "services: {cache: {image: redis:7.4, ports: [6379]}}",
            "services: {cache: {image: redis:7.4, expose: [1234]}}",
            "services: {cache: {image: redis:7.4, depends_on: [cache]}}",
            "services: {cache: {image: redis:7.4, volumes: [/tmp]}}",
            "services: {cache: {image: redis:7.4, environment: {X: Y}}}",
            "services: {cache: {image: redis:7.4, image: redis:7.4}}",
            "services: {cache: {image: other/redis:7.4}}",
            "services: {cache: &a {image: redis:7.4}, b: *a}",
            "services: {cache: {image: !!str redis:7.4}}",
            "services: {cache: {image: redis:latest}}",
            "services: {cache: {image: redis:7.4}}\n---\n{}",
            "include: ./a\nservices: {cache: {image: redis:7.4}}",
            "services: {cache: {image: '$IMAGE'}}",
            "services: {cache: {image: redis:7.4@sha256:123}}",
            "services: {cache: {image: redis:7.4, network_mode: host}}",
        ]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.file.write_text(text)
                env.compose(self.file, self.specs)
        self.file.unlink()
        self.file.symlink_to(self.tmp / "networks.json")
        with self.assertRaises(ValueError):
            env.compose(self.file, self.specs)

    def test_profile_caps_and_no_implicit_access(self):
        for kwargs in (
            dict(url="http://example.org/api"),
            dict(url=rule["url"] + "?x"),
            dict(requests=True),
            dict(requests=101),
            dict(timeout=31),
            dict(max_bytes=1048577),
            dict(headers={}),
            dict(bearer="key"),
        ):
            self.install({"summary": dict(rule, **kwargs)})
            with self.assertRaises(ValueError):
                cell_replay.profile(self.tmp, "test")
        self.install({"summary": rule})
        with patch.dict(cli["parse"].__globals__, TEMPLATES=self.tmp):
            for flag in ("--incognito", "--ephemeral"):
                with self.assertRaisesRegex(ValueError, "saved session"):
                    cli["parse"](["run", "demo", "--network", "test", flag])
            args = cli["parse"](["run", "demo", "--network", "test", "--shell"])
            self.assertEqual(args.cmd, "shell")
        self.assertNotIn(
            "/api/fixed",
            json.dumps(cell_replay.read_summary({"reads": {"summary": rule}})),
        )

    def broker(self, *, trace=False):
        return cell_reads.Broker(
            self.tmp,
            self.tmp,
            "test",
            cell_replay.profile(self.tmp, "test")["reads"],
            trace=trace,
        )

    def test_deny_revocation_failure_and_deadline(self):
        b = self.broker()
        self.assertEqual(b.request(0), b"")
        self.assertEqual(b.unknown, 1)
        with patch.object(
            b, "download", side_effect=subprocess.TimeoutExpired("synthetic", 1)
        ):
            self.assertEqual(b.request(1), b"")
        self.assertEqual(b.rows["summary"]["failed"], 1)
        self.install({})
        with patch.object(b, "download") as fetch:
            self.assertEqual(b.request(1), b"")
            fetch.assert_not_called()
        self.install({"summary": rule})

        def revoke(*args):
            self.install({})
            return b"should be withheld"

        with patch.object(b, "download", side_effect=revoke):
            self.assertEqual(b.request(1), b"")
        self.assertEqual(b.rows["summary"]["denied"], 2)
        self.assertEqual(b.rows["summary"]["bytes"], 0)
        with patch.object(cell_reads, "__file__", str(self.tmp / "slow.py")):
            (self.tmp / "slow.py").write_text("import time;time.sleep(12)")
            t = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                b.download("summary", rule)
            self.assertLess(time.monotonic() - t, 4)
            self.assertIsNone(b.child)

    def test_key_lifecycle(self):
        d = self.tmp / "read-keys"
        d.mkdir(mode=0o700)
        d = d / "test"
        d.mkdir(mode=0o700)
        d = d / "example.org"
        d.mkdir(mode=0o700)
        key = d / "summary"
        key.write_bytes(b"synthetic-only\n")
        key.chmod(0o600)

        def get():
            return cell_reads.credential(self.tmp, "test", "summary", rule["url"])

        self.assertEqual(get(), b"synthetic-only")
        with self.assertRaises(FileNotFoundError):
            cell_reads.credential(
                self.tmp, "test", "summary", "https://another.example.org/different"
            )
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            get()
        key.chmod(0o600)
        os.link(key, d / "alias")
        with self.assertRaises(ValueError):
            get()

    def test_stop_reaps_inflight_worker_and_bridge(self):
        self.install({"summary": dict(rule, timeout=20)})
        broker = self.broker()
        states = []

        def publish(rows, unknown, state):
            states.append((state, rows["summary"]["in_progress"]))

        script = self.tmp / "slow.py"
        script.write_text("import time;time.sleep(30)")

        def start(peer):
            nonlocal proc
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-IB",
                    "-c",
                    'import os;os.write(1,b"1\\x01");os.read(0,1)',
                ],
                stdin=peer,
                stdout=peer,
            )
            return proc

        proc = None
        with (
            patch.object(cell_reads, "__file__", str(script)),
            broker.connect(start, publish),
        ):
            deadline = time.monotonic() + 5
            while broker.child is None and time.monotonic() < deadline:
                time.sleep(0.02)
            child = broker.child
            self.assertIsNotNone(child)
            self.assertIsNone(child.poll())
            started = time.monotonic()
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNotNone(child.poll())
        self.assertIsNotNone(proc.poll())
        self.assertIn(("open", 1), states)
        self.assertEqual(states[-1], ("closed", 0))

    def test_fixed_read_rejects_mixed_dns_before_connect(self):
        with (
            patch(
                "socket.getaddrinfo",
                return_value=[
                    (0, 0, 0, 0, ("93.184.216.34", 443)),
                    (0, 0, 0, 0, ("127.0.0.1", 443)),
                ],
            ),
            patch("socket.create_connection") as connect,
        ):
            with self.assertRaisesRegex(ValueError, "public IPv4"):
                cell_reads.fetch(rule, None)
            connect.assert_not_called()

    def test_guest_bridge_pilot_offline(self):
        pilot = runpy.run_path(str(ROOT / "scripts/check-live-read"))
        package = pilot["npm_artifact"](self.tmp)
        self.assertEqual(
            package["resolved"],
            "https://registry.npmjs.org/is-number/-/is-number-7.0.0.tgz",
        )
        data = b"offline fixture"
        fixture = dict(
            resolved="https://fixture.invalid/test",
            integrity="sha512-"
            + base64.b64encode(hashlib.sha512(data).digest()).decode(),
        )
        with (
            patch.object(cell_reads.Broker, "download", return_value=data) as download,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            pilot["check"](self.work, fixture)
            download.assert_called_once()
            self.assertEqual(download.call_args.args[1]["url"], fixture["resolved"])
            (self.tmp / "invalid").mkdir()
            with self.assertRaisesRegex(SystemExit, "digest"):
                pilot["check"](self.tmp / "invalid", dict(fixture, integrity="wrong"))

    def test_bounded_broker_events(self):
        quiet = self.broker()
        quiet.request(255)
        self.assertFalse(quiet.recent)
        b = self.broker(trace=True)
        with patch.object(b, "download", side_effect=OSError("private token")):
            b.request(1)
        self.assertEqual(b.recent[0][1], "failed")
        for _ in range(32):
            b.request(255)
        self.assertEqual((len(b.recent), b.overwritten), (16, 17))
        self.assertTrue(all(e[:2] == (0, "denied") for e in b.recent))

    def test_guest_bridge_and_live_inspection(self):
        b = self.broker(trace=True)
        payload = cell_replay.payload(None, dict(reads=b.rules), None)
        self.assertNotIn(b"example.org", payload)
        guest["stage"](self.work, io.BytesIO(payload))
        folder = self.work / "replay"
        program = """import sys,runpy,pathlib
runpy.run_path(sys.argv[1])["read_bridge"](pathlib.Path(sys.argv[2]),sys.stdin.buffer,sys.stdout.buffer)"""

        def start(peer):
            return subprocess.Popen(
                [
                    sys.executable,
                    "-IB",
                    "-c",
                    program,
                    ROOT / "templates/replay.py",
                    self.work,
                ],
                stdin=peer,
                stdout=peer,
            )

        def progress():
            return json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-IB",
                        "-c",
                        'import sys,json,pathlib;sys.path.insert(0,sys.argv[1]);import cell_inspect;print(json.dumps(cell_inspect.live_progress(pathlib.Path(sys.argv[2]),"demo")))',
                        ROOT / "bin",
                        self.tmp,
                    ]
                )
            )

        with (
            inspect.progress(self.tmp, "demo"),
            inspect.active_network("test", (), False),
            inspect.read_counters(b) as publish,
            patch.object(b, "download", return_value=b"x" * 65536) as fetch,
            b.connect(start, publish),
        ):
            for _ in range(2):
                self.assertEqual(len(guest["read_client"](folder, "summary")), 65536)
            for name in ("summary", "unknown"):
                with self.assertRaises(ValueError):
                    guest["read_client"](folder, name)
            self.assertEqual(fetch.call_count, 2)
            result = progress()["network"]["reads"]
            self.assertEqual(result["state"], "open")
            self.assertEqual(result["unknown_denials"], 1)
            self.assertEqual(
                [(e["operation"], e["outcome"]) for e in result["trace"]["events"]],
                [
                    ("summary", "allowed"),
                    ("summary", "allowed"),
                    ("summary", "denied"),
                    (None, "denied"),
                ],
            )
            self.assertEqual(result["trace"]["overwritten"], 0)
            row = result["operations"]["summary"]
            self.assertEqual(
                (row["requests"], row["denied"], row["bytes"]), (2, 1, 131072)
            )
            self.assertNotIn("example.org", json.dumps(result))
            self.assertEqual((self.tmp / "logs/locks/demo.phase").stat().st_size, 0)
        self.assertFalse((folder / "broker").exists())
        self.assertNotIn("network", progress())

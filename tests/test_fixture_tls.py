"""Real TLS over local socketpairs, with disposable synthetic worker roots."""

import io
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import ssl
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import cell_environment
import cell_replay

templates = ROOT / "templates"
guest = runpy.run_path(str(templates / "replay.py"))
runner = runpy.run_path(str(templates / "runner.py"))
cli = runpy.run_path(str(ROOT / "bin/cell"))


class TestSite(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.site = cell_replay.profile(templates, "staging")
        self.row = self.site["fixtures"]["orders"]

    def test_policy_and_plan(self):
        args = cli["parse"]("run demo --network staging --incognito --plan".split())
        plan = cell_environment.plan(templates, args)
        self.assertEqual(plan["reads"], {})
        self.assertNotIn("body", json.dumps(plan))
        self.assertEqual(
            plan["https_fixtures"]["orders"]["url"], "https://orders.test:8443"
        )
        args.preview = 8443
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            cell_replay.select(templates, args, {}, None)
        route = self.row["routes"][0]
        for overrides in [
            *[
                dict(host=host)
                for host in (
                    "example.org",
                    "a.b.test",
                    "*.test",
                    "test",
                    "x.test\n",
                    "127.0.0.1",
                    "a-.test",
                    "x.test:443",
                )
            ],
            dict(port=443),
            dict(port=8080),
            dict(url="https://example.org"),
            dict(routes=[]),
            dict(routes=[route] * 2),
            *[
                dict(routes=[dict(route, **fields)])
                for fields in (
                    dict(method="CONNECT"),
                    dict(path="//test"),
                    dict(path="/_cell/stats"),
                    dict(path="/a/../b"),
                    dict(path="/x?q"),
                    dict(status=302),
                    dict(delay_ms=5001),
                    dict(body="a" * 32769),
                    dict(headers={}),
                    dict(type="text/html\r\nX: bad"),
                )
            ],
        ]:
            with self.subTest(fields=list(overrides)), self.assertRaises(ValueError):
                cell_replay.https_fixture(dict(self.row, **overrides))
        (self.home / "networks.json").write_text(
            json.dumps(
                dict(
                    profiles=dict(
                        isolated={},
                        test=dict(
                            fixtures=dict(a=self.row, b=dict(self.row, port=8444))
                        ),
                    )
                )
            )
        )
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            cell_replay.profile(self.home, "test")

    def trust(self, directory):
        work = self.home / directory
        (work / "etc/ssl/certs").mkdir(parents=True)
        (work / "etc/hosts").write_text("127.0.0.1 localhost\n")
        original = work / "etc/ssl/certs/ca-certificates.crt"
        original.touch()
        guest["stage"](work, io.BytesIO(cell_replay.payload(None, self.site, None)))
        env = guest["environment"](work / "replay")
        self.assertEqual(env["ORDERS_URL"], "https://orders.test:8443")
        self.assertEqual(env["NODE_EXTRA_CA_CERTS"], "/run/fixture-ca.crt")
        mounts = guest["fixture_trust"](
            work, os.getuid(), os.getgid(), openssl=shutil.which("openssl")
        )
        sources = dict(zip(mounts[2::3], map(Path, mounts[1::3])))
        self.assertEqual(original.read_bytes(), b"")
        self.assertNotIn("orders.test", (work / "etc/hosts").read_text())
        self.assertIn("127.0.0.1 orders.test\n", sources["/etc/hosts"].read_text())
        keys = sources["/run/fixture-keys"]
        self.assertFalse(list(work.rglob("ca.key")))
        ctx = guest["fixture_context"](keys)
        self.assertEqual(list(keys.iterdir()), [])
        bundle = sources["/etc/ssl/certs/ca-certificates.crt"]
        return ctx, ssl.create_default_context(cafile=str(bundle))

    def test_trace_plan_and_limit(self):
        for profile in ["", "--network data", "--network replay"]:
            with self.assertRaisesRegex(ValueError, "trace"):
                cli["parse"](f"run demo {profile} --trace --shell".split())
        args = cli["parse"](
            "run demo --network staging --incognito --trace --shell".split()
        )
        self.assertTrue(cell_environment.plan(templates, args)["network_trace"])
        guest["stage"](
            self.home,
            io.BytesIO(cell_replay.payload(None, self.site, None, trace=True)),
        )
        self.assertTrue(
            json.loads((self.home / "replay/plan").read_bytes())["network_trace"]
        )
        for enabled in (False, True):
            history = guest["FixtureActivity"](enabled)
            for _ in range(200):
                guest["fixture_response"](
                    history, ("GET", "/unmatched?private-token"), time.monotonic(), {}
                )
            self.assertEqual(history.stats["missed"], 200)
            response = history.report("/_cell/trace")
            self.assertNotIn("private-token", response["body"])
            if enabled:
                data = json.loads(response["body"])
                self.assertEqual((len(data["events"]), data["overwritten"]), (64, 136))
                self.assertTrue(all(e["route"] is None for e in data["events"]))
            else:
                self.assertEqual(response["status"], 404)
                self.assertFalse(history.events)

    def test_https(self):
        ctx, client = self.trust("first")
        _, other = self.trust("second")
        from queue import Queue

        q = Queue()

        def accept():
            conn = q.get(timeout=5)
            if conn is None:
                raise StopIteration
            return conn, None

        server = Mock()
        server.accept.side_effect = accept

        def call(
            method="GET",
            path="/v1/orders",
            host="orders.test:8443",
            name="orders.test",
            trust=client,
            extra="",
            body="",
        ):
            a, b = socket.socketpair()
            q.put(a)
            with b:
                b.settimeout(4)
                with trust.wrap_socket(b, server_hostname=name) as conn:
                    conn.sendall(
                        f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n{extra}\r\n{body}".encode()
                    )
                    with conn.makefile("rb") as stream:
                        return stream.read()

        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(guest["https_fixture"], server, self.row, ctx, True)
            try:
                for attempt in [dict(name="other.test"), dict(trust=other)]:
                    with self.assertRaises(ssl.SSLCertVerificationError):
                        call(**attempt)
                self.assertIn(b"400 Fixture", call(host="other.test:8443"))
                self.assertIn(b"400 Fixture", call(extra="Host: orders.test:8443\r\n"))
                self.assertIn(b"400 Fixture", call(extra="Content-Length: 65537\r\n"))
                self.assertIn(
                    b"400 Fixture", call(extra="Transfer-Encoding: chunked\r\n")
                )
                self.assertIn(b"text/html", call(path="/"))
                orders = call()
                self.assertIn(b'"id":42', orders)
                self.assertTrue(orders.endswith(b"\n"))
                self.assertIn(
                    b"201 Fixture",
                    call(method="POST", extra="Content-Length: 2\r\n", body="{}"),
                )
                self.assertIn(b"404 Fixture", call(path="/v1/orders?x=1"))
                self.assertIn(b"404 Fixture", call(method="PUT"))
                start = time.monotonic()
                self.assertIn(b"503 Fixture", call(path="/v1/outage"))
                self.assertGreaterEqual(time.monotonic() - start, 0.24)
                stats = json.loads(call(path="/_cell/stats").split(b"\r\n\r\n")[1])
                self.assertEqual(stats["requests"], 6)
                self.assertEqual(stats["matched"], 4)
                self.assertEqual(stats["missed"], 2)
                self.assertEqual(stats["rejected"], 6)
                self.assertGreaterEqual(stats["last_ms"], 240)
                trace = call(path="/_cell/trace").split(b"\r\n\r\n")[1]
                self.assertNotIn(b"x=1", trace)
                self.assertNotIn(b"other.test", trace)
                events = json.loads(trace)["events"]
                self.assertEqual(len(events), 12)
                self.assertEqual(
                    [e["route"] for e in events[-6:]], [1, 2, 3, None, None, 4]
                )
                self.assertEqual(events[-1]["status"], 503)
                self.assertEqual(
                    stats, json.loads(call(path="/_cell/stats").split(b"\r\n\r\n")[1])
                )
            finally:
                q.put(None)
                with self.assertRaises(StopIteration):
                    task.result(timeout=5)

    def test_only_tools_receive_fixture_mounts(self):
        guest["stage"](
            self.home, io.BytesIO(cell_replay.payload(None, self.site, None))
        )
        trust = Mock(return_value=["--ro-bind", "dummy", "/run/fixture-ca.crt"])
        with patch.dict(
            runner["command"].__globals__,
            WORK=self.home,
            replay_runtime=lambda: dict(guest, fixture_trust=trust),
        ):
            for mode in ("work", "preview", "tools", "shell", "exec"):
                cmd = runner["command"](550, 550, mode, [], self.home / "out")
                self.assertEqual(
                    "ORDERS_URL" in cmd, mode in ("tools", "shell", "exec")
                )
                self.assertEqual("dummy" in cmd, mode in ("tools", "shell", "exec"))
        self.assertEqual(trust.call_count, 3)

    def test_http_keeps_default_trust(self):
        profile = cell_replay.profile(templates, "outage")
        guest["stage"](self.home, io.BytesIO(cell_replay.payload(None, profile, None)))
        self.assertEqual(guest["fixture_trust"](self.home, 550, 550), [])
        self.assertEqual(
            guest["environment"](self.home / "replay"),
            {"ORDERS_URL": "http://127.0.0.1:18081"},
        )

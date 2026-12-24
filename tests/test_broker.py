"""Dedicated provider channels, policy denials and address binding. No network."""

import io
import json
import os
from pathlib import Path
import runpy
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch

cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/cell"))
p = cli["cell_providers"]


class Broker(unittest.TestCase):
    def test_gateway_profile_denies_network_for_live_and_catalog(self):
        with tempfile.TemporaryDirectory() as home:
            for policy in (None, cli["policy"]("openai/test")):
                profile = cli["cell_assurance"].gateway_profile(
                    Path(home), dict(retention="memory", policy=policy, broker_fd=4)
                )
                self.assertIn('(deny network-outbound (remote ip "*:*"))', profile)
                self.assertIn("mDNSResponder", profile)
            profile = cli["cell_assurance"].broker_profile(Path(home))
            self.assertIn("deny file-read-data", profile)
            self.assertIn("deny file-write*", profile)
            self.assertNotIn("allow file-read-data", profile)

    def test_connected_ip_is_bound_to_single_resolution(self):
        sock = Mock()
        route = (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))
        with (
            patch("socket.getaddrinfo", return_value=[route]) as resolve,
            patch("socket.socket", return_value=sock),
        ):
            self.assertIs(p.public_connection(("example.org", 443), 20), sock)
        sock.connect.assert_called_once_with(("1.1.1.1", 443))
        resolve.assert_called_once()

    def test_every_dns_answer_must_be_public(self):
        for bad in (
            "127.0.0.1",
            "10.1.2.3",
            "::1",
            "::ffff:169.254.169.254",
            "224.1.2.3",
            "ff02::1",
            "64:ff9b::7f00:1",
            "2002:7f00:1::",
        ):
            records = [
                (
                    socket.AF_INET6 if ":" in ip else socket.AF_INET,
                    socket.SOCK_STREAM,
                    6,
                    "",
                    (ip, 443),
                )
                for ip in ("1.1.1.1", bad)
            ]
            with (
                self.subTest(address=bad),
                patch("socket.getaddrinfo", return_value=records),
                patch("socket.socket", side_effect=AssertionError),
                self.assertRaises(p.ProviderError) as error,
            ):
                p.public_connection(("example.org", 443), 20)
            self.assertEqual(error.exception.code, 95)

    def test_broker_rejects_proxy_and_wrong_policy_before_worker(self):
        policy = cli["policy"]("openai/test")
        payload = dict(policy=policy, request=dict(model=policy["model"]), key="demo")
        for env, change in [
            ({"HTTPS_PROXY": "http://127.0.0.1"}, {}),
            ({}, {"destination": "other"}),
            ({}, {"request": dict(model="other")}),
        ]:
            source = io.BytesIO(
                p.frame(json.dumps(policy).encode())
                + p.frame(json.dumps(payload | change).encode())
            )
            out = io.BytesIO()
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(p, "complete", side_effect=AssertionError),
            ):
                p.broker(source, out, "unused")
            self.assertEqual(out.getvalue(), p.frame(b"N" + bytes([95])))

    def test_channel_real_process_rejects_invalid_route_and_closes(self):
        with patch.dict(os.environ, {"PATH": os.defpath}, clear=True):
            with p.broker_channel(dict(model="test", profile="fixture"), None) as fd:
                self.assertFalse(os.get_inheritable(fd))
                with self.assertRaises(p.ProviderError) as error:
                    p.exchange(fd, b'{"policy": {}}')
                self.assertEqual(error.exception.code, 95)
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_unsupported_dynamic_sdk_never_gets_call(self):
        policy = cli["policy"]("tinfoil/fixture")
        payload = dict(
            policy=policy, request=dict(model=policy["model"]), key="disabled"
        )
        source = io.BytesIO(
            p.frame(json.dumps(policy).encode()) + p.frame(json.dumps(payload).encode())
        )
        out = io.BytesIO()
        with patch.object(p, "tinfoil", side_effect=AssertionError):
            p.broker(source, out, "unused")
        self.assertEqual(out.getvalue(), p.frame(b"N" + bytes([95])))

    def test_no_secondary_query_before_tls(self):
        def addresses(host, port, **kwargs):
            self.assertEqual(host, "api.openai.com")
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]

        with (
            patch("socket.getaddrinfo", side_effect=addresses) as resolve,
            patch("socket.socket", side_effect=AssertionError),
            self.assertRaises(p.ProviderError) as failure,
        ):
            p.post(p.URLS["openai"], {}, {})
        resolve.assert_called_once()
        self.assertEqual(failure.exception.code, 95)

    def test_unexpected_redirect_is_counted_as_policy_denial(self):
        with patch("http.client.HTTPSConnection") as conn:
            conn.return_value.getresponse.return_value.status = 307
            with self.assertRaises(p.ProviderError) as error:
                p.post(p.URLS["openai"], {}, {})
        self.assertEqual(error.exception.code, 95)

    def test_safe_denial_explanation(self):
        self.assertIn("network policy", cli["cell_assurance"].discovery_error(95))

    def test_linux_route_prebound_at_isolate_lives_for_one_session(self):
        linux = cli["cell_linux"]
        policy = dict(model="test", profile="offline-check")
        parent, child = socket.socketpair()
        with (
            parent,
            child,
            patch.dict(vars(linux), _control=None, _namespace=None),
            patch("os.readlink", return_value="host"),
            patch("socket.socketpair", return_value=(parent, child)),
            patch("subprocess.Popen") as proc,
            patch("atexit.register"),
            patch.object(linux, "vm_sandbox", return_value=[]),
        ):
            child.sendall(b"guest")
            linux.isolate(policy, "fixed")
            proc.assert_called_once()
            with patch.object(p, "broker_channel", side_effect=AssertionError):
                with (
                    self.assertRaises(ValueError),
                    linux.session_broker(dict(policy, model="other")),
                ):
                    self.fail("accepted changed route")
            with patch.object(p, "broker_channel") as channel:
                with linux.session_broker(policy) as fd:
                    channel.assert_called_once_with(policy, "fixed")
                    self.assertIs(fd, channel.return_value.__enter__.return_value)
                channel.return_value.__exit__.assert_called_once()
                with self.assertRaises(ValueError), linux.session_broker(policy):
                    self.fail("reused live provider binding")

    def test_real_broker_binds_worker_and_scrubs_environment(self):
        import shutil

        node = shutil.which("node")
        if not node:
            self.skipTest("Host Node runtime unavailable")
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.dict(
                os.environ,
                {
                    "PATH": str(Path(node).parent) + ":" + os.defpath,
                    "CELL_SYNTHETIC": "forbidden",
                },
                clear=True,
            ),
        ):
            worker = Path(tmp) / "fixture.mjs"
            worker.write_text("""
                let message = "";
                for await(const chunk of process.stdin) message += chunk;
                const input = JSON.parse(message);
                if (process.env.CELL_SYNTHETIC) process.exit(31);
                if (process.argv[2] === "--renew") {
                    if ("key" in input || "request" in input) process.exit(31);
                    process.stdout.write("renewal");
                } else {
                    if (process.argv[2] !== "--progress-fd") process.exit(31);
                    const fs = await import("node:fs");
                    fs.writeSync(Number(process.argv[3]), "AGRV");
                    process.stdout.write(input.request.model);
                }
            """)
            policy = dict(profile="locked-v2", model="fixture")

            def call(**fields):
                return cli["encode"](dict(policy=policy, **fields))

            with p.broker_channel(policy, worker) as fd:
                self.assertEqual(p.exchange(fd, call(renew=True)), b"renewal")
                with self.assertRaises(p.ProviderError) as error:
                    p.exchange(fd, call(request=dict(model="unknown"), key="test"))
                self.assertEqual(error.exception.code, 95)
                stages = []
                self.assertEqual(
                    p.exchange(
                        fd,
                        call(request=dict(model="fixture"), key="test"),
                        stages.append,
                    ),
                    b"fixture",
                )
                self.assertEqual(
                    stages, ["attestation", "generation", "receipt", "verification"]
                )

    def test_real_renewal_channel_is_restricted_and_runs_independently(self):
        import shutil
        import time
        from concurrent.futures import ThreadPoolExecutor

        if not shutil.which("node"):
            self.skipTest("Host Node runtime unavailable")
        policy = dict(profile="locked-v2", model="fixture")
        turn = cli["encode"](
            dict(policy=policy, request=dict(model="fixture"), key="demo")
        )
        renewal = cli["encode"](dict(policy=policy, renew=True))
        left, right = socket.socketpair()
        with (
            tempfile.TemporaryDirectory() as tmp,
            left,
            right,
            ThreadPoolExecutor(1) as pool,
        ):
            worker = Path(tmp) / "fixture.mjs"
            worker.write_text("""
import fs from "node:fs";
let message = "";
for await (const chunk of process.stdin) message += chunk;
const input = JSON.parse(message);
const signal = name => new URL(name, import.meta.url);
if (process.argv[2] === "--renew") {
    if ("key" in input || "request" in input) process.exit(31);
    fs.writeFileSync(signal("waiting"), "");
    for (let n=0; !fs.existsSync(signal("done")); n++) {
        if (n > 500) process.exit(33);
        await new Promise(resolve => setTimeout(resolve, 10));
    }
    process.stdout.write("new");
} else {
    fs.writeFileSync(signal("done"), "");
    process.stdout.write("reply");
}
""")
            with p.broker_channel(policy, worker, renewal=right) as main:
                right.close()
                for invalid in (
                    turn,
                    b'{"renew":true,"policy":{}}',
                    cli["encode"](dict(policy=policy, renew=True, key="demo")),
                ):
                    with self.assertRaises(p.ProviderError) as err:
                        p.exchange(left.fileno(), invalid)
                    self.assertEqual(err.exception.code, 95)
                self.assertFalse((worker.parent / "done").exists())
                task = pool.submit(p.exchange, left.fileno(), renewal)
                until = time.monotonic() + 3
                while not (worker.parent / "waiting").exists():
                    self.assertLess(time.monotonic(), until)
                    time.sleep(0.01)
                self.assertEqual(p.exchange(main, turn), b"reply")
                self.assertEqual(task.result(timeout=2), b"new")

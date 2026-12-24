import asyncio
import io
import json
from pathlib import Path
import runpy
import socket
import subprocess
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class Inspection(unittest.TestCase):
    def setUp(self):
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.app = runpy.run_path(str(ROOT / "egress-policy.py"))
        self.state = dict(
            policy=dict(requests=5),
            name="demo",
            token="x" * 64,
            retention="memory",
            run_id="b" * 32,
            mode="incognito",
            save_out=False,
            session_key="DO_NOT_PRINT",
        )
        self.enterContext(patch.dict(self.app["turn"].__globals__, STATE=self.state))
        self.g = self.app["Gateway"]()

    def test_cli(self):
        self.assertTrue(self.cli["parse"](["inspect", "demo", "--json"]).json)
        self.assertFalse(self.cli["parse"](["inspect", "demo"]).json)

    def test_installed_version_never_substitutes_for_an_older_or_unknown_guest(self):
        inspect = self.cli["cell_inspect"]
        for vm, observed, expected in (
            ("Running", "4.29.0", "4.29.0"),
            ("Disposable Running", None, None),
            ("Disposable Running", "4.30.0", "4.30.0"),
            ("Running", "bogus", None),
            ("Stopped", "4.29.0", None),
        ):
            with (
                self.subTest(vm=vm, observed=observed),
                patch.object(inspect, "read_status", return_value=None),
            ):

                def output(as_json):
                    with patch("sys.stdout", io.StringIO()) as stream:
                        inspect.report(
                            "demo",
                            vm,
                            "unused",
                            as_json,
                            cell_version="4.30.0",
                            progress_state={"guest_version": observed},
                        )
                        return stream.getvalue()

                data = json.loads(output(True))
                self.assertEqual(data["cell_version"], "4.30.0")
                self.assertEqual(data["guest_version"], expected)
                self.assertIs(data["guest_modules_locked"], True if expected else None)
                report = output(False)
                self.assertIn("Installed Cell launcher 4.30.0", report)
                self.assertEqual("Versions differ" in report, expected == "4.29.0")
                if vm == "Stopped":
                    self.assertNotIn("Guest runtime", report)
                else:
                    self.assertIn("Guest runtime " + (expected or "unknown"), report)

    def test_relay_status_schema_and_old_gateway_coverage(self):
        inspect = self.cli["cell_inspect"]
        snap = self.g.snapshot()
        self.assertIsNone(snap["relay"]["broker_denials"])
        metrics = dict(request_bytes=111, response_bytes=222, broker_denials=3)
        for relay in (
            None,
            {},
            dict(metrics, url="PRIVATE"),
            dict(metrics, request_bytes=-1),
            dict(metrics, response_bytes=True),
            dict(metrics, broker_denials=1.5),
            dict(metrics, request_bytes=2**64),
        ):
            with self.assertRaises(ValueError):
                inspect.validate_status(dict(snap, relay=relay))
        old = snap.copy()
        del old["relay"]
        for status in (old, snap, dict(snap, relay=metrics)):
            status = inspect.validate_status(status)
            out = io.StringIO()
            with (
                patch.object(inspect, "read_status", return_value=status),
                patch("sys.stdout", out),
            ):
                inspect.report("demo", "Running", "socket", True)
                self.assertEqual(
                    json.loads(out.getvalue())["gateway"].get("relay"),
                    status.get("relay"),
                )
                out.seek(0)
                out.truncate()
                inspect.report("demo", "Running", "socket", False)
            report = out.getvalue()
            self.assertNotIn("Unexpected traffic", report)
            if status == old:
                self.assertIn("Relay counters  unknown", report)
            elif status == snap:
                self.assertIn("Broker denials  unavailable", report)
            else:
                self.assertIn("Relay payload bytes  111 in", report)
                self.assertIn("222 out", report)
                self.assertIn("Broker denials  3", report)

    def test_relay_status_uses_bounded_control_reply_with_rotation(self):
        inspect = self.cli["cell_inspect"]
        assurance = self.app["cell_assurance"]
        self.state["policy"].update(
            model=assurance.DEFAULT_NEAR, rotation=assurance.FOLLOW
        )
        self.state["broker_fd"] = 4
        gateway = self.app["Gateway"]()
        gateway.current = dict.fromkeys(assurance.FIELDS, "a" * 64)
        gateway.request_bytes = 8 * 1024**2 * 10_000
        gateway.response_bytes = 64 * 1024**2 * 10_000
        gateway.broker_denials = 4

        async def query():
            left, right = socket.socketpair()
            with left, right:
                reader, writer = await asyncio.open_connection(sock=left)
                right.sendall(b"inspect\n")
                await gateway.control(reader, writer)
                await writer.wait_closed()
                with right.makefile("rb") as stream:
                    return stream.readline(2049)

        reply = asyncio.run(query())
        self.assertLessEqual(len(reply), 2048)
        self.assertTrue(reply.endswith(b"\n"))
        self.assertNotIn(b"DO_NOT_PRINT", reply)
        self.assertNotIn(b"x" * 64, reply)
        self.assertEqual(inspect.validate_status(json.loads(reply)), gateway.snapshot())

    def test_probe_does_not_claim_to_test_the_command_worker(self):
        inspect = self.cli["cell_inspect"]
        snap = inspect.validate_status(
            dict(self.g.snapshot(), mode="probe", preflight=True)
        )
        out = io.StringIO()
        with (
            patch.object(inspect, "read_status", return_value=snap),
            patch("sys.stdout", out),
        ):
            inspect.report("demo", "Running", "socket", False)
        self.assertIn("synthetic", out.getvalue())
        self.assertNotIn("isolated command worker  passed", out.getvalue())

    def test_attestation_categories_cross_both_worker_paths(self):
        inspect = self.cli["cell_inspect"]
        for code, label in ((38, "quote_format"), (39, "attestation_collateral")):
            for exc in (
                subprocess.CalledProcessError(code, "SECRET"),
                inspect.ProviderError(code),
            ):
                self.assertEqual(inspect.category(exc, "worker"), label)
        self.assertEqual(inspect.ProviderError(40).code, 31)

    def test_batch_progress_is_bounded_and_keeps_guest_output_private(self):
        import threading

        inspect = self.cli["cell_inspect"]
        self.g.calls = 3
        self.g.successful = 2
        snap = self.g.snapshot()
        tick = threading.Event()

        class Output(io.StringIO):
            def flush(self):
                tick.set()

        out = Output()
        with patch.object(inspect, "read_status", return_value=snap) as read:
            with inspect.batch_progress("socket", out, interval=0.01):
                self.assertTrue(tick.wait(2))
            read.assert_called_with("socket")
        self.assertIn("3 of 5 requests used", out.getvalue())
        self.assertIn("2 completed", out.getvalue())
        self.assertIn("1 in progress", out.getvalue())
        self.assertNotIn("DO_NOT_PRINT", out.getvalue())
        tick.clear()
        with patch.object(inspect, "read_status", side_effect=OSError("SECRET")):
            with inspect.batch_progress("socket", out, interval=0.01):
                self.assertTrue(tick.wait(2))
        self.assertIn("status unavailable", out.getvalue())
        self.assertNotIn("SECRET", out.getvalue())

    def test_throttled_collateral_pauses_worker_and_quota(self):
        inspect = self.cli["cell_inspect"]

        class Writer(io.BytesIO):
            async def drain(self):
                pass

            def close(self):
                pass

        async def send():
            reader = asyncio.StreamReader()
            reader.feed_data(b"x" * 64 + (2).to_bytes(4, "big") + b"{}")
            writer = Writer()
            await self.g.handle(reader, writer)
            return writer.getvalue()[:1]

        for exc in (
            subprocess.CalledProcessError(88, "SECRET"),
            inspect.ProviderError(88),
        ):
            self.g = self.app["Gateway"]()
            with (
                patch.dict(self.app["turn"].__globals__, clock=lambda: 100),
                patch.dict(
                    self.app["turn"].__globals__,
                    turn=lambda body: (_ for _ in ()).throw(exc),
                ),
            ):
                self.assertEqual(asyncio.run(send()), b"B")
                self.assertEqual(asyncio.run(send()), b"B")
                status = inspect.validate_status(self.g.snapshot())
                self.assertEqual(status["used"], 1)
                self.assertEqual(status["last_failure"], "attestation_rate_limit")
                self.assertEqual(status["retry_after"], 300)
            with patch.dict(
                self.app["turn"].__globals__,
                clock=lambda: 401,
                turn=lambda body: (_ for _ in ()).throw(exc),
            ):
                self.assertEqual(asyncio.run(send()), b"B")
                self.assertEqual(self.g.snapshot()["retry_after"], 600)
            with patch.dict(
                self.app["turn"].__globals__,
                clock=lambda: 1002,
                turn=lambda body: (b"J", b"ok"),
            ):
                self.assertEqual(asyncio.run(send()), b"J")
                self.assertEqual(self.g.calls, 3)
                self.assertEqual(self.g.snapshot()["retry_after"], 0)
                self.assertEqual(self.g.backoff, 0)

    def test_mount_status_contains_count_only(self):
        inspect = self.cli["cell_inspect"]
        snap = self.g.snapshot()
        self.assertEqual(
            inspect.validate_status(dict(snap, mount_count=2))["mount_count"], 2
        )
        for value in (True, 0, -1, "/host/books", ["books"]):
            with self.assertRaises(ValueError):
                inspect.validate_status(dict(snap, mount_count=value))

    def test_legacy_library_visibility_is_a_boolean_only(self):
        inspect = self.cli["cell_inspect"]
        status = dict(self.g.snapshot(), library=True)
        self.assertTrue(inspect.validate_status(status)["library"])
        with self.assertRaises(ValueError):
            inspect.validate_status(dict(status, library="/host/books"))

    def test_gateway_snapshot(self):
        class Writer(io.BytesIO):
            async def drain(self):
                pass

            def close(self):
                pass

        async def send(body):
            reader = asyncio.StreamReader()
            reader.feed_data(b"x" * 64 + len(body).to_bytes(4, "big") + body)
            await self.g.handle(reader, Writer())

        async def run():
            with patch.dict(
                self.app["turn"].__globals__,
                turn=lambda body, quota=False: (b"J", b"ok"),
            ):
                await send(b"")
                await send(b"{}")
            for exc in (
                subprocess.CalledProcessError(31, "SECRET"),
                subprocess.TimeoutExpired("SECRET", 1),
                subprocess.CalledProcessError(32, "SECRET"),
                ValueError("SECRET"),
            ):
                with patch.dict(
                    self.app["turn"].__globals__,
                    turn=lambda b: (_ for _ in ()).throw(exc),
                ):
                    await send(b"{}")
            with patch.dict(self.app["turn"].__globals__, turn=lambda *a, **kw: None):
                await send(b"{}")

        asyncio.run(run())
        snap = self.g.snapshot()
        self.assertEqual(snap["used"], 5)
        self.assertEqual(snap["successful"], 1)
        self.assertEqual(snap["refusals"], 1)
        self.assertEqual(snap["failed"], 4)
        for reason in ("timeout", "provider", "verification", "policy"):
            self.assertEqual(snap["failures"][reason], 1)
        for marker in ("DO_NOT_PRINT", "SECRET", "x" * 64, "b" * 32):
            self.assertNotIn(marker, json.dumps(snap))
        self.assertFalse(snap["save_out"])
        self.assertFalse(snap["preflight"])
        self.assertEqual(self.g.adjust(0)["limit"], 5)

    def test_end_of_session_advice_respects_rate_limits_and_route(self):
        inspect = self.cli["cell_inspect"]
        snap = dict(self.g.snapshot(), renewal="deployment_unapproved")
        self.assertIn(
            "cell model trust demo --incognito --live", inspect.guidance(snap, "demo")
        )
        limited = dict(snap, retry_after=300)
        self.assertIn("300s", inspect.guidance(limited, "demo"))
        self.assertNotIn("--live", inspect.guidance(limited, "demo"))
        self.assertFalse(inspect.guidance(self.g.snapshot(), "demo"))

    def test_quota_and_renewal_have_specific_guidance(self):
        inspect = self.cli["cell_inspect"]
        full = dict(self.g.snapshot(), used=5, limit=5, ceiling=10, refusals=1)
        self.assertIn("cell system quota demo", inspect.guidance(full, "demo"))
        self.assertIn("ceiling", inspect.guidance(dict(full, ceiling=5), "demo"))
        self.assertNotIn(
            "cell system quota", inspect.guidance(full, "demo", exiting=True)
        )
        for kind in inspect.CATEGORIES:
            with self.subTest(category=kind):
                self.assertTrue(
                    inspect.guidance(dict(self.g.snapshot(), renewal=kind), "demo")
                )

    def test_fixed_schema(self):
        validate = self.cli["cell_inspect"].validate_status
        snap = self.g.snapshot()
        self.assertEqual(validate(snap), snap)
        for fields in (
            dict(prompt="secret"),
            dict(used="key"),
            dict(mode="other"),
            dict(failures={"secret": 1}),
            dict(preflight=1),
            dict(failed=7),
        ):
            with self.assertRaises(ValueError):
                validate(dict(snap, **fields))

    def test_older_provider_counters_stay_aggregate(self):
        inspect = self.cli["cell_inspect"]
        self.g.calls = 1
        self.g.last_failure = "provider"
        self.g.failures["provider"] = 1
        snap = self.g.snapshot()
        del snap["failures"][inspect.EXIT[111]]
        self.assertEqual(inspect.validate_status(snap), self.g.snapshot())
        for code in range(108, 111):
            del snap["failures"][inspect.EXIT[code]]
        self.assertEqual(inspect.validate_status(snap), self.g.snapshot())
        for label in inspect.AUDIT_ERRORS:
            del snap["failures"][label]
        self.assertEqual(inspect.validate_status(snap), self.g.snapshot())
        with self.assertRaises(ValueError):
            inspect.validate_status(
                dict(snap, failures={**snap["failures"], "audit_entry": 0})
            )
        for code in range(101, 108):
            del snap["failures"][inspect.EXIT[code]]
        self.assertEqual(inspect.validate_status(snap), self.g.snapshot())
        with self.assertRaises(ValueError):
            inspect.validate_status(
                dict(snap, failures={**snap["failures"], "receipt_signer": 0})
            )
        for code in range(96, 101):
            del snap["failures"][inspect.EXIT[code]]
        self.assertEqual(inspect.validate_status(snap), self.g.snapshot())
        with self.assertRaises(ValueError):
            inspect.validate_status(dict(snap, renewal="provider_server"))
        snap["failures"]["provider_server"] = 0
        with self.assertRaises(ValueError):
            inspect.validate_status(snap)

    def test_inspect_older_gateway_after_launcher_update(self):
        validate = self.cli["cell_inspect"].validate_status
        snap = self.g.snapshot()
        expected = self.g.snapshot()
        snap.pop("renewal")
        del snap["failures"]["deployment_unapproved"]
        self.assertEqual(validate(snap), expected)
        snap.pop("retry_after")
        for label in (
            "attestation_rate_limit",
            "quote_format",
            "attestation_collateral",
        ):
            del snap["failures"][label]
        self.assertEqual(validate(snap), expected)
        for extra in ("unexpected", "quote_format"):
            with self.assertRaises(ValueError):
                validate(dict(snap, failures={**snap["failures"], extra: 0}))
        with self.assertRaises(ValueError):
            validate(
                dict(
                    snap,
                    last_failure="attestation_rate_limit",
                    failed=1,
                    used=1,
                    failures={**snap["failures"], "attestation": 1},
                )
            )

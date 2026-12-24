"""Synthetic provider turns and concurrent spending controls. No provider access."""

import asyncio
import concurrent.futures
import io
import json
import runpy
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
bill = cli["cell_billing"]
NEAR = cli["cell_assurance"].DEFAULT_NEAR
RATE = dict(input="1", cached="0.5", output="2", max_input_tokens=1000)


def rates(**opts):
    return bill.parse(
        json.dumps(dict(version=1, rates={"openai/test": RATE}, **opts)), "openai/test"
    )


class Billing(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(folder) / "spend.sqlite"

    def test_default_rates_and_cli(self):
        for args in (
            ["run", "folio"],
            ["run", "folio", "--incognito", "--prompt-stdin"],
            ["run", "folio", "--input", "/tmp", "--budget", "4.5", "task"],
        ):
            if "--budget" not in args:
                args += ["--budget", "4.5"]
            parsed = cli["parse"](args)
            self.assertEqual(parsed.budget, "4.5")
            if "--input" in args:
                self.assertEqual((parsed.cmd, parsed.input, parsed.task),
                                 ("run", Path("/tmp"), ["task"]))
        parsed = cli["parse"](["run", "folio", "--budget", "4.5", "read", "this"])
        self.assertEqual(parsed.task, ["read", "this"])
        with self.assertRaisesRegex(ValueError, "only once"):
            cli["parse"](["run", "folio", "--budget", "1", "task", "--budget", "2"])
        for value in ["-1", "0", "inf", "1e5", "1.0000001", "10x", "NaN", " 1"]:
            with self.assertRaises(ValueError):
                bill.amount(value)
        self.assertEqual(cli["parse"](["system", "usage", "--json"]).cmd, "usage")
        rate = bill.pricing(self.path.parent, {"model": NEAR}, "5")
        self.assertEqual(
            bill.quote(rate, (1000000, 1000000, 500000)), bill.amount("1.353")
        )
        self.assertFalse(bill.shared(rate))
        self.assertEqual(rate["session_usd"], 5 * bill.USD)
        self.assertFalse(self.path.exists())

    def test_policy_fails_closed(self):
        for text in [
            '{"version":1,"version":1}',
            '{"version":1,"extra":2}',
            '{"version":1,"cell_daily_usd":0}',
            '{"version":1,"rates":{"x":{}}}',
        ]:
            with self.assertRaises(ValueError):
                bill.parse(text, NEAR)
        with self.assertRaises(ValueError):
            bill.parse('{"version":1,"session_usd":"1"}', NEAR, "2")
        with self.assertRaises(ValueError):
            bill.parse('{"version":1,"key_monthly_usd":"10"}', "other")
        with self.assertRaises(ValueError):
            bill.pricing(self.path.parent, {"model": "other"}, "5")
        with self.assertRaises(ValueError):
            bill.pricing(self.path.parent, {"profile": "local-v1"}, "5")

    def test_reports_count_final_usage_once(self):
        frame = dict(
            usage=dict(
                prompt_tokens=150,
                completion_tokens=9,
                total_tokens=159,
                prompt_tokens_details={"cached_tokens": 50},
            )
        )
        self.assertEqual(bill.tokens([{}, frame, frame, {}]), (150, 9, 50))
        for bad in [True, "1", -1, None, 100000001]:
            self.assertIsNone(
                bill.tokens({"usage": dict(prompt_tokens=bad, completion_tokens=9)})
            )
        self.assertIsNone(
            bill.tokens(
                {"usage": dict(prompt_tokens=12, completion_tokens=9, total_tokens=25)}
            )
        )
        self.assertIsNone(bill.tokens([frame, {"usage": {}}]))
        self.assertIsNone(bill.tokens({}))

    def test_anthropic_and_normalized_stream(self):
        raw = cli["cell_providers"].from_anthropic(
            dict(
                content=[dict(type="text", text="OK")],
                stop_reason="end_turn",
                usage=dict(
                    input_tokens=10,
                    cache_read_input_tokens=6,
                    cache_creation_input_tokens=3,
                    output_tokens=2,
                ),
            )
        )
        for stream in (False, True):
            normalized = cli["cell_local"].normalize(raw, dict(stream=stream))
            self.assertEqual(bill.tokens(normalized), (19, 2, 6))

    def test_concurrent_reservation_and_crash(self):
        rate = rates(key_monthly_usd="0.04", cell_daily_usd="0.04")
        barrier = threading.Barrier(2)

        def call(name):
            ledger = bill.Ledger(self.path, rate, name, "shared-key")
            barrier.wait(2)
            return ledger.reserve(bill.reservation(rate))

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(call, ["folio", "purple"]), ["ok", "month"])
        # Neither client settled. A new session still sees the held amount.
        self.assertEqual(
            bill.Ledger(self.path, rate, "another", "shared-key").reserve(
                bill.reservation(rate)
            ),
            "month",
        )
        self.assertEqual(
            bill.summary(self.path),
            dict(day=bill.reservation(rate), month=bill.reservation(rate)),
        )
        for word in (b"folio", b"purple", b"shared-key"):
            self.assertNotIn(word, self.path.read_bytes())

    def test_two_limits_are_atomic(self):
        rate = rates(cell_daily_usd="0.03", key_monthly_usd="1")
        one = bill.Ledger(self.path, rate, "a", "one")
        two = bill.Ledger(self.path, rate, "a", "two")
        price = bill.amount("0.02")
        self.assertEqual(one.reserve(price), "ok")
        self.assertEqual(two.reserve(price), "day")
        self.assertEqual(bill.summary(self.path), dict(day=price, month=price))
        one.settle(0)
        self.assertEqual(two.reserve(price), "ok")
        two.settle(20)
        self.assertEqual(bill.summary(self.path), dict(day=20, month=20))
        with self.assertRaises(ValueError):
            two.settle(0)

    def test_fail_closed_on_unavailable_ledger(self):
        rate = rates(key_monthly_usd="1")
        with bill.channel(bill.Ledger(self.path / "missing", rate, "a", "key")) as fd:
            meter = bill.Meter(dict(billing=rate, billing_fd=fd))
            self.assertFalse(meter.reserve(b"{}"))
            self.assertEqual(meter.block, "unavailable")
            self.assertFalse(meter.reserve(b"{}"))


class Writer(io.BytesIO):
    async def drain(self):
        pass

    def close(self):
        pass


class Gateway(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        app = runpy.run_path(str(ROOT / "egress-policy.py"))
        self.ns = app["turn"].__globals__
        self.path = (
            Path(self.enterContext(tempfile.TemporaryDirectory())) / "spend.sqlite"
        )
        rate = rates(key_monthly_usd="0.04", session_usd="0.08")
        fd = self.enterContext(
            bill.channel(bill.Ledger(self.path, rate, "demo", "SHARED"))
        )
        self.policy = cli["cell_providers"].rules("openai/test", {})
        self.ns["STATE"] = dict(
            policy=self.policy,
            approved_route=cli["SHA"](cli["encode"](self.policy)),
            root=".",
            retention="memory",
            session_key="SECRET",
            generation="demo",
            run_id="a" * 32,
            token="x" * 64,
            billing=rate,
            billing_fd=fd,
        )
        self.enterContext(patch.dict(self.ns, markers=lambda: []))
        self.g = app["Gateway"]()
        self.provider = self.enterContext(
            patch.object(self.ns["cell_providers"], "complete")
        )
        self.provider.return_value = dict(
            usage={"prompt_tokens": 50, "completion_tokens": 3},
            choices=[
                dict(
                    message=dict(role="assistant", content="fixture"),
                    finish_reason="stop",
                )
            ],
        )

    async def send(self, transport=None):
        body = b'{"model":"default","messages":[{"role":"user","content":"private"}],"stream":true}'
        r = asyncio.StreamReader()
        r.feed_data(b"x" * 64 + len(body).to_bytes(4, "big") + body)
        w = Writer()
        w.transport = transport
        await self.g.handle(r, w)
        return w.getvalue()[:1]

    async def test_reserve_and_settle(self):
        self.assertEqual(await self.send(), b"S")
        self.assertEqual(await self.send(), b"S")
        status = cli["cell_inspect"].validate_status(self.g.snapshot())
        u = status["telemetry"]["usage"]
        self.assertEqual((u["prompt"], u["completion"], u["unknown"]), (100, 6, 0))
        self.assertEqual(u["estimated"], bill.amount("0.000112"))
        self.assertEqual(bill.summary(self.path), {"month": u["estimated"]})
        for marker in ("SECRET", "private", "SHARED", "fixture", "demo"):
            self.assertNotIn(marker, json.dumps(status))
        u["untrusted"] = "payload"
        with self.assertRaises(ValueError):
            cli["cell_inspect"].validate_status(status)

    async def test_unknown_usage_is_held(self):
        del self.provider.return_value["usage"]
        self.assertEqual(await self.send(), b"S")
        self.assertEqual(await self.send(), b"P")
        self.assertEqual(self.g.calls, 1)
        self.assertEqual(self.g.meter.unknown, 1)
        self.assertEqual(self.g.meter.block, "month")
        self.assertEqual(self.g.meter.uncertain, bill.summary(self.path)["month"])
        self.provider.assert_called_once()

    async def test_no_refund_on_timeout(self):
        self.provider.side_effect = TimeoutError
        self.assertEqual(await self.send(), b"T")
        self.assertEqual(await self.send(), b"P")
        self.provider.assert_called_once()

    async def test_preflight_refused_without_charge(self):
        self.g.meter.rate["session_usd"] = 1
        self.assertEqual(await self.send(), b"P")
        self.assertEqual(self.g.calls, 0)
        self.assertEqual(self.g.meter.block, "session")
        self.assertFalse(self.path.exists())
        self.provider.assert_not_called()

    async def test_cancel_during_reserve(self):
        self.assertEqual(
            await self.send(Mock(is_closing=Mock(side_effect=[False, True]))), b""
        )
        self.assertEqual(self.g.calls, 0)
        self.assertEqual(bill.summary(self.path), {"month": 0})
        self.provider.assert_not_called()

    async def test_disconnect_releases_guest_forward(self):
        runner = runpy.run_path(str(ROOT / "templates/runner.py"))
        stream = asyncio.StreamReader()
        cancelled = asyncio.Event()

        async def forward(body):
            try:
                stream.feed_eof()
                await asyncio.sleep(10)
            finally:
                cancelled.set()

        with self.assertRaises(ConnectionResetError):
            await asyncio.wait_for(runner["while_connected"](stream, forward, b"{}"), 1)
        self.assertTrue(cancelled.is_set())

    async def test_breaker_recovers_without_replay(self):
        self.g.meter = bill.Meter({})
        now = 100
        with patch.dict(self.ns, clock=lambda: now):
            self.provider.side_effect = TimeoutError
            for _ in range(3):
                self.assertEqual(await self.send(), b"T")
            self.assertEqual(await self.send(), b"B")
            self.assertEqual(self.g.calls, 3)
            self.assertEqual(self.g.pause(), 30)
            now += 31
            self.provider.side_effect = None
            self.assertEqual(await self.send(), b"S")
            self.assertEqual(self.g.consecutive, 0)
            self.assertEqual(self.provider.call_count, 4)

    async def test_attestation_rejection_releases_hold(self):
        self.ns["STATE"].pop("approved_route")
        self.ns["STATE"].update(
            worker="fixture.mjs",
            broker_fd=5,
            policy=dict(profile="locked-v2", model="fixture", requests=5, ttl=3600000),
        )
        with patch.object(
            self.ns["cell_providers"],
            "exchange",
            side_effect=self.ns["cell_providers"].ProviderError(39),
        ) as call:
            self.assertEqual(await self.send(), b"H")
            call.assert_called_once()
            self.assertTrue(
                json.loads(call.call_args.args[1])["request"]["stream_options"][
                    "include_usage"
                ]
            )
        self.assertEqual(bill.summary(self.path), {"month": 0})
        self.assertEqual(self.g.meter.unknown, 0)
        self.assertEqual(self.g.calls, 1)
        self.provider.assert_not_called()

    async def test_provider_limit_cools_immediately(self):
        self.g.meter = bill.Meter({})
        self.provider.side_effect = self.ns["cell_providers"].ProviderError(34)
        self.assertEqual(await self.send(), b"B")
        self.assertEqual(await self.send(), b"B")
        self.assertEqual(self.g.calls, 1)
        self.provider.assert_called_once()
        self.assertGreater(self.g.telemetry()["cooldown"], 0)

    async def test_inflight_status_and_cancellation(self):
        started = threading.Event()
        release = threading.Event()

        def slow(*_):
            started.set()
            release.wait(3)
            raise TimeoutError

        self.provider.side_effect = slow
        task = asyncio.create_task(self.send())
        try:
            self.assertTrue(await asyncio.to_thread(started.wait, 2))
            t = self.g.snapshot()["telemetry"]
            self.assertEqual(t["stage"], "worker")
            self.assertGreater(t["usage"]["reserved"], 0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(self.g.closed)
            self.assertEqual(bill.summary(self.path)["month"], t["usage"]["reserved"])
        finally:
            release.set()

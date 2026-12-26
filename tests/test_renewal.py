"""Offline renewal and failure reporting across both gateway transports."""

import asyncio
import io
import json
import runpy
import subprocess
import time
import threading
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch, Mock, AsyncMock

ROOT = Path(__file__).resolve().parents[1]


class Writer(io.BytesIO):
    async def drain(self):
        pass

    def close(self):
        pass


class Renewal(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        app = runpy.run_path(str(ROOT / "egress-policy.py"))
        self.ns = app["turn"].__globals__
        self.policy = dict(profile="locked-v2", ttl=3600000, model="demo", requests=12)
        self.state = dict(
            policy=self.policy,
            token="x" * 64,
            session_key="SECRET",
            retention="memory",
            run_id="1" * 32,
            worker="locked.mjs",
            name="purple",
        )
        self.ns["STATE"] = self.state
        self.g = app["Gateway"]()
        self.inspect = app["cell_inspect"]
        self.now = int(time.time() * 1000)
        self.old = dict(at=self.now - 3301000, model="demo")
        self.fresh = dict(at=self.now, model="demo")

    async def send(self):
        reader = asyncio.StreamReader()
        reader.feed_data(b"x" * 64 + (2).to_bytes(4, "big") + b"{}")
        writer = Writer()
        await self.g.handle(reader, writer)
        return writer.getvalue()[:1]

    async def prime(self):
        self.state["_evidence"] = self.old
        with patch.dict(self.ns, turn=lambda body: (b"J", b"ok")):
            self.assertEqual(await self.send(), b"J")
        self.assertEqual(self.g.snapshot().get("renewal"), "scheduled")

    async def test_top_up_reschedules_renewal_after_quota_exhaustion(self):
        self.g.limit = 1
        await self.prime()
        await self.g.renewal_task
        self.assertEqual(self.g.renewal, "idle")
        renew = Mock(return_value=self.fresh)
        with patch.dict(self.ns, renew=renew):
            self.g.adjust(1)
            await asyncio.wait_for(self.g.renewal_task, 2)
        renew.assert_called_once()
        self.assertEqual(self.state["_evidence"], self.fresh)
        self.assertEqual(self.g.calls, 1)

    async def test_renewal_has_no_prompt_key_disk_or_quota(self):
        with patch(
            "subprocess.run", return_value=Mock(stdout=json.dumps(self.fresh))
        ) as run:
            await self.prime()
            await asyncio.wait_for(self.g.renewal_task, 2)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["node", "locked.mjs", "--renew"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), self.policy)
        self.assertEqual(self.g.calls, 1)
        self.assertEqual(self.state["_evidence"], self.fresh)
        self.assertEqual(
            self.inspect.validate_status(self.g.snapshot())["renewal"], "ready"
        )

    async def test_rate_limit_does_not_block_still_fresh_evidence(self):
        self.state["broker_fd"] = 7
        with patch.object(
            self.ns["cell_providers"],
            "exchange",
            side_effect=self.inspect.ProviderError(89),
        ) as call:
            await self.prime()
            await asyncio.wait_for(self.g.renewal_task, 2)
        self.assertEqual(
            json.loads(call.call_args.args[1]), dict(policy=self.policy, renew=True)
        )
        self.assertEqual(self.g.snapshot()["renewal"], "attestation_rate_limit")
        self.assertEqual(self.g.snapshot()["failed"], 0)
        self.assertEqual(self.state["_evidence"], self.old)
        with patch.dict(self.ns, turn=lambda body: (b"J", b"ok")):
            self.assertEqual(await self.send(), b"J")
            self.old["at"] -= 3600000
            self.assertEqual(await self.send(), b"B")
        self.assertEqual(self.g.calls, 2)

    async def test_renew_early_enough_to_survive_five_minute_throttle(self):
        self.old["at"] = self.now - 3100000
        now = [self.now / 1000]

        async def advance(seconds):
            now[0] += seconds

        renew = Mock(side_effect=[self.inspect.ProviderError(88), self.fresh])
        with (
            patch.dict(self.ns, renew=renew, clock=lambda: now[0]),
            patch("time.time", side_effect=lambda: now[0]),
            patch("asyncio.sleep", side_effect=advance),
        ):
            await self.prime()
            await self.g.renewal_task
            self.assertEqual(self.g.renewal, "ready")
            self.assertEqual(renew.call_count, 2)
            self.assertEqual(self.g.retry_after(), 0)
            self.assertEqual(self.g.calls, 1)
            self.assertEqual(now[0], self.now / 1000 + 300)
            self.assertGreater(self.g.renewal_lead(self.policy), 600)
            self.assertLessEqual(self.g.renewal_lead(dict(ttl=60000)), 20)

    async def test_busy_queue_does_not_start_a_late_request(self):
        worker = Mock(return_value=(b"J", b"ok"))
        with patch.dict(self.ns, turn=worker, QUEUE_TIMEOUT=0.01):
            async with self.g.lock:
                self.assertEqual(await asyncio.wait_for(self.send(), 0.2), b"N")
            self.assertEqual(self.g.calls, 0)
            worker.assert_not_called()
            self.assertEqual(await self.send(), b"J")
            worker.assert_called_once()

    async def test_failures_have_actionable_codes_without_replay(self):
        for exit_code, kind in (
            (33, b"T"),
            (34, b"B"),
            (35, b"U"),
            (36, b"C"),
            (39, b"H"),
            (111, b"h"),
            (94, b"D"),
        ):
            worker = Mock(side_effect=self.inspect.ProviderError(exit_code))
            # Exercise each response after any previous automatic pause expires.
            with patch.dict(self.ns, turn=worker, clock=lambda: self.g.pause_until + 1):
                self.assertEqual(await self.send(), kind)
                worker.assert_called_once()

    async def test_mac_renewal_does_not_hold_a_valid_turn(self):
        started = threading.Event()
        release = threading.Event()

        def slow(policy):
            started.set()
            release.wait(3)
            return self.fresh

        with patch.dict(self.ns, renew=slow):
            await self.prime()
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            try:
                with patch.dict(self.ns, turn=lambda body: (b"J", b"ok")):
                    self.assertEqual(await asyncio.wait_for(self.send(), 0.5), b"J")
                self.assertEqual(self.g.snapshot()["renewal"], "checking")
            finally:
                release.set()
                await self.g.renewal_task
            self.assertEqual(self.state["_evidence"], self.fresh)

    async def test_renewal_does_not_weaken_final_verdict(self):
        self.g.renewal = "checking"
        async with self.g.lock:
            with self.assertRaisesRegex(ValueError, "inference still active"):
                self.g.finish()

    async def test_renewal_retries_transient_failure_only_before_expiry(self):
        with (
            patch.dict(
                self.ns,
                renew=Mock(side_effect=[self.inspect.ProviderError(39), self.fresh]),
            ),
            patch("asyncio.sleep", new_callable=AsyncMock) as sleep,
        ):
            await self.prime()
            await self.g.renewal_task
            self.assertEqual([call.args[0] for call in sleep.await_args_list], [0, 60])
            self.assertEqual(self.g.snapshot()["renewal"], "ready")

    async def test_turn_queued_until_expiry_waits_for_dedicated_renewal(self):
        started, release = threading.Event(), threading.Event()
        self.state.update(broker_fd=7, renewal_fd=8)
        now = [self.now / 1000]

        def exchange(fd, data):
            self.assertEqual(fd, 8)
            self.assertEqual(json.loads(data), dict(policy=self.policy, renew=True))
            started.set()
            release.wait(3)
            return json.dumps(dict(self.fresh, at=self.now + 300000))

        used = []

        def use(body):
            used.append(self.state["_evidence"]["at"])
            return b"J", b"ok"

        with (
            patch.object(self.ns["cell_providers"], "exchange", side_effect=exchange),
            patch("time.time", side_effect=lambda: now[0]),
            patch.dict(self.ns, turn=use),
        ):
            await self.prime()
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            try:
                self.assertEqual(await asyncio.wait_for(self.send(), 0.5), b"J")
                async with self.g.lock:
                    queued = asyncio.create_task(self.send())
                    await asyncio.sleep(0)
                    self.assertEqual(self.g.queued, 1)
                    now[0] += 300
                await asyncio.sleep(0)
                self.assertEqual(self.g.calls, 2)
                self.assertEqual(used, [self.old["at"]])
            finally:
                release.set()
            self.assertEqual(await asyncio.wait_for(queued, 2), b"J")
            self.assertEqual(used, [self.old["at"], self.now + 300000])
            self.g.finish()

    async def test_invalidation_drains_late_result_before_next_renewal(self):
        started, release = threading.Event(), threading.Event()
        self.state.update(broker_fd=7, renewal_fd=8)

        def delayed(policy):
            started.set()
            release.wait(3)
            return self.fresh

        with patch.dict(self.ns, renew=delayed):
            await self.prime()
            self.assertTrue(await asyncio.to_thread(started.wait, 1))
            task = self.g.renewal_task
            try:
                task.cancel()
                await asyncio.sleep(0)
                self.assertTrue(self.g.verifier.locked())
            finally:
                release.set()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(self.g.verifier.locked())
            self.assertIs(self.state["_evidence"], self.old)

    async def test_cancel_sleep_on_exit(self):
        self.old["at"] = self.now
        await self.prime()
        self.g.finish()
        await asyncio.sleep(0)
        self.assertTrue(self.g.renewal_task.cancelled())

    async def test_day_of_renewals_throttles_and_provider_interruptions(self):
        # Model the host boundary separately from the gateway. Only completed
        # turns produce work and synthetic trace responses. Reopen the actual
        # encrypted workspace after losing all live launcher state.
        app = runpy.run_path(str(ROOT / "bin/cell"))
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        root, keys = home / "purple", home / "keys"
        root.mkdir()
        keys.mkdir()
        (keys / "purple.trace.key").write_bytes(b"k" * 32)
        sid, cid = self.state["run_id"], "b" * 32

        def reopen(create=False):
            return app["Workspace"](root, keys, "c" * 32, "default", create=create)

        w = reopen(create=True)
        w.begin_run(sid, cid)
        events = []

        # Advance only the simulated wall and retry clocks. Keep the real
        # event loop, gateway admission, metering and renewal threads.
        start = self.now / 1000
        now = [start]
        self.state.update(broker_fd=7, renewal_fd=8, _evidence=self.fresh)
        self.g.limit = self.g.ceiling = 100
        sent = []
        attempts = []

        async def advance(seconds):
            now[0] += seconds

        def exchange(fd, data):
            self.assertEqual(fd, 8)
            self.assertEqual(json.loads(data), dict(policy=self.policy, renew=True))
            step = len(attempts)
            attempts.append(step)
            if step % 5 == 0:
                raise self.inspect.ProviderError(88 if step % 10 else 39)
            return json.dumps(dict(model="demo", at=int(now[0] * 1000)))

        def worker(body):
            age = now[0] * 1000 - self.state["_evidence"]["at"]
            self.assertTrue(0 <= age < self.policy["ttl"])
            sent.append(age)
            if len(sent) % 7 == 0:
                raise self.inspect.ProviderError(36)
            return b"J", b"ok"

        with (
            patch.dict(self.ns, clock=lambda: now[0], turn=worker),
            patch.object(self.ns["cell_providers"], "exchange", side_effect=exchange),
            patch("time.time", side_effect=lambda: now[0]),
            patch("asyncio.sleep", side_effect=advance),
        ):
            for i in range(42):
                attempt = str(i + 1)
                events.append(dict(attempt=attempt))
                code = await self.send()
                self.assertEqual(code, b"C" if (i + 1) % 7 == 0 else b"J")
                if code == b"J":
                    answer = "saved turn " + attempt
                    events.append(
                        dict(
                            attempt=attempt,
                            request=dict(
                                messages=[dict(role="user", content="turn " + attempt)]
                            ),
                            response=dict(choices=[dict(message=dict(content=answer))]),
                        )
                    )
                    w.autosave(sid, "work", [("notes.txt", "file", answer.encode())])
                else:
                    events.append(dict(attempt=attempt, blocked=True))
                await asyncio.wait_for(self.g.renewal_task, 2)
                self.assertEqual(self.g.renewal, "ready")
            self.assertGreater(now[0] - start, 86400)
            self.assertEqual(self.g.calls, len(sent))
            self.assertEqual((self.g.successful, self.g.failures["transport"]), (36, 6))
            self.assertEqual(len(attempts), 45)
            self.assertNotIn("_renewed", self.state)
            self.g.finish()

        # A 43rd turn starts, then the launcher disappears before a response.
        events.append(dict(attempt="43"))
        trace = b"\n".join(
            json.dumps(dict(event, run_id=sid)).encode() for event in events
        )
        del w
        app["recover_pending"](reopen(), trace)
        restored = reopen()
        self.assertIsNone(restored.pending())
        self.assertEqual(restored.files(), {"notes.txt": b"saved turn 41"})
        self.assertEqual(
            json.loads(restored.history(cid))[-1], ["assistant", "saved turn 41"]
        )
        self.assertNotIn(b"turn 42", restored.history(cid))
        self.assertNotIn(b"turn 43", restored.history(cid))
        before = restored._index()
        app["recover_pending"](restored,trace)
        self.assertEqual(reopen()._index(),before)

    async def test_unapproved_is_distinct_on_both_transports(self):
        for error in (
            subprocess.CalledProcessError(91, "SECRET"),
            self.inspect.ProviderError(91),
        ):
            with patch.dict(self.ns, turn=Mock(side_effect=error)):
                self.assertEqual(await self.send(), b"A")
        status = self.inspect.validate_status(self.g.snapshot())
        self.assertEqual(status["last_failure"], "deployment_unapproved")
        out = io.StringIO()
        with (
            patch.object(self.inspect, "read_status", return_value=status),
            patch("sys.stdout", out),
        ):
            self.inspect.report("purple", "Running", "socket", False)
        self.assertIn("cell model trust purple --live", out.getvalue())
        self.assertNotIn("SECRET", out.getvalue())

    async def test_linux_renewal_uses_only_bound_policy(self):
        p = self.ns["cell_providers"]

        def frame(obj):
            return p.frame(json.dumps(obj).encode())

        request = dict(policy=self.policy, renew=True)
        inp = io.BytesIO(
            frame(self.policy)
            + frame(request)
            + frame(dict(request, key="SECRET"))
            + frame(dict(request, policy=dict(self.policy, model="other")))
        )
        out = io.BytesIO()
        with patch("subprocess.run", return_value=Mock(stdout=b"ok")) as run:
            p.broker(inp, out, "worker")
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], ["node", "worker", "--renew"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), self.policy)
        self.assertEqual(out.getvalue(), p.frame(b"Yok") + p.frame(b"N\x5f") * 2)

    async def test_rollout_burst_is_bounded_and_recovers(self):
        worker = Mock(side_effect=[self.inspect.ProviderError(91), (b"J", b"ok")])
        with patch.dict(self.ns, clock=lambda: 100, turn=worker):
            for _ in range(13):
                self.assertEqual(await self.send(), b"A")
            self.assertEqual(self.g.calls, 1)
            self.assertEqual(self.g.refusals, 0)
            self.assertEqual(worker.call_count, 1)
            status = self.inspect.validate_status(self.g.snapshot())
            self.assertEqual(status["retry_after"], 60)
            hint = self.inspect.guidance(status, "acme")
            self.assertIn("cell model trust acme --live", hint)
            self.assertNotIn("KDS", hint)
        with patch.dict(self.ns, clock=lambda: 161, turn=worker):
            self.assertEqual(await self.send(), b"J")
            self.assertEqual(self.g.snapshot()["retry_after"], 0)
            self.assertEqual(self.g.snapshot()["failed"], 1)
            self.assertFalse(self.inspect.guidance(self.g.snapshot(), "acme"))

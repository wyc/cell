"""Exercise the admin migration on synthetic installations only."""

import contextlib
import fcntl
import io
import json
import runpy
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import cell_assurance as assurance
import cell_audit as audit
import cell_rotation as rotation

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
MODEL = cli["MODEL"]
OLD = cli["PREVIOUS_MODEL"]
KIMI = "moonshotai/kimi-k3.1-pro-abliterated"
ROW = dict(zip(assurance.FIELDS, [c * 64 for c in "abcd"]))
NEW = dict(zip(assurance.FIELDS, [c * 64 for c in "ef12"]))


class Follow(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cells/acme"
        self.root.mkdir(parents=True)
        self.policy = self.home / "policy.json"
        self.locks = self.home / "logs/locks"
        self.locks.mkdir(parents=True)
        for name in ("acme", "_registry"):
            (self.locks / (name + ".lock")).touch()
        entry = dict(
            compose=[ROW["compose"]],
            gateway=[ROW["gateway"]],
            deployments=[ROW],
            requests=3000,
        )
        self.entries = {
            OLD: entry,
            MODEL: dict(entry, incognito_for=["acme"]),
            "other": entry,
        }
        self.before = json.dumps(self.entries).encode()
        self.policy.write_bytes(self.before)
        (self.root / "config.json").write_text(
            json.dumps(dict(name="acme", generation="a" * 32, model=OLD))
        )
        self.enterContext(
            patch.dict(
                cli["main"].__globals__, HOME=self.home, CELLS=self.home / "cells"
            )
        )
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.approval = self.enterContext(
            patch("builtins.input", return_value="trust near")
        )

    def test_admin_command(self):
        with (
            patch.object(sys, "argv", ["cell_rotation.py", "--provider", "near"]),
            patch("os.geteuid", return_value=0),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(sys.stdout, "isatty", return_value=True),
            patch.object(
                Path,
                "lstat",
                return_value=type("Info", (), {"st_uid": 0, "st_mode": 0o755}),
            ),
            patch.object(rotation, "follow_near") as follow,
        ):
            rotation.main()
        follow.assert_called_once_with(rotation.BIN.parent)

    def test_cancel_provider_review(self):
        self.approval.return_value = ""
        rotation.follow_near(self.home)
        self.assertIn("qwen-abliterated", self.out.getvalue())
        self.assertIn("Policy unchanged", self.out.getvalue())
        self.assertEqual(self.policy.read_bytes(), self.before)
        self.assertFalse(list(self.home.glob("near-policy.before-*")))

    def test_upgrade(self):
        rotation.follow_near(self.home)
        current = json.loads(self.policy.read_bytes())
        self.assertNotIn(OLD, current)
        self.assertNotIn("incognito_for", current[MODEL])
        self.assertEqual(current["other"], self.entries["other"])
        self.assertEqual(cli["cfg"](self.root)["model"], MODEL)
        self.assertEqual(cli["policy"](MODEL)["requests"], 3000)
        for model in assurance.NEAR_ALIASES.values():
            rules = cli["policy"](model)
            self.assertEqual(rules["rotation"], "near-hardware-v1")
            self.assertTrue(assurance.accepts(rules, NEW))
            self.assertFalse(assurance.accepts(rules, dict(NEW, compose="")))
        self.assertEqual(
            next(self.home.glob("near-policy.before-*")).read_bytes(), self.before
        )
        after = self.policy.read_bytes()
        rotation.follow_near(self.home)
        self.approval.assert_called_once()
        self.assertEqual(self.policy.read_bytes(), after)
        for args in (["new", "acme"], ["trust"], ["run", "acme", "--incognito"]):
            with self.assertRaises(ValueError):
                cli["parse"]([*args, "--model", "near/" + OLD])
        with patch.object(sys, "argv", ["cell", "models"]):
            cli["main"]()
        self.assertIn(KIMI, self.out.getvalue())
        self.assertNotIn(OLD, self.out.getvalue())
        trial = cli["parse"](["run", "acme", "--incognito", "--model", "near/" + KIMI])
        self.assertEqual(cli["trial_policy"](MODEL, trial)["model"], KIMI)

    def test_history_is_bound_to_its_original_trust(self):
        old = assurance.near_rules(OLD, self.entries[OLD])
        pinned = cli["policy"](MODEL)
        rotation.follow_near(self.home)
        active = cli["policy"](MODEL)
        history = cli["historical_rules"](active)
        self.assertIn(old, history)
        self.assertIn(pinned, history)

        def digest(p):
            return audit.SHA(audit.encode(p))

        self.assertNotEqual(digest(active), digest(pinned))
        allowed = audit.verification_rules(digest(active), active, history)
        self.assertFalse(assurance.accepts(allowed[digest(pinned)], NEW))
        with self.assertRaises(ValueError):
            audit.verification_rules(digest(active), active, [dict(old, model=KIMI)])
        key = Ed25519PrivateKey.generate()
        for i, rules in enumerate([old, pinned, active]):
            for kind in ("start", "failed"):
                audit.append(
                    self.root,
                    key,
                    "g",
                    digest(rules),
                    dict(kind=kind, attempt=str(i)),
                    {},
                )
        result = audit.check(
            *[
                (self.root / f).read_bytes()
                for f in ("host-audit.jsonl", "trace.jsonl", "head.json")
            ],
            key.public_key(),
            "g",
            digest(active),
            False,
            active,
            retired=history,
        )
        self.assertEqual(result["failed"], 3)

    def test_private_evidence_and_live_trust(self):
        rotation.follow_near(self.home)
        for model in assurance.NEAR_ALIASES.values():
            rules = cli["policy"](model)
            key = Ed25519PrivateKey.generate()
            signer = key.public_key().public_bytes_raw().hex()
            text = model + ":" + "1" * 64 + ":" + "2" * 64
            proof = dict(
                signature_kind="provider_tee",
                signing_algo="ed25519",
                signing_address=signer,
                text=text,
                signature=key.sign(text.encode()).hex(),
            )
            ev = dict(
                model=model,
                tcb="UpToDate",
                signer=signer,
                at=int(time.time() * 1000),
                gpu=dict(verified=True, devices=1),
                composeHash=NEW["compose"],
                launchHash=NEW["modelLaunch"],
                gateway=dict(
                    tcb="UpToDate",
                    composeHash=NEW["gateway"],
                    launchHash=NEW["gatewayLaunch"],
                ),
            )

            def verify(e):
                return audit.receipt_event(
                    "provider_tee", "a" * 32, time.time_ns(), rules, "b" * 64, e, proof
                )

            self.assertEqual(verify(ev)["evidence"]["launchHash"], NEW["modelLaunch"])
            for bad in (
                dict(model="other"),
                dict(gpu={}),
                dict(tcb="OutOfDate"),
                dict(launchHash=None),
                dict(composeHash=""),
            ):
                with self.assertRaises(ValueError):
                    verify(dict(ev, **bad))
            with contextlib.redirect_stdout(io.StringIO()) as out:
                assurance.trust(model, "administrator", rules, NEW, True)
            data = json.loads(out.getvalue())
            self.assertEqual(data["live"], "accepted")
            self.assertEqual(data["observed"], NEW)
            self.assertEqual(data["rotation"], "near-hardware-v1")

    def test_busy_invalid_or_partial_update(self):
        with (self.locks / "acme.lock").open() as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                rotation.follow_near(self.home)
        with patch("os.replace", side_effect=OSError), self.assertRaises(OSError):
            rotation.follow_near(self.home)
        self.assertEqual(self.policy.read_bytes(), self.before)
        for invalid in ("unknown", True):
            with self.assertRaises(ValueError):
                assurance.near_rules(MODEL, dict(self.entries[MODEL], rotation=invalid))
        with self.assertRaises(ValueError):
            assurance.near_rules(
                "other", dict(self.entries[MODEL], rotation="near-hardware-v1")
            )

    def test_two_turn_gateway_change_and_ambiguous_failures(self):
        import asyncio
        import subprocess
        from unittest.mock import Mock

        rotation.follow_near(self.home)
        rules = cli["policy"](MODEL)
        app = runpy.run_path(str(ROOT / "egress-policy.py"))
        registry = self.home / "markers"
        registry.write_bytes(b"")
        key = Ed25519PrivateKey.generate()
        signer = key.public_key().public_bytes_raw().hex()
        body = audit.encode(
            dict(model="default", messages=[dict(role="user", content="synthetic")])
        )

        def response(i):
            text = MODEL + ":" + "1" * 64 + ":" + f"{i:064x}"
            row = NEW if i else ROW
            ev = dict(
                model=MODEL,
                signer=signer,
                gpu=dict(verified=True, devices=1),
                tcb="UpToDate",
                at=int(time.time() * 1000) - 2000 + i,
                composeHash=row["compose"],
                launchHash=row["modelLaunch"],
                gateway=dict(
                    tcb="UpToDate",
                    composeHash=row["gateway"],
                    launchHash=row["gatewayLaunch"],
                ),
            )
            proof = dict(
                signature_kind="provider_tee",
                signing_algo="ed25519",
                signing_address=signer,
                text=text,
                signature=key.sign(text.encode()).hex(),
            )
            return audit.encode(
                dict(
                    receipt=proof,
                    evidence=ev,
                    output=dict(choices=[dict(text="ok")]),
                    stream=False,
                    id=str(i),
                )
            )

        class Writer(io.BytesIO):
            async def drain(self):
                pass

            def close(self):
                pass

        async def exercise(broker):
            state = dict(
                token="x" * 64,
                retention="memory",
                run_id="a" * 32,
                session_key="SENSITIVE",
                policy=rules,
                root=str(self.root),
                worker="locked.mjs",
                registry=str(registry),
                generation="g",
                mode="incognito",
            )
            if broker:
                state["broker_fd"] = 4
            app["turn"].__globals__["STATE"] = state
            g = app["Gateway"]()

            async def send():
                reader = asyncio.StreamReader()
                reader.feed_data(b"x" * 64 + len(body).to_bytes(4, "big") + body)
                writer = Writer()
                await g.handle(reader, writer)
                return writer.getvalue()[:1]

            outcomes = iter([0, 92, 1, 93, 2, 36, 94, 32, 105, 3])
            cached = []

            def run(*args, **kwargs):
                cached.append(
                    json.loads(args[1] if broker else kwargs["input"])["cached"]
                )
                n = next(outcomes)
                if n > 3:
                    raise (
                        app["cell_providers"].ProviderError(n)
                        if broker
                        else subprocess.CalledProcessError(n, "worker")
                    )
                return response(n) if broker else Mock(stdout=response(n))

            with (
                patch.object(app["cell_providers"], "exchange", side_effect=run)
                if broker
                else patch("subprocess.run", side_effect=run)
            ):
                self.assertEqual(await send(), b"J")
                self.assertEqual(await send(), b"J")
                status = app["cell_inspect"].validate_status(g.snapshot())
                self.assertEqual(status["rotation"]["changes"], 1)
                self.assertEqual(status["rotation"]["current"], NEW)
                self.assertNotIn("SENSITIVE", json.dumps(status))
                self.assertEqual(g.calls, 2)
                for code, category in (
                    (93, "route_changed"),
                    (36, "transport"),
                    (94, "receipt_unavailable"),
                    (32, "verification"),
                    (105, "receipt_signer"),
                ):
                    before = len(cached)
                    self.assertNotIn(await send(), (b"J", b"S"))
                    self.assertEqual(len(cached), before + 1)
                    self.assertEqual(g.last_failure, category)
                    if code == 93:
                        self.assertEqual(await send(), b"J")
                self.assertEqual(await send(), b"J")
                self.assertEqual(
                    [entry is None for entry in cached],
                    [True, False, True, False, True, False, False, False, False, True],
                )
                self.assertEqual(g.finish(), dict(calls=9, verified=4))
            self.assertEqual([p.name for p in self.root.iterdir()], ["config.json"])

        for broker in (False, True):
            asyncio.run(exercise(broker))

    def test_aliases(self):
        self.assertEqual(
            assurance.NEAR_ALIASES,
            {
                "1214": MODEL,
                "kimi": KIMI,
                "glm": "z-ai/glm-5.3-flash",
                "qwen": "Qwen/Qwen3.8-27B",
                "qwen-abliterated": "Qwen/Qwen3.8-27B-abliterated",
                "deepseek": "deepseek-ai/DeepSeek-V4.1-Flash-1214",
                "kimi-pro": "moonshotai/kimi-k3.1-pro",
            },
        )
        for alias, model in assurance.NEAR_ALIASES.items():
            self.assertEqual(cli["parse"](["model", "set", "acme", alias]).model, model)
            self.assertEqual(
                cli["parse"](["model", "test", "acme", "--model", alias]).trial_model,
                model,
            )
            self.assertEqual(
                cli["parse"](
                    ["test", "inference", "acme", "--model", alias]
                ).trial_model,
                model,
            )
            price = cli["cell_billing"].pricing(self.home, {"model": model}, "10")
            self.assertGreater(price["prompt"], 0)
            self.assertGreater(price["output"], 0)
            self.assertLessEqual(price["cached"], price["prompt"])
            for args in (["new", "demo"], ["trust"]):
                self.assertEqual(cli["parse"]([*args, "--model", alias]).model, model)
            self.assertEqual(
                cli["parse"](
                    ["run", "acme", "--incognito", "--model", alias]
                ).trial_model,
                model,
            )
            with self.assertRaises(ValueError):
                cli["parse"](["run", "acme", "--model", alias])

    def test_catalog_is_not_itself_an_approval(self):
        with patch.object(sys, "argv", ["cell", "model", "ls"]):
            cli["main"]()
        self.assertIn("qwen-abliterated", self.out.getvalue())
        self.assertIn("no policy", self.out.getvalue())
        self.assertEqual(self.policy.read_bytes(), self.before)
        for alias in ("glm", "qwen", "qwen-abliterated", "deepseek", "kimi-pro"):
            args = cli["parse"](["run", "acme", "--incognito", "--model", alias])
            with self.assertRaisesRegex(ValueError, "not approved"):
                cli["trial_policy"](MODEL, args)
        self.assertEqual(
            cli["parse"](["new", "demo", "--model", "local"]).model, "local/qwen"
        )

    def test_admin_policy_without_default_lists_other_routes(self):
        self.policy.write_text(json.dumps({KIMI: self.entries[MODEL]}))
        with patch.object(sys, "argv", ["cell", "model", "ls"]):
            cli["main"]()
        self.assertIn(f"near/{MODEL}  no policy", self.out.getvalue())
        self.assertIn(f"near/{KIMI}  pinned", self.out.getvalue())

    def test_workbench_requires_a_complete_baseline(self):
        rotation.follow_near(self.home)
        model = assurance.NEAR_ALIASES["qwen-abliterated"]
        with self.assertRaisesRegex(ValueError, "four-pin"):
            cli["check_image_model"](model)
        entries = json.loads(self.policy.read_bytes())
        entries[model] = dict(
            compose=[NEW["compose"]], gateway=[NEW["gateway"]], deployments=[NEW]
        )
        self.policy.write_text(json.dumps(entries))
        cli["check_image_model"](model)

    def test_preserve_existing_new_catalog_pins(self):
        alias = assurance.NEAR_ALIASES["glm"]
        self.entries[alias] = dict(self.entries[MODEL])
        self.policy.write_text(json.dumps(self.entries))
        rotation.follow_near(self.home)
        self.assertEqual(
            json.loads(self.policy.read_bytes())[alias], self.entries[alias]
        )
        self.assertFalse(assurance.follows(cli["policy"](alias)))
        self.assertTrue(
            assurance.follows(cli["policy"](assurance.NEAR_ALIASES["qwen"]))
        )

    def test_return_to_exact_pins(self):
        rotation.follow_near(self.home)
        for model in assurance.NEAR_ALIASES.values():
            automatic = cli["policy"](model)
            with (
                patch.object(rotation, "observe", return_value=(model, NEW)),
                patch("builtins.input", lambda s: s.split("'")[1]),
            ):
                rotation.rotate(self.home, "acme", False)
            strict = cli["policy"](model)
            self.assertNotIn("rotation", strict)
            self.assertFalse(assurance.accepts(strict, ROW))
            self.assertTrue(assurance.accepts(strict, NEW))
            self.assertIn(automatic, cli["historical_rules"](strict))

    def test_full_cache_is_replaced_once_and_original_failures_stay_signed(self):
        import subprocess
        from unittest.mock import Mock
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
        )

        rotation.follow_near(self.home)
        rules = cli["policy"](MODEL)
        digest = audit.SHA(audit.encode(rules))
        root = self.root
        (root / "state").mkdir()
        key = Ed25519PrivateKey.generate()
        signer = root / "signer"
        signer.write_bytes(
            key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        )
        registry = root / "markers"
        registry.write_bytes(b"")
        cache = root / "state/evidence.json"
        old = dict(at=int(time.time() * 1000) - 1000)
        cache.write_bytes(
            audit.signed(dict(evidence=old, policy=digest, generation="g"), key)
        )
        app = runpy.run_path(str(ROOT / "egress-policy.py"))
        state = dict(
            retention="full",
            generation="g",
            root=str(root),
            registry=str(registry),
            worker="demo",
            policy=rules,
            signer=str(signer),
            run_id="a" * 32,
            session_key="fixture",
            trace_key_hex="aa" * 32,
        )
        app["turn"].__globals__["STATE"] = state
        body = audit.encode(dict(model="default", messages=[dict(content="test")]))
        mismatch = subprocess.CalledProcessError(92, "worker")
        with patch("subprocess.run", side_effect=[mismatch, mismatch]) as worker:
            with self.assertRaises(subprocess.CalledProcessError):
                app["turn"](body)
        self.assertEqual(
            [json.loads(c.kwargs["input"])["cached"] for c in worker.call_args_list],
            [old, None],
        )
        self.assertFalse(cache.exists())
        self.assertEqual(len((root / "host-audit.jsonl").read_bytes().splitlines()), 2)
        ev = dict(
            model=MODEL,
            at=int(time.time() * 1000),
            composeHash=NEW["compose"],
            launchHash=NEW["modelLaunch"],
            gateway=dict(composeHash=NEW["gateway"], launchHash=NEW["gatewayLaunch"]),
        )
        response = Mock(
            stdout=audit.encode(
                dict(
                    request={},
                    output=dict(choices=[]),
                    stream=False,
                    id="test",
                    receipt=dict(text="test:r:s"),
                    evidence=ev,
                )
            )
        )
        with patch("subprocess.run", return_value=response) as worker:
            self.assertEqual(app["turn"](body)[0], b"J")
            self.assertIsNone(json.loads(worker.call_args.kwargs["input"])["cached"])
        self.assertEqual(
            audit.unpack(cache.read_bytes(), key.public_key())["evidence"], ev
        )
        newer = dict(ev, at=ev["at"] + 1)
        state.update(_renewed=newer, _evidence=newer)
        with (
            patch("time.time", return_value=(ev["at"] + 100) / 1000),
            patch(
                "subprocess.run",
                side_effect=subprocess.CalledProcessError(93, "worker"),
            ) as worker,
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                app["turn"](body)
            worker.assert_called_once()
            self.assertEqual(
                json.loads(worker.call_args.kwargs["input"])["cached"], newer
            )
        self.assertNotIn("_renewed", state)
        self.assertFalse(cache.exists())

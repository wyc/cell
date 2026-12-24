"""Synthetic deployment changes. Never use the installed policy or the network."""

import contextlib
import fcntl
import io
import json
import runpy
import sys
import tempfile
from types import SimpleNamespace
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import cell_audit as audit
import cell_rotation as rotation
import cell_opencode

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
pins = runpy.run_path(str(ROOT / "tests/near_legacy.py"))
MODEL = pins["MODEL_1214"]
OLD = pins["PINS_1214"]
NEW = dict(
    OLD, compose="ae58532f90da82a0ca72ed0acab8bcafa5c40b5172cc853eebed542f6919f311"
)


class Rotation(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.home / "policy.json"
        self.before = json.dumps(pins["UPGRADE"]).encode()
        self.path.write_bytes(self.before)
        (self.home / "cells/purple").mkdir(parents=True)
        self.locks = self.home / "logs/locks"
        self.locks.mkdir(parents=True)
        for name in ("_registry", "purple"):
            (self.locks / (name + ".lock")).touch()
        self.enterContext(patch.dict(cli["policy"].__globals__, HOME=self.home))
        self.old = cli["policy"](MODEL)
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def rotate(self, second=NEW, answer=True):
        def approve(prompt):
            return prompt.split("'")[1] if answer else ""

        with (
            patch.object(
                rotation, "observe", side_effect=[(MODEL, NEW), (MODEL, second)]
            ),
            patch("builtins.input", approve),
        ):
            rotation.rotate(self.home, "purple", False)

    def test_operator_handoff_needs_a_terminal_and_never_gets_a_key(self):
        launcher = str(self.home / "bin/launch")
        with (
            patch.object(
                sys,
                "argv",
                [
                    "cell_opencode.py",
                    "cell",
                    launcher,
                    "trust",
                    "purple",
                    "--incognito",
                    "--rotate",
                ],
            ),
            patch.object(sys.stdin, "isatty", return_value=False) as stdin,
            patch.object(sys.stdout, "isatty", return_value=True),
            patch("os.execv", side_effect=SystemExit) as execute,
            patch.object(cell_opencode, "binding_path", side_effect=AssertionError),
        ):
            with self.assertRaisesRegex(SystemExit, "interactive"):
                cell_opencode.main()
            execute.assert_not_called()
            stdin.return_value = True
            with self.assertRaises(SystemExit):
                cell_opencode.main()
            execute.assert_called_once_with(
                "/usr/bin/sudo",
                [
                    "/usr/bin/sudo",
                    "--",
                    str(self.home / "bin/cell_rotation.py"),
                    "purple",
                    "--incognito",
                ],
            )

    def test_provider_handoff(self):
        launcher = str(self.home / "bin/launch")
        command = ["model", "trust", "--provider", "near"]
        for extra in (
            ["purple"],
            ["--model", "1214"],
            ["--live"],
            ["--incognito"],
            ["--json"],
        ):
            with self.assertRaises(ValueError):
                cli["parse"]([*command, *extra])
        with (
            patch.object(sys, "argv", ["cell", "cell", launcher, *command]),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch.object(sys.stdout, "isatty", return_value=True),
            patch("os.execv", side_effect=SystemExit) as execute,
            self.assertRaises(SystemExit),
        ):
            cell_opencode.main()
        execute.assert_called_once_with(
            "/usr/bin/sudo",
            [
                "/usr/bin/sudo",
                "--",
                str(self.home / "bin/cell_rotation.py"),
                "--provider",
                "near",
            ],
        )

    def test_add_and_retire_handoff(self):
        launcher = str(self.home / "bin/launch")
        for option in (["--add"], ["--retire", "2"]):
            with (
                patch.object(
                    sys, "argv", ["cell", "cell", launcher, "trust", "purple", *option]
                ),
                patch.object(sys.stdin, "isatty", return_value=True),
                patch.object(sys.stdout, "isatty", return_value=True),
                patch("os.execv", side_effect=SystemExit) as execute,
                self.assertRaises(SystemExit),
            ):
                cell_opencode.main()
            self.assertEqual(execute.call_args.args[1][-len(option) :], option)

    def test_live_diff_is_read_only(self):
        with patch.dict(
            cli["main"].__globals__,
            measure=lambda model: NEW,
            cfg=lambda root: {"model": MODEL},
        ):
            with self.assertRaises(SystemExit) as outcome:
                cli["dispatch"](cli["parse"](["trust", "purple", "--live"]))
            self.assertEqual(outcome.exception.code, 1)
        self.assertIn("Changed from deployment 1  compose", self.output.getvalue())
        self.assertIn("cell model trust purple --rotate", self.output.getvalue())
        self.assertEqual(self.path.read_bytes(), self.before)

    def test_add_and_retire(self):
        for option in (["--add"], ["--retire", "1"]):
            cli["parse"](["trust", "purple", *option])
            with self.assertRaises(ValueError):
                cli["parse"](["trust", "purple", *option, "--live"])

        def review(**options):
            with (
                patch.object(rotation, "observe", return_value=(MODEL, NEW)),
                patch("builtins.input", lambda prompt: prompt.split("'")[1]),
            ):
                rotation.rotate(self.home, "purple", False, **options)

        review(add=True)
        both = cli["policy"](MODEL)
        self.assertEqual(both["deployments"], [OLD, NEW])
        self.assertEqual(cli["historical_rules"](both), [self.old])
        review(add=True)
        self.assertEqual(cli["policy"](MODEL), both)
        with self.assertRaises(ValueError):
            review(retire=2)
        review(retire=1)
        current = cli["policy"](MODEL)
        self.assertEqual(current["deployments"], [NEW])
        self.assertEqual(cli["historical_rules"](current), [self.old, both])
        with self.assertRaises(ValueError):
            review(retire=1)

    def test_review_and_retire(self):
        self.assertTrue(cli["parse"](["trust", "purple", "--rotate"]).rotate)
        for args in ([], ["purple", "--live"], ["purple", "--json"]):
            with self.assertRaises(ValueError):
                cli["parse"](["trust", *args, "--rotate"])
        self.rotate()
        updated = json.loads(self.path.read_bytes())
        self.assertEqual(updated[pins["MODEL"]], pins["POLICY"][pins["MODEL"]])
        self.assertEqual(updated[MODEL]["incognito_for"], ["acme"])
        self.assertEqual(updated[MODEL]["max_requests"], 10000)
        self.assertEqual(
            next(self.home.glob("near-policy.before-*.json")).read_bytes(), self.before
        )
        p = cli["policy"](MODEL)
        self.assertEqual(p["deployments"], [NEW])
        self.assertNotIn(OLD["compose"], json.dumps(p))
        self.assertEqual(cli["historical_rules"](p), [self.old])
        self.assertIn(NEW["compose"], self.output.getvalue())
        self.assertIn(OLD["compose"], self.output.getvalue())

    def test_choose_row_and_reapprove_prior_policy(self):
        other = dict(OLD, modelLaunch="e" * 64)
        entries = json.loads(self.before)
        entries[MODEL]["deployments"].append(other)
        self.path.write_text(json.dumps(entries))
        prior = cli["policy"](MODEL)

        def answer(prompt):
            return "1" if "Number" in prompt else prompt.split("'")[1]

        for pins in (NEW, OLD):
            with (
                patch.object(rotation, "observe", return_value=(MODEL, pins)),
                patch("builtins.input", answer),
            ):
                rotation.rotate(self.home, "purple", False)
            rules = cli["policy"](MODEL)
            self.assertEqual(rules["deployments"], [pins, other])
            self.assertEqual(cli["historical_rules"](rules), [prior])
            prior = rules

    def test_refuse_drift_busy_or_cancel(self):
        self.rotate(answer=False)
        self.assertEqual(self.path.read_bytes(), self.before)
        with self.assertRaises(ValueError):
            self.rotate(second=dict(NEW, gatewayLaunch="0" * 64))
        with (self.locks / "purple.lock").open() as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            with self.assertRaises(BlockingIOError):
                self.rotate()
        self.assertEqual(self.path.read_bytes(), self.before)
        self.assertFalse(list(self.home.glob("near-policy.before-*")))

    def test_service_observation_uses_live_checks_only(self):
        with patch("subprocess.run") as run:
            run.return_value.returncode = 1
            run.return_value.stdout = json.dumps(
                dict(
                    model=MODEL, source="administrator", live="unapproved", observed=NEW
                )
            ).encode()
            with (
                patch.object(
                    Path,
                    "lstat",
                    return_value=SimpleNamespace(st_mode=0o40700, st_uid=501, st_gid=0),
                ),
                patch("pwd.getpwuid", return_value=SimpleNamespace(pw_gid=20)),
            ):
                self.assertEqual(
                    rotation.observe(self.home, "purple", True), (MODEL, NEW)
                )
                self.assertEqual(
                    run.call_args.args[0][1:],
                    ["trust", "purple", "--incognito", "--live", "--json"],
                )
                self.assertEqual(run.call_args.kwargs["user"], 501)
                self.assertEqual(run.call_args.kwargs["group"], 20)
                self.assertEqual(run.call_args.kwargs["extra_groups"], [])
                run.return_value.stdout = b""
                with self.assertRaises(ValueError):
                    rotation.observe(self.home, "purple", False)

    def test_already_current_and_concurrent_admin_change(self):
        with (
            patch.object(rotation, "observe", return_value=(MODEL, OLD)),
            patch("builtins.input") as ask,
        ):
            rotation.rotate(self.home, "purple", False)
            ask.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.before)
        self.path.write_bytes(self.before + b" ")
        with self.assertRaisesRegex(ValueError, "changed"):
            rotation.publish(self.home, self.before, {})
        self.assertEqual(self.path.read_bytes(), self.before + b" ")

    def test_signed_history_spanning_rotation(self):
        key = Ed25519PrivateKey.generate()
        name = key.public_key().public_bytes_raw().hex()
        text = MODEL + ":" + "0" * 64 + ":" + "1" * 64
        receipt = dict(
            signature_kind="provider_tee",
            signing_address=name,
            signing_algo="ed25519",
            text=text,
            signature=key.sign(text.encode()).hex(),
        )

        def add(ident, p, row):
            evidence = dict(
                model=MODEL,
                signer=name,
                composeHash=row["compose"],
                launchHash=row["modelLaunch"],
                gpu=dict(verified=True, devices=1),
                tcb="UpToDate",
                gateway=dict(
                    tcb="UpToDate",
                    composeHash=row["gateway"],
                    launchHash=row["gatewayLaunch"],
                ),
                at=int(time.time() * 1000),
            )
            digest = audit.SHA(audit.encode(p))
            audit.append(
                self.home, key, "g", digest, dict(kind="start", attempt=ident), {}
            )
            audit.append(
                self.home,
                key,
                "g",
                digest,
                dict(
                    kind="provider_tee",
                    attempt=ident,
                    id=ident,
                    req="0" * 64,
                    resp="1" * 64,
                    e2ee=True,
                    receipt=receipt,
                    evidence=evidence,
                ),
                {},
            )
            return evidence

        old_evidence = add("old", self.old, OLD)
        private = self.home / "private"
        private.mkdir()
        for kind, kw in [
            ("start", {}),
            (
                "provider_tee",
                dict(tag="c" * 64, evidence=old_evidence, provider=receipt),
            ),
        ]:
            audit.append_receipt(
                private,
                key,
                "g",
                audit.SHA(audit.encode(self.old)),
                "a" * 32,
                "b" * 32,
                kind,
                self.old,
                **kw,
            )
        self.rotate()
        p = cli["policy"](MODEL)
        digest = audit.SHA(audit.encode(p))
        retired = cli["historical_rules"](p)

        def check(history):
            data = [
                (self.home / f).read_bytes()
                for f in ("host-audit.jsonl", "trace.jsonl", "head.json")
            ]
            return audit.check(
                *data, key.public_key(), "g", digest, True, p, retired=history
            )

        with self.assertRaises(ValueError):
            check([])
        self.assertEqual(
            audit.check_receipts(
                private, key.public_key(), "g", digest, "a" * 32, p, retired=retired
            )["verified"],
            1,
        )
        add("new", p, NEW)
        self.assertEqual(check(retired)["verified"], 2)
        add("stale", p, OLD)
        with self.assertRaisesRegex(ValueError, "unapproved"):
            check(retired)

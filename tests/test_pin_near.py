"""Offline tests of the operator-approved rollout. All state is synthetic."""

import contextlib
import io
import json
from pathlib import Path
import runpy
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
pin = runpy.run_path(str(ROOT / "tests/near_legacy.py"))
MODEL = pin["MODEL_1214"]
EXPECTED = pin["PINS_1214"]


class PinNear(unittest.TestCase):
    def test_retired_installer_cannot_restore_legacy_approval(self):
        import subprocess

        for options in ([], ["--add-1214"]):
            result = subprocess.run(
                [ROOT / "scripts/pin-near", *options], capture_output=True
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn(b"retired", result.stderr)

    def test_strict_trust_requires_each_pin(self):
        rules = cli["cell_assurance"].near_rules(MODEL, pin["UPGRADE"][MODEL])
        with contextlib.redirect_stdout(io.StringIO()):
            for field in EXPECTED:
                with self.subTest(field=field), self.assertRaises(SystemExit):
                    cli["cell_assurance"].trust(
                        MODEL,
                        "administrator",
                        rules,
                        {**EXPECTED, field: "0" * 64},
                        True,
                    )
            cli["cell_assurance"].trust(MODEL, "administrator", rules, EXPECTED, True)

    def test_platform_defaults(self):
        for platform in ("darwin", "linux"):
            with self.subTest(platform=platform), patch("sys.platform", platform):
                self.assertEqual(cli["parse"](["new", "next"]).model, MODEL)
                self.assertEqual(
                    cli["parse"](["new", "next", "--model", "kimi"]).model,
                    cli["NEAR_ALIASES"]["kimi"],
                )

    def test_model_worker_rejects_each_mismatch(self):
        import subprocess

        policy = pin["UPGRADE"][MODEL]
        # Invoke the exact release decision from the model worker without inference.
        program = """
            import { checkEvidence } from "./model/locked.mjs";
            import { readFileSync } from "node:fs";
            import assert from "node:assert/strict";
            const { model, policy, sample } = JSON.parse(readFileSync(0,"utf8"));
            const rules={...policy,model};
            const verify = pins => checkEvidence({
                model, algo:"ed25519", at:Date.now(), signer:"a".repeat(64),
                tcb:"UpToDate", gpu:{ verified:true, devices:1 },
                composeHash:pins.compose, launchHash:pins.modelLaunch,
                gateway:{tcb:"UpToDate", composeHash:pins.gateway, launchHash:pins.gatewayLaunch},
            },rules);
            verify(sample);
            const approved = rules.deployments[0];
            rules.deployments[0] = {...approved, modelLaunch:"0".repeat(64)};
            assert.throws(()=>verify(sample),/unapproved evidence/);
            rules.deployments[0] = approved;
            for(const field of Object.keys(sample)) {
                const changed={...sample,[field]:"0".repeat(64)};
                assert.throws(()=>verify(changed),/unapproved evidence/);
            }
            const other={...sample,modelLaunch:"1".repeat(64),gatewayLaunch:"2".repeat(64)};
            rules.deployments.push(other);
            verify(other);
            assert.throws(()=>verify({...sample,gatewayLaunch:other.gatewayLaunch}),/unapproved evidence/);
        """
        subprocess.run(
            ["node", "--input-type=module", "-e", program],
            cwd=ROOT,
            input=json.dumps(
                dict(model=MODEL, policy=policy, sample=EXPECTED)
            ).encode(),
            check=True,
            timeout=10,
        )

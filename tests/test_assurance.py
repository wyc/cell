import contextlib
import io
import json
import runpy
import sys
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
env = cli["main"].__globals__
sample = dict(
    compose="a" * 64, gateway="b" * 64, modelLaunch="c" * 64, gatewayLaunch="d" * 64
)


class Assurance(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.keys = self.home / "keys"
        self.keys.mkdir()
        self.root = self.home / "cells/acme"
        self.root.mkdir(parents=True)
        self.policy = self.home / "policy.json"
        self.config = dict(
            name="acme", model=cli["MODEL"], generation="1" * 32, schema=3
        )
        (self.root / "config.json").write_text(json.dumps(self.config))
        self.rules = dict(
            compose=[sample["compose"]],
            gateway=[sample["gateway"]],
            deployments=[sample],
        )
        self.write_policy()
        self.enterContext(
            patch.dict(
                env,
                HOME=self.home,
                KEYS=self.keys,
                CELLS=self.home / "cells",
                lima=self.fail,
            )
        )

    def write_policy(self):
        self.policy.write_text(json.dumps({cli["MODEL"]: self.rules}))

    def command(self, *args):
        out = io.StringIO()
        with (
            patch.object(sys, "argv", ["cell", *args]),
            contextlib.redirect_stdout(out),
        ):
            cli["main"]()
        return json.loads(out.getvalue())

    def test_trust_local_and_live(self):
        with patch.dict(env, measure=lambda model: self.fail("offline")):
            report = self.command("trust", "acme", "--json")
            self.assertEqual(report["source"], "administrator")
            self.assertEqual(report["live"], "unchecked")
            self.assertEqual(report["deployments"], [sample])
            self.assertIn("provider_retention", report["unknown"])
        with patch.dict(env, measure=lambda model: sample):
            self.assertEqual(self.command("trust", "--live", "--json")["live"], "match")
        original = self.policy.read_bytes()
        with patch.dict(env, measure=lambda model: dict(sample, modelLaunch="e" * 64)):
            with self.assertRaises(SystemExit):
                self.command("trust", "--live", "--json")
        self.assertEqual(original, self.policy.read_bytes())

    def test_candidate_diagnostics_never_approve_or_relay_raw_errors(self):
        original = self.policy.read_bytes()
        for code, text in [
            (25, "live gateway TLS"),
            (27, "rate limit"),
            (28, "server error"),
            (29, "No model candidate"),
            (42, "Gateway quote"),
            (50, "Gateway Intel TCB status is OutOfDate"),
            (68, "Model Intel DCAP"),
            (70, "Model Intel TCB status is OutOfDate"),
            (75, "TDRelaunchAdvised"),
            (79, "P-256"),
            (80, "dstack"),
            (81, "collateral"),
            (85, "launch measurement"),
            (87, "AMD KDS.*60 seconds"),
            (90, "AMD KDS.*3600 seconds"),
            (91, "did not pass"),
        ]:
            failure = subprocess.CalledProcessError(
                code, ["node"], stderr=b"private remote error"
            )
            with (
                patch.dict(env, run=Mock(side_effect=failure)),
                contextlib.redirect_stderr(io.StringIO()) as err,
                self.assertRaisesRegex(ValueError, text) as caught,
            ):
                self.command(
                    "trust",
                    "--model",
                    "near/deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated",
                    "--live",
                    "--json",
                )
            self.assertNotIn(
                "private remote error", str(caught.exception) + err.getvalue()
            )
            self.assertEqual(self.policy.read_bytes(), original)
            self.assertFalse((self.keys / "near-policy.json").exists())
            self.assertFalse((self.keys / "near-1214-policy.json").exists())

    def test_trust_reports_1214_for_all_legacy_routes(self):
        pins = runpy.run_path(str(ROOT / "tests/near_legacy.py"))
        self.policy.write_text(json.dumps(pins["UPGRADE"]))
        self.config["model"] = pins["MODEL"]
        (self.root / "config.json").write_text(json.dumps(self.config))
        with patch.object(sys, "platform", "darwin"):
            self.assertEqual(
                self.command("trust", "--json")["model"], pins["MODEL_1214"]
            )
        self.assertEqual(
            self.command("trust", "acme", "--json")["model"], pins["MODEL_1214"]
        )
        private = self.command("trust", "acme", "--incognito", "--json")
        self.assertEqual(private["model"], pins["MODEL_1214"])
        self.assertEqual(private["deployments"], [pins["PINS_1214"]])
        self.assertEqual(cli["cfg"](self.root), dict(self.config, model=cli["MODEL"]))

    def test_dstack_trust_requires_all_four_pins(self):
        report = dict(sample, model=cli["MODEL"], platform="dstack-snp")
        process = Mock(stdout=json.dumps(report))
        with patch.dict(env, run=Mock(return_value=process)):
            current = self.command("trust", "--live", "--json")
            self.assertEqual(current["platform"], "dstack-snp")
            self.assertEqual(current["observed"], sample)
            self.assertEqual(current["live"], "match")
            del self.rules["deployments"]
            self.write_policy()
            with self.assertRaises(SystemExit):
                self.command("trust", "--live", "--json")
            self.assertEqual(cli["inspect_near"]()["deployments"], [sample])

    def test_bad_policy(self):
        for bad in (
            [],
            [{}],
            [dict(sample, compose="5" * 64)],
            [dict(sample, modelLaunch="secret")],
        ):
            self.rules["deployments"] = bad
            self.write_policy()
            with self.assertRaises(ValueError):
                env["policy"](cli["MODEL"])

    def test_privacy_does_not_replay_subprocess_output(self):
        outputs = {
            "fdesetup": "FileVault is On.\n",
            "sysctl": "total = 1.00M  used = 0.00M free = 1.00M",
            "tmutil": "[Included] /private/secret",
            "pmset": " hibernatemode 3\n",
        }

        def probe(*cmd):
            return outputs.get(Path(cmd[0]).name, "private/secret")

        module = env["cell_assurance"]
        with patch.object(module, "probe", probe):
            report = self.command("doctor", "--privacy", "--json")
            self.assertEqual(report["filevault"], "on")
            self.assertEqual(report["swap"], "allocated")
            self.assertEqual(report["time_machine"], "included")
            self.assertEqual(report["terminal_capture"], "unknown")
            self.assertNotIn("secret", json.dumps(report))
        with patch.object(module, "probe", return_value=None):
            self.assertEqual(
                self.command("doctor", "--privacy", "--json")["filevault"], "unknown"
            )

    def test_dedicated_scope(self):
        with patch.dict("os.environ", CELL_DEDICATED="acme"):
            with self.assertRaisesRegex(ValueError, "dedicated"):
                self.command("inspect", "other", "--json")
            with self.assertRaisesRegex(ValueError, "dedicated"):
                self.command("test-isolation", "acme", "other")

    def test_vault_rebinding_checks_duplicates(self):
        env["credential"]("other", b'[{"value":{"key":"other"}}]')
        dest = self.keys / "acme.provider.json"
        dest.write_text(json.dumps({"onepassword": "a" * 64}))
        with (
            patch.dict(env, read_key_frame=lambda: "other"),
            patch("resource.setrlimit"),
            patch("sys.stdin.isatty", return_value=False),
        ):
            with self.assertRaisesRegex(ValueError, "assigned"):
                self.command("credential", "acme", "--rebind")
        self.assertEqual(json.loads(dest.read_text())["onepassword"], "a" * 64)
        with (
            patch.dict(env, read_key_frame=lambda: "replacement"),
            patch("resource.setrlimit"),
            patch("sys.stdin.isatty", return_value=False),
            patch.object(sys, "argv", ["cell", "credential", "acme", "--rebind"]),
        ):
            cli["main"]()
        self.assertEqual(
            json.loads(dest.read_text()), {"onepassword": cli["SHA"](b"replacement")}
        )

    def test_release_enforcement(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        release = env["cell_release"]
        base = self.home / "lima" / env["BASE"]
        base.mkdir(parents=True)
        for name in ("disk", "lima.yaml"):
            (base / name).write_bytes(name.encode())
        inputs = release.manifest(base, env["SHARE"], env["BIN"])
        key = Ed25519PrivateKey.generate()
        (self.home / "base.pub").write_bytes(
            key.public_key().public_bytes(
                Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
            )
        )
        with self.assertRaises(ValueError):
            release.verify(self.home, inputs)
        manifest = self.home / "base.json"
        manifest.write_bytes(env["encode"](inputs) + b"\n")
        test_key = self.home / "signer"
        test_key.write_bytes(
            key.private_bytes(
                env["Encoding"].PEM, env["PrivateFormat"].PKCS8, env["NoEncryption"]()
            )
        )
        signed = subprocess.check_output(
            [sys.executable, "-IB", ROOT / "scripts/sign-base.py", manifest, test_key]
        )
        self.assertEqual(signed.strip(), env["signed"](inputs, key))
        (self.home / "base.signed").write_bytes(signed)
        release.verify(self.home, inputs)
        (base / "disk").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            release.verify(self.home, release.manifest(base, env["SHARE"], env["BIN"]))
        with self.assertRaises(ValueError):
            release.verify(self.home, dict(inputs, runtime="other"))
        (base / "disk").unlink()
        (base / "disk").symlink_to(base / "lima.yaml")
        with self.assertRaises((ValueError, OSError)):
            release.manifest(base, env["SHARE"], env["BIN"])

    def test_base_checks_before_clone(self):
        (self.home / "logs").mkdir()
        (self.home / "logs/workspace-v3.ready").write_bytes(b"3\n")
        (self.home / "base.signed").write_bytes(b"missing key")
        with patch.dict(env, state=lambda vm: "Stopped"):
            with self.assertRaises((ValueError, OSError)):
                with env["ready_base"]():
                    self.fail("unsigned clone")
            with self.assertRaises(ValueError):
                with env["ready_base"](refresh=True):
                    self.fail("replaced pinned base")

    def test_provisioning(self):
        script = (ROOT / "templates/provision.sh").read_text()
        self.assertNotIn("| bash", script)
        self.assertIn("sha512", script)
        self.assertIn("dpkg-query", script)

    def test_mac_findings(self):
        def probe(*cmd):
            if cmd[0].endswith("diskutil"):
                return '<?xml version="1.0"?><plist version="1.0"><dict><key>Snapshots</key><array><dict><key>Name</key><string>private</string></dict></array></dict></plist>'
            if cmd[-1] == "kern.coredump":
                return "1"
            if cmd[-1].endswith("/keys"):
                return "[Excluded] /a/keys"
            return None

        with patch.object(env["cell_assurance"], "probe", probe):
            report = self.command("doctor", "--privacy", "--json")
            self.assertEqual(report["data_volume_snapshots"], "present")
            self.assertEqual(report["core_dumps"], "enabled")
            self.assertEqual(report["time_machine_keys"], "excluded")
            self.assertNotIn("private", json.dumps(report))

    def test_runtime_mismatch_blocks_session_before_boot(self):
        (self.home / "base.signed").write_bytes(b"incomplete")
        with patch.dict(env, state=lambda vm: "Stopped", start_vm=self.fail):
            with self.assertRaisesRegex(ValueError, "signed base"):
                with env["session"](self.root, dict(port=12345)):
                    self.fail("session under invalid approval")

    def test_installation_limits_core_dumps(self):
        self.assertGreaterEqual(
            (ROOT / "setup-host.sh").read_text().count("ulimit -c 0"), 2
        )

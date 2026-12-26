"""First-run behavior against a synthetic Lima inventory, without a VM or network."""

import contextlib
import fcntl
import io
import json
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Base(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for folder in ("keys", "cells", "logs", "archive"):
            (self.home / folder).mkdir()
        with patch.dict(
            os.environ,
            CELL_HOME=str(self.home),
            CELLS_DIR=str(self.home / "cells"),
            CELL_KEY_DIR=str(self.home / "keys"),
        ):
            self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.base = self.cli["BASE"]
        self.stamp = self.home / "logs/workspace-v3.ready"
        self.policy = self.home / "policy.json"
        self.policy.write_text(
            json.dumps(
                {self.cli["MODEL"]: dict(compose=["a" * 64], gateway=["b" * 64])}
            )
        )
        self.vms = {}
        self.actions = []
        self.fail_build = False
        self.stall_check = False
        self.reject_check = False
        self.verifier_updates = []
        self.out = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.err = self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(
            patch.dict(
                self.cli["main"].__globals__,
                lima=self.lima,
                port=lambda used: 50000 + len(used),
            )
        )
        self.enterContext(patch("shutil.which", return_value="/fixture"))

    def command(self, *args):
        with patch.object(sys, "argv", ["cell", *args]):
            self.cli["main"]()

    def lima(self, action, *args, **kw):
        if action == "list":
            return subprocess.CompletedProcess(
                [], 0, stdout="".join(f"{k} {v}\n" for k, v in self.vms.items())
            )
        self.actions.append(action)
        if action == "create":
            self.vms[args[1]] = "Stopped"
        elif action == "start":
            self.vms[args[0]] = "Running"
        elif action == "shell":
            self.assertEqual(self.vms[args[0]], "Running")
            if "/usr/local/sbin/cell-verify" in args:
                self.assertGreater(kw["timeout"], 90)
                self.assertLessEqual(kw["timeout"], 180)
                if kw.get("input") is not None:
                    body = (ROOT / "templates/cell-verify").read_bytes()
                    self.assertEqual(kw["input"], body)
                    self.assertEqual(args[-1], self.cli["SHA"](body))
                    self.verifier_updates.append(args[0])
                else:
                    self.assertEqual(kw["stdin"], subprocess.DEVNULL)
                if self.stall_check:
                    raise subprocess.TimeoutExpired("limactl", kw["timeout"])
                if self.reject_check:
                    raise subprocess.CalledProcessError(1, ["limactl", "shell"])
                return
            with tarfile.open(fileobj=io.BytesIO(kw["input"])) as payload:
                self.assertIn("cell-verify", payload.getnames())
                self.assertTrue(all(f.isfile() and not f.pax_headers for f in payload))
            # Slow provisioning must not block active cells' marker checks.
            with self.cli["lock"]("_registry"):
                pass
            if self.fail_build:
                raise subprocess.CalledProcessError(1, ["limactl", "shell"])
        elif action == "stop":
            self.vms[args[0]] = "Stopped"
        elif action == "rename":
            self.assertNotIn(args[1], self.vms)
            self.vms[args[1]] = self.vms.pop(args[0])
        elif action == "delete":
            self.assertTrue(args[-1].startswith("cellp-"))
            folder = self.home / "lima" / args[-1]
            (folder / ".cell-owner").unlink()
            folder.rmdir()
            del self.vms[args[-1]]
        elif action == "clone":
            self.assertEqual(self.vms[args[0]], "Stopped")
            self.assertEqual(self.stamp.read_bytes(), b"3\n")
            self.assertIn("--mount-none", args)
            if args[1].startswith("cellp-"):
                (self.home / "lima" / args[1]).mkdir(parents=True)
            self.vms[args[1]] = "Stopped"
        else:
            self.fail(f"unexpected Lima action {action}")

    def test_run_preflight_distinguishes_missing_legacy_and_incomplete_cells(self):
        root = self.home / "cells/folio"

        # The operator asks the service for the configured model before a run.
        def preflight():
            self.command("trust", "folio", "--json")

        with self.assertRaisesRegex(
            self.cli["CellConfigError"],
            "No cell named folio.*cell run folio -t folio",
        ):
            preflight()
        self.assertFalse(root.exists())
        root.mkdir()
        with self.assertRaisesRegex(
            self.cli["CellConfigError"], "config.json is missing"
        ):
            preflight()
        (root / "cell.conf").write_text("legacy fixture")
        with self.assertRaisesRegex(
            self.cli["CellConfigError"],
            "legacy cell.*cell data export folio --deliverables-only",
        ):
            preflight()
        self.assertEqual(list(root.iterdir()), [root / "cell.conf"])
        self.assertFalse(self.actions)

    def test_local_only_guard_runs_before_prompt_or_vm(self):
        self.command("new", "acme")
        actions = self.actions.copy()
        with self.assertRaisesRegex(ValueError, "local inference"):
            self.command("run", "acme", "--incognito", "--local-only", "--prompt-stdin")
        self.assertEqual(actions, self.actions)
        self.assertFalse((self.home / "keys/acme.provider.json").exists())

    def test_linux_new_uses_host_near_key_without_qwen_or_approval(self):
        self.policy.unlink()
        self.stamp.write_bytes(b"3\n")
        self.vms[self.base] = "Stopped"
        self.cli["credential"]("_near", b'[{"value":{"key":"host-fixture"}}]')
        with (
            patch("sys.platform", "linux"),
            patch.object(self.cli["cell_linux"], "isolate"),
            patch("shutil.which", return_value=None),
            patch.object(self.cli["cell_local"], "policy", side_effect=AssertionError),
        ):
            self.command("new", "box", "--dry-run")
            self.assertIn("Hosted inference", self.out.getvalue())
            self.command("new", "box")
            self.assertIn("Using the shared NEAR default", self.out.getvalue())
            self.assertIn("review the NEAR deployment", self.out.getvalue())
            self.command("model", "ls")
            self.assertIn(
                self.cli["MODEL"] + "  no policy (default)", self.out.getvalue()
            )
            self.command("model", "trust", "--json")
            report = json.loads(self.out.getvalue().splitlines()[-1])
            self.assertEqual(report["model"], self.cli["MODEL"])
            self.assertEqual(report["source"], "none")
            self.assertFalse((self.home / "keys/near-1214-policy.json").exists())
            self.assertFalse((self.home / "keys/box.provider.json").exists())
            self.assertNotIn("host-fixture", self.out.getvalue() + self.err.getvalue())
            config = self.cli["cfg"](self.home / "cells/box")
            self.assertEqual(config["model"], self.cli["MODEL"])
            self.assertNotIn("local_digest", config)
            with self.assertRaisesRegex(self.cli["ModelSetupError"], "Node.js"):
                self.cli["require_backend"](config["model"])
        self.assertEqual(self.actions, ["clone"])

    def test_linux_new_offline_cannot_use_shared_near_key(self):
        self.cli["credential"]("_near", b'[{"value":{"key":"host-fixture"}}]')
        with (
            patch("sys.platform", "linux"),
            patch.object(self.cli["cell_linux"], "isolate"),
        ):
            for args in (["--offline"], ["--model", "local"]):
                with self.assertRaisesRegex(ValueError, "Local Qwen is not installed"):
                    self.command("new", "box", *args)
        self.assertFalse((self.home / "cells/box").exists())
        self.assertFalse(self.actions)

    def test_offline_cell_has_no_credential_setup_or_provider_fallback(self):
        local = self.cli["cell_local"]
        rules = dict(
            profile=local.PROFILE,
            model=local.MODEL,
            weights="a" * 64,
            runtime="b" * 64,
            requests=500,
        )
        self.vms[self.base] = "Stopped"
        self.stamp.write_bytes(b"3\n")
        with patch.object(local, "policy", return_value=rules):
            self.command("new", "offline", "--offline")
            self.command("open", "offline", "--check-credential", "--local-only")
            with self.assertRaisesRegex(ValueError, "credentials"):
                self.command("credential", "offline")
            with self.assertRaisesRegex(ValueError, "receipts"):
                self.command("open", "offline", "--incognito", "--receipts")
        self.assertEqual(self.actions, ["clone"])
        self.assertNotIn("NEAR", self.out.getvalue())
        with patch.object(local, "policy", return_value=dict(rules, weights="b" * 64)):
            with self.assertRaisesRegex(ValueError, "changed"):
                self.command("open", "offline")
        self.assertEqual(self.actions, ["clone"])

    def test_remote_is_pinned_without_a_saved_credential(self):
        self.vms[self.base] = "Stopped"
        self.stamp.write_bytes(b"3\n")
        self.command("new", "pilot", "--model", "openai/demo")
        self.assertNotIn("NEAR", self.out.getvalue())
        self.assertFalse((self.home / "keys/pilot.provider.json").exists())
        self.command("trust", "pilot", "--json")
        report = json.loads(self.out.getvalue().splitlines()[-1])
        self.assertEqual(report["api_variable"], "CELL_OPENAI_API_KEY")
        self.assertEqual(report["assurance"], "provider-trust")
        for flags in ([], ["--incognito"], ["--fresh"]):
            with self.assertRaisesRegex(ValueError, "allow-unattested"):
                self.command("run", "pilot", *flags)
        with patch.dict(
            self.cli["launch"].__globals__,
            read_key_frame=lambda: report["digest"] + " test-only",
        ):
            with self.assertRaisesRegex(ValueError, "mismatched provider approval"):
                self.command(
                    "run", "pilot", "--allow-unattested", "--key-input", "pipe"
                )
        with self.assertRaisesRegex(ValueError, "at launch"):
            self.command("credential", "pilot")
        with (
            patch.object(
                self.cli["cell_providers"],
                "policy",
                return_value=dict(report, upstream="different"),
            ),
            self.assertRaisesRegex(ValueError, "changed"),
        ):
            self.command("pilot", "--allow-unattested")
        self.assertEqual(self.actions, ["clone"])

    def test_restrict_workspace_inference(self):
        self.command("new", "acme")
        self.command("workspace", "new", "acme", "reading")
        self.command("config", "set", "acme", "-w", "reading", "--trust", "attested")
        for label, expected in (("reading", "attested"), ("default", "configured")):
            self.command("config", "show", "acme", "-w", label, "--json")
            config = json.loads(self.out.getvalue().splitlines()[-1])
            self.assertEqual((config["workspace"], config["trust"]), (label, expected))
        for flags in (["--cancel"], ["--cpus", "4"], ["--trust", "local"]):
            with self.assertRaises(ValueError):
                self.command("config", "set", "acme", "--trust", "attested", *flags)
        with self.assertRaises(ValueError):
            self.command("config", "set", "acme", "-w", "reading", "--memory", "8")

    def test_cleanup_is_read_only_and_redacts_matches(self):
        self.vms[self.base] = "Stopped"
        self.stamp.write_bytes(b"3\n")
        self.command("new", "pilot", "--model", "anthropic/demo")
        folder = self.home / "lima/cell-pilot"
        folder.mkdir(parents=True)
        disk = folder / "disk"
        disk.write_bytes(b"synthetic")
        log = folder / "ha.stderr.log"
        log.write_bytes(b"sample")
        self.command("cleanup", "pilot")
        self.assertIn("No session ID pattern in 2 files", self.out.getvalue())
        marker = "ses_" + "a" * 26
        log.write_text(marker)
        with self.assertRaisesRegex(ValueError, "pattern found"):
            self.command("cleanup", "pilot")
        self.assertNotIn(marker, self.out.getvalue() + self.err.getvalue())
        self.assertEqual(log.read_text(), marker)
        self.vms["cell-pilot"] = "Running"
        with self.assertRaisesRegex(ValueError, "Stop the cell"):
            self.command("cleanup", "pilot")
        self.assertEqual(self.actions, ["clone"])

    def test_select_model_on_unused_cell_requires_approved_route(self):
        self.command("new", "acme")
        before = self.actions.copy()
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.command("model", "set", "acme", "kimi")
        config = self.home / "cells/acme/config.json"
        self.assertEqual(json.loads(config.read_text())["model"], self.cli["MODEL"])
        policies = json.loads(self.policy.read_text())
        assurance = self.cli["cell_assurance"]
        policies[assurance.KIMI] = dict(
            compose=[], gateway=[], rotation=assurance.FOLLOW
        )
        self.policy.write_text(json.dumps(policies))
        self.command("model", "set", "acme", "kimi")
        self.assertEqual(json.loads(config.read_text())["model"], assurance.KIMI)
        self.assertEqual(self.actions, before)

    def test_multiple_near_models_require_their_own_approval(self):
        self.vms[self.base] = "Stopped"
        self.stamp.write_bytes(b"3\n")
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.command("new", "pilot", "--model", "near/other/model")
        policies = json.loads(self.policy.read_text())
        policies["other/model"] = dict(compose=["c" * 64], gateway=["d" * 64])
        self.policy.write_text(json.dumps(policies))
        self.command("new", "pilot", "--model", "near/other/model")
        self.command("trust", "pilot", "--json")
        report = json.loads(self.out.getvalue().splitlines()[-1])
        self.assertEqual(report["model"], "other/model")
        self.assertEqual(report["compose"], ["c" * 64])
        self.assertEqual(self.actions, ["clone"])

    def test_generation_output_matches_new_cell_and_rejects_collision(self):
        self.stamp.write_bytes(b"3\n")
        self.vms[self.base] = "Stopped"
        args = ["new", "pilot-a-12345678", "--days", "1", "--print-generation"]
        self.command(*args)
        generation = json.loads(
            (self.home / "cells" / args[1] / "config.json").read_bytes()
        )["generation"]
        self.assertEqual(self.out.getvalue(), generation + "\n")
        with self.assertRaisesRegex(ValueError, "name already in use"):
            self.command(*args)
        self.assertEqual(self.out.getvalue(), generation + "\n")

    def test_workspace_key_provisioned_before_first_checkpoint(self):
        keys = self.cli["cell_keys"]
        wrap = os.urandom(32)
        self.command("new", "demo", "--key-store", "1password", "--dry-run")
        self.assertFalse(self.actions)
        with self.assertRaisesRegex(ValueError, "operator launcher"):
            self.command("new", "demo", "--key-store", "1password")
        self.assertFalse(self.actions)
        token = keys.incoming.set((None, wrap))
        try:
            self.command("new", "demo", "--key-store", "1password")
        finally:
            keys.incoming.reset(token)
        record = (self.home / "keys/demo.trace.key").read_bytes()
        self.assertNotIn(wrap, record)
        self.assertEqual(keys.info(record)["backend"], "1password")
        with self.assertRaisesRegex(ValueError, "Missing or mismatched"):
            self.command("workspaces", "demo")
        token = keys.incoming.set((wrap, None))
        try:
            self.command("workspaces", "demo")
            self.assertIn("default 0 chats", self.out.getvalue())
        finally:
            keys.incoming.reset(token)

    def test_first_new_builds_once_then_reuses(self):
        self.command("new", "acme")
        self.command("new", "second")
        self.assertEqual(
            self.actions,
            [
                "create",
                "start",
                "shell",
                "stop",
                "start",
                "shell",
                "stop",
                "rename",
                "clone",
                "clone",
            ],
        )
        self.assertIn("Building", self.err.getvalue())
        self.assertIn("Base verified", self.err.getvalue())
        self.assertIn("Created acme", self.out.getvalue())
        self.assertIn("cell run acme", self.out.getvalue())
        self.assertIn("stopped", self.out.getvalue())
        for name in ("acme", "second"):
            self.assertEqual(self.vms["cell-" + name], "Stopped")
            self.assertTrue((self.home / "cells" / name / "config.json").exists())

    def test_lima_never_prompts_to_start_a_clone_or_renamed_vm(self):
        run = Mock()
        with patch.dict(self.cli["lima"].__globals__, run=run):
            for op in ("clone", "rename"):
                self.cli["lima"](op, "source", "destination")
                self.assertIn("--tty=false", run.call_args.args)
                self.assertIn("--start=false", run.call_args.args)

    def test_final_message_requires_stopped_clone(self):
        def failed_clone(action, *args, **kw):
            result = self.lima(action, *args, **kw)
            if action == "clone":
                self.vms[args[1]] = "Running"
            return result

        with patch.dict(self.cli["main"].__globals__, lima=failed_clone):
            with self.assertRaisesRegex(ValueError, "not stopped"):
                self.command("new", "acme")
        self.assertNotIn("Created acme", self.out.getvalue())

    def test_verify_timeout_stops_without_publishing(self):
        self.stall_check = True
        with self.assertRaisesRegex(ValueError, "verification timed out"):
            self.command("new", "acme")
        self.assertNotIn("Running", self.vms.values())
        self.assertNotIn(self.base, self.vms)
        self.assertFalse(self.stamp.exists())
        self.assertFalse((self.home / "cells/acme").exists())
        self.assertEqual(list((self.home / "keys").iterdir()), [])
        self.stall_check = False
        self.command("new", "acme")
        self.assertEqual(self.actions.count("create"), 1)
        self.assertEqual(self.actions.count("shell"), 3)
        self.assertEqual(self.actions.count("clone"), 1)

    def test_missing_prepared_guest_rebuilds(self):
        self.stall_check = True
        with self.assertRaises(ValueError):
            self.command("new", "acme")
        self.vms.clear()
        self.stall_check = False
        self.command("new", "acme")
        self.assertEqual(self.actions.count("create"), 2)
        self.assertEqual(self.actions.count("clone"), 1)

    def test_failed_verification_names_guest_and_retains_it_for_retry(self):
        self.reject_check = True
        with self.assertRaisesRegex(
            ValueError, r"verification failed.*build-[a-f0-9]{10}"
        ) as raised:
            self.command("new", "acme")
        (candidate,) = self.vms
        self.assertIn(candidate, str(raised.exception))
        self.assertEqual(self.vms[candidate], "Stopped")
        self.assertFalse(self.stamp.exists())
        self.reject_check = False
        self.command("new", "acme")
        self.assertEqual(self.actions.count("create"), 1)
        self.assertEqual(self.actions.count("clone"), 1)

    def test_verifier_only_update_requires_a_successful_recheck(self):
        candidate = "build-0123456789"
        self.vms[candidate] = "Stopped"
        pending = self.stamp.with_suffix(".pending")
        old = self.cli["RC1_VERIFIER_UPDATE"][0]
        pending.write_text(f"{candidate} {old}")
        digest = self.cli["SHA"](self.cli["bootstrap_archive"]())
        with patch.dict(self.cli["main"].__globals__, RC1_VERIFIER_UPDATE=(old, digest)):
            self.reject_check = True
            with self.assertRaisesRegex(ValueError, "verification failed"):
                self.command("base")
            self.assertFalse(self.stamp.exists())
            self.assertTrue(pending.exists())
            self.assertEqual(self.vms, {candidate: "Stopped"})
            self.reject_check = False
            self.command("base")
        self.assertEqual(self.verifier_updates, [candidate, candidate])
        self.assertNotIn("create", self.actions)
        self.assertEqual(self.vms, {self.base: "Stopped"})
        self.assertFalse(pending.exists())

    def test_verifier_transfer_checks_digest_before_install(self):
        script = self.home / "check"
        script.write_text("echo original\n")
        body = b"echo verified\n"
        setup = """
systemctl() { echo active; }
mktemp() { command mktemp "$0/stage.XXXXXXXX"; }
install() { cp "$7" "$8"; }
"""
        for payload in (b"echo truncated", body):
            result = subprocess.run(
                ["bash", "-c", setup + self.cli["BASE_CHECK"], self.home,
                 script, self.cli["SHA"](body)],
                input=payload, capture_output=True,
            )
            self.assertFalse(list(self.home.glob("stage.*")))
            if payload != body:
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(script.read_text(), "echo original\n")
            else:
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b"verified\n")
                self.assertEqual(script.read_bytes(), body)

    def test_firewall_check_requires_live_default_drop_output_chain(self):
        probe = (ROOT / "templates/cell-verify").read_text().split(
            "test -x /opt/runtime/bin/opencode"
        )[0]
        nft = self.home / "nft"
        nft.write_text(
            '#!/bin/sh\n[ "$*" = "-j list chain inet cell out" ] || exit 2\n'
            'printf "%s" "$REPLY_JSON"\nexit "$STATUS"\n'
        )
        nft.chmod(0o700)
        chain = dict(family="inet", table="cell", name="out", type="filter",
                     hook="output", prio=0, policy="drop")

        def reply(*chains):
            return json.dumps({"nftables": [{"metainfo": {}},
                *({"chain": c} for c in chains), {"rule": {}}]})

        for payload, status, error in (
            (reply(chain), 0, None),
            (reply(chain), 1, "status 1"),
            ("{", 0, "Invalid nft JSON"),
            (reply(), 0, "Expected one live chain"),
            (reply(chain, chain), 0, "Expected one live chain"),
            (reply(chain | {"policy": "accept"}), 0, "policy expected"),
            (reply(chain | {"hook": "input"}), 0, "hook expected"),
            (reply(chain | {"prio": False}), 0, "prio expected"),
        ):
            with self.subTest(error=error):
                result = subprocess.run(
                    ["bash", "-c", "systemctl() { :; }\n" + probe + "echo verified\n"],
                    env=dict(os.environ, PATH=f"{self.home}:{os.environ['PATH']}",
                             REPLY_JSON=payload, STATUS=str(status)),
                    capture_output=True, text=True, timeout=5,
                )
                if error is None:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("verified", result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(error, result.stderr)
                    self.assertNotIn("verified", result.stdout)

    def test_base_reports_failing_command_without_running_later_steps(self):
        script = self.home / "check"
        script.write_text('set -euo pipefail\ntest -x "$0/missing"\necho unreachable\n')
        result = subprocess.run(
            [
                "bash",
                "-c",
                "systemctl() { echo active; }\n" + self.cli["BASE_CHECK"],
                self.home,
                script,
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("line 2: test -x", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_boot_services_must_be_ready_before_guest_check(self):
        script = self.home / "check"
        script.write_text("echo verified\n")
        for status in ("activating", "failed", "inactive"):
            with self.subTest(status=status):
                mock = """
systemctl() {
    if [[ "$*" == *dnsmasq* && ! -e "$0/ready" ]]; then
        echo "$INITIAL"
    else
        echo active
    fi
}
sleep() {
    if [[ "$INITIAL" == activating ]]; then
        touch "$0/ready"
    else
        SECONDS=100
    fi
}
"""
                ready = self.home / "ready"
                ready.unlink(missing_ok=True)
                result = subprocess.run(
                    ["bash", "-c", mock + self.cli["BASE_CHECK"], self.home, script],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    env=dict(os.environ, INITIAL=status),
                )
                if status == "activating":
                    self.assertTrue(ready.exists())
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("verified", result.stdout)
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("dnsmasq", result.stderr)
                    self.assertNotIn("verified", result.stdout)

    def test_changed_templates_require_new_provisioning(self):
        self.stall_check = True
        with self.assertRaises(ValueError):
            self.command("new", "acme")
        self.stall_check = False
        old = self.cli["bootstrap_archive"]
        with patch.dict(
            self.cli["main"].__globals__, bootstrap_archive=lambda: old() + bytes(512)
        ):
            self.command("new", "acme")
        self.assertEqual(self.actions.count("create"), 2)
        self.assertEqual(self.actions.count("clone"), 1)
        self.assertFalse(self.stamp.with_suffix(".pending").exists())

    def test_local_setup_without_provider(self):
        self.policy.unlink()
        self.command("doctor")
        self.assertIn("first interactive launch", self.out.getvalue())
        self.command("new", "acme")
        self.command("workspace", "new", "acme", "contracts")
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"fixture"))):
            self.command("import", "acme", "brief.txt", "--workspace", "contracts")
        root = self.home / "cells/acme"
        config = self.cli["cfg"](root)
        project = self.cli["workspace_for"](root, config, "contracts")
        self.assertEqual(project.inputs(), {"brief.txt": b"fixture"})
        self.assertEqual(self.cli["workspace_for"](root, config).inputs(), {})
        self.command("workspaces", "acme")
        self.assertIn("contracts", self.out.getvalue())
        self.assertFalse(self.policy.exists())
        self.assertIn("cell run acme", self.out.getvalue())
        self.assertNotIn("export.json", self.err.getvalue())
        self.assertEqual(config["model"], self.cli["MODEL"])
        with patch.dict(
            self.cli["main"].__globals__,
            session=lambda *_: self.fail("provider not ready"),
        ):
            for args in (["acme"], ["acme", "--incognito"], ["run", "acme", "hello"]):
                with self.assertRaisesRegex(ValueError, "terminal"):
                    self.command(*args)

    def test_one_approval_across_cells_before_key_or_boot(self):
        self.policy.unlink()
        self.command("new", "acme")
        self.command("new", "second")
        candidate = dict(model=self.cli["MODEL"], compose="a" * 64, gateway="b" * 64)
        probe = Mock(
            return_value=subprocess.CompletedProcess(
                [], 0, stdout=json.dumps(candidate).encode()
            )
        )
        approved = self.home / "keys/near-1214-policy.json"
        with (
            patch.dict(
                self.cli["main"].__globals__,
                interactive_setup=lambda: True,
                run=probe,
                session=Mock(side_effect=RuntimeError("boot")),
            ),
            patch("getpass.getpass", side_effect=["token-one", "token-two"]) as secret,
            patch("resource.setrlimit"),
        ):
            with (
                patch("sys.stdin", io.StringIO("\n")),
                self.assertRaisesRegex(ValueError, "declined"),
            ):
                self.command("acme", "--incognito")
            secret.assert_not_called()
            self.assertFalse(approved.exists())
            self.assertIn(candidate["compose"], self.err.getvalue())
            self.assertIn(candidate["gateway"], self.err.getvalue())
            with patch("sys.stdin", io.StringIO("trust\n")):
                for name in ("acme", "second"):
                    with self.assertRaisesRegex(RuntimeError, "boot"):
                        self.command(name, "--incognito")
            self.assertEqual(secret.call_count, 2)
        self.assertEqual(probe.call_count, 2)
        self.assertEqual(probe.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(approved.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.policy.exists())
        self.assertEqual(self.cli["policy"](self.cli["MODEL"])["compose"], ["a" * 64])
        self.policy.write_text("{}")
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.command("acme", "--incognito")

    def test_invalid_discovery_never_prompts_or_saves(self):
        self.policy.unlink()
        self.command("new", "acme")
        for invalid in [
            b"{}",
            b"not JSON",
            json.dumps(
                dict(model=self.cli["MODEL"], compose="a" * 64, gateway="bad")
            ).encode(),
        ]:
            with (
                patch.dict(
                    self.cli["main"].__globals__,
                    interactive_setup=lambda: True,
                    run=Mock(return_value=Mock(stdout=invalid)),
                ),
                patch("sys.stdin", io.StringIO("trust\n")) as user,
                patch("getpass.getpass") as secret,
                self.assertRaisesRegex(ValueError, "verify NEAR"),
            ):
                self.command("acme", "--incognito")
            self.assertEqual(user.tell(), 0)
            secret.assert_not_called()
            self.assertFalse((self.home / "keys/near-1214-policy.json").exists())

    def auth_listing(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.command("model", "auth", "ls")
        return output.getvalue()

    def test_auth_listing_empty_and_configured_host_without_near_cells(self):
        empty = self.auth_listing()
        self.assertIn("Set it with cell model auth near", empty)
        self.assertNotIn("Shared by", empty)
        self.cli["credential"]("_near", b'[{"value":{"key":"fixture-secret"}}]')
        listing = self.auth_listing()
        self.assertIn("Configured on this host", listing)
        self.assertIn("Local plaintext file (owner only)", listing)
        self.assertIn("Shared by NEAR cells without an override", listing)
        self.assertIn("No NEAR cells yet", listing)
        self.assertIn("cell new NAME.", listing)
        self.assertIn("API access was not tested", listing)
        self.assertNotIn("fixture-secret", listing)
        self.assertFalse(self.actions)

    def test_auth_listing_distinguishes_missing_and_blocked_sources(self):
        self.command("new", "acme")
        self.command("new", "folio")
        self.assertRegex(self.auth_listing(), r"acme +1214 +Not configured")
        shared = self.home / "keys/_near.provider.json"
        self.cli["save"](shared, json.dumps({"onepassword": "b" * 64}).encode())
        (self.home / "keys/acme.provider.json").symlink_to(self.home / "missing")
        listing = self.auth_listing()
        self.assertIn("1Password (fetched at launch)", listing)
        self.assertNotIn("b" * 64, listing)
        self.assertRegex(listing, r"acme +1214 +Blocked \(invalid override\)")
        self.assertRegex(listing, r"folio +1214 +Host default")
        shared.chmod(0o644)
        listing = self.auth_listing()
        self.assertIn("Invalid credential or permissions", listing)
        self.assertRegex(listing, r"folio +1214 +Blocked \(invalid default\)")
        self.assertNotIn("Configured on this host", listing)

    def test_host_near_default_and_cell_override(self):
        self.command("new", "acme")
        with (
            patch("resource.setrlimit"),
            patch.dict(self.cli["main"].__globals__, interactive_setup=lambda: True),
            patch.object(sys.stdin, "isatty", return_value=True),
            patch("getpass.getpass", side_effect=["host-fixture", "solo-fixture"]),
        ):
            self.command("model", "auth", "near")
            self.command("model", "auth", "near", "--cell", "acme")
        self.command("new", "folio")
        shared = self.home / "keys/_near.provider.json"
        self.assertEqual(shared.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.home / "keys/folio.provider.json").exists())
        self.assertEqual(self.cli["near_key_path"]("folio"), shared)
        self.assertEqual(self.cli["session_credential"](shared, None), "host-fixture")
        self.assertEqual(self.cli["near_key_path"]("acme").name, "acme.provider.json")
        for name, inherited in [("folio", True), ("acme", False)]:
            self.command("model", "trust", name, "--json")
            report = json.loads(self.out.getvalue().splitlines()[-1])
            self.assertEqual(report.get("credential_scope") == "default", inherited)
        output = self.auth_listing()
        self.assertRegex(output, r"CELL +MODEL +KEY SOURCE")
        self.assertRegex(output, r"folio +1214 +Host default")
        self.assertRegex(output, r"acme +1214 +Override \(local plaintext file\)")
        self.assertNotIn("fixture", output + self.out.getvalue() + self.err.getvalue())
        with patch.dict(self.cli["main"].__globals__, interactive_setup=lambda: True):
            self.command("open", "folio", "--check-credential")
            override = self.home / "keys/acme.provider.json"
            override.write_bytes(b"[]")
            with self.assertRaisesRegex(ValueError, "Invalid NEAR credential"):
                self.command("open", "acme", "--check-credential")
            override.unlink()
            override.symlink_to(self.home / "missing")
            with self.assertRaisesRegex(ValueError, "Invalid NEAR credential"):
                self.command("open", "acme", "--check-credential")
            shared.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "Invalid NEAR credential"):
                self.command("open", "folio", "--check-credential")

    def test_near_shared_binding_pins_and_rejects_missing_or_wrong_input(self):
        self.policy.unlink()
        self.command("new", "acme")
        token = b"fixture-default"
        digest = self.cli["SHA"](token).encode()
        with (
            patch("resource.setrlimit"),
            patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(digest + b"\n"))),
        ):
            self.command("model", "auth", "near", "--opencode")
        shared = self.home / "keys/_near.provider.json"
        self.assertNotIn(token, shared.read_bytes())
        for supplied in (b"wrong", token):
            with patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(supplied + b"\n"))
            ):
                args = ["open", "acme", "--check-credential", "--key-input=pipe"]
                if supplied == token:
                    self.command(*args)
                else:
                    with self.assertRaisesRegex(ValueError, "does not match"):
                        self.command(*args)
        self.assertFalse((self.home / "keys/near-1214-policy.json").exists())
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(token + b"\n"))):
            with self.assertRaisesRegex(ValueError, "approve NEAR"):
                self.command("open", "acme", "--key-input=pipe")
        self.policy.write_text(
            json.dumps(
                {self.cli["MODEL"]: dict(compose=["a" * 64], gateway=["b" * 64])}
            )
        )
        with self.assertRaisesRegex(ValueError, "Missing OpenCode"):
            self.command("open", "acme", "--check-credential")
        listing = self.auth_listing()
        self.assertIn("OpenCode (fetched at launch)", listing)
        self.assertNotIn(digest.decode(), listing + self.out.getvalue())

    def test_linux_first_approval_reads_terminal_and_leaves_key_pipe_alone(self):
        self.policy.unlink()
        with (
            tempfile.TemporaryFile() as terminal,
            patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(b"fixture-key\n"))
            ) as pipe,
            patch.dict(
                self.cli["main"].__globals__,
                terminal_input=terminal.fileno,
                inspect_near=lambda: dict(compose=["a" * 64], gateway=["b" * 64]),
            ),
        ):
            terminal.write(b"trust\n")
            terminal.seek(0)
            self.cli["ensure_near_approval"](
                self.cli["MODEL"], "acme", False, key_tty=True
            )
            self.assertEqual(pipe.buffer.read(), b"fixture-key\n")
            self.assertTrue((self.home / "keys/near-1214-policy.json").exists())

    def test_shared_opencode_preflight_and_rotation(self):
        self.command("new", "purple")
        op = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        binding = self.home / "operator/purple.json"
        token = b"synthetic-opencode"
        entered = []

        def service(args, *, input):
            self.assertNotIn(token.decode(), str(args))
            entered.append(args[1])
            with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(input))):
                self.command(*args[1:])
            return subprocess.CompletedProcess(args, 0)

        source = Mock(
            return_value=json.dumps([{"value": {"key": token.decode()}}]).encode()
        )
        actions = list(self.actions)
        with (
            patch.dict(
                op["configure_opencode"].__globals__,
                check_recording=lambda: None,
                export_near=source,
            ),
            patch("subprocess.run", service),
            patch("resource.setrlimit"),
        ):
            op["configure_opencode"](["service"], "purple", "/mock/opencode", binding)
            self.assertEqual(entered, ["credential", "open"])
            self.assertEqual(self.actions, actions)
            self.assertNotIn(token, binding.read_bytes())
            self.assertNotIn(
                token, (self.home / "keys/purple.provider.json").read_bytes()
            )
            self.assertNotIn(token.decode(), self.out.getvalue() + self.err.getvalue())
            self.assertEqual(op["from_opencode"](binding, "purple"), token)
            source.return_value = b'[{"value":{"key":"new-key"}}]'
            with self.assertRaisesRegex(SystemExit, "changed"):
                op["from_opencode"](binding, "purple")

    def test_missing_credential_before_boot(self):
        self.command("new", "acme")
        with patch.dict(
            self.cli["main"].__globals__,
            session=lambda *_: self.fail("missing credential"),
        ):
            with self.assertRaisesRegex(
                ValueError, "cell model auth near .*near --cell acme"
            ):
                self.command("acme", "--incognito")

    def test_first_run_link_shares_but_cannot_rotate_an_existing_key(self):
        self.command("new", "acme")
        self.command("new", "folio")
        raw = b'[{"value":{"key":"synthetic"}}]'
        with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))):
            self.command("credential", "acme")

        def link(digest):
            with patch.object(
                sys, "stdin", io.TextIOWrapper(io.BytesIO(digest.encode() + b"\n"))
            ):
                self.command("credential", "folio", "--opencode", "--if-missing")

        digest = self.cli["SHA"](b"synthetic")
        link(digest)
        with self.assertRaisesRegex(ValueError, "already configured"):
            link("a" * 64)
        self.assertEqual(
            json.loads((self.home / "keys/folio.provider.json").read_bytes()),
            {"opencode": digest},
        )
        self.assertEqual((self.home / "keys/acme.provider.json").read_bytes(), raw)

    def test_operator_check_and_import_only_when_missing(self):
        self.command("new", "acme")
        probe = ["open", "acme", "--check-credential"]
        raw = b'[{"value":{"key":"first-key"}}]'
        with patch.dict(
            self.cli["main"].__globals__,
            interactive_setup=lambda: True,
            session=Mock(side_effect=AssertionError("unexpected boot")),
        ):
            with self.assertRaises(SystemExit) as missing:
                self.command(*probe)
            self.assertEqual(missing.exception.code, 78)
            with patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw))):
                self.command("credential", "acme", "--if-missing")
            self.command(*probe)
            with patch.object(
                sys,
                "stdin",
                io.TextIOWrapper(io.BytesIO(raw.replace(b"first", b"new"))),
            ):
                with self.assertRaisesRegex(ValueError, "already configured"):
                    self.command("credential", "acme", "--if-missing")
            self.assertEqual((self.home / "keys/acme.provider.json").read_bytes(), raw)

    def test_private_input_is_never_consumed_as_approval(self):
        self.policy.unlink()
        self.command("new", "acme")
        with (
            patch.dict(
                self.cli["main"].__globals__,
                interactive_setup=lambda: True,
                inspect_near=Mock(side_effect=AssertionError("unexpected probe")),
            ),
            patch("sys.stdin", io.StringIO("trust\n")) as source,
        ):
            for args in (
                ["acme", "--incognito", "--bundle-stdin"],
                ["run", "acme", "--incognito", "--prompt-stdin"],
            ):
                with self.assertRaisesRegex(ValueError, "terminal"):
                    self.command(*args)
                self.assertEqual(source.tell(), 0)

    def test_discovery_errors_are_safe_and_actionable(self):
        self.policy.unlink()
        self.command("new", "acme")
        failure = subprocess.CalledProcessError(21, ["node"], stderr=b"remote text")
        with (
            patch.dict(
                self.cli["main"].__globals__,
                interactive_setup=lambda: True,
                run=Mock(side_effect=failure),
            ),
            self.assertRaisesRegex(ValueError, "no matching deployment") as result,
        ):
            self.command("acme", "--incognito")
        self.assertNotIn("remote text", str(result.exception))
        self.assertFalse((self.home / "keys/near-1214-policy.json").exists())

    def test_first_interactive_launch_saves_key_once(self):
        self.command("new", "acme")
        prompt = Mock(return_value="synthetic-token")
        with (
            patch("getpass.getpass", prompt),
            patch.dict(
                self.cli["main"].__globals__,
                interactive_setup=lambda: True,
                session=Mock(side_effect=RuntimeError("boot")),
            ),
            patch("resource.setrlimit"),
        ):
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "boot"):
                    self.command("acme", "--incognito")
        prompt.assert_called_once()
        key = self.home / "keys/acme.provider.json"
        self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        self.assertEqual(
            json.loads(key.read_bytes())[0]["value"]["key"], "synthetic-token"
        )
        self.assertNotIn("synthetic-token", self.err.getvalue() + self.out.getvalue())

    def test_key_prompt_rejects_echo_fallback(self):
        import getpass
        import warnings

        def unsafe(*args, **kwargs):
            warnings.warn("no secure input", getpass.GetPassWarning)
            return "unsafe"

        self.command("new", "acme")
        with (
            patch("getpass.getpass", unsafe),
            patch.dict(self.cli["main"].__globals__, interactive_setup=lambda: True),
            self.assertRaisesRegex(ValueError, "hidden input"),
        ):
            self.command("acme")
        self.assertFalse((self.home / "keys/acme.provider.json").exists())

    def test_invalid_or_unapproved_policy_before_build(self):
        with self.assertRaisesRegex(ValueError, "not approved"):
            self.command("new", "acme", "--model", "unknown")
        self.policy.write_text(
            json.dumps({self.cli["MODEL"]: dict(compose=[], gateway=[])})
        )
        with self.assertRaisesRegex(ValueError, "invalid measurement"):
            self.command("new", "acme")
        self.assertEqual(self.actions, [])

    def test_catalog_needs_no_credentials_or_policy(self):
        self.policy.unlink()
        self.command("new", "acme")

        def guest(*args, **kwargs):
            if args[3] == "prepare":
                self.assertEqual(json.loads(kwargs["input"])["mode"], "test")

        def gateway(root, c, p, **kwargs):
            self.assertIsNone(p)
            self.assertIsNone(kwargs["workspace"])
            self.assertTrue(kwargs["private"])
            ca = self.home / "fixture-ca"
            ca.write_text("fixture")
            return contextlib.nullcontext(("token", ca.read_text()))

        with patch.dict(
            self.cli["main"].__globals__,
            session=lambda *_: contextlib.nullcontext(),
            guest=guest,
            gateway=gateway,
        ):
            self.command("test-egress", "acme")

    def test_doctor_is_read_only_before_first_cell(self):
        self.command("doctor")
        self.assertIn("automatically", self.out.getvalue())
        self.assertFalse(self.stamp.exists())
        self.assertEqual(self.actions, [])

    def test_failed_build_leaves_name_and_keys_available_for_retry(self):
        self.fail_build = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.command("new", "acme")
        self.assertNotIn("Running", self.vms.values())
        self.assertFalse(self.stamp.exists())
        self.assertFalse((self.home / "cells/acme").exists())
        self.assertEqual(list((self.home / "keys").iterdir()), [])
        self.fail_build = False
        self.command("new", "acme")
        self.assertEqual(self.actions.count("clone"), 1)

    def test_never_reuse_unverified_or_running_base(self):
        self.vms[self.base] = "Stopped"
        for marker in (None, b"2\n"):
            if marker:
                self.stamp.write_bytes(marker)
            with self.assertRaisesRegex(ValueError, "cell image build --refresh"):
                self.command("new", "acme")
        self.stamp.write_bytes(b"3\n")
        self.vms[self.base] = "Running"
        with self.assertRaisesRegex(ValueError, "stop"):
            self.command("new", "acme")
        self.assertEqual(self.actions, [])

    def test_explicit_prebuild_and_refresh(self):
        self.command("base")
        self.command("base")
        self.command("base", "--refresh")
        self.command("new", "acme")
        self.assertEqual(self.actions.count("create"), 2)
        self.assertEqual(self.actions.count("clone"), 1)

    def test_concurrent_first_use_rechecks_base_after_wait(self):
        def contend(file, flags):
            if Path(file.name).name != "_base.lock":
                return
            if flags & fcntl.LOCK_NB:
                raise BlockingIOError
            self.vms[self.base] = "Stopped"
            self.stamp.write_bytes(b"3\n")

        with patch("fcntl.flock", side_effect=contend):
            self.command("new", "acme")
        self.assertIn("Waiting", self.err.getvalue())
        self.assertEqual(self.actions, ["clone"])

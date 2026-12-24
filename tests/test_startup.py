"""Startup regression tests. No live VM and no credential or private input."""

import contextlib
import io
import runpy
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Startup(unittest.TestCase):
    def setUp(self):
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.check = (ROOT / "templates/cell-check").read_text()
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "acme"
        self.config = dict(port=50001)
        self.version = self.cli["cell_release"].VERSION
        self.confirmed = f"CHECK modules\nRUNTIME {self.version} modules-locked\nCHECK ready\n".encode()
        self.guest = Mock(
            return_value=subprocess.CompletedProcess([], 0, stdout=self.confirmed)
        )
        self.lima = Mock()
        self.enterContext(
            patch.dict(
                self.cli["session"].__wrapped__.__globals__,
                start_vm=Mock(),
                guest=self.guest,
                lima=self.lima,
                state=Mock(side_effect=["Stopped", "Running"]),
            )
        )

    def test_cold_timing_separates_boot_and_guest_checks(self):
        with (
            contextlib.redirect_stderr(io.StringIO()) as log,
            self.cli["session"](self.root, self.config),
        ):
            self.assertIn("Boot and SSH", log.getvalue())
            self.assertIn("isolation checks", log.getvalue())

    def test_current_host_checks_apply_to_an_existing_clone(self):
        with self.cli["session"](self.root, self.config):
            pass
        args, kw = self.guest.call_args
        self.assertIn("50001", args)
        self.assertEqual(kw["input"], self.cli["guest_checks"]())
        self.assertTrue(kw["input"].endswith(b"stage ready\n"))
        self.assertIn(b"/usr/local/sbin/tool_worker.py", kw["input"])
        self.assertIn(b"/usr/local/sbin/tool_mcp.py", kw["input"])
        subprocess.run(["bash", "-n"], input=kw["input"], check=True)
        self.assertLessEqual(kw["timeout"], 60)
        self.assertEqual(kw["stderr"], subprocess.PIPE)
        self.assertEqual(self.lima.call_args.args[:2], ("stop", "cell-acme"))

    def test_lock_after_mount_firewall_and_runtime_checks(self):
        script = self.cli["guest_checks"]()
        self.assertTrue(
            script.endswith(
                b"stage modules\n/usr/local/sbin/workspace lock-modules\nstage ready\n"
            )
        )
        for stage in (b"stage shares", b"stage rules", b"stage runtime"):
            self.assertLess(script.index(stage), script.index(b"stage modules"))
        self.assertEqual(
            runpy.run_path(str(ROOT / "templates/runner.py"))["RUNTIME_VERSION"],
            self.version,
        )

    def test_unconfirmed_module_lock_or_runtime_stops_guest(self):
        for evidence in (
            b"CHECK ready\n",
            self.confirmed.replace(self.version.encode(), b"0.0.1"),
            self.confirmed.replace(b"modules-locked", b"unknown"),
        ):
            self.guest.return_value.stdout = evidence
            with (
                self.subTest(evidence=evidence),
                patch.object(self.cli["cell_inspect"], "checked_guest") as publish,
                patch.dict(
                    self.cli["session"].__wrapped__.__globals__,
                    state=Mock(side_effect=["Stopped", "Running"]),
                ),
                self.assertRaisesRegex(ValueError, "unconfirmed"),
            ):
                with self.cli["session"](self.root, self.config):
                    self.fail("must not stage any workspace")
            publish.assert_not_called()
            self.assertEqual(self.lima.call_args.args[:2], ("stop", "cell-acme"))

    def test_failed_check_names_stage_without_guest_text(self):
        self.guest.side_effect = subprocess.CalledProcessError(
            1,
            ["guest"],
            output=b"CHECK image\nCHECK dnsmasq\nprivate-token\n",
            stderr=b"secret",
        )
        with self.assertRaisesRegex(ValueError, "dnsmasq") as error:
            with self.cli["session"](self.root, self.config):
                self.fail("must stop before gateway startup")
        for forbidden in ("private-token", "secret"):
            self.assertNotIn(forbidden, str(error.exception))
        self.lima.assert_called_once()

    def test_no_marker_cannot_start_agent(self):
        self.guest.return_value.stdout = b"CHECK image\n"
        with self.assertRaisesRegex(ValueError, "incomplete"):
            with self.cli["session"](self.root, self.config):
                self.fail("incomplete preflight")

    def test_hostname_fix_is_local_and_idempotent(self):
        hosts = self.home / "hosts"
        hosts.write_text("127.0.0.1 localhost\n127.0.1.1 lima-build-1234\n")
        fragment = self.check.split("stage hostname\n")[1].split("\nstage ")[0]
        cmd = (
            "set -euo pipefail\nhostname() { echo lima-cell-acme; }\n"
            + fragment.replace("/etc/hosts", str(hosts))
        )
        for _ in range(2):
            subprocess.run(["bash", "-c", cmd], check=True)
        self.assertEqual(hosts.read_text().count("127.0.1.1 lima-cell-acme\n"), 1)
        self.assertIn("127.0.0.1 localhost", hosts.read_text())

    def test_services_settle_before_firewall_changes(self):
        fragment = self.check.split("deadline=", 1)[1].split("stage firewall", 1)[0]
        for scenario in ("delayed", "failed", "timeout"):
            script = (
                """
                stage() { echo "$1"; }
                scenario=$1
                count=0
                systemctl() {
                  case "$1:$3" in
                    is-active:nftables) return 0 ;;
                    is-active:dnsmasq) [[ $count -gt 0 && $scenario == delayed ]] ;;
                    is-failed:dnsmasq) [[ $scenario == failed ]] ;;
                  esac
                }
                sleep() { count=1; SECONDS=30; }
                set -euo pipefail
            """
                + "deadline="
                + fragment
            )
            result = subprocess.run(
                ["bash", "-s", "--", scenario],
                input=script,
                capture_output=True,
                text=True,
                timeout=2,
            )
            self.assertEqual(result.stdout.splitlines(), ["nftables", "dnsmasq"])
            self.assertEqual(
                result.returncode == 0, scenario == "delayed", result.stderr
            )

    def test_rule_check_requires_exact_relay_and_default_drop(self):
        fragment = self.check.split("stage rules\n")[1]
        valid = """table inet cell {
 chain out {
   type filter hook output priority 0; policy drop;
   oifname "lo" accept
   ct state 0x2,0x4 ct direction 1 accept
   meta skuid 996 ip daddr 192.168.5.2 tcp dport 50001 accept
 }
}"""
        for rules, success in [
            (valid, True),
            (
                valid.replace(
                    "0x2,0x4 ct direction 1", "established,related ct direction reply"
                ),
                True,
            ),
            (valid.replace("policy drop", "policy accept"), False),
            (valid.replace("50001", "50002"), False),
            (valid.replace("skuid 996", "skuid 997"), False),
            (valid.replace("192.168.5.2", "192.168.5.3"), False),
            (valid.replace("ct direction 1 ", ""), False),
            (valid + "\n  tcp dport 80 accept", False),
        ]:
            script = (
                "set -eu\nrelay_uid=996\nstage() { echo \"$1\"; }\nnft() { cat <<'SAMPLE'\n"
                + rules
                + "\nSAMPLE\n}\n"
                + fragment
            )
            result = subprocess.run(
                ["bash", "-s", "--", "50001"],
                input=script,
                text=True,
                capture_output=True,
            )
            self.assertEqual(result.returncode == 0, success, result.stderr)
            self.assertEqual("ready" in result.stdout, success)

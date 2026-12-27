"""No subprocess, installed environment, VM or model is needed for these checks."""

import argparse
import contextlib
import io
import json
import os
import tempfile
from pathlib import Path
import runpy
import subprocess
import sys
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
STOPPED = b'{"cell":"acme","vm":"Stopped","gateway":null}'
ACTIVE = b'{"cell":"acme","vm":"Disposable Running","phase":"In session","gateway":{"private":"do not log"}}'
INSPECT = ("cell", "inspect", "acme", "--json")


class QualificationTests(unittest.TestCase):
    def setUp(self):
        code = runpy.run_path(str(ROOT / "scripts/qualify-release"))
        self.q = code["Qualification"]()
        self.ns = self.q.execute.__globals__
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.args = argparse.Namespace(
            vm=False, inference=False, development=False, samples=3
        )
        self.stamp = {"version": "4.32.0-rc.1", "runtime_sha256": "a" * 64}

    def simulate_offline(self):
        self.q.source = self.stamp
        self.q.checks["source"] = {"status": "passed"}

    def test_default_never_touches_install_or_pilots(self):
        with (
            patch.object(self.q, "offline", self.simulate_offline),
            patch.dict(self.ns, run=Mock(side_effect=AssertionError("live command"))),
        ):
            report = self.q.execute(self.args)
        self.assertFalse(report["qualified"])
        for key in ("installed", "vm", "inference"):
            self.assertEqual(report["checks"][key]["status"], "skipped")

    def test_template_and_standby_failures_are_specific_and_redacted(self):
        failed = subprocess.CompletedProcess(
            [], 1, b"private Stopped template identity or storage changed"
        )
        passed = subprocess.CompletedProcess([], 0, b"stopped.")
        with patch("subprocess.run", return_value=failed):
            self.assertFalse(
                self.q.check(
                    "folio.prepare",
                    lambda: self.ns["run"]("cell", "image", "prepare", "private"),
                )
            )
        self.assertEqual(
            self.q.checks["folio.prepare"]["reason"], "template_storage_changed"
        )
        for i, reason in enumerate(
            (
                "normal_warm_failed",
                "normal_stop_failed",
                "forced_warm_failed",
                "forced_stop_failed",
            )
        ):
            with patch("subprocess.run", side_effect=[passed] * i + [failed]):
                self.assertFalse(
                    self.q.check(
                        "base.stop", lambda: self.ns["standby_stop"]("private")
                    )
                )
                self.assertEqual(self.q.checks["base.stop"]["reason"], reason)
        self.assertNotIn("private", json.dumps(self.q.checks))

    def test_mismatched_runtime_blocks_live_commands_even_with_opt_in(self):
        self.args.vm = self.args.inference = True
        with (
            patch.object(self.q, "offline", self.simulate_offline),
            patch.dict(
                self.ns,
                identity=lambda *cmd: (
                    dict(self.stamp, runtime_sha256="b" * 64)
                    if cmd == ("cell",)
                    else self.stamp
                ),
                run=Mock(side_effect=AssertionError("live command")),
            ),
        ):
            report = self.q.execute(self.args)
        self.assertFalse(report["qualified"])
        self.assertEqual(report["checks"]["installed"]["status"], "failed")
        self.assertEqual(
            report["checks"]["installed"]["reason"], "installed_runtime_mismatch"
        )
        for key in ("vm", "inference"):
            self.assertEqual(report["checks"][key]["status"], "unverified")

    def test_runtime_drift_distinguishes_checkout_and_install_before_billing(self):
        self.args.vm = self.args.inference = True
        changed = dict(self.stamp, runtime_sha256="b" * 64)
        for installed, checkout, reason in (
            (self.stamp, changed, "checkout_changed"),
            (changed, self.stamp, "installed_runtime_changed"),
        ):
            self.q = self.ns["Qualification"]()
            with (
                self.subTest(reason=reason),
                patch.object(self.q, "offline", self.simulate_offline),
                patch.object(self.q, "exercise_pilots"),
                patch.dict(
                    self.ns,
                    acme_ready=Mock(),
                    identity=Mock(
                        side_effect=[self.stamp, self.stamp, installed, checkout]
                    ),
                    run=Mock(side_effect=AssertionError("live command")),
                ),
            ):
                report = self.q.execute(self.args)
                self.assertEqual(report["checks"]["recheck_install"]["reason"], reason)
                self.assertEqual(report["checks"]["inference"]["status"], "unverified")

    def test_cold_limits_are_still_enforced(self):
        for family, limit in (("base", 12), ("folio", 20), ("purple", 20)):
            for seconds, passed in ((limit, True), (limit + 0.001, False)):
                metrics = {
                    "cold": self.ns["metric"](
                        [10, 11, seconds], self.ns["LIMITS"][family]
                    )
                }
                self.assertEqual(
                    self.q.check(
                        family + ".performance", lambda: dict(metrics=metrics)
                    ),
                    passed,
                )

    def test_busy_acme_blocks_pilots_and_billing_without_printing_status(self):
        self.args.vm = self.args.inference = True
        inspect = Mock(return_value=ACTIVE)
        with (
            patch.object(self.q, "offline", self.simulate_offline),
            patch.object(self.q, "pilots") as pilots,
            patch.dict(self.ns, identity=lambda *cmd: self.stamp, run=inspect),
        ):
            report = self.q.execute(self.args)
        pilots.assert_not_called()
        self.assertEqual([c.args for c in inspect.call_args_list], [INSPECT])
        self.assertFalse(report["qualified"])
        checks = report["checks"]
        self.assertEqual(checks["inference_preflight"]["reason"], "acme_busy")
        self.assertEqual(checks["inference"]["status"], "unverified")
        self.assertNotIn("do not log", json.dumps(report) + sys.stderr.getvalue())

    def test_late_busy_acme_rechecks_status_only_on_interactive_return(self):
        self.args.vm = self.args.inference = True
        for tty, reply, allowed in (
            (False, "\n", False),
            (True, "q\n", False),
            (True, "\n", True),
        ):
            with self.subTest(tty=tty, reply=reply):
                self.q = self.ns["Qualification"]()
                run = Mock(
                    side_effect=[
                        STOPPED,
                        ACTIVE,
                        STOPPED,
                        b"PASS two verified NEAR turns",
                    ]
                )
                with (
                    patch.object(self.q, "offline", self.simulate_offline),
                    patch.object(self.q, "exercise_pilots"),
                    patch.dict(self.ns, identity=lambda *cmd: self.stamp, run=run),
                    patch.object(sys, "stdin", io.StringIO(reply)),
                    patch.object(sys.stdin, "isatty", return_value=tty),
                    patch.object(sys.stderr, "isatty", return_value=tty),
                ):
                    report = self.q.execute(self.args)
                self.assertFalse(report["qualified"])  # Development checks omitted
                self.assertEqual(
                    report["checks"]["inference"]["status"] == "passed", allowed
                )
                self.assertEqual(report["checks"]["vm"]["status"], "passed")
                self.assertEqual(
                    [c.args for c in run.call_args_list],
                    [INSPECT, INSPECT]
                    + ([INSPECT, self.ns["PROBE"]] if allowed else []),
                )
                if not allowed:
                    self.assertEqual(
                        report["checks"]["inference"]["reason"], "acme_busy"
                    )

    def test_inference_failure_is_redacted_and_never_retried(self):
        for output, reason in (
            (
                b"cell: acme is busy. Retry when the current session or operation finishes.",
                "acme_busy",
            ),
            (
                b"Cannot confirm that sudo I/O recording is off.",
                "recording_policy_unconfirmed",
            ),
            (b"cell: missing credential", "inference_setup_failed"),
            (
                b"Sending two billable synthetic requests.\nStarting the isolated VM",
                "inference_run_failed",
            ),
        ):
            failed = subprocess.CompletedProcess(
                [], 1, stdout=output + b"\nprivate material"
            )
            with (
                self.subTest(reason=reason),
                patch.dict(self.ns, acme_ready=Mock()),
                patch.object(self.q, "installed"),
                patch.object(subprocess, "run", return_value=failed) as command,
            ):
                self.assertFalse(self.q.check("inference", self.q.inference))
                command.assert_called_once()
                self.assertEqual(self.q.checks["inference"]["reason"], reason)
                self.assertNotIn(
                    "private material",
                    json.dumps(self.q.checks) + sys.stderr.getvalue(),
                )

    def test_plaintext_qualification_checks_exact_tree(self):
        def fake(*cmd, **kwargs):
            if cmd[3] == "report.md":
                self.assertEqual(cmd[:4], ("cell", "export", "pilot", "report.md"))
                self.assertEqual(cmd[5:], ("--yes",))
                path = Path(cmd[4])
                path.write_bytes(
                    b"stale" if fault == "stale" else b"synthetic report\n"
                )
                path.chmod(0o644 if fault == "permissions" else 0o600)
                return
            self.assertEqual(
                cmd[:-1],
                (
                    "cell",
                    "export",
                    "pilot",
                    "--session",
                    "a" * 32,
                    "--yes",
                ),
            )
            dest = Path(cmd[-1])
            dest.mkdir(mode=0o700)
            f = dest / "report.md"
            f.write_bytes(b"synthetic report\n")
            f.chmod(0o600)
            if fault == "extra":
                (dest / "unexpected").touch()

        for fault in (None, "stale", "permissions", "extra"):
            with self.subTest(fault=fault), patch.dict(self.ns, run=fake):
                self.assertEqual(
                    self.q.check(
                        "base.export", lambda: self.ns["plaintext"]("pilot", "a" * 32)
                    ),
                    fault is None,
                )

    def test_export_checks_exact_completed_session_without_interactive_listing(self):
        name = "pilot-a-12345678"
        session = "a" * 32
        saved = f"Encrypted outbox saved for session {session}. 1 file. List with cell export {name} --list.\n".encode()
        meta = dict(
            schema_version=2,
            session=session,
            cell=name,
            scope="deliverables",
            file_count=1,
            total_bytes=17,
            symlinks=0,
            audit_lines=0,
            audit_bytes=0,
            trace_lines=0,
            trace_bytes=0,
        )

        def check(*rows, notice=saved):
            export = b"/private/package\n" + b"".join(
                json.dumps(row).encode() + b"\n" for row in rows
            )
            replies = [
                subprocess.CompletedProcess([], 0, stdout=data)
                for data in (notice, export)
            ]
            plain = Mock()
            with (
                patch.dict(self.ns, plaintext=plain),
                patch.object(subprocess, "run", side_effect=replies) as call,
            ):
                ok = self.q.check(
                    "base.export", lambda: self.ns["deliverable"](name, "acme")
                )
                commands = [c.args[0] for c in call.call_args_list]
                self.assertEqual(
                    commands[0][:6], ("cell", "run", name, "-t", "acme", "--exec")
                )
                if notice:
                    self.assertEqual(
                        commands[1:],
                        [
                            (
                                "cell",
                                "data",
                                "export",
                                name,
                                "--deliverables-only",
                            )
                        ],
                    )
                else:
                    self.assertEqual(len(commands), 1)
                if ok:
                    plain.assert_called_once_with(name, session)
                else:
                    plain.assert_not_called()
                self.assertNotIn(session, json.dumps(self.q.checks))
                self.assertNotIn("/private/", json.dumps(self.q.checks))
                return ok

        self.assertTrue(check(meta))
        self.assertFalse(check(meta, notice=b""))
        self.assertFalse(check())
        self.assertFalse(check(meta, meta))
        for key, value in (
            ("session", "b" * 32),
            ("cell", "other"),
            ("scope", "evidence"),
            ("file_count", True),
            ("total_bytes", 18),
            ("audit_bytes", 1),
            ("trace_lines", 1),
            ("symlinks", 1),
        ):
            with self.subTest(key=key):
                self.assertFalse(check(dict(meta, **{key: value})))

    def test_failed_vm_disables_billing(self):
        self.args.vm = self.args.inference = True
        with (
            patch.object(self.q, "offline", self.simulate_offline),
            patch.dict(
                self.ns,
                identity=lambda *cmd: self.stamp,
                acme_ready=Mock(),
                run=Mock(side_effect=TimeoutError("private command text")),
            ) as scope,
        ):
            report = self.q.execute(self.args)
            self.assertEqual(scope["run"].call_count, 3)
        self.assertNotIn("private command", json.dumps(report))
        self.assertEqual(report["checks"]["inference"]["status"], "unverified")
        self.assertFalse(report["qualified"])

    def test_development_requires_complete_status_only_report(self):
        pilot = runpy.run_path(str(ROOT / "scripts/check-development"))
        for linux in (False, True):
            for complete in (False, True):

                def simulate(*cmd, **options):
                    def command(argv, **kwargs):
                        result = b""
                        if argv[1:3] == ["run", "--help"]:
                            result = b"DIR:cow"
                        elif "--plan" in argv:
                            result = b'{"services":[{"name":"postgres"},{"name":"redis"}],"reads":{}}'
                        elif argv[1] == "new":
                            result = b"a" * 32
                        elif argv[1] == "export":
                            Path(argv[4]).write_bytes(b"+edited\n")
                        elif argv[1] == "inspect":
                            result = json.dumps(
                                dict(cell=argv[2], vm="Stopped")
                            ).encode()
                        return subprocess.CompletedProcess(argv, 0, result)

                    with (
                        patch.object(sys, "argv", list(cmd[2:])),
                        patch.object(Path, "home", return_value=Path(cmd[-1]).parent),
                        patch.dict(
                            pilot["main"].__globals__,
                            check_preview=lambda name, checks: checks.append(
                                "fixture_and_preview"
                            ),
                            interrupt_services=lambda name, checks, persisted=None: checks.append(
                                "volume_committed" if persisted else "service_interrupt_ready"
                            ),
                        ),
                        patch("subprocess.run", side_effect=command),
                        contextlib.redirect_stdout(io.StringIO()),
                    ):
                        pilot["main"]()
                    if not complete:
                        path = Path(cmd[-1])
                        report = json.loads(path.read_text())
                        report["checks"].remove("service_interrupt")
                        path.write_text(json.dumps(report))

                with patch.dict(self.ns, run=simulate):
                    if complete:
                        verified = self.q.development(linux=linux)["verified"]
                        self.assertEqual("cargo_offline_2" in verified, not linux)
                        self.assertEqual(verified[-1], "delete")
                    else:
                        with self.assertRaisesRegex(
                            self.ns["CheckFailed"], "incomplete_development_pilot"
                        ):
                            self.q.development(linux=linux)

    def test_service_failure_names_first_unfinished_check_before_cleanup(self):
        prior = [
            "create",
            "replay",
            "https_fixture",
            "fixture_and_preview",
            "network_lifecycle",
            "npm_prepared",
            "npm_offline_1",
            "npm_offline_2",
            "project_resume_and_patch",
        ]
        for stage in (
            "service_image_preparation",
            "volume_create",
            "services_redis_first",
            "services_postgres_first",
            "service_interrupt_ready",
            "service_interrupt",
            "services_and_separation",
            "volume_committed",
            "volume_interrupt",
            "volume_resume",
        ):

            def failed(*cmd, **kwargs):
                Path(cmd[-1]).write_text(json.dumps({"checks": prior + ["delete"]}))
                raise self.ns["CheckFailed"]("development_pilot_failed")

            with (
                self.subTest(stage=stage),
                patch.dict(self.ns, run=failed),
                self.assertRaisesRegex(
                    self.ns["CheckFailed"], f"^development_{stage}_failed$"
                ),
            ):
                self.q.development(linux=True)
            prior.append(stage)

    def test_development_failure_blocks_billing(self):
        self.args.vm = self.args.inference = self.args.development = True
        with (
            patch.object(self.q, "offline", self.simulate_offline),
            patch.object(self.q, "pilots"),
            patch.dict(
                self.ns,
                identity=lambda *args: self.stamp,
                acme_ready=Mock(),
                run=Mock(side_effect=TimeoutError("secret")),
            ),
            patch.object(self.q, "inference") as bill,
        ):
            report = self.q.execute(self.args)
        bill.assert_not_called()
        self.assertEqual(report["checks"]["development"]["reason"], "timeout")
        self.assertNotIn("secret", json.dumps(report))
        self.assertFalse(report["qualified"])

    def test_linux_vm_failure_has_a_redacted_stage(self):
        proc = subprocess.CompletedProcess(
            [],
            1,
            b"Starting the isolated VM\nChecking private storage after normal exit\nprivate data",
        )
        with patch("subprocess.run", return_value=proc):
            self.assertFalse(
                self.q.check(
                    "linux.development", lambda: self.ns["run"]("cell", "test", "vm")
                )
            )
        self.assertEqual(
            self.q.checks["linux.development"]["reason"], "linux_vm_privacy_failed"
        )
        self.assertNotIn("private data", json.dumps(self.q.checks))

    def test_linux_vm_failure_distinguishes_boot_relay_and_host_traffic(self):
        start = b"Testing x86_64 QEMU/KVM with private-name\nStarting the isolated VM\n"
        ready = start + b"Boot and SSH 12.3s, isolation checks and tools 0.5s.\n"
        host = ready + b"Host listener observed unexpected traffic. "
        second = ready + b"Checking private storage after normal exit\n"
        for text, expected in (
            (start, "network_startup"),
            (
                start + b"Guest startup failed during nftables startup.",
                "network_guest_checks",
            ),
            (
                ready + b"host and relay did not confirm the expected network boundary",
                "network_relay",
            ),
            (
                host + b"The synthetic relay challenge reached the host.",
                "network_host_challenge",
            ),
            (
                host + b"First host connection closed without data.",
                "network_host_empty_connection",
            ),
            (
                host + b"First host connection contained different data.",
                "network_host_other_data",
            ),
            (
                host + b"First host connection contained a partial challenge.",
                "network_host_partial_challenge",
            ),
            (
                host + b"Host connection could not be classified.",
                "network_host_traffic",
            ),
            (second + b"Starting the isolated VM", "privacy_startup"),
            (second + b"synthetic session marker persisted", "privacy_marker"),
            (
                second
                + b"Checking private storage after forced interruption\nStarting the isolated VM",
                "interrupt_startup",
            ),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(
                    self.ns["linux_vm_failure"](text + b"\nprivate data"),
                    f"linux_vm_{expected}_failed",
                )

    def test_linux_scope_and_no_inference(self):
        self.args.linux_development = True
        commands = Mock()
        with (
            patch.object(sys, "platform", "linux"),
            patch("platform.machine", return_value="x86_64"),
            patch.dict(self.ns, identity=lambda *args: self.stamp, run=commands),
            patch.object(
                self.q, "development", return_value={"verified": ["delete"]}
            ) as dev,
        ):
            report = self.q.execute(self.args)
        dev.assert_called_once_with(linux=True)
        self.assertFalse(report["qualified"])
        self.assertEqual(report["scope"], "linux-development")
        self.assertEqual(report["checks"]["linux.development"]["status"], "passed")
        self.assertNotIn("inference", str(commands.call_args_list))

    def test_full_matrix_with_synthetic_commands(self):
        self.args.vm = self.args.inference = self.args.development = True
        self.enterContext(
            patch.object(self.q, "development", return_value={"verified": ["delete"]})
        )
        parse = runpy.run_path(str(ROOT / "bin/cell"))["parse"]

        def command(*args, **kwargs):
            if args[0] == "cell":
                request = parse(list(args[1:]))
                if args == INSPECT:
                    return STOPPED
                if args[1] == "new":
                    self.assertTrue(request.print_generation)
                    return b"setup\n" + request.name[6].encode() * 32 + b"\n"
                if args[1:3] == ("test", "inference"):
                    self.assertTrue(request.test_inference)
            return b""

        with (
            patch.dict(os.environ, CELL_DEDICATED="", CELL_OPERATOR=""),
            patch.object(self.q, "offline", self.simulate_offline),
            patch.dict(
                self.ns,
                run=Mock(side_effect=command),
                identity=lambda *cmd: self.stamp,
                mounted=Mock(),
                cleanup=Mock(),
                deliverable=Mock(),
                benchmark=Mock(return_value={"cold": self.ns["metric"]([1, 2, 3], 9)}),
            ) as scope,
        ):
            report = self.q.execute(self.args)
            self.assertEqual(scope["benchmark"].call_count, 3)
            scope["mounted"].assert_called_once()
            exports = [c.args for c in scope["deliverable"].call_args_list]
            calls = [c.args for c in scope["run"].call_args_list]
        self.assertTrue(report["qualified"])
        self.assertEqual(
            [cmd for cmd in calls if "inference" in cmd],
            [("cell", "test", "inference", "acme", "--model", "1214")],
        )
        names = [cmd[2] for cmd in calls if cmd[1] == "new"]
        self.assertEqual(
            exports, list(zip(names, ("acme", "folio", "purple"), strict=True))
        )
        for family in ("base", "folio", "purple"):
            self.assertEqual(report["checks"][family + ".export"]["status"], "passed")
        self.assertEqual(
            [cmd for cmd in calls if cmd[1] == "delete"],
            [
                ("cell", "delete", name, "--confirm", name[6] * 32)
                for name in reversed(names)
            ],
        )
        self.assertNotIn("pilot-", json.dumps(report))
        self.assertNotIn("c" * 32, json.dumps(report))

    def test_interrupted_qualification_erases_only_confirmed_generation(self):
        def fake(*cmd, **kwargs):
            if cmd[1] == "new":
                if cmd[2].startswith("pilot-a-"):
                    return b"invalid generation"
                return b"c" * 32 + b"\n"
            if cmd[1] != "delete":
                raise KeyboardInterrupt()

        command = Mock(side_effect=fake)
        with patch.dict(self.ns, run=command), self.assertRaises(KeyboardInterrupt):
            self.q.pilots(3)
        names = [c.args[2] for c in command.call_args_list if c.args[1] == "new"]
        self.assertEqual(
            [c.args for c in command.call_args_list if c.args[1] == "delete"],
            [("cell", "delete", names[1], "--confirm", "c" * 32)],
        )

    def test_replaced_pilot_blocks_qualification_without_fallback(self):
        self.args.vm = self.args.inference = True

        def staged(_, created):
            for family, name in (
                ("base", "pilot-a-12345678"),
                ("folio", "pilot-b-12345678"),
            ):
                created.append((family, name, "1" * 32))

        delete = Mock(side_effect=[self.ns["CheckFailed"]("command_failed"), b"ok"])
        with (
            patch.object(self.q, "offline", self.simulate_offline),
            patch.object(self.q, "exercise_pilots", staged),
            patch.dict(
                self.ns, acme_ready=Mock(), run=delete, identity=lambda *cmd: self.stamp
            ),
        ):
            report = self.q.execute(self.args)
        self.assertFalse(report["qualified"])
        self.assertEqual(report["checks"]["folio.erase"]["status"], "failed")
        self.assertEqual(report["checks"]["base.erase"]["status"], "passed")
        self.assertEqual(report["checks"]["inference"]["status"], "unverified")
        self.assertEqual(delete.call_count, 2)
        self.assertTrue(
            all(c.args[3:] == ("--confirm", "1" * 32) for c in delete.call_args_list)
        )

    def test_shell_pilots_clean_up_on_exit_and_partial_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            stub = folder / "cell"
            stub.write_text("""#!/bin/bash
case "$1 $2" in
  'new --help') echo --print-generation ;;
  'run --help') echo --exec ;;
  'new pilot-a-'*) printf '%032d\n' 1 ;;
  'new pilot-b-'*) printf '%032d\n' 2; exit "$CREATE_STATUS" ;;
  'delete '*) echo "$2 $3 $4" >> "$RESULT" ;;
esac
""")
            stub.chmod(0o700)
            (folder / "python3").symlink_to("/usr/bin/true")
            result = folder / "result"
            for code, extra, expected in [
                (0, [], [2, 1]),
                (1, [], [1]),
                (0, ["--keep-pilots"], []),
            ]:
                result.write_text("")
                proc = subprocess.run(
                    ["bash", ROOT / "scripts/check-pilots.sh", *extra],
                    env=dict(
                        os.environ,
                        PATH=tmp + ":/usr/bin:/bin",
                        RESULT=str(result),
                        CREATE_STATUS=str(code),
                    ),
                    capture_output=True,
                    timeout=10,
                )
                self.assertEqual(proc.returncode, code, proc.stderr)
                self.assertEqual(
                    [line.split()[1:] for line in result.read_text().splitlines()],
                    [["--confirm", f"{n:032d}"] for n in expected],
                )

    def test_p95_gate_and_timeouts(self):
        metric = self.ns["metric"]([1, 1, 2.001], 2)
        self.assertEqual(metric["p50_ms"], 1000)
        self.assertEqual(metric["p95_ms"], 2001)
        self.assertFalse(self.q.check("warm", lambda: {"metrics": {"warm": metric}}))
        self.assertFalse(self.q.passed())
        with patch.object(
            subprocess, "run", side_effect=subprocess.TimeoutExpired("secret", 1)
        ):
            self.assertFalse(
                self.q.check("deadline", lambda: self.ns["run"]("example"))
            )
        self.assertNotIn("secret", json.dumps(self.q.checks))

    def test_performance_checks_real_boot_path_and_version(self):
        version = self.stamp["version"]
        standby = dict(
            cell="fixture",
            vm="Disposable Running",
            guest_version=version,
            cell_version=version,
            guest_modules_locked=True,
            gateway=None,
            standby={"phase": "ready"},
            workbench_family="folio",
        )
        measure = Mock(return_value=(1, 0.25))
        with (
            patch.object(runpy, "run_path", return_value={"measure": measure}),
            patch.dict(self.ns, run=lambda *args, **kw: json.dumps(standby)),
        ):
            metrics = self.ns["benchmark"]("fixture", "folio", 3, version)
            self.assertEqual(metrics["cleanup"]["samples"], 6)
            self.assertEqual(
                [
                    (c.kwargs["prepared"], c.kwargs["warm"])
                    for c in measure.call_args_list
                ],
                [(True, False), (False, True)] * 3,
            )
            with self.assertRaisesRegex(self.ns["CheckFailed"], "cleanup_unconfirmed"):
                self.ns["cleanup"]("fixture")
            standby["guest_version"] = "4.31.2"
            with self.assertRaisesRegex(self.ns["CheckFailed"], "unexpected_standby"):
                self.ns["benchmark"]("fixture", "folio", 3, version)

    def test_cold_phase_timings_exclude_child_output(self):
        parse = runpy.run_path(str(ROOT / "tests/worker_pilot.py"))["startup_timing"]
        log = (
            b"private folder\nWorkbench setup after SSH took 3.4s.\n"
            b"Boot and SSH 7.5s, isolation checks and tools 3.6s.\n"
        )
        self.assertEqual(
            parse(log),
            dict(
                boot_ssh_ms=7500,
                checks_tools_ms=3600,
                workbench_ms=3400,
                verification="after_ssh",
            ),
        )
        self.assertEqual(
            parse(b"Workbench tree verified during this boot.\n" + log)["verification"],
            "boot",
        )
        self.assertEqual(parse(b"arbitrary stderr"), {})

    def test_denied_smoke_is_unverified_and_sanitized(self):
        response = subprocess.CompletedProcess(
            [], 1, stdout=b"Operation not permitted: private path"
        )
        with patch.object(subprocess, "run", return_value=response):
            self.q.check("smoke", lambda: self.ns["run"]("fixture"))
        self.assertEqual(self.q.checks["smoke"]["status"], "unverified")
        self.assertNotIn("private path", json.dumps(self.q.checks))

    def test_inference_requires_explicit_vm_opt_in(self):
        with self.assertRaises(SystemExit) as exc:
            self.ns["main"](["--inference"])
        self.assertEqual(exc.exception.code, 2)

    def test_smoke_list_matches_verbose_offline_script(self):
        script = (ROOT / "scripts/check-release.sh").read_text()
        for field in ("SHELL", "SMOKES"):
            self.assertIn(" ".join(self.ns[field]), script)

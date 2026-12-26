"""Offline coverage for operator workflows, with synthetic data and services."""

import contextlib
import io
import importlib
import importlib.util
import shutil
import json
import os
from pathlib import Path
import pty
import runpy
import select
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
dashboard = importlib.import_module("cell_dashboard")
output = cli["cell_output"]

linux = runpy.run_path(str(ROOT / "scripts/validate-linux"))
SID = "1" * 32
DATA = b"%PDF-1.4 synthetic file"
PIXELS = bytes([27, 93, 52]) * output.SIDE**2


def row(name="book.pdf", data=DATA, mode=0o600):
    return (
        name,
        "file",
        mode,
        len(data),
        0,
        "application/pdf",
        output.SHA(data),
        None,
        data,
    )


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def test_selection_excludes_drafts_links_wrong_format_and_executables(self):
        w = Mock()
        w.outbox_states.return_value = {"2" * 32: "draft", SID: "complete"}
        w.outbox.return_value = [
            row(),
            row("x.jpg"),
            row("evil.pdf", mode=0o755),
            row("sub/a.pdf"),
            row("x.pdf")[:-2] + ("target", DATA),
            row("wrong.pdf")[:-3] + ("0" * 64, None, DATA),
        ]
        self.assertEqual(
            output.select(w, None, []), (SID, {"book.pdf": DATA}, ["draft"])
        )
        for sid in ["2" * 32, "3" * 32, "4" * 32]:
            with self.assertRaises(ValueError):
                output.select(w, sid, [])
        for name in [
            ".git",
            "../a.pdf",
            "x.pdf\n",
            "x;ls.pdf",
            "a.svg",
            "$(touch).pdf",
        ]:
            with self.assertRaises(ValueError):
                output.kind(name)

    def test_review_text_and_draft_consent(self):
        w = Mock()
        w.outbox_states.return_value = {SID: "draft"}
        data = b"first\rsecond\tline"
        w.outbox.return_value = [
            row("report.md", data),
            row(),
            row("agents.md", data),
            row("bad.log", b"\x1b]title"),
            row("empty.txt", b""),
            row("bad.txt", b"#! /bin/sh"),
            row("wrong.txt", b"\xff"),
            row("exec.log", data, 0o755),
            row("sub/report.md", data),
        ]
        with self.assertRaisesRegex(ValueError, "--draft"):
            output.select(w, SID, [])
        self.assertEqual(
            output.select(w, None, [], draft=True, folio=False),
            (SID, {"report.md": data}, []),
        )
        raw = output.text_packet(SID, data)
        for bad in (raw[:-1], raw + b"x", raw[:-1] + b"!"):
            with self.assertRaises(ValueError):
                output.unpack_text("report.md", bad)
        dest = self.base / "text"
        args = cli["parse_cli"](
            ["output", "save", "pilot", "report.md", "--draft", "-o", str(dest)]
        )
        with (
            patch.object(output.cell_transcript, "require_terminal"),
            patch.object(output.cell_prompt, "ask", side_effect=["save", "save draft"]),
            patch("resource.setrlimit"),
            patch("os.get_terminal_size", return_value=os.terminal_size((80, 25))),
            patch(
                "subprocess.run", return_value=Mock(returncode=0, stdout=raw)
            ) as send,
            contextlib.redirect_stdout(io.StringIO()) as terminal,
        ):
            output.operator(["service"], args, None)
            self.assertFalse(dest.exists())
            self.assertIn("--draft", send.call_args.args[0])
            self.assertIn("INTERRUPTED DRAFT", terminal.getvalue())
            self.assertNotIn("\r", terminal.getvalue())
            output.operator(["service"], args, None)
        self.assertEqual((dest / "report.md").read_bytes(), data)

    def test_transfer(self):
        view = output.packet(SID, DATA, PIXELS, False)
        raw = output.packet(SID, DATA, PIXELS, True)
        self.assertEqual(output.unpack(view, False)[-1], b"")
        self.assertEqual(output.unpack(raw, True)[-1], DATA)
        for value, save in [
            (raw[:-1], True),
            (view, True),
            (raw, False),
            (view[:-1], False),
            (raw[:-1] + b"!", True),
        ]:
            with self.assertRaises(ValueError):
                output.unpack(value, save)
        with self.assertRaises(ValueError):
            output.packet(SID, DATA, PIXELS[:-1], True)
        self.assertNotIn("\x1b]", "".join(output.raster(PIXELS, 80, 25)))

    def test_publish_and_cancel(self):
        for dest in [self.base / "one", self.base / "two"]:
            output.publish(dest, "book.pdf", DATA)
            target = dest / "book.pdf"
            self.assertEqual(target.read_bytes(), DATA)
            self.assertEqual(target.stat().st_mode & 0o777, 0o600)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o700)
            with self.assertRaises(FileExistsError):
                output.publish(dest, "book.pdf", b"changed")
            self.assertEqual(target.read_bytes(), DATA)
        (self.base / "link").symlink_to(self.base / "two")
        for bad in ["link/escape", ".hidden", "../escape"]:
            with self.assertRaises((ValueError, OSError)):
                output.publish(self.base / bad, "book.pdf", DATA)
        with (
            patch("os.fsync", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            output.publish(self.base / "interrupt", "book.pdf", DATA)
        self.assertFalse(list((self.base / "interrupt").glob("*")))
        dest = self.base / "released"
        args = cli["parse_cli"](
            ["output", "save", "folio", "book.pdf", "-w", "reading", "-o", str(dest)]
        )
        with (
            patch.object(output.cell_transcript, "require_terminal"),
            patch.object(output.cell_prompt, "ask", side_effect=["", "save"]),
            patch("resource.setrlimit"),
            patch("os.get_terminal_size", return_value=os.terminal_size((80, 25))),
            patch(
                "subprocess.run",
                return_value=Mock(
                    returncode=0, stdout=output.packet(SID, DATA, PIXELS, True)
                ),
            ) as send,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            output.operator(["service"], args, b"frame")
            self.assertFalse(dest.exists())
            cmd = send.call_args.args[0]
            self.assertNotIn(str(dest), cmd)
            self.assertEqual(cli["parse_cli"](cmd[2:]).workspace, "reading")
            output.operator(["service"], args, None)
        self.assertEqual((dest / "book.pdf").read_bytes(), DATA)

    @unittest.skipUnless(
        importlib.util.find_spec("PIL") and shutil.which("pdftoppm"),
        "Pillow and Poppler required",
    )
    def test_synthetic_render(self):
        # Use generated fixtures only. Never parse workspace data on the host.
        from PIL import Image

        source = runpy.run_path(str(ROOT / "templates/runner.py"))["PREVIEW"]
        source = source.replace("/usr/bin/pdftoppm", shutil.which("pdftoppm")).replace(
            "/tmp/view", str(self.base / "page")
        )
        if sys.platform == "darwin":
            # Darwin cannot set the Linux address-space limit.
            source = "\n".join(
                s for s in source.splitlines() if "resource.RLIMIT_AS" not in s
            )
        for kind in ("png", "jpeg", "pdf"):
            with self.subTest(kind=kind):
                stream = io.BytesIO()
                Image.new("RGB", (400, 300), "red").save(stream, format=kind)
                pixels = subprocess.check_output(
                    [sys.executable, "-IB", "-c", source, kind, "1"],
                    input=stream.getvalue(),
                    timeout=10,
                )
                self.assertEqual(len(pixels), output.PIXELS)
                self.assertGreater(pixels[38640], 240)
                self.assertLess(pixels[38641], 5)

    def test_renderer_has_worker_isolation(self):
        guest = runpy.run_path(str(ROOT / "templates/runner.py"))
        cmd = guest["command"]
        with patch.dict(cmd.__globals__, WORKBENCH=True, FOLIO=True):
            argv = cmd(1000, 1000, "preview", ["pdf", "1"], Path("/run/workspace/out"))
        for item in [
            "--unshare-net",
            "--no-new-privs",
            "--bounding-set=-all",
            guest["PREVIEW"],
        ]:
            self.assertIn(item, argv)
        for item in ["/proc", "/opt/runtime", "/run/link", "OPENCODE_CONFIG_CONTENT"]:
            self.assertNotIn(item, argv)


class DashboardTests(unittest.TestCase):
    rows = [
        dict(name="alpha", image="base", vm="Stopped"),
        dict(
            name="beta", image="folio", vm="Running", active=True, phase="Boot and SSH"
        ),
    ]

    def test_two_cells(self):
        for key in [b"r", b"u", b"g", b"\r"]:
            action = dashboard.command(key, dashboard.move(self.rows, "alpha", 1))
            args = cli["parse_cli"](action)
            self.assertEqual(args.name, "beta")
            if key in (b"u", b"g"):
                self.assertTrue(args.dry_run)
        self.assertIn("Boot and SSH", dashboard.frame(self.rows, "beta", 90, 25, "ok"))
        self.assertNotIn("\x1b", dashboard.frame(self.rows, "beta", 90, 25, "\x1b]"))
        for live, word in [
            ({"limit": 4, "used": 4}, "Quota"),
            ({"telemetry": {"usage": {"blocked": "session"}}}, "budget"),
            ({"telemetry": {"cooldown": 10}}, "paused"),
        ]:
            self.assertIn(word, dashboard.hint(dict(name="alpha", live=live)))

    def test_stage_is_ephemeral(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "logs/locks").mkdir(parents=True)
        inspect = cli["cell_inspect"]

        def read():
            return subprocess.check_output(
                [
                    sys.executable,
                    "-IB",
                    "-c",
                    f"import sys,pathlib;sys.path.insert(0,{str(ROOT / 'bin')!r});import cell_inspect;print(cell_inspect.current_phase(pathlib.Path({str(home)!r}),'alpha'))",
                ],
                text=True,
            ).strip()

        with inspect.progress(home, "alpha"):
            for phase in ("Boot and SSH", "Isolation and tool checks", "Cleanup"):
                inspect.phase(phase)
                self.assertEqual(read(), phase)
        self.assertEqual(read(), "None")
        self.assertFalse(list((home / "logs/locks").iterdir()))

    def test_status_and_autosave_locks_are_independent(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (home / "logs/locks").mkdir(parents=True)
        inspect = cli["cell_inspect"]

        def read():
            code = f"import sys,pathlib,json;sys.path.insert(0,{str(ROOT / 'bin')!r});import cell_inspect;print(json.dumps(cell_inspect.live_progress(pathlib.Path({str(home)!r}),'alpha')))"
            return json.loads(
                subprocess.check_output([sys.executable, "-IB", "-c", code])
            )

        with inspect.progress(home, "alpha"):
            with inspect.active_network(
                "qa-1", ["db", "cache", "other", "a" * 31], True
            ):
                network = read()["network"]
                self.assertEqual(network["profile"], "qa-1")
                self.assertEqual(
                    network["services"], ["db", "cache", "other", "a" * 31]
                )
                self.assertTrue(network["preview"])
                self.assertEqual(network["host_enforcement"], "not_tested")
                self.assertEqual((home / "logs/locks/alpha.phase").stat().st_size, 0)
            self.assertNotIn("network", read())
            with inspect.active_network("isolated", [], False):
                self.assertEqual(read()["network"]["services"], [])
                self.assertFalse(read()["network"]["preview"])
            inspect.checked_guest("4.32.0-rc.1")
            self.assertEqual(read()["guest_version"], "4.32.0-rc.1")
        with inspect.progress(home, "alpha"):
            save = inspect.save_reporter()
            save("work skipped")
            inspect.phase("Offline shell")
            state = read()
            self.assertEqual(
                state, dict(phase="Offline shell", autosave="work skipped")
            )
            failures = {"work": "reserved", "out": "transfer_timeout"}
            save("both skipped", failures)
            current = read()
            self.assertEqual(current["autosave_reasons"], failures)
            hint = inspect.save_hint(current)
            self.assertIn("hidden files", hint)
            self.assertIn("Timed out", hint)
            self.assertEqual((home / "logs/locks/alpha.phase").stat().st_size, 0)
            save("current")
            self.assertEqual(read(), dict(phase="Offline shell", autosave="current"))
            save("work skipped")
            inspect.checked_guest("4.29.0")
            self.assertEqual(read(), dict(state, guest_version="4.29.0"))
            row = dict(state, name="alpha", active=True)
            self.assertIn("skipped", dashboard.hint(row))
            for width in (60, 150):
                self.assertIn("skipped", " ".join(inspect.dashboard([row], width)))
            for as_json in [False, True]:
                with (
                    patch.object(inspect, "read_status", return_value=None),
                    contextlib.redirect_stdout(io.StringIO()) as log,
                ):
                    inspect.report(
                        "alpha", "Running", "path", as_json, progress_state=state
                    )
                self.assertIn("Offline shell", log.getvalue())
                self.assertIn("skipped", log.getvalue())
            self.assertEqual((home / "logs/locks/alpha.phase").stat().st_size, 0)
            save(None)
            self.assertEqual(
                read(), dict(phase="Offline shell", guest_version="4.29.0")
            )
        self.assertEqual(read(), {})

    def test_pty_navigation_restores_terminal(self):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        before = termios.tcgetattr(slave)
        service = [sys.executable, "-c", "print(" + repr(json.dumps(self.rows)) + ")"]
        code = f"import sys;sys.path.insert(0,{str(ROOT / 'bin')!r});import cell_dashboard;print(cell_dashboard.choose({service!r}))"
        child = subprocess.Popen(
            [sys.executable, "-IB", "-c", code], stdin=slave, stdout=slave, stderr=slave
        )
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)

        def until(token):
            buf = b""
            deadline = time.monotonic() + 5
            while token not in buf:
                if not select.select(
                    [master], [], [], max(0, deadline - time.monotonic())
                )[0]:
                    self.fail(repr(buf[-512:]))
                buf += os.read(master, 4096)

        until(b"Resume")
        os.write(master, b"\x1b[B\r")
        until(b"['inspect', 'beta']")
        self.assertEqual(child.wait(timeout=3), 0)
        self.assertEqual(before, termios.tcgetattr(slave))


class LinuxValidation(unittest.TestCase):
    def test_report_requires_real_local_route_and_all_markers(self):
        def exercise(model, missing=False):
            def fake(argv, **kwargs):
                cmd = argv[1:]
                if cmd[0] == "--version":
                    data = {"version": "4.22.0", "runtime_sha256": "0" * 64}
                elif cmd[0] == "config":
                    data = {"model": model}
                elif cmd[:2] == ["system", "status"]:
                    data = [{"name": "test", "vm": "Stopped"}]
                else:
                    data = next(
                        (marker or b"").decode()
                        for _, args, marker in linux["checks"]("test")
                        if args == cmd
                    )
                return Mock(
                    returncode=0,
                    stdout=(
                        json.dumps(data).encode()
                        if not (missing and cmd[0] == "test")
                        else b""
                    ),
                    stderr=b"",
                )

            report = {"ok": False, "passed": {}}
            with (
                patch("subprocess.run", side_effect=fake),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                linux["run"]("cell", "test", report)
            return report

        self.assertTrue(exercise("local/qwen")["ok"])
        with self.assertRaisesRegex(ValueError, "Hosted"):
            exercise("near/remote")
        with self.assertRaisesRegex(ValueError, "completion marker"):
            exercise("local/qwen", True)


class SourcePlan(unittest.TestCase):
    def test_detects_missing_rollback_and_unknown_old_base(self):
        plan = runpy.run_path(str(ROOT / "scripts/plan-upgrade"))
        checkout = cli["version_info"]()
        installed = dict(checkout, version="4.21.0", runtime_sha256="1" * 64)
        del installed["base_recipe_sha256"]
        old = "sha256:" + "0" * 64
        result = plan["compare"](
            "demo",
            installed,
            checkout,
            dict(image=old),
            dict(
                base_ready=True, images=[dict(family="folio", digest=old, cached=True)]
            ),
        )
        self.assertTrue(result["runtime_changed"])
        self.assertIsNone(result["base_recipe_changed"])
        self.assertIn(result["target"], checkout["folio_images"])
        self.assertEqual(len(result["problems"]), 2)

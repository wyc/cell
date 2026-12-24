"""Exercise interactive Lima transport with a real PTY and synthetic input."""

import os
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import pty
import runpy
import select
import signal
import subprocess
import time
import sys
import termios
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MOTION = b"\x1b[<35;31;6M"


class Terminal(unittest.TestCase):
    def setUp(self):
        self.cli = runpy.run_path(str(ROOT / "bin/cell"))
        self.client = self.cli["run_client"]
        self.master, self.slave = pty.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)
        termios.tcsetwinsize(self.slave, (46, 188))
        self.original = termios.tcgetattr(self.slave)

    def edit(self, keys, *, action="prompt", expected=0):
        # Use the installed-style isolated interpreter and split stdout from
        # the terminal, as in a pipeline. No actual chat or key is involved.
        program = """
import runpy, sys
from pathlib import Path
from types import SimpleNamespace
cli = runpy.run_path(sys.argv[1])
try:
    if sys.argv[2] == "delete":
        w = SimpleNamespace(pending=lambda: None, select_chat=lambda _: "a"*32,
            chat_rows=lambda: [("a"*32, 3, None)], delete_chat=lambda _: print("confirmed"))
        cli["delete_chat"](Path("sample"), w, SimpleNamespace(workspace="reading", delete="3"))
    elif sys.argv[2] == "choose":
        import cell_key_operator
        print(cell_key_operator.choose("vault", [("a", "One"), ("b", "Two"), ("c", "Three")], None, "a")[0])
    else:
        print(cli["cell_prompt"].ask("Enter a confirmation"))
except KeyboardInterrupt:
    sys.exit(130)
"""
        with subprocess.Popen(
            [sys.executable, "-IBc", program, ROOT / "bin/cell", action],
            stdin=self.slave,
            stdout=subprocess.PIPE,
            stderr=self.slave,
            start_new_session=True,
        ) as child:
            screen = b""
            try:
                while b"> " not in screen:
                    self.assertTrue(select.select([self.master], [], [], 3)[0], screen)
                    screen += os.read(self.master, 4096)
                for chunk in keys if isinstance(keys, tuple) else (keys,):
                    os.write(self.master, chunk)
                    if isinstance(keys, tuple):
                        time.sleep(0.015)
                result, _ = child.communicate(timeout=3)
            finally:
                if child.poll() is None:
                    child.kill()
            while select.select([self.master], [], [], 0.025)[0]:
                screen += os.read(self.master, 4096)
            self.assertEqual(child.returncode, expected, screen)
            self.assertIn(b"\x1b[?2004h", screen)
            self.assertIn(b"\x1b[?2004l", screen)
            self.assertEqual(termios.tcgetattr(self.slave), self.original)
            return result

    def test_edit_confirmation_with_fragmented_arrows_and_ctrl_a(self):
        # Reconstruct "delete 3" from "eete 9", then confirm explicitly.
        keys = (b"eete 9\x01d\x1b", b"[", b"Cl\x05\x1b[D\x1b[3~3\r")
        self.assertEqual(self.edit(keys, action="delete"), b"confirmed\n")
        self.assertEqual(self.edit(b"delete 4\r", action="delete", expected=1), b"")

    def test_prompt_navigation_and_removal(self):
        cases = (
            (b"ilot\x1b[Hp\x1b[F!\x7f\r", b"pilot\n"),
            (b"wrong answer\x17text\x01\x1bf\x0b\r", b"wrong\n"),
            (b"old good\x1b[1;5D\x15\r", b"good\n"),
            (b"abc\x02\x02\x04\x06d\r", b"acd\n"),
            (b"ab\x1bODx\x1bOCy\r", b"axby\n"),
            (b"\x1b[200~approve 12\x1b[201~\x7f3\r", b"approve 13\n"),
        )
        termios.tcsetwinsize(self.slave, (10, 12))
        for keys, wanted in cases:
            with self.subTest(keys=keys):
                self.assertEqual(self.edit(keys), wanted)

    def test_prompt_up_down_choose_vault_number(self):
        self.assertEqual(self.edit(b"\x1b[B\r", action="choose"), b"b\n")
        self.assertEqual(self.edit(b"\x1b[A\r", action="choose"), b"c\n")

    def test_cancel_and_multiline_paste_never_confirm(self):
        for key in (b"\x04", b"delete 3\x03"):
            self.assertEqual(self.edit(key, action="delete", expected=130), b"")
        pasted = b"\x1b[200~delete 3\nmore\x1b[201~\r"
        self.assertEqual(self.edit(pasted, action="delete", expected=1), b"")

    def session(self, interrupt):
        def lima(*cmd, **kw):
            fd = kw["stdin"]
            self.assertEqual(os.get_terminal_size(fd), (188, 46))
            os.write(fd, b"line one\nline two\n")
            os.write(fd, b"\x1b[?1003h\x1b[?1006h")
            os.write(self.master, MOTION)
            self.assertTrue(
                select.select([fd], [], [], 0.3)[0], "input buffered until Return"
            )
            self.assertEqual(os.read(fd, 200), MOTION)
            # Simulate a late mouse event just as the client stops reading.
            os.write(self.master, MOTION)
            if interrupt:
                raise SystemExit(1)

        args = self.cli["parse"](["open", "purple", "--directory-stdin"])
        with patch.dict(
            self.client.__globals__, lima=lima, terminal_input=lambda: self.slave
        ):
            if interrupt:
                with self.assertRaises(SystemExit):
                    self.client(Path("purple"), args, False)
            else:
                self.client(Path("purple"), args, False)
        self.assertEqual(termios.tcgetattr(self.slave), self.original)
        os.write(self.master, b"next command\n")
        self.assertTrue(select.select([self.slave], [], [], 0.3)[0])
        self.assertEqual(os.read(self.slave, 200), b"next command\n")
        data = b""
        while select.select([self.master], [], [], 0.05)[0]:
            data += os.read(self.master, 4096)
        self.assertIn(b"line one\r\nline two\r\n", data)
        self.assertNotIn(b"35;31;6M", data)
        for mode in (1000, 1002, 1003, 1006):
            self.assertIn(f"\x1b[?{mode}l".encode(), data)

    def test_background_service_waits_for_sudo_foreground_handoff(self):
        # Model sudo's PTY monitor. The launcher starts in a separate,
        # background process group with a credential pipe on stdin.
        program = """
import os, runpy, signal, sys, termios
cli = runpy.run_path(sys.argv[1])
termios.tcsetwinsize(0, (46, 188))
pid = os.fork()
if pid == 0:
    os.setpgid(0, 0)
    r, w = os.pipe()
    os.close(w)
    os.dup2(r, 0)
    os.close(r)
    os.dup2(cli["terminal_input"](), 0)
    assert os.tcgetpgrp(0) != os.getpgrp()
    before = termios.tcgetattr(0)
    with cli["interactive_terminal"](0):
        assert os.tcgetpgrp(0) == os.getpgrp()
        assert not termios.tcgetattr(0)[3] & (termios.ECHO | termios.ICANON)
    assert termios.tcgetattr(0) == before
    os._exit(0)
_, status = os.waitpid(pid, os.WUNTRACED)
assert os.WIFSTOPPED(status)
os.tcsetpgrp(0, pid)
os.killpg(pid, signal.SIGCONT)
_, result = os.waitpid(pid, 0)
assert os.waitstatus_to_exitcode(result) == 0
assert os.WSTOPSIG(status) == signal.SIGTTIN
"""
        monitor, master = pty.fork()
        if not monitor:
            os.execv(
                sys.executable,
                [sys.executable, "-IB", "-c", program, str(ROOT / "bin/cell")],
            )
        output = b""
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if select.select([master], [], [], 0.05)[0]:
                    try:
                        output += os.read(master, 4096)
                    except OSError:
                        break
                done, status = os.waitpid(monitor, os.WNOHANG)
                if done:
                    self.assertEqual(status, 0, output)
                    return
            else:
                os.kill(monitor, signal.SIGKILL)
            self.assertEqual(os.waitpid(monitor, 0)[1], 0, output)
        finally:
            os.close(master)

    def test_interactive_directory(self):
        self.session(interrupt=False)

    def test_explicit_viewer_clears_on_close_and_interrupt(self):
        history = json.dumps(
            [
                ["user", "earlier question"],
                ["tool", "hidden tool content"],
                ["assistant", "previous answer\n" * 10 + "\x1b]2;title\x07最後的回覆"],
            ]
        ).encode()

        def read_until(marker):
            data = b""
            while marker not in data:
                self.assertTrue(select.select([self.master], [], [], 2)[0])
                data += os.read(self.master, 8192)
            return data

        def view():
            with self.cli["interactive_terminal"](self.slave):
                self.cli["cell_transcript"].show(self.slave, history)

        termios.tcsetwinsize(self.slave, (13, 90))
        for key in (b"\r", b"\x03"):
            with ThreadPoolExecutor(max_workers=1) as pool:
                task = pool.submit(view)
                try:
                    first = read_until(b"Enter  Close")
                    self.assertTrue(first.startswith(b"\x1b[?1049h"))
                    self.assertIn("最後的回覆".encode(), first)
                    self.assertNotIn(b"\x1b]2;", first)
                    self.assertNotIn(b"\x07", first)
                    self.assertNotIn(b"earlier question", first)
                    os.write(self.master, b"p")
                    earlier = read_until(b"Enter  Close")
                    self.assertIn(b"earlier question", earlier)
                    self.assertNotIn(b"hidden tool content", earlier)
                finally:
                    os.write(self.master, key)
                if key == b"\x03":
                    with self.assertRaises(KeyboardInterrupt):
                        task.result(timeout=2)
                else:
                    task.result(timeout=2)
                output = read_until(b"\x1b[?25h\r")
                self.assertIn(b"\x1b[?1049l", output)
                self.assertNotIn(b"previous answer", output)
                self.assertEqual(termios.tcgetattr(self.slave), self.original)

    def test_detached_controller_receives_new_terminal_dimensions(self):
        # Like bwrap --new-session, keep this child outside the controlling
        # terminal's process group. Only an explicit resize reaches the UI.
        program = """
import os, signal, sys, time
def resize(*_):
    print("resized", *os.get_terminal_size(0), flush=True)
    os.write(2, b"\\x1b[?1049lSession secret-title\\nContinue opencode -s ses_hidden\\n")
    sys.exit(0)
signal.signal(signal.SIGWINCH, resize)
print("startup\\x1b[?1049hready", *os.get_terminal_size(0), flush=True)
time.sleep(4)
sys.exit(1)
"""
        adapter = str(ROOT / "templates/tool_mcp.py")
        runner = runpy.run_path(str(ROOT / "templates/runner.py"))
        interactive = runner["command"](65534, 65534, "work", [], "/unused")
        self.assertEqual(
            interactive[-4:],
            [
                "/run/adapter.py",
                "terminal",
                "/opt/runtime/bin/opencode",
                "--standalone",
            ],
        )
        batch = runner["command"](65534, 65534, "work", ["run", "hi"], "/unused")
        self.assertEqual(batch[-3:], ["--standalone", "run", "hi"])
        launch = (
            "import runpy, sys; "
            "sys.exit(runpy.run_path(sys.argv[1])['terminal'](sys.argv[2:]))"
        )
        with subprocess.Popen(
            [sys.executable, "-IBc", launch, adapter, sys.executable, "-Ic", program],
            stdin=self.slave,
            stdout=self.slave,
            start_new_session=True,
        ) as child:
            try:
                self.assertTrue(select.select([self.master], [], [], 2)[0])
                self.assertIn(b"ready 188 46", os.read(self.master, 256))
                termios.tcsetwinsize(self.slave, (33, 91))
                self.assertTrue(select.select([self.master], [], [], 2)[0])
                output = os.read(self.master, 256)
                self.assertIn(b"resized 91 33", output)
                self.assertEqual(child.wait(timeout=2), 0)
                while select.select([self.master], [], [], 0)[0]:
                    output += os.read(self.master, 1024)
                self.assertIn(b"\x1b[?1049l", output)
                self.assertNotIn(b"secret-title", output)
                self.assertNotIn(b"ses_hidden", output)
            finally:
                if child.poll() is None:
                    os.killpg(child.pid, signal.SIGKILL)

    def test_interrupted_directory(self):
        self.session(interrupt=True)

    def test_private_display_only_forwards_the_live_screen(self):
        adapter = runpy.run_path(str(ROOT / "templates/tool_mcp.py"))
        runner = runpy.run_path(str(ROOT / "templates/runner.py"))
        self.assertIn(
            "private-terminal",
            runner["command"](65534, 65534, "work", [], "/unused", private=True),
        )
        code = r"""
import os, sys, time, termios
assert os.isatty(0) and os.isatty(1) and os.isatty(2)
os.write(1,b"opening\x1b[?10")
time.sleep(0.05)
os.write(1,b"49hready 188 46")
assert os.read(0,2)==b"x\n"
for _ in range(100):
    if os.get_terminal_size(1).columns==91:
        break
    time.sleep(.01)
assert os.get_terminal_size(1).columns==91
os.write(1,b"resized\x1b[?104")
time.sleep(0.05)
os.write(2,b"9lSession synthetic-title\nContinue opencode -s ses_hidden\n")
sys.exit(3)
"""
        wrapper = "import runpy,sys;sys.exit(runpy.run_path(sys.argv[1])['terminal'](sys.argv[2:]))"
        with subprocess.Popen(
            [
                sys.executable,
                "-IBc",
                wrapper,
                str(ROOT / "templates/tool_mcp.py"),
                sys.executable,
                "-Ic",
                code,
            ],
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            start_new_session=True,
        ) as child:
            self.assertTrue(select.select([self.master], [], [], 2)[0])
            output = os.read(self.master, 4096)
            self.assertEqual(output, b"\x1b[?1049hready 188 46")
            termios.tcsetwinsize(self.slave, (33, 91))
            os.write(self.master, b"x\n")
            self.assertEqual(child.wait(timeout=3), 3)
            while select.select([self.master], [], [], 0.05)[0]:
                output += os.read(self.master, 4096)
            self.assertIn(b"resized\x1b[?1049l", output)
            self.assertNotIn(b"synthetic-title", output)
            self.assertNotIn(b"ses_hidden", output)
        for split in range(1, 30):
            screen = adapter["PrivateScreen"]()
            raw = b"startup\x1b[?1049hUI\x1b[?1049lresume"
            self.assertEqual(
                screen.feed(raw[:split]) + screen.feed(raw[split:]),
                b"\x1b[?1049hUI\x1b[?1049l",
            )

    def test_private_terminal_does_not_change_the_host_window_title(self):
        screen_type = runpy.run_path(str(ROOT / "templates/tool_mcp.py"))[
            "PrivateScreen"
        ]
        for ending in (b"\x07", b"\x1b\\"):
            for selector in (b"0", b"1", b"2"):
                raw = (
                    b"\x1b[?1049hA\x1b]"
                    + selector
                    + b";sensitive title"
                    + ending
                    + b"B\x1b]11;?\x07C\x1b[?1049l"
                )
                screen = screen_type()
                self.assertEqual(
                    b"".join(screen.feed(bytes([byte])) for byte in raw),
                    b"\x1b[?1049hAB\x1b]11;?\x07C\x1b[?1049l",
                )

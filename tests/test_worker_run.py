"""Agentless launch protocol, using only disposable synthetic data."""

import contextlib
import io
import json
import os
from pathlib import Path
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
operator = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
runner = runpy.run_path(str(ROOT / "templates/runner.py"))
parse = cli["parse"]


class WorkerRun(unittest.TestCase):
    def test_modes(self):
        self.assertEqual(parse(["run", "folio"]).cmd, "open")
        self.assertEqual(parse(["run", "folio", "--", "--exec", "foo"]).cmd, "run")
        args = parse(["run", "folio", "-w", "reading", "--shell"])
        self.assertEqual((args.cmd, args.policy.workspace), ("shell", "reading"))
        program = ["cat", "a b", "*", "$HOME", ";", "--incognito", "--shell", "--", "--help"]
        args = parse(["run", "folio", "--exec", *program])
        self.assertEqual(
            (args.cmd, args.program, args.incognito), ("exec", program, False)
        )
        for extra in [
            ["--exec"],
            ["--shell", "prompt"],
            ["--incognito", "-w", "p", "--shell"],
            ["--budget", "1", "--exec", "true"],
            ["--shell", "--fresh"],
            ["--local-only", "--shell"],
            ["--model", "local", "--shell"],
            ["--shell", "--exec", "true"],
            ["--receipts", "--shell"],
        ]:
            with self.subTest(extra), self.assertRaises(
                (ValueError, SystemExit)
            ), contextlib.redirect_stderr(io.StringIO()):
                parse(["run", "folio", *extra])

    def test_operator_pipe(self):
        # The service gets no command or source path in argv. Read the frames
        # back with the real decoder and ensure remaining stdin is untouched.
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (directory / "data").write_text("original")
        program = ["printf", "%s", "argument ;!"]
        args = parse(["run", "reading", "--input", str(directory), "--exec", *program])
        script = """
import os, sys, json
sys.path.insert(0,sys.argv[1])
from cell_cli import read_frame
import runpy
assert sys.argv[2:] == ['run','reading','--worker-pipe','--directory-stdin']
service=runpy.run_path(os.path.join(sys.argv[1],'cell'))['main']
def dispatch(args):
    assert args.cmd == 'exec' and args.worker_pipe and args.directory_stdin
    assert os.read(0,1)==b''
    assert read_frame(args.command_fd, 200).endswith(b'original')
    os.dup2(args.command_fd,0)
    worker=runpy.run_path(os.path.join(sys.argv[1],'../templates/tool_worker.py'))
    assert worker['read_command']() == ['printf','%s','argument ;!']
    with os.fdopen(os.dup(0),'rb') as remaining:
        assert remaining.read()==b'prefix\\x00suffix'
    sys.exit(17)
service.__globals__['dispatch']=dispatch
sys.argv.pop(1)
service()
"""
        source = self.enterContext(tempfile.TemporaryFile())
        source.write(b"prefix\0suffix")
        source.seek(0)
        with patch("sys.stdin", source), self.assertRaises(SystemExit) as e:
            operator["worker_handoff"](
                [sys.executable, "-IB", "-c", script, str(ROOT / "bin")], args, None
            )
        self.assertEqual(e.exception.code, 17)

    def test_no_provider_lookup(self):
        args = [
            "operator",
            "cell",
            "/fixture/launch",
            "run",
            "reading",
            "--incognito",
            "--exec",
            "true",
        ]
        handoff = Mock()
        with patch.object(sys, "argv", args), patch(
            "subprocess.run",
            side_effect=AssertionError("unexpected provider or service lookup"),
        ), patch.dict(
            operator["main"].__globals__, check_recording=Mock(), worker_handoff=handoff
        ):
            operator["main"]()
        self.assertIsNone(handoff.call_args.args[-1])

    def test_invalid_worker_command(self):
        read = runpy.run_path(str(ROOT / "templates/tool_worker.py"))["read_command"]
        frames = [b"", b"\x00", (65537).to_bytes(4, "big"), b"\0\0\0\x05ab"]
        for value in [[], [""], ["ls", 1], ["bad\0arg"], ["x"] * 1025]:
            data = json.dumps(value).encode()
            frames.append(len(data).to_bytes(4, "big") + data)
        for frame in frames:
            stream = io.BytesIO(frame)
            with patch(
                "os.read", side_effect=lambda fd, n: stream.read(min(n, 3))
            ), self.assertRaises(ValueError):
                read()

    def test_worker_only(self):
        for mode, program in [("shell", None), ("exec", ["printf", "%s", "a;b"])]:
            config = dict(mode=mode, session=None)
            runner["validate_config"](config)
            with self.assertRaises(ValueError):
                runner["validate_config"](dict(config, token="a" * 64))
            with self.assertRaises(ValueError):
                runner["check_command"](config, "work", [])
            cmd = runner["command"](1000, 1000, mode, program or [], "/work/out")
            for option in (
                "--unshare-net",
                "--die-with-parent",
                "--no-new-privs",
                "--bounding-set=-all",
                "/input",
            ):
                self.assertIn(option, cmd)
            for option in (
                "--proc",
                "/opt/runtime",
                "/run/link",
                "/history",
                "OPENCODE_CONFIG_CONTENT",
            ):
                self.assertNotIn(option, cmd)
            if program:
                self.assertNotIn(program[-1], cmd)

    def test_bash_pty(self):
        # Test the inner PTY with a local shell, without launching a VM.
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        termios.tcsetwinsize(slave, (36, 100))
        before = termios.tcgetattr(slave)
        code = "import runpy,sys;sys.exit(runpy.run_path(sys.argv[1])['terminal']())"
        child = subprocess.Popen(
            [sys.executable, "-IB", "-c", code, str(ROOT / "templates/tool_worker.py")],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env={"TERM": "xterm", "PATH": "/bin:/usr/bin", "HOME": "/tmp"},
            cwd="/tmp",
        )

        def until(marker):
            buf = b""
            deadline = time.monotonic() + 6
            while marker not in buf and time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    buf += os.read(master, 65536)
                elif child.poll() is not None:
                    break
            self.assertIn(marker, buf)

        try:
            until(b"$ " if os.getuid() else b"# ")
            os.write(master, b"stty size\r")
            until(b"36 100")
            termios.tcsetwinsize(slave, (35, 110))
            time.sleep(0.3)
            os.write(master, b"stty size\r")
            until(b"35 110")
            os.write(master, b"exit 17\r")
            self.assertEqual(child.wait(5), 17)
            self.assertEqual(termios.tcgetattr(slave), before)
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


if __name__ == "__main__":
    unittest.main()

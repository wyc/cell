"""Opt-in local sudo PTY check. Uses the current user and synthetic input only."""

import os
from pathlib import Path
import pty
import runpy
import select
import subprocess
import sys
import termios
import time

ROOT = Path(__file__).resolve().parents[1]
EVENT = b"\x1b[<35;31;6M"


def service(kind):
    cli = runpy.run_path(str(ROOT / "bin/cell"))
    if sys.stdin.buffer.read() != b"synthetic\n":
        raise RuntimeError("pipe handoff failed")
    fd = cli["terminal_input"]()
    background = os.tcgetpgrp(fd) != os.getpgrp()
    if kind == "key":
        os.dup2(fd, 0)
    elif kind == "report":
        result = os.dup(1)
        os.dup2(2, 1)

    def simulated_lima(*cmd, stdin):
        if os.tcgetpgrp(stdin) != os.getpgrp():
            raise RuntimeError("service still in background")
        if termios.tcgetattr(stdin)[3] & (termios.ECHO | termios.ICANON):
            raise RuntimeError("terminal is echoing or line-buffered")
        if os.get_terminal_size(stdin) != (188, 46):
            raise RuntimeError("incorrect terminal size")
        os.write(2, b"background " if background else b"foreground ")
        os.write(2, b"first\nsecond\nready!")
        if not select.select([stdin], [], [], 3)[0] or os.read(stdin, 200) != EVENT:
            raise RuntimeError("mouse input failed")

    client = cli["run_client"]
    client.__globals__["lima"] = simulated_lima
    argv = ["run", "pilot"] if kind == "key" else ["open", "pilot", "--directory-stdin"]
    client(Path("pilot"), cli["parse"](argv), False)
    if kind == "report":
        os.write(result, b"result")
        os.close(result)


def test(kind):
    pid, master = pty.fork()
    if pid == 0:
        termios.tcsetwinsize(0, (46, 188))
        run = subprocess.run(
            [
                "/usr/bin/sudo",
                "-n",
                "-u",
                "#" + str(os.getuid()),
                "--",
                sys.executable,
                "-IB",
                str(Path(__file__).resolve()),
                kind,
            ],
            input=b"synthetic\n",
            stdout=subprocess.PIPE if kind == "report" else None,
            timeout=8,
        )
        os._exit(run.returncode or int(kind == "report" and run.stdout != b"result"))
    output = b""
    sent = False
    deadline = time.monotonic() + 10
    try:
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.05)[0]:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
                if not sent and b"ready!" in output:
                    os.write(master, EVENT)
                    sent = True
        else:
            raise RuntimeError("terminal test timed out")
    finally:
        os.close(master)
        _, status = os.waitpid(pid, 0)
    if (
        status
        or not sent
        or b"first\r\nsecond\r\n" not in output
        or b"35;31;6M" in output
        or b"\x1b[?1003l" not in output
    ):
        raise RuntimeError(f"{kind} terminal check failed {status} {output!r}")
    start = "background" if b"background " in output else "foreground"
    print(f"PASS {kind} handoff from {start}, raw mouse input and cleanup", flush=True)


if __name__ == "__main__":
    if os.getuid() == 0 or os.getuid() != os.geteuid():
        sys.exit("Run under your normal user account.")
    if len(sys.argv) == 2:
        service(sys.argv[1])
    else:
        for kind in ("key", "directory", "report"):
            test(kind)

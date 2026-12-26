"""OpenCode stdio adapter. Never evaluate commands in the controller."""

import json
import re
import shlex
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

TOOL = {
    "name": "shell",
    "description": "Run Bash in /project when attached, otherwise /home/agent/work. Use /scratch for discarded files and cell-job resources for disk and completed child usage. Use this for all reading, searching, editing, and running code. Inputs in /input are read-only. Put deliverables in /home/agent/out. Each call starts a new shell. Foreground limit 60 seconds and 64 KiB. For a long build or server, send a command beginning with cell-job start COMMAND. Use cell-job status (exit null means running), cell-job logs ID [BYTE_OFFSET] and cell-job stop ID. The last MiB per job is kept until eviction or exit. Keep servers in the foreground inside the job.",
    "inputSchema": {
        "type": "object",
        "properties": {"command": {"type": "string", "maxLength": 65536}},
        "required": ["command"],
        "additionalProperties": False,
    },
}


def call(method, params):
    if method == "initialize":
        return dict(
            protocolVersion="2025-11-25",
            capabilities={"tools": {}},
            serverInfo=dict(name="workspace", version="1"),
        )
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": [TOOL]}
    if method != "tools/call" or params.get("name") != "shell":
        raise ValueError
    args = params["arguments"]
    command = args["command"]
    if (
        set(args) != {"command"}
        or not isinstance(command, str)
        or not 0 < len(command.encode()) <= 65536
        or "\0" in command
    ):
        raise ValueError
    with socket.socket(socket.AF_UNIX) as link:
        link.settimeout(70)
        link.connect("/run/link/socket")
        link.sendall(command.encode())
        link.shutdown(socket.SHUT_WR)
        with link.makefile("rb") as stream:
            raw = stream.read(65538)
    if not 1 <= len(raw) <= 65537 or raw[0] not in (0, 1):
        raise ValueError
    return dict(
        isError=bool(raw[0]),
        content=[
            dict(type="text", text=raw[1:].decode("utf8", "replace") or "(no output)")
        ],
    )


def main():
    for line in sys.stdin.buffer:
        msg = json.loads(line)
        if "id" not in msg:
            continue
        response = dict(jsonrpc="2.0", id=msg["id"])
        try:
            response["result"] = call(msg["method"], msg.get("params", {}))
        except (KeyError, TypeError, ValueError, OSError):
            response["error"] = dict(
                code=-32602, message="Workspace command unavailable"
            )
        print(json.dumps(response), flush=True)


def report_status(names):
    """Check the worker's outbox without mounting it in OpenCode."""
    if not 1 <= len(names) <= 16 or any(
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\.(?:md|txt|log)", name)
        or ".." in name
        for name in names
    ):
        raise ValueError
    command = (
        "cd /home/agent/out && for file in "
        + shlex.join(names)
        + '; do if test -L "$file"; then echo unsafe; '
        'elif test -f "$file"; then /usr/bin/stat -c %s -- "$file"; '
        'elif test -e "$file"; then echo unsafe; else echo missing; fi; done'
    )
    result = call("tools/call", {"name": "shell", "arguments": {"command": command}})
    rows = result["content"][0]["text"].splitlines()
    if (
        result["isError"]
        or len(rows) != len(names)
        or any(not re.fullmatch(r"missing|unsafe|[0-9]{1,20}", row) for row in rows)
    ):
        raise ValueError
    for name, row in zip(names, rows):
        print(name, row + " bytes" if row.isdecimal() else row, sep="  ")


class PrivateScreen:
    """Pass the full-screen UI only. Ignore ordinary-screen startup and exit text."""

    enter = b"\x1b[?1049h"
    leave = b"\x1b[?1049l"
    titles = (b"\x1b]0;", b"\x1b]1;", b"\x1b]2;")
    title_end = re.compile(rb"\x07|\x1b\\")

    def __init__(self):
        self.pending = b""
        self.active = self.finished = self.in_title = False

    def feed(self, data):
        if self.finished:
            return b""
        data = self.pending + data
        self.pending = b""
        if not self.active:
            start = data.find(self.enter)
            if start == -1:
                self.pending = data[-(len(self.enter) - 1) :]
                return b""
            self.active = True
            data = data[start:]
        # Keep at most a partial control prefix, never a window title.
        output = bytearray()
        index = 0
        while index < len(data):
            if self.in_title:
                end = self.title_end.search(data, index)
                if not end:
                    if data.endswith(b"\x1b"):
                        self.pending = b"\x1b"
                    break
                self.in_title = False
                index = end.end()
                continue
            pos = data.find(b"\x1b", index)
            if pos < 0:
                output.extend(data[index:])
                break
            output.extend(data[index:pos])
            if data.startswith(self.leave, pos):
                self.finished = True
                output.extend(self.leave)
                break
            if data.startswith(self.titles, pos):
                self.in_title = True
                index = pos + 4
                continue
            if len(data) - pos < len(self.leave) and any(
                code.startswith(data[pos:]) for code in (self.leave, *self.titles)
            ):
                self.pending = data[pos:]
                break
            output.append(27)
            index = pos + 1
        return bytes(output)


def import_history(cli, path, directory):
    """Verify the new standalone database through OpenCode, before the UI starts."""
    bundle = json.loads(path.read_bytes())
    if "sessions" in bundle:
        sessions = bundle["sessions"]
        opening = bundle["opening"]
    else:
        sessions = [bundle]
        opening = bundle["info"]["id"]
    expected = {doc["info"]["id"]: doc for doc in sessions}
    if (
        len(expected) != len(sessions)
        or opening not in expected
        or any(not re.fullmatch(r"ses_[a-zA-Z0-9]{26}", sid) for sid in expected)
    ):
        raise ValueError("Invalid session bundle")

    # The controller has its own disposable tmpfs. Reuse a single file and
    # import oldest first, so the most recently updated chats appear first.
    with tempfile.TemporaryDirectory() as folder:
        item = Path(folder) / "session.json"
        for doc in reversed(sessions):
            item.write_text(json.dumps(doc), encoding="utf-8")
            cli("session", "import", str(item), "--directory", directory)
    rows = json.loads(
        cli("session", "list", "--format", "json", "--max-count", str(len(expected)))
    )
    listed = {row["id"]: row["title"] for row in rows}
    if len(rows) != len(expected) or listed != {
        sid: doc["info"]["title"] for sid, doc in expected.items()
    }:
        raise ValueError("Session missing from history")

    def dialogue(data):
        result = []
        for msg in data["messages"]:
            role = msg["type"]
            if role == "user" and not msg["files"]:
                result.append((role, msg["text"]))
            elif role == "assistant":
                for part in msg["content"]:
                    if part["type"] != "text":
                        raise ValueError("Unexpected session content")
                    result.append((role, part["text"]))
            elif role != "idle":
                raise ValueError("Unexpected session message")
        return result

    for sid, doc in expected.items():
        actual = json.loads(cli("session", "export", sid))
        if (
            actual["info"]["id"] != sid
            or not dialogue(doc)
            or dialogue(actual) != dialogue(doc)
        ):
            raise ValueError("Session text mismatch")
    return opening


def history_command(
    command, mode, path=Path("/run/resume.json"), directory="/home/agent/work"
):
    if mode != "resume-terminal":
        return command
    if not path.is_file():
        sys.exit("Selected conversation is missing.")

    def cli(*args):
        return subprocess.run(
            [*command, *args],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=12,
            check=True,
        ).stdout

    try:
        sid = import_history(cli, path, directory)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        subprocess.SubprocessError,
    ):
        sys.exit(
            "OpenCode could not verify the saved conversation. Check cell workspace chats."
        )
    # Only the new guest-local ID validated by import_history enters argv.
    print(
        "OpenCode history verified. Use /sessions to switch conversations.",
        file=sys.stderr,
        flush=True,
    )
    return [*command, "--session", sid]


def terminal(command):
    """Leave input on the SSH terminal. Only the live UI crosses the second PTY in either mode."""
    import contextlib
    import errno
    import select
    import os
    import signal
    import termios
    import time
    import tty

    # The SSH PTY changes size, but bwrap --new-session detaches the
    # controller from its foreground group. Only the UI needs a signal.
    size = termios.tcgetwinsize(0)
    with contextlib.ExitStack() as stack:
        master, slave = os.openpty()
        stack.callback(os.close, master)
        stack.callback(os.close, slave)
        tty.setraw(slave)
        termios.tcsetwinsize(slave, size)
        options = dict(stdout=slave, stderr=slave)
        screen = PrivateScreen()
        deadline = time.monotonic() + 30
        child = stack.enter_context(subprocess.Popen(command, **options))

        # On a detached SSH hangup, never wait indefinitely for a UI whose
        # output can no longer be drained.
        def stop_ui():
            if child.poll() is None:
                child.kill()

        stack.callback(stop_ui)
        while child.poll() is None or select.select([master], [], [], 0)[0]:
            if select.select([master], [], [], 0.1)[0]:
                try:
                    data = os.read(master, 65536)
                except OSError as exc:
                    if exc.errno != errno.EIO:
                        raise
                    stop_ui()
                    break
                if not data:
                    stop_ui()
                    break
                visible = memoryview(screen.feed(data))
                while visible:
                    visible = visible[os.write(1, visible) :]
            if not screen.active and time.monotonic() >= deadline:
                child.kill()
                break
            try:
                current = termios.tcgetwinsize(0)
            except termios.error:
                # A hangup must not turn a failed UI exit into a checkpoint.
                stop_ui()
                break
            if current != size and all(current):
                size = current
                termios.tcsetwinsize(slave, current)
                # tini -g gives the controller a dedicated process group.
                # Include UI subprocesses if the executable is a launcher.
                if os.getpgrp() == os.getpid():
                    os.killpg(os.getpid(), signal.SIGWINCH)
                else:
                    child.send_signal(signal.SIGWINCH)
        result = child.wait()
        if not screen.active:
            sys.stderr.write("Full-screen interface unavailable.\n")
            return 1
    return result if result >= 0 else 128 - result


if __name__ == "__main__":
    if sys.argv[1:2] == ["reports"]:
        try:
            sys.exit(report_status(sys.argv[2:]))
        except (ValueError, OSError):
            sys.exit("Report status unavailable.")
    if sys.argv[1:2] in (
        ["terminal"],
        ["private-terminal"],
        ["resume-terminal"],
    ) and sys.argv[2:] == [
        "/opt/runtime/bin/opencode",
        "--standalone",
    ]:
        sys.exit(terminal(history_command(sys.argv[2:], sys.argv[1])))
    main()

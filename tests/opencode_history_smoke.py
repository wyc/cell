"""Synthetic OpenCode session compatibility test. Uses only a disposable home."""

import contextlib
import http.server
import json
import os
import re
import select
from pathlib import Path
import runpy
import subprocess
import tempfile
import termios
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
EXE = Path.home() / ".opencode/bin/opencode"
QUESTION = "Synthetic library question"
ANSWER = "Synthetic library answer"
SEEN = []
SESSIONS = []


class Model(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["content-length"])))
        SEEN.append(req["messages"])
        SESSIONS.append(self.headers.get("x-opencode-session-id"))
        stream = req.get("stream")
        choice = {
            "index": 0,
            "finish_reason": "stop",
            "delta" if stream else "message": dict(role="assistant", content=ANSWER),
        }
        value = json.dumps(
            dict(
                id="chatcmpl-test",
                object="chat.completion.chunk" if stream else "chat.completion",
                created=1770000000,
                model="default",
                choices=[choice],
            )
        )
        content = (f"data: {value}\n\ndata: [DONE]\n\n" if stream else value).encode()
        self.send_response(200)
        self.send_header(
            "Content-Type", "text/event-stream" if stream else "application/json"
        )
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)


def check_screen(work, env, command, screen, *, picker):
    """Exercise the real terminal picker without printing terminal output."""
    master, slave = os.openpty()
    termios.tcsetwinsize(slave, (40, 120))

    def wait_for(label, *needles):
        deadline = time.monotonic() + 10
        buf = bytearray()
        while time.monotonic() < deadline and len(buf) < 4 * 1024 * 1024:
            if select.select([master], [], [], 0.2)[0]:
                chunk = os.read(master, 65536)
                if not chunk:
                    break
                buf.extend(screen.feed(chunk))
                plain = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", buf)
                if all(
                    n.replace(b" ", b"") in plain.replace(b" ", b"") for n in needles
                ):
                    return
        raise AssertionError(f"OpenCode picker failed at {label}")

    try:
        with subprocess.Popen(
            command,
            cwd=work,
            env={**env, "TERM": "xterm-256color"},
            stdin=slave,
            stdout=slave,
            stderr=slave,
            start_new_session=True,
        ) as child:
            try:
                if picker:
                    wait_for("home screen", b"commands")
                    os.write(master, b"\x18")
                    time.sleep(0.15)
                    os.write(master, b"l")
                    wait_for("session titles", b"Synthetic title", b"Other title")
                    os.write(master, b"Other title")
                    time.sleep(0.35)
                    os.write(master, b"\r")
                    wait_for(
                        "older dialogue", b"[Saved]", b"Other topic", b"Other answer"
                    )
                else:
                    wait_for(
                        "saved dialogue", b"[Saved]", QUESTION.encode(), ANSWER.encode()
                    )
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        child.kill()
    finally:
        os.close(slave)
        os.close(master)


def main():
    with (
        tempfile.TemporaryDirectory(dir=ROOT, prefix=".session-check-") as d,
        http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model) as server,
    ):
        work = Path(d) / "work"
        work.mkdir()
        argv = runpy.run_path(str(ROOT / "templates/runner.py"))["command"](
            65534, 65534, "work", [], "/unused", chat=True
        )
        mode = argv[argv.index("/run/adapter.py", argv.index("--chdir")) + 1]
        assert mode == "resume-terminal" and "/run/resume.json" in argv
        config = json.loads(argv[argv.index("OPENCODE_CONFIG_CONTENT") + 1])
        config.pop("mcp")
        config["providers"]["local"]["settings"]["baseURL"] = (
            f"http://127.0.0.1:{server.server_port}/v1"
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()

        env = dict(
            HOME=d,
            TMPDIR=d,
            PATH="/usr/bin:/bin",
            OPENCODE_CONFIG_CONTENT=json.dumps(config),
            OPENCODE_DISABLE_AUTOUPDATE="1",
            OPENCODE_DISABLE_MODELS_FETCH="1",
        )

        def cli(*args):
            result = subprocess.run(
                [EXE, "--standalone", *args],
                cwd=work,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=40,
                env=env,
            )
            if result.returncode:
                raise SystemExit(
                    f"OpenCode {args[0]} failed (exit {result.returncode}) {result.stderr[-600:]!r}"
                )
            return result.stdout

        assert "2.4.3" in cli("--version").decode()
        cli("run", QUESTION)
        assert SEEN
        rows = json.loads(cli("session", "list", "--format", "json"))
        if not isinstance(rows, list) or len(rows) != 1 or not rows[0].get("id"):
            raise SystemExit("Unexpected session list")
        data = json.loads(cli("session", "export", rows[0]["id"]))
        assert QUESTION in json.dumps(data) and ANSWER in json.dumps(data)
        chat = runpy.run_path(str(ROOT / "bin/cell"))["cell_chat"]
        first = "1" * 32
        second = "2" * 32

        class Workspace:
            def picker_rows(self):
                yield (
                    first,
                    1,
                    "Synthetic title",
                    json.dumps([["user", QUESTION], ["assistant", ANSWER]]).encode(),
                )
                yield (
                    second,
                    2,
                    "Other title",
                    b'[["user","Other topic"],["assistant","Other answer"]]',
                )

        sample, routes = chat.picker(Workspace(), first, [], str(work))
        assert first not in sample.decode() and second not in sample.decode()
        assert any(chat.title_request(dict(messages=m)) for m in SEEN)
        # The real guest has an empty native database on each launch.
        env["HOME"] = str(Path(d) / "second")
        Path(env["HOME"]).mkdir()
        path = Path(d) / "resume.json"
        path.write_bytes(sample)
        adapter = runpy.run_path(str(ROOT / "templates/tool_mcp.py"))
        before = len(SEEN)
        command = [EXE, "--standalone"]
        with contextlib.chdir(work), patch.dict(os.environ, env, clear=True):
            start = adapter["history_command"](command, mode, path, str(work))
        assert start[:-1] == [*command, "--session"]
        sid = start[-1]
        assert len(SEEN) == before, "unexpected inference during import"
        check_screen(work, env, start, adapter["PrivateScreen"](), picker=False)
        print("PASS restored chat opens directly on saved messages in the filtered UI")
        check_screen(work, env, command, adapter["PrivateScreen"](), picker=True)
        assert len(SEEN) == before, "unexpected inference opening the saved thread"
        print(
            "PASS OpenCode terminal picker displays the imported dialogue without inference"
        )
        cli("run", "--session", sid, "Synthetic next")
        request = next(
            messages for messages in SEEN[before:] if QUESTION in json.dumps(messages)
        )
        assert ANSWER in json.dumps(request) and "Synthetic next" in json.dumps(request)
        assert SESSIONS[SEEN.index(request)] == sid
        restored, cid = chat.route(dict(messages=request), sid, routes)
        content = json.dumps(restored)
        assert cid == first and content.count(QUESTION) == content.count(ANSWER) == 1
        assert "[Saved]" not in content and "Other topic" not in content
        other = next(key for key, entry in routes.items() if entry["chat"] == second)
        before = len(SEEN)
        cli("run", "--session", other, "Another turn")
        assert SESSIONS[before] == other
        restored, cid = chat.route(dict(messages=SEEN[before]), other, routes)
        content = json.dumps(restored)
        assert (
            cid == second
            and content.count("Other topic") == 1
            and QUESTION not in content
        )
        before = len(SEEN)
        cli("run", "New thread")
        restored, cid = chat.route(
            dict(messages=SEEN[before]), SESSIONS[before], routes
        )
        assert cid not in (first, second) and chat.PREFIX not in json.dumps(restored)
        print(
            "PASS distinct OpenCode IDs and isolated context for two restored sessions and a new chat"
        )
        print(
            "PASS OpenCode 2.4.3 import, session listing, verified text and continuation without duplicate context"
        )


if __name__ == "__main__":
    main()

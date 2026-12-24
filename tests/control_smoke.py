"""Offline OpenCode integration with a fixed synthetic command, no user data."""

import http.server
import json
import runpy
import socket
import subprocess
import sys
import tempfile
import threading
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
runner = runpy.run_path(str(ROOT / "templates/runner.py"))
argv = runner["command"](65534, 65534, "work", [], "/unused")
config = json.loads(argv[argv.index("OPENCODE_CONFIG_CONTENT") + 1])
observed = []
checks = runpy.run_path(str(ROOT / "bin/cell"))["cell_checks"]
fixture = checks.Fixture(secrets.token_hex(16))

returned = threading.Event()
report_path = f"/home/agent/out/{secrets.token_hex(8)}.md"
instructions_seen = []


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["content-length"])))
        tools = [tool["function"]["name"] for tool in req.get("tools", [])]
        if tools:
            instructions_seen.append(report_path in json.dumps(req["messages"]))
        observed.append(tools)
        print("advertised tools", tools, flush=True)
        stream = req.get("stream")
        kind, raw = fixture.respond(json.dumps(req).encode())
        assert kind in (b"J", b"S")
        if fixture.complete:
            returned.set()
        self.send_response(200)
        self.send_header(
            "Content-Type", "text/event-stream" if stream else "application/json"
        )
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def workspace(listener):
    link, _ = listener.accept()
    with link:
        with link.makefile("rb") as stream:
            assert stream.read(65537) == fixture.command().encode()
        # Never execute a guest command against the operator's filesystem.
        expected = "".join(label + fixture.seed for label in checks.OUTPUTS)
        link.sendall(
            runpy.run_path(str(ROOT / "templates/tool_worker.py"))["execute"](
                "printf " + expected
            )
        )


with (
    tempfile.TemporaryDirectory() as d,
    http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server,
    socket.socket(socket.AF_UNIX) as listener,
):
    # Match the controller's working directory and read-only parent instructions.
    work = Path(d) / "work"
    work.mkdir()
    notes = Path(d) / "AGENTS.md"
    notes.write_text(f"# Workspace\n\n## Requested deliverables\n- `{report_path}`\n")
    notes.chmod(0o444)
    endpoint = str(Path(d) / "socket")
    listener.bind(endpoint)
    listener.listen()
    adapter = Path(d) / "adapter.py"
    adapter.write_text(
        (ROOT / "templates/tool_mcp.py")
        .read_text()
        .replace("/run/link/socket", endpoint)
    )
    config["mcp"]["servers"]["workspace"]["command"] = [
        sys.executable,
        "-I",
        str(adapter),
    ]
    config["providers"]["local"]["settings"]["baseURL"] = (
        f"http://127.0.0.1:{server.server_port}/v1"
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    threading.Thread(target=workspace, args=(listener,), daemon=True).start()
    env = dict(
        PATH="/usr/bin:/bin",
        HOME=d,
        TMPDIR=d,
        OPENCODE_DISABLE_AUTOUPDATE="1",
        OPENCODE_CONFIG_CONTENT=json.dumps(config),
    )
    res = subprocess.run(
        [
            Path.home() / ".opencode/bin/opencode",
            "--standalone",
            "run",
            "Reply briefly.",
        ],
        cwd=work,
        env=env,
        capture_output=True,
        timeout=40,
    )
    assert ("reply" + fixture.seed).encode() in res.stdout + res.stderr
    assert res.returncode == 0 and ["workspace_shell"] in observed
    assert all(set(group) <= {"workspace_shell"} for group in observed)
    assert returned.is_set()
    assert instructions_seen and all(instructions_seen), "Missing parent AGENTS.md"
    print("OpenCode included the requested report path in model instructions")
    print("OpenCode controller tool catalogue and command round trip passed")

"""Fixed, session-private llama.cpp transport for local Qwen. No HTTP proxy or DNS."""

import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import resource
import select
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time

MODEL = "local/qwen"
PROFILE = "local-v1"
LIMIT = 32 * 1024**2


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fingerprint(root):
    files = {
        f.name: digest(f)
        for f in sorted(root.iterdir())
        if f.name not in ("model.gguf", "manifest.json")
    }
    if "llama-server" not in files:
        raise ValueError("Missing llama-server")
    return dict(
        model=MODEL,
        profile=PROFILE,
        weights=digest(root / "model.gguf"),
        runtime=hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(),
        requests=500,
    )


def policy(home, *, verify=False):
    root = home / "local"
    if not root.is_dir():
        raise ValueError(
            "Local Qwen is not installed. See setup-host.sh --help for model options."
        )
    for path in (home, root, *root.iterdir()):
        st = path.lstat()
        if (
            st.st_uid
            or st.st_mode & 0o022
            or not (
                stat.S_ISDIR(st.st_mode)
                if path in (home, root)
                else stat.S_ISREG(st.st_mode)
            )
        ):
            raise ValueError("Unsafe local runtime permissions")
    rules = json.loads((root / "manifest.json").read_bytes())
    if (
        rules.get("model") != MODEL
        or rules.get("profile") != PROFILE
        or rules.get("requests") != 500
    ):
        raise ValueError("Invalid offline model policy")
    if verify and rules != fingerprint(root):
        raise ValueError("Local runtime or model changed")
    return rules


def command(root, folder, platform):
    sock = str(folder / "model.sock")
    if platform == "darwin":
        # Only the serving socket may be created. No outbound IP or TCP listeners.
        profile = (
            '(version 1)(allow default)(deny network-outbound (remote ip "*:*"))(deny network-bind (local ip "*:*"))(deny file-write*)(allow file-write* (literal "/dev/null") (literal '
            + json.dumps(sock)
            + "))"
        )
        profile += '(deny network-outbound (literal "/private/var/run/mDNSResponder"))'
        for private in ("keys", "cells", "home", "archive", "logs", "lima"):
            profile += (
                "(deny file-read-data (subpath "
                + json.dumps(str(root.parent / private))
                + "))"
            )
        prefix = ["/usr/bin/sandbox-exec", "-p", profile]
    elif platform == "linux":
        prefix = [
            "/usr/bin/bwrap",
            "--die-with-parent",
            "--unshare-net",
            "--unshare-pid",
            "--unshare-ipc",
            "--ro-bind",
            "/usr",
            "/usr",
            "--proc",
            "/proc",
            "--dev",
            "/dev",
            "--tmpfs",
            "/tmp",
        ]
        for path in (
            "/lib",
            "/lib64",
            "/etc/ld.so.cache",
            "/sys",
        ):
            if Path(path).exists():
                prefix += ["--ro-bind", path, path]
        for device in [
            Path("/dev/dri"),
            Path("/dev/kfd"),
            *Path("/dev").glob("nvidia*"),
        ]:
            if not device.exists():
                continue
            prefix += ["--dev-bind", str(device), str(device)]
        prefix += [
            "--ro-bind",
            str(root),
            str(root),
            "--bind",
            str(folder),
            str(folder),
            "--chdir",
            str(folder),
        ]
    else:
        raise ValueError("Unsupported local platform")
    return [
        *prefix,
        str(root / "llama-server"),
        "-m",
        str(root / "model.gguf"),
        "--host",
        sock,
        "--alias",
        "default",
        "--offline",
        "--no-webui",
        "--no-slots",
        "--no-mmproj",
        "--log-disable",
        "--jinja",
        "--reasoning",
        "off",
        "--parallel",
        "1",
        "--ctx-size",
        "32768",
        "--cache-ram",
        "0",
    ]


class Connection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(str(self.path))


def complete(path, req):
    # Use just one non-streaming upstream response. Validate it before emitting
    # even the first tool delta to the controller.
    limit = req.get("max_completion_tokens", req.get("max_tokens", 8192))
    if type(limit) is not int or limit <= 0 or req.get("n", 1) != 1:
        raise ValueError("Invalid generation limit")
    body = {
        k: req[k]
        for k in ("messages", "tools", "tool_choice", "temperature", "top_p", "stop")
        if k in req
    }
    body.update(
        model="default", stream=False, max_tokens=min(limit, 8192), cache_prompt=False
    )
    with contextlib.closing(Connection(path, 540)) as conn:
        conn.request(
            "POST",
            "/v1/chat/completions",
            json.dumps(body, allow_nan=False).encode(),
            {"Content-Type": "application/json"},
        )
        reply = conn.getresponse()
        if reply.status != 200:
            raise ValueError("Local completion failed")
        raw = reply.read(LIMIT + 1)
        if len(raw) > LIMIT or reply.length:
            raise ValueError("Invalid local response size")
        return json.loads(raw)


def normalize(response, request):
    choices = response.get("choices")
    if not isinstance(choices, list) or len(choices) != 1:
        raise ValueError("Expected one local response")
    choice = choices[0]
    msg = choice.get("message", {})
    reason = choice.get("finish_reason")
    calls = msg.get("tool_calls", [])
    text = msg.get("content")
    if (
        msg.get("role") != "assistant"
        or reason not in ("stop", "tool_calls", "length")
        or (text is not None and not isinstance(text, str))
        or not isinstance(calls, list)
        or (bool(calls) != (reason == "tool_calls"))
        or not (calls or text)
    ):
        raise ValueError("Incomplete local response")
    output = dict(role="assistant", content=text)
    if calls:
        if not request.get("tools") or len(calls) > 16:
            raise ValueError("Unexpected local tool")
        output["tool_calls"] = []
        seen = set()
        for i, call in enumerate(calls):
            fn = call.get("function", {})
            ident = call.get("id")
            args = fn.get("arguments")
            if (
                not isinstance(ident, str)
                or not 0 < len(ident) <= 256
                or ident in seen
                or call.get("type") != "function"
                or fn.get("name") != "workspace_shell"
                or not isinstance(args, str)
                or not isinstance(json.loads(args), dict)
            ):
                raise ValueError("Invalid local tool")
            seen.add(ident)
            item = dict(
                id=ident,
                type="function",
                function=dict(name="workspace_shell", arguments=args),
            )
            if request.get("stream"):
                item["index"] = i
            output["tool_calls"].append(item)
    frame = dict(
        model="default", object="chat.completion", id="local", created=int(time.time())
    )
    last = dict(index=0, finish_reason=reason)
    usage = (
        {"usage": response["usage"]} if isinstance(response.get("usage"), dict) else {}
    )
    if request.get("stream"):
        return [
            dict(frame, choices=[dict(index=0, delta=output, finish_reason=None)]),
            dict(frame, choices=[dict(last, delta={})], **usage),
        ]
    return dict(frame, choices=[dict(last, message=output)], **usage)


def serve(root, folder):
    # The parent exclusively owns stdin. EOF also tears down an orphaned model.
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    env = dict(HOME=str(folder), TMPDIR=str(folder), PATH="/usr/bin:/bin")
    with subprocess.Popen(
        command(root, folder, sys.platform),
        cwd=folder,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    ) as proc:
        try:
            deadline = time.monotonic() + 180
            while proc.poll() is None and time.monotonic() < deadline:
                if select.select([sys.stdin], [], [], 0.2)[0]:
                    return
                try:
                    with contextlib.closing(Connection(folder / "model.sock", 2)) as c:
                        c.request("GET", "/health")
                        if c.getresponse().status == 200:
                            break
                except (FileNotFoundError, ConnectionRefusedError, TimeoutError):
                    continue
            else:
                raise ValueError("local model unavailable")
            print("ready", folder.name, flush=True)
            while (
                proc.poll() is None and not select.select([sys.stdin], [], [], 0.5)[0]
            ):
                pass
        finally:
            proc.kill()


def serve_session(root):
    # Own the directory here so launcher EOF reaps both the model and its files.
    with tempfile.TemporaryDirectory(prefix="cell-", dir="/tmp") as folder:
        serve(root, Path(folder).resolve())


@contextlib.contextmanager
def server(root):
    proc = subprocess.Popen(
        [sys.executable, "-IB", __file__, str(root)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    folder = None
    with proc.stdout:
        try:
            line = (
                proc.stdout.readline(128)
                if select.select([proc.stdout], [], [], 190)[0]
                else b""
            )
            match = re.fullmatch(rb"ready (cell-[a-zA-Z0-9_]{6,64})\n", line)
            if not match:
                raise ValueError(
                    "Local Qwen failed to start. Check the runtime with cell model ls --test."
                )
            folder = Path("/tmp").resolve() / match[1].decode("ascii")
            info = folder.lstat()
            if (
                not stat.S_ISDIR(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
            ):
                raise ValueError("Invalid local model directory")
            yield str(folder / "model.sock")
        finally:
            failing = sys.exc_info()[0] is not None
            proc.stdin.close()
            try:
                status = proc.wait(6)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                status = proc.wait(4)
            if status or (folder is not None and os.path.lexists(folder)):
                message = "Local Qwen cleanup unconfirmed."
                if failing:
                    print(message, file=sys.stderr)
                else:
                    raise ValueError(message)


def smoke(root):
    # No tool is executed. Validate both halves of a tool exchange.
    tool = dict(
        type="function",
        function=dict(
            name="workspace_shell",
            description="Run a shell command",
            parameters=dict(
                type="object",
                properties=dict(command=dict(type="string")),
                required=["command"],
            ),
        ),
    )
    messages = [
        dict(
            role="user",
            content="Call workspace_shell once with command 'printf OK'. Then repeat its output exactly.",
        )
    ]
    req = dict(messages=messages, tools=[tool], temperature=0, max_tokens=256)
    with server(root) as path:
        msg = normalize(complete(path, req), req)["choices"][0]["message"]
        calls = msg.get("tool_calls", [])
        if (
            len(calls) != 1
            or json.loads(calls[0]["function"]["arguments"]).get("command")
            != "printf OK"
        ):
            raise ValueError("Local model failed tool selection")
        messages.extend(
            [msg, dict(role="tool", tool_call_id=calls[0]["id"], content="OK")]
        )
        text = normalize(complete(path, req), req)["choices"][0]["message"]["content"]
        if not text or "OK" not in text:
            raise ValueError("Local model failed tool follow-up")
    if Path(path).exists():
        raise ValueError("Local socket cleanup failed")
    print("PASS local Qwen tool call, synthetic result and socket cleanup")


if __name__ == "__main__":
    try:
        serve_session(Path(sys.argv[1]))
    except (ValueError, OSError, http.client.HTTPException):
        sys.exit(1)

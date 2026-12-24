"""Host-selected remote inference. No redirects, provider discovery or fallback."""

import contextlib
import http.client
import ipaddress
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path
from urllib.parse import urlsplit

PROFILE = "remote-v1"
URLS = {
    "openai": "https://api.openai.com/v1/chat/completions",
    "anthropic": "https://api.anthropic.com/v1/messages",
    "openrouter": "https://openrouter.ai/api/v1/chat/completions",
}
NAMES = (*URLS, "tinfoil", "compatible")
LIMIT = 32 * 1024**2
KDS_DELAYS = {87: 60, 88: 300, 89: 900, 90: 3600}


class ProviderError(ValueError):
    """Only bounded categories may cross the broker or reach inspect."""

    def __init__(self, code):
        self.code = (
            code
            if code in range(30, 40) or code in range(91, 112) or code in KDS_DELAYS
            else 31
        )
        super().__init__("Remote inference failed")


def remote(name):
    return isinstance(name, str) and name.partition("/")[0] in NAMES and "/" in name


def endpoint(url):
    if not isinstance(url, str) or not re.fullmatch(
        r"https://[a-zA-Z0-9.-]+(?::[1-9][0-9]{0,4})?/[A-Za-z0-9_./-]+", url
    ):
        raise ValueError("Expected an HTTPS inference endpoint")
    target = urlsplit(url)
    if (
        not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,}", target.hostname or "")
        or ".." in target.path
        or target.hostname.endswith(".localhost")
    ):
        raise ValueError("Invalid inference hostname or path")
    if target.port is not None and not 1 <= target.port <= 65535:
        raise ValueError("Invalid port")
    return target


def rules(name, aliases):
    vendor, _, model = name.partition("/")
    if (
        vendor not in NAMES
        or not 0 < len(model) <= 200
        or not all(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", part)
            for part in model.split("/")
        )
    ):
        raise ValueError("Invalid provider/model selection")
    route = None
    url = URLS.get(vendor)
    if vendor in ("openrouter", "compatible"):
        route, _, model = model.partition("/")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}", route) or not model:
            raise ValueError("Missing route or upstream model")
        if vendor == "compatible":
            url = aliases.get(route)
            if not endpoint(url).path.endswith("/chat/completions"):
                raise ValueError("Expected a Chat Completions endpoint")
        elif model.count("/") != 1 or model == "openrouter/auto":
            raise ValueError("Choose openrouter/PROVIDER/OWNER/MODEL")
    elif "/" in model:
        raise ValueError("Expected provider/model")
    return dict(
        model=name,
        profile=PROFILE,
        provider=vendor,
        upstream=model,
        route=route,
        endpoint=url,
        requests=500,
    )


def policy(home, name):
    aliases = {}
    if name.startswith("compatible/"):
        path = home / "providers.json"
        for p in (home, path):
            if p.is_symlink() or p.stat().st_uid != 0 or p.stat().st_mode & 0o022:
                raise ValueError("Administrator-owned provider mapping required")
        if not path.is_file() or path.stat().st_size > 65536:
            raise ValueError("Invalid provider mapping")
        aliases = json.loads(path.read_bytes())
        if not isinstance(aliases, dict):
            raise ValueError("Invalid provider mapping")
    return rules(name, aliases)


def public_connection(address, timeout, source_address=None):
    """Resolve once, verify the entire set and dial only those numeric addresses."""
    if source_address is not None:
        raise ProviderError(95)
    records = socket.getaddrinfo(*address, type=socket.SOCK_STREAM)
    for family, _, _, _, peer in records:
        ip = ipaddress.ip_address(peer[0])
        if (
            family not in (socket.AF_INET, socket.AF_INET6)
            or not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or (
                ip.version == 6
                and (
                    ip not in ipaddress.ip_network("2000::/3")
                    or ip.sixtofour is not None
                    or ip.teredo is not None
                    or ip.scope_id
                )
            )
        ):
            raise ProviderError(95)
    error = OSError("No destination")
    for family, kind, proto, _, peer in records:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(min(timeout, 15))
            sock.connect(peer)
            sock.settimeout(timeout)
            return sock
        except OSError as exc:
            sock.close()
            error = exc
    raise error


def post(url, headers, body):
    target = endpoint(url)
    conn = http.client.HTTPSConnection(
        target.hostname, target.port, timeout=540, context=ssl.create_default_context()
    )
    # Preserve TLS hostname verification and SNI in HTTPSConnection.
    conn._create_connection = public_connection
    try:
        conn.request(
            "POST",
            target.path,
            json.dumps(body, allow_nan=False).encode(),
            {"Content-Type": "application/json", **headers},
        )
        response = conn.getresponse()
        if 300 <= response.status < 400:
            raise ProviderError(95)
        if response.status != 200:
            codes = {401: 35, 403: 35, 429: 34, 408: 33, 504: 33, 413: 99}
            fallback = {4: 96, 5: 97}.get(response.status // 100, 31)
            raise ProviderError(codes.get(response.status, fallback))
        try:
            raw = response.read(LIMIT + 1)
        except (http.client.IncompleteRead, ConnectionResetError):
            raise ProviderError(98) from None
        if len(raw) > LIMIT:
            raise ProviderError(100)
        if response.length:
            raise ProviderError(98)
        return json.loads(raw)
    except TimeoutError:
        raise ProviderError(33) from None
    except (OSError, http.client.HTTPException):
        raise ProviderError(36) from None
    finally:
        conn.close()


def text(message):
    content = message.get("content")
    if isinstance(content, list):
        if not all(
            isinstance(p, dict)
            and p.get("type") == "text"
            and isinstance(p.get("text"), str)
            for p in content
        ):
            raise ValueError("Only text input is supported")
        return "".join(p["text"] for p in content)
    if content is not None and not isinstance(content, str):
        raise ValueError("Invalid message")
    return content or ""


def messages(req):
    clean = []
    for m in req["messages"]:
        role = m["role"]
        if role not in ("system", "user", "assistant", "tool"):
            raise ValueError("Invalid chat message")
        item = dict(role=role, content=text(m))
        if role == "tool":
            item["tool_call_id"] = m["tool_call_id"]
        if role == "assistant" and m.get("tool_calls"):
            item["tool_calls"] = []
            for call in m["tool_calls"]:
                fn = call["function"]
                if (
                    call["type"] != "function"
                    or fn["name"] != "workspace_shell"
                    or not isinstance(json.loads(fn["arguments"]), dict)
                ):
                    raise ValueError("Unexpected tool history")
                item["tool_calls"].append(
                    dict(
                        id=call["id"],
                        type="function",
                        function=dict(
                            name="workspace_shell", arguments=fn["arguments"]
                        ),
                    )
                )
        clean.append(item)
    return clean


def anthropic(body):
    system = []
    turns = []
    for m in body.pop("messages"):
        role = m["role"]
        if role == "system":
            if turns:
                raise ValueError("Late system instruction")
            system.append(m["content"])
            continue
        if role == "tool":
            blocks = [
                dict(
                    type="tool_result",
                    tool_use_id=m["tool_call_id"],
                    content=m["content"],
                )
            ]
            role = "user"
        else:
            blocks = [dict(type="text", text=m["content"])] if m["content"] else []
            for tc in m.get("tool_calls", []):
                fn = tc["function"]
                blocks.append(
                    dict(
                        type="tool_use",
                        id=tc["id"],
                        name=fn["name"],
                        input=json.loads(fn["arguments"]),
                    )
                )
        if turns and turns[-1]["role"] == role:
            turns[-1]["content"].extend(blocks)
        else:
            turns.append(dict(role=role, content=blocks))
    body["messages"] = turns
    if system:
        body["system"] = "\n\n".join(system)
    if "tools" in body:
        body["tools"] = [
            dict(
                name=f["name"],
                description=f.get("description", ""),
                input_schema=f["parameters"],
            )
            for f in (t["function"] for t in body["tools"])
        ]
        if "tool_choice" in body:
            body["tool_choice"] = {
                "type": {"required": "any", "auto": "auto", "none": "none"}[
                    body["tool_choice"]
                ]
            }
    return body


def from_anthropic(data):
    msg = dict(role="assistant", content="")
    for block in data["content"]:
        if block["type"] == "text":
            msg["content"] += block["text"]
        elif block["type"] == "tool_use":
            msg.setdefault("tool_calls", []).append(
                dict(
                    type="function",
                    id=block["id"],
                    function=dict(
                        name=block["name"],
                        arguments=json.dumps(block["input"], allow_nan=False),
                    ),
                )
            )
        else:
            raise ValueError("Unsupported content block")
    reason = {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "tool_use": "tool_calls",
        "max_tokens": "length",
    }[data["stop_reason"]]
    reply = dict(choices=[dict(index=0, message=msg, finish_reason=reason)])
    u = data.get("usage")
    if isinstance(u, dict):
        parts = [
            u.get("input_tokens"),
            u.get("cache_read_input_tokens", 0),
            u.get("cache_creation_input_tokens", 0),
            u.get("output_tokens"),
        ]
        if all(type(n) is int and 0 <= n <= 100_000_000 for n in parts):
            reply["usage"] = dict(
                prompt_tokens=sum(parts[:3]),
                completion_tokens=parts[3],
                total_tokens=sum(parts),
                prompt_tokens_details={"cached_tokens": parts[1]},
            )
    return reply


def tinfoil_factory():
    from importlib.metadata import version

    try:
        if version("tinfoil") == "0.16.1":
            from tinfoil import create_client

            version("openai")
            return create_client
    except ImportError:
        pass
    raise ValueError("Install Tinfoil support with setup-host.sh --tinfoil")


def tinfoil(key, body):
    # Use the verified SDK transport only. No plain HTTPS alternative.
    client = tinfoil_factory()(api_key=key)
    try:
        return client.chat.completions.create(**body).model_dump(exclude_none=True)
    finally:
        client.close()


def complete(p, req, key):
    vendor = p["provider"]
    if (
        p != rules(p["model"], {p["route"]: p["endpoint"]})
        or not key
        or not key.isascii()
        or not key.isprintable()
    ):
        raise ValueError("Invalid provider route")
    n = req.get("max_completion_tokens", req.get("max_tokens", 8192))
    if type(n) is not int or n <= 0 or req.get("n", 1) != 1:
        raise ValueError("Invalid provider limit")
    body = dict(model=p["upstream"], messages=messages(req), stream=False)
    body["max_completion_tokens" if vendor == "openai" else "max_tokens"] = min(
        n, 16384
    )
    if req.get("tools"):
        tools = []
        for t in req["tools"]:
            f = t["function"]
            if t["type"] != "function" or f["name"] != "workspace_shell":
                raise ValueError("Unsupported tool")
            tools.append(
                dict(
                    type="function",
                    function={
                        k: f[k] for k in ("name", "description", "parameters") if k in f
                    },
                )
            )
        body["tools"] = tools
        if "tool_choice" in req:
            if req["tool_choice"] not in ("none", "auto", "required"):
                raise ValueError("Unsupported tool choice")
            body["tool_choice"] = req["tool_choice"]
    if vendor == "anthropic":
        return from_anthropic(
            post(
                p["endpoint"],
                {"x-api-key": key, "anthropic-version": "2023-06-01"},
                anthropic(body),
            )
        )
    if vendor == "tinfoil":
        return tinfoil(key, body)
    if vendor == "openrouter":
        body["provider"] = dict(
            only=[p["route"]], allow_fallbacks=False, require_parameters=True
        )
    elif vendor == "openai":
        body["store"] = False
    return post(p["endpoint"], {"Authorization": "Bearer " + key}, body)


def event_kind(policy):
    return {"local-v1": "local", PROFILE: "remote"}.get((policy or {}).get("profile"))


def api_variable(p):
    source = p["provider"]
    if source == "compatible":
        source += "_" + p["route"]
    return "CELL_" + source.upper().replace("-", "_") + "_API_KEY"


def read_frame(stream, maximum):
    head = stream.read(4)
    if not head:
        return None
    length = int.from_bytes(head, "big")
    if len(head) != 4 or not 0 < length <= maximum:
        raise ValueError("Invalid inference frame")
    data = stream.read(length)
    if len(data) != length:
        raise ValueError("Truncated inference frame")
    return data


def frame(data):
    return len(data).to_bytes(4, "big") + data


PROGRESS = {
    b"A": "attestation",
    b"G": "generation",
    b"R": "receipt",
    b"V": "verification",
}


@contextlib.contextmanager
def progress_pipe(out):
    # Only these four stage identifiers can precede a terminal reply. Neither
    # stderr nor arbitrary strings from the worker cross the broker boundary.
    reader, writer = os.pipe()

    def forward():
        with os.fdopen(reader, "rb", buffering=0) as pipe:
            for _ in range(4):
                code = pipe.read(1)
                if code not in PROGRESS:
                    return
                try:
                    out.write(frame(b"P" + code))
                    out.flush()
                except OSError:
                    return

    thread = threading.Thread(target=forward, daemon=True)
    thread.start()
    try:
        yield writer
    finally:
        os.close(writer)
        thread.join()


def exchange(fd, data, progress=None):
    with socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(610)
        try:
            sock.sendall(frame(data))
            with sock.makefile("rb") as source:
                for _ in range(5):
                    value = read_frame(source, 128 * 1024**2)
                    if not value or value[:1] != b"P":
                        break
                    if value[1:] not in PROGRESS:
                        raise ValueError("Invalid inference stage")
                    if progress:
                        progress(PROGRESS[value[1:]])
            if not value or value[:1] not in (b"Y", b"N"):
                raise ValueError("Missing inference reply")
        except (OSError, ValueError):
            # A late response must never be consumed by the next turn.
            sock.shutdown(socket.SHUT_RDWR)
            raise
        if value[:1] == b"N":
            raise ProviderError(value[1] if len(value) == 2 else 31)
        return value[1:]


def renew_evidence(worker, policy):
    return subprocess.run(
        ["node", worker, "--renew"],
        input=json.dumps(policy, allow_nan=False).encode(),
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=90,
        check=True,
    ).stdout


def reject_proxy():
    if any(
        key.lower() in ("all_proxy", "http_proxy", "https_proxy", "node_use_env_proxy")
        and value
        for key, value in os.environ.items()
    ):
        raise ProviderError(95)


@contextlib.contextmanager
def broker_channel(policy, worker, *, home=None, renewal=None):
    """One broker process group, with a separate launcher-only liveness pipe."""
    reject_proxy()
    if renewal is not None and policy.get("profile") != "locked-v2":
        raise ValueError("Unexpected renewal channel")
    prefix = []
    if home is not None:
        import cell_assurance

        prefix = ["/usr/bin/sandbox-exec", "-p", cell_assurance.broker_profile(home)]
    with contextlib.ExitStack() as stack:
        channel, child = socket.socketpair()
        stack.enter_context(channel)
        stack.enter_context(child)
        owner, watch = socket.socketpair()
        stack.enter_context(owner)
        stack.enter_context(watch)
        inherited = (watch.fileno(),)
        if renewal is not None:
            inherited += (renewal.fileno(),)
        proc = subprocess.Popen(
            [
                *prefix,
                sys.executable,
                "-IB",
                __file__,
                str(worker),
                *map(str, inherited),
            ],
            stdin=child,
            stdout=child,
            stderr=subprocess.DEVNULL,
            env={"PATH": os.environ["PATH"]},
            start_new_session=True,
            pass_fds=inherited,
        )
        try:
            watch.close()
            child.close()
            channel.settimeout(5)
            channel.sendall(frame(json.dumps(policy, allow_nan=False).encode()))
            if channel.recv(1) != b"R":
                raise ValueError("Provider broker failed to initialize")
            channel.setblocking(True)
            yield channel.fileno()
        finally:
            owner.close()
            channel.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=3)


def watch_owner(fd):
    # This end is inherited only by the broker. A live gateway or a blocked
    # provider request cannot hold the lease when the launcher vanishes.
    try:
        with socket.socket(fileno=fd) as watch:
            watch.recv(1)
    finally:
        os.killpg(os.getpid(), signal.SIGTERM)


def renewal_loop(channel, worker, policy):
    # The second stream has no policy handshake or inference command. Its
    # route comes exclusively from the launcher on the primary stream.
    with channel, channel.makefile("rb") as source, channel.makefile("wb") as out:
        serve(source, out, worker, policy, renewal_only=True)


def broker(source, out, worker, *, acknowledge=False, renewal=None):
    # No URL, executable, or protocol selection from the guest. Bind the
    # network side to the launcher's policy before accepting gateway traffic.
    policy = json.loads(read_frame(source, 1024**2))
    if renewal is not None:
        if policy.get("profile") != "locked-v2":
            raise ValueError("Unexpected renewal channel")
        threading.Thread(
            target=renewal_loop, args=(renewal, worker, policy), daemon=True
        ).start()
    if acknowledge:
        out.write(b"R")
        out.flush()
    serve(source, out, worker, policy)


def serve(source, out, worker, policy, *, renewal_only=False):
    while (
        raw := read_frame(source, (2 if renewal_only else 32) * 1024**2)
    ) is not None:
        try:
            reject_proxy()
            call = json.loads(raw)
            if call["policy"] != policy or (renewal_only and "renew" not in call):
                raise ProviderError(95)
            if "renew" in call:
                if (
                    policy["profile"] != "locked-v2"
                    or call["renew"] is not True
                    or set(call) != {"policy", "renew"}
                ):
                    raise ProviderError(95)
                value = renew_evidence(worker, policy)
            elif call["request"]["model"] != policy["model"]:
                raise ProviderError(95)
            elif policy["profile"] == PROFILE:
                if (
                    set(call) != {"policy", "request", "key"}
                    or policy["provider"] == "tinfoil"
                ):
                    raise ProviderError(95)
                value = json.dumps(
                    complete(policy, call["request"], call["key"]), allow_nan=False
                ).encode()
            elif policy["profile"] == "locked-v2":
                if set(call) - {"policy", "request", "key", "markers", "cached"}:
                    raise ProviderError(95)
                with progress_pipe(out) as progress_fd:
                    value = subprocess.run(
                        ["node", worker, "--progress-fd", str(progress_fd)],
                        input=raw,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                        pass_fds=(progress_fd,),
                        timeout=600,
                        check=True,
                    ).stdout
            else:
                raise ProviderError(95)
            reply = b"Y" + value
        except Exception as exc:
            # Raw SDK exceptions can contain data or credentials.
            code = 31
            if isinstance(exc, ProviderError):
                code = exc.code
            elif isinstance(exc, subprocess.CalledProcessError):
                code = ProviderError(exc.returncode).code
            elif isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
                code = 33
            reply = b"N" + bytes([code])
        out.write(frame(reply))
        out.flush()


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4) or os.getpgrp() != os.getpid():
        raise SystemExit(1)
    threading.Thread(target=watch_owner, args=(int(sys.argv[2]),), daemon=True).start()
    extra = socket.socket(fileno=int(sys.argv[3])) if len(sys.argv) == 4 else None
    try:
        broker(
            sys.stdin.buffer,
            sys.stdout.buffer,
            Path(sys.argv[1]),
            acknowledge=True,
            renewal=extra,
        )
    finally:
        # A lost primary stream must also stop any concurrent Node verifier,
        # even when it races the owner pipe during launcher teardown.
        if extra is not None:
            os.killpg(os.getpid(), signal.SIGTERM)

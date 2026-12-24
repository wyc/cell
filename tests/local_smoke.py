"""Opt-in real GGUF smoke test in a temporary installation. No VM or provider."""

import asyncio
import json
from pathlib import Path
import runpy
import ssl
import sys
import tempfile
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(BASE / "bin/cell"))
setup = runpy.run_path(str(BASE / "scripts/stage-local.py"))
if sys.platform == "darwin" and len(sys.argv) == 1:
    model, server = setup["mac_paths"](Path.home())
    expected = setup["QWEN"]
elif len(sys.argv) == 3:
    model, server = map(Path, sys.argv[1:])
    expected = None
else:
    sys.exit("Supply a Qwen GGUF and llama-server path")
if sys.platform == "linux":
    cli["cell_linux"].isolate()
forward = runpy.run_path(str(BASE / "templates/runner.py"))["forward"]
if sys.platform == "linux":
    # This test plays the guest relay. Its client socket must originate in the
    # VM network, just like the stopped-disk diagnostic's TLS probe.
    from types import SimpleNamespace

    async def open_private_connection(address, port, **kw):
        if address != "127.0.0.1":
            raise ValueError("Expected the isolated gateway")
        sock = cli["cell_checks"].connect(port)
        sock.setblocking(False)
        return await asyncio.open_connection(sock=sock, **kw)

    forward.__globals__["asyncio"] = SimpleNamespace(
        open_connection=open_private_connection
    )

with tempfile.TemporaryDirectory(dir="/tmp") as d:
    home = Path(d).resolve()
    print("Checking Qwen and staging a temporary copy…", flush=True)
    setup["stage"](home, model, server, expected)
    rules = json.loads((home / "local/manifest.json").read_bytes())
    cli["cell_local"].smoke(home / "local")
    keys = home / "keys"
    keys.mkdir()
    (keys / "markers").touch()
    (home / "logs").mkdir()
    root = home / "cells/pilot"
    root.mkdir(parents=True)
    port = cli["port"](set())
    with patch.dict(cli["gateway"].__wrapped__.__globals__, HOME=home, KEYS=keys):
        with cli["gateway"](
            root,
            dict(port=port, generation="g"),
            rules,
            workspace=None,
            run_id="a" * 32,
            private=True,
            history=None,
            mode="incognito",
            require_response=True,
        ) as (token, pem):
            ctx = ssl.create_default_context(cadata=pem)
            for stream in [False, True]:
                request = dict(
                    model="default",
                    messages=[dict(role="user", content="Answer just OK.")],
                    max_tokens=32,
                    stream=stream,
                )
                kind, raw = asyncio.run(
                    forward(
                        port,
                        token,
                        ctx,
                        json.dumps(request).encode(),
                        address="127.0.0.1",
                    )
                )
                assert kind == (b"S" if stream else b"J") and b"OK" in raw
                assert b"qwen" not in raw.lower() and b"llama" not in raw.lower()
    assert not list(root.iterdir()) and not list((home / "logs").iterdir())
    print("PASS staged local model, TLS gateway, JSON, stream, private teardown")

"""Real loopback gateways, synthetic turns and independent per-session TLS pins."""

import asyncio
import contextlib
import json
from pathlib import Path
import runpy
import socket
import ssl
import tempfile

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
forward = runpy.run_path(str(ROOT / "templates/runner.py"))["forward"]
cell_checks = cli["cell_checks"]


async def exercise(port, token, ca, seed, channel=None):
    async def send(body):
        return await forward(
            port,
            token,
            ssl.create_default_context(cadata=ca),
            body,
            address="127.0.0.1",
        )

    assert await send(None) == (b"R", b"")
    request = dict(
        model="default",
        tools=[dict(function=dict(name="workspace_shell"))],
        messages=[dict(role="user", content="hi")],
    )
    kind, body = await send(json.dumps(request).encode())
    assert kind == b"J" and b"workspace_shell" in body
    request["messages"].append(
        dict(role="tool", content="".join(k + seed for k in cell_checks.OUTPUTS))
    )
    if channel:
        waiting = asyncio.create_task(send(json.dumps(request).encode()))
        assert await asyncio.to_thread(channel.recv, 1) == b"X"
        assert not waiting.done()
        waiting.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await waiting
        return
    kind, body = await send(json.dumps(request).encode())
    assert kind == b"J" and ("reply" + seed).encode() in body


with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
    seeds = ["a" * 32, "b" * 32]
    pair = []
    for i, seed in enumerate(seeds):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        conn = stack.enter_context(
            cli["gateway"](
                Path(tmp),
                dict(port=port, generation=seed),
                None,
                workspace=None,
                run_id=seed,
                private=True,
                history=None,
                mode="incognito",
                fixture=dict(seed=seed, peer=seeds[1 - i]),
            )
        )
        pair.append((port, *conn[:2]))
    cell_checks.check_pair(*pair)

    async def run():
        await asyncio.gather(
            *(exercise(*endpoint, seed) for endpoint, seed in zip(pair, seeds))
        )

    asyncio.run(run())
    assert not list(Path(tmp).iterdir())
print(
    "Independent offline gateways, crossed credentials and parallel synthetic turns passed"
)


with (
    tempfile.TemporaryDirectory() as tmp,
    cli["gateway"](
        Path(tmp),
        dict(port=port, generation=seed),
        None,
        workspace=None,
        run_id=seed,
        private=True,
        history=None,
        mode="incognito",
        fixture=dict(seed=seed, interrupt=True),
    ) as (token, ca, channel),
):
    asyncio.run(exercise(port, token, ca, seed, channel))
print("Gateway acknowledged tool writes and held the turn for interruption")

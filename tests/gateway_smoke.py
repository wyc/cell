"""In-process inference smoke test using only paired sockets and synthetic data."""

import asyncio
import json
import runpy
import socket
import ssl
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


async def exercise(home):
    runner = runpy.run_path(str(ROOT / "templates/runner.py"))
    services = []
    for name in ("a", "b", "c"):
        path = home / name
        policy = runpy.run_path(str(ROOT / "egress-policy.py"))
        path.mkdir()
        context, pem = policy["session_ca"]()
        client = ssl.create_default_context(cadata=pem)
        token = name * 64

        def fake_model(body):
            request = json.loads(body)
            assert request["model"] == "default"
            if request.get("stream") is False:
                return b"J", b'{"choices":[{"message":{"content":"READY"}}]}'
            return (
                b"S",
                b'data: {"choices":[{"delta":{"content":"READY"}}]}\n\ndata: [DONE]\n\n',
            )

        policy["turn"].__globals__.update(
            STATE=dict(
                root=str(path),
                token=token,
                policy={"requests": 100 if name == "c" else 1},
                retention="full",
                run_id=name * 32,
            ),
            turn=fake_model,
        )
        services.append((policy["Gateway"](), context, client, token))

    async def call(index, user, body):
        service, context, client, _ = services[index]
        server_sock, client_sock = socket.socketpair()
        loop = asyncio.get_running_loop()
        incoming = asyncio.StreamReader()
        proto = asyncio.StreamReaderProtocol(incoming, service.handle)
        server = asyncio.create_task(
            loop.connect_accepted_socket(lambda: proto, server_sock, ssl=context)
        )
        original = asyncio.open_connection

        async def open_pair(address, port, **kwargs):
            return await original(sock=client_sock, **kwargs)

        with patch("asyncio.open_connection", open_pair):
            try:
                return await runner["forward"](12345, services[user][3], client, body)
            finally:
                transport, _ = await server
                transport.close()

    for n in range(2):
        assert await call(n, n, None) == (b"R", b"")
        assert services[n][0].snapshot()["preflight"] and services[n][0].calls == 0
        kind, data = await call(n, n, b"")
        assert kind == b"J" and json.loads(data)["data"][0]["id"] == "default"
        try:
            await call(n, 1 - n, b"")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        else:
            raise AssertionError("crossed credentials accepted")
        kind, data = await call(n, n, b'{"model":"default"}')
        assert kind == b"S" and b"[DONE]" in data
        kind, data = await call(n, n, b'{"model":"default"}')
        assert (kind, data) == (b"Q", b""), "missing quota pause"
        assert services[n][0].calls == 1
    for _ in range(50):
        with patch("builtins.print"):
            await runner["probe_inference"](lambda body: call(2, 2, body))
    assert services[2][0].finish() == {"calls": 100, "verified": 100}
    print(
        "TLS, model listing, crossed credentials, 100 synthetic JSON and streaming turns and quota passed"
    )


with tempfile.TemporaryDirectory(dir=ROOT) as folder:
    asyncio.run(asyncio.wait_for(exercise(Path(folder)), 30))

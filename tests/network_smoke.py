"""Check the real macOS host profile against temporary loopback listeners."""

import contextlib
import socket
from types import SimpleNamespace
from pathlib import Path
import runpy
from unittest.mock import patch

cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/cell"))
import cell_network  # noqa: E402

cell_network.check_profile(cli["vm_profile"])
try:
    cell_network.check_profile(lambda *args: "(version 1)(allow default)")
except ValueError:
    pass
else:
    raise AssertionError("permissive network profile passed")
print("Host network profile and permissive negative control passed")

# Exercise the witness through both lifecycle edges without booting a VM.


def route(blocked, unexpected=False):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]

    def connect(token):
        with socket.create_connection(("127.0.0.1", port), timeout=3) as conn:
            conn.sendall(token)
            assert conn.makefile("rb").read(32) == (b"" if unexpected else token[::-1])

    @contextlib.contextmanager
    def session(root, c, block_gateway):
        assert block_gateway == blocked
        yield
        if unexpected:
            connect(b"x" * 32)

    def guest(*args, **kwargs):
        if blocked:
            return SimpleNamespace(stdout=b"blocked")
        connect(kwargs["input"])
        return SimpleNamespace(stdout=b"allowed")

    cell_network.check_route(Path("pilot"), dict(port=port), session, guest, blocked)


route(False)
route(True)
try:
    route(True, True)
except ValueError:
    pass
else:
    raise AssertionError("unexpected shutdown traffic passed")
print("Network witness detected traffic during shutdown")


def failed_exchange(root, config, *args, token, **kwargs):
    with socket.create_connection(("127.0.0.1", config["port"]), timeout=2) as peer:
        peer.sendall(token)
    raise ValueError("private exchange failed")


with socket.socket() as probe:
    probe.bind(("127.0.0.1", 0))
    port = probe.getsockname()[1]
with patch.object(cell_network, "check_route", side_effect=failed_exchange):
    try:
        cell_network.check_linux_route(Path("pilot"), dict(port=port), None, None, None)
    except ValueError as exc:
        if "relay challenge reached the host" not in str(exc):
            raise
    else:
        raise AssertionError("failed exchange passed")
print("Host witness detected the challenge despite a failed private exchange")

"""Check the real macOS host profile against temporary loopback listeners."""

import contextlib
import socket
from types import SimpleNamespace
from pathlib import Path
import runpy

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

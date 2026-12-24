"""Check the actual SBPL file policy against synthetic cell state."""

import runpy
from pathlib import Path
import tempfile
import subprocess
import sys

cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/cell"))
with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp).resolve()
    for area in ("cells/a", "cells/b", "keys", "logs", "archive", "home", "lima"):
        (home / area).mkdir(parents=True)
    for relative in (
        "cells/a/file",
        "cells/b/file",
        "keys/a.provider.json",
        "keys/b.provider.json",
        "keys/markers",
        "logs/other",
        "lima/file",
    ):
        (home / relative).write_bytes(b"test")
    for retention in ("memory", "full"):
        conf = dict(
            root=str(home / "cells/a"),
            retention=retention,
            credentials=str(home / "keys/a.provider.json"),
            registry=str(home / "keys/markers"),
        )
        profile = cli["cell_assurance"].gateway_profile(home, conf)
        subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                profile,
                sys.executable,
                "-IB",
                "-c",
                """
from pathlib import Path
import sys
home=Path(sys.argv[1])
for name in ("keys/a.provider.json","keys/markers"):
    assert (home/name).read_bytes()==b"test"
blocked=["cells/b/file","keys/b.provider.json","logs/other","lima/file"]
if sys.argv[2]=="memory":
    blocked.append("cells/a/file")
else:
    (home/"cells/a/verdict").write_bytes(b"test")
for name in blocked:
    try:
        (home/name).read_bytes()
    except PermissionError:
        continue
    raise AssertionError(name)
for name in blocked+["keys/markers","keys/a.provider.json"]:
    try:
        (home/name).write_bytes(b"test")
    except PermissionError:
        continue
    raise AssertionError(name)
""",
                home,
                retention,
            ],
            check=True,
        )
print("Gateway file restrictions passed for private and normal sessions")

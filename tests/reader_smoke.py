"""Synthetic package in memory only. Validate macOS profile with no host input."""

import io
import runpy
import subprocess
import sys
import tarfile
from pathlib import Path

base = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(base / "bin/cell"))
database = cli["database"]

proc = subprocess.run(
    [
        *cli["profile"](),
        sys.executable,
        "-B",
        "-I",
        base / "bin/cell_reader.py",
        "verify",
    ],
    input=database(
        [],
        "fixture",
        "default",
        extra=dict(scope="deliverables", session="a" * 32, generation="b" * 32),
    )[0],
    check=True,
)

b = io.BytesIO()
with tarfile.open(fileobj=b, mode="w", format=tarfile.USTAR_FORMAT) as t:
    folder = tarfile.TarInfo("out")
    folder.type = tarfile.DIRTYPE
    t.addfile(folder)
    f = tarfile.TarInfo("out/test.txt")
    f.size = 2
    t.addfile(f, io.BytesIO(b"ok"))
r = subprocess.run(
    [
        *cli["profile"](),
        sys.executable,
        "-B",
        "-I",
        base / "bin/cell_ingest.py",
        "10",
        "1024",
    ],
    input=b"[]\n" + b.getvalue(),
    stdout=subprocess.PIPE,
    check=True,
)
assert r.stdout.endswith(b"ok")
print("sandboxed ingest passed")
subprocess.run(
    ["/usr/bin/sandbox-exec", "-p", cli["vm_profile"](41234, 41235), "/usr/bin/true"],
    check=True,
)
print("VM profile parsed")

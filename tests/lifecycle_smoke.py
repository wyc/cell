"""Repeat real lock, watcher, stop-channel and cleanup paths with a fake Lima.

No VM, network, credentials, service account or provider. Each child exclusively
uses a temporary inventory. Half the owners disappear without finally handlers.
"""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
FAKE = r"""#!/bin/sh
set -eu
cd "$LIMA_HOME"
case "$1" in
  list)
    if [ "$#" -gt 3 ]; then
      printf '111:222\n'
    else
      echo 'cell-pilot Stopped'
      if [ -d "$CLONE" ]; then if [ -e boot ]; then echo "$CLONE Running"; else echo "$CLONE Stopped"; fi; fi
    fi ;;
  clone)
    [ "$3" = "$CLONE" ]
    mkdir "$CLONE" ;;
  delete)
    [ "$4" = "$CLONE" ]
    unlink "$CLONE/.cell-owner"
    rmdir "$CLONE"
    if [ -e boot ]; then unlink boot; fi ;;
  shell)
    [ "$4" = "$CLONE" ]
    [ "$9" = "lease-arm" ]
    [ "$(wc -c | tr -d ' ')" = "64" ] ;;
  *) exit 32 ;;
esac
"""
OWNER = """
import os, runpy, sys
cli=runpy.run_path(sys.argv[1])
root=cli["validate"]("pilot")
watch=cli["cell_watchdog"]
from contextlib import nullcontext
cli["main"].__globals__["ready_base"]=lambda **kw:nullcontext()
with cli["lock"]("pilot") as fd, cli["cell_stop"].listening(root):
    with watch.guard(root, fd, private=True):
        c=cli["cfg"](root)
        with cli["disposable_clone"](cli["private_vm"](root,c),c):
            (cli["HOME"] / "lima/boot").touch()
            if sys.argv[2]=="boot":
                os._exit(7)
            watch.booted("111:222")
            watch.lease()
            if sys.argv[2]=="staging":
                os._exit(7)
            watch.end_lease()
"""


def main(rounds):
    if not 1 <= rounds <= 1000:
        raise ValueError("invalid cycle count")
    with tempfile.TemporaryDirectory() as folder:
        home = Path(folder)
        lima = home / "lima"
        root = home / "cells/pilot"
        (root / "state").mkdir(parents=True)
        (lima / "cell-pilot").mkdir(parents=True)
        sentinel = lima / "cell-pilot/disk"
        sentinel.write_bytes(b"preserve")
        fixture = home / "limactl"
        generation = "c" * 32
        (root / "config.json").write_text(
            json.dumps(dict(name="pilot", generation=generation, ssh=50200))
        )
        clone = "cellp-" + generation[:20]
        env = dict(
            PATH=f"{home}:/usr/bin:/bin",
            HOME=folder,
            CELL_HOME=folder,
            LIMA_HOME=str(lima),
        )
        # Use a literal for the empty fake inventory as the watcher has a strict environment.
        fixture.write_text(FAKE.replace("$CLONE", clone))
        fixture.chmod(0o700)
        slowest = 0
        for i in range(rounds):
            case = ("normal", "staging", "normal", "boot")[i % 4]
            result = subprocess.run(
                [sys.executable, "-IB", "-c", OWNER, ROOT / "bin/cell", case],
                env=env,
                timeout=12,
            )
            assert result.returncode == (0 if case == "normal" else 7), (
                case,
                result.returncode,
            )
            start = time.monotonic()
            while (lima / clone).exists() or (root / ".stop").exists():
                assert time.monotonic() - start < 5, (case, i, "stale resource")
                time.sleep(0.01)
            slowest = max(slowest, time.monotonic() - start)
            assert sentinel.read_bytes() == b"preserve"
            assert not list((root / "state").iterdir())
        print(
            f"PASS {rounds} simulated lifecycle cycles. Longest observed post-exit cleanup {slowest:.2f}s."
        )


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 4)

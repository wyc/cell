"""Read-only Acme pilot check. Use stat metadata only. No guest or content access."""

import os
import stat
import time
from collections import Counter
from pathlib import Path

ROOT = Path("/opt/cell")
CELL = ROOT / "cells/acme"
SOCKET = ROOT / "logs/quota-acme.sock"
AREAS = {
    "Acme": CELL,
    "Cell temporary files": ROOT / "home/tmp",
    "Cell logs": ROOT / "logs",
    "Lima VM": ROOT / "lima/cell-acme",
}


def scan():
    result = {}
    for group, base in AREAS.items():
        stack = [base]
        while stack:
            path = stack.pop()
            try:
                info = path.lstat()
                if stat.S_ISDIR(info.st_mode):
                    stack.extend(path.iterdir())
                if path == SOCKET:
                    continue
                relative = path.relative_to(base)
                label = group
                if base == CELL and relative.parts:
                    name = relative.parts[0]
                    if name in ("workspaces", "receipts", "export", "state", "in"):
                        label = name
                result[path] = (
                    label,
                    info.st_ino,
                    info.st_mode,
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )
            except FileNotFoundError:
                if path == base:
                    raise
    return result


def main():
    active = SOCKET.is_socket()
    if active:
        start = SOCKET.lstat().st_ctime_ns
        before = scan()
        print(
            "Monitoring metadata until Acme exits. No file contents read.", flush=True
        )
        while SOCKET.is_socket():
            time.sleep(2)
        time.sleep(8)
    else:
        # Use an operator-provided start time for a retrospective check.
        start = int(os.environ["START_EPOCH"]) * 10**9
        before = None
    after = scan()
    print("Receipt directory present", os.path.lexists(CELL / "receipts"))
    print("Live quota socket present", os.path.lexists(SOCKET))
    changed = Counter()
    for path, record in after.items():
        if stat.S_ISDIR(record[2]):
            continue
        if max(record[-2:]) >= start or (
            before is not None and before.get(path) != record
        ):
            changed[record[0]] += 1
    print("New or modified files and sockets still present", dict(changed))
    if before is not None:
        print(
            "Removed entries",
            dict(Counter(before[p][0] for p in before.keys() - after.keys())),
        )
    if not active:
        print("Retrospective metadata check only.")


if __name__ == "__main__":
    main()

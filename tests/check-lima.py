"""Offline, read-only check for exact plaintext in a stopped cell's disk and VM logs."""

import errno
import fcntl
import getpass
import os
import re
from pathlib import Path
import stat
import sys
import resource

BASE = Path("/opt/cell")
FILES = ("serialv.log", "ha.stdout.log", "ha.stderr.log", "disk")


def ranges(fd, length):
    """Skip sparse holes when the underlying filesystem supports it."""
    start = 0
    while start < length:
        try:
            begin = os.lseek(fd, start, os.SEEK_DATA)
            end = min(os.lseek(fd, begin, os.SEEK_HOLE), length)
        except OSError as exc:
            if exc.errno == errno.ENXIO:
                return
            if exc.errno not in (errno.EINVAL, errno.ENOTSUP):
                raise
            begin, end = start, length
        if end <= begin:
            raise RuntimeError("invalid extent")
        yield begin, end
        start = end


def inspect(path, markers):
    found = [False] * len(markers)
    overlap = max(map(len, markers)) - 1
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=0
    ) as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise RuntimeError("expected a regular file")
        for start, end in ranges(f.fileno(), st.st_size):
            f.seek(start)
            tail = b""
            while start < end:
                block = f.read(min(4 * 1024**2, end - start))
                if not block:
                    raise RuntimeError("file truncated")
                start += len(block)
                data = tail + block
                for i, marker in enumerate(markers):
                    found[i] = found[i] or marker in data
                tail = data[-overlap:]
        if st.st_mtime_ns != os.fstat(f.fileno()).st_mtime_ns:
            raise RuntimeError("file changed while checking")
    return found


def main(cell="acme"):
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", cell)
        or ".." in cell
        or cell.endswith(".")
    ):
        raise SystemExit("Invalid cell name.")
    vm = BASE / "lima" / ("cell-" + cell)
    root = BASE / "cells" / cell
    if not all(path.is_dir() and not path.is_symlink() for path in (vm, root)):
        raise SystemExit("Expected a cell and its VM.")

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    with (BASE / "logs/locks" / (cell + ".lock")).open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        if os.path.lexists(vm / "ha.pid") or os.path.lexists(
            BASE / "logs" / ("quota-" + cell + ".sock")
        ):
            raise SystemExit("Stop the cell before checking.")
        print("Receipt directory present", os.path.lexists(root / "receipts"))
        print("Export directory present", os.path.lexists(root / "export"))
        while True:
            raw = getpass.getpass("Paste the Continue line or session ID (hidden): ")
            match = re.search(r"ses_[a-zA-Z0-9]{16,64}", raw)
            if match:
                break
            print("No session ID found. Paste the line containing opencode -s.")
        while True:
            raw = getpass.getpass("Paste the Session line or title (hidden): ")
            title = re.sub(r"^Session\s+", "", raw.strip()).strip()
            if 8 <= len(title) <= 512 and not title.startswith("ses_"):
                break
            print("Please paste the title exactly as printed.")
        markers = [match.group().encode(), title.encode()]
        print(
            "Checking",
            len(markers[0]),
            "ID bytes and",
            len(markers[1]),
            "title bytes.",
            flush=True,
        )
        for name in FILES:
            matches = inspect(vm / name, markers)
            print(name, "ID match", matches[0], "title match", matches[1], flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:])

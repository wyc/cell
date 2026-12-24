"""Bound cleanup work and prove ownership under the launcher's per-cell lock."""

import contextlib
import contextvars
import os
from pathlib import Path
import re
import socket
import stat
import tempfile
import time

from cell_store import read

_deadline = contextvars.ContextVar("cell_teardown", default=None)


@contextlib.contextmanager
def budget():
    """Nested cleanup steps share the earliest deadline."""
    token = _deadline.set(_deadline.get() or time.monotonic() + 30)
    try:
        yield
    finally:
        _deadline.reset(token)


@contextlib.contextmanager
def session_budget():
    # Start the clock at teardown, never while a user is working.
    token = _deadline.set(None)
    try:
        yield
    finally:
        _deadline.reset(token)


def begin():
    if _deadline.get() is None:
        _deadline.set(time.monotonic() + 30)


def remaining(maximum):
    end = _deadline.get()
    if end is None:
        return maximum
    left = end - time.monotonic()
    if left <= 0:
        raise TimeoutError("VM cleanup deadline reached")
    return min(maximum, left)


def verdict(checks):
    if any(item is False for item in checks.values()):
        return "incomplete"
    if checks and all(item is True for item in checks.values()):
        return "clean"
    return "unknown"


def _directory_info(path):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise ValueError("unsafe disposable VM directory")
    return st


def _identity(path, generation):
    st = _directory_info(path)
    return f"{generation} {st.st_dev} {st.st_ino}\n".encode("ascii")


def claim(path, generation):
    # Lives and dies with the clone. No session details in the registry.
    data = _identity(path, generation)
    with (path / ".cell-owner").open("xb") as out:
        out.write(data)
        out.flush()
        os.fsync(out.fileno())


def owned(path, generation):
    try:
        expected = _identity(path, generation)
        marker = path / ".cell-owner"
        info = marker.lstat()
        return (
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o077
            and read(marker, 128) == expected
        )
    except (OSError, ValueError):
        return False


def partial_generation(path):
    """Recognize only a claimed, incomplete clone with no runtime artifacts."""
    if not re.fullmatch(r"cellp-[a-f0-9]{20}", path.name):
        return None
    try:
        _directory_info(path)
        files = {entry.name: entry for entry in path.iterdir()}
        if (
            not {".cell-owner", "disk"}
            <= files.keys()
            <= {".cell-owner", "disk", "cidata.iso", "cloud-config.yaml"}
        ):
            return None
        for entry in files.values():
            st = entry.lstat()
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != os.getuid()
                or st.st_nlink != 1
                or st.st_mode & 0o022
            ):
                return None
        generation = read(files[".cell-owner"], 128).split(b" ", 1)[0].decode("ascii")
        if (
            re.fullmatch("[a-f0-9]{32}", generation)
            and path.name == "cellp-" + generation[:20]
            and owned(path, generation)
        ):
            return generation
    except (OSError, ValueError):
        return None
    return None


def quarantine_partial(path, generation, archive):
    """Caller holds the registry lock. Never overwrite or copy a disk."""
    if not generation or partial_generation(path) != generation:
        raise ValueError("Incomplete clone changed. No move attempted.")
    target = Path(tempfile.mkdtemp(prefix="incomplete-", dir=archive))
    try:
        moved = path.rename(target / path.name)
    except OSError:
        target.rmdir()
        raise
    if not owned(moved, generation):
        raise ValueError(f"Check quarantined clone identity at {moved}")
    return moved


def absent(path):
    try:
        path.lstat()
    except FileNotFoundError:
        return True
    return False


def clear_stale_socket(path):
    try:
        before = path.lstat()
    except FileNotFoundError:
        return
    if (
        not stat.S_ISSOCK(before.st_mode)
        or before.st_uid != os.getuid()
        or before.st_nlink != 1
    ):
        raise ValueError("unexpected gateway control path")
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(1)
        try:
            sock.connect(str(path))
        except FileNotFoundError:
            return
        except ConnectionRefusedError:
            if not os.path.samestat(before, path.lstat()):
                raise ValueError("gateway control socket changed")
            path.unlink()
            return
    raise ValueError("gateway still active")

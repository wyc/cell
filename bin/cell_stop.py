"""One-shot stop requests to the service process that owns a live session."""

import contextlib
import errno
import os
import signal
import stat
import threading


def check(info):
    if (
        not stat.S_ISFIFO(info.st_mode)
        or info.st_uid != os.getuid()
        or info.st_nlink != 1
        or info.st_mode & 0o077
    ):
        raise ValueError("unsafe session stop channel")


def clear(root):
    # Only the holder of the cell lock may remove a stale channel.
    path = root / ".stop"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    check(info)
    path.unlink()


def open_channel(root):
    path = root / ".stop"
    try:
        before = path.lstat()
        check(before)
        fd = os.open(path, os.O_WRONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENXIO):
            return None
        raise
    try:
        check(os.fstat(fd))
        if not os.path.samestat(before, os.fstat(fd)):
            raise ValueError("Session changed while opening stop channel")
    except BaseException:
        os.close(fd)
        raise
    return fd


def active(root):
    """A live reader, not just a FIFO left by an interrupted launcher."""
    fd = open_channel(root)
    if fd is None:
        return False
    os.close(fd)
    return True


def request(root, *, force=False):
    fd = open_channel(root)
    if fd is None:
        return False
    try:
        try:
            os.write(fd, b"K" if force else b"S")
        except BlockingIOError:
            # A full FIFO already has an outstanding stop request.
            pass
        except BrokenPipeError:
            return False
        return True
    finally:
        os.close(fd)


@contextlib.contextmanager
def listening(root):
    # The per-cell lock is already held. No PID files, process matching or
    # signals to other processes. The launcher runs its normal TERM cleanup.
    path = root / ".stop"
    clear(root)
    os.mkfifo(path, 0o600)
    done = threading.Event()
    closing = threading.Event()
    try:
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK | os.O_NOFOLLOW)
        try:
            check(os.fstat(fd))

            def watch():
                while not closing.wait(0.2):
                    try:
                        data = os.read(fd, 4096)
                    except BlockingIOError:
                        continue
                    if b"K" in data and not closing.is_set():
                        import cell_watchdog

                        if cell_watchdog.active():
                            cell_watchdog.emergency()
                        elif not done.is_set():
                            # Startup may still be waiting for the guardian.
                            done.set()
                            os.kill(os.getpid(), signal.SIGTERM)
                    elif b"S" in data and not done.is_set():
                        done.set()
                        os.kill(os.getpid(), signal.SIGTERM)

            worker = threading.Thread(target=watch, daemon=True)
            worker.start()
            try:
                yield done
            finally:
                closing.set()
                done.set()
                worker.join()
        finally:
            os.close(fd)
    finally:
        clear(root)

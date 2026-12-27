"""Progress for operator-side image transfers. Never write to a data pipe."""

import shutil
import sys
import threading
import time
from contextlib import contextmanager


def size(n):
    if n < 1024:
        return f"{n} B"
    if n < 1024**2:
        return f"{n / 1024:.1f} KiB"
    return f"{n / 1024**2:.1f} MiB"


def status(text):
    print(text, file=sys.stderr, flush=True)


class Transfer:
    """Keep a slow registry visible even while the first read blocks."""

    def __init__(self, total):
        self.total = total
        self.received = 0
        self.started = time.monotonic()

    def line(self):
        n = self.received
        elapsed = int(time.monotonic() - self.started)
        if not n:
            detail = "Waiting for registry"
        elif self.total is None:
            detail = f"Received {size(n)}"
        else:
            detail = f"{size(n)} / {size(self.total)}  {100 * n // self.total}%"
        return f"  {detail}  ·  {elapsed}s"

    def read(self, source, limit):
        data = source.read1(limit)
        self.received += len(data)
        return data

    @contextmanager
    def watch(self):
        stream = sys.stderr
        tty = stream.isatty()
        stop = threading.Event()
        width = min(56, max(1, shutil.get_terminal_size().columns - 1)) if tty else 0
        rendered = False

        def report():
            nonlocal rendered
            delay = 1 if tty else 5
            while not stop.wait(delay):
                try:
                    line = self.line()
                    if tty:
                        stream.write("\r" + line[:width].ljust(width))
                        rendered = True
                    else:
                        stream.write(line + "\n")
                    stream.flush()
                except OSError:
                    return
                delay = 1 if tty else 15

        thread = threading.Thread(target=report, daemon=True)
        thread.start()
        try:
            yield self
        finally:
            stop.set()
            thread.join()
            if rendered:
                print("\r" + " " * width, end="\r", file=stream, flush=True)

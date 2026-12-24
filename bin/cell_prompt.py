"""Short, visible CLI answers only. Never handle secrets, tasks or the TUI here."""

import contextlib
import errno
import os
import select
import signal
import sys
import termios
import tty


# Every accepted answer is an ASCII label, number or confirmation phrase.
# Keep editing local to one question, with no history, init files or completion.
LIMIT = 128
PASTE_END = b"\x1b[201~"


def foreground_terminal(fd):
    # With piped credentials or a bundle, sudo can start the service in a
    # background process group. Request foreground input *before* tcsetattr.
    # Otherwise SIGTTOU interrupts that ioctl on macOS, even after SIGCONT.
    try:
        foreground = os.tcgetpgrp(fd)
    except OSError as exc:
        if exc.errno == errno.ENOTTY and os.isatty(fd):
            return  # A PTY without a controlling session has no job control.
        raise
    if foreground != os.getpgrp():
        signal.raise_signal(signal.SIGTTIN)
        if os.tcgetpgrp(fd) != os.getpgrp():
            raise ValueError("Run Cell in the foreground of your terminal.")


def _key(fd):
    first = os.read(fd, 1)
    if first != b"\x1b":
        return first
    # Escape sequences can be split across SSH and sudo PTY reads.
    seq = first
    while len(seq) < 24 and select.select([fd], [], [], 0.35)[0]:
        ch = os.read(fd, 1)
        if not ch:
            break
        seq += ch
        if seq in (b"\x1b[", b"\x1bO"):
            continue
        if len(seq) == 2 or b"@" <= ch <= b"~":
            return seq
    raise SystemExit("Cancelled. Incomplete terminal input.")


def _paste(fd):
    # Enter in a paste must never confirm an operation or feed a later prompt.
    data = bytearray()
    while len(data) < LIMIT + len(PASTE_END):
        ch = os.read(fd, 1)
        if not ch or ch == b"\x03":
            raise KeyboardInterrupt
        data.extend(ch)
        if data.endswith(PASTE_END):
            text = data[: -len(PASTE_END)]
            if all(32 <= byte <= 126 for byte in text):
                return text.decode("ascii")
            raise SystemExit("Cancelled. Paste a single line of plain text.")
    raise SystemExit("Cancelled. Pasted answer too long.")


def _edit(fd, output, choices, default):
    text, pos = "", 0
    while True:
        # Leave the last column unused to avoid wrapping on narrow terminals.
        width = max(1, (os.get_terminal_size(fd).columns or 80) - 4)
        start = max(0, pos - width)
        shown = text[start : start + width]
        back = len(shown) - (pos - start)
        output.write("\r\x1b[2K> " + shown + (f"\x1b[{back}D" if back else ""))
        output.flush()
        key = _key(fd)
        if not key or key == b"\x03":
            raise KeyboardInterrupt
        if key in (b"\r", b"\n"):
            return text
        if key in (b"\x01", b"\x1b[H", b"\x1bOH", b"\x1b[1~", b"\x1b[7~"):
            pos = 0
        elif key in (b"\x05", b"\x1b[F", b"\x1bOF", b"\x1b[4~", b"\x1b[8~"):
            pos = len(text)
        elif key in (b"\x02", b"\x1b[D", b"\x1bOD"):
            pos = max(0, pos - 1)
        elif key in (b"\x06", b"\x1b[C", b"\x1bOC"):
            pos = min(len(text), pos + 1)
        elif key in (b"\x1b[A", b"\x1bOA", b"\x1b[B", b"\x1bOB") and choices:
            up = key.endswith(b"A")
            current = int(text) if text.isdecimal() else int(default or 0)
            if not 1 <= current <= choices:
                current = 1 if up else choices
            text = str((current - 1 + (-1 if up else 1)) % choices + 1)
            pos = len(text)
        elif key in (b"\x08", b"\x7f"):
            if pos:
                text = text[: pos - 1] + text[pos:]
                pos -= 1
        elif key in (b"\x04", b"\x1b[3~"):
            if key == b"\x04" and not text:
                raise KeyboardInterrupt
            text = text[:pos] + text[pos + 1 :]
        elif key == b"\x15":  # Ctrl+U
            text, pos = text[pos:], 0
        elif key == b"\x0b":  # Ctrl+K
            text = text[:pos]
        elif key in (b"\x17", b"\x1b\x7f", b"\x1bb", b"\x1b[1;5D", b"\x1b[1;3D"):
            start = text[:pos].rstrip().rfind(" ") + 1
            if key in (b"\x17", b"\x1b\x7f"):
                text = text[:start] + text[pos:]
            pos = start
        elif key in (b"\x1bf", b"\x1b[1;5C", b"\x1b[1;3C"):
            while pos < len(text) and text[pos] == " ":
                pos += 1
            while pos < len(text) and text[pos] != " ":
                pos += 1
        elif key == b"\x1b[200~" or (len(key) == 1 and b" " <= key <= b"~"):
            insert = _paste(fd) if key == b"\x1b[200~" else key.decode("ascii")
            if len(text) + len(insert) > LIMIT:
                raise SystemExit("Cancelled. Answer too long.")
            text = text[:pos] + insert + text[pos:]
            pos += len(insert)
        elif len(key) == 1 and key[0] >= 128:
            raise SystemExit(
                "Cancelled. Use the displayed number or confirmation text."
            )


def ask(question, *, source=None, output=None, choices=0, default=None):
    """Return the exact submitted answer. Keep existing nonterminal stream behavior."""
    source = sys.stdin if source is None else source
    output = sys.stderr if output is None else output
    try:
        fd = source.fileno()
        interactive = os.isatty(fd) and os.isatty(output.fileno())
    except (AttributeError, OSError, TypeError):
        interactive = False
    if not interactive:
        if output is sys.stdout and source is sys.stdin:
            return input(question)
        print(question, end=" ", file=output, flush=True)
        answer = source.readline()
        return answer[:-1] if answer.endswith("\n") else None

    foreground_terminal(fd)
    try:
        saved = termios.tcgetattr(fd)
    except termios.error as exc:
        raise ValueError("Cannot read terminal settings.") from exc
    try:
        tty.setraw(fd, termios.TCSANOW)
        if choices:
            question = question.rstrip() + "  [↑/↓ to choose]"
        output.write(question.rstrip().replace("\n", "\r\n") + "\r\n\x1b[?2004h")
        return _edit(fd, output, choices, default)
    except termios.error as exc:
        raise ValueError("Cannot enable terminal editing.") from exc
    finally:
        with contextlib.suppress(OSError):
            output.write("\x1b[?2004l\r\n")
            output.flush()
        # TCSAFLUSH waits for the PTY reader to drain stdout. A caller waiting
        # for this prompt to return before reading can deadlock on macOS.
        with contextlib.suppress(termios.error):
            termios.tcsetattr(fd, termios.TCSANOW, saved)
            termios.tcflush(fd, termios.TCIFLUSH)

"""Local, explicit terminal viewer for saved conversations."""

import os
import select
import unicodedata

import cell_chat


def require_terminal(subject="a saved chat"):
    fds = (0, 1, 2)
    if (
        not all(os.isatty(fd) for fd in fds)
        or len({os.fstat(fd).st_rdev for fd in fds}) != 1
    ):
        raise SystemExit(
            f"Viewing {subject} requires one interactive terminal without redirection."
        )


def _wrap(text, width):
    """Plain terminal cells only. Never interpret saved markup or control bytes."""
    row = []
    used = 0
    for ch in text:
        if ch == "\n":
            yield "".join(row)
            row, used = [], 0
            continue
        if ch == "\t":
            ch = " "
        elif not ch.isprintable():
            ch = "�"
        size = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + size > width:
            yield "".join(row)
            row, used = [], 0
        row.append(ch)
        used += size
    yield "".join(row)


def _lines(dialogue, width):
    lines = []
    for role, text in dialogue:
        if lines:
            lines.append("")
        label = "You" if role == "user" else "Assistant"
        lines.append("\033[1;36m" + label + "\033[0m")
        lines.extend(_wrap(text, width))
    return lines


def _write(fd, text):
    data = memoryview(text.encode("utf-8"))
    while data:
        data = data[os.write(fd, data) :]


def show(fd, history):
    """Use the foreground terminal in raw mode, never the output or report pipe."""
    dialogue = [item for item in cell_chat.load(history) if item[0] != "tool"]
    if not dialogue:
        return
    size = None
    offset = 0
    _write(fd, "\033[?1049h\033[?25l")
    try:
        redraw = True
        while True:
            current = os.get_terminal_size(fd)
            if current != size:
                size = current
                width = min(240, max(1, size.columns - 2))
                height = min(150, max(1, size.lines - 4))
                lines = _lines(dialogue, width)
                redraw = True
            if redraw:
                offset = min(max(offset, 0), max(len(lines) - height, 0))
                end = len(lines) - offset
                heading = "Saved conversation   ·   Visible to terminal recorders"
                help_text = "Enter  Close     p  Older     n  Newer     Ctrl+C  Exit"
                panel = [
                    "\033[1m" + heading[:width] + "\033[0m",
                    "",
                    *lines[max(0, end - height) : end],
                    "",
                    "\033[7m" + help_text[:width] + "\033[0m",
                ]
                _write(fd, "\033[H\033[2J" + "\r\n".join(panel))
                redraw = False
            if not select.select([fd], [], [], 0.25)[0]:
                continue
            key = os.read(fd, 1)
            if not key or key in (b"\x03", b"\x04"):
                raise KeyboardInterrupt
            if key in (b"\r", b"\n"):
                return
            if key in (b"p", b"n"):
                offset += height if key == b"p" else -height
                redraw = True
    finally:
        _write(fd, "\033[0m\033[H\033[2J\033[?25h\033[?1049l")

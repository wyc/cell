"""Operator-only dashboard. Actions reuse the installed launcher after TTY restoration."""

import contextlib
import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import termios
import time
import tty

import cell_prompt
import cell_inspect
from cell_labels import validate_label


def machine():
    load = os.getloadavg()[0]
    cpus = os.cpu_count() or 1
    pressure = "unknown"
    if sys.platform == "linux":
        values = {
            line.split(":")[0]: int(line.split()[1])
            for line in Path("/proc/meminfo").read_text().splitlines()
            if line.startswith(("MemAvailable:", "MemTotal:"))
        }
        if values.get("MemTotal") and "MemAvailable" in values:
            free = 100 * values["MemAvailable"] // values["MemTotal"]
            pressure = f"{free}% available"
    elif sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            level = subprocess.run(
                ["/usr/sbin/sysctl", "-n", "kern.memorystatus_vm_pressure_level"],
                capture_output=True,
                timeout=1,
            )
            pressure = {b"1": "normal", b"2": "warning", b"4": "critical"}.get(
                level.stdout.strip(), "unknown"
            )
    return f"Host load {load:.1f} / {cpus} CPUs   Memory {pressure}"


def move(rows, name, delta):
    names = [validate_label(row["name"]) for row in rows]
    if not names:
        return None
    if name not in names:
        return names[0]
    return names[(names.index(name) + delta) % len(names)]


def hint(row):
    name = row["name"]
    if row.get("error"):
        return f"Status unavailable. Check cell inspect {name}."
    if row.get("resize_pending"):
        return f"Resize pending. Finish with cell config set {name}."
    live = row.get("live")
    if row.get("autosave", "").endswith("skipped"):
        return cell_inspect.save_hint(row)
    if live:
        return (
            cell_inspect.guidance(
                dict(
                    {
                        "retry_after": 0,
                        "last_failure": None,
                        "renewal": "idle",
                        "evidence": "none",
                    },
                    **live,
                ),
                name,
            )
            or cell_inspect.save_hint(row)
            or "Live session. Enter for details."
        )
    if row.get("standby"):
        return "Standby " + row["standby"]["phase"]
    if row.get("active"):
        if row.get("phase") == "Cleanup":
            return "Closing the session. Wait for VM removal."
        return cell_inspect.save_hint(row) or "Session active. Enter for details."
    if row.get("vm", "").startswith("Disposable "):
        return "Check for unfinished cleanup with g."
    return "r resumes saved work. u previews worker changes."


def frame(rows, selected, width, height, host):
    lines = ["Cell    " + host, ""]
    current = next((r for r in rows if r["name"] == selected), None)
    count = max(1, height - 9)
    start = max(0, rows.index(current) - count + 1) if current else 0
    for row in rows[start : start + count]:
        live = row.get("live", {})
        telemetry = live.get("telemetry")
        status = (
            cell_inspect.activity(telemetry)
            if telemetry and row.get("phase") in (None, "In session")
            else row.get("phase", row.get("vm", "unavailable"))
        )
        lines.append(
            ("> " if row is current else "  ")
            + f"{row['name']:<16} {row.get('image', '?'):<8} {status}"
        )
    if current:
        limits = current.get("resources", {})
        live = current.get("live", {})
        lines.extend(
            [
                "",
                f"{selected}   {current.get('vm', '?')}   {live.get('mode', '')}   {live.get('used', '-')}/{live.get('limit', '-')} requests",
                f"Limits   {limits.get('cpus', '?')} CPUs   {limits.get('memory', '?')} GiB RAM   {limits.get('scratch', '?')} GiB scratch",
                hint(current),
            ]
        )
    else:
        lines.append("No cells. Create one with cell new NAME.")
    lines.extend(
        [
            "",
            "↑↓ Select   Enter Inspect   r Resume   u Plan upgrade   g Cleanup preview   q Quit",
        ]
    )
    # Render fields as plain text, even after an inconsistent service update.
    return "\r\n".join(
        "".join(c if c.isprintable() else "?" for c in line)[: max(1, width - 1)]
        for line in lines[: max(1, height - 1)]
    )


def command(key, name):
    if not name:
        return None
    validate_label(name)
    return {
        b"\r": ["inspect", name],
        b"\n": ["inspect", name],
        b"r": ["run", name],
        b"u": ["system", "upgrade", name, "--dry-run"],
        b"g": ["system", "gc", name, "--dry-run"],
    }.get(key)


def choose(service):
    if not all(os.isatty(fd) for fd in (0, 1, 2)):
        raise SystemExit("The dashboard needs a terminal. Use cell for a plain list.")
    cell_prompt.foreground_terminal(0)
    saved = termios.tcgetattr(0)
    selected = None

    def stop(*_):
        raise SystemExit(1)

    old = {sig: signal.signal(sig, stop) for sig in (signal.SIGTERM, signal.SIGHUP)}
    try:
        tty.setcbreak(0, termios.TCSANOW)
        print("\033[?1049h\033[?25l\033[?2004h", end="", flush=True)
        refresh = 0
        while True:
            if time.monotonic() >= refresh:
                result = subprocess.run(
                    [*service, "system", "status", "--json"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    timeout=20,
                )
                if result.returncode:
                    raise SystemExit(result.returncode)
                rows = json.loads(result.stdout)
                host = machine()
                if selected and not any(r["name"] == selected for r in rows):
                    selected = None
                    termios.tcflush(0, termios.TCIFLUSH)
                selected = move(rows, selected, 0)
                refresh = time.monotonic() + 3
            print(
                "\033[H\033[2J"
                + frame(rows, selected, *shutil.get_terminal_size(), host),
                end="",
                flush=True,
            )
            if not select.select([0], [], [], max(0, refresh - time.monotonic()))[0]:
                continue
            key = cell_prompt._key(0)
            if key in (b"", b"q", b"\x03", b"\x04"):
                return None
            if key == b"\033[200~":
                cell_prompt._paste(0)
                continue
            if key in (b"\033[A", b"k", b"\033[B", b"j"):
                selected = move(rows, selected, 1 if key in (b"\033[B", b"j") else -1)
            elif action := command(key, selected):
                return action
    finally:
        for sig, handler in old.items():
            signal.signal(sig, handler)
        with contextlib.suppress(termios.error):
            termios.tcsetattr(0, termios.TCSANOW, saved)
            termios.tcflush(0, termios.TCIFLUSH)
        print("\033[?2004l\033[0m\033[?25h\033[?1049l", end="", flush=True)

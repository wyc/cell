"""Public command paths. Both sides of the operator boundary use the same routing."""

import argparse
import errno
import json
import os
import stat
import subprocess
import time

# Outside the valid cell name space, including on case-insensitive volumes.
NEAR_DEFAULT = "_near"


class ArgumentParser(argparse.ArgumentParser):
    """Never echo unknown argv, prompts or rejected values into diagnostics."""

    def error(self, text):
        if text.startswith("the following arguments are required:"):
            detail = text
        elif text.startswith("argument ") and ":" in text:
            option, _, explanation = text.partition(":")
            detail = (
                option
                + ": "
                + (
                    explanation.strip()
                    if explanation.startswith(" expected ")
                    else "invalid value or conflicting options"
                )
            )
        else:
            detail = "unexpected or ambiguous arguments"
        super().error(f"{message(detail)}. Run {self.prog} --help.")


class UserError(ValueError):
    """Reviewed CLI advice safe even in private mode. Never include payloads."""


class UsageError(UserError):
    """Invalid options detected before starting a session."""


def message(text):
    """Render diagnostics on one line without terminal control sequences."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text[:512])[:512]


_PHASE_HINTS = {
    "Preparing": "Check cell inspect NAME before starting another session.",
    "Boot and SSH": "Check cell inspect NAME and cell system doctor.",
    "Isolation and tool checks": "Run cell test egress NAME with the cell stopped.",
    "Starting gateway": "Check the model configuration with cell inspect NAME.",
    "In session": "Check cell inspect NAME for session and inference status.",
    "Cleanup": "Run cell inspect NAME to confirm shutdown.",
    "Checking mounts": "Check the mount paths and Cell account permissions.",
    "Checking workspace": "With the cell stopped, run cell workspace recovery NAME.",
    "Cloning VM": "Check free disk space and the prepared image.",
    "Staging files": "Check input size and temporary space.",
    "Restoring chats": "Check cell workspace recovery NAME before retrying.",
    "Offline shell": "Check cell inspect NAME and the terminal connection.",
    "Offline command": "Check cell inspect NAME and the worker image.",
    "Saving workspace": "Check cell workspace recovery NAME before reopening.",
    "Checking outbox": "Check cell workspace recovery NAME before exporting.",
    "Waiting for repair": "Review the last save warning before reopening.",
    "Starting services": "Review the selected services with cell run NAME --plan.",
    "Opening encrypted storage": "Check the workspace key and available storage.",
}


def failure(exc, *, private=False, stage=None):
    """Only trusted errors can supply text in private mode."""
    if isinstance(exc, UserError):
        return message(str(exc))
    phase = getattr(exc, "_cell_phase", None)
    if isinstance(exc, (subprocess.TimeoutExpired, TimeoutError)):
        reason = "Timed out."
    elif isinstance(exc, subprocess.CalledProcessError):
        reason = f"Helper exited with status {exc.returncode}."
    elif isinstance(exc, PermissionError):
        reason = (
            "Permission denied. Check file access and directory traversal permissions."
        )
    elif isinstance(exc, FileNotFoundError):
        reason = "Required file or program missing. Check the path and installation."
    elif isinstance(exc, NotADirectoryError):
        reason = "Expected a directory. Check the path."
    elif isinstance(exc, FileExistsError):
        reason = "Destination exists. Choose a new path."
    elif isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT):
        reason = "Storage full or quota reached. Free space before retrying."
    elif isinstance(exc, OSError) and exc.errno == errno.EROFS:
        reason = "Storage is read-only. Check the destination."
    elif isinstance(exc, (EOFError, BrokenPipeError, ConnectionError)):
        reason = "Connection or input stream closed unexpectedly."
    elif isinstance(exc, (json.JSONDecodeError, UnicodeError)):
        reason = "Invalid data format or text encoding."
    elif not private and type(exc) is ValueError and str(exc).strip():
        reason = message(str(exc))
    elif phase in _PHASE_HINTS:
        reason = "Operation failed."
    else:
        reason = "Operation failed. Run cell system doctor to check the installation."
    if phase in _PHASE_HINTS:
        return f"{phase}. {reason} {_PHASE_HINTS[phase]}"
    if stage:
        return f"{stage}. {reason}"
    return reason


DAILY = {
    "run NAME [PROMPT]": "Resume a project or run one task",
    "new NAME": "Create with custom settings or a recipe",
    "diff NAME": "Review editable project changes",
    "export NAME [SOURCE] DEST": "Copy outbox files to a new path",
    "ls": "List cells and expiry dates",
    "inspect NAME": "Show VM, isolation and inference status",
    "stop NAME": "Stop a session or standby VM",
    "delete NAME": "Remove a stopped cell and its saved data",
}


def command_bytes(argv):
    if (
        not isinstance(argv, list)
        or not argv
        or len(argv) > 1024
        or any(not isinstance(arg, str) or "\0" in arg for arg in argv)
        or not argv[0]
    ):
        raise ValueError("Use cell run NAME [OPTIONS] --exec PROGRAM [ARG ...]")
    raw = json.dumps(argv, ensure_ascii=False).encode()
    if len(raw) > 65536:
        raise ValueError("Command exceeds 64 KiB")
    return raw


def read_frame(fd, limit):
    # Never read ahead into the command's stdin.
    def take(n):
        data = bytearray()
        while len(data) < n:
            chunk = os.read(fd, min(n - len(data), 1024**2))
            if not chunk:
                raise ValueError("Incomplete worker input")
            data.extend(chunk)
        return bytes(data)

    length = int.from_bytes(take(4), "big")
    if not 0 < length <= limit:
        raise ValueError("Invalid worker input length")
    return take(length)


# The action maps to the existing operation, so locking, key handling and
# dedicated installation checks see one command regardless of spelling.
GROUPS = {
    "template": {
        "ls": ("templates", "List built-in templates and local image availability"),
        "inspect": ("templates", "Show the image, model and resources for a new cell"),
    },
    "workspace": {
        "prepare": ("prepare-deps", "Prepare a pinned offline network snapshot"),
        "ls": ("workspaces", "List saved state and sessions"),
        "new": ("workspace", "Create a named workspace for an existing cell"),
        "chats": ("chats", "List, view, recover or delete saved conversations"),
        "protect": ("workspace", "Require a separate 1Password key"),
        "unprotect": ("workspace", "Return to automatic unlocking with the cell key"),
        "rekey": (
            "workspace",
            "Rotate an encryption key or finish interrupted cleanup",
        ),
        "delete": ("workspace", "Remove a named workspace after confirmation"),
        "backup": ("backup", "Write an encrypted project backup to stdout"),
        "restore": ("restore", "Read a backup into a new workspace"),
        "checkpoint": ("checkpoint", "Sign or check a retained checkpoint"),
        "recovery": ("recovery", "Check workspace and audit continuity"),
        "traces": ("traces", "Review storage or prune older sealed traces"),
    },
    "image": {
        "ls": ("images", "List available images and cached versions"),
        "build": ("base", "Prepare or check the private VM base"),
        "prepare": (
            "prepare-image",
            "Cache a clean stopped template for a cell's worker on macOS",
        ),
        "pull": ("images", "Fetch a pinned worker or project service image with ORAS"),
        "load": ("images", "Load a local OCI layout"),
        "verify": ("images", "Check cached layers against the image pin"),
        "rollback": ("rollback", "Restore the previous worker image"),
    },
    "model": {
        "ls": ("models", "List model routes or test local Qwen with --test"),
        "set": ("model-set", "Change the approved NEAR model on an unused cell"),
        "auth": (
            "credential",
            "Set the NEAR default, override one cell or list sources",
        ),
        "trust": ("trust", "Inspect model evidence or review provider trust"),
        "test": (
            "test-inference",
            "Check two synthetic turns on NEAR (billable) or use --local-only",
        ),
    },
    "config": {
        "show": ("config", "Show the configured image, model and resources"),
        "set": ("resize", "Resize a stopped cell or restrict workspace inference"),
        "export": ("config", "Write a portable TOML recipe to stdout"),
        "renew": ("renew", "Extend a cell’s lifetime"),
    },
    "output": {
        "ls": (
            "deliveries",
            "List saved reports and Folio documents. Use --draft for interrupted output",
        ),
        "preview": ("deliveries", "Review a report excerpt, PDF page or chart"),
        "save": ("deliveries", "Review and save one original into a new directory"),
    },
    "data": {
        "import": ("import", "Read one file from stdin into a workspace"),
        "export": ("export", "Export a saved session"),
        "show": ("show", "Review an export as the operator"),
        "verify": ("verify", "Verify an audit chain or saved receipts"),
        "bundle": ("bundle", "Frame files and a task for a private pipe"),
    },
    "security": {
        "keys": ("keys", "Check or migrate the cell master key"),
        "network": ("network", "Check or repair VM isolation settings"),
        "audit": ("verify", "Check signed evidence and encrypted traces"),
        "receipts": (
            "purge-receipts",
            "Count private receipts or explicitly remove them",
        ),
        "rotate": ("rotate", "Rotate the input canary"),
        "cleanup": ("cleanup", "Check a stopped VM for session traces"),
    },
    "test": {
        "isolation": ("test-isolation", "Exercise two stopped pilot cells together"),
        "network": ("test-network", "Compare host network profiles"),
        "privacy": ("test-privacy", "Check synthetic incognito data after shutdown"),
        "inference": (
            "test-inference",
            "Check two synthetic turns on NEAR (billable) or use --local-only",
        ),
        "egress": ("test-egress", "Test a cell offline with a synthetic response"),
        "vm": ("test-vm", "Test a disposable Linux KVM clone"),
    },
    "system": {
        "doctor": ("doctor", "Check installation or Mac privacy settings"),
        "upgrade": ("upgrade", "Upgrade a stopped cell’s worker image"),
        "gc": ("gc", "Preview abandoned disposable VMs or remove with --apply"),
        "status": ("status", "Show VM, standby and inference activity"),
        "warm": ("warm", "Preboot a clean macOS VM for ten minutes"),
        "usage": ("usage", "Show host spending against shared budgets"),
        "quota": ("quota", "Inspect or extend a running session’s request budget"),
        "snapshot": ("snap", "Snapshot a stopped cell and its workspaces"),
        "rollback": ("roll", "Restore a cell snapshot"),
        "purge": ("purge", "Permanently delete a retained archive"),
    },
}


def project(name, label, *, separator="/"):
    """Keep old named workspaces explicit, including in suggested commands."""
    return name if label in (None, "default") else f"{name}{separator}{label}"


def run_target(name, label):
    return project(name, label, separator=" -w ")


def maintenance_target(name, label):
    return project(name, label, separator=" ")


def help_text(group=None):
    if group:
        lines = [f"usage: cell {group} ACTION [OPTIONS]", ""]
        lines.extend(
            f"  {action:12} {desc}" for action, (_, desc) in GROUPS[group].items()
        )
        if group == "workspace":
            lines[0] = "usage: cell workspace ACTION NAME [OPTIONS]"
            lines.extend(
                [
                    "",
                    "  cell workspace recovery reading",
                    "  In OpenCode, use /sessions to switch chats or /new to start one.",
                    "  cell workspace protect reading",
                    "",
                    "Existing named workspaces still accept cell run CELL -w WORKSPACE.",
                    "New, restore and delete require a separate workspace name.",
                ]
            )
        lines.extend(["", f"Run cell {group} ACTION --help for options."])
    else:
        lines = [
            "usage: cell [-i | --interactive]",
            "       cell COMMAND [OPTIONS]",
            "",
            "  cell                 List cells and exit (same as cell ls)",
            "  cell -i              Open the live dashboard (--interactive)",
            "",
            "  cell run reading -t folio   Start a new project with Folio",
            "  cell run reading            Resume its files and last chat",
            "  cell export reading ./out   Copy the saved outbox",
            "",
            "Everyday commands",
        ]
        lines.extend(f"  {command:26} {desc}" for command, desc in DAILY.items())
        lines.extend(
            [
                "",
                "More commands",
                "  " + " ".join(GROUPS),
                "",
                "Use cell COMMAND --help for details. Try cell run --help.",
            ]
        )
    return "\n".join(lines)


def route(argv):
    """Return internal argv and the public path for usage and diagnostics."""
    if not argv:
        return ["ls"], ()
    first, *tail = argv
    if first in ("-i", "--interactive"):
        if tail in (["-h"], ["--help"]):
            print(help_text())
            raise SystemExit(0)
        if tail:
            raise ValueError(
                "Use cell -i alone for the dashboard or cell run NAME -i for chat."
            )
        return ["status", "--interactive"], ("system", "status")
    if first in ("-h", "--help", "help"):
        print(help_text())
        raise SystemExit(0)
    if first not in GROUPS:
        return list(argv), ()
    if not tail or tail[0] in ("--help", "-h"):
        print(help_text(first))
        raise SystemExit(0)
    action, *rest = tail
    if action not in GROUPS[first]:
        if first == "config" and len(tail) == 1 and not action.startswith("-"):
            return list(argv), ()  # Legacy config NAME prints TOML.
        raise ValueError(f"Unknown {first} action. Run cell {first} --help.")
    operation, _ = GROUPS[first][action]
    if operation == "images" and action != "ls":
        rest.insert(0, action)
    return [operation, *rest], (first, action)


def piped_prompt(argv, args):
    # Decide only on the operator's original stdin. The service can receive
    # framed credentials or a directory snapshot on a pipe even for a TUI.
    if not (
        argv[:1] == ["run"]
        and args.cmd == "open"
        and not args.interactive
        and not args.bundle_stdin
        and "--" not in argv
    ):
        return False
    mode = os.fstat(0).st_mode
    return stat.S_ISFIFO(mode) or stat.S_ISREG(mode)


def age(timestamp):
    if not timestamp:
        return "unknown"
    seconds = max(int(time.time()) - timestamp, 0)
    for scale, unit in ((86400, "d"), (3600, "h"), (60, "m")):
        if seconds >= scale:
            return f"{seconds // scale}{unit} ago"
    return "just now"


def table(headers, rows):
    widths = [max(len(str(v)) for v in col) for col in zip(headers, *rows)]
    for row in [headers, *rows]:
        print("  ".join(str(v).ljust(w) for v, w in zip(row, widths)).rstrip())

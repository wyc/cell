"""Explicit plaintext retrieval. No guest ownership, modes or metadata cross the pipe."""

import argparse
import contextlib
import ctypes
import errno
import hashlib
import io
import os
from pathlib import Path
import re
import resource
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import time

from cell_cli import ArgumentParser
from cell_labels import validate_label
from cell_store import MAX_BLOB, SHA, clean

# Keep the sandboxed reader independent of the guest templates.
MAX_PATHS = 10_000
MAX_TOTAL = 512 * 1024**2

libc = ctypes.CDLL(None, use_errno=True)
ENTRY = struct.Struct(">HBI")
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def parse(argv, once):
    p = ArgumentParser(
        prog="cell export",
        allow_abbrev=False,
        usage="cell export NAME [SOURCE] DEST [OPTIONS] | cell export NAME --list",
        description="Copy untrusted plaintext from a completed outbox. Use cell data export for an encrypted archive.",
    )
    p.add_argument("name", metavar="NAME")
    p.add_argument(
        "paths",
        metavar="PATH",
        nargs="*",
        help="New destination, optionally preceded by an exact outbox file or directory",
    )
    p.add_argument("-w", "--workspace", action=once, help=argparse.SUPPRESS)
    select = p.add_mutually_exclusive_group()
    select.add_argument(
        "--session",
        action=once,
        metavar="ID",
        help="Select a completed session",
    )
    select.add_argument(
        "--private",
        action=once,
        metavar="ID",
        help="Select an incognito package retained with --save-out",
    )
    p.add_argument(
        "--list",
        action="store_true",
        help="Show all paths and sizes on a trusted terminal",
    )
    p.add_argument(
        "--yes",
        action="store_true",
        help="Accept untrusted plaintext without prompting",
    )
    p.add_argument(
        "--patch",
        action="store_true",
        help="Write a unified diff of the saved editable project",
    )
    a = p.parse_intermixed_args(argv)
    if a.patch and (a.session or a.private or len(a.paths) > 1):
        raise ValueError(
            "Use cell export NAME --patch DEST for a saved editable project"
        )
    validate_label(a.name)
    if a.private is not None and a.workspace is not None:
        raise ValueError("A private package has no workspace")
    for sid in (a.session, a.private):
        if sid is not None and not re.fullmatch("[0-9a-f]{32}", sid):
            raise ValueError("Use a full session ID")
    if a.workspace is not None:
        validate_label(a.workspace)
    if a.list:
        if a.paths or a.yes:
            raise ValueError("Use --list alone with the outbox selector")
    elif len(a.paths) not in (1, 2) or not all(a.paths):
        raise ValueError(
            "Use cell export NAME [SOURCE] DEST or cell data export NAME for an encrypted archive"
        )
    a.cmd, a.action = "deliveries", "export"
    return a


def patch_packet(data):
    """Never invoke repository code or Git. Emit bounded, reviewable text."""
    import difflib
    from cell_modes import PATHS

    out = io.BytesIO()
    for name, old, new in PATHS["project_records"](data):
        # Ambiguous patch paths, binary files and huge diffs fail as a unit.
        if any(
            part.casefold() == ".git" for part in name.split("/")
        ) or not re.fullmatch(r"[\w./+@ -]+", name):
            raise ValueError("Unsupported patch path. No patch exported")
        a, b = old or b"", new or b""
        if b"\0" in a or b"\0" in b or len(a) + len(b) > 8 * 1024**2:
            raise ValueError("Binary or oversized change. No patch exported")
        left, right = b"a/" + name.encode(), b"b/" + name.encode()
        out.write(b"diff --git " + left + b" " + right + b"\n")
        if old is None:
            out.write(b"new file mode 100644\n")
            left = b"/dev/null"
        if new is None:
            out.write(b"deleted file mode 100644\n")
            right = b"/dev/null"
        if a.count(b"\n") + b.count(b"\n") > 50000:
            raise ValueError("Too many lines. No patch exported")
        for line in difflib.diff_bytes(
            difflib.unified_diff,
            list(io.BytesIO(a)),
            list(io.BytesIO(b)),
            left + b"\t",
            right + b"\t",
        ):
            out.write(line)
            if not line.endswith(b"\n"):
                out.write(b"\n\\ No newline at end of file\n")
        if out.tell() > 32 * 1024**2:
            raise ValueError("Patch exceeds 32 MiB")
    patch = out.getvalue()
    return packet(
        SHA(data)[:32],
        [("project.patch", "file", 0o600, len(patch), 0, 0, SHA(patch), None, patch)],
    )


def packet(sid, rows):
    """Encode a bounded tree without a general-purpose archive extractor."""
    data = io.BytesIO()
    data.write(sid.encode("ascii"))
    total = 0
    for i, (path, kind, _, size, _, _, digest, link, blob) in enumerate(rows):
        name = path.encode()
        total += size
        if (
            i >= MAX_PATHS
            or not 0 < len(name) < 4096
            or not 0 <= size <= MAX_BLOB
            or total > MAX_TOTAL
            or link is not None
        ):
            raise ValueError("Unsupported outbox entry or quota exceeded")
        if kind == "file":
            if not isinstance(blob, bytes) or len(blob) != size or SHA(blob) != digest:
                raise ValueError("Invalid output file")
        elif kind != "dir" or size or blob is not None:
            raise ValueError("Only regular files and directories can be exported")
        data.write(ENTRY.pack(len(name), int(kind == "file"), size))
        data.write(name)
        if blob:
            data.write(blob)
    data.write(hashlib.sha256(data.getbuffer()).digest())
    return data.getvalue()


def unpack(raw, expected=None):
    content = memoryview(raw)[:-32]
    sid = bytes(content[:32]).decode("ascii")
    if (
        not re.fullmatch("[0-9a-f]{32}", sid)
        or (expected and sid != expected)
        or hashlib.sha256(content).digest() != raw[-32:]
    ):
        raise ValueError("Outbox transfer incomplete or session changed")
    entries = {}
    seen = set()
    offset, total = 32, 0
    while offset < len(content):
        if len(content) - offset < ENTRY.size:
            raise ValueError("Truncated outbox entry")
        length, regular, size = ENTRY.unpack_from(content, offset)
        offset += ENTRY.size
        total += size
        if (
            len(entries) >= MAX_PATHS
            or not 0 < length < 4096
            or size > MAX_BLOB
            or total > MAX_TOTAL
            or regular > 1
            or (not regular and size)
            or offset + length + size > len(content)
        ):
            raise ValueError("Invalid outbox entry")
        name = bytes(content[offset : offset + length]).decode("utf8")
        key = clean(name)
        if (
            key in seen
            or name.count("/") >= 128
            or any(len(p.encode()) > 255 for p in name.split("/"))
        ):
            raise ValueError("Ambiguous or oversized outbox path")
        seen.add(key)
        offset += length
        entries[name] = content[offset : offset + size] if regular else None
        offset += size
    for name in entries:
        parent = name.rpartition("/")[0]
        if parent and (parent not in entries or entries[parent] is not None):
            raise ValueError("Invalid outbox hierarchy")
    if not entries:
        raise ValueError("Empty outbox")
    return sid, entries


def selection(entries, source):
    if source == ".":
        return entries
    name = source.removesuffix("/")
    clean(name)
    if name not in entries:
        raise ValueError("No such output. Use cell export NAME --list")
    if entries[name] is not None:
        if source.endswith("/"):
            raise ValueError("Selected output is a file")
        return {"": entries[name]}
    prefix = name + "/"
    return {
        path[len(prefix) :]: data
        for path, data in entries.items()
        if path.startswith(prefix)
    }


def checked(rc):
    if rc != 0:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code))


def protect(fd, directory):
    # Only newly created objects. Remove inherited ACLs before adding any data.
    if sys.platform == "darwin":
        libc.acl_init.restype = ctypes.c_void_p
        acl = ctypes.c_void_p(libc.acl_init(0))
        if not acl:
            raise ValueError("Cannot initialize private permissions")
        try:
            checked(libc.acl_set_fd_np(fd, acl, 0x100))  # ACL_TYPE_EXTENDED
        finally:
            libc.acl_free(acl)
        quarantine = f"0081;{int(time.time()):x};Cell;".encode("ascii")
        checked(
            libc.fsetxattr(
                fd, b"com.apple.quarantine", quarantine, len(quarantine), 0, 0
            )
        )
    elif sys.platform == "linux":
        for attr in ("system.posix_acl_access", "system.posix_acl_default"):
            if not directory and attr.endswith("default"):
                continue
            try:
                os.removexattr(fd, attr)
            except OSError as exc:
                if exc.errno not in (errno.ENODATA, errno.ENOTSUP):
                    raise
    else:
        raise ValueError("Unsupported export platform")
    os.fchmod(fd, 0o700 if directory else 0o600)


@contextlib.contextmanager
def descend(parent, parts):
    fd = os.dup(parent)
    try:
        for component in parts:
            child = os.open(component, DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def create(parent, name, data):
    if data is None:
        os.mkdir(name, 0o700, dir_fd=parent)
        with descend(parent, [name]) as fd:
            protect(fd, True)
        return
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW
    with os.fdopen(os.open(name, flags, 0o600, dir_fd=parent), "wb") as stream:
        protect(stream.fileno(), False)
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def commit(parent, stage, dest, *, source_fd=None):
    # Atomic no-replace is mandatory, including when a competing directory is empty.
    if sys.platform == "darwin":
        rename, flag = libc.renameatx_np, 4  # RENAME_EXCL
    elif sys.platform == "linux" and hasattr(libc, "renameat2"):
        rename, flag = libc.renameat2, 1  # RENAME_NOREPLACE
    else:
        raise ValueError("Filesystem requires exclusive rename support")
    checked(
        rename(
            parent if source_fd is None else source_fd,
            os.fsencode(stage),
            parent,
            os.fsencode(dest),
            flag,
        )
    )


def publish(dest, entries):
    if "" in entries:
        if len(entries) != 1 or entries[""] is None or os.fspath(dest).endswith("/"):
            raise ValueError("Choose a new file path for the selected file")
    else:
        for path in entries:
            clean(path)
    dest = Path(dest).expanduser()
    if not dest.name or ".." in dest.parts or not str(dest).isprintable():
        raise ValueError("Choose a fresh path without parent traversal")
    clean(dest.name)

    def interrupt(sig, frame):
        raise SystemExit(128 + sig)

    with contextlib.ExitStack() as stack:
        for sig in (signal.SIGHUP, signal.SIGTERM):
            stack.callback(signal.signal, sig, signal.signal(sig, interrupt))
        anchor = os.open(dest.anchor or ".", DIRECTORY)
        stack.callback(os.close, anchor)
        parent = stack.enter_context(
            descend(anchor, dest.parts[bool(dest.anchor) : -1])
        )
        try:
            os.stat(dest.name, dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            raise ValueError("Destination already exists. Choose a new path")
        stage = ".cell-" + secrets.token_hex(16)
        # Own a private sibling so cleanup never follows paths outside it.
        os.mkdir(stage, 0o700, dir_fd=parent)
        owned = os.stat(stage, dir_fd=parent, follow_symlinks=False)
        moved = False
        try:
            with descend(parent, [stage]) as folder:
                if not os.path.samestat(owned, os.fstat(folder)):
                    raise ValueError("Staging directory changed")
                protect(folder, True)
                if "" in entries:
                    create(folder, "file", entries[""])
                else:
                    for path in sorted(entries):
                        *parts, leaf = path.split("/")
                        with descend(folder, parts) as fd:
                            create(fd, leaf, entries[path])
                if "" in entries:
                    commit(parent, "file", dest.name, source_fd=folder)
                else:
                    if not os.path.samestat(
                        owned, os.stat(stage, dir_fd=parent, follow_symlinks=False)
                    ):
                        raise ValueError("Staging directory changed")
                    commit(parent, stage, dest.name)
                    moved = True
        finally:
            if not moved:
                with contextlib.suppress(FileNotFoundError):
                    if os.path.samestat(
                        owned, os.stat(stage, dir_fd=parent, follow_symlinks=False)
                    ):
                        shutil.rmtree(stage, dir_fd=parent)


def operator(service, args, prefix):
    import cell_prompt
    import cell_transcript

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    if not args.yes:
        cell_transcript.require_terminal("an export")
    cmd = [
        *service,
        *(["--workspace-pipe"] if prefix else []),
        "export",
        args.name,
        "operator",
    ]
    patch = getattr(args, "patch", False)
    if patch:
        cmd.append("--patch")
    for flag, value in (
        ("-w", args.workspace),
        ("--session", args.session),
        ("--private", args.private),
    ):
        if value:
            cmd.extend([flag, value])
    result = subprocess.run(cmd, input=prefix or b"", stdout=subprocess.PIPE)
    if result.returncode:
        raise SystemExit(result.returncode)
    sid, entries = unpack(result.stdout, args.private or args.session)
    if args.list:
        print("\033[?1049h\033[2J\033[H", end="", flush=True)
        try:
            if patch:
                body = entries["project.patch"]
                print("Saved project changes" if body else "No project changes")
                for line in body.splitlines():
                    print(ascii(line.decode("utf-8", "replace"))[1:-1])
            else:
                print("Outbox", sid)
                for name, data in sorted(entries.items()):
                    print("dir" if data is None else f"{len(data):,} B", ascii(name))
            cell_prompt.ask("Return to close.", output=sys.stdout)
        finally:
            print("\033[0m\033[2J\033[H\033[?1049l", end="", flush=True)
        return
    source = (
        "project.patch" if patch else args.paths[0] if len(args.paths) == 2 else "."
    )
    entries = selection(entries, source)
    files = [len(data) for data in entries.values() if data is not None]
    print(
        f"Session {sid}. Export {len(files)} files, {sum(files):,} bytes to {ascii(args.paths[-1])}.",
        file=sys.stderr,
    )
    print(
        "Untrusted plaintext. Hooks and configuration can affect shells and editors. Choose a location outside trusted projects. No content screening.",
        file=sys.stderr,
    )
    if (
        not args.yes
        and cell_prompt.ask("Type export to continue, or Return to cancel. ")
        != "export"
    ):
        raise SystemExit("Export cancelled.")
    publish(args.paths[-1], entries)
    print("Export complete. Encrypted original unchanged.", file=sys.stderr)

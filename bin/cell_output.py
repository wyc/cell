"""Review one encrypted output. Never invoke a host document parser."""

import hashlib
import json
import os
from pathlib import Path
import re
import resource
import struct
import subprocess
import sys
from types import SimpleNamespace

import cell_prompt
import cell_transcript
from cell_reader import review
from cell_store import SHA, directory_secret, report_names
from cell_workspace import MAX_PATHS, MAX_TOTAL

SIDE = 160
PIXELS = SIDE * SIDE * 3
LIMIT = 64 * 1024**2
HEADER = struct.Struct(">32s32sI")
TYPES = {
    "pdf": b"%PDF-",
    "png": b"\x89PNG\r\n\x1a\n",
    "jpg": b"\xff\xd8\xff",
    "jpeg": b"\xff\xd8\xff",
}


TEXT = {"md", "log", "txt"}


def valid_text(name, data):
    return (
        bool(data)
        and review(name, "file", 0o600, data)[0] == "text"
        and not directory_secret(data)
        and not directory_secret(name.encode())
    )


def kind(name):
    if name.rsplit(".", 1)[-1] in TEXT:
        report_names([name])
        return name.rsplit(".", 1)[-1]
    if (
        not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\.(?:pdf|png|jpe?g)", name)
        or ".." in name
    ):
        raise ValueError("Choose a simple top-level report, PDF or image filename")
    return name.rsplit(".", 1)[1]


NOTICES = {
    "draft": "A newer interrupted draft exists. Use --draft to review it.",
    "incomplete": "A newer session ended without a confirmed outbox.",
    "pending": "A newer run needs recovery. Run cell workspace chats first.",
    "empty": "Skipped a newer empty outbox.",
}


def latest_outbox(states, *, draft=False):
    """Select from newest-first metadata without opening earlier deliveries."""
    wanted = "draft" if draft else "complete"
    skipped = []
    for sid, state in states.items():
        if state == wanted:
            return sid, skipped
        if (
            state in NOTICES
            and state not in skipped
            and (not draft or state == "pending")
        ):
            skipped.append(state)
    return None, skipped


def select(workspace, session, markers, *, draft=False, folio=True, action="ls"):
    states = workspace.outbox_states()
    wanted = "draft" if draft else "complete"
    skipped = []
    if session is None:
        session, skipped = latest_outbox(states, draft=draft)
        if session is None and skipped:
            if "draft" in skipped:
                raise ValueError(
                    "No completed outbox. Use --draft to review interrupted output."
                )
            if "pending" in skipped:
                raise ValueError(
                    "Check cell workspace recovery NAME before reopening the pending session."
                )
            raise ValueError(
                "No completed outbox with files. Check cell workspace ls NAME --verbose."
            )
        if action != "ls" and set(skipped) - {"empty"}:
            detail = " ".join(NOTICES[s] for s in skipped)
            raise ValueError(
                f"{detail} To review the earlier output, add --session {session}."
            )
    if (
        not session
        or states.get(session) != wanted
        or not re.fullmatch("[a-f0-9]{32}", session)
    ):
        if states.get(session) == "draft":
            raise ValueError("Interrupted draft available. Use --draft to review it.")
        if states.get(session) == "empty":
            raise ValueError("The selected session has an empty outbox.")
        raise ValueError(
            "No matching encrypted draft. Check cell workspace ls NAME --verbose."
            if draft
            else "No matching completed outbox. Use cell output ls NAME --draft to check interrupted work."
        )
    rows = workspace.outbox(
        session, SimpleNamespace(max_files=MAX_PATHS, max_bytes=MAX_TOTAL), markers
    )
    if not rows:
        raise ValueError("No encrypted outbox for this session")
    files = {}
    for name, entry, mode, size, _, _, digest, link, blob in rows:
        if entry != "file":
            continue
        try:
            ext = kind(name)
        except ValueError:
            continue
        if (
            link is not None
            or mode & 0o7111
            or not 0 < size <= LIMIT
            or len(blob) != size
            or (
                not valid_text(name, blob)
                if ext in TEXT
                else not folio or not blob.startswith(TYPES[ext])
            )
            or SHA(blob) != digest
        ):
            continue
        if name in files:
            raise ValueError("Duplicate outbox entry")
        files[name] = blob
    return session, files, skipped


def text_packet(session, data):
    return (
        HEADER.pack(session.encode(), hashlib.sha256(data).digest(), len(data)) + data
    )


def unpack_text(name, raw):
    if len(raw) < HEADER.size or kind(name) not in TEXT:
        raise ValueError("Incomplete report transfer")
    sid, digest, size = HEADER.unpack_from(raw)
    data = raw[HEADER.size :]
    if (
        not re.fullmatch(rb"[a-f0-9]{32}", sid)
        or size != len(data)
        or hashlib.sha256(data).digest() != digest
        or not valid_text(name, data)
    ):
        raise ValueError("Invalid report transfer")
    return sid.decode(), digest.hex(), size, None, data


def excerpt(data, cols, lines):
    # Only printable UTF-8. Normalize CR, bound both dimensions and indent
    # every line so file content stays distinct from the confirmation prompt.
    if cols < 40 or lines < 12:
        raise ValueError("Enlarge the terminal to review this file")
    text = data.decode("utf-8-sig")[:8192].replace("\t", "    ")
    for line in text.splitlines()[: (lines - 8) // 2]:
        yield "  | " + line[: (cols - 6) // 2]


def packet(session, data, pixels, save):
    if len(pixels) != PIXELS:
        raise ValueError("Folio returned an incomplete preview")
    return (
        HEADER.pack(session.encode(), hashlib.sha256(data).digest(), len(data))
        + pixels
        + (data if save else b"")
    )


def unpack(raw, save):
    if len(raw) < HEADER.size + PIXELS:
        raise ValueError("Incomplete output transfer")
    sid, digest, size = HEADER.unpack_from(raw)
    pixels = raw[HEADER.size : HEADER.size + PIXELS]
    body = raw[HEADER.size + PIXELS :]
    if (
        not re.fullmatch(rb"[a-f0-9]{32}", sid)
        or not 0 < size <= LIMIT
        or (save and (len(body) != size or hashlib.sha256(body).digest() != digest))
        or (not save and body)
    ):
        raise ValueError("Invalid output transfer")
    return sid.decode(), digest.hex(), size, pixels, body


def raster(pixels, cols, lines):
    # Convert fixed-size raw pixels to terminal colors. No guest-supplied controls.
    width = min(SIDE, cols - 2, (lines - 9) * 2) // 2 * 2
    if width < 12:
        raise ValueError("Enlarge the terminal to review this file")

    def rgb(x, y):
        offset = 3 * ((y * SIDE // width) * SIDE + x * SIDE // width)
        return ";".join(map(str, pixels[offset : offset + 3]))

    for y in range(0, width, 2):
        yield (
            "".join(
                f"\033[38;2;{rgb(x, y)};48;2;{rgb(x, y + 1)}m▀" for x in range(width)
            )
            + "\033[0m"
        )


def publish(dest, name, data):
    """Only an operator-selected, new directory. Publish the complete file once."""
    if kind(name) in TEXT and not valid_text(name, data):
        raise ValueError("Invalid report")
    dest = Path(dest).expanduser()
    if not dest.name or any(part.startswith(".") for part in dest.parts):
        raise ValueError("Choose a new non-hidden directory without parent traversal")
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    parent = os.open(dest.anchor or ".", flags)
    try:
        for part in dest.parts[bool(dest.anchor) : -1]:
            child = os.open(part, flags, dir_fd=parent)
            os.close(parent)
            parent = child
        os.mkdir(dest.name, 0o700, dir_fd=parent)
        directory = os.open(dest.name, flags, dir_fd=parent)
        try:
            fd = os.open(
                ".partial",
                os.O_WRONLY | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=directory,
            )
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.link(
                    ".partial",
                    name,
                    src_dir_fd=directory,
                    dst_dir_fd=directory,
                    follow_symlinks=False,
                )
            finally:
                os.unlink(".partial", dir_fd=directory)
        finally:
            os.close(directory)
    finally:
        os.close(parent)


def operator(service, args, prefix):
    cell_transcript.require_terminal("an outbox")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    cmd = [
        *service,
        *(["--workspace-pipe"] if prefix else []),
        "output",
        args.action,
        args.name,
        "-w",
        args.workspace,
    ]
    if args.draft:
        cmd.append("--draft")
    if args.session:
        cmd += ["--session", args.session]
    save = args.action == "save"
    if args.action != "ls":
        kind(args.file)
        cmd += [args.file, "--page", str(args.page)]
        if save:
            # The service never receives a host output path.
            cmd += ["--output", "operator"]
    if save and os.path.lexists(args.output):
        raise ValueError("Choose a new directory for the reviewed original")
    result = subprocess.run(cmd, input=prefix or b"", stdout=subprocess.PIPE)
    if result.returncode:
        raise SystemExit(result.returncode)
    raw = result.stdout
    print("\033[?1049h\033[2J\033[H", end="", flush=True)
    try:
        if args.draft:
            print("INTERRUPTED DRAFT. Content may be incomplete.")
        if args.action == "ls":
            sid, entries, skipped = json.loads(raw)
            if not re.fullmatch("[a-f0-9]{32}", sid) or (
                args.session and args.session != sid
            ):
                raise ValueError("Invalid session")
            for state in skipped:
                if state not in NOTICES:
                    raise ValueError("Invalid outbox status")
                print(NOTICES[state])
            print("Draft" if args.draft else "Completed outbox", sid)
            if set(skipped) - {"empty"}:
                print(f"To select this earlier output, add --session {sid}.")
            for name, size in entries:
                kind(name)
                print(f"{name}   {int(size):,} bytes")
            if not entries:
                print("No eligible files in this session.")
            cell_prompt.ask("Return to close.", output=sys.stdout)
            return
        is_text = kind(args.file) in TEXT
        sid, digest, size, pixels, body = (
            unpack_text(args.file, raw) if is_text else unpack(raw, save)
        )
        if args.session and args.session != sid:
            raise ValueError("Wrong work session")
        if not args.session and not args.draft:
            print("Latest nonempty completed outbox")
        page = "" if is_text else f"   Page {args.page}"
        print(f"{args.file}{page}   {size:,} bytes   Session {sid}")
        if is_text:
            print("Report excerpt")
            print(*excerpt(body, *os.get_terminal_size(1)), sep="\n")
        else:
            print(*raster(pixels, *os.get_terminal_size(1)), sep="\n")
        print("SHA-256", digest)
        if not save:
            cell_prompt.ask("Return to close.", output=sys.stdout)
            return
        print("Partial preview. Treat the entire original as untrusted.")
        confirm = "save draft" if args.draft else "save"
        if (
            cell_prompt.ask(
                f"Type {confirm} to release the entire untrusted file, or Return to cancel. ",
                output=sys.stdout,
            )
            != confirm
        ):
            return
    finally:
        print("\033[0m\033[2J\033[H\033[?1049l", end="", flush=True)
    publish(args.output, args.file, body)
    print("Saved the reviewed original. The encrypted outbox is unchanged.")

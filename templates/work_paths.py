"""Work tree validation shared by the host store and isolated guest runner."""

import unicodedata

MAX_PATHS = 10_000
MAX_SNAPSHOT_PATHS = 100_000
MAX_FILE = 256 * 1024**2
MAX_TOTAL = 512 * 1024**2
MAX_HISTORY = 4 * 1024**2

# Stable exit statuses for the guest collector. Only these categories cross
# the VM boundary, never a failing pathname or exception text.
SAVE_CODES = {
    "changed": 71,
    "unsupported": 72,
    "size_limit": 73,
    "path_limit": 74,
    "permissions": 75,
    "name": 76,
}

_RESERVED = frozenset(
    """
    agents.md agents.override.md claude.md gemini.md copilot-instructions.md
    instructions.md skill.md package.json node_modules hooks plugins credentials
    credentials.json auth.json id_rsa id_ed25519 id_ecdsa id_dsa makefile dockerfile
    bunfig.toml tsconfig.json jsconfig.json sitecustomize.py usercustomize.py
""".split()
)
_ACTIVE = (
    ".app",
    ".command",
    ".workflow",
    ".terminal",
    ".scpt",
    ".scptd",
    ".action",
    ".osax",
    ".pkg",
    ".mpkg",
    ".exe",
    ".com",
    ".bat",
    ".cmd",
    ".ps1",
    ".sh",
    ".bash",
    ".zsh",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".pth",
    ".dll",
    ".so",
    ".dylib",
)
_EXECUTABLE = (
    b"#!",
    b"\x7fELF",
    b"MZ",
    b"\xfe\xed\xfa\xce",
    b"\xfe\xed\xfa\xcf",
    b"\xce\xfa\xed\xfe",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
)


def clean(path):
    if (
        not isinstance(path, str)
        or not path
        or len(path.encode()) >= 4096
        or "\\" in path
        or ":" in path
    ):
        raise ValueError("unsafe name")
    for part in path.split("/"):
        if (
            not part
            or len(part.encode()) > 255
            or part != part.strip()
            or part.endswith(".")
            or any(unicodedata.category(c).startswith("C") for c in part)
        ):
            raise ValueError("unsafe path component")
    return unicodedata.normalize("NFC", path).casefold()


def snapshot_path(path, entries):
    """Reserve every prefix, rejecting file/directory and case/Unicode aliases."""
    parts = path.split("/")
    key = clean(path)
    if (
        len(parts) > 64
        or key.split("/")[0] == "request.txt"
        or any(part.startswith("-") for part in parts)
    ):
        raise ValueError("Unsafe or reserved snapshot path (request.txt is reserved)")
    for i in range(1, len(parts) + 1):
        prefix = "/".join(parts[:i])
        identity = unicodedata.normalize("NFC", prefix).casefold()
        directory = i < len(parts)
        if identity in entries:
            if not directory or entries[identity] != (prefix, True):
                raise ValueError("Conflicting snapshot paths")
        else:
            entries[identity] = (prefix, directory)
            if len(entries) > MAX_SNAPSHOT_PATHS:
                raise ValueError("Snapshot exceeds 100,000 files and directories")


def work_path(path):
    key = clean(path)
    if any(
        part.startswith((".", "opencode.json"))
        or part in _RESERVED
        or part.endswith(_ACTIVE)
        for part in key.split("/")
    ):
        raise ValueError("reserved work path")
    return key


def work_content(prefix):
    if prefix.startswith(_EXECUTABLE):
        raise ValueError("executable work content")


# A synthetic work entry carried by the existing authenticated checkpoint.
# Its content is data, never a tar archive, shell command or Git instruction.
PROJECT = "cell-project-v1.delta"
PROJECT_MAGIC = b"CELL-COW1\n"


def project_records(data, baseline=None):
    """Decode bounded before/after pairs. None means a missing file."""
    import io
    import re
    import struct

    if len(data) > MAX_FILE or not data.startswith(PROJECT_MAGIC):
        raise ValueError("Invalid project checkpoint")
    src = io.BytesIO(data[len(PROJECT_MAGIC) :])
    identity = src.read(64)
    if not re.fullmatch(b"[0-9a-f]{64}", identity):
        raise ValueError("Invalid project identity")
    if baseline is not None and baseline.encode() != identity:
        raise ValueError(
            "Project source changed. Reattach the original snapshot or choose another cell."
        )
    # A deleted path can become a directory or be replaced with another
    # spelling. Validate each tree separately, never their union.
    original, edited, seen = {}, {}, set()
    while header := src.read(10):
        if len(header) != 10:
            raise ValueError("Incomplete project header")
        length, old, new = struct.unpack(">Hii", header)
        raw = src.read(length)
        if len(raw) != length or min(old, new) < -1 or max(old, new) > MAX_FILE:
            raise ValueError("Invalid project entry")
        name = raw.decode("utf-8")
        if name in seen:
            raise ValueError("Duplicate project change")
        seen.add(name)
        if old >= 0:
            snapshot_path(name, original)
        if new >= 0:
            snapshot_path(name, edited)
        before = src.read(old) if old >= 0 else None
        after = src.read(new) if new >= 0 else None
        if (
            before is not None
            and len(before) != old
            or after is not None
            and len(after) != new
            or before == after
        ):
            raise ValueError("Invalid project change")
        yield name, before, after


def project_delta(base_fd, merged_fd, identity):
    """Scan via pinned dirfds after privilege drop, rejecting links and races."""
    import os
    import stat
    import struct

    def fail(error):
        raise error

    def files(root):
        entries, found = {}, {}
        total = 0
        device = os.fstat(root).st_dev
        for folder, dirs, names, fd in os.fwalk(".", dir_fd=root, onerror=fail):
            if folder.count("/") >= 64 or os.fstat(fd).st_dev != device:
                raise ValueError("unsupported live workspace entry")
            for d in dirs:
                if not stat.S_ISDIR(
                    os.stat(d, dir_fd=fd, follow_symlinks=False).st_mode
                ):
                    raise ValueError("unsupported live workspace entry")
            for name in names:
                rel = os.path.join(folder, name)[2:]
                snapshot_path(rel, entries)
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (
                    not stat.S_ISREG(st.st_mode)
                    or st.st_nlink != 1
                    or st.st_dev != device
                ):
                    raise ValueError("unsupported live workspace entry")
                total += st.st_size
                if total > MAX_TOTAL or st.st_size > MAX_FILE:
                    raise ValueError("collection quota exceeded")
                found[rel] = st
        return found

    def read_one(root, name, info):
        if info is None:
            return None
        parts = name.split("/")
        parent = os.dup(root)
        try:
            for part in parts[:-1]:
                nxt = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                os.close(parent)
                parent = nxt
            fd = os.open(
                parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent
            )
            with os.fdopen(fd, "rb") as src:
                for phase in range(2):
                    st = os.fstat(fd)
                    if (
                        not os.path.samestat(st, info)
                        or st.st_ctime_ns != info.st_ctime_ns
                        or st.st_nlink != 1
                    ):
                        raise ValueError("live workspace changed")
                    if not phase:
                        data = src.read(info.st_size + 1)
                if len(data) != info.st_size:
                    raise ValueError("live workspace changed")
                return data
        finally:
            os.close(parent)

    old, new = files(base_fd), files(merged_fd)
    result = bytearray(PROJECT_MAGIC + identity)
    # Both replay and Git patches must remove obsolete files before creating
    # replacements. Legacy deltas had no conflicting cross-tree paths.
    for name in sorted(old.keys() - new.keys()) + sorted(new):
        a = read_one(base_fd, name, old.get(name))
        b = read_one(merged_fd, name, new.get(name))
        if a == b:
            continue
        path = name.encode()
        lengths = [len(item) if item is not None else -1 for item in (a, b)]
        if len(result) + 10 + len(path) + sum(max(0, n) for n in lengths) > MAX_FILE:
            raise ValueError("collection quota exceeded")
        result.extend(struct.pack(">Hii", len(path), *lengths))
        result.extend(path)
        result.extend(a or b"")
        result.extend(b or b"")
    data = bytes(result)
    for _ in project_records(data):
        pass
    return data

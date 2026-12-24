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

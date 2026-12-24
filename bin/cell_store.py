"""Bounded in-memory transfer. Guest names are data, never host staging paths."""

import hashlib
import io
import json
import mimetypes
import os
import re
import sqlite3
import stat
import tarfile
import unicodedata
from datetime import datetime, timezone

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"CELL\x02GCM"
MAX_DB = 2 * 1024**3 - 1024
MAX_BLOB = 256 * 1024**2
MAX_LOG = 128 * 1024**2
MAX_ROWS = 100000
INGEST_CODES = {
    "protected": 81,
    "name": 82,
    "path_limit": 83,
    "size_limit": 84,
    "unsupported": 85,
}


def ingest_reason(exc):
    return {
        "possible credential detected, release blocked": "protected",
        "canary detected, release blocked": "protected",
        "unsafe name": "name",
        "unsafe path component": "name",
        "reserved or duplicate path": "name",
        "invalid parent directory": "name",
        "too many entries": "path_limit",
        "invalid entry size": "size_limit",
        "outbox too large": "size_limit",
        "unsupported entry": "unsupported",
    }.get(str(exc))


RESERVED = {
    ".egress-allow.txt",
    ".egress-proxy.jsonl",
    ".egress-dnsmasq.log",
    "attestation.jsonl",
}
SECRET = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|\b(?:gh[pousr]_[A-Za-z0-9]{30,}|AKIA[A-Z0-9]{16}|sk-[a-zA-Z0-9_-]{24,})"
)


_DIRECTORY_TOKEN = re.compile(
    rb"\b(?:github_pat_[A-Za-z0-9_]{30,}|ASIA[A-Z0-9]{16}|AIza[A-Za-z0-9_-]{35}|"
    rb"xox[baprs]-[A-Za-z0-9-]{20,}|glpat-[A-Za-z0-9_-]{20,}|npm_[A-Za-z0-9]{30,}|"
    rb"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{16,})"
)


def report_names(names):
    """Only operator-selected, flat, portable report names can cross automatically."""
    if (
        not 1 <= len(names) <= 16
        or any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}\.(?:md|txt|log)", name)
            or ".." in name
            or name.lower()
            in {
                "agents.md",
                "claude.md",
                "gemini.md",
                "copilot-instructions.md",
                "instructions.md",
                "skill.md",
                "notes.md",
            }
            for name in names
        )
        or len({name.lower() for name in names}) != len(names)
    ):
        raise ValueError(
            "Choose 1 to 16 unique, simple .md, .txt or .log filenames for --release"
        )
    return set(names)


def directory_secret(data):
    return SECRET.search(data) or _DIRECTORY_TOKEN.search(data)


def SHA(data):
    return hashlib.sha256(data).hexdigest()


def read(path, maximum=MAX_LOG):
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > maximum:
            raise ValueError("invalid or oversized file")
        data = f.read(maximum + 1)
        if len(data) != st.st_size:
            raise ValueError("file changed during read")
        return data


def seal(data, key):
    nonce = os.urandom(12)
    return MAGIC + nonce + AESGCM(key).encrypt(nonce, data, MAGIC)


def unseal(data, key):
    if not data.startswith(MAGIC) or len(data) < 36:
        raise ValueError("unknown envelope, old CBC exports require --legacy")
    try:
        return AESGCM(key).decrypt(data[8:20], data[20:], MAGIC)
    except InvalidTag as exc:
        raise ValueError("package authentication failed") from exc


def check_markers(data, markers):
    if any(m and m in data for m in markers):
        raise ValueError("canary detected, release blocked")


def scan(data, markers):
    check_markers(data, markers)
    if SECRET.search(data):
        raise ValueError("possible credential detected, release blocked")


def clean(path):
    if not path or len(path) > 4096 or any(x in path for x in ("\\", ":")):
        raise ValueError("unsafe name")
    for part in path.split("/"):
        if (
            not part
            or part in (".", "..")
            or part != part.strip()
            or part.endswith(".")
            or any(unicodedata.category(c).startswith("C") for c in part)
        ):
            raise ValueError("unsafe path component")
    return unicodedata.normalize("NFC", path).casefold()


def archive(stream, max_files, max_bytes, markers, *, guest_paths=False):
    """Read ustar directly, optionally allowing Cell's single PAX path record."""
    rows = []
    seen = {}
    total = 0

    def take(n):
        data = stream.read(n)
        if len(data) != n:
            raise ValueError("incomplete archive")
        return data

    if not 0 < max_files <= MAX_ROWS or not 0 < max_bytes <= 1024**3:
        raise ValueError("invalid quotas")
    for i in range(max_files + 2):
        block = take(512)
        if not any(block):
            if not i or any(take(512)):
                raise ValueError("incomplete archive")
            tail = stream.read(10241)
            if len(tail) > 10240 or any(tail):
                raise ValueError("unexpected trailing archive data")
            return rows
        info = tarfile.TarInfo.frombuf(block, "utf-8", "strict")
        if i == 0:
            if info.name != "out" or not info.isdir() or info.size:
                raise ValueError("outbox must be a real directory")
            continue
        if i > max_files:
            raise ValueError("too many entries")
        if guest_paths and info.type == tarfile.XHDTYPE:
            # Do not invoke a general PAX parser. Only the path may vary,
            # never size, link targets, global state or the next record type.
            if info.name != "././@PaxHeader" or not 0 < info.size <= 4128:
                raise ValueError("invalid guest path header")
            record = take(info.size)
            prefix = f"{info.size} path=".encode()
            if (
                not record.startswith(prefix)
                or not record.endswith(b"\n")
                or any(take(-info.size % 512))
            ):
                raise ValueError("invalid guest path record")
            info = tarfile.TarInfo.frombuf(take(512), "utf-8", "strict")
            if info.name != "out/entry" or info.type not in (
                tarfile.REGTYPE,
                tarfile.DIRTYPE,
            ):
                raise ValueError("invalid guest path entry")
            info.name = record[len(prefix) : -1].decode("utf-8")
        if not info.name.startswith("out/"):
            raise ValueError("outside outbox")
        p = info.name[4:]
        if guest_paths and (
            len(p.encode()) >= 4096
            or any(len(part.encode()) > 255 for part in p.split("/"))
        ):
            raise ValueError("unsafe name")
        k = clean(p)
        if k in seen or k.split("/")[0] in RESERVED:
            raise ValueError("reserved or duplicate path")
        if "/" in k and seen.get(k.rsplit("/", 1)[0]) != "dir":
            raise ValueError("invalid parent directory")
        if info.type not in (
            tarfile.REGTYPE,
            tarfile.AREGTYPE,
            tarfile.DIRTYPE,
            tarfile.SYMTYPE,
        ):
            raise ValueError("unsupported entry")
        kind = "dir" if info.isdir() else "symlink" if info.issym() else "file"
        seen[k] = kind
        if info.size < 0 or info.size > MAX_BLOB or (kind != "file" and info.size):
            raise ValueError("invalid entry size")
        total += info.size
        if total > max_bytes:
            raise ValueError("outbox too large")
        blob = take(info.size) if kind == "file" else None
        take(-info.size % 512)
        target = info.linkname if info.issym() else None
        scan((p + "\n" + (target or "")).encode(), markers)
        if blob is not None:
            scan(blob, markers)
        rows.append(
            (
                p,
                kind,
                info.mode,
                info.size,
                info.mtime,
                mimetypes.types_map.get(
                    os.path.splitext(p)[1].lower(), "application/octet-stream"
                ),
                SHA(blob) if blob is not None else None,
                target,
                blob,
            )
        )
    raise ValueError("too many entries")


def manifest(rows):
    # Include file metadata and verified content hashes in the signed summary.
    return SHA(json.dumps(sorted(r[:8] for r in rows), separators=(",", ":")).encode())


def database(rows, name, model, audit=b"", trace=b"", logs=None, cap=0, extra=None):
    if cap < 0:
        raise ValueError("invalid trace quota")
    con = sqlite3.connect(":memory:")
    try:
        con.executescript("""
        PRAGMA temp_store=MEMORY;
        PRAGMA application_id=0x43454C4C;
        PRAGMA user_version=2;
        CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE files(path TEXT PRIMARY KEY,type TEXT,mode INTEGER,size INTEGER,mtime INTEGER,media_type TEXT,sha256 TEXT,target TEXT,blob BLOB);
        CREATE TABLE audit(line INTEGER PRIMARY KEY,json TEXT NOT NULL);
        CREATE TABLE trace(line INTEGER PRIMARY KEY,json TEXT NOT NULL);
        CREATE TABLE evidence(name TEXT PRIMARY KEY,data BLOB NOT NULL);
        """)
        con.executemany("INSERT INTO files VALUES(?,?,?,?,?,?,?,?,?)", rows)
        con.executemany("INSERT INTO evidence VALUES(?,?)", (logs or {}).items())
        meta = dict(
            schema_version=2,
            cell=name,
            model=model,
            created=datetime.now(timezone.utc).isoformat(),
            file_count=sum(r[1] == "file" for r in rows),
            total_bytes=sum(r[3] for r in rows),
            symlinks=sum(r[1] == "symlink" for r in rows),
            manifest=manifest(rows),
            **(extra or {}),
        )
        for table, data in [("audit", audit), ("trace", trace)]:
            size = count = 0
            for line in io.BytesIO(data):
                line = line.removesuffix(b"\n").removesuffix(b"\r")
                if not line:
                    continue
                if table == "trace" and cap and size + len(line) + 1 > cap:
                    meta["trace_truncated"] = "true"
                    break
                if count >= MAX_ROWS or len(line) > 16 * 1024**2:
                    raise ValueError("oversized evidence")
                count += 1
                size += len(line) + 1
                con.execute(f"INSERT INTO {table} VALUES (?,?)", (count, line.decode()))
            meta[table + "_lines"] = count
            meta[table + "_bytes"] = size
        con.executemany(
            "INSERT INTO meta VALUES(?,?)", [(k, str(v)) for k, v in meta.items()]
        )
        con.commit()
        raw = con.serialize()
        if len(raw) > MAX_DB:
            raise ValueError("oversized package")
        return raw, meta
    finally:
        con.close()

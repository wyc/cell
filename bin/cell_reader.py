"""SQLite review process. Receives the authenticated bytes via stdin."""

import argparse
import json
import os
import sqlite3
import stat
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cell_store import MAX_BLOB, MAX_DB, MAX_ROWS, RESERVED, SHA, clean, manifest
from cell_store import directory_secret, report_names


def check(test, msg):
    if not test:
        raise ValueError(msg)


def open_db(raw):
    check(
        len(raw) <= MAX_DB and raw.startswith(b"SQLite format 3\0"), "invalid database"
    )
    c = sqlite3.connect(":memory:")
    c.deserialize(raw)
    for option, value in [
        ("DEFENSIVE", True),
        ("TRUSTED_SCHEMA", False),
        ("ENABLE_LOAD_EXTENSION", False),
    ]:
        flag = getattr(sqlite3, "SQLITE_DBCONFIG_" + option, None)
        if flag is not None:
            c.setconfig(flag, value)
            check(c.getconfig(flag) == value, "SQLite configuration failed")
        elif value:
            raise ValueError("SQLite defensive mode required")
    c.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_BLOB + 65536)
    c.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 64)
    c.execute("PRAGMA query_only=ON")
    c.execute("PRAGMA temp_store=MEMORY")
    check(
        c.execute("PRAGMA application_id").fetchone() == (0x43454C4C,), "wrong database"
    )
    tables = {
        "meta": "key value",
        "files": "path type mode size mtime media_type sha256 target blob",
        "audit": "line json",
        "trace": "line json",
        "evidence": "name data",
    }
    found = set()
    for kind, name, sql in c.execute(
        "SELECT type,name,sql FROM sqlite_schema WHERE sql IS NOT NULL"
    ):
        check(
            kind == "table"
            and name in tables
            and sql.upper().startswith("CREATE TABLE "),
            "unexpected schema",
        )
        found.add(name)
        check(
            [r[1] for r in c.execute(f'PRAGMA table_xinfo("{name}")')]
            == tables[name].split(),
            "unexpected fields",
        )
        check(
            c.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] <= MAX_ROWS,
            "row limit exceeded",
        )
    check({"meta", "files", "audit"} <= found, "missing tables")
    check(
        c.execute("PRAGMA integrity_check(1)").fetchone() == ("ok",),
        "integrity check failed",
    )
    c.set_authorizer(
        lambda op, name, *_: (
            sqlite3.SQLITE_OK
            if op == sqlite3.SQLITE_SELECT
            or (op == sqlite3.SQLITE_READ and name in found)
            else sqlite3.SQLITE_DENY
        )
    )
    return c


def dangerous(path):
    return any(
        p == ".git"
        or p in RESERVED
        or p.endswith(
            (
                ".command",
                ".app",
                ".workflow",
                ".terminal",
                ".scpt",
                ".scptd",
                ".pkg",
                ".mpkg",
                ".action",
                ".osax",
            )
        )
        for p in clean(path).split("/")
    )


def review(path, kind, mode, blob):
    parts = clean(path).split("/")
    if kind not in ("dir", "file") or dangerous(path):
        return "hold", "unsupported path or type"
    if any(
        x.startswith(".")
        or x
        in (
            "agents.md",
            "claude.md",
            "gemini.md",
            "copilot-instructions.md",
            "instructions.md",
            "skill.md",
            "notes.md",
        )
        for x in parts
    ):
        return "hold", "hidden or instruction path"
    if kind == "dir":
        return "directory", "directory"
    if mode & 0o7111:
        return "hold", "executable or special permissions"
    if not parts[-1].endswith((".txt", ".md", ".log")):
        return "hold", "outside text allowlist"
    if len(blob) > 8 * 1024**2:
        return "hold", "large file"
    try:
        text = blob.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "hold", "binary or unknown encoding"
    if any(
        ch not in "\n\r\t" and unicodedata.category(ch).startswith("C") for ch in text
    ):
        return "hold", "control characters"
    if (
        text.lstrip()
        .lower()
        .startswith(
            ("#!", "%pdf", "<?xml", "<!doctype", "<html", "<script", "<svg", "{\\rtf")
        )
    ):
        return "hold", "active or mismatched content"
    return "text", "plain UTF-8 candidate"


def extract(root, path, blob, force):
    """Walk components relative to pinned descriptors. Never truncate in place."""
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        parts = path.split("/")
        for component in parts if blob is None else parts[:-1]:
            try:
                os.mkdir(component, 0o700, dir_fd=fd)
            except FileExistsError:
                pass
            child = os.open(component, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        if blob is None:
            return
        name = parts[-1]
        tmp = ".cell-" + os.urandom(16).hex()
        with os.fdopen(
            os.open(
                tmp,
                os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                0o600,
                dir_fd=fd,
            ),
            "wb",
        ) as f:
            try:
                f.write(blob)
                f.flush()
                if force:
                    try:
                        check(
                            stat.S_ISREG(
                                os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode
                            ),
                            "unsafe destination",
                        )
                    except FileNotFoundError:
                        pass
                    os.replace(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
                    tmp = None
                else:
                    os.link(
                        tmp, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False
                    )
            finally:
                if tmp:
                    os.unlink(tmp, dir_fd=fd)
    finally:
        os.close(fd)


def output(s):
    return "".join(
        ch if ch in "\n\t" or not unicodedata.category(ch).startswith("C") else "�"
        for ch in s
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("mode")
    p.add_argument("--path")
    p.add_argument("--dest")
    p.add_argument("--public")
    p.add_argument("--approve-sha256")
    p.add_argument("--session")
    p.add_argument("--generation")
    p.add_argument("--cell")
    p.add_argument("--release", action="append", default=[])
    for opt in ("force", "json"):
        p.add_argument("--" + opt, action="store_true")
    a = p.parse_args()
    c = open_db(sys.stdin.buffer.read(MAX_DB + 1))
    meta = dict(c.execute("SELECT key,value FROM meta"))
    reports = a.mode == "extract-reports"
    if reports:
        allowed = report_names(a.release)
        check(
            meta.get("scope") == "deliverables"
            and meta.get("session") == a.session
            and meta.get("cell") == a.cell
            and "manifest" in meta
            and not (a.force or a.approve_sha256 or a.path),
            "wrong report package",
        )
    if a.mode == "info":
        print(json.dumps(meta, indent=2))
        return
    if a.mode in ("audit", "trace"):
        if a.json:
            print("[")
        for i, (line,) in enumerate(
            c.execute(f"SELECT json FROM {a.mode} ORDER BY line")
        ):
            json.loads(line)
            if a.json and i:
                print(",")
            print(output(line))
        if a.json:
            print("]")
        return
    rows = []
    seen = set()
    for row in c.execute(
        "SELECT path,type,mode,size,mtime,media_type,sha256,target FROM files ORDER BY path"
    ):
        path, kind, mode, size, mtime, media, sha, target = row
        k = clean(path)
        check(k not in seen, "normalized path collision")
        seen.add(k)
        check(
            kind
            in ("file", "symlink", "dir", "fifo", "char", "block", "other", "socket")
            and 0 <= size <= MAX_BLOB,
            "invalid entry",
        )
        rows.append(row)
    if "manifest" in meta:
        check(manifest(rows) == meta["manifest"], "manifest mismatch")
    if a.mode == "outbox":
        import cell_export

        check(
            meta.get("scope") == "deliverables"
            and a.session
            and meta.get("session") == a.session
            and a.cell
            and meta.get("cell") == a.cell
            and a.generation
            and meta.get("generation") == a.generation
            and "manifest" in meta,
            "wrong private outbox",
        )
        sys.stdout.buffer.write(
            cell_export.packet(
                a.session,
                (
                    (
                        *row,
                        c.execute(
                            "SELECT blob FROM files WHERE path=?", (row[0],)
                        ).fetchone()[0],
                    )
                    for row in rows
                ),
            )
        )
        return
    if a.mode == "list":
        items = [
            dict(path=r[0], type=r[1], size=r[3], media_type=r[5], sha256=r[6])
            for r in rows
        ]
        if a.json:
            print(json.dumps(items, indent=2))
        else:
            for r in items:
                print(f"{r['type']:8} {r['size']:10} {r['path']}")
        return
    selected = [r for r in rows if not a.path or r[0] == a.path]
    check(not a.path or selected, "entry not found")
    skipped = 0
    if reports:
        selected = [r for r in rows if r[0] in allowed]
        check(len(selected) == len(allowed), "requested report missing")
        check(sum(r[3] for r in selected) <= 32 * 1024**2, "report quota exceeded")
    report = []
    checked_reports = []
    for path, kind, mode, size, _, _, digest, _ in selected:
        blob = None
        if kind == "file":
            blob = c.execute("SELECT blob FROM files WHERE path=?", (path,)).fetchone()[
                0
            ]
            check(
                type(blob) is bytes and len(blob) == size and SHA(blob) == digest,
                "file hash or size mismatch",
            )
        if a.mode == "verify":
            continue
        if a.mode == "cat":
            check(blob is not None and b"\0" not in blob, "not text")
            sys.stdout.write(output(blob.decode()))
            return
        decision, reason = review(path, kind, mode, blob)
        if reports:
            check(
                decision == "text"
                and size
                and not directory_secret(blob)
                and not directory_secret(path.encode()),
                "requested report failed the text checks",
            )
            checked_reports.append((path, blob))
            continue
        if a.mode == "review":
            report.append(
                dict(
                    path=path,
                    type=kind,
                    size=size,
                    sha256=digest,
                    decision=decision,
                    reason=reason,
                )
            )
            continue
        if a.approve_sha256 is not None:
            check(
                a.mode == "extract"
                and path == a.path
                and kind == "file"
                and not dangerous(path)
                and a.approve_sha256 == digest,
                "approval does not match this file or blocked path",
            )
        elif decision == "hold":
            check(
                not a.path,
                "held for review, inspect with --review before approving one hash",
            )
            skipped += 1
            continue
        extract(a.dest, path, blob, a.force)
    if reports:
        for path, blob in checked_reports:
            extract(a.dest, path, blob, False)
        noun = "file" if len(selected) == 1 else "files"
        print(f"Released {len(selected)} requested {noun}.")
        return
    if a.mode == "review":
        if a.json:
            print(json.dumps(report, indent=2))
        else:
            for item in report:
                print(
                    item["decision"],
                    item["sha256"] or "-",
                    json.dumps(item["path"]),
                    item["reason"],
                )
        return
    if a.public:
        from cell_audit import unpack
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.serialization import load_pem_public_key

        pub = load_pem_public_key(bytes.fromhex(a.public))
        logs = dict(c.execute("SELECT name,data FROM evidence"))
        try:
            summary = unpack(logs.pop("summary"), pub)
        except (InvalidSignature, KeyError) as e:
            raise ValueError("missing or invalid signed summary") from e
        check(
            summary["model"] == meta["model"]
            and summary["cell"] == meta["cell"]
            and summary["generation"] == meta["generation"]
            and summary["manifest"] == manifest(rows)
            and summary.get("session") == meta.get("session"),
            "summary mismatch",
        )
        for table in ("audit", "trace"):
            data = b"".join(
                row[0].encode() + b"\n"
                for row in c.execute(f"SELECT json FROM {table} ORDER BY line")
            )
            check(summary[table] == SHA(data), "evidence mismatch")
        check(
            summary["evidence"] == {k: SHA(v) for k, v in logs.items()}, "log mismatch"
        )
        print("package signature verified")
    if a.mode == "verify":
        print(f"file verification ok ({len(rows)} entries)")
    else:
        print(f"extracted {len(selected) - skipped}, skipped {skipped}")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, TypeError) as e:
        sys.exit("cell data show: " + ascii(str(e)))

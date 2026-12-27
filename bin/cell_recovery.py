"""Portable, passphrase-protected workspace copies and independently held checkpoints."""

import base64
import getpass
import json
import os
import warnings
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from cell_audit import (
    capacity as evidence_capacity,
    check,
    encode,
    PENDING,
    TraceRecords,
    has_traces,
    signed,
    unpack,
)
from cell_store import SHA, read, scan, seal, unseal
import cell_chat
from cell_workspace import Workspace, MAX_TOTAL, validate_trust

MAGIC = b"CellBackup1\0"
LIMIT = MAX_TOTAL * 2


def password(confirm):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            first = getpass.getpass("Workspace backup passphrase: ")
            if len(first) < 16 or (
                confirm and first != getpass.getpass("Repeat passphrase: ")
            ):
                raise ValueError("Use at least 16 characters and matching passphrases")
        except (getpass.GetPassWarning, EOFError) as exc:
            raise ValueError("a private terminal is required") from exc
    return first.encode()


def derive(secret, salt):
    return Scrypt(salt=MAGIC + salt, length=32, n=2**17, r=8, p=1).derive(secret)


def contents(workspace, name):
    index = workspace._index()
    if "active" in index:
        raise ValueError("recover the interrupted workspace before backing up")

    def pack(items):
        return {
            k: None if v is None else base64.b64encode(v).decode("ascii")
            for k, v in items.items()
        }

    return dict(
        name=name,
        protected=workspace.protected,
        **({"trust": index["trust"]} if "trust" in index else {}),
        **({"chat_titles": index["chat_titles"]} if index.get("chat_titles") else {}),
        chat_info={cid: [n, at] for cid, n, at in workspace.chat_rows()},
        input=pack(workspace.inputs()),
        files=pack(workspace.files()),
        chat=pack({cid: workspace.history(cid) for cid in workspace.chats()}),
        **(
            {"last_chat_number": index["last_chat_number"]}
            if "last_chat_number" in index
            else {}
        ),
    )


def backup(workspace, name, secret):
    salt = os.urandom(16)
    body = encode(contents(workspace, name))
    if len(body) + 128 > LIMIT:
        raise ValueError("backup too large")
    return MAGIC + salt + seal(body, derive(secret, salt))


def open_backup(blob, name, secret):
    if not blob.startswith(MAGIC) or len(blob) > LIMIT or len(blob) < len(MAGIC) + 52:
        raise ValueError("invalid backup envelope")
    offset = len(MAGIC)
    raw = unseal(blob[offset + 16 :], derive(secret, blob[offset : offset + 16]))
    record = json.loads(raw)
    if (
        not isinstance(record, dict)
        or record.get("name") != name
        or set(record) - {"trust", "chat_titles"}
        not in (
            {"name", "input", "files", "chat"},
            {"name", "input", "files", "chat", "protected", "chat_info"},
            {
                "name",
                "input",
                "files",
                "chat",
                "protected",
                "chat_info",
                "last_chat_number",
            },
        )
        or type(record.get("protected", False)) is not bool
    ):
        raise ValueError("backup belongs to a different cell or format")
    validate_trust(record.get("trust", "configured"))
    return record


def restore(root, keys, generation, label, record, markers, *, external=None):
    if root.name != record["name"]:
        raise ValueError("backup belongs to a different cell")
    if record.get("protected") and external is None:
        raise ValueError(
            "This backup used 1Password. Repeat restore with --protect to create a new vault key."
        )
    groups = {}
    for group in ("input", "files", "chat"):
        values = record[group]
        if not isinstance(values, dict):
            raise ValueError("invalid backup group")
        groups[group] = {}
        for key, value in values.items():
            scan(key.encode(), markers)
            data = None if value is None else base64.b64decode(value, validate=True)
            if data is not None:
                scan(data, markers)
            if group == "chat":
                cell_chat.load(data)
            groups[group][key] = data
    if "trust" in record:
        groups["trust"] = validate_trust(record["trust"])
    if "chat_titles" in record:
        titles = record["chat_titles"]
        if not isinstance(titles, dict) or any(
            cid not in groups["chat"]
            or not isinstance(title, str)
            or not title
            or title != cell_chat.clean_title(title)
            for cid, title in titles.items()
        ):
            raise ValueError("invalid backup chat titles")
        for title in titles.values():
            scan(title.encode(), markers)
        groups["chat_titles"] = titles
    if "chat_info" in record:
        info = record["chat_info"]
        last = record.get("last_chat_number", len(groups["chat"]))
        if (
            not isinstance(info, dict)
            or type(last) is not int
            or not 0 <= last < 2**63
            or info.keys() != groups["chat"].keys()
            or any(
                not isinstance(row, list)
                or len(row) != 2
                or type(row[0]) is not int
                or not 1 <= row[0] <= last
                or (row[1] is not None and type(row[1]) is not int)
                for row in info.values()
            )
            or len({row[0] for row in info.values()}) != len(info)
        ):
            raise ValueError("invalid backup chat numbers")
        groups["chat_info"] = info
        if "last_chat_number" in record:
            groups["last_chat_number"] = last
    return Workspace(
        root, keys, generation, label, create=True, restored=groups, external=external
    )


def audit_lines(w):
    path = w.path / "host-audit.jsonl"
    return read(path).splitlines() if path.exists() else []


def anchor(w, key):
    lines = audit_lines(w)
    index = w._verified_index("index")
    return signed(
        dict(
            format="cell-checkpoint-v1",
            generation=w.generation,
            workspace=w.id,
            count=len(lines),
            tip=SHA(lines[-1]) if lines else "",
            sessions=len(index["sessions"]),
            prefix=SHA(encode(index["sessions"])),
            state=SHA(encode(index)),
        ),
        key,
    )


def check_anchor(w, public, token):
    try:
        saved = unpack(token, public)
        lines = audit_lines(w)
        index = w._verified_index("index")
        n, m = saved["count"], saved["sessions"]
        if (
            saved["format"] != "cell-checkpoint-v1"
            or saved["generation"] != w.generation
            or saved["workspace"] != w.id
            or not 0 <= n <= len(lines)
            or not 0 <= m <= len(index["sessions"])
            or (SHA(lines[n - 1]) if n else "") != saved["tip"]
            or SHA(encode(index["sessions"][:m])) != saved["prefix"]
        ):
            raise ValueError("checkpoint rollback or different history")
        if m == len(index["sessions"]) and SHA(encode(index)) != saved["state"]:
            raise ValueError(
                "workspace changed without a new session, review imports or rollback"
            )
    except (KeyError, TypeError, IndexError) as exc:
        raise ValueError("invalid checkpoint") from exc


def assess(w, public, policy, scope, *, retired=()):
    result = dict(healthy=False, workspace="unknown", audit="unchecked")
    try:
        index = w._verified_index("index")
        import cell_volume
        try:
            if cell_volume.present(w, index):
                cell_volume.verify(w)
                result["volume"] = "disk file and wrapped key checked, contents unverified"
        except (OSError, ValueError):
            result["volume"] = "disk missing, busy or inaccessible"
            return result
        if "active" in index:
            result["recovery"] = "pending"
        for cid in w.chats():
            cell_chat.load(w.history(cid))
        result["workspace"] = "authenticated"
        if index.get("deferred_chats"):
            result["deferred_chats"] = len(index["deferred_chats"])
        result["capacity"] = w.capacity(index)
        result["evidence_capacity"] = evidence_capacity(w.path)
        head = w.path / "head.json"
        if os.path.lexists(w.path / PENDING):
            result.update(recovery="pending", audit="unfinished append")
            return result
        if (
            has_traces(w.path)
            or os.path.lexists(head)
            or os.path.lexists(w.path / "host-audit.jsonl")
        ):
            if policy is None:
                result["audit"] = "policy required"
                return result
            stats = check(
                read(w.path / "host-audit.jsonl"),
                TraceRecords(w.path, w.trace_key),
                read(head),
                public,
                scope,
                SHA(encode(policy)),
                False,
                policy,
                retired=retired,
                allow_retention=True,
            )
            result.update(
                audit="verified chain",
                failed=stats["failed"],
                incomplete=stats["incomplete"],
            )
            pruned = stats.get("pruned_records", 0)
            result.update(
                pruned_records=pruned,
                history="pruned"
                if pruned
                else "incomplete"
                if stats["incomplete"]
                else "failed attempts"
                if stats["failed"]
                else "complete",
                strict_history=bool(
                    stats["verified"]
                    and not (pruned or stats["incomplete"] or stats["failed"])
                ),
            )
            if pruned:
                result["audit"] = "verified chain and retained traces"
        else:
            result["audit"] = "absent"
        result["healthy"] = "recovery" not in result
    except (
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        OSError,
        AttributeError,
        OverflowError,
    ):
        if result["workspace"] == "unknown":
            result["workspace"] = "invalid or inaccessible"
        else:
            result["audit"] = "invalid or inaccessible"
    return result

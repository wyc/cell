"""Workspace key envelopes. One invocation, no file or vault paths from the service."""

import hashlib
import json
import os
import stat
from contextvars import ContextVar

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from cell_audit import encode, save
from cell_store import read

BACKENDS = ("local", "file", "1password")
# Set only in the single-command service process, never via argv or environment.
incoming = ContextVar("workspace_keys", default=(None, None))
scoped = ContextVar("selected_workspace_keys", default=None)
MAX_SCOPED = 256


def frame(old, new, selected=()):
    if len(selected) > MAX_SCOPED:
        raise ValueError("too many workspace keys for a single operation")
    fields = [key.hex() if key else None for key in (old, new)]
    if selected:
        fields.append([key.hex() for key in selected])
    return encode(fields) + b"\n"


def receive(fd):
    # Never buffer past this line into a provider key, prompt or bundle.
    if not stat.S_ISFIFO(os.fstat(fd).st_mode):
        raise ValueError("workspace key requires a private pipe")
    data = bytearray()
    while len(data) < 160 + 67 * MAX_SCOPED:
        ch = os.read(fd, 1)
        if not ch:
            break
        data.extend(ch)
        if ch == b"\n":
            fields = json.loads(data)
            if not isinstance(fields, list) or len(fields) not in (2, 3):
                break
            extra = fields[2] if len(fields) == 3 else []
            if not isinstance(extra, list) or len(extra) > MAX_SCOPED:
                break
            values = [k for k in fields[:2] if k is not None] + extra
            if any(not isinstance(k, str) or len(k) != 64 for k in values):
                break
            keys = tuple(
                bytes.fromhex(k) if k is not None else None for k in fields[:2]
            )
            selected = [bytes.fromhex(k) for k in extra]
            if frame(*keys, selected) == data:
                scoped.set({fingerprint(k): k for k in selected})
                return keys
            break
    raise ValueError("invalid workspace key transfer")


def fingerprint(key):
    return hashlib.sha256(b"cell-wrap-v1" + key).hexdigest()


def info(raw):
    # Original managed keys are raw 32-byte masters. External envelopes have
    # a fixed length and a magic prefix so truncated envelopes fail closed.
    if len(raw) == 32 and not raw.startswith(b"CEK1"):
        return dict(backend="local", id=None)
    if len(raw) != 97 or raw[:4] != b"CEK1" or raw[4] not in (1, 2):
        raise ValueError("invalid workspace key record")
    return dict(backend=BACKENDS[raw[4]], id=raw[5:37].hex())


def record(path):
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_mode & 0o077:
        raise ValueError("unsafe workspace key record")
    return read(path, 97)


def unlock(raw, generation, key):
    meta = info(raw)
    if meta["backend"] == "local":
        if key is not None:
            raise ValueError("workspace key configuration changed")
        return raw
    if key is None or fingerprint(key) != meta["id"]:
        raise ValueError(
            "Missing or mismatched workspace key. Check cell security keys status NAME."
        )
    try:
        return AESGCM(key).decrypt(
            raw[37:49], raw[49:], raw[:37] + bytes.fromhex(generation)
        )
    except InvalidTag as e:
        raise ValueError("workspace key authentication failed") from e


def wrap(master, generation, backend, key):
    if backend == "local":
        if key is not None:
            raise ValueError("unexpected external key")
        return master
    if key is None or len(key) != 32 or backend not in BACKENDS:
        raise ValueError("external workspace key required")
    header = (
        b"CEK1" + bytes([BACKENDS.index(backend)]) + bytes.fromhex(fingerprint(key))
    )
    nonce = os.urandom(12)
    raw = (
        header
        + nonce
        + AESGCM(key).encrypt(nonce, master, header + bytes.fromhex(generation))
    )
    if unlock(raw, generation, key) != master:
        raise ValueError("key envelope verification failed")
    return raw


def load(path, generation):
    return unlock(record(path), generation, incoming.get()[0])


def migrate(path, generation, backend, expected):
    old, new = incoming.get()
    raw = record(path)
    if expected != hashlib.sha256(raw).hexdigest():
        raise ValueError("key changed during migration, rerun status")
    master = unlock(raw, generation, old)
    updated = wrap(master, generation, backend, new)
    save(path, updated)
    if unlock(record(path), generation, new) != master:
        raise ValueError("workspace key readback failed")


def status(path):
    raw = record(path)
    return dict(**info(raw), revision=hashlib.sha256(raw).hexdigest())

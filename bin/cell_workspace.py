"""Host-only encrypted workspaces. Callers hold the cell lock throughout."""

import copy
import cell_keys
import json
import os
import re
import secrets
import shutil
import stat
import time

from cell_audit import (
    encode,
    save,
    rekey_segment,
    SEGMENT,
    RETENTION,
    segments,
    trace_lines,
)
from cell_modes import PATHS, validate_label
from cell_store import read, clean, SHA, scan
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

MAX_PATHS = PATHS["MAX_PATHS"]
MAX_TOTAL = PATHS["MAX_TOTAL"]
MAX_FILE = PATHS["MAX_FILE"]
MAX_HISTORY = PATHS["MAX_HISTORY"]
work_content = PATHS["work_content"]
work_path = PATHS["work_path"]

MAGIC = b"CW\x01"
MAX_INDEX = 16 * 1024**2


class WorkspaceLocked(ValueError):
    """The independent workspace unlock key is unavailable."""


class InvalidWorkTree(ValueError):
    """A rejected guest tree, before any change to the workspace index."""

    def __init__(self, message, path=None):
        super().__init__(message)
        self.path = path  # Never include an untrusted filename in the exception.


class WorkspaceQuota(InvalidWorkTree):
    """A valid set of objects exceeds the workspace's shared quota."""


TRUST_CHOICES = ("configured", "attested", "local", "attested,local")


def validate_trust(value):
    if value not in TRUST_CHOICES:
        raise ValueError("Invalid workspace inference policy")
    return value


def _id(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{32}", value):
        raise ValueError("invalid workspace identifier")
    return value


def _directory(path):
    if path.is_symlink() or not path.is_dir():
        raise ValueError("invalid workspace directory")


def _regular(path):
    st = path.lstat()
    if st.st_nlink != 1 or not stat.S_ISREG(st.st_mode):
        raise ValueError("invalid workspace file")


def _derive(master, generation, workspace, purpose):
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=bytes.fromhex(generation),
        info=encode(["workspace-v1", workspace, purpose]),
    ).derive(master)


def state_context(generation, workspace, kind, object_id):
    if kind not in {"index", "chat", "files", "input", "out", "oci", "deps"}:
        raise ValueError("invalid state kind")
    return encode(["workspace-v1", generation, workspace, kind, object_id])


def _write(path, data, key, context):
    nonce = os.urandom(12)
    sealed = AESGCM(key).encrypt(nonce, data, context)
    save(path, MAGIC + nonce + sealed)


def _read(path, limit, key, context):
    _regular(path)
    raw = read(path, limit + len(MAGIC) + 12 + 16)
    if not raw.startswith(MAGIC) or len(raw) < len(MAGIC) + 12 + 16:
        raise ValueError("unknown workspace format")
    start = len(MAGIC)
    try:
        return AESGCM(key).decrypt(raw[start : start + 12], raw[start + 12 :], context)
    except InvalidTag as e:
        raise ValueError("workspace authentication failed") from e


def _descriptor(entry):
    # Original registries mapped a label directly to its logical ID.
    if isinstance(entry, str):
        return dict(id=_id(entry), store=entry, backend="legacy", kid=None)
    if not isinstance(entry, dict) or entry.get("v") != 2:
        raise ValueError("unknown workspace key format")
    _id(entry["id"])
    _id(entry["store"])
    if "retire" in entry:
        _id(entry["retire"])
    if entry["backend"] == "1password":
        if not re.fullmatch("[0-9a-f]{64}", entry["kid"]):
            raise ValueError("invalid workspace key identifier")
    elif entry["backend"] != "cell" or entry["kid"] is not None:
        raise ValueError("unknown workspace key store")
    if not re.fullmatch("[0-9a-f]{120}", entry["wrapped"]):
        raise ValueError("invalid workspace envelope")
    return entry


def _wrapper(master, generation, entry, external):
    kid = entry["kid"]
    if kid is not None:
        if external is None or cell_keys.fingerprint(external) != kid:
            raise WorkspaceLocked(
                "This workspace requires its original 1Password key and binding."
            )
        master = external
    context = encode(
        [
            "workspace-key-v2",
            generation,
            entry["id"],
            entry["store"],
            entry["backend"],
            kid,
        ]
    )
    return AESGCM(_derive(master, generation, entry["id"], "wrap-v2")), context


def _unwrap(master, generation, entry, external):
    cipher, context = _wrapper(master, generation, entry, external)
    blob = bytes.fromhex(entry["wrapped"])
    try:
        return cipher.decrypt(blob[:12], blob[12:], context)
    except InvalidTag as exc:
        raise ValueError("workspace key authentication failed") from exc


def _fresh(master, generation, logical_id, storage_id, external=None):
    entry = dict(
        v=2,
        id=logical_id,
        store=storage_id,
        backend="1password" if external is not None else "cell",
        kid=cell_keys.fingerprint(external) if external is not None else None,
    )
    cipher, context = _wrapper(master, generation, entry, external)
    secret = secrets.token_bytes(32)
    nonce = os.urandom(12)
    entry["wrapped"] = (nonce + cipher.encrypt(nonce, secret, context)).hex()
    if _unwrap(master, generation, _descriptor(entry), external) != secret:
        raise ValueError("workspace key readback failed")
    return entry, secret


def _sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _registry(root, keys, generation):
    _id(generation)
    for directory in (root.parent, root, keys.parent, keys):
        _directory(directory)
    keyfile = keys / (root.name + ".trace.key")
    _regular(keyfile)
    master = cell_keys.load(keyfile, generation)
    if len(master) != 32:
        raise ValueError("invalid workspace master key")
    key = _derive(master, generation, "", "registry")
    context = state_context(generation, "", "index", "registry")
    folder = root / "workspaces"
    registry = {}
    if folder.is_symlink() or folder.exists():
        _directory(folder)
        path = folder / "registry.enc"
        if path.exists():
            registry = json.loads(_read(path, MAX_INDEX, key, context))
        elif any(folder.iterdir()):
            raise ValueError("missing workspace registry")
    occupied = set()
    logical = set()
    for entry in registry.values():
        meta = _descriptor(entry)
        if meta["id"] in logical:
            raise ValueError("duplicate workspace identity")
        logical.add(meta["id"])
        for field in ("store", "retire"):
            if field in meta:
                if meta[field] in occupied:
                    raise ValueError("duplicate workspace storage")
                occupied.add(meta[field])
    return registry, master, key, context


def _check_tree(tree, inputs=False):
    seen = set()
    if len(tree) > MAX_PATHS:
        raise InvalidWorkTree("too many workspace paths")
    for name, entry in tree.items():
        try:
            folded = work_path(name)
        except ValueError as exc:
            raise InvalidWorkTree(str(exc), name) from exc
        if folded in seen:
            raise InvalidWorkTree("duplicate workspace path", name)
        seen.add(folded)
        if inputs and ("/" in name or entry is None):
            raise ValueError("invalid input")
        if "/" in name:
            parent = name.rsplit("/", 1)[0]
            if parent not in tree or tree[parent] is not None:
                raise InvalidWorkTree("missing workspace directory", name)


def _data(value, maximum):
    if not isinstance(value, bytes) or len(value) > maximum:
        raise ValueError("invalid or oversized workspace data")


class Workspace:
    @staticmethod
    def labels(root, keys, generation):
        registry, *_ = _registry(root, keys, generation)
        return sorted(registry, key=str.casefold)

    @staticmethod
    def key_info(root, keys, generation, label=None):
        registry, *_ = _registry(root, keys, generation)
        result = {}
        for name, raw in registry.items():
            if label is None or name == label:
                entry = _descriptor(raw)
                result[name] = dict(
                    backend=entry["backend"],
                    id=entry["kid"],
                    revision=SHA(encode(raw)),
                    pending="retire" in entry,
                )
        return result

    def _configure(self, folder, entry, secret):
        self._entry = entry
        self.id = entry["id"]
        self.path = folder / entry["store"]
        self.trace_key = _derive(secret, self.generation, self.id, "audit")
        self._keys = {
            kind: _derive(secret, self.generation, self.id, kind)
            for kind in (
                "index",
                "files",
                "input",
                "chat",
                "out",
                "oci",
                "deps",
                "volume",
            )
        }

    def __init__(
        self,
        root,
        keys,
        generation,
        label,
        create=False,
        *,
        restored=None,
        external=None,
    ):
        validate_label(label)
        registry, master, key, context = _registry(root, keys, generation)
        folder = root / "workspaces"
        if create:
            if label.casefold() in {s.casefold() for s in registry}:
                raise ValueError("workspace already exists")
            ident = secrets.token_hex(16)
            entry, secret = _fresh(master, generation, ident, ident, external)
        elif label in registry:
            entry = _descriptor(registry[label])
            secret = (
                master
                if entry["backend"] == "legacy"
                else _unwrap(
                    master,
                    generation,
                    entry,
                    (cell_keys.scoped.get() or {}).get(entry["kid"]),
                )
            )
        else:
            raise ValueError("unknown workspace")
        self.generation = generation
        self.label = label
        self.cell_name = root.name
        self._configure(folder, entry, secret)
        if create:
            folder.mkdir(mode=0o700, exist_ok=True)
            if not registry:
                _write(folder / "registry.enc", encode({}), key, context)
            self.path.mkdir(mode=0o700)
            (self.path / "objects").mkdir(mode=0o700)
            (self.path / "state").mkdir(mode=0o700)
            (self.path / "egress.jsonl").touch(mode=0o600)
            empty = dict(input={}, files={}, chat={}, sessions=[])
            self._publish(empty)
            # Workspaces added after the VM snapshot start empty on rollback.
            self._publish(empty, "snapshot")
            if restored is not None:
                try:
                    self._restore(restored)
                except BaseException:
                    # Only this newly allocated directory, before publication.
                    shutil.rmtree(self.path)
                    raise
            registry[label] = entry
            raw = encode(registry)
            _data(raw, MAX_INDEX)
            _write(folder / "registry.enc", raw, key, context)
        else:
            self._index()

    def unused(self):
        empty = dict(input={}, files={}, chat={}, sessions=[])
        return (
            self._index() == empty
            and self._index("snapshot") == empty
            and not any((self.path / "objects").iterdir())
            and not any((self.path / "state").iterdir())
            and not (self.path / "egress.jsonl").stat().st_size
            and {item.name for item in self.path.iterdir()}
            == {"objects", "state", "egress.jsonl", "index.enc", "snapshot.enc"}
        )

    def remove(self, root, keys, label):
        """Unpublish the authenticated ID before removing its private tree under the cell lock."""
        registry, _, key, context = _registry(root, keys, self.generation)
        folder = root / "workspaces"
        if (
            label.casefold() == "default"
            or label not in registry
            or _descriptor(registry[label]) != self._entry
            or self.path != folder / self._entry["store"]
            or "retire" in self._entry
        ):
            raise ValueError("workspace identity changed or protected")
        self._index()
        del registry[label]
        _write(folder / "registry.enc", encode(registry), key, context)
        _sync_dir(folder)
        shutil.rmtree(self.path)

    def _copy_state(self, target):
        # Keep object IDs and the exact index order for signed checkpoints.
        for slot in ("index", "snapshot", "prior"):
            if slot == "prior" and not os.path.lexists(self.path / "prior.enc"):
                continue
            index = self._index(slot)
            for kind, ref in self._references(index):
                if ref is None:
                    continue
                oid = _id(ref[0])
                path = target.path / "objects" / oid
                if not path.exists():
                    _write(
                        path,
                        self._get(kind, ref),
                        target._keys[kind],
                        target._context(kind, oid),
                    )
            target._publish(index, slot)
            if encode(target._verified_index(slot)) != encode(index):
                raise ValueError("workspace index changed during rekey")

        # Only the trace ciphertext changes. The signed audit hashes bind the
        # original plaintext, logical workspace ID and cell generation.
        for path in self.path.iterdir():
            if path.name == "volume":
                import cell_volume

                cell_volume.rewrap(self, target)
                continue
            if path.name in {
                "objects",
                "state",
                "index.enc",
                "snapshot.enc",
                "prior.enc",
            }:
                continue
            _regular(path)
            if path.name == "trace.enc" or SEGMENT.fullmatch(path.name):
                rekey_segment(
                    path, self.trace_key, target.path / path.name, target.trace_key
                )
            elif path.name in {
                "egress.jsonl",
                "host-audit.jsonl",
                "head.json",
                "last-export",
                RETENTION,
            }:
                save(target.path / path.name, read(path))
            else:
                raise ValueError("unexpected workspace file during rekey")
        for path in (self.path / "state").iterdir():
            _regular(path)
            save(target.path / "state" / path.name, read(path))
        for path in (
            target.path / "objects",
            target.path / "state",
            target.path,
            target.path.parent,
        ):
            _sync_dir(path)

    def rekey(self, root, keys, label, revision, backend, external=None):
        import cell_volume

        registry, master, key, context = _registry(root, keys, self.generation)
        folder = root / "workspaces"
        if (
            label not in registry
            or _descriptor(registry[label]) != self._entry
            or SHA(encode(registry[label])) != revision
            or self.path != folder / self._entry["store"]
        ):
            raise ValueError("workspace key changed, repeat rekey")
        if self.pending():
            raise ValueError("recover the interrupted workspace before rekeying")
        if cell_volume.present(self):
            cell_volume.verify(self)
        if backend == "cleanup":
            if "retire" not in self._entry:
                raise ValueError("no pending rekey cleanup")
            for slot in ("index", "snapshot", "prior"):
                if slot != "prior" or os.path.lexists(self.path / "prior.enc"):
                    self._verified_index(slot)
            paths = [path for _, path in segments(self.path)]
            if os.path.lexists(self.path / "trace.enc"):
                paths.append(self.path / "trace.enc")
            for path in paths:
                for _ in trace_lines(path, self.trace_key):
                    pass
            entry = self._entry.copy()
        else:
            if "retire" in self._entry:
                raise ValueError("finish the previous rekey with --cleanup")
            if backend not in ("cell", "1password") or (backend == "1password") != (
                external is not None
            ):
                raise ValueError("missing or unexpected new workspace key")
            if external is not None and (
                len(external) != 32
                or cell_keys.fingerprint(external) == self._entry["kid"]
            ):
                raise ValueError("expected a new 1Password key")
            entry, secret = _fresh(
                master, self.generation, self.id, secrets.token_hex(16), external
            )
            entry["retire"] = self.path.name
            target = copy.copy(self)
            target._configure(folder, entry, secret)
            target.path.mkdir(mode=0o700)
            try:
                (target.path / "objects").mkdir(mode=0o700)
                (target.path / "state").mkdir(mode=0o700)
                (target.path / "egress.jsonl").touch(mode=0o600)
                self._copy_state(target)
                registry[label] = entry
                raw = encode(registry)
                _data(raw, MAX_INDEX)
            except BaseException:
                shutil.rmtree(target.path)
                raise
            # No rollback on an ambiguous write. Only the registry holds the
            # envelope, so an unpublished copy has no persistent decryption key.
            _write(folder / "registry.enc", raw, key, context)
        # A crash here leaves a usable new workspace plus an authenticated
        # cleanup pointer. Never remove the previous directory before commit.
        _sync_dir(folder)
        if _registry(root, keys, self.generation)[0][label] != entry:
            raise ValueError("workspace key commit changed")
        previous = folder / entry["retire"]
        if os.path.lexists(previous):
            _directory(previous)
            shutil.rmtree(previous)
        _sync_dir(folder)
        del entry["retire"]
        registry[label] = entry
        _write(folder / "registry.enc", encode(registry), key, context)
        _sync_dir(folder)

    def _restore(self, groups):
        # No registry entry points here until every object authenticates.
        groups = groups.copy()
        info = groups.pop("chat_info", None)
        titles = groups.pop("chat_titles", None)
        last_number = groups.pop("last_chat_number", None)
        _check_tree(groups["input"], inputs=True)
        _check_tree(groups["files"])
        index = dict(input={}, files={}, chat={}, sessions=[])
        if "trust" in groups:
            index["trust"] = validate_trust(groups.pop("trust"))
        if titles:
            index["chat_titles"] = titles
        if info:
            index["chat_info"] = info
        if last_number is not None:
            index["last_chat_number"] = last_number
        size = 0
        for group, items in groups.items():
            for key, data in items.items():
                if group == "chat":
                    _id(key)
                    _data(data, MAX_HISTORY)
                elif data is not None:
                    _data(data, MAX_FILE)
                    work_content(data[:4])
                size += len(data) if data is not None else 0
        self._quota(index, size, len(groups["input"]) + len(groups["files"]))
        for group, items in groups.items():
            for name, data in items.items():
                index[group][name] = self._put(group, data)
        self._publish(index)
        self._verified_index("index")

    def _context(self, kind, name):
        return state_context(self.generation, self.id, kind, name)

    def _index(self, slot="index"):
        for directory in (
            self.path.parent.parent,
            self.path.parent,
            self.path,
            self.path / "objects",
            self.path / "state",
        ):
            _directory(directory)
        _regular(self.path / "egress.jsonl")
        raw = _read(
            self.path / (slot + ".enc"),
            MAX_INDEX,
            self._keys["index"],
            self._context("index", slot),
        )
        index = json.loads(raw)
        self._check_sessions(index)
        validate_trust(index.get("trust", "configured"))
        _check_tree(index["files"])
        _check_tree(index["input"], inputs=True)
        if "active" in index:
            active = index["active"]
            _check_tree(active.get("files", {}))
        return index

    @staticmethod
    def _check_sessions(index):
        # Legacy sessions may lack a host outbox. An explicit null outbox is
        # a committed checkpoint whose final delivery was never sealed.
        if not isinstance(index, dict) or not isinstance(index.get("sessions"), list):
            raise ValueError("invalid workspace sessions")

        def ids(items):
            if not isinstance(items, list):
                raise ValueError("invalid workspace session list")
            values = {_id(item) for item in items}
            if len(values) != len(items):
                raise ValueError("duplicate workspace session")
            return values

        sessions = ids(index["sessions"])
        chat_only = ids(index.get("chat_only", []))
        drafts = ids(index.get("drafts", []))
        deferred = ids(index.get("deferred_chats", []))
        boxes = index.get("outboxes", {})
        if (
            not isinstance(boxes, dict)
            or not deferred <= sessions
            or not chat_only <= sessions
            or not boxes.keys() <= sessions
            or chat_only.intersection(boxes)
            or not drafts <= boxes.keys()
            or any(not boxes[sid] for sid in drafts)
            or any(
                rows is not None and not isinstance(rows, list)
                for rows in boxes.values()
            )
        ):
            raise ValueError("inconsistent workspace deliveries")
        if "active" in index:
            active = index["active"]
            if (
                not isinstance(active, dict)
                or not {"session", "chat"} <= active.keys()
                or not isinstance(active.get("out", []), list)
                or not isinstance(active.get("files", {}), dict)
                or _id(active["session"]) in sessions
            ):
                raise ValueError("invalid pending work session")
            if active["chat"] is not None:
                _id(active["chat"])

    def _publish(self, index, slot="index"):
        self._check_sessions(index)
        raw = encode(index)
        _data(raw, MAX_INDEX)
        # Make new object names durable before publishing references to them.
        _sync_dir(self.path / "objects")
        _write(
            self.path / (slot + ".enc"),
            raw,
            self._keys["index"],
            self._context("index", slot),
        )
        _sync_dir(self.path)

    def _get(self, kind, ref):
        if ref is None:
            return None
        oid, size = ref
        path = self.path / "objects" / _id(oid)
        data = _read(path, size, self._keys[kind], self._context(kind, oid))
        if len(data) != size:
            raise ValueError("invalid workspace object size")
        if kind not in ("chat", "out", "oci", "deps"):
            work_content(data[:4])
        return data

    def cached_dependency(self, ref):
        """Only explicit preparation can replace a lost or damaged artifact."""
        try:
            return self._get("deps", ref)
        except FileNotFoundError:
            return None
        except ValueError:
            # Refuse links, special files and malformed identifiers. An
            # unreadable regular ciphertext can be replaced under a new ID.
            _regular(self.path / "objects" / _id(ref[0]))
            return None

    def _put(self, kind, data):
        if data is None:
            return None
        oid = secrets.token_hex(16)
        ref = [oid, len(data)]
        path = self.path / "objects" / oid
        _write(path, data, self._keys[kind], self._context(kind, oid))
        if self._get(kind, ref) != data:
            raise ValueError("workspace object changed")
        return ref

    @staticmethod
    def capacity(index):
        """The published workspace only. Outboxes have independent limits."""
        used = sum(
            ref[1]
            for kind in ("input", "files", "chat")
            for ref in index[kind].values()
            if ref is not None
        )
        return dict(
            used_bytes=used,
            max_bytes=MAX_TOTAL,
            paths=len(index["input"]) + len(index["files"]),
            max_paths=MAX_PATHS,
            chat_reserve_bytes=MAX_HISTORY,
        )

    @staticmethod
    def _quota(index, extra, paths):
        usage = Workspace.capacity(index)
        if usage["paths"] + paths > MAX_PATHS:
            raise WorkspaceQuota("too many workspace paths")
        if usage["used_bytes"] + extra > MAX_TOTAL:
            raise WorkspaceQuota("workspace quota exceeded")

    def launch_data(self, *, snapshot, chat, on_capacity=None):
        # One authenticated view under the exclusive cell lock. Do not cache
        # the index across writes. begin_run checks again at the commit point.
        index = self._index()
        if "active" in index:
            raise ValueError("workspace already has an unfinished run")
        self._quota(index, MAX_HISTORY if chat else 0, 0)
        if on_capacity:
            on_capacity(self.capacity(index), len(index.get("deferred_chats", [])))
        inputs = {} if snapshot else self._contents(index, "input")
        return (
            inputs,
            self._contents(index, "files"),
            list(index["chat"]) if chat else [],
        )

    def _contents(self, index, kind):
        return {name: self._get(kind, ref) for name, ref in index[kind].items()}

    def _prune(self, current):
        # Reclaim obsolete and interrupted writes before starting a new transaction.
        # The cell lock excludes any in-flight writers. Retain all VM-linked states.
        indexes = [current, self._index("snapshot")]
        if (self.path / "prior.enc").exists():
            indexes.append(self._index("prior"))
        live = {
            ref[0]
            for index in indexes
            for _, ref in self._references(index)
            if ref is not None
        }
        for path in (self.path / "objects").iterdir():
            if path.name not in live and re.fullmatch("[0-9a-f]{32}", path.name):
                _regular(path)
                path.unlink()

    def trust(self):
        return self._index().get("trust", "configured")

    def set_trust(self, value):
        index = self._index()
        if "active" in index:
            raise ValueError("Recover the interrupted workspace before changing trust")
        if validate_trust(value) == "configured":
            index.pop("trust", None)
        else:
            index["trust"] = value
        self._publish(index)

    def inputs(self):
        return self._contents(self._index(), "input")

    def add_input(self, name, data):
        index = self._index()
        if "active" in index:
            raise ValueError("recover the interrupted workspace before importing")
        if name in index["input"]:
            raise ValueError("input already exists")
        _data(data, MAX_FILE)
        work_content(data[:4])
        _check_tree({**index["input"], name: data}, inputs=True)
        self._quota(index, len(data), 1)
        self._prune(index)
        index["input"][name] = self._put("input", data)
        self._publish(index)

    def files(self):
        return self._contents(self._index(), "files")

    @property
    def protected(self):
        return self._entry["backend"] == "1password"

    @staticmethod
    def _chat_info(index):
        # Keep numbers stable when an older chat moves to the front. Older
        # indexes have only a recency order, with no reliable timestamps.
        if "chat_info" in index:
            return index["chat_info"]
        return {cid: [n, None] for n, cid in enumerate(reversed(index["chat"]), 1)}

    def chat_rows(self):
        index = self._index()
        info = self._chat_info(index)
        return [(cid, *info[cid]) for cid in index["chat"]]

    def picker_rows(self):
        index = self._index()
        info = self._chat_info(index)
        titles = index.get("chat_titles", {})
        for cid, ref in index["chat"].items():
            yield cid, info[cid][0], titles.get(cid, ""), self._get("chat", ref)

    def select_chat(self, selector):
        for cid, number, _ in self.chat_rows():
            if selector in (cid, str(number)):
                return cid
        raise ValueError(
            "Unknown workspace chat. List saved chats with cell workspace chats."
        )

    def chats(self):
        return list(self._index()["chat"])

    @staticmethod
    def _last_number(index, info):
        return max(
            index.get("last_chat_number", 0),
            max((row[0] for row in info.values()), default=0),
        )

    def delete_chat(self, chat_id):
        """Remove one resumable chat. Snapshots and signed evidence stay intact."""
        index = self._index()
        if "active" in index:
            raise ValueError("recover the interrupted workspace before deleting a chat")
        if _id(chat_id) not in index["chat"]:
            raise ValueError("unknown workspace chat")
        info = self._chat_info(index)
        index["last_chat_number"] = self._last_number(index, info)
        del info[chat_id]
        index["chat_info"] = info
        del index["chat"][chat_id]
        index.get("chat_titles", {}).pop(chat_id, None)
        self._publish(index)
        self._prune(index)

    def history(self, chat_id):
        chats = self._index()["chat"]
        if _id(chat_id) not in chats:
            raise ValueError("unknown workspace chat")
        return self._get("chat", chats[chat_id])

    def sessions(self):
        return self._index()["sessions"]

    def chat_only_sessions(self):
        return set(self._index().get("chat_only", []))

    def deferred_chats(self):
        return self._index().get("deferred_chats", [])

    def pending(self):
        return self._index().get("active")

    def begin_run(self, session, chat_id):
        index = self._index()
        if "active" in index or _id(session) in index["sessions"]:
            raise ValueError("workspace already has an unfinished run")
        # A worker-only run can recover drafts without a model or a chat.
        index["active"] = dict(
            session=session, chat=_id(chat_id) if chat_id is not None else None
        )
        # A full workspace can still be opened in Bash to free space.
        self._quota(index, MAX_HISTORY if chat_id is not None else 0, 0)
        self._publish(index)

    def incomplete_outboxes(self):
        return {
            sid
            for sid, rows in self._index().get("outboxes", {}).items()
            if rows is None
        }

    def outbox_states(self):
        """Newest first. Classify encrypted metadata without opening old files."""
        index = self._index()
        boxes = index.get("outboxes", {})
        drafts = set(index.get("drafts", []))
        states = {}
        if active := index.get("active"):
            states[active["session"]] = "pending"
        for sid in reversed(index["sessions"]):
            if sid not in boxes:
                continue  # Chat-only recovery or a legacy VM delivery.
            rows = boxes[sid]
            if rows is None:
                states[sid] = "incomplete"
            elif sid in drafts:
                states[sid] = "draft"
            elif any(row[1] == "file" for row in rows):
                states[sid] = "complete"
            else:
                states[sid] = "empty"
        return states

    def draft_sessions(self):
        return set(self._index().get("drafts", []))

    def _reuse(self, kind, blob, ref):
        if (
            ref is not None
            and blob is not None
            and len(blob) == ref[1]
            and self._get(kind, ref) == blob
        ):
            return ref
        return self._put(kind, blob)

    def autosave(self, session, kind, rows):
        index = self._index()
        active = index.get("active")
        if not active or active["session"] != _id(session):
            raise ValueError("autosave session changed")
        self._prune(index)
        if kind == "work":
            files = self.work_files(rows)
            size = self._validate_files(files)
            # The launch reserve must not displace a valid file draft.
            # Charge existing chats here. At commit, any new turns that
            # cannot fit alongside this tree can be deferred to the trace.
            self._quota(dict(index, files={}), size, len(files))
            previous = active.get("files", index["files"])
            active["files"] = {
                name: self._reuse("files", data, previous.get(name))
                for name, data in files.items()
            }
            if active["files"] == index["files"]:
                del active["files"]
        elif kind == "out":
            active["out"] = self._store_outbox(rows, active.get("out", []))
        else:
            raise ValueError("invalid autosave target")
        active["at"] = int(time.time())
        self._publish(index)

    @staticmethod
    def work_files(rows):
        files = {}
        for row in rows:
            name, kind = row[:2]
            if kind not in ("file", "dir") or name in files:
                raise InvalidWorkTree("invalid work tree", name)
            if kind == "file" and len(row) > 3 and row[2] & 0o111:
                raise InvalidWorkTree("executable work file", name)
            files[name] = row[-1]
        return files

    @staticmethod
    def _validate_files(files):
        size = 0
        _check_tree(files)
        for name, data in files.items():
            if data is not None:
                try:
                    _data(data, MAX_FILE)
                    work_content(data[:4])
                except ValueError as exc:
                    raise InvalidWorkTree(str(exc), name) from exc
                size += len(data)
        return size

    def checkpoint(self, files, chat_id, history, session):
        self._commit(files, self._validate_files(files), chat_id, history, session)

    def checkpoint_chat(self, chat_id, history, session):
        """Recover the last validated draft without consulting a failed guest."""
        self._commit(None, 0, chat_id, history, session)

    def defer_chat(self, chat_id, session):
        """Publish validated drafts and the recovery marker in a single index."""
        self._commit(None, 0, chat_id, None, session, defer=True)

    def recover_deferred(self, source, updates):
        # A new chat-only checkpoint preserves both the original delivery
        # and the session prefix used by independently retained checkpoints.
        self._commit(
            None, 0, None, updates, secrets.token_hex(16), recovered_from=source
        )

    def _commit(
        self,
        files,
        size,
        chat_id,
        history,
        session,
        *,
        defer=False,
        recovered_from=None,
    ):
        current = self._index()
        index = {**current, "chat": current["chat"].copy()}
        if _id(session) in index["sessions"]:
            raise ValueError("duplicate work session")
        active = index.pop("active", {})
        if active and (active["session"] != session or active["chat"] != chat_id):
            raise ValueError("cannot checkpoint a different unfinished session")
        if active and active["chat"] is None and history is not None:
            raise ValueError("worker-only session cannot commit chat")
        if defer:
            if not active or chat_id is None or history is not None:
                raise ValueError("expected an unfinished chat")
            index["deferred_chats"] = [*current.get("deferred_chats", []), session]
        if recovered_from is not None:
            deferred = current.get("deferred_chats", []).copy()
            if (
                active
                or _id(recovered_from) not in deferred
                or not history
                or not isinstance(history, dict)
                or history.keys() & current["chat"].keys()
            ):
                raise ValueError("invalid deferred chat recovery")
            deferred.remove(recovered_from)
            if deferred:
                index["deferred_chats"] = deferred
            else:
                del index["deferred_chats"]
        drafts = active.get("out", [])
        if (
            not defer
            and files is None
            and history is None
            and "files" not in active
            and not drafts
        ):
            if active:
                self._publish(index)
            return
        index["sessions"] = [*current["sessions"], session]
        if files is not None:
            index["files"] = {}
        elif "files" in active:
            for ref in active["files"].values():
                self._get("files", ref)
            index["files"] = active["files"]
        if drafts:
            for row in drafts:
                self._get("out", row[-1])
            index["drafts"] = [*current.get("drafts", []), session]
        if files is None and "files" not in active and not drafts:
            index["chat_only"] = [*current.get("chat_only", []), session]
        else:
            # Never fall back to a legacy VM disk for a missing delivery.
            index["outboxes"] = {**current.get("outboxes", {}), session: drafts or None}
        # Legacy single-chat callers supply bytes. Interactive sessions can
        # update several threads, published in one transaction with the files.
        updates = (
            history
            if isinstance(history, dict)
            else ({chat_id: (history, None)} if history is not None else {})
        )
        for cid, (data, _) in updates.items():
            _data(data, MAX_HISTORY)
            index["chat"].pop(_id(cid), None)
            size += len(data)
        self._quota(index, size, len(files) if files is not None else 0)
        self._prune(current)
        # Publish the new pointers together only after every object authenticates.
        if files is not None:
            previous = active.get("files", current["files"])
            for name in sorted(files, key=lambda p: p.count("/")):
                index["files"][name] = self._reuse(
                    "files", files[name], previous.get(name)
                )
        if updates:
            info = self._chat_info(current).copy()
            titles = current.get("chat_titles", {}).copy()
            last = self._last_number(current, info)
            changed = {}
            for cid, (data, title) in updates.items():
                if cid not in info:
                    last += 1
                    info[cid] = [last, None]
                info[cid] = [info[cid][0], int(time.time())]
                if title:
                    titles[cid] = title
                changed[cid] = self._put("chat", data)
            if "last_chat_number" in index:
                index["last_chat_number"] = last
            if titles:
                index["chat_titles"] = titles
            index["chat_info"] = info
            index["chat"] = {cid: changed[cid] for cid in reversed(changed)} | index[
                "chat"
            ]
        self._publish(index)

    def save_outbox(self, session, rows):
        index = self._index()
        if _id(session) not in index.get("outboxes", {}):
            raise ValueError("unknown outbox session")
        old = index["outboxes"][session]
        if old is not None and session not in index.get("drafts", []):
            raise ValueError("outbox already sealed")
        if "active" in index or index["sessions"][-1] != session:
            raise ValueError("outbox does not belong to the latest checkpoint")
        index["outboxes"][session] = self._store_outbox(rows, old or [])
        if session in index.get("drafts", []):
            index["drafts"].remove(session)
        self._publish(index)

    def _store_outbox(self, rows, previous):
        refs = {row[0]: row[-1] for row in previous}
        stored = []
        total = 0
        for path, kind, mode, size, mtime, media, digest, target, blob in rows:
            clean(path)
            total += size
            if (
                kind not in ("file", "dir")
                or target is not None
                or len(stored) >= MAX_PATHS
                or total > MAX_TOTAL
                or (kind == "dir" and (blob is not None or size))
                or (
                    kind == "file"
                    and (len(blob) != size or size > MAX_FILE or SHA(blob) != digest)
                )
            ):
                raise ValueError("invalid outbox")
            stored.append(
                [
                    path,
                    kind,
                    mode,
                    size,
                    mtime,
                    media,
                    digest,
                    None,
                    self._reuse("out", blob, refs.get(path)),
                ]
            )
        return stored

    def outbox(self, session, limits, markers):
        boxes = self._index().get("outboxes", {})
        if _id(session) not in boxes:
            return None  # Pre-upgrade session only.
        entries = boxes[session]
        if not entries:
            raise ValueError("no saved outbox for this session")
        if (
            len(entries) > limits.max_files
            or sum(row[3] for row in entries) > limits.max_bytes
        ):
            raise ValueError("outbox exceeds export quota")
        rows = []
        for *meta, ref in entries:
            scan(meta[0].encode(), markers)
            blob = self._get("out", ref)
            if blob is not None:
                scan(blob, markers)
            rows.append((*meta, blob))
        return rows

    @staticmethod
    def _references(index):
        for ref in index.get("replay", {}).get("blobs", {}).values():
            yield "deps", ref
        for chunks in index.get("oci", {}).get("blobs", {}).values():
            for ref in chunks:
                yield "oci", ref
        active = index.get("active", {})
        for ref in active.get("files", {}).values():
            yield "files", ref
        for row in active.get("out", []):
            yield "out", row[-1]
        for kind in ("input", "files", "chat"):
            for ref in index[kind].values():
                yield kind, ref
        for entries in index.get("outboxes", {}).values():
            for row in entries or []:
                yield "out", row[-1]

    def _verified_index(self, slot):
        index = self._index(slot)
        for kind, ref in self._references(index):
            self._get(kind, ref)
        return index

    def snapshot(self):
        if self.pending():
            raise ValueError(
                "recover the interrupted workspace before taking a snapshot"
            )
        self._publish(self._verified_index("index"), "snapshot")

    def check_rollback(self):
        if self.pending():
            raise ValueError("recover the interrupted workspace before rollback")
        if not (self.path / "snapshot.enc").exists():
            raise ValueError("missing workspace snapshot")
        return self._verified_index("snapshot")

    def rollback(self):
        index = self.check_rollback()
        current = self._index()
        # Rolling files back must never undo a later operator restriction.
        index.pop("trust", None)
        if "trust" in current:
            index["trust"] = current["trust"]
        if encode(current) == encode(index):
            return
        self._publish(current, "prior")
        self._publish(index)

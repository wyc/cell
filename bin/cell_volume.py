"""Workspace-owned sparse disk. Caller holds the cell lock through VM deletion."""

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
from typing import NamedTuple

from cell_store import read
from cell_workspace import _read, _write, _sync_dir

# Lima 2.2 labels ext4 with "lima-" plus this name (16 bytes maximum).
SIZE = 10 * 1024**3
LIVE = "volume"
STAGING = "volume.new"


def _directory(path):
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise ValueError("Unsafe workspace disk directory")


def _disk(path):
    st = path.lstat()
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_uid != os.getuid()
        or st.st_mode & 0o077
        or st.st_size != SIZE
    ):
        raise ValueError("Invalid workspace disk")
    return st


def _context(w):
    return f"cell-volume-v1/{w.generation}/{w.id}".encode()


def _seal(w, folder, secret):
    _write(folder / "key.enc", secret, w._keys["volume"], _context(w))
    _sync_dir(folder)


def _unlock(w, folder):
    _directory(folder)
    secret = _read(folder / "key.enc", 32, w._keys["volume"], _context(w))
    if len(secret) != 32:
        raise ValueError("Invalid workspace disk key")
    return secret


def present(w, index=None):
    """Never treat a missing disk as first use after publishing it."""
    if os.path.lexists(w.path / LIVE):
        return True
    if index is None:
        index = w._index()
    if index.get("volume") is True:
        raise ValueError(
            "Workspace disk missing. Restore the original disk before running."
        )
    return False


def verify(w):
    # Offline metadata check only. Only the guest can validate LUKS and ext4.
    live = w.path / LIVE
    _unlock(w, live)
    if _disk(live / "disk").st_nlink != 1:
        raise ValueError("Unexpected workspace disk links. Check rekey cleanup.")


def rewrap(w, target):
    # Never hard-link across registry generations. If publication is interrupted,
    # either store must be usable even before the other is cleaned up.
    src, dest = w.path / LIVE, target.path / LIVE
    key = _unlock(w, src)
    source = _disk(src / "disk")
    if source.st_nlink != 1:
        raise ValueError("Stop the workspace volume before rekeying")
    dest.mkdir(mode=0o700)
    flags = (
        ["-c"] if sys.platform == "darwin" else ["--reflink=auto", "--sparse=always"]
    )
    subprocess.run(
        ["/bin/cp", *flags, src / "disk", dest / "disk"],
        check=True,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    copied = _disk(dest / "disk")
    if copied.st_nlink != 1 or os.path.samestat(source, copied):
        raise ValueError("Workspace disk copy failed")
    with (dest / "disk").open("rb+") as stream:
        os.fsync(stream.fileno())
    _seal(target, dest, key)
    if _unlock(target, dest) != key:
        raise ValueError("Workspace disk key verification failed")


def _name(w):
    # The store directory changes during rekey. The logical identity does not.
    return "d" + hashlib.sha256(_context(w)).hexdigest()[:10]


def _detach(registration, disk):
    _directory(registration)
    entry = registration / "datadisk"
    if set(registration.iterdir()) != {entry} or not os.path.samestat(
        _disk(entry), _disk(disk)
    ):
        raise ValueError("Workspace disk registration is busy or changed")
    entry.unlink()
    registration.rmdir()


def recover(home, root):
    """After verified clone removal, drop only aliases to this cell's own files."""
    workspaces = root / "workspaces"
    if not os.path.lexists(workspaces):
        return
    _directory(workspaces)
    store = home / "lima/_disks"
    if not os.path.lexists(store):
        return
    _directory(store.parent)
    _directory(store)
    for folder in workspaces.iterdir():
        if not re.fullmatch("[0-9a-f]{32}", folder.name):
            continue
        _directory(folder)
        for kind in (LIVE, STAGING):
            directory = folder / kind
            if not os.path.lexists(directory):
                continue
            _directory(directory)
            disk = directory / "disk"
            if not os.path.lexists(disk) or disk.lstat().st_nlink == 1:
                continue
            info = _disk(disk)
            for registration in store.iterdir():
                if not re.fullmatch("d[0-9a-f]{10}", registration.name):
                    continue
                _directory(registration)
                link = registration / "datadisk"
                if os.path.lexists(link) and os.path.samestat(info, link.lstat()):
                    _detach(registration, disk)
                    break


class DiskSpec(NamedTuple):
    name: str
    new: bool

    def config(self):
        return [{"name": self.name, "format": self.new, "fsType": "ext4"}]

    def identity(self, clone):
        folder = clone.parent / "_disks" / self.name
        _directory(folder.parent)
        _directory(folder)
        st = _disk(folder / "datadisk")
        if st.st_nlink != 2:
            raise ValueError("Unexpected registration")
        return f"{self.name} {int(self.new)} {st.st_dev} {st.st_ino}\n".encode()


def recorded_disk(clone):
    """Read-only diagnostics for an owned clone. Never used to authorize a boot."""
    try:
        marker = clone / ".cell-volume"
        info = marker.lstat()
        if info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_mode & 0o077:
            return None
        raw = read(marker, 128)
        match = re.fullmatch(rb"(d[0-9a-f]{10}) ([01]) [0-9]+ [0-9]+\n", raw)
        if match:
            disk = DiskSpec(match[1].decode(), match[2] == b"1")
            if disk.identity(clone) == raw:
                return disk
    except (OSError, ValueError):
        return None
    return None


class Volume:
    def __init__(self, w, home):
        self.workspace = w
        self.name = _name(w)
        self.registration = home / "lima/_disks" / self.name
        self.live = w.path / LIVE
        self.pending = w.path / STAGING
        self.new = not os.path.lexists(self.live)
        self.folder = self.pending if self.new else self.live

    def config(self):
        return DiskSpec(self.name, self.new).config()

    def record(self, clone):
        # Preserve the initial format flag even after publishing the disk.
        raw = DiskSpec(self.name, self.new).identity(clone)
        with (clone / ".cell-volume").open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(raw)

    def settings(self):
        return ".additionalDisks = " + json.dumps(self.config())

    def binding(self):
        if self.new:
            return None
        info = _disk(self.live / "disk")
        return [self.workspace.id, self.name, info.st_dev, info.st_ino]

    def check_standby(self, clone):
        if (
            self.new
            or recorded_disk(clone) != DiskSpec(self.name, False)
            or not os.path.samestat(
                _disk(self.live / "disk"), _disk(self.registration / "datadisk")
            )
        ):
            raise ValueError(
                "Standby volume identity changed. Stop the cell before retrying."
            )

    @contextlib.contextmanager
    def attach(self, *, standby=False):
        if standby and self.new:
            raise ValueError("Initialize a workspace disk before preboot")
        w = self.workspace
        _directory(w.path)
        parent = self.registration.parent
        _directory(parent.parent)
        parent.mkdir(mode=0o700, exist_ok=True)
        _directory(parent)
        if os.path.lexists(self.registration):
            raise ValueError("Workspace disk still registered. Run cell stop first.")
        if self.new:
            # Never expose a staging disk to a worker. A crash here can only
            # leave an unpublished empty filesystem, never user writes.
            if os.path.lexists(self.pending):
                _directory(self.pending)
                shutil.rmtree(self.pending)
            self.pending.mkdir(mode=0o700)
            with (self.pending / "disk").open("xb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.truncate(SIZE)
                os.fsync(stream.fileno())
            _seal(w, self.pending, secrets.token_bytes(32))
        if not standby:
            _unlock(w, self.folder)
        disk = self.folder / "disk"
        if _disk(disk).st_nlink != 1:
            raise ValueError("Unexpected workspace disk links. Check rekey cleanup.")
        # Register the workspace inode in Lima's private raw disk store only
        # for this clone. No disk copy, path from the caller or host share.
        self.registration.mkdir(mode=0o700)
        try:
            os.link(disk, self.registration / "datadisk", follow_symlinks=False)
        except BaseException:
            self.registration.rmdir()
            raise
        handed_off = False
        try:
            yield
            # An armed, single-use boot owns this hard link until clone removal.
            handed_off = standby
        finally:
            if not handed_off:
                _detach(self.registration, self.folder / "disk")
            if self.folder == self.pending:
                shutil.rmtree(self.pending)

    def open(self, guest, target, runner):
        secret = _unlock(self.workspace, self.folder)
        guest(
            target.name,
            "sudo",
            runner,
            "volume",
            self.name,
            "init" if self.new else "open",
            input=secret,
            no_start=True,
            timeout=100,
        )
        if self.new:
            self.pending.rename(self.live)
            self.folder = self.live
            _sync_dir(self.workspace.path)
            self.new = False
        index = self.workspace._index()
        if index.get("volume") is not True:
            index["volume"] = True
            self.workspace._publish(index)


def plan(w, home, requested, services):
    if w is None:
        return None
    if present(w) or requested or services:
        return Volume(w, home)
    return None

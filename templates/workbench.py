"""Guest admin only. Verify pinned layers before unpacking as the unprivileged agent."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile

VERIFIER = Path("/usr/local/sbin/cell-workbench.py")
UNIT = Path("/etc/systemd/system/cell-workbench.service")
RESULT = Path("/run/cell-workbench.json")


def file_kind(path, info):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if os.fstat(fd) != info:
            raise ValueError("Workbench member changed before hashing")
        # Avoid a Python file wrapper per tiny member on a cold Folio boot.
        if info.st_size < 65536:
            data = os.read(fd, info.st_size + 1)
            if len(data) != info.st_size:
                raise ValueError("Workbench member changed while hashing")
            digest = hashlib.sha256(data)
        else:
            with os.fdopen(fd, "rb", buffering=0, closefd=False) as stream:
                digest = hashlib.file_digest(stream, "sha256")
        return "f:" + digest.hexdigest()
    finally:
        os.close(fd)


def check_owner(info):
    if info.st_uid or info.st_gid:
        raise ValueError("Unsafe Workbench ownership")


def measure(root):
    entries = {}
    directories = [(os.fspath(root), "")]
    pending = deque()

    def finish():
        name, mode, future = pending.popleft()
        entries[name] = (mode, future.result())

    # Overlap large reads with the directory walk on a cold clone. Bound
    # disk concurrency and memory, and retain the exact pinned tree format.
    with ThreadPoolExecutor(max_workers=min(3, os.cpu_count() or 1)) as readers:
        while directories:
            directory, prefix = directories.pop()
            with os.scandir(directory) as children:
                for child in children:
                    info = child.stat(follow_symlinks=False)
                    mode = stat.S_IMODE(info.st_mode)
                    name = prefix + child.name
                    check_owner(info)
                    if not stat.S_ISLNK(info.st_mode) and mode & 0o7022:
                        raise ValueError("Unsafe Workbench permissions")
                    if stat.S_ISLNK(info.st_mode):
                        kind = "s:" + os.readlink(child.path)
                    elif stat.S_ISDIR(info.st_mode):
                        kind = "d"
                        directories.append((child.path, name + "/"))
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        if info.st_size >= 65536:
                            if len(pending) >= 24:
                                finish()
                            pending.append(
                                (
                                    name,
                                    mode,
                                    readers.submit(file_kind, child.path, info),
                                )
                            )
                            continue
                        kind = file_kind(child.path, info)
                    else:
                        raise ValueError("Unexpected Workbench member")
                    entries[name] = (mode, kind)
        while pending:
            finish()
    return hashlib.sha256(
        json.dumps(entries, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def unpack(source, directory, layers):
    agent = pwd.getpwnam("agent")
    os.chown(directory, agent.pw_uid, agent.pw_gid)
    for layer in layers:
        digest, size = layer.split(":")
        remaining = int(size)
        checksum = hashlib.sha256()
        with tempfile.TemporaryFile(dir="/opt") as tmp:
            while remaining:
                data = source.read(min(1024**2, remaining))
                if not data:
                    raise ValueError("Short Workbench layer")
                tmp.write(data)
                checksum.update(data)
                remaining -= len(data)
            if checksum.hexdigest() != digest:
                raise ValueError("Unverified Workbench layer")
            tmp.seek(0)
            subprocess.run(
                [
                    "/usr/bin/tar",
                    "--extract",
                    "--file=-",
                    "--no-same-owner",
                    "--no-same-permissions",
                ],
                cwd=directory,
                env={"PATH": "/usr/bin:/bin"},
                stdin=tmp,
                check=True,
                user=agent.pw_uid,
                group=agent.pw_gid,
                extra_groups=[],
                umask=0o022,
            )
    if source.read(1):
        raise ValueError("Unexpected Workbench bytes")
    os.chown(directory, 0, 0)
    for path in directory.rglob("*"):
        os.chown(path, 0, 0, follow_symlinks=False)


def check_path(root):
    if not re.fullmatch(r"/opt/worker(?:-[a-f0-9]{64})?", str(root)):
        raise ValueError("Invalid Workbench path")


def unit(root):
    check_path(root)
    return f"""[Unit]
Description=Measure the read-only Cell worker
After=local-fs.target

[Service]
Type=oneshot
RemainAfterExit=yes
UMask=0077
TimeoutStartSec=110
ExecStart=/usr/bin/python3 -IB {VERIFIER} boot {root}
"""


def prepare(root, source):
    # Only the clean template builder calls this. The first run of the
    # service is on the next boot, in a disposable clone.
    text = unit(root)
    with VERIFIER.open("xb") as f:
        f.write(source)
    with UNIT.open("x") as f:
        f.write(text)
    (UNIT.parent / "multi-user.target.wants" / UNIT.name).symlink_to(UNIT)


def mount_identity(root):
    if not os.statvfs(root).f_flag & os.ST_RDONLY:
        raise ValueError("Workbench mount is writable")
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = Path(f"/proc/self/fdinfo/{fd}").read_text()
        mount = re.search(r"^mnt_id:\s*(\d+)$", info, re.M)
        if not mount:
            raise ValueError("Missing Workbench mount identity")
        st = os.fstat(fd)
        return dict(
            boot=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
            mount=mount[1],
            device=st.st_dev,
            inode=st.st_ino,
            path=str(root),
        )
    finally:
        os.close(fd)


def check_root(root):
    st = root.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid or st.st_mode & 0o022:
        raise ValueError("Unsafe Workbench root")


def boot(root):
    check_path(root)
    check_root(root)
    subprocess.run(["/usr/bin/mount", "--bind", root, root], check=True)
    subprocess.run(["/usr/bin/mount", "-o", "remount,bind,ro", root], check=True)
    identity = mount_identity(root)
    tree = measure(root)
    if mount_identity(root) != identity:
        raise ValueError("Workbench changed during boot")
    verifier = hashlib.sha256(VERIFIER.read_bytes()).hexdigest()
    with RESULT.open("x") as result:
        os.fchmod(result.fileno(), 0o600)
        json.dump(dict(identity=identity, tree=tree, verifier=verifier), result)


def checked_tree(root, script_digest):
    # Old templates and upgraded verifiers still do a complete inline walk.
    if (
        not os.path.lexists(UNIT)
        or hashlib.sha256(VERIFIER.read_bytes()).hexdigest() != script_digest
    ):
        return measure(root), "ready"
    if UNIT.read_text() != unit(root):
        raise ValueError("Unexpected Workbench unit")
    # Join this boot's oneshot. Its result exists only in the guest's /run.
    subprocess.run(["/usr/bin/systemctl", "start", UNIT.name], check=True, timeout=115)
    with os.fdopen(
        os.open(RESULT, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as result_file:
        info = os.fstat(result_file.fileno())
        check_owner(info)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o077
            or info.st_nlink != 1
            or info.st_size > 4096
        ):
            raise ValueError("Invalid Workbench result")
        result = json.loads(result_file.read(4097))
    if result["verifier"] != script_digest or result["identity"] != mount_identity(
        root
    ):
        raise ValueError("Workbench boot or mount changed")
    return result["tree"], "boot-verified"


def main(expected, action, *layers):
    if expected == "boot":
        return boot(Path(action))
    root = Path("/opt/worker")
    if action.startswith("slot="):
        index = action.removeprefix("slot=")
        if not re.fullmatch("[0-9a-f]{64}", index) or not layers:
            raise ValueError("Invalid worker slot")
        root = Path("/opt/worker-" + index)
        action, *layers = layers
    if action == "prepare":
        check_root(root)
        prepare(root, sys.stdin.buffer.read())
        return
    if action == "check":
        if not os.path.lexists(root):
            print("missing")
            return
        check_root(root)
        tree, status = checked_tree(root, *layers)
        if tree != expected:
            raise ValueError("Changed Workbench tree")
        print(status)
        return
    if action != "install" or os.path.lexists(root):
        raise ValueError("Refusing to replace an existing worker")
    with tempfile.TemporaryDirectory(dir="/opt") as temp:
        directory = Path(temp)
        unpack(sys.stdin.buffer, directory, layers)
        if measure(directory) != expected:
            raise ValueError("Workbench installation failed verification")
        directory.rename(root)


if __name__ == "__main__":
    main(*sys.argv[1:])

"""Guest-only LUKS2 data filesystem. No persistent keys on the VM disk."""

import os
from pathlib import Path
import re
import stat
import subprocess

ROOT = Path("/run/cell-volume")
DEVICE = "/dev/mapper/cell-data"
SIZE = 8 * 1024**3


def command(*args, secret=None):
    # Never log cryptsetup input or forward diagnostics from the device.
    return subprocess.run(
        args,
        input=secret if secret is not None else b"",
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=40,
    ).stdout.strip()


def open_volume(work, agent, name, mode, key):
    if (
        not re.fullmatch(r"d[0-9a-f]{10}", name)
        or mode not in ("init", "open")
        or len(key) != 32
        or os.path.lexists(ROOT)
        or os.path.lexists(DEVICE)
    ):
        raise ValueError("Invalid disk handoff")
    outer = Path("/mnt/lima-" + name)
    if (
        outer.is_symlink()
        or not outer.is_mount()
        or command("findmnt", "-rnM", outer, "-o", "FSTYPE,LABEL")
        != f"ext4 lima-{name}".encode()
    ):
        raise ValueError("Expected dedicated data disk")
    os.chmod(outer, 0o700)
    image = outer / "data.luks"
    if mode == "init":
        with image.open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.truncate(SIZE)
            os.fsync(f.fileno())
    st = image.lstat()
    if (
        not stat.S_ISREG(st.st_mode)
        or st.st_nlink != 1
        or st.st_uid != 0
        or st.st_size != SIZE
        or st.st_mode & 0o077
    ):
        raise ValueError("Invalid data image")
    if mode == "init":
        command(
            "cryptsetup",
            "luksFormat",
            "--type",
            "luks2",
            "--batch-mode",
            "--pbkdf",
            "argon2id",
            "--pbkdf-memory",
            "65536",
            "--iter-time",
            "500",
            "--key-file",
            "-",
            image,
            secret=key,
        )
    command(
        "cryptsetup",
        "open",
        "--type",
        "luks2",
        "--key-file",
        "-",
        image,
        "cell-data",
        secret=key,
    )
    (work / "volume-open").touch(mode=0o600, exist_ok=False)
    if mode == "init":
        command("mkfs.ext4", "-q", "-m", "1", DEVICE)
    ROOT.mkdir(mode=0o700)
    command("mount", "-t", "ext4", "-o", "nosuid,nodev", DEVICE, ROOT)
    if not ROOT.is_mount():
        raise RuntimeError("Data mount unavailable")
    if mode == "init":
        ROOT.chmod(0o700)
        (ROOT / "services").mkdir(mode=0o700)
        for name in ("data", "cache"):
            folder = ROOT / name
            folder.mkdir(mode=0o700)
            os.chown(folder, agent.pw_uid, agent.pw_gid)
        command("sync", "-f", ROOT)
        command("sync", "-f", outer)
    for name, uid in (("data", agent.pw_uid), ("cache", agent.pw_uid), ("services", 0)):
        info = (ROOT / name).lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid:
            raise ValueError("Invalid volume layout")
    (work / "volume-ready").touch(mode=0o600, exist_ok=False)


def close_volume(work):
    if (work / "volume-open").exists():
        if ROOT.is_mount():
            command("umount", ROOT)
        command("cryptsetup", "close", "cell-data")
        if ROOT.exists():
            ROOT.rmdir()
        (work / "volume-open").unlink()
        (work / "volume-ready").unlink(missing_ok=True)

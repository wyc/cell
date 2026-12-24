#!/usr/bin/env python3
"""Preview the pre-pilot Cell export leftovers on this Mac. Never empty Trash."""

import argparse
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile

# Acme pilot baseline, 2026-12-18 11:38:30 Asia/Taipei. Never select newer files.
CUTOFF = 1797565110


def inspect_folder(folder):
    if not re.fullmatch(r"cell-show\.[a-zA-Z0-9]{6}", folder.name):
        return None
    st = folder.lstat()
    if not (
        stat.S_ISDIR(st.st_mode)
        and st.st_uid == os.getuid()
        and stat.S_IMODE(st.st_mode) == 0o700
    ):
        return None
    entries = set(folder.iterdir())
    db = folder / "export.db"
    if db not in entries or entries - {db, folder / "sandbox.sb"}:
        return None
    result = {}
    for path in [folder, *entries]:
        info = path.lstat()
        if info.st_uid != os.getuid() or max(info.st_mtime, info.st_ctime) >= CUTOFF:
            return None
        if path != folder and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
            return None
        if path.name == "sandbox.sb" and info.st_size > 4096:
            return None
        result[path] = (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_ctime_ns,
            info.st_mtime_ns,
        )
    with os.fdopen(
        os.open(db, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb", buffering=0
    ) as f:
        if f.read(16) != b"SQLite format 3\0":
            return None
    return result


def busy_folders(candidates):
    if not candidates:
        return set()
    # Include an open control file. An empty or failed lsof scan cannot authorize a move.
    control = Path(__file__).resolve()
    paths = [p for snapshot in candidates.values() for p in snapshot]
    with control.open("rb"):
        result = subprocess.run(
            ["/usr/sbin/lsof", "-nP", "-Fi", control, *paths],
            capture_output=True,
            text=True,
            timeout=30,
        )
    inodes = {
        int(s[1:])
        for s in result.stdout.splitlines()
        if s.startswith("i") and s[1:].isdigit()
    }
    # On macOS, lsof returns 1 when even one requested path has no open handle.
    # Still require the positive control and a clean diagnostic stream.
    if (
        result.returncode not in (0, 1)
        or result.stderr
        or control.stat().st_ino not in inodes
    ):
        raise SystemExit("Could not verify open files with lsof. Nothing moved.")
    return {
        folder
        for folder, snapshot in candidates.items()
        if any(info[1] in inodes for info in snapshot.values())
    }


def move_to_trash(candidates, trash):
    busy = busy_folders(candidates)
    target = None
    moved = 0
    for folder, snapshot in candidates.items():
        if folder in busy or inspect_folder(folder) != snapshot:
            continue
        if target is None:
            target = Path(tempfile.mkdtemp(prefix="Cell legacy exports ", dir=trash))
            print(f"Trash folder is {target.name}", flush=True)
        dest = target / folder.name
        if not os.path.lexists(dest):
            # Rename only. Never copy across volumes, overwrite files or recursively delete.
            folder.rename(dest)
            moved += 1
    return moved, target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--trash",
        action="store_true",
        help="ask before moving the previewed folders to Trash",
    )
    args = parser.parse_args()
    if sys.platform != "darwin" or os.getuid() == 0:
        raise SystemExit("Run on macOS as your normal user, without sudo.")
    user_temp = Path(
        subprocess.check_output(
            ["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], text=True
        ).strip()
    ).resolve(strict=True)
    if not re.fullmatch(r"/private/var/folders/[^/]+/[^/]+/T", str(user_temp)):
        raise SystemExit("Unexpected macOS temporary directory.")
    candidates = {}
    for root in (Path("/private/tmp"), user_temp):
        for folder in root.glob("cell-show.??????"):
            snapshot = inspect_folder(folder)
            if snapshot:
                candidates[folder] = snapshot
    if len(candidates) > 95:
        raise SystemExit(
            "More than the 95 previously identified exports matched. Nothing moved."
        )
    busy = busy_folders(candidates)
    for folder in busy:
        del candidates[folder]
    size = sum(
        snapshot[folder / "export.db"][2] for folder, snapshot in candidates.items()
    )
    print(
        f"{len(candidates)} eligible SQLite exports ({size / 1024**2:.2f} MiB). Skipped {len(busy)} open folders."
    )
    for root in (Path("/private/tmp"), user_temp):
        print(f"  {sum(p.parent == root for p in candidates)} in {root}")
    if not candidates or not args.trash:
        print("Nothing moved.")
        return
    trash = Path.home() / ".Trash"
    if trash.is_symlink() or not trash.is_dir() or trash.stat().st_uid != os.getuid():
        raise SystemExit("Could not verify your Trash directory.")
    phrase = f"TRASH {len(candidates)}"
    if (
        not sys.stdin.isatty()
        or input(f"Type {phrase} to move these folders to Trash, or Return to cancel. ")
        != phrase
    ):
        raise SystemExit("Cancelled. Nothing moved.")
    moved, _ = move_to_trash(candidates, trash)
    print(
        f"Moved {moved} folders to Trash. Skipped {len(candidates) - moved} during recheck."
    )
    print("The files remain recoverable in Trash until you remove them there.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(
            f"Stopped. Check the preview and Trash before retrying. {exc}"
        ) from None

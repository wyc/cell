"""Read the prior release before setup and report verified installation results."""

import argparse
import os
from pathlib import Path
import re
import shlex
import stat
import sys
import tempfile


def metadata(path, limit):
    # Only read bounded, regular files. An old installation may have broken links.
    try:
        with os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
        ) as f:
            if stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                return f.read(limit)
    except OSError:
        pass
    return b""


def previous(root):
    release = root / "bin/cell_release.py"
    match = re.search(
        rb'^VERSION = "([0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}(?:-rc\.[1-9][0-9]{0,2})?)"$',
        metadata(release, 65536),
        re.M,
    )
    if match:
        return match[1].decode("ascii")
    if any(
        os.path.lexists(root / p) for p in ("bin/cell", "bin/cell_release.py", "cells")
    ):
        return "unknown"
    return "fresh"


def version(value):
    base, _, rc = value.partition("-rc.")
    return tuple(map(int, base.split("."))), not rc, int(rc or 0)


def install_templates(source, dest, *, preview=False):
    """Replace managed files atomically. Only retire known legacy templates."""
    retired = {"egress.py", "sniproxy.conf"}
    if not os.path.lexists(source / "services.local.json"):
        retired.add("services.local.json")
    exists = os.path.lexists(dest)
    for folder in (source, dest) if exists or not preview else (source,):
        if folder.is_symlink() or not folder.is_dir():
            raise ValueError("Expected a real template directory")

    def files(folder):
        result = {}
        for path in folder.iterdir():
            if path.name.startswith(".") or path.name == "__pycache__":
                continue
            if not stat.S_ISREG(path.lstat().st_mode):
                raise ValueError(
                    "Unexpected template type. Check the release directory."
                )
            result[path.name] = path
        return result

    wanted, current = files(source), files(dest) if exists else {}
    if not wanted or retired.intersection(wanted):
        raise ValueError("Invalid template source")
    if current.keys() - wanted.keys() - retired:
        raise ValueError("Unrecognized installed template. Review it before upgrading.")
    if preview:
        return
    with tempfile.TemporaryDirectory(dir=dest) as staging:
        for name, path in wanted.items():
            target = Path(staging) / name
            target.write_bytes(path.read_bytes())
            target.chmod(0o644)
        for name in wanted:
            os.replace(Path(staging) / name, dest / name)
        for name in retired.intersection(current):
            current[name].unlink()


def report(root, old, new, *, bin_dir, name, offline, linux):
    if old == "fresh":
        print(f"Cell {new} installed.")
    elif old == new:
        print(f"Cell {new} reinstalled.")
    else:
        if old == "unknown":
            print(f"Cell {new} installed. Previous version unknown.")
        elif version(old) > version(new):
            print(f"Cell downgraded {old} → {new}")
            print("Check workspace compatibility before opening saved work.")
        else:
            print(f"Cell updated {old} → {new}")
        print("Existing cells and workspaces preserved.")

    if not bin_dir:
        print("CLI wrapper skipped.")
        return
    cli = (
        "cell"
        if bin_dir == Path("/usr/local/bin")
        else shlex.quote(str(bin_dir / "cell"))
    )
    base = root / "lima/cell-base-workspace-v3"
    if any(os.path.lexists(root / p) for p in ("base.pub", "base.signed")):
        print(f"Verify the signed base and runtime with {cli} image build --verify")
    elif base.is_dir():
        if metadata(root / "logs/workspace-v3.ready", 3) != b"3\n":
            print(f"Rebuild the unverified base with {cli} image build --refresh")
    elif linux or offline:
        print(f"Prepare the base once while online with {cli} image build")

    if old == "fresh":
        if offline:
            print(f"Test the local model with {cli} model ls --test")
        print(f"Get started with {cli} new {name}" + (" --offline" if offline else ""))
        print(f"Explore commands with {cli} --help")
    elif any(
        not cell.is_symlink()
        and (cell / "cell.conf").is_file()
        and not (cell / "config.json").exists()
        for cell in (root / "cells").iterdir()
    ):
        print(
            f"Legacy cells require export. Use {cli} data export NAME --deliverables-only"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--previous", action="store_true")
    action.add_argument("--templates", type=Path)
    action.add_argument("--check-templates", type=Path)
    action.add_argument("--installed")
    parser.add_argument("--from-version")
    parser.add_argument("--bin-dir", type=Path)
    parser.add_argument("--name", default="acme")
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    if args.templates or args.check_templates:
        try:
            install_templates(
                args.templates or args.check_templates,
                args.root / "share/cells/templates",
                preview=bool(args.check_templates),
            )
        except ValueError as exc:
            sys.exit(str(exc))
    elif args.previous:
        print(previous(args.root))
    else:
        report(
            args.root,
            args.from_version,
            args.installed,
            bin_dir=args.bin_dir,
            name=args.name,
            offline=args.offline,
            linux=sys.platform == "linux",
        )

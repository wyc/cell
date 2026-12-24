#!/usr/bin/env python3
"""Register a reproducible local preview for a new pilot. Does not sign or deploy."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import tarfile
import tempfile
import sys

ROOT = Path(__file__).resolve().parents[2]
workbench = runpy.run_path(str(ROOT / "bin/cell_workbench.py"))


def record(api, folder, layers):
    entries = {}
    pins = []
    for desc in layers:
        path = api["checked_blob"](folder, desc, "layer.v1.tar")
        pins.append([path.name, desc["size"]])
        with tarfile.open(path, "r:") as tar:
            for member in tar:
                if member.isdir():
                    kind = "d"
                elif member.issym():
                    kind = "s:" + member.linkname
                elif member.isfile():
                    with tar.extractfile(member) as src:
                        kind = "f:" + hashlib.file_digest(src, "sha256").hexdigest()
                else:
                    raise ValueError("Unsupported layer member")
                if member.name in entries and (
                    kind != "d" or entries[member.name] != (member.mode, kind)
                ):
                    raise ValueError("Overlapping layers")
                entries[member.name] = (member.mode, kind)
    return {"layers": pins, "tree": api["sha"](api["encode"](entries))}


def pin_version(pins, index, requested):
    """Keep existing labels immutable. Default new pins to the next patch."""
    parse = workbench["version_tuple"]
    previous = pins.get(index, {}).get("version")
    if previous is not None:
        if requested is not None and previous != requested:
            raise ValueError("This digest already has a different worker version")
        return previous
    last = max(
        (parse(image["version"]) for image in pins.values() if "version" in image),
        default=(0, 0, 0),
    )
    if requested is None:
        requested = (
            f"{last[0]}.{last[1]}.{last[2] + 1}" if last != (0, 0, 0) else "0.1.0"
        )
    if parse(requested) <= last:
        raise ValueError("Choose a worker version higher than all existing pins")
    return requested


def main(family):
    api = runpy.run_path(str(ROOT / "images" / family / "image.py"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--version",
        metavar="X.Y.Z",
        help="assign a new release, default to the next patch",
    )
    args = parser.parse_args()
    if os.geteuid() == 0:
        sys.exit("Run the pin helper without sudo.")
    os.umask(0o077)
    api["review_latest"](False)
    out = api["OUT"]
    index = json.loads((out / "latest.json").read_bytes())["indexes"][api["IMAGE"]]
    registry = ROOT / "templates/workbench-images.json"
    pins = json.loads(registry.read_bytes())
    workbench["versions"](registry.parent, family)
    family_pins = {k: v for k, v in pins.items() if v.get("family", "purple") == family}
    if index in pins and index not in family_pins:
        sys.exit("Index belongs to a different family.")
    version = pin_version(family_pins, index, args.version)
    lock = api["inputs"]()
    api["prepare"](lock, True)
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        root = Path(tmp)
        api["assemble"](root, lock)
        verified = api["verify"](root)
        folder = root / api["IMAGE"]
        if api["file_hash"](folder / "index.json") != index:
            sys.exit("Offline rebuild differs. No pins changed.")
        image = {arch: record(api, folder, layers) for arch, layers in verified.items()}
    if index in pins:
        if {
            k: v for k, v in pins[index].items() if k not in ("version", "family")
        } != image:
            sys.exit("Existing tree pin differs. No pins changed.")
        if "version" in pins[index]:
            print(
                f"PASS {family.title()} {version} reproduced. Pilot pins already match."
            )
            return
    pins[index] = dict(image, version=version)
    if family != "purple":
        pins[index]["family"] = family
    with tempfile.NamedTemporaryFile(dir=registry.parent, delete=False) as f:
        f.write((json.dumps(pins, sort_keys=True, indent=2) + "\n").encode())
    os.replace(f.name, registry)
    print(
        f"Added {family.title()} {version} sha256:{index} to {registry}. Review before installing. Existing pilots keep their pins."
    )


def run(family):
    try:
        main(family)
    except (ValueError, OSError, KeyError, tarfile.TarError) as exc:
        sys.exit(f"Pilot pin failed. {exc}")

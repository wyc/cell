#!/usr/bin/env python3
"""Create a fresh Workbench Cell and run its network-isolated synthetic test."""

import argparse
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MODEL = "near/deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated"


def main(family):
    api = runpy.run_path(str(ROOT / "images" / family / "image.py"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", nargs="?", default=family)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate inputs only, without creating or starting a cell",
    )
    parser.add_argument(
        "--offline", action="store_true", help="Use a staged local Qwen model"
    )
    args = parser.parse_args()
    model = "local/qwen" if args.offline else MODEL
    if os.geteuid() == 0:
        sys.exit("Run this helper as your usual user")
    wb = runpy.run_path(str(ROOT / "bin/cell_workbench.py"))
    api["review_latest"](False)
    report = json.loads((api["OUT"] / "latest.json").read_bytes())
    digest = report["indexes"][api["IMAGE"]]
    image = wb["native"](ROOT / "templates", digest)
    blobs = api["OUT"] / report["directory"] / api["IMAGE"] / "blobs/sha256"
    version = wb["versions"](ROOT / "templates", family).get("sha256:" + digest)
    if not version:
        sys.exit("Image version is not registered for this family.")
    print(f"{family.title()} {version or 'unversioned'}  sha256:{digest}", flush=True)
    print(f"Pilot model {model}", flush=True)
    if args.check:
        print("PASS pinned Workbench image. No cell started.")
        return
    with subprocess.Popen(
        [
            "cell",
            "new",
            args.name,
            *(["--offline"] if args.offline else ["--model", model]),
            "--workbench-stdin",
        ],
        stdin=subprocess.PIPE,
    ) as proc:
        try:
            with proc.stdin as dest:
                dest.write(digest.encode("ascii"))
                for sha, size in image["layers"]:
                    with (blobs / sha).open("rb") as source:
                        shutil.copyfileobj(source, dest, length=1024**2)
        except BrokenPipeError:
            sys.exit(
                "The installed Cell launcher declined the pilot. Check its message above."
            )
        if proc.wait():
            sys.exit("Cell creation failed.")
    subprocess.run(["cell", "test-egress", args.name], check=True)
    print(f"PASS pilot stopped. For inference use cell run {args.name} --incognito")


def run(family):
    try:
        main(family)
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Workbench pilot failed. {exc}")

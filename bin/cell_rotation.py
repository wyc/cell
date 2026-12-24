#!/usr/bin/python3 -I
"""Interactive administrator approval. Only the unprivileged service contacts NEAR."""

import argparse
import contextlib
import fcntl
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
from cell_assurance import (
    DEFAULT_NEAR,
    LEGACY_NEAR,
    KIMI,
    NEAR_ALIASES,
    FOLLOW,
    FIELDS,
    deployment,
    near_rules,
    retired_rules,
    follows,
)
from cell_labels import validate_label
import cell_prompt

BIN = Path(__file__).resolve().parent
LIMIT = 2 * 1024**2


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read_policy(path):
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as f:
        info = os.fstat(f.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_nlink == 1
            and info.st_uid == os.geteuid()
            and not info.st_mode & 0o022
            and info.st_size <= LIMIT,
            "Expected a protected administrator policy",
        )
        raw = f.read(LIMIT + 1)
        require(len(raw) == info.st_size, "Policy changed during review")
        return raw


def observe(home, name, incognito):
    owner = (home / "cells").lstat()
    require(
        stat.S_ISDIR(owner.st_mode) and owner.st_uid != 0,
        "Expected a separate Cell service account",
    )
    route = ["--incognito"] if incognito else []
    print("Checking live NEAR evidence…", flush=True)
    proc = subprocess.run(
        [str(home / "bin/launch"), "trust", name, *route, "--live", "--json"],
        user=owner.st_uid,
        group=pwd.getpwuid(owner.st_uid).pw_gid,
        extra_groups=[],
        cwd="/",
        env={"PATH": "/usr/bin:/bin"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=105,
    )
    require(
        proc.stdout and len(proc.stdout) <= 65536,
        f"No verified measurement. Run cell model trust {name}{' --incognito' if incognito else ''} --live for details.",
    )
    report = json.loads(proc.stdout)
    require(
        isinstance(report, dict)
        and report.get("source") == "administrator"
        and (proc.returncode, report.get("live"))
        in ((0, "match"), (1, "unapproved"), (0, "accepted")),
        "Expected a live administrator NEAR deployment",
    )
    return report["model"], deployment(report["observed"])


@contextlib.contextmanager
def idle_cells(home):
    # Disposable routing can select this model even in another cell.
    locks = home / "logs/locks"
    cells = home / "cells"
    uid = cells.lstat().st_uid
    for path in (cells, home / "logs", locks):
        info = path.lstat()
        require(
            stat.S_ISDIR(info.st_mode) and info.st_uid == uid,
            "Invalid service directory",
        )
    with contextlib.ExitStack() as stack:

        def acquire(label):
            fd = os.open(
                locks / (label + ".lock"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
            )
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == uid
                and info.st_nlink == 1,
                "Invalid cell lock",
            )
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        acquire("_registry")
        for folder in cells.iterdir():
            require(stat.S_ISDIR(folder.lstat().st_mode), "Unexpected cell entry")
            acquire(validate_label(folder.name))
        yield


def publish(home, original, updated):
    raw = (json.dumps(updated, indent=2, allow_nan=False) + "\n").encode()
    require(len(raw) <= LIMIT, "Policy history too large")
    target = home / "policy.json"
    backup = home / (
        "near-policy.before-" + hashlib.sha256(original).hexdigest() + ".json"
    )
    with idle_cells(home):
        require(read_policy(target) == original, "Policy changed during review")
        if os.path.lexists(backup):
            require(read_policy(backup) == original, "Policy backup conflict")
        else:
            with tempfile.NamedTemporaryFile(dir=home) as f:
                f.write(original)
                f.flush()
                os.fsync(f.fileno())
                os.link(f.name, backup)
        with tempfile.NamedTemporaryFile(dir=home, delete=False) as f:
            tmp = Path(f.name)
            try:
                f.write(raw)
                f.flush()
                os.fchmod(f.fileno(), 0o644)
                os.fsync(f.fileno())
                os.replace(tmp, target)
            finally:
                tmp.unlink(missing_ok=True)
    return backup


def follow_near(home):
    """One administrative choice. No provider, workspace, or credential access."""
    original = read_policy(home / "policy.json")
    entries = json.loads(original)
    require(
        isinstance(entries, dict) and DEFAULT_NEAR in entries,
        "Expected an administrator policy for 1214",
    )
    automatic = []
    enrolling = []
    for alias, model in NEAR_ALIASES.items():
        new = model not in entries
        entry = entries.setdefault(model, dict(compose=[], gateway=[], rotation=FOLLOW))
        active = near_rules(model, entry)
        prior = retired_rules(model, entry)
        if not follows(active):
            # Preserve explicit pins for routes outside the original migration.
            if model not in (DEFAULT_NEAR, KIMI):
                print(f"Kept the existing pin policy for {alias}.")
                continue
            require(active.get("deployments"), "Expected four-pin baseline")
            if active not in prior:
                prior.append(active)
        if model == DEFAULT_NEAR:
            entry.pop("incognito_for", None)
            if LEGACY_NEAR in entries:
                legacy = entries.pop(LEGACY_NEAR)
                prior.extend(retired_rules(LEGACY_NEAR, legacy))
                prior.append(near_rules(LEGACY_NEAR, legacy))
        entry["rotation"] = FOLLOW
        entry["retired"] = prior
        if new or not follows(active):
            enrolling.append(alias)
        near_rules(model, entry)
        retired_rules(model, entry)
        automatic.append(alias)
    if entries != json.loads(original):
        print("Review NEAR trust for all cells on this installation.")
        if enrolling:
            print("Enable automatic updates for " + ", ".join(enrolling) + ".")
        if LEGACY_NEAR in json.loads(original):
            print("Retire 1017 and move its cells to 1214.")
        print(
            "NEAR can change or roll back model and gateway software without further approval."
        )
        print(
            "Hardware verification remains required. Model weights and retention remain unverified."
        )
        if (
            cell_prompt.ask(
                "Type 'trust near' to approve, or Return to cancel. ", output=sys.stdout
            )
            != "trust near"
        ):
            print("Cancelled. Policy unchanged.")
            return
        backup = publish(home, original, entries)
        print(f"Saved previous policy in {backup}.")
    print("Automatic NEAR rotation enabled for " + ", ".join(automatic) + ".")
    print(
        "Cell will verify hardware and trust NEAR to update model and gateway software."
    )


def rotate(home, name, incognito, *, add=False, retire=None):
    validate_label(name)
    require(
        os.path.lexists(home / "policy.json"),
        "Rotation requires an administrator policy",
    )
    # Check before asking for approval. Reacquire through publication to
    # exclude sessions that started while the operator reviewed the pins.
    with idle_cells(home):
        original = read_policy(home / "policy.json")
    policies = json.loads(original)
    model, pins = observe(home, name, incognito)
    require(
        isinstance(model, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}", model)
        and model in policies,
        "Unknown administrator model",
    )
    entry = policies[model]
    active = near_rules(model, entry)
    prior = retired_rules(model, entry)
    rows = active.get("deployments", [])
    automatic = follows(active)
    if automatic:
        require(
            not add and retire is None, "Use --rotate to return to exact pins first"
        )
        print(
            "Approving this deployment will turn off automatic rotation for this model."
        )
    else:
        require(rows, "Rotation requires existing four-pin approvals")
    if retire is not None:
        require(
            not add and len(rows) > 1 and 1 <= retire <= len(rows),
            "Choose a valid deployment and keep at least one approval",
        )
        require(
            pins in rows and pins != rows[retire - 1],
            "Retirement requires a live match for another approved deployment",
        )
    elif pins in rows and not automatic:
        print("The observed deployment is already approved. No changes.")
        return
    print(
        f"NEAR  {model}\nThis changes every cell using this model, including disposable sessions."
    )
    print(
        "Hardware checks passed. Software, model weights and retention have no independent review here."
    )
    print("This check samples one deployment. Other replicas may differ.")
    index = 0
    if automatic:
        rows = [dict.fromkeys(FIELDS, "automatic")]
    if add:
        require(len(rows) < 64, "Retire an old deployment before adding another")
        index = min(
            range(len(rows)), key=lambda i: sum(rows[i][k] != pins[k] for k in FIELDS)
        )
        print(
            f"Comparing with deployment {index + 1}. All existing approvals will remain active."
        )
    elif retire is not None:
        index = retire - 1
        print(
            f"Retiring deployment {retire}. Live deployment {rows.index(pins) + 1} stays active."
        )
    elif len(rows) > 1:
        for number, row in enumerate(rows, 1):
            print(f"Deployment {number}")
            for field in FIELDS:
                print(f"  {field:14} {row[field]}")
        selection = cell_prompt.ask(
            "Number to replace, or Return to cancel. ",
            choices=len(rows),
            output=sys.stdout,
        )
        if not selection:
            print("Cancelled. No changes.")
            return
        require(
            selection in {str(i + 1) for i in range(len(rows))},
            "Invalid deployment number",
        )
        index = int(selection) - 1
    old = rows[index]
    updated_rows = rows.copy()
    if retire is not None:
        for field in FIELDS:
            print(f"{field:14} retire  {old[field]}")
        updated_rows.pop(index)
        action = f"retire deployment {retire}"
    else:
        for field in FIELDS:
            if old[field] == pins[field]:
                print(f"{field:14} same  {pins[field]}")
            else:
                print(f"{field:14} old   {old[field]}\n{'':14} new   {pins[field]}")
        if add:
            updated_rows.append(pins)
            action = "add this deployment"
        else:
            updated_rows[index] = pins
            action = "replace these pins"
    if not add:
        print(
            "The old deployment will remain available only for verifying historical records."
        )
    updated = dict(entry, deployments=updated_rows)
    updated.pop("rotation", None)
    for field in FIELDS[:2]:
        updated[field] = list(dict.fromkeys(row[field] for row in updated_rows))
    new_rules = near_rules(model, updated)
    updated["retired"] = [p for p in prior if p not in (active, new_rules)] + [active]
    retired_rules(model, updated)
    token = hashlib.sha256(
        json.dumps([model, action, rows, pins], sort_keys=True).encode()
    ).hexdigest()[:12]
    approval = "approve " + token
    if (
        cell_prompt.ask(
            f"Type '{approval}' to {action}, or Return to cancel. ", output=sys.stdout
        )
        != approval
    ):
        print("Cancelled. No changes.")
        return
    require(
        observe(home, name, incognito) == (model, pins),
        "Live deployment changed during review",
    )
    policies[model] = updated
    backup = publish(home, original, policies)
    verb = "Retired" if retire is not None else "Approved"
    print(
        f"{verb} NEAR deployment for {model}. Active deployments {len(updated_rows)}. Previous policy saved in {backup}."
    )


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("name", nargs="?")
    parser.add_argument("--incognito", action="store_true")
    changes = parser.add_mutually_exclusive_group()
    changes.add_argument("--provider", choices=("near",))
    changes.add_argument("--add", action="store_true")
    changes.add_argument("--retire", type=int)
    args = parser.parse_args()
    require(
        os.geteuid() == 0 and sys.stdin.isatty() and sys.stdout.isatty(),
        "Run cell model trust from an administrator terminal",
    )
    for path in (BIN.parent, BIN, BIN / "launch"):
        info = path.lstat()
        require(
            info.st_uid == 0
            and not info.st_mode & 0o022
            and not stat.S_ISLNK(info.st_mode),
            "Expected a protected Cell installation",
        )
    if args.provider:
        require(args.name is None and not args.incognito, "Choose a provider or a cell")
        return follow_near(BIN.parent)
    require(args.name, "Choose a cell")
    rotate(BIN.parent, args.name, args.incognito, add=args.add, retire=args.retire)


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("Cell is busy. End active sessions before rotating pins.")
    except (KeyboardInterrupt, EOFError):
        sys.exit(
            "Review interrupted. Check the active policy with cell model trust NAME."
        )
    except (ValueError, OSError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        sys.exit(f"Cannot rotate NEAR deployment. {exc}")

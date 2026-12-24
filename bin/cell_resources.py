"""Cell resource policy and portable, data-only creation recipes."""

import argparse
import json
import os
import re
import stat
import subprocess
import sys
import tomllib

DEFAULT = dict(cpus=4, memory=8, disk=64, scratch=2)
VM_FIELDS = ("cpus", "memory", "disk")
GIB = 1024**3


def gib(value):
    if not re.fullmatch(r"[1-9][0-9]{0,3}(?:GiB)?", value):
        raise argparse.ArgumentTypeError("use whole GiB, for example 12GiB")
    return int(value.removesuffix("GiB"))


def options(parser):
    parser.add_argument("--cpus", type=int, help="virtual CPUs (default 4)")
    parser.add_argument("--memory", type=gib, help="guest RAM (default 8GiB)")
    parser.add_argument(
        "--disk", type=gib, help="virtual disk, grow only (default 64GiB)"
    )
    parser.add_argument(
        "--scratch", type=gib, help="RAM workspace limit (default 2GiB)"
    )


def changes(args):
    return {k: getattr(args, k) for k in DEFAULT if getattr(args, k, None) is not None}


def validate(values):
    if (
        not isinstance(values, dict)
        or values.keys() != DEFAULT.keys()
        or any(type(v) is not int for v in values.values())
    ):
        raise ValueError("Invalid resource settings")
    for key, low, high in (
        ("cpus", 1, 128),
        ("memory", 4, 1024),
        ("disk", 64, 4096),
        ("scratch", 1, 512),
    ):
        if not low <= values[key] <= high:
            unit = "" if key == "cpus" else " GiB"
            raise ValueError(f"Choose {low} to {high}{unit} for {key}")
    if values["scratch"] * 2 > values["memory"]:
        raise ValueError("Scratch may use at most half of guest RAM")
    return values


def plan(previous, updates):
    values = validate(previous | updates)
    if values["disk"] < previous["disk"]:
        raise ValueError("Cannot shrink a virtual disk")
    if "cpus" in updates and values["cpus"] > (os.cpu_count() or 128):
        raise ValueError("Requested CPU count exceeds this host")
    if "memory" in updates:
        if sys.platform == "darwin":
            ram = int(
                subprocess.check_output(
                    ["/usr/sbin/sysctl", "-n", "hw.memsize"], timeout=5
                )
            )
        else:
            ram = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
        if values["memory"] * GIB >= ram:
            raise ValueError("Leave some physical RAM for this host")
    return values


def flags(config):
    if "resources" not in config:
        return []
    values = validate(config["resources"])
    return [f"--{k}={values[k]}" for k in VM_FIELDS]


def check_vm(details, values):
    for key in VM_FIELDS:
        actual = details.get(key)
        expected = values[key] * (1 if key == "cpus" else GIB)
        if actual != expected:
            raise ValueError(
                f"Lima {key} does not match the cell configuration. Check cell inspect and retry cell config set."
            )


def apply(lima, vm, values):
    lima(
        "edit",
        vm,
        "--tty=false",
        "--start=false",
        *flags({"resources": values}),
        timeout=60,
    )
    verify(lima, vm, values)


def verify(lima, vm, values):
    result = lima("list", vm, "--json", stdout=subprocess.PIPE, timeout=10)
    check_vm(json.loads(result.stdout), values)


def recipe(path):
    """Only the operator reads files. Forward explicit scalar options for revalidation."""
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as src:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise ValueError("Use a regular TOML recipe")
        data = src.read(16385)
    if len(data) > 16384:
        raise ValueError("Cell recipe exceeds 16 KiB")
    try:
        params = tomllib.loads(data.decode())
    except (UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise ValueError("Invalid TOML recipe") from exc
    if not params or params.keys() - (DEFAULT.keys() | {"image", "model", "days"}):
        raise ValueError(
            "Recipe keys are image, model, days, cpus, memory, disk and scratch"
        )
    options = []
    for key, value in params.items():
        if key in ("cpus", "days"):
            valid = type(value) is int
        elif key in ("memory", "disk", "scratch"):
            valid = (
                type(value) is int
                or isinstance(value, str)
                and re.fullmatch(r"[0-9]+GiB", value)
            )
        else:
            valid = isinstance(value, str) and re.fullmatch(
                r"[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,255}", value
            )
        if not valid:
            raise ValueError(f"Invalid recipe value for {key}")
        options.append(f"--{key}={value}")
    return options


def render(config):
    image = "sha256:" + config["workbench"] if "workbench" in config else "base"
    lines = [f"image = {json.dumps(image)}", f"model = {json.dumps(config['model'])}"]
    for key, value in validate(config.get("resources", DEFAULT)).items():
        lines.append(f"{key} = {value}" if key == "cpus" else f'{key} = "{value}GiB"')
    return "\n".join(lines)

"""Host-only launch policy and bounded private input framing."""

import hashlib
import hmac
import json
import re
import runpy
from dataclasses import dataclass
from pathlib import Path

from cell_cli import UserError
from cell_store import read, MAX_BLOB, report_names
from cell_labels import RESERVED as RESERVED, validate_label

BASE = Path(__file__).resolve().parents[1]
SHARE = BASE / "share/cells"
PATHS = runpy.run_path(
    str((SHARE if SHARE.is_dir() else BASE) / "templates/work_paths.py")
)
work_path = PATHS["work_path"]

PRIVATE_REQUEST = "Read /input/request.txt and carry out the request."
MAX_PROMPT = 1024**2
MAX_TOTAL = 512 * 1024**2


@dataclass(frozen=True)
class LaunchPolicy:
    mode: str
    workspace: str | None
    chat: str | None
    save_out: bool
    receipts: bool = False


def resolve(
    workspace=None,
    *,
    fresh=False,
    chat=None,
    incognito=False,
    save_out=False,
    receipts=False,
):
    if incognito:
        if workspace is not None or fresh or chat is not None:
            raise ValueError(
                "Use --incognito without a saved workspace, --fresh or --chat."
            )
        return LaunchPolicy("incognito", None, None, save_out, receipts)
    if receipts:
        raise ValueError("--receipts requires --incognito")
    if save_out:
        raise ValueError("--save-out requires --incognito.")
    if fresh and chat is not None:
        raise ValueError("Choose either --fresh or --chat.")
    if chat is not None and not re.fullmatch("[0-9a-f]{32}|[1-9][0-9]{0,8}", chat):
        raise ValueError("Use a positive chat number or a full chat ID")
    return LaunchPolicy(
        "fresh" if fresh else "resume",
        validate_label("default" if workspace is None else workspace),
        chat,
        True,
    )


def prompt(stream):
    data = stream.read(MAX_PROMPT + 1)
    if not data.strip() or len(data) > MAX_PROMPT or b"\0" in data:
        raise UserError("Supply a nonempty prompt up to 1 MiB without NUL bytes.")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise UserError("Supply the prompt as UTF-8 text.") from None
    return data


def layout(size, files, *, snapshot=False):
    if (
        type(size) is not int
        or not 0 <= size <= MAX_PROMPT
        or not isinstance(files, list)
        or len(files) > 256
    ):
        raise ValueError("bad frame")
    seen = {"request.txt"}
    total = size
    for entry in files:
        if not isinstance(entry, list) or len(entry) != 2:
            raise ValueError("invalid file header")
        name, length = entry
        if (
            not isinstance(name, str)
            or name.startswith(".")
            or "/" in name
            or len(name.encode()) > 255
            or work_path(name) in seen
        ):
            raise ValueError("unsafe input name")
        seen.add(work_path(name))
        limit = MAX_TOTAL if snapshot and name == "snapshot.bin" else MAX_BLOB
        if type(length) is not int or not 0 <= length <= limit:
            raise ValueError("bad length")
        total += length
    if total > MAX_TOTAL:
        raise ValueError("oversized input bundle")


def private_inputs(stream, *, reports=None, snapshot=False):
    line = stream.readline(65537)
    if len(line) > 65536 or not line.endswith(b"\n"):
        raise ValueError("bad frame")
    digest = hashlib.sha256(line)
    header = json.loads(line)
    targets = []
    if isinstance(header, dict) and reports is not None and "reports" in header:
        targets = header.pop("reports")
        if not isinstance(targets, list) or not all(
            isinstance(x, str) for x in targets
        ):
            raise ValueError("invalid report targets")
        report_names(targets)
    if not isinstance(header, dict) or set(header) != {"prompt", "files"}:
        raise ValueError("bad frame")
    size, files = header["prompt"], header["files"]
    layout(size, files, snapshot=snapshot)
    result = {}
    if size:
        data = stream.read(size)
        if len(data) != size or not data.strip() or b"\0" in data:
            raise ValueError("bad prompt")
        data.decode("utf-8")
        digest.update(data)
        result["request.txt"] = data
    for name, length in files:
        data = stream.read(length)
        if len(data) != length:
            raise ValueError("truncated file")
        digest.update(data)
        result[name] = data
    if not hmac.compare_digest(stream.read(32), digest.digest()):
        raise ValueError("invalid bundle digest")
    if stream.read(1):
        raise ValueError("trailing data")
    if reports is not None:
        reports.extend(targets)
    return result


def bundle(paths, stream, output, interactive=False):
    if output.isatty():
        raise ValueError("pipe bundle directly to a private invocation")
    task = b"" if interactive else prompt(stream)
    files = [[Path(f).name, Path(f).lstat().st_size] for f in paths]
    write_bundle(
        task,
        files,
        (read(f, size) for f, (_, size) in zip(paths, files, strict=True)),
        output,
    )


def write_bundle(task, files, contents, output, *, reports=None, snapshot=False):
    if output.isatty():
        raise ValueError("pipe bundle directly to a private invocation")
    layout(len(task), files, snapshot=snapshot)
    fields = dict(prompt=len(task), files=files)
    if reports:
        report_names(reports)
        fields["reports"] = reports
    header = json.dumps(fields).encode() + b"\n"
    if len(header) > 65536:
        raise ValueError("too many filenames")
    digest = hashlib.sha256(header + task)
    output.write(header + task)
    for data, (_, size) in zip(contents, files, strict=True):
        if len(data) != size:
            raise ValueError("input changed")
        digest.update(data)
        output.write(data)
    output.write(digest.digest())

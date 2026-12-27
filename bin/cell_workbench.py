"""Pinned native layers for Workbench pilots and signed releases."""

import contextlib
import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(
        r"(?:0|[1-9][0-9]{0,8})(?:\.(?:0|[1-9][0-9]{0,8})){2}", value
    ):
        raise ValueError("Expected a numeric image version like 0.2.0")
    return tuple(map(int, value.split(".")))


def family(templates, index, *, inspect_only=False):
    pins = json.loads((templates / "workbench-images.json").read_bytes())
    if inspect_only and index not in pins:
        return None
    if index not in pins or pins[index].get("family", "purple") not in (
        "folio",
        "purple",
    ):
        raise ValueError("Unknown worker family")
    return pins[index].get("family", "purple")


def versions(templates, family="purple"):
    pins = json.loads((templates / "workbench-images.json").read_bytes())
    result = {}
    for digest, image in pins.items():
        if not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("Invalid Workbench image digest")
        kind = image.get("family", "purple")
        if kind not in ("purple", "folio"):
            raise ValueError("Invalid worker family")
        if kind != family:
            continue
        version = image.get("version")
        if version is not None:
            version_tuple(version)
            if version in result.values():
                raise ValueError("Worker version assigned to multiple digests")
        result["sha256:" + digest] = version
    return result


def native(templates, index):
    if not re.fullmatch("[0-9a-f]{64}", index):
        raise ValueError("Invalid image digest")
    images = json.loads((templates / "workbench-images.json").read_bytes())
    if index not in images:
        raise ValueError("Workbench image not pinned in this installation")
    arch = {"x86_64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine()
    )
    if arch not in images[index]:
        raise ValueError("Workbench requires amd64 or arm64")
    return images[index][arch]


def verify_layers(image, stream, dest=None):
    for expected, size in image["layers"]:
        digest = hashlib.sha256()
        while size:
            data = stream.read(min(1024**2, size))
            if not data:
                raise ValueError("Incomplete Workbench image")
            digest.update(data)
            if dest is not None:
                dest.write(data)
            size -= len(data)
        if digest.hexdigest() != expected:
            raise ValueError("Workbench layer digest mismatch")


def verify_cached(home, templates, index):
    image = native(templates, index)
    with regular_file(home / "home" / ("workbench-" + index)) as stream:
        verify_layers(image, stream)
        if stream.read(1):
            raise ValueError("Unexpected trailing Workbench input")


def receive(home, templates, stream, *, framed=False):
    """No caller-controlled paths, lengths, tar parsing or code execution on the host."""
    if stream.isatty():
        raise ValueError("Use the worker pilot helper to supply the verified image")
    index = stream.read(64).decode("ascii")
    image = native(templates, index)
    print("Checking native Workbench layers…", flush=True)
    with (
        tempfile.TemporaryDirectory(dir=home / "home") as stage,
        (Path(stage) / "image").open("xb") as tmp,
    ):
        verify_layers(image, stream, tmp)
        if framed and stream.read(4) != b"DONE":
            raise ValueError("Image transfer did not finish")
        if stream.read(1):
            raise ValueError("Unexpected trailing Workbench input")
        tmp.flush()
        target = home / "home" / ("workbench-" + index)
        # Publish a complete, immutable-by-convention cache atomically.
        os.replace(tmp.name, target)
    return index


def verifier(templates, name, index, slot):
    image = native(templates, index)
    script = (templates / "workbench.py").read_text()
    args = (name, "sudo", "-n", "/usr/bin/python3", "-I", "-c", script, image["tree"])
    if slot:
        args += ("slot=" + index,)
    return image, script.encode(), args


def prepare_boot(templates, guest, name, config):
    _, source, args = verifier(
        templates, name, config["workbench"], config.get("workbench_slot", False)
    )
    guest(*args, "prepare", input=source, timeout=30, no_start=True)


def install(home, templates, guest, name, index, *, slot=False):
    image, source, args = verifier(templates, name, index, slot)
    checked = guest(
        *args,
        "check",
        hashlib.sha256(source).hexdigest(),
        stdout=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        timeout=120,
        no_start=True,
    )
    if checked.stdout.strip() == b"boot-verified":
        print("Workbench tree verified during this boot.", file=sys.stderr, flush=True)
        return
    if checked.stdout.strip() == b"ready":
        return
    if checked.stdout.strip() != b"missing":
        raise ValueError("Unexpected Workbench check result")
    print(
        "Installing the native Workbench in the isolated VM…",
        file=sys.stderr,
        flush=True,
    )
    path = home / "home" / ("workbench-" + index)
    with regular_file(path) as stream:
        sizes = [f"{digest}:{size}" for digest, size in image["layers"]]
        guest(*args, "install", *sizes, stdin=stream, timeout=600, no_start=True)


def catalog(home, templates):
    for kind in ("purple", "folio"):
        for digest, version in versions(templates, kind).items():
            index = digest[7:]
            layers = native(templates, index)["layers"]
            size = sum(length for _, length in layers)
            cached = False
            if home is not None:
                try:
                    info = (home / "home" / ("workbench-" + index)).lstat()
                    cached = stat.S_ISREG(info.st_mode) and info.st_size == size
                except FileNotFoundError:
                    pass
            yield dict(
                family=kind, version=version, digest=digest, cached=cached, bytes=size
            )


def select(home, templates, selector):
    if selector == "base":
        return None
    rows = list(catalog(home, templates))
    for row in rows:
        name = row["family"]
        if selector == row["digest"] or (
            row["version"] and selector == f"{name}:{row['version']}"
        ):
            return row
    matches = [row for row in rows if row["family"] == selector and row["version"]]
    if not matches:
        raise ValueError("Unknown image. See cell image ls for installed pins.")
    return max(matches, key=lambda row: version_tuple(row["version"]))


def cached_image(home, templates, selector):
    row = select(home, templates, selector)
    if not row:
        return None
    if not row["cached"]:
        raise ValueError(
            f"Image not cached. Use cell image load .{row['family']}-build or supply the pinned OCI layout."
        )
    return row["digest"][7:]


def worker_path(config):
    if not config.get("workbench_slot"):
        return "/opt/worker"
    digest = config["workbench"]
    if not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid worker slot")
    return "/opt/worker-" + digest


def regular_file(path):
    stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise ValueError("Expected a regular image file")
    return stream


def layout(templates, directory):
    """Resolve a local OCI layout or the latest output of a Cell image build."""
    if not (directory / "index.json").exists():
        with regular_file(directory / "latest.json") as report:
            raw = report.read(16385)
            if len(raw) > 16384:
                raise ValueError("Build report too large")
            data = json.loads(raw)
        build = data["directory"]
        if not re.fullmatch("build-[A-Za-z0-9_-]+", build) or len(data["indexes"]) != 1:
            raise ValueError("Invalid build directory")
        name, expected = next(iter(data["indexes"].items()))
        if name not in ("folio-preview", "sec-purple-preview"):
            raise ValueError("Unknown image layout")
        directory = directory / build / name
    else:
        expected = None
    with regular_file(directory / "index.json") as raw:
        index = hashlib.file_digest(raw, "sha256").hexdigest()
    if expected is not None and expected != index:
        raise ValueError("Image index differs from the build report")
    return index, native(templates, index), directory / "blobs/sha256"


def send_image(service, index, image, source, *, progress=False):
    """Operator side. The service rechecks all layer sizes and hashes."""
    if progress:
        import cell_pull

    with subprocess.Popen(
        [*service, "images", "receive"], stdin=subprocess.PIPE
    ) as proc:
        try:
            with proc.stdin as dest:
                dest.write(index.encode("ascii"))
                layers = image["layers"]
                for number, (digest, size) in enumerate(layers, 1):
                    watch = contextlib.nullcontext()
                    if progress:
                        cell_pull.status(
                            f"  Layer {number}/{len(layers)}  {cell_pull.size(size)}  ·  downloading…"
                        )
                        watch = cell_pull.Transfer(size).watch()
                    with watch as meter, source(digest) as blob:
                        left = size
                        while left:
                            limit = min(left, 1024**2)
                            data = (
                                meter.read(blob, limit) if meter else blob.read(limit)
                            )
                            if not data:
                                raise ValueError("Incomplete image layer")
                            dest.write(data)
                            left -= len(data)
                        if blob.read(1):
                            raise ValueError("Unexpected image layer length")
                if progress:
                    cell_pull.status("Finishing layer verification and saving…")
                dest.write(b"DONE")
        except BrokenPipeError:
            raise SystemExit(
                "Image import declined by the installed Cell service."
            ) from None
        if proc.wait():
            raise SystemExit("Image import failed.")


def pull(service, templates, selector, repository):
    """Use only the operator's ORAS client and the installed native layer pins."""
    import cell_pull

    if not re.fullmatch(
        r"[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*)+", repository
    ):
        raise ValueError(
            "Use a registry and repository without a scheme, tag or digest"
        )
    # Resolve from the installed pin list, independent of the operator's cache.
    row = select(None, templates, selector)
    if not row:
        raise ValueError("Use cell image build for the VM base")
    index = row["digest"][7:]
    image = native(templates, index)
    executable = shutil.which("oras")
    if not executable or not os.path.isabs(executable):
        raise ValueError("Install ORAS on the operator host for registry pulls")

    @contextlib.contextmanager
    def fetch(digest):
        with subprocess.Popen(
            [
                executable,
                "blob",
                "fetch",
                "--output",
                "-",
                f"{repository}@sha256:{digest}",
            ],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
        ) as proc:
            try:
                yield proc.stdout
                if proc.wait(timeout=30):
                    raise ValueError("Registry layer download failed")
            finally:
                if proc.poll() is None:
                    proc.kill()

    start = time.monotonic()
    cell_pull.status(
        f"Pulling {row['family']}  ·  {cell_pull.size(row['bytes'])} total…"
    )
    send_image(service, index, image, fetch, progress=True)
    cell_pull.status(f"Image ready in {time.monotonic() - start:.1f}s.")

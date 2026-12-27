"""Workspace OCI dependency replay. Only the operator side can invoke ORAS."""

import contextlib
import hashlib
import io
import json
import os
import platform
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import time
from concurrent.futures import ThreadPoolExecutor

import cell_pull
from cell_cli import UserError

MIB = 1024**2
META = 4 * MIB
MAX_LAYER = 256 * MIB
MAX_IMAGE = 512 * MIB
QUOTA = 1024 * MIB
DIGEST = r"sha256:[0-9a-f]{64}"
OCI = "application/vnd.oci.image."
DOCKER = "application/vnd.docker."
INDEX = (OCI + "index.v1+json", DOCKER + "distribution.manifest.list.v2+json")
MANIFEST = (OCI + "manifest.v1+json", DOCKER + "distribution.manifest.v2+json")
CONFIG = (OCI + "config.v1+json", DOCKER + "container.image.v1+json")
LAYER = (
    OCI + "layer.v1.tar+gzip",
    OCI + "layer.v1.tar",
    DOCKER + "image.rootfs.diff.tar.gzip",
)


def native():
    arch = {"x86_64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(
        platform.machine()
    )
    if not arch:
        raise ValueError("Unsupported guest architecture")
    return arch


def catalog(templates):
    runtime = runpy.run_path(str(templates / "services.py"))
    specs = runtime["pins"]((templates / "services.json").read_bytes())
    local = templates / "services.local.json"
    if os.path.lexists(local):
        if local.is_symlink() or not local.is_file() or local.stat().st_size > 65536:
            raise ValueError("Expected a small regular local service catalog")
        extra = runtime["pins"](local.read_bytes())
        if specs.keys() & extra.keys():
            raise ValueError("Local services cannot replace installed services")
        specs.update(extra)
        images = [row["image"].split("@")[0] for row in specs.values()]
        if len(set(images)) != len(images):
            raise ValueError("Use distinct service image tags")
    return specs, runtime


def select(specs, selector):
    tag, _, digest = selector.partition("@")
    if "@" in selector and not re.fullmatch(DIGEST, digest):
        raise ValueError("Expected a complete OCI digest")
    matches = []
    for name, conf in specs.items():
        full, pin = conf["image"].split("@")
        if tag in (name, full, full.rsplit("/", 1)[1]):
            if digest and digest not in [pin, *conf.get("previous", [])]:
                raise ValueError("Service digest is not approved")
            matches.append((name, full.rsplit(":", 1)[0], digest or pin))
    if len(matches) != 1:
        raise ValueError("Choose a unique installed service name or approved image tag")
    return matches[0]


def _json(data):
    def unique(items):
        if len(dict(items)) != len(items):
            raise ValueError("Duplicate OCI field")
        return dict(items)

    obj = json.loads(data, object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError("Expected OCI object")
    return obj


def check_digest(data, digest):
    if "sha256:" + hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("OCI digest mismatch")
    return data


def resolve(repository, pin, arch, read, *, on_layers=None):
    """Rebuild the complete selected descriptor chain on import and every replay."""
    sizes = {}
    total = 0

    def get(desc, types):
        nonlocal total
        limit = MAX_LAYER if types == LAYER else META
        if (
            not isinstance(desc, dict)
            or desc.get("mediaType") not in types
            or "urls" in desc
            or "data" in desc
        ):
            raise ValueError("Unsupported OCI descriptor")
        digest, size = desc.get("digest"), desc.get("size")
        if (
            not isinstance(digest, str)
            or not re.fullmatch(DIGEST, digest)
            or type(size) is not int
            or not 0 < size <= limit
        ):
            raise ValueError("Invalid OCI digest or size")
        sizes[digest] = size
        total += size
        if total > MAX_IMAGE:
            raise ValueError("Service image exceeds 512 MiB")
        data = read("manifest" if types == MANIFEST else "blob", digest, size)
        if len(data) != size:
            raise ValueError("OCI size mismatch")
        check_digest(data, digest)
        if types == LAYER:
            return digest
        return _json(data)

    raw = read("manifest", pin, META)
    if not 0 < len(raw) <= META:
        raise ValueError("Invalid OCI index size")
    total = sizes[pin] = len(raw)
    index = _json(check_digest(raw, pin))
    if index.get("schemaVersion") != 2 or index.get("mediaType") not in INDEX:
        raise ValueError("Expected a pinned OCI image index")
    matches = []
    if not isinstance(index.get("manifests"), list):
        raise ValueError("Invalid OCI index")
    for entry in index["manifests"]:
        if not isinstance(entry, dict) or not isinstance(
            entry.get("platform", {}), dict
        ):
            raise ValueError("Invalid platform descriptor")
        target = entry.get("platform", {})
        if (
            target.get("os") == "linux"
            and target.get("architecture") == arch
            and target.get("variant", "") in ("", "v8" if arch == "arm64" else "v1")
        ):
            matches.append(entry)
    if len(matches) != 1:
        raise ValueError("Expected exactly one matching Linux guest platform")
    manifest = get(matches[0], MANIFEST)
    if (
        manifest.get("mediaType") != matches[0]["mediaType"]
        or manifest.get("schemaVersion") != 2
        or "artifactType" in manifest
    ):
        raise ValueError("Expected OCI image manifest")
    config = get(manifest.get("config"), CONFIG)
    if config.get("os") != "linux" or config.get("architecture") != arch:
        raise ValueError("Incompatible service image platform")
    settings = config.get("config") or {}
    if not isinstance(settings, dict) or not isinstance(
        settings.get("Volumes") or {}, dict
    ):
        raise ValueError("Invalid image volume settings")
    layers = manifest.get("layers")
    root = config.get("rootfs", {})
    if not isinstance(root, dict):
        raise ValueError("Invalid image root filesystem")
    ids = root.get("diff_ids")
    if (
        not isinstance(layers, list)
        or not 1 <= len(layers) <= 128
        or root.get("type") != "layers"
        or not isinstance(ids, list)
        or len(ids) != len(layers)
        or any(not isinstance(x, str) or not re.fullmatch(DIGEST, x) for x in ids)
    ):
        raise ValueError("Invalid service root filesystem")
    if on_layers:
        on_layers(len(layers))
    return dict(
        volumes=sorted(settings.get("Volumes") or {}),
        repository=repository,
        index=pin,
        arch=arch,
        manifest=matches[0]["digest"],
        config=manifest["config"]["digest"],
        layers=[get(d, LAYER) for d in layers],
        sizes=sizes,
    )


def _read(workspace, blobs, digest, limit):
    if digest not in blobs:
        raise ValueError("Missing OCI blob")
    refs = blobs[digest]
    if sum(ref[1] for ref in refs) > limit:
        raise ValueError("OCI size mismatch")
    return b"".join(workspace._get("oci", ref) for ref in refs)


def check_volumes(row, conf):
    if set(row["volumes"]) - {"/tmp", *conf.get("tmpfs", {})}:
        raise ValueError("Image declares storage outside approved temporary mounts")


def prepare(workspace, specs, selector, replace, fetch, *, progress=None):
    name, repo, pin = select(specs, selector)
    index = workspace._index()
    if "active" in index:
        raise ValueError("Recover the workspace before updating service images")
    workspace._prune(index)
    cache = index.setdefault("oci", dict(selected={}, previous={}, blobs={}))
    selected, previous, blobs = cache["selected"], cache["previous"], cache["blobs"]
    old = selected.get(name)
    retained = previous.get(name, {})
    if old and old["index"] != pin:
        if replace != old["index"]:
            raise ValueError(
                f"Changing {name} from {old['index']} to {pin}. Repeat with --replace {old['index']} to confirm."
            )
        previous[name] = old
    elif replace:
        raise ValueError("The selected digest has changed or already matches")
    rollback = pin != specs[name]["image"].split("@")[1]
    if rollback and pin not in [r.get("index") for r in (old or {}, retained)]:
        raise ValueError("Rollback requires a retained snapshot")

    layer_count = layer_number = reused = downloaded = 0

    def start_layers(count):
        nonlocal layer_count
        layer_count = count

    def read(kind, digest, limit):
        nonlocal layer_number, reused, downloaded
        if layer_count:
            layer_number += 1
            label = f"Layer {layer_number}/{layer_count}  {cell_pull.size(limit)}"
        elif digest == pin:
            label = "Image index"
        elif kind == "manifest":
            label = "Platform manifest"
        else:
            label = "Image configuration"
        if digest in blobs:
            try:
                data = check_digest(_read(workspace, blobs, digest, limit), digest)
            except (ValueError, OSError):
                if rollback:
                    raise
            else:
                if layer_count:
                    reused += 1
                return data
        if rollback:
            raise ValueError("Missing retained OCI blob")
        if progress:
            progress(f"  {label}  ·  downloading…")
        data = check_digest(fetch(kind, digest, limit), digest)
        if not 0 < len(data) <= limit:
            raise ValueError("Unexpected OCI download size")
        downloaded += len(data)
        blobs[digest] = [
            workspace._put("oci", data[i : i + META]) for i in range(0, len(data), META)
        ]
        return data

    try:
        selected[name] = resolve(repo, pin, native(), read, on_layers=start_layers)
        check_volumes(selected[name], specs[name])
        live = {
            d
            for group in (selected, previous)
            for record in group.values()
            for d in record["sizes"]
        }
        cache["blobs"] = {d: blobs[d] for d in live}
        if sum(ref[1] for refs in cache["blobs"].values() for ref in refs) > QUOTA:
            raise ValueError("Workspace service cache exceeds 1 GiB")
        if progress:
            unit = "layer" if layer_count == 1 else "layers"
            progress(
                f"Verified {layer_count} {unit}  ·  {reused} cached  ·  "
                f"{cell_pull.size(downloaded)} downloaded. Saving…"
            )
        workspace._publish(index)
    finally:
        workspace._prune(workspace._index())
    return selected[name]


def verify(workspace, cache, name, conf):
    row = cache["selected"][name]
    repo = conf["image"].split("@")[0].rsplit(":", 1)[0]
    if row["repository"] != repo or row["index"] not in [
        conf["image"].split("@")[1],
        *conf.get("previous", []),
    ]:
        raise ValueError("Service approval changed")
    if row["arch"] != native():
        raise ValueError("Wrong service architecture")

    def read(kind, digest, limit):
        return _read(workspace, cache["blobs"], digest, limit)

    if resolve(repo, row["index"], native(), read) != row:
        raise ValueError("Inconsistent OCI manifest")
    check_volumes(row, conf)
    return row


def listing(workspace, specs):
    cache = workspace._index().get("oci", {})
    for name in sorted(set(specs) | set(cache.get("selected", {}))):
        row = cache.get("selected", {}).get(name, {})
        state = "missing"
        if row:
            state = "revoked"
            if name in specs:
                try:
                    verify(workspace, cache, name, specs[name])
                    state = "ready"
                except (ValueError, KeyError, OSError, TypeError):
                    state = "unavailable"
        yield dict(
            name=name,
            status=state,
            digest=row.get("index"),
            platform="linux/" + row.get("arch", native()),
            bytes=sum(row.get("sizes", {}).values()),
            previous=cache.get("previous", {}).get(name, {}).get("index"),
        )


def plan(workspace, specs, names, project):
    cache = workspace._index().get("oci", {})
    records = {}
    for name in names:
        hint = f"Run cell image pull {name} --for {project}"
        if name not in cache.get("selected", {}):
            raise UserError(f"No prepared image for {name}. {hint}")
        try:
            records[name] = verify(workspace, cache, name, specs[name])
        except (ValueError, KeyError, OSError, TypeError) as exc:
            reason = "Missing or damaged service data"
            if str(exc) in ("Service approval changed", "Wrong service architecture"):
                reason = str(exc)
            raise UserError(f"{reason} for {name} on linux/{native()}. {hint}") from exc
    return workspace, cache["blobs"], {n: specs[n] for n in names}, records


def image_key(snapshot):
    """Bind the set of approved immutable artifacts, independent of launch order."""
    rows = snapshot[3]
    images = sorted(
        (r["arch"], r["index"], r["manifest"], r["config"], r["layers"])
        for r in rows.values()
    )
    return hashlib.sha256(
        json.dumps(images, separators=(",", ":")).encode()
    ).hexdigest()


def header(specs, records, batches=None):
    doc = dict(services=specs, ids={name: r["config"] for name, r in records.items()})
    if batches:
        doc["batches"] = batches
    return json.dumps(doc, separators=(",", ":")).encode() + b"\n"


def write_archive(
    stream, workspace, blobs, specs, records, *, images_only=False, batches=None
):
    """Construct a Docker load stream without extracting or trusting layer paths."""
    if images_only:
        # No launch options, workspace identity, ordering or environment in a seed.
        stream.write(
            json.dumps(sorted(r["config"] for r in records.values())).encode() + b"\n"
        )
    else:
        stream.write(header(specs, records, batches))
    with tarfile.open(fileobj=stream, mode="w|") as archive:

        def add(path, data):
            item = tarfile.TarInfo(path)
            item.size = len(data)
            archive.addfile(item, io.BytesIO(data))

        seen = set()
        images = []
        rows = records.values()
        if images_only:
            rows = sorted(rows, key=lambda row: row["config"])
        for row in rows:

            def blob(digest):
                path = "blobs/sha256/" + digest[7:]
                if digest not in seen:
                    data = _read(workspace, blobs, digest, row["sizes"][digest])
                    add(path, check_digest(data, digest))
                    seen.add(digest)
                return path

            images.append(
                dict(
                    Config=blob(row["config"]),
                    RepoTags=[],
                    Layers=[blob(d) for d in row["layers"]],
                )
            )
        add("manifest.json", json.dumps(images).encode())


@contextlib.contextmanager
def transfer(snapshot, *, images_only=False, batches=None):
    reader, writer = os.pipe()

    def send():
        with os.fdopen(writer, "wb") as stream:
            write_archive(stream, *snapshot, images_only=images_only, batches=batches)

    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(send)
        with os.fdopen(reader, "rb") as stream:
            yield stream
        job.result()


def request(kind, digest, limit):
    print(json.dumps([kind, digest, limit]), flush=True)
    source = sys.stdin.buffer
    length = int.from_bytes(source.read(8), "big")
    if not 0 < length <= limit:
        raise ValueError("Failed to fetch pinned OCI object")
    data = source.read(length)
    if len(data) != length:
        raise ValueError("Incomplete OCI download")
    return data


def download(repo, kind, digest, limit):
    executable = shutil.which("oras")
    if not executable or not os.path.isabs(executable):
        raise ValueError("Install ORAS on the operator host for registry pulls")
    cmd = [executable, kind, "fetch", "--output", "-", repo + "@" + digest]
    with subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        # The top-level index request carries a ceiling, not its exact size.
        total = None if kind == "manifest" and limit == META else limit
        meter = cell_pull.Transfer(total)

        def receive():
            data = io.BytesIO()
            while meter.received <= limit:
                chunk = meter.read(proc.stdout, min(MIB, limit + 1 - meter.received))
                if not chunk:
                    break
                data.write(chunk)
            if meter.received > limit or proc.wait():
                raise ValueError("ORAS could not fetch the pinned OCI object")
            return check_digest(data.getvalue(), digest)

        with meter.watch(), ThreadPoolExecutor(max_workers=1) as pool:
            try:
                return pool.submit(receive).result(timeout=180)
            except TimeoutError:
                raise ValueError(
                    "Registry download timed out after 180s. Check connectivity and retry."
                ) from None
            finally:
                if proc.poll() is None:
                    proc.kill()


def operator(service, templates, args, argv, workspace):
    specs, _ = catalog(templates)
    name, repo, pin = select(specs, args.image)
    start = time.monotonic()
    cell_pull.status(
        f"Preparing {name} for linux/{native()}. Checking the workspace cache…"
    )
    cmd = [*service, *(["--workspace-pipe"] if workspace else []), *argv]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            if workspace:
                proc.stdin.write(workspace)
                proc.stdin.flush()
            for _ in range(132):
                message = proc.stdout.readline(512)
                if not message:
                    break
                kind, digest, limit = json.loads(message)
                if (
                    kind not in ("manifest", "blob")
                    or not re.fullmatch(DIGEST, digest)
                    or type(limit) is not int
                    or not 0 < limit <= MAX_LAYER
                ):
                    raise ValueError("Invalid OCI request")
                data = download(repo, kind, digest, limit)
                proc.stdin.write(len(data).to_bytes(8, "big"))
                proc.stdin.write(data)
                proc.stdin.flush()
        finally:
            proc.stdin.close()
        if proc.wait():
            raise SystemExit(proc.returncode)
    cell_pull.status(f"Image ready in {time.monotonic() - start:.1f}s.")
    print(f"Prepared {name} for {args.name} on linux/{native()} at {pin}.")

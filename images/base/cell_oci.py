"""Deterministic Debian payload selection and OCI layout for Cell tool workers."""

import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import quote

OCI = "application/vnd.oci.image."
ARCHES = {"amd64": ("x86_64-linux-gnu", 62), "arm64": ("aarch64-linux-gnu", 183)}
TOOLS = set(
    """bash cat chmod cp cut date dirname echo env false head id ln ls mkdir
mktemp mv od paste printf pwd readlink realpath rm rmdir sha256sum sha512sum sort
stat tail test touch tr true uname uniq wc basename base64 comm du tee timeout
tar find xargs jq rg python3.12 setpriv tini mawk""".split()
)
REQUIRED = {
    "bash",
    "coreutils",
    "tar",
    "findutils",
    "jq",
    "ripgrep",
    "python3",
    "python3.12",
    "python3.12-minimal",
    "tini",
    "util-linux",
    "mawk",
    "libc6",
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def file_hash(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def valid(path, spec):
    return (
        not path.is_symlink()
        and path.is_file()
        and path.stat().st_size == spec["size"]
        and file_hash(path) == spec["sha256"]
    )


def fetch(spec, cache):
    target = cache / spec["sha256"]
    if valid(target, spec):
        return
    with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
        path = Path(tmp.name)
    try:
        subprocess.run(
            [
                "curl",
                "-q",
                "-fsSL",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--max-redirs",
                "5",
                "--connect-timeout",
                "20",
                "--retry",
                "2",
                "--max-time",
                "300",
                "--max-filesize",
                str(spec["size"]),
                "-o",
                str(path),
                spec["url"],
            ],
            check=True,
            stdin=subprocess.DEVNULL,
        )
        check(valid(path, spec), "Size or digest mismatch for " + spec["url"])
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)


def deb_payload(blob):
    """Read only data.tar from a Debian ar archive. Ignore all maintainer scripts."""
    check(blob.startswith(b"!<arch>\n"), "Invalid Debian archive")
    pos = 8
    while pos < len(blob):
        hdr = blob[pos : pos + 60]
        check(len(hdr) == 60 and hdr[58:] == b"`\n", "Invalid ar member")
        name = hdr[:16].rstrip(b" /")
        size = int(hdr[48:58])
        pos += 60
        check(0 <= size <= len(blob) - pos, "Truncated ar member")
        if name in (b"data.tar.xz", b"data.tar.gz", b"data.tar.zst", b"data.tar"):
            data = blob[pos : pos + size]
            if name == b"data.tar.zst" and sys.version_info < (3, 14):
                return subprocess.run(
                    ["zstd", "-dq", "-c"],
                    input=data,
                    stdout=subprocess.PIPE,
                    check=True,
                ).stdout
            return data
        pos += size + (size % 2)
    raise ValueError("Missing Debian package payload")


def clean(raw):
    path = PurePosixPath(raw)
    check(
        not path.is_absolute() and ".." not in path.parts and "\\" not in raw,
        "Unsafe archive member",
    )
    return str(path)


def elf(data, arch, label):
    check(
        data[:6] == b"\x7fELF\x02\x01"
        and int.from_bytes(data[18:20], "little") == ARCHES[arch][1],
        f"Expected linux/{arch} ELF for {label}",
    )


def package_entries(name, blob, arch, scanner):
    """Select only tool binaries, their libraries, Python modules and notices."""
    if scanner and name == "osv-scanner":
        elf(blob, arch, name)
        yield "usr/bin/" + name, 0o755, blob
        return
    payload = blob if scanner else deb_payload(blob)
    triplet = ARCHES[arch][0]
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:*") as tar:
        for item in tar:
            p = clean(item.name)
            if item.isdir():
                continue
            if scanner:
                if p == name:
                    p = "usr/bin/" + name
                elif p.lower() in (
                    "license",
                    "license.txt",
                    "license.md",
                    "notice",
                    "notice.txt",
                ):
                    p = "usr/share/doc/" + name + "/" + p
                else:
                    continue
            else:
                if p.startswith(("bin/", "lib/")):
                    p = "usr/" + p
                if p.startswith("usr/bin/") and p[8:] in TOOLS:
                    pass
                elif p.startswith("usr/lib/" + triplet + "/") and ".so" in item.name:
                    pass
                elif p.startswith("usr/lib/python3.12/") and not p.endswith(".pyc"):
                    pass
                elif p.startswith("usr/share/doc/") and p.endswith("/copyright"):
                    pass
                elif p.startswith("usr/share/common-licenses/"):
                    pass
                else:
                    continue
            if item.issym():
                # Debian's sitecustomize points into guest /etc. Never import
                # interpreter startup policy or indirect Python module aliases.
                if p.startswith("usr/lib/python3.12/"):
                    continue
                check(
                    not scanner
                    and "/" not in item.linkname
                    and item.linkname not in ("", ".", ".."),
                    f"Unexpected link {p} -> {item.linkname}",
                )
                yield p, 0o777, item.linkname
                continue
            check(item.isfile() or item.islnk(), f"Unexpected special file {p}")
            data = tar.extractfile(item).read()
            if p.startswith("usr/bin/") or data.startswith(b"\x7fELF"):
                elf(data, arch, p)
            yield (
                p,
                (0o755 if item.mode & 0o111 or p.startswith("usr/bin/") else 0o644),
                data,
            )


def entries(arch, packages, cache, scanners=None):
    scanner = scanners is not None
    tree = {}
    for name, spec in sorted(packages.items()):
        data = (cache / spec["sha256"]).read_bytes()
        check(sha(data) == spec["sha256"], f"Changed input {name}")
        for path, mode, content in package_entries(name, data, arch, scanner):
            check(
                path not in tree or tree[path] == (mode, content),
                f"Conflicting package files at {path}",
            )
            tree[path] = (mode, content)
    if not scanner:
        for path, target in {
            "bin": "usr/bin",
            "lib": "usr/lib",
            "usr/bin/python3": "python3.12",
            "usr/bin/sh": "bash",
            "usr/bin/awk": "mawk",
        }.items():
            tree[path] = (0o777, target)
        loader = "ld-linux-x86-64.so.2" if arch == "amd64" else "ld-linux-aarch64.so.1"
        dest = ARCHES[arch][0] + "/" + loader
        check("usr/lib/" + dest in tree, "Missing dynamic loader " + dest)
        if arch == "amd64":
            tree["lib64/" + loader] = (0o777, "../usr/lib/" + dest)
        else:
            tree["usr/lib/" + loader] = (0o777, dest)
        tree["etc/passwd"] = (
            0o644,
            b"root:x:0:0::/root:/bin/sh\nagent:x:1000:1000::/home/agent:/bin/bash\n",
        )
        tree["etc/group"] = (0o644, b"root:x:0:\nagent:x:1000:\n")
        tree["etc/os-release"] = (
            0o644,
            b'ID=ubuntu\nVERSION_ID="24.04"\nVERSION_CODENAME=noble\n',
        )
        for p in ("dev", "tmp", "input", "home/agent/work", "home/agent/out"):
            tree[p] = (0o755, None)
    for exe in scanners if scanner else TOOLS:
        value = tree.get("usr/bin/" + exe)
        check(
            value and value[0] == 0o755 and isinstance(value[1], bytes),
            f"Missing executable {exe} on {arch}",
        )
    return with_parents(tree)


def with_parents(tree):
    for p in list(tree):
        for parent in PurePosixPath(p).parents:
            if str(parent) != ".":
                check(
                    tree.setdefault(str(parent), (0o755, None))[1] is None,
                    f"Invalid parent for {p}",
                )
    return tree


def write_layer(tree, path):
    with tarfile.open(path, "w", format=tarfile.PAX_FORMAT) as out:
        for p, (mode, body) in sorted(tree.items()):
            info = tarfile.TarInfo(p)
            info.mode = mode
            if body is None:
                info.type = tarfile.DIRTYPE
            elif isinstance(body, str):
                info.type = tarfile.SYMTYPE
                info.linkname = body
            else:
                info.size = len(body)
            out.addfile(info, io.BytesIO(body) if isinstance(body, bytes) else None)


def descriptor(media, digest, size):
    return {"mediaType": OCI + media, "digest": "sha256:" + digest, "size": size}


def put(blobs, media, obj):
    data = encode(obj)
    digest = sha(data)
    (blobs / digest).write_bytes(data)
    return descriptor(media, digest, len(data))


def layer(blobs, tree):
    tmp = blobs / "layer.tmp"
    write_layer(tree, tmp)
    digest = file_hash(tmp)
    desc = descriptor("layer.v1.tar", digest, tmp.stat().st_size)
    tmp.replace(blobs / digest)
    return desc


def make_manifest(blobs, arch, layers, packages, image, environment):
    # External package inventory stays available even with dpkg metadata stripped.
    inventory = {
        "schema": 1,
        "arch": arch,
        "profile": image,
        "packages": packages,
        "layers": [x["digest"] for x in layers],
    }
    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "version": 1,
        "metadata": {
            "component": {
                "type": "operating-system",
                "name": "ubuntu",
                "version": "24.04",
            }
        },
        "components": [
            {
                "type": "library" if k.startswith("lib") else "application",
                "name": k,
                "version": v["version"],
                **(
                    {
                        "purl": f"pkg:deb/ubuntu/{quote(k, safe='')}@{quote(v['version'], safe='')}?arch={arch}&distro=ubuntu-24.04"
                    }
                    if v["url"].endswith(".deb")
                    else {}
                ),
                "hashes": [{"alg": "SHA-256", "content": v["sha256"]}],
                "externalReferences": [{"type": "distribution", "url": v["url"]}],
            }
            for k, v in sorted(packages.items())
        ],
    }
    config = {
        "architecture": arch,
        "os": "linux",
        "rootfs": {"type": "layers", "diff_ids": inventory["layers"]},
        "config": {
            "User": "1000:1000",
            "WorkingDir": "/home/agent/work",
            "Cmd": ["/bin/bash", "--noprofile", "--norc"],
            "Env": [
                "PATH=/usr/bin:/bin",
                "HOME=/home/agent",
                "LANG=C.UTF-8",
                "PYTHONDONTWRITEBYTECODE=1",
                *environment,
            ],
            "Labels": {
                "org.opencontainers.image.title": image,
                "dev.cell.status": "unsigned-preview",
                "dev.cell.inventory.sha256": sha(encode(inventory)),
                "dev.cell.sbom.sha256": sha(encode(sbom)),
            },
        },
    }
    for suffix, obj in [("inventory", inventory), ("cdx", sbom)]:
        (blobs.parents[1] / f"{arch}.{suffix}.json").write_bytes(encode(obj))
    manifest = {
        "schemaVersion": 2,
        "mediaType": OCI + "manifest.v1+json",
        "config": put(blobs, "config.v1+json", config),
        "layers": layers,
    }
    return {
        **put(blobs, "manifest.v1+json", manifest),
        "platform": {"os": "linux", "architecture": arch},
    }


def checked_blob(folder, desc, media):
    key = desc["digest"]
    check(
        desc["mediaType"] == OCI + media and re.fullmatch("sha256:[0-9a-f]{64}", key),
        "Invalid OCI descriptor",
    )
    path = folder / "blobs/sha256" / key[7:]
    check(valid(path, {"sha256": key[7:], "size": desc["size"]}), "Corrupt blob " + key)
    return path


def verify(root, image, count):
    result = {}
    folder = root / image
    index = json.loads((folder / "index.json").read_bytes())
    check(
        [m["platform"] for m in index["manifests"]]
        == [{"os": "linux", "architecture": a} for a in ARCHES],
        "Invalid platform set",
    )
    for ref in index["manifests"]:
        arch = ref["platform"]["architecture"]
        manifest = json.loads(
            checked_blob(folder, ref, "manifest.v1+json").read_bytes()
        )
        config = json.loads(
            checked_blob(folder, manifest["config"], "config.v1+json").read_bytes()
        )
        check(
            config["architecture"] == arch
            and config["os"] == "linux"
            and config["config"]["User"] == "1000:1000",
            "Invalid image configuration",
        )
        for suffix, key in [("inventory", "inventory"), ("cdx", "sbom")]:
            check(
                file_hash(folder / f"{arch}.{suffix}.json")
                == config["config"]["Labels"][f"dev.cell.{key}.sha256"],
                "Invalid inventory",
            )
        layers = manifest["layers"]
        check(
            len(layers) == count
            and [item["digest"] for item in layers] == config["rootfs"]["diff_ids"],
            "Invalid layer chain",
        )
        inventory = json.loads((folder / f"{arch}.inventory.json").read_bytes())
        check(
            inventory["profile"] == image
            and inventory["arch"] == arch
            and inventory["layers"] == config["rootfs"]["diff_ids"],
            "Inventory does not describe the combined image",
        )
        for desc in layers:
            path = checked_blob(folder, desc, "layer.v1.tar")
            with tarfile.open(path, "r:") as tar:
                for member in tar:
                    check(
                        member.name == clean(member.name)
                        and (member.isfile() or member.issym() or member.isdir())
                        and member.uid == member.gid == 0
                        and not member.mode & 0o7000,
                        "Unsafe layer member",
                    )
                    if member.issym():
                        check(
                            (
                                member.name == "lib64/ld-linux-x86-64.so.2"
                                and member.linkname
                                == "../usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2"
                            )
                            or clean(member.linkname) == member.linkname,
                            "Unsafe layer link",
                        )
        result[arch] = layers
    print(
        f"PASS {image} OCI checks, sha256:{file_hash(folder / 'index.json')}",
        flush=True,
    )
    return result

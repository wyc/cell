"""Assemble a Linux OCI layout on macOS or Linux without executing package code."""

import argparse
import concurrent.futures
import io
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "base"))
import cell_oci as oci  # noqa: E402
from cell_oci import (  # noqa: E402, F401
    ARCHES,
    OCI,
    TOOLS,
    REQUIRED,
    check,
    checked_blob,
    clean,
    deb_payload,
    elf,
    encode,
    file_hash,
    layer,
    package_entries,
    sha,
    valid,
    with_parents,
)

ENV = [
    "SYFT_CHECK_FOR_APP_UPDATE=false",
    "TRIVY_SKIP_VERSION_CHECK=true",
    "CARGO_NET_OFFLINE=true",
    "CARGO_HOME=/home/agent/work/.cargo-home",
    "GH_NO_UPDATE_NOTIFIER=1",
    "GH_NO_EXTENSION_UPDATE_NOTIFIER=1",
]
LOCK = HERE / "inputs.lock.json"
TOOLS_LOCK = HERE / "tools.lock.json"
OUT = HERE.parents[1] / ".purple-build"
CACHE = OUT / "cache"
IMAGE = "sec-purple-preview"
LAYERS = ("core", "scanners", "tools", "rust", "nightly")
UTILS = {"make", "ninja-build", "openssl", "sqlite3", "python3-cbor2", "gh", "cosign"}
NOTICES = {"binutils-common", "gcc-13-base", "gcc-14-base"}
DEV_LIBS = {
    "libc6-dev": "libc6",
    "libcrypt-dev": "libcrypt1",
    "libsqlite3-dev": "libsqlite3-0",
    "libssl-dev": "libssl3t64",
    "zlib1g-dev": "zlib1g",
}
BINUTILS = "ar as ld nm objcopy objdump ranlib readelf size strings strip".split()


def native_packages(arch):
    suffix = ARCHES[arch][0].replace("_", "-")
    drivers = {
        f"{tool}-{suffix}" for tool in ("gcc-13", "g++-13", "cpp-13", "binutils")
    }
    libraries = set(
        """
        libasan8 libatomic1 libbinutils libcc1-0 libctf-nobfd0 libctf0 libgcc-13-dev
        libgomp1 libgprofng0 libhwasan0 libisl23 libitm1 libjansson4 liblsan0 libmpc3
        libmpfr6 libpkgconf3 libsframe1 libstdc++-13-dev libtsan2 libubsan1
        linux-libc-dev pkgconf-bin
    """.split()
    )
    if arch == "amd64":
        libraries.add("libquadmath0")
    return drivers | libraries | NOTICES | DEV_LIBS.keys()


STABLE = {
    "rustc",
    "cargo",
    "rust-std",
    "rust-std-wasm32",
    "rustfmt-preview",
    "clippy-preview",
    "rust-analyzer-preview",
    "llvm-tools-preview",
}
NIGHTLY_PARTS = {
    p + "-nightly" for p in ("rustc", "cargo", "rust-std", "rust-src", "miri-preview")
}
SCANNERS = {"gitleaks", "osv-scanner", "trivy", "syft"}


def inputs():
    doc = json.loads(LOCK.read_bytes())
    check(
        doc["schema"] == 1
        and doc["ubuntu"] == "noble"
        and doc["architectures"].keys() == ARCHES.keys(),
        "Unexpected platform lock",
    )
    for arch, parts in doc["architectures"].items():
        check(
            REQUIRED <= parts["core"].keys() and parts["scanners"].keys() == SCANNERS,
            "Incomplete input lock",
        )
        for group, packages in parts.items():
            for name, row in packages.items():
                url = urlsplit(row["url"])
                host = "archive.ubuntu.com" if arch == "amd64" else "ports.ubuntu.com"
                check(
                    url.scheme == "https"
                    and not url.query
                    and not url.fragment
                    and url.netloc == (host if group == "core" else "github.com")
                    and re.fullmatch("[a-f0-9]{64}", row["sha256"])
                    and 0 < row["size"] < 200_000_000,
                    f"Invalid source for {name}",
                )
    extra = json.loads(TOOLS_LOCK.read_bytes())
    check(
        extra["schema"] == 1 and extra["architectures"].keys() == ARCHES.keys(),
        "Invalid tools lock",
    )
    for arch, groups in extra["architectures"].items():
        host = "archive.ubuntu.com" if arch == "amd64" else "ports.ubuntu.com"
        check(
            groups.keys() == {"tools", "rust", "nightly"}
            and groups["tools"].keys() == UTILS | native_packages(arch)
            and groups["rust"].keys() == STABLE
            and groups["nightly"].keys() == NIGHTLY_PARTS,
            "Incomplete tools lock",
        )
        core = doc["architectures"][arch]["core"]
        for dev, runtime in DEV_LIBS.items():
            check(
                groups["tools"][dev]["version"] == core[runtime]["version"],
                f"Mismatched {dev} and {runtime} for {arch}",
            )
        for name in native_packages(arch):
            spec = groups["tools"][name]
            path = urlsplit(spec["url"]).path
            pool = "/ubuntu" if arch == "amd64" else "/ubuntu-ports"
            check(
                path.startswith(pool + "/pool/main/")
                and PurePosixPath(path).name.startswith(name + "_")
                and path.endswith((f"_{arch}.deb", "_all.deb"))
                and re.fullmatch("[0-9a-f]{64}", spec["release"]),
                f"Invalid native package {name} for {arch}",
            )
        groups["manifests"] = {
            name: extra[name] for name in ("rust_manifest", "nightly_manifest")
        }
        for group, rows in groups.items():
            for name, spec in rows.items():
                origin = (
                    "static.rust-lang.org"
                    if group != "tools"
                    else ("github.com" if name in ("gh", "cosign") else host)
                )
                url = urlsplit(spec["url"])
                check(
                    url.scheme == "https"
                    and url.netloc == origin
                    and not url.query
                    and not url.fragment
                    and 0 < spec["size"] < 200_000_000
                    and re.fullmatch("[0-9a-f]{64}", spec["sha256"]),
                    f"Invalid source for {name}",
                )
        doc["architectures"][arch].update(groups)
    return doc["architectures"]


def rust_target(arch, name):
    if name == "rust-src":
        return "*"
    if name == "rust-std-wasm32":
        return "wasm32-unknown-unknown"
    return ARCHES[arch][0].split("-")[0] + "-unknown-linux-gnu"


def check_channel(arch, group, parts, manifest):
    check(
        manifest["pkg"]["rustc"]["version"]
        == parts["manifests"][group + "_manifest"]["version"],
        "Wrong Rust release",
    )
    for name, spec in parts[group].items():
        component = name.removesuffix("-nightly")
        pkg = manifest["pkg"][component.removesuffix("-wasm32")]
        target = pkg["target"][rust_target(arch, component)]
        check(
            target["available"]
            and spec["sha256"] == target["xz_hash"]
            and spec["url"] == target["xz_url"]
            and spec["version"] == pkg["version"],
            f"Rust manifest mismatch for {name} on {arch}",
        )


def fetch(spec):
    oci.fetch(spec, CACHE)


def prepare(lock, offline):
    packages = {
        r["sha256"]: r
        for a in lock.values()
        for group in a.values()
        for r in group.values()
    }
    if not offline:
        print(
            "Caching verified package bytes. No package installers will run.",
            flush=True,
        )
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            jobs = [pool.submit(fetch, r) for r in packages.values()]
            for n, job in enumerate(concurrent.futures.as_completed(jobs), 1):
                job.result()
                if n % 10 == 0 or n == len(jobs):
                    print(f"Verified {n}/{len(jobs)} inputs", flush=True)
    for arch, parts in lock.items():
        for group in parts.values():
            for name, spec in group.items():
                check(
                    valid(CACHE / spec["sha256"], spec),
                    f"Missing or corrupt {name} {spec['version']} for linux/{arch}. Run without --offline to replenish.",
                )
        for key, spec in parts.get("manifests", {}).items():
            raw = (CACHE / spec["sha256"]).read_bytes()
            check(sha(raw) == spec["sha256"], "Changed Rust manifest")
            check_channel(
                arch, key.removesuffix("_manifest"), parts, tomllib.loads(raw.decode())
            )


def utility_files(name, data, arch):
    if name == "cosign":
        elf(data, arch, name)
        yield "usr/bin/cosign", 0o755, data
        return
    payload = data if name == "gh" else deb_payload(data)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:*") as tar:
        for item in tar:
            path = clean(item.name)
            if item.isdir():
                continue
            if name == "gh":
                leaf = path.partition("/")[2]
                if leaf not in ("bin/gh", "LICENSE"):
                    continue
                path = "usr/bin/gh" if leaf == "bin/gh" else "usr/share/doc/gh/LICENSE"
            elif (
                name == "openssl"
                and path == "usr/share/doc/openssl/copyright"
                and item.issym()
                and item.linkname == "../libssl3t64/copyright"
            ):
                # The referenced libssl3t64 notice is already in the core layer.
                continue
            elif path == f"usr/share/doc/{name}/copyright":
                pass
            elif name == "python3-cbor2":
                if not re.fullmatch(
                    r"usr/lib/python3/dist-packages/(cbor2/[\w]+\.py|_cbor2\.[\w.-]+\.so)",
                    path,
                ):
                    continue
            elif path != "usr/bin/" + ("ninja" if name == "ninja-build" else name):
                continue
            check(item.isfile(), f"Unexpected utility member {path}")
            body = tar.extractfile(item).read()
            executable = path.startswith("usr/bin/")
            if executable or path.endswith(".so"):
                elf(body, arch, path)
            yield path, 0o755 if executable else 0o644, body


RUST_BINS = {
    "cargo": {"cargo"},
    "rustc": {"rustc", "rustdoc"},
    "clippy-preview": {"clippy-driver", "cargo-clippy"},
    "rust-analyzer-preview": {"rust-analyzer"},
    "rustfmt-preview": {"rustfmt", "cargo-fmt"},
    "miri-preview": {"miri", "cargo-miri"},
}


def rust_files(name, spec, data, arch):
    nightly = name.endswith("-nightly")
    component = name.removesuffix("-nightly")
    target = rust_target(arch, component)
    directory = (
        "rust-std-" + target
        if component in ("rust-std", "rust-std-wasm32")
        else component
    )
    root = spec["url"].rsplit("/", 1)[1].removesuffix(".tar.xz") + "/"
    prefix = "opt/rust/" + ("nightly" if nightly else "stable") + "/"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|xz") as tar:
        for item in tar:
            path = clean(item.name)
            if item.isdir():
                continue
            check(
                path.startswith(root) and item.isfile(),
                f"Unexpected Rust archive member {path}",
            )
            path = path[len(root) :]
            if "/" not in path and path.startswith(("COPYRIGHT", "LICENSE")):
                path = "share/doc/" + name + "/" + path
            elif path.startswith(directory + "/"):
                path = path[len(directory) + 1 :]
                if path.startswith("bin/"):
                    if path[4:] not in RUST_BINS.get(component, ()):
                        continue
                elif not path.startswith(("lib/", "share/doc/")):
                    continue
            else:
                continue
            body = tar.extractfile(item).read()
            executable = path.startswith("bin/") or (
                path.startswith("lib/rustlib/" + target + "/bin/")
            )
            if executable or body.startswith(b"\x7fELF"):
                elf(body, arch, path)
            yield prefix + path, 0o755 if executable else 0o644, body


# No rustup, downloads or writes into the toolchain. The controller's /proc
# remains hidden, so give rustc its sysroot explicitly.
RUST_LAUNCHER = b"""#!/bin/bash
set -eu
tool=${0##*/}
channel=stable
case "${1-}" in
  +nightly|+stable) channel=${1#+}; shift ;;
esac
case "$tool" in miri|cargo-miri) channel=nightly ;; esac
root=/opt/rust/$channel
if [[ ! -x $root/bin/$tool ]]; then
  echo "$tool is unavailable for $channel" >&2
  exit 1
fi
export LD_LIBRARY_PATH="$root/lib"
export PATH="$root/bin:/usr/bin:/bin"
export CARGO_NET_OFFLINE=true
export CARGO_HOME="${CARGO_HOME:-/home/agent/work/.cargo-home}"
export RUSTC="$root/bin/rustc" RUSTDOC="$root/bin/rustdoc"
export RUSTFLAGS="${RUSTFLAGS:---sysroot=$root}"
case "$tool" in
  rustc|rustdoc|clippy-driver) exec "$root/bin/$tool" --sysroot="$root" "$@" ;;
  *) exec "$root/bin/$tool" "$@" ;;
esac
"""


def native_link(path, target, lib, gcc):
    """Represent Debian library links without parent or absolute OCI targets."""
    error = f"Unexpected native link {path}"
    if "/" not in target:
        check(target not in ("", ".", "..") and clean(target) == target, error)
        return 0o777, target

    dest = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
    if dest.startswith("/lib/"):
        dest = "usr" + dest
    elif dest.startswith("/usr/"):
        dest = dest[1:]
    directory, soname = posixpath.split(dest)
    check(
        directory == lib.rstrip("/")
        and re.fullmatch(r"lib[\w+.-]+\.so\.[0-9.]+", soname),
        error,
    )
    if posixpath.dirname(path) == directory:
        return 0o777, soname
    # GCC's development links point up into the runtime directory. A GNU
    # linker script preserves the lookup without exposing a traversing link.
    check(path.startswith(gcc) and path.endswith(".so"), error)
    return 0o644, f"INPUT ( /{dest} )\n".encode()


def native_files(name, data, arch):
    """Read only the native build sysroot. Never run dpkg or resolve a host path."""
    triplet = ARCHES[arch][0]
    lib = f"usr/lib/{triplet}/"
    gcc = f"usr/lib/gcc/{triplet}/13/"
    helpers = f"usr/libexec/gcc/{triplet}/13/"
    drivers = {"gcc-13", "g++-13", "cpp-13", "ld.bfd", *BINUTILS}
    commands = {f"usr/bin/{triplet}-{tool}" for tool in drivers}
    commands.add("usr/bin/pkgconf")
    with tarfile.open(fileobj=io.BytesIO(deb_payload(data)), mode="r:*") as tar:
        for item in tar:
            p = clean(item.name)
            if item.isdir():
                continue
            if p.startswith("lib/"):
                p = "usr/" + p
            if p.startswith("usr/share/doc/") and p.endswith("/copyright"):
                # Some -dev packages reference the runtime's existing notice.
                if item.issym():
                    continue
            elif name in NOTICES:
                continue
            elif (
                p not in commands
                and not p.startswith(
                    (
                        "usr/include/",
                        gcc,
                        helpers,
                        lib + "pkgconfig/",
                        lib + "ldscripts/",
                    )
                )
                and not (
                    posixpath.dirname(p) == lib.rstrip("/")
                    and (".so" in p or p.endswith((".o", ".a")))
                )
            ):
                continue
            if item.issym() and p == gcc + "liblto_plugin.so":
                # GCC loads this plugin with dlopen. Materialize the exact
                # helper from this archive instead of emitting a parent link.
                plugin = helpers + "liblto_plugin.so"
                check(
                    item.linkname == posixpath.relpath(plugin, gcc),
                    f"Unexpected native link {p}",
                )
                matches = [m for m in tar.getmembers() if clean(m.name) == plugin]
                check(len(matches) == 1 and matches[0].isfile(), f"Invalid {plugin}")
                body = tar.extractfile(matches[0]).read()
                elf(body, arch, plugin)
                yield p, 0o644, body
                continue
            if item.issym():
                yield p, *native_link(p, item.linkname, lib, gcc)
                continue
            check(item.isfile() or item.islnk(), f"Unexpected native member {p}")
            body = tar.extractfile(item).read()
            executable = p in commands or (
                p.startswith((helpers, gcc)) and item.mode & 0o111
            )
            if executable or body.startswith(b"\x7fELF"):
                elf(body, arch, p)
            yield p, 0o755 if executable else 0o644, body


def native_aliases(tree, arch):
    # Ubuntu normally creates these through metapackages and update-alternatives.
    triplet = ARCHES[arch][0]
    aliases = {"pkg-config": "pkgconf"}
    for tool, alias in (("gcc", "cc"), ("g++", "c++"), ("cpp", "cpp")):
        for cmd in (alias, tool, tool + "-13", triplet + "-" + tool):
            aliases[cmd] = f"{triplet}-{tool}-13"
    for tool in BINUTILS:
        aliases[tool] = f"{triplet}-{tool}"
    if tree.get(f"usr/bin/{triplet}-ld.bfd", (None,))[0] == 0o755:
        aliases["ld"] = f"{triplet}-ld.bfd"
    for cmd, target in aliases.items():
        path = "usr/bin/" + target
        check(
            path in tree
            and tree[path][0] == 0o755
            and isinstance(tree[path][1], bytes),
            f"Missing native executable {target}",
        )
        tree["usr/bin/" + cmd] = (0o777, target)


def check_sysroot(tree, arch):
    # The guest smoke test runs on the native architecture only. Check both
    # targets for the internal programs and inputs a Linux link requires.
    triplet = ARCHES[arch][0]
    gcc = f"gcc/{triplet}/13"
    for tool in ("cc1", "cc1plus", "collect2"):
        check(
            any(
                tree.get(f"usr/{root}/{gcc}/{tool}", (None,))[0] == 0o755
                for root in ("lib", "libexec")
            ),
            f"Missing compiler helper {tool} for {arch}",
        )
    for directory, names in (
        ("usr/include", ("stdio.h", "openssl/crypto.h", "sqlite3.h", "zlib.h")),
        (f"usr/lib/{gcc}", ("crtbeginS.o", "crtendS.o", "libgcc.a", "libstdc++.so")),
        (
            f"usr/lib/{triplet}",
            ("Scrt1.o", "crti.o", "crtn.o", "libc.so", "libc_nonshared.a"),
        ),
        (f"usr/lib/{triplet}/pkgconfig", ("openssl.pc", "sqlite3.pc", "zlib.pc")),
    ):
        for name in names:
            check(f"{directory}/{name}" in tree, f"Missing {name} for {arch}")


def tool_tree(arch, group, packages):
    tree = {}
    native = native_packages(arch) if group == "tools" else set()
    for name, spec in sorted(packages.items()):
        data = (CACHE / spec["sha256"]).read_bytes()
        check(sha(data) == spec["sha256"], f"Changed input {name}")
        if name in native:
            files = native_files(name, data, arch)
        elif group == "tools":
            files = utility_files(name, data, arch)
        else:
            files = rust_files(name, spec, data, arch)
        count = 0
        for path, mode, body in files:
            check(
                path not in tree or tree[path] == (mode, body),
                f"Conflicting file {path}",
            )
            check(
                not any(part.startswith(".wh.") for part in PurePosixPath(path).parts),
                "Invalid whiteout",
            )
            tree[path] = (mode, body)
            if name in NOTICES or "/share/doc/" not in path:
                count += 1
        check(count, f"No payload for {name}")
    if group == "tools":
        native_aliases(tree, arch)
        check_sysroot(tree, arch)
        for exe in ("make", "ninja", "sqlite3", "openssl", "gh", "cosign"):
            check("usr/bin/" + exe in tree, f"Missing utility {exe}")
        check(
            "usr/lib/python3/dist-packages/cbor2/__init__.py" in tree,
            "Missing CBOR module",
        )
    else:
        nightly = group == "nightly"
        prefix = "opt/rust/" + ("nightly" if nightly else "stable") + "/"
        for name in packages:
            for exe in RUST_BINS.get(name.removesuffix("-nightly"), ()):
                check(prefix + "bin/" + exe in tree, f"Missing Rust tool {exe}")
                if not nightly or exe in ("cargo-miri", "miri"):
                    tree["usr/bin/" + exe] = (0o755, RUST_LAUNCHER)
        for name in ("rust-std", "rust-std-wasm32"):
            if name == "rust-std-wasm32" and nightly:
                continue
            base = prefix + "lib/rustlib/" + rust_target(arch, name) + "/lib/libstd-"
            check(
                any(p.startswith(base) and p.endswith(".rlib") for p in tree),
                f"Missing {name}",
            )
        if not nightly:
            # Expose Rust's LLVM utilities without asking users for a target triple.
            bindir = prefix + "lib/rustlib/" + rust_target(arch, "rustc") + "/bin/"
            for path in list(tree):
                if path.startswith(bindir):
                    exe = path[len(bindir) :]
                    if re.fullmatch(r"llvm-[a-z0-9-]+|llc|opt", exe):
                        launcher = f'#!/bin/sh\nexport LD_LIBRARY_PATH=/{prefix}lib\nexec /{path} "$@"\n'
                        tree["usr/bin/" + exe] = (0o755, launcher.encode())
    return with_parents(tree)


def assemble(root, lock):
    folder = root / IMAGE
    blobs = folder / "blobs/sha256"
    blobs.mkdir(parents=True)
    (folder / "oci-layout").write_bytes(encode({"imageLayoutVersion": "1.0.0"}))
    index = {"schemaVersion": 2, "mediaType": OCI + "index.v1+json", "manifests": []}
    for arch in ARCHES:
        parts = lock[arch]
        print(f"Assembling linux/{arch} offline…", flush=True)
        layers, packages = [], {}
        for group in LAYERS:
            print(f"  Installing {group} layer", flush=True)
            if group in ("core", "scanners"):
                tree = oci.entries(
                    arch, parts[group], CACHE, SCANNERS if group == "scanners" else None
                )
            else:
                tree = tool_tree(arch, group, parts[group])
            layers.append(layer(blobs, tree))
            del tree
            packages.update(parts[group])
        index["manifests"].append(
            oci.make_manifest(blobs, arch, layers, packages, IMAGE, ENV)
        )
    (folder / "index.json").write_bytes(encode(index))


def verify(root):
    return oci.verify(root, IMAGE, len(LAYERS))


def smoke(root, result):
    import platform

    arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}[platform.machine()]
    paths = [checked_blob(root / IMAGE, d, "layer.v1.tar") for d in result[arch]]
    subprocess.run(
        ["bash", str(HERE.parent / "base/test-lima"), "purple", arch, *map(str, paths)],
        check=True,
    )


def review_latest(scan, test=False):
    report = json.loads((OUT / "latest.json").read_bytes())
    check(re.fullmatch(r"build-[a-z0-9_]+", report["directory"]), "Invalid build path")
    root = OUT / report["directory"]
    check(
        report["indexes"].keys() == {IMAGE},
        "Older preview layout. Rebuild with make build-tools.",
    )
    check(
        report["lock_sha256"] == file_hash(LOCK)
        and report["tools_lock_sha256"] == file_hash(TOOLS_LOCK),
        "Input locks changed since build",
    )
    check(
        file_hash(root / IMAGE / "index.json") == report["indexes"][IMAGE],
        "Changed index",
    )
    result = verify(root)
    if test:
        smoke(root, result)
        print("PASS native Lima test of the combined image")
    if not scan:
        return
    # Verify actual OS coverage. A zero exit with an empty report is inconclusive.
    for arch in ARCHES:
        sbom = root / IMAGE / f"{arch}.cdx.json"
        dst = root / f"trivy-{arch}.json"
        subprocess.run(
            [
                "trivy",
                "sbom",
                "--offline-scan",
                "--skip-db-update",
                "--skip-version-check",
                "--disable-telemetry",
                "--list-all-pkgs",
                "--format",
                "json",
                "--output",
                str(dst),
                str(sbom),
            ],
            check=True,
        )
        results = json.loads(dst.read_bytes()).get("Results") or []
        seen = {
            (p["Name"], p["Version"])
            for group in results
            if group.get("Type") == "ubuntu"
            for p in group.get("Packages") or []
        }
        expected = {
            (p["name"], p["version"])
            for p in json.loads(sbom.read_bytes())["components"]
            if p.get("purl", "").startswith("pkg:deb/ubuntu/")
        }
        check(
            expected and expected <= seen,
            f"Incomplete Ubuntu scan for {arch}. See {dst}",
        )
        check(
            not any(g.get("Vulnerabilities") for g in results),
            f"Ubuntu findings for {arch}. See {dst}",
        )
    print(
        "Ubuntu package scan passed. Scanner binaries and database freshness require separate review."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="recheck the most recent successful output only",
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="verify, then scan Ubuntu inputs with the local Trivy database",
    )
    parser.add_argument(
        "--no-vm", action="store_true", help="skip native Lima smoke test"
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="only use the local cache and skip VM startup",
    )
    parser.add_argument(
        "--plan",
        action="store_true",
        help="print all selected inputs without downloading",
    )
    parser.add_argument(
        "--fetch-only",
        action="store_true",
        help="verify and populate the package cache, then exit",
    )
    # Earlier build commands used this flag. All tools are now included.
    parser.add_argument("--tools", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--smoke",
        action="store_true",
        help="verify and run the last build in disposable native Lima",
    )
    args = parser.parse_args()
    if args.verify or args.scan or args.smoke:
        if args.plan or args.fetch_only or args.no_vm or args.offline:
            parser.error("Use --verify, --smoke or --scan without build flags")
        check(not args.smoke or os.geteuid() != 0, "Run the VM test without sudo")
        return review_latest(args.scan, args.smoke)
    lock = inputs()
    if args.plan:
        for arch, parts in lock.items():
            for group in parts.values():
                for k, v in group.items():
                    print(arch, k, v["version"], v["url"], v["sha256"])
        return
    check(os.geteuid() != 0, "Run as your regular user, without sudo")
    os.umask(0o077)
    for d in (OUT, CACHE):
        d.mkdir(exist_ok=True, mode=0o700)
        check(
            d.is_dir()
            and not d.is_symlink()
            and d.stat().st_uid == os.getuid()
            and not d.stat().st_mode & 0o077,
            f"Unsafe output directory: {d}",
        )
    test = not (args.offline or args.no_vm or args.fetch_only)
    if test:
        check(shutil.which("limactl"), "Install Lima first or choose --no-vm")
    prepare(lock, args.offline)
    if args.fetch_only:
        print("PASS input cache ready")
        return
    # Unique build directories preserve older verified results on any failure.
    root = Path(tempfile.mkdtemp(prefix="build-", dir=OUT))
    print(f"Image directory: {root}", flush=True)
    assemble(root, lock)
    result = verify(root)
    if test:
        smoke(root, result)
    report = {
        "directory": root.name,
        "unsigned": True,
        "lock_sha256": file_hash(LOCK),
        "indexes": {IMAGE: file_hash(root / IMAGE / "index.json")},
        "tools_lock_sha256": file_hash(TOOLS_LOCK),
        "native_test": os.uname().machine if test else None,
    }
    (root / "report.json").write_bytes(encode(report))
    with tempfile.NamedTemporaryFile(dir=OUT, delete=False) as f:
        f.write(encode(report))
    os.replace(f.name, OUT / "latest.json")
    print(
        "PASS unsigned Workbench build. "
        + ("Native Lima test passed." if test else "VM test skipped."),
        flush=True,
    )
    print("No Cell base or workspace changed.")


if __name__ == "__main__":
    try:
        main()
    except (
        ValueError,
        OSError,
        KeyError,
        subprocess.CalledProcessError,
        tarfile.TarError,
    ) as exc:
        sys.exit(f"Workbench build failed: {exc}")

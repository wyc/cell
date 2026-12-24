"""Build an unsigned, dual-architecture Folio worker without running package installers."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import io
import json
import os
from pathlib import Path
import posixpath
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / "base"))
import cell_oci as oci  # noqa: E402
from cell_oci import check, checked_blob, encode, file_hash, sha  # noqa: E402, F401

IMAGE = "folio-preview"
LOCK = HERE / "inputs.lock.json"
OUT = ROOT / ".folio-build"
CACHE = OUT / "cache"
ENV = [
    "FONTCONFIG_FILE=/usr/share/folio/fonts.conf",
    "TEXMFCNF=/usr/share/folio",
    "TESSDATA_PREFIX=/usr/share/folio/tessdata",
    "OMP_THREAD_LIMIT=1",
    "MPLBACKEND=Agg",
    "MPLCONFIGDIR=/tmp/matplotlib",
    "MATPLOTLIBRC=/usr/share/matplotlib/mpl-data/matplotlibrc",
    "NODE_PATH=/usr/share/nodejs",
    "GHCRTS=-N1",
]
PROGRAMS = set(
    """pdftotext pdfinfo pdfimages pdffonts pdftoppm pdftocairo pdfunite pdfseparate
tesseract pandoc rsvg-convert node fc-list fc-match fc-scan kpsewhich bibtex bibtex.original makeindex
tex pdftex xetex xdvipdfmx dvips dvipdfmx""".split()
)
RUNTIME = {
    "folio.py": "folio",
    "chart.py": "folio-chart",
    "specimen.py": "folio-fonts",
    "smoke.py": "folio-check",
}
DIRECT = runpy.run_path(str(HERE / "lock.py"))["DIRECT"]


def inputs():
    lock = json.loads(LOCK.read_bytes())
    check(
        lock["schema"] == 1
        and lock["ubuntu"] == "noble"
        and lock["architectures"].keys() == oci.ARCHES.keys(),
        "Invalid platform lock",
    )
    for arch, groups in lock["architectures"].items():
        check(
            groups.keys() == {"core", "documents"}
            and oci.REQUIRED <= groups["core"].keys()
            and DIRECT <= groups["documents"].keys(),
            "Incomplete Folio lock",
        )
        prefix = (
            "https://archive.ubuntu.com/ubuntu/"
            if arch == "amd64"
            else "https://ports.ubuntu.com/ubuntu-ports/"
        )
        for packages in groups.values():
            for name, row in packages.items():
                url = row["url"]
                check(
                    url.startswith(prefix + "pool/")
                    and url.endswith(("_all.deb", "_" + arch + ".deb"))
                    and ".." not in url
                    and not re.search(r"[?#\s]", url)
                    and 0 < row["size"] < 200000000
                    and all(
                        re.fullmatch("[a-f0-9]{64}", row[key])
                        for key in ("release", "sha256")
                    ),
                    f"Invalid pin for {arch}/{name}",
                )
    return lock["architectures"]


def prepare(lock, offline):
    unique = {
        r["sha256"]: r
        for groups in lock.values()
        for pkgs in groups.values()
        for r in pkgs.values()
    }
    missing = []
    for key, spec in unique.items():
        if oci.valid(CACHE / key, spec):
            continue
        shared = ROOT / ".purple-build/cache" / key
        if oci.valid(shared, spec):
            with tempfile.NamedTemporaryFile(dir=CACHE, delete=False) as f:
                with shared.open("rb") as src:
                    shutil.copyfileobj(src, f)
            os.replace(f.name, CACHE / key)
        else:
            missing.append(spec)
    print(
        f"{len(unique) - len(missing)} of {len(unique)} verified archives cached. Missing {sum(x['size'] for x in missing) // 1000000} MB.",
        flush=True,
    )
    if missing and offline:
        raise ValueError(
            f"Offline build missing {len(missing)} archives, including "
            + missing[0]["url"].split("/")[-1]
        )
    with ThreadPoolExecutor(4) as pool:
        tasks = {pool.submit(oci.fetch, r, CACHE): r for r in missing}
        for n, t in enumerate(as_completed(tasks), 1):
            t.result()
            if n % 20 == 0 or n == len(tasks):
                print(f"Verified {n}/{len(tasks)} downloads", flush=True)
    check(
        all(oci.valid(CACHE / key, r) for key, r in unique.items()),
        "Cache verification failed",
    )


def selected(path, arch):
    if path.startswith("usr/bin/"):
        return path[8:] in PROGRAMS
    if path.startswith("usr/lib/" + oci.ARCHES[arch][0] + "/"):
        return ".so" in path
    return (
        path.startswith(
            (
                "usr/share/texlive/texmf-dist/",
                "usr/share/texmf/",
                "usr/share/poppler/",
                "usr/share/fonts/",
                "usr/share/tesseract-ocr/",
                "usr/share/pandoc/",
                "usr/lib/python3/dist-packages/",
                "usr/share/nodejs/",
                "usr/lib/nodejs/",
                "usr/share/matplotlib/",
                "usr/share/javascript/",
                "usr/share/libthai/",
            )
        )
        or (path.startswith("usr/share/doc/") and path.endswith("/copyright"))
        or path.startswith(("etc/texmf/tex/", "etc/texmf/dvipdfmx/"))
    )


def font_file(path, body):
    """Count real font payloads in Fontconfig's search tree, excluding aliases."""
    return (
        path.startswith(
            (
                "usr/share/fonts/",
                "usr/share/texmf/fonts/opentype/",
                "usr/share/texlive/texmf-dist/fonts/opentype/",
            )
        )
        and path.lower().endswith((".ttf", ".otf", ".ttc", ".otc"))
        and body[:4] in (b"OTTO", b"ttcf", b"\x00\x01\x00\x00", b"true")
    )


def check_d3(files):
    """A package.json without its resolved entry point breaks require('d3')."""
    for path, (_, data) in files.items():
        if re.fullmatch(r"usr/share/nodejs/d3(?:-[^/]+)?/package.json", path):
            main = json.loads(data)["main"]
            entry = posixpath.normpath(posixpath.join(posixpath.dirname(path), main))
            check(entry in files, f"Missing D3 entry point {entry}")


def install_tex_engines(tree):
    # Keep the real engines separate from the format wrappers in /usr/bin.
    # XeTeX locates its PDF driver relative to its own executable. Retain the
    # public driver too, since /usr/bin/dvipdfmx points to it.
    driver = tree.get("usr/bin/xdvipdfmx")
    check(
        driver and driver[0] == 0o755 and isinstance(driver[1], bytes),
        "Missing executable XeTeX PDF driver",
    )
    for engine in ("tex", "pdftex", "xetex"):
        tree["usr/lib/folio/" + engine] = tree.pop("usr/bin/" + engine)
    tree["usr/lib/folio/xdvipdfmx"] = driver


def documents(arch, packages):
    files = {}
    links = {}
    for name, spec in sorted(packages.items()):
        data = (CACHE / spec["sha256"]).read_bytes()
        check(sha(data) == spec["sha256"], f"Changed archive for {name}")
        has_font = False
        with tarfile.open(fileobj=io.BytesIO(oci.deb_payload(data)), mode="r:*") as tf:
            for item in tf:
                p = oci.clean(item.name)
                if p.startswith(("bin/", "lib/")):
                    p = "usr/" + p
                if item.isdir() or not selected(p, arch):
                    continue
                if item.issym():
                    links[p] = posixpath.normpath(
                        posixpath.join("/" + posixpath.dirname(p), item.linkname)
                    ).lstrip("/")
                    continue
                check(item.isfile() or item.islnk(), f"Unexpected member {p}")
                raw = tf.extractfile(item).read()
                has_font = has_font or font_file(p, raw)
                if raw.startswith(b"\x7fELF"):
                    oci.elf(raw, arch, p)
                mode = 0o755 if p.startswith("usr/bin/") or item.mode & 0o111 else 0o644
                check(files.setdefault(p, (mode, raw)) == (mode, raw), f"Duplicate {p}")
        if name.startswith("fonts-"):
            check(has_font, f"{arch}/{name} supplied no usable font files")
    # Resolve only within selected files. Never follow a package link on the host.
    for p, target in links.items():
        for _ in range(20):
            if target not in links:
                break
            target = links[target]
        if target in files:
            files[p] = (
                files[target]
                if posixpath.dirname(p) != posixpath.dirname(target)
                else (0o777, posixpath.basename(target))
            )
    # Debian splits bundled JavaScript out of some Node packages. Materialize
    # the locale directory from the verified payload, without host symlinks.
    locale = "usr/share/nodejs/d3-format/locale"
    if locale in links:
        prefix = links[locale] + "/"
        locales = {
            locale + "/" + k.removeprefix(prefix): v
            for k, v in files.items()
            if k.startswith(prefix) and k.endswith(".json")
        }
        check(locales, "Missing D3 locale files")
        files.update(locales)
    check_d3(files)
    tree = {}
    texroot = "usr/share/texlive/texmf-dist/"
    for p, value in files.items():
        if p.startswith("etc/texmf/"):
            p = texroot + p.removeprefix("etc/texmf/")
        if p.startswith("usr/share/texmf/"):
            p = texroot + p.removeprefix("usr/share/texmf/")
        if p.startswith("usr/share/tesseract-ocr/") and "/tessdata/" in p:
            p = "usr/share/folio/tessdata/" + p.split("/tessdata/", 1)[1]
        tree.setdefault(p, value)
    # Ubuntu looks in /etc by default. The worker only binds the image's /usr.
    check(
        tree.get("usr/share/matplotlib/mpl-data/matplotlibrc", (0, None))[1],
        "Missing Matplotlib configuration",
    )
    lib = f"usr/lib/{oci.ARCHES[arch][0]}/"
    for name in ("blas", "lapack"):
        base = f"lib{name}.so.3"
        check(lib + name + "/" + base in tree, "Missing " + base)
        tree[lib + base] = (0o777, name + "/" + base)
    install_tex_engines(tree)
    if "usr/bin/bibtex.original" in tree:
        tree["usr/bin/bibtex"] = (0o777, "bibtex.original")
    maps = [
        body
        for p, (_, body) in sorted(tree.items())
        if p.startswith(texroot + "fonts/map/")
        and p.split("/")[-1]
        in (
            "cm.map",
            "cmextra.map",
            "amsfonts.map",
            "latxfont.map",
            "lm.map",
            "lm-math.map",
            "symbols.map",
            "tex-gyre.map",
            "pdftex35.map",
        )
        and isinstance(body, bytes)
    ]
    check(maps, "Missing TeX font maps")
    for name in ("pdftex.map", "psfonts.map"):
        tree[texroot + "fonts/map/folio/" + name] = (0o644, b"\n".join(maps))
    tree[texroot + "tex/generic/config/language.dat"] = (0o644, b"english hyphen.tex\n")
    for binary in (
        "pdftotext",
        "pdfinfo",
        "pdftoppm",
        "tesseract",
        "pandoc",
        "node",
        "rsvg-convert",
        "bibtex",
        "xdvipdfmx",
        "fc-list",
        "fc-match",
    ):
        check("usr/bin/" + binary in tree, "Missing " + binary)
    for lang in ("eng", "chi_tra", "chi_sim", "jpn", "kor", "osd"):
        check(f"usr/share/folio/tessdata/{lang}.traineddata" in tree, "Missing " + lang)
    return oci.with_parents(tree)


def runtime():
    tree = {
        "usr/bin/" + command: (0o755, (HERE / src).read_bytes())
        for src, command in RUNTIME.items()
    }
    for name in ("tex", "latex", "pdftex", "pdflatex", "xetex", "xelatex"):
        tree["usr/bin/" + name] = (0o755, (HERE / "tex.py").read_bytes())
    for name in (
        "TYPE.md",
        "fonts.conf",
        "texmf.cnf",
        "examples/plot.py",
        "examples/plot.cjs",
        "examples/readings.csv",
    ):
        tree["usr/share/folio/" + name] = (0o644, (HERE / name).read_bytes())
    return oci.with_parents(tree)


def assemble(root, lock):
    folder = root / IMAGE
    blobs = folder / "blobs/sha256"
    blobs.mkdir(parents=True)
    (folder / "oci-layout").write_bytes(encode({"imageLayoutVersion": "1.0.0"}))
    index = dict(schemaVersion=2, mediaType=oci.OCI + "index.v1+json", manifests=[])
    for arch, parts in lock.items():
        print(f"Assembling linux/{arch}…", flush=True)
        layers = [
            oci.layer(blobs, oci.entries(arch, parts["core"], CACHE)),
            oci.layer(blobs, documents(arch, parts["documents"])),
            oci.layer(blobs, runtime()),
        ]
        index["manifests"].append(
            oci.make_manifest(
                blobs, arch, layers, {**parts["core"], **parts["documents"]}, IMAGE, ENV
            )
        )
    (folder / "index.json").write_bytes(encode(index))


def verify(root):
    return oci.verify(root, IMAGE, 3)


def review_latest(scan=False, test=False):
    report = json.loads((OUT / "latest.json").read_bytes())
    check(
        re.fullmatch("build-[a-z0-9_]+", report["directory"]), "Invalid build directory"
    )
    root = OUT / report["directory"]
    check(
        file_hash(LOCK) == report["lock_sha256"]
        and file_hash(root / IMAGE / "index.json") == report["indexes"][IMAGE],
        "Changed lock or index",
    )
    layers = verify(root)
    if test:
        import platform

        arch = {"arm64": "arm64", "aarch64": "arm64", "x86_64": "amd64"}[
            platform.machine()
        ]
        paths = [checked_blob(root / IMAGE, d, "layer.v1.tar") for d in layers[arch]]
        subprocess.run(
            ["bash", HERE.parent / "base/test-lima", "folio", arch, *paths], check=True
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    for arg in ("plan", "offline", "fetch-only", "verify", "smoke", "no-vm"):
        mode.add_argument("--" + arg, action="store_true")
    args = parser.parse_args()
    lock = inputs()
    if args.plan:
        for arch, parts in lock.items():
            for group in parts.values():
                for name, r in group.items():
                    print(arch, name, r["version"], r["sha256"], r["url"])
        return
    check(os.geteuid() != 0, "Build as a regular user")
    os.umask(0o077)
    for d in (OUT, CACHE):
        d.mkdir(exist_ok=True, mode=0o700)
        check(
            d.is_dir()
            and not d.is_symlink()
            and d.stat().st_uid == os.getuid()
            and not d.stat().st_mode & 0o077,
            "Unsafe output directory",
        )
    if args.verify or args.smoke:
        return review_latest(test=args.smoke)
    prepare(lock, args.offline)
    if args.fetch_only:
        return
    folder = Path(tempfile.mkdtemp(dir=OUT, prefix="build-"))
    assemble(folder, lock)
    verify(folder)
    report = dict(
        directory=folder.name,
        indexes={IMAGE: file_hash(folder / IMAGE / "index.json")},
        lock_sha256=file_hash(LOCK),
        unsigned=True,
    )
    with tempfile.NamedTemporaryFile(dir=OUT, delete=False) as tmp:
        tmp.write(encode(report))
    os.replace(tmp.name, OUT / "latest.json")
    if not (args.offline or args.no_vm):
        review_latest(test=True)


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        ValueError,
        KeyError,
        tarfile.TarError,
        subprocess.SubprocessError,
    ) as error:
        sys.exit(f"Folio build failed. {error}")

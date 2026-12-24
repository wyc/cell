"""Generate a candidate Folio lock from signed Noble package indexes."""

import argparse
import contextlib
import hashlib
import json
import lzma
from pathlib import Path
import re
import runpy
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
source = runpy.run_path(str(ROOT / "scripts/collect-purple-metadata"))
DIRECT = set(
    """
poppler-utils poppler-data tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-tra
tesseract-ocr-chi-sim tesseract-ocr-jpn tesseract-ocr-kor tesseract-ocr-osd
fonts-dejavu-core fonts-noto-cjk pandoc pandoc-data librsvg2-bin
tex-common texlive-base texlive-binaries texlive-latex-base texlive-latex-recommended
texlive-latex-extra texlive-pictures texlive-fonts-recommended texlive-xetex
texlive-plain-generic texlive-lang-cjk texlive-lang-chinese lmodern fonts-lmodern
fonts-texgyre tex-gyre preview-latex-style tipa fonts-texgyre-math
fontconfig fonts-lyx fonts-atkinson-hyperlegible-ttf fonts-ebgaramond
fonts-ebgaramond-extra fonts-linuxlibertine fonts-sil-gentiumplus fonts-inter
fonts-lato fonts-montserrat fonts-roboto-slab fonts-jetbrains-mono fonts-firacode
fonts-alegreya-sans fonts-bebas-neue fonts-cantarell fonts-inconsolata
fonts-open-sans fonts-quattrocento fonts-sil-charis fonts-sil-andika
fonts-space-grotesk-ttf fonts-vollkorn fonts-noto-cjk-extra
fonts-noto-core fonts-noto-mono fonts-dejavu-mono fonts-stix fonts-liberation
python3-matplotlib python-matplotlib-data python3-dateutil python3-pyparsing
python3-six python3-numpy python3-contourpy python3-cycler python3-fonttools
python3-kiwisolver python3-packaging python3-pil python3-pkg-resources
python3-typing-extensions python3-brotli python3-lxml python3-unicodedata2
nodejs node-d3
""".split()
)


def records(folder, arch):
    pool = {}
    for suite in ("noble", "noble-security", "noble-updates"):
        path = folder / arch / suite
        release = path / "InRelease"
        body = source["verified_release"](folder, release, suite)
        release_hash = hashlib.sha256(release.read_bytes()).hexdigest()
        for comp in source["COMPONENTS"]:
            expected = source["index_pin"](body, f"{comp}/binary-{arch}/Packages.xz")
            raw = (path / (comp + ".xz")).read_bytes()
            if (hashlib.sha256(raw).hexdigest(), len(raw)) != expected:
                raise ValueError("Package index does not match its signed release")
            for block in lzma.decompress(raw).split(b"\n\n"):
                name = block.partition(b"\n")[0].removeprefix(b"Package: ").decode()
                if name not in DIRECT and not name.startswith(("lib", "node-")):
                    continue
                fields = dict(
                    re.findall(r"^([A-Za-z0-9-]+): (.+)$", block.decode(), re.M)
                )
                if fields["Architecture"] not in (arch, "all"):
                    raise ValueError("Incorrect package architecture")
                pool[name] = (fields, release_hash)
    return pool


def resolve(folder, arch, core):
    pool = records(folder, arch)
    aliases = {}
    for name, (row, _) in pool.items():
        for cap in row.get("Provides", "").split(","):
            key = cap.strip().split(" ", 1)[0]
            if key and name == key + "t64":
                aliases[key] = name
    result = {}
    todo = DIRECT.copy()
    while todo:
        name = todo.pop()
        if name in result or name in core:
            continue
        item, release = pool[name]
        # Only executables in DIRECT and the shared library closure are shipped.
        # The base supplies the shell, loader, Python and core utilities.
        for key in ("Depends", "Pre-Depends"):
            for group in item.get(key, "").split(","):
                lib = group.strip().split(" ", 1)[0].split(":")[0]
                if (
                    lib.startswith("lib")
                    and (not lib.startswith("libjs-") or name.startswith("node-"))
                    and not lib.endswith(("-java", "-utils"))
                ) or lib.startswith("node-"):
                    todo.add(lib if lib in pool else aliases.get(lib, lib))
        result[name] = dict(
            version=item["Version"],
            size=int(item["Size"]),
            url=source["ARCHIVES"][arch] + "/" + item["Filename"],
            sha256=item["SHA256"],
            release=release,
        )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "metadata",
        nargs="?",
        type=Path,
        help="Existing signed index directory. Omit to refresh.",
    )
    args = parser.parse_args()
    core = json.loads((HERE.parent / "purple/inputs.lock.json").read_bytes())[
        "architectures"
    ]
    lock = dict(schema=1, ubuntu="noble", architectures={})
    with tempfile.TemporaryDirectory() as temp:
        folder = (args.metadata or Path(temp)).resolve()
        if args.metadata is None:
            source["keyring"](folder)
        for arch in source["ARCHIVES"]:
            if args.metadata is None:
                for suite in source["SUITES"]:
                    with contextlib.redirect_stdout(sys.stderr):
                        source["pocket"](folder, arch, suite)
            packages = resolve(folder, arch, core[arch]["core"])
            lock["architectures"][arch] = dict(
                core=core[arch]["core"], documents=packages
            )
            print(f"{arch} {len(packages)} document packages", file=sys.stderr)
    print(json.dumps(lock, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()

#!/usr/bin/python3 -IB
"""Build native TeX formats in private scratch space from the sealed macro tree."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile

name = Path(sys.argv[0]).name
program, source = {
    "tex": ("tex", "tex.ini"),
    "latex": ("pdftex", "latex.ini"),
    "pdftex": ("pdftex", "pdftex.ini"),
    "pdflatex": ("pdftex", "pdflatex.ini"),
    "xetex": ("xetex", "xetex.ini"),
    "xelatex": ("xetex", "xelatex.ini"),
}[name]
binary = "/usr/lib/folio/" + program
env = dict(
    PATH="/usr/bin:/bin",
    HOME="/home/agent",
    LANG="C.UTF-8",
    FONTCONFIG_FILE="/usr/share/folio/fonts.conf",
    TEXMFCNF="/usr/share/folio",
    TEXMF="/usr/share/texlive/texmf-dist",
    TEXMFMAIN="/usr/share/texlive/texmf-dist",
    TEXMFDIST="/usr/share/texlive/texmf-dist",
    TEXMFDBS="/usr/share/texlive/texmf-dist",
)
if sys.argv[1:] in (["--version"], ["-version"], ["--help"]):
    os.execve(binary, [program, *sys.argv[1:]], env)
with tempfile.TemporaryDirectory(prefix="format-") as tmp:
    env.update(TEXFORMATS=tmp, TEXMFVAR=tmp, TEXMFCACHE=tmp)
    flags = [
        "-no-shell-escape",
        "-interaction=nonstopmode",
        "-halt-on-error",
        f"-progname={name}",
    ]
    init = [binary, "-ini", *flags, "-jobname=" + name]
    if program != "tex":
        init.append("-etex")
    if name == "tex":
        (Path(tmp) / source).write_text(r"\input plain \dump" + "\n")
    creation = subprocess.run(
        [*init, source],
        env=env,
        cwd=tmp,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=60,
    )
    if creation.returncode or not (Path(tmp) / (name + ".fmt")).is_file():
        sys.stderr.buffer.write(creation.stdout[-3000:])
        sys.exit("TeX format initialization failed")
    sys.exit(subprocess.call([binary, *flags, "-fmt=" + name, *sys.argv[1:]], env=env))

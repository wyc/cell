#!/usr/bin/python3 -IB
"""List installed font families or render a specimen sheet for your own text."""

import argparse
from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageDraw, ImageFont
from fontTools.ttLib import TTFont

FACES = (
    "EB Garamond",
    "Vollkorn",
    "Linux Libertine O",
    "Gentium Plus",
    "Charis SIL",
    "Latin Modern Roman",
    "TeX Gyre Pagella",
    "TeX Gyre Termes",
    "Quattrocento",
    "Inter",
    "Space Grotesk",
    "Alegreya Sans",
    "Lato",
    "Montserrat",
    "Atkinson Hyperlegible",
    "Andika",
    "Roboto Slab",
    "Bebas Neue",
    "JetBrains Mono",
    "Fira Code",
    "Noto Serif CJK TC",
    "Noto Sans CJK TC",
    "STIXGeneral",
    "TeX Gyre Pagella Math",
)


def families():
    names = subprocess.check_output(["fc-list", "-f", "%{family[0]}\\n"], text=True)
    return sorted(set(names.splitlines()), key=str.casefold)


def match(family, sample):
    name, path, index = subprocess.check_output(
        ["fc-match", "-f", "%{family[0]}|%{file}|%{index}", "--", family], text=True
    ).split("|")
    # Fontconfig silently substitutes a different family for an unknown name.
    if name.casefold() != family.casefold():
        return None
    face = int(index or "0") & 65535
    with TTFont(path, fontNumber=face, lazy=True) as font:
        glyphs = font.getBestCmap() or {}
        if any(ord(c) not in glyphs for c in sample if not c.isspace()):
            return None
    return name, path, face


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("png", type=Path, nargs="?")
    p.add_argument("--list", action="store_true", help="List all installed families")
    p.add_argument("--sample", default="A library of possibilities  0123456789")
    p.add_argument(
        "--family", action="append", help="Exact family name. Repeat to compare."
    )
    a = p.parse_args()
    if a.list:
        print(*families(), sep="\n")
        return
    if (
        not a.png
        or a.png.suffix.lower() != ".png"
        or not a.sample.strip()
        or len(a.sample) > 256
        or not a.sample.isprintable()
    ):
        p.error(
            "Choose a PNG output and a single line of up to 256 printable characters."
        )
    matches = {}
    for family in a.family or FACES:
        r = match(family, a.sample)
        if r:
            matches[r[0]] = r[1:]
        elif a.family:
            p.error(f"{family} is unavailable or lacks characters from the sample.")
    if not matches or len(matches) > 40:
        sys.exit("Choose between one and forty installed faces that cover the sample.")
    canvas = Image.new("RGB", (1600, 174 + 132 * len(matches)), "#f9f7f1")
    draw = ImageDraw.Draw(canvas)
    label_face = match("DejaVu Sans", "Folio") or match("Arial", "Folio")
    if not label_face:
        sys.exit("No label font available.")
    _, path, index = label_face
    label = ImageFont.truetype(path, 23, index=index)
    draw.text((60, 40), "FOLIO    /    TYPE SPECIMENS", font=label, fill="#24655a")
    for i, (family, (path, index)) in enumerate(matches.items()):
        y = 116 + i * 132
        draw.line((60, y, 1540, y), fill="#cccec4", width=2)
        draw.text((60, y + 16), family, font=label, fill="#24655a")
        for size in range(55, 15, -3):
            face = ImageFont.truetype(path, size, index=index)
            left, top, right, bottom = draw.textbbox((0, 0), a.sample, font=face)
            if right - left < 1450 and bottom - top < 70:
                break
        else:
            sys.exit("Sample is too long.")
        draw.text((60 - left, y + 57 - top), a.sample, font=face, fill="#1e2930")
    with a.png.open("xb") as out:
        canvas.save(out, format="PNG")
    print(f"Rendered {len(matches)} distinct typefaces.")


if __name__ == "__main__":
    main()

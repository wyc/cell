#!/usr/bin/python3 -IB
"""Exercise the installed tools in a fresh, network-isolated worker."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from xml.etree import ElementTree as ET

EXAMPLES = Path("/usr/share/folio/examples")


def run(*args):
    result = subprocess.run(
        args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=75
    )
    if result.returncode:
        raise RuntimeError(
            f"{args[0]} failed\n{(result.stdout + result.stderr)[-2400:].decode('utf8', 'replace')}"
        )
    return result.stdout.decode("utf8")


def check(condition, what):
    if not condition:
        raise RuntimeError("Folio check failed for " + what)


def read(path, language="eng"):
    rows = [
        json.loads(line)
        for line in run("folio", "index", path, "--ocr", language).splitlines()
    ]
    check(rows and not any("issue" in row for row in rows), path)
    return " ".join(row.get("text", "") for row in rows)


def plotting_imports():
    import fontTools
    import matplotlib
    import numpy

    check(
        matplotlib.matplotlib_fname() == "/usr/share/matplotlib/mpl-data/matplotlibrc",
        "Matplotlib configuration",
    )
    check(
        matplotlib.get_backend().lower() == "agg"
        and fontTools.__version__
        and numpy.__version__,
        "Python plotting stack",
    )


def text_tools():
    langs = set(run("tesseract", "--list-langs").splitlines())
    check({"eng", "chi_tra", "chi_sim", "kor", "jpn", "osd"} <= langs, "OCR data")
    Path("note.txt").write_text("Folio example 繁體中文")
    check("繁體中文" in read("note.txt"), "UTF-8 indexing")


def javascript():
    run("node", EXAMPLES / "plot.cjs")
    check(ET.parse("d3.svg").getroot().tag.endswith("}svg"), "D3")


def specimens():
    from PIL import Image

    faces = set(run("folio-fonts", "--list").splitlines())
    needed = {
        "Inter",
        "Lato",
        "Vollkorn",
        "JetBrains Mono",
        "Noto Serif CJK TC",
        "Noto Sans CJK TC",
    }
    check(needed <= faces, "typefaces " + str(sorted(needed - faces)))
    print(run("folio-fonts", "specimens.png").strip(), flush=True)
    run(
        "folio-fonts",
        "cjk.png",
        "--family",
        "Noto Serif CJK TC",
        "--family",
        "Noto Sans CJK TC",
        "--sample",
        "繁體中文排版",
    )
    for name in ("specimens.png", "cjk.png"):
        with Image.open(name) as im:
            im.verify()
    print(
        f"PASS {len(faces)} font families, Latin and Traditional Chinese specimens",
        flush=True,
    )


def python_plot():
    from PIL import Image

    run("python3", "-IB", EXAMPLES / "plot.py")
    with Image.open("matplotlib.png") as im:
        im.verify()
    check("Pages:" in run("pdfinfo", "matplotlib.pdf"), "matplotlib.pdf")


def charts():
    from PIL import Image

    javascript()
    run("rsvg-convert", "-f", "pdf", "-o", "d3.pdf", "d3.svg")
    for kind, ext in (("line", "png"), ("bar", "pdf")):
        run(
            "folio-chart",
            kind,
            EXAMPLES / "readings.csv",
            "chart." + ext,
            "--title",
            "Reading volume",
        )
    with Image.open("chart.png") as im:
        im.verify()
    for name in ("chart.pdf", "d3.pdf"):
        check("Pages:" in run("pdfinfo", name), name)
    print("PASS rendered PNG, PDF and SVG charts", flush=True)


def books():
    Path("note.md").write_text("# A chapter\n\nA passage for comparison.\n")
    for path in ("note.epub", "note.docx"):
        run("pandoc", "note.md", "--metadata=title:Example", "-o", path)
        check("A passage for comparison." in read(path), path)


def scanned_pdf():
    from PIL import Image, ImageFont, ImageDraw

    page = Image.new("RGB", (1400, 500), "white")
    face = ImageFont.truetype(run("fc-match", "-f", "%{file}", "DejaVu Sans"), 92)
    ImageDraw.Draw(page).text((160, 180), "OFFLINE READING", font=face, fill="black")
    page.save("scanned.pdf", resolution=150)
    check("OFFLINE READING" in read("scanned.pdf"), "OCR")


def plain_tex():
    Path("plain.tex").write_text(r"Folio plain text.\bye")
    run("tex", "plain.tex")
    run("bibtex", "--version")


def paper():
    Path("paper.tex").write_text(r"""\documentclass{article}
\usepackage{amsmath,booktabs,pgfplots}
\begin{document}
Folio $a^2+b^2$.
\begin{tikzpicture}
\begin{axis}\addplot coordinates {(1,2) (2,4)};\end{axis}
\end{tikzpicture}
\end{document}
""")
    run("pdflatex", "paper.tex")
    check("Folio" in read("paper.pdf", "none"), "pdfLaTeX")


def chinese_book():
    Path("book.tex").write_text(r"""\documentclass{article}
\usepackage{fontspec}
\setmainfont{Noto Serif CJK TC}
\begin{document}繁體中文\end{document}
""")
    run("xelatex", "book.tex")
    check("繁體中文" in "".join(read("book.pdf", "none").split()), "XeLaTeX")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quick", action="store_true")
    args = parser.parse_args()
    original = Path.cwd()
    with tempfile.TemporaryDirectory() as folder:
        try:
            os.chdir(folder)
            cases = [plotting_imports, text_tools]
            if args.quick:
                cases.append(javascript)
            else:
                cases.extend(
                    [
                        specimens,
                        python_plot,
                        charts,
                        books,
                        scanned_pdf,
                        plain_tex,
                        paper,
                        chinese_book,
                    ]
                )
            suite = unittest.TestSuite(
                unittest.FunctionTestCase(case) for case in cases
            )
            if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
                raise SystemExit(1)
            print("PASS Folio worker checks", flush=True)
        finally:
            os.chdir(original)

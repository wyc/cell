"""Offline coverage of Folio's worker, package selection and publication helpers."""

import csv
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
HERE = ROOT / "images/folio"
folio = runpy.run_path(str(HERE / "folio.py"))
image = runpy.run_path(str(HERE / "image.py"))
chart = runpy.run_path(str(HERE / "chart.py"))
wb = runpy.run_path(str(ROOT / "bin/cell_workbench.py"))


class Folio(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_catalog(self):
        text = "A   ﬁrst\n\n繁體中文\n"
        for name in ("a.txt", "b.txt"):
            (self.tmp / name).write_text(text)
        (self.tmp / "c.txt").symlink_to("a.txt")
        rows = list(folio["index"](self.tmp, None))
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[3]["duplicate_of"], "a.txt")
        self.assertEqual(rows[3]["sha256"], rows[0]["sha256"])
        self.assertEqual(rows[2]["line"], 3)
        search = subprocess.check_output(
            [sys.executable, "-IB", HERE / "folio.py", "search", "a FIRST"],
            input="\n".join(map(json.dumps, rows)),
            text=True,
        )
        self.assertEqual(json.loads(search)["text"], "A   ﬁrst")

    def test_word(self):
        p = self.tmp / "sample.docx"
        with ZipFile(p, "w") as z:
            z.writestr("docProps/core.xml", "<doc><title>Book</title></doc>")
            z.writestr(
                "word/document.xml",
                '<doc xmlns:w="word"><w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:t>Start</w:t></w:p><w:p><w:t>A </w:t><w:t>line</w:t></w:p></doc>',
            )
        a, b, c = folio["index"](p, None)
        self.assertEqual(a["title"], "Book")
        self.assertEqual(
            (c["text"], c["paragraph"], c["heading"]), ("A line", 2, "Start")
        )

    def test_epub_spine_and_anchor(self):
        p = self.tmp / "book.epub"
        with ZipFile(p, "w") as z:
            z.writestr(
                "META-INF/container.xml",
                '<container><rootfile full-path="O/book.opf"/></container>',
            )
            z.writestr(
                "O/book.opf",
                '<package><metadata><creator>A</creator></metadata><manifest><item id="p" href="one.xhtml"/><item id="q" href="two.xhtml"/></manifest><spine><itemref idref="q"/><itemref idref="p"/></spine></package>',
            )
            for name in ["one", "two"]:
                z.writestr(
                    f"O/{name}.xhtml",
                    f'<html><body><p id="here">{name}</p></body></html>',
                )
        book, first, second = folio["index"](p, None)
        self.assertEqual(book["author"], "A")
        self.assertEqual(
            (first["text"], first["anchor"], second["chapter"]), ("two", "here", 2)
        )

    def test_document_issues(self):
        for name, data in [
            ("bad.epub", '<container><rootfile full-path="../escape"/></container>'),
            ("other.epub", '<!DOCTYPE x [<!ENTITY name "ignored">]><x/>'),
        ]:
            with ZipFile(self.tmp / name, "w") as z:
                z.writestr("META-INF/container.xml", data)
        (self.tmp / "bad.docx").write_bytes(b"not a book")
        rows = list(folio["index"](self.tmp, None))
        self.assertEqual(
            [r["reason"] for r in rows], ["BadZipFile", "ValueError", "ValueError"]
        )

    def test_ocr_only_for_empty_pages(self):
        run = folio["read"].__globals__
        with patch.dict(
            run,
            run=unittest.mock.Mock(side_effect=["Pages: 2", "text", "", "", "scan"]),
        ):
            _, a, b = folio["read"](Path("doc.pdf"), {}, "eng")
            self.assertEqual(a["method"], "text")
            self.assertEqual(
                (b["method"], b["file_page"], b["text"]), ("ocr", 2, "scan")
            )
            self.assertEqual(run["run"].call_args.args[0], "tesseract")

    def test_charts(self):
        for kind in ("line", "bar", "scatter"):
            fig = chart["plot"](
                [["x", "A&B"], ["1", "-5"], ["2", "0"]], kind, "<script>"
            )
            self.assertIn("&lt;script&gt;", fig)
            self.assertIn("A&amp;B", fig)
            self.assertNotIn("<script>", fig)
            ET.fromstring(fig)
        for rows in [
            [["x", "y"], [1, "NaN"]],
            [["x", "y"], [2, 3], [1, 2]],
            [["x", "y"], [2]],
        ]:
            with self.assertRaises(ValueError):
                chart["plot"](rows, "line", "T")

    def test_published_example(self):
        folder = HERE / "examples"
        with (folder / "readings.csv").open() as f:
            svg = chart["plot"](
                list(csv.reader(f)),
                "line",
                "Reading volume by collection",
                "Source · Synthetic library data",
                "Documents per month",
            )
        self.assertEqual(svg, (folder / "reading-volume.svg").read_text())

    def test_worker_scope_and_instructions(self):
        env = runpy.run_path(str(ROOT / "templates/runner.py"))["command"].__globals__
        original = self.tmp / "base"
        original.write_text("Original")
        env.update(
            FOLIO=True,
            MOUNTS=(
                ("/mnt/cell-books", "/mnt/books"),
                ("/mnt/cell-papers", "/mnt/papers"),
            ),
            WORKBENCH=True,
            WORK=self.tmp / "work",
            INSTRUCTIONS=original,
            BUNDLE=original,
        )
        config = dict(
            mode="incognito",
            reports=["review.md"],
            ca="ca",
            token="a" * 64,
            port=4455,
            session=None,
            chat=False,
        )
        env["prepare"](SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid()), config)
        notes = env["WORK"] / "AGENTS.md"
        self.assertEqual(notes.stat().st_mode & 0o777, 0o444)
        self.assertIn("/home/agent/out/review.md", notes.read_text())
        self.assertIn("folio-fonts --list", notes.read_text())
        self.assertIn("/mnt/books", notes.read_text())
        self.assertIn("/mnt/papers", notes.read_text())
        self.assertNotIn("/mnt/cell-", notes.read_text())
        self.assertEqual(original.read_text(), "Original")
        worker = env["command"](1000, 1000, "tools", [], "/out")
        ctrl = env["command"](1001, 1001, "work", [], "/out")
        self.assertIn("--unshare-net", worker)
        self.assertNotIn("/opt/worker/opt/rust", worker)
        self.assertNotIn("/opt/worker/usr", ctrl)
        self.assertEqual(worker[worker.index("/opt/worker/usr") - 1], "--ro-bind")
        for flag in image["ENV"]:
            key, val = flag.split("=", 1)
            self.assertEqual(worker[worker.index(key) + 1], val)
            self.assertNotIn(key, ctrl)

    def test_d3_requires_packaged_entry_point(self):
        path = "usr/share/nodejs/d3-format/"
        files = {path + "package.json": (0o644, b'{"main":"dist/d3-format.js"}')}
        with self.assertRaisesRegex(ValueError, "Missing D3 entry point"):
            image["check_d3"](files)
        files[path + "dist/d3-format.js"] = (0o644, b"module.exports = {}")
        image["check_d3"](files)

    def test_xetex_and_pdf_driver_share_a_directory(self):
        tree = {
            "usr/bin/" + name: (0o755, name.encode())
            for name in ("tex", "pdftex", "xetex", "xdvipdfmx")
        }
        tree["usr/bin/dvipdfmx"] = (0o777, "xdvipdfmx")
        image["install_tex_engines"](tree)
        self.assertEqual(tree["usr/lib/folio/xetex"], (0o755, b"xetex"))
        driver = tree["usr/lib/folio/xdvipdfmx"]
        self.assertEqual(driver, (0o755, b"xdvipdfmx"))
        self.assertEqual(driver, tree["usr/bin/" + tree["usr/bin/dvipdfmx"][1]])
        with self.assertRaisesRegex(ValueError, "PDF driver"):
            image["install_tex_engines"]({"usr/bin/xdvipdfmx": (0o644, b"driver")})

    def test_family_registration(self):
        old, new = "0" * 64, "1" * 64
        pins = {old: dict(version="0.1.0"), new: dict(version="0.1.0", family="folio")}
        (self.tmp / "workbench-images.json").write_text(json.dumps(pins))
        self.assertEqual(wb["versions"](self.tmp), {"sha256:" + old: "0.1.0"})
        self.assertEqual(wb["versions"](self.tmp, "folio"), {"sha256:" + new: "0.1.0"})
        self.assertEqual(wb["family"](self.tmp, new), "folio")
        self.assertIsNone(wb["family"](self.tmp, "9" * 64, inspect_only=True))
        with self.assertRaises(ValueError):
            wb["family"](self.tmp, "9" * 64)

    def test_matplotlib_config_is_visible_with_private_etc(self):
        # Ubuntu's default search ends in /etc, which the worker replaces.
        env = dict(flag.split("=", 1) for flag in image["ENV"])
        path = env["MATPLOTLIBRC"]
        self.assertEqual(path, "/usr/share/matplotlib/mpl-data/matplotlibrc")
        self.assertIn(
            "MATPLOTLIBRC=" + path, (HERE / "guest-smoke").read_text().split()
        )
        for arch in ("amd64", "arm64"):
            self.assertTrue(image["selected"](path.lstrip("/"), arch))
            self.assertFalse(image["selected"]("etc/matplotlibrc", arch))

    def test_lock_and_tools(self):
        lock = image["inputs"]()
        for arch in ("amd64", "arm64"):
            packages = lock[arch]["documents"]
            self.assertGreaterEqual(sum(p.startswith("fonts-") for p in packages), 33)
            self.assertTrue(
                {
                    "node-d3",
                    "libjs-d3-format",
                    "python3-matplotlib",
                    "fonts-noto-cjk-extra",
                    "texlive-xetex",
                    "texlive-pictures",
                    "python3-fonttools",
                    "fonts-texgyre-math",
                }
                <= packages.keys()
            )
            self.assertFalse(image["selected"]("etc/profile", arch))
            self.assertFalse(image["selected"]("usr/bin/random", arch))
        tree = image["runtime"]()
        for tool in [
            "folio",
            "folio-fonts",
            "folio-check",
            "folio-chart",
            "xelatex",
            "pdflatex",
        ]:
            mode, body = tree["usr/bin/" + tool]
            self.assertEqual(mode, 0o755)
            compile(body, tool, "exec")
        self.assertIn("usr/share/folio/TYPE.md", tree)
        ET.fromstring(tree["usr/share/folio/fonts.conf"][1])

    def test_font_payload_and_transitional_packages(self):
        font = image["font_file"]
        self.assertTrue(font("usr/share/fonts/opentype/noto/NotoSerifCJK.ttc", b"ttcf"))
        self.assertTrue(font("usr/share/texmf/fonts/opentype/latin/lm.otf", b"OTTO"))
        self.assertFalse(font("usr/share/fonts/bogus.otf", b"text"))
        self.assertFalse(font("usr/share/doc/sample.ttf", b"OTTO"))
        for groups in image["inputs"]().values():
            self.assertIn("fonts-liberation", groups["documents"])
            self.assertNotIn("fonts-liberation2", groups["documents"])

    def test_missing_offline_dependency(self):
        with patch.dict(image["prepare"].__globals__, CACHE=self.tmp, ROOT=self.tmp):
            with self.assertRaisesRegex(ValueError, "Offline build missing"):
                image["prepare"](image["inputs"](), True)

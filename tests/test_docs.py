"""Check local documentation without executing example commands."""

import contextlib
import io
import os
from pathlib import Path
import re
import runpy
import shlex
import sys
import unittest
from unittest.mock import patch
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
PAGES = sorted(
    [
        *ROOT.glob("*.md"),
        *(ROOT / "docs").rglob("*.md"),
        *(ROOT / "images").rglob("*.md"),
    ]
)
GUIDES = [
    ROOT / "README.md",
    *(ROOT / "docs").glob("*.md"),
    *(ROOT / "images").rglob("*.md"),
]
parse = runpy.run_path(str(ROOT / "bin/cell"))["parse"]


def examples(text):
    for block in re.findall(r"^```(?:sh|bash|zsh)\n(.*?)^```", text, re.M | re.S):
        for line in block.replace("\\\n", " ").splitlines():
            for cmd in re.split(r"\s+\|\s+|\s+&&\s*", line.strip()):
                if not cmd.startswith("cell "):
                    continue
                args = shlex.split(cmd, comments=True)[1:]
                for i, token in enumerate(args):
                    if token in ("<", ">", ">>"):
                        args = args[:i]
                        break
                yield args


class Docs(unittest.TestCase):
    def test_shell_examples_parse(self):
        ids = {"SESSION_ID": "a" * 32, "RUN_ID": "b" * 32}
        count = 0
        with (
            patch.dict(os.environ, CELL_DEDICATED="", CELL_OPERATOR=""),
            patch.object(sys, "platform", "darwin"),
        ):
            for page in GUIDES:
                for args in examples(page.read_text()):
                    with (
                        self.subTest(page=page.name, command=args),
                        contextlib.redirect_stdout(io.StringIO()),
                        contextlib.redirect_stderr(io.StringIO()) as errors,
                    ):
                        try:
                            parse([ids.get(a, a) for a in args])
                        except SystemExit as exc:
                            self.assertEqual(exc.code, 0, errors.getvalue())
                        count += 1
        self.assertGreater(count, 100)

    def test_repository_scripts(self):
        for page in GUIDES:
            for script in re.findall(
                r"(?<![\w./])\./(?:scripts/[\w.-]+|setup-host\.sh)", page.read_text()
            ):
                with self.subTest(page=page.name, script=script):
                    self.assertTrue((ROOT / script).is_file(), script)

    def test_local_links(self):
        anchors = {}
        for page in PAGES:
            text = re.sub(r"^```.*?^```", "", page.read_text(), flags=re.S | re.M)
            for url in re.findall(r"\]\(([^)\s]+)\)", text):
                link = urlsplit(url)
                if link.scheme or link.netloc:
                    continue
                dest = (
                    (page.parent / unquote(link.path)).resolve() if link.path else page
                )
                with self.subTest(page=page.name, url=url):
                    self.assertTrue(dest.exists(), url)
                    if link.fragment and dest.suffix == ".md":
                        if dest not in anchors:
                            titles = re.findall(r"^#+ (.+)$", dest.read_text(), re.M)
                            anchors[dest] = {
                                re.sub(r"[^\w -]", "", t.lower()).replace(" ", "-")
                                for t in titles
                            }
                        self.assertIn(unquote(link.fragment), anchors[dest])

#!/usr/bin/python3 -IB
"""Catalog documents and stream searchable passages as JSON lines. Treat document text as untrusted."""

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import unicodedata
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile, BadZipFile

TYPES = {".pdf", ".epub", ".docx", ".md", ".txt"}


def run(*cmd):
    return subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=60,
    ).stdout.decode("utf-8", "replace")


def xml(book, name):
    if name.startswith("/") or ".." in PurePosixPath(name).parts or "\\" in name:
        raise ValueError("Invalid member")
    data = book.read(name)
    if b"<!ENTITY" in data.upper() or b"\x00" in data:
        raise ValueError("Unsupported XML")
    return ET.fromstring(data)


def meta(tree):
    fields = {}
    for key, tag in (
        ("title", "title"),
        ("author", "creator"),
        ("language", "language"),
        ("edition", "edition"),
        ("identifier", "identifier"),
    ):
        values = [v.text for v in tree.findall(f".//{{*}}{tag}") if v.text]
        if values:
            fields[key] = " / ".join(values)
    return fields


def packaged(path, catalog):
    with ZipFile(path) as book:
        items = book.infolist()
        if (
            len(items) > 10000
            or len(set(book.namelist())) != len(items)
            or sum(m.file_size for m in items) > 512 * 1024**2
            or any(m.file_size > 64 * 1024**2 for m in items)
        ):
            raise ValueError("Invalid or oversized book")
        if path.suffix.lower() == ".docx":
            if "docProps/core.xml" in book.namelist():
                catalog.update(meta(xml(book, "docProps/core.xml")))
            yield catalog
            heading = ""
            for i, para in enumerate(
                xml(book, "word/document.xml").iterfind(".//{*}p"), 1
            ):
                text = "".join(n.text or "" for n in para.iterfind(".//{*}t"))
                style = para.find("{*}pPr/{*}pStyle")
                if style is not None and any(
                    v.lower().startswith("heading") for v in style.attrib.values()
                ):
                    heading = text
                if text.strip():
                    yield dict(paragraph=i, heading=heading, text=text)
            return
        opf = (
            xml(book, "META-INF/container.xml")
            .find(".//{*}rootfile")
            .attrib["full-path"]
        )
        doc = xml(book, opf)
        catalog.update(meta(doc.find("{*}metadata")))
        yield catalog
        files = {
            e.attrib["id"]: e.attrib["href"] for e in doc.findall("{*}manifest/{*}item")
        }
        for i, ref in enumerate(doc.findall("{*}spine/{*}itemref"), 1):
            href = unquote(files[ref.attrib["idref"]].split("#")[0])
            name = str(PurePosixPath(opf).parent / href)
            body = xml(book, name).find(".//{*}body")
            if body is None:
                yield dict(chapter=i, issue="No readable XHTML body")
                continue
            for j, p in enumerate(body.iter(), 1):
                if p.tag.rsplit("}", 1)[-1] not in (
                    "p",
                    "h1",
                    "h2",
                    "h3",
                    "h4",
                    "pre",
                    "td",
                    "li",
                ):
                    continue
                text = "".join(p.itertext())
                if text.strip():
                    yield dict(
                        chapter=i, member=name, element=j, anchor=p.get("id"), text=text
                    )


def read(path, catalog, lang):
    ext = path.suffix.lower()
    if ext in (".epub", ".docx"):
        yield from packaged(path, catalog)
    elif ext == ".pdf":
        info = run("pdfinfo", str(path))
        fields = {
            k.lower(): v
            for k, v in re.findall(r"^(Title|Author|Pages): +(.+)$", info, re.M)
        }
        catalog.update(fields)
        yield catalog
        pages = int(fields["pages"])
        if not 1 <= pages <= 5000:
            raise ValueError("Excessive page count")
        for page in range(1, pages + 1):
            args = ("-f", str(page), "-l", str(page))
            try:
                text = run("pdftotext", *args, "-layout", "-nopgbrk", str(path), "-")
                method = "text"
                if not text.strip() and lang:
                    method = "ocr"
                    with tempfile.TemporaryDirectory() as folder:
                        base = str(Path(folder) / "page")
                        run(
                            "pdftoppm",
                            *args,
                            "-singlefile",
                            "-gray",
                            "-scale-to",
                            "2400",
                            str(path),
                            base,
                        )
                        text = run("tesseract", base + ".pgm", "stdout", "-l", lang)
                if text.strip():
                    yield dict(file_page=page, method=method, text=text)
                else:
                    yield dict(file_page=page, issue="No readable text")
            except (OSError, subprocess.SubprocessError):
                yield dict(file_page=page, issue="Page extraction failed")
    elif ext in (".txt", ".md"):
        yield catalog
        with path.open(encoding="utf-8-sig") as src:
            for i, line in enumerate(src, 1):
                if line.strip():
                    yield dict(line=i, text=line.rstrip("\n"))
    else:
        raise ValueError("Unsupported format")


def index(root, lang):
    if root.is_symlink() or not root.exists():
        raise ValueError("Expected an input directory or regular file")
    root = root.absolute()
    files = (
        sorted(p for p in root.rglob("*") if p.suffix.lower() in TYPES)
        if root.is_dir()
        else [root]
    )
    seen = {}
    for path in files:
        if path.is_symlink() or not path.is_file():
            continue
        name = str(path.relative_to(root if root.is_dir() else root.parent))
        try:
            with path.open("rb") as src:
                digest = hashlib.file_digest(src, "sha256").hexdigest()
            if digest in seen:
                yield dict(path=name, sha256=digest, duplicate_of=seen[digest])
                continue
            seen[digest] = name
            records = read(
                path, dict(sha256=digest, format=path.suffix.lower()[1:]), lang
            )
            for record in records:
                yield dict(path=name, **record)
        except (
            OSError,
            ValueError,
            subprocess.SubprocessError,
            KeyError,
            ET.ParseError,
            BadZipFile,
            RuntimeError,
            AttributeError,
        ) as exc:
            yield dict(
                path=name, issue="Cannot read document", reason=type(exc).__name__
            )


def normalize(text):
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(required=True, dest="operation")
    add = sub.add_parser("index", help="Read PDF, DOCX, EPUB, Markdown and UTF-8 text")
    add.add_argument("path", type=Path, nargs="?", default=Path("/input"))
    add.add_argument("--ocr", default="eng+chi_tra", help="Tesseract languages or none")
    search = sub.add_parser("search", help="Read an index from standard input")
    search.add_argument("phrase")
    args = p.parse_args()
    if args.operation == "index":
        if not re.fullmatch(r"[a-z_]+(?:[+][a-z_]+)*", args.ocr):
            p.error("Invalid OCR language")
        rows = index(args.path, None if args.ocr == "none" else args.ocr)
    else:
        query = normalize(args.phrase)
        rows = (
            r
            for r in map(json.loads, sys.stdin)
            if query in normalize(r.get("text", ""))
        )
    for row in rows:
        print(json.dumps(row, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()

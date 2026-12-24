#!/usr/bin/python3 -IB
"""Turn a UTF-8 CSV into an annotated vector figure. First column is x."""

import argparse
import csv
from html import escape
import math
from pathlib import Path
import subprocess
import sys

COLORS = ("#006c69", "#bd461e", "#3c5bb5", "#884487", "#887013")


def plot(rows, kind, title, source="", unit=""):
    if len(rows) < 2 or not 2 <= len(rows[0]) <= 6:
        raise ValueError("Expected a header, an x column and one to five value columns")
    xname, *labels = rows[0]
    rows = rows[1:]
    if len(rows) > (24 if kind == "bar" else 2000) or any(
        len(r) != len(labels) + 1 for r in rows
    ):
        raise ValueError("Ragged data or too many points for this chart")
    values = [[float(v) for v in r[1:]] for r in rows]
    nums = sum(values, [])
    if not all(math.isfinite(v) and abs(v) < 1e100 for v in nums):
        raise ValueError("Expected finite chart values")
    domain = [r[0] for r in rows]
    try:
        xs = list(map(float, domain)) if kind != "bar" else list(range(len(rows)))
    except ValueError:
        if kind == "scatter":
            raise ValueError("Scatter x values must be numbers") from None
        xs = list(range(len(rows)))
    if not all(math.isfinite(v) and abs(v) < 1e100 for v in xs):
        raise ValueError("Invalid x values")
    if kind == "line" and xs != sorted(xs):
        raise ValueError("Sort line data by x first")
    width = 1200
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="740" viewBox="0 0 1200 740" role="img" font-family="DejaVu Sans, sans-serif"><title>{escape(title)}</title><rect width="100%" height="100%" fill="#fff"/>'
    ]

    def text(x, y, t, size=18, color="#45596c", anchor="start", weight="normal"):
        svg.append(
            f'<text x="{x:.2f}" y="{y:.2f}" fill="{color}" text-anchor="{anchor}" font-weight="{weight}" font-size="{size}">{escape(t)}</text>'
        )

    def rect(x, y, w, h, c):
        svg.append(
            f'<rect x="{x:.2f}" y="{y:.2f}" width="{w:.2f}" height="{h:.2f}" fill="{c}"/>'
        )

    rect(56, 40, 7, 39, COLORS[0])
    text(82, 72, title, 36, "#122b40", weight="bold")
    for j, label in enumerate(labels):
        pos = 56 + j * 1090 / len(labels)
        rect(pos, 110, 16, 16, COLORS[j])
        text(pos + 25, 125, label, 19)
    lo, hi = min(nums), max(nums)
    if kind == "bar":
        lo, hi = min(0, lo), max(0, hi)
    if lo == hi:
        lo, hi = lo - 1, hi + 1
    raw = (hi - lo) / 5
    base = 10 ** math.floor(math.log10(raw))
    step = next(v * base for v in (1, 2, 2.5, 5, 10) if v * base >= raw)
    low, high = math.floor(lo / step), math.ceil(hi / step)

    def y(v):
        return 600 - 405 * (v / step - low) / (high - low)

    for i in range(low, high + 1):
        val = i * step
        rect(140, y(val), 1000, 1.5, "#9babb4" if i == 0 else "#e1e7eb")
        text(124, y(val) + 6, f"{val:,.6g}", 17, anchor="end")
    text(140, 170, unit, 16)
    left, right = min(xs), max(xs)
    stride = 1000 / len(xs)

    def x(i):
        if kind == "bar":
            return 140 + stride * (i + 0.5)
        if left == right:
            return 640
        return 140 + 1000 * (xs[i] - left) / (right - left)

    if kind == "scatter":
        for i in range(6 if left != right else 1):
            text(
                140 + 200 * i if left != right else 640,
                631,
                f"{left + (right - left) * i / 5:.5g}",
                17,
                anchor="middle",
            )
    else:
        previous = -1000
        for i, label in enumerate(domain):
            if x(i) - previous >= max(88, 10 * len(label)):
                text(x(i), 631, label, 17, anchor="middle")
                previous = x(i)
    for j, color in enumerate(COLORS[: len(labels)]):
        if kind == "line":
            points = " ".join(f"{x(i):.2f},{y(r[j]):.2f}" for i, r in enumerate(values))
            svg.append(
                f'<polyline fill="none" stroke="{color}" stroke-width="4" stroke-linejoin="round" points="{points}"/>'
            )
        for i, row in enumerate(values):
            v = row[j]
            if kind == "bar":
                w = stride * 0.74 / len(labels)
                rect(
                    x(i) - stride * 0.37 + j * w,
                    min(y(v), y(0)),
                    w * 0.92,
                    abs(y(v) - y(0)),
                    color,
                )
            elif kind == "scatter" or len(values) < 50:
                svg.append(
                    f'<circle cx="{x(i):.2f}" cy="{y(v):.2f}" r="5" fill="{color}" stroke="#fff"><title>{escape(labels[j])} · {escape(domain[i])} · {v:g}</title></circle>'
                )
    text(640, 669, xname, 17, anchor="middle")
    rect(56, 690, 1088, 1, "#e1e7eb")
    text(56, 720, source, 16)
    return "\n".join(svg + ["</svg>"])


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kind", choices=["line", "bar", "scatter"])
    p.add_argument("csv", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--title", required=True)
    p.add_argument("--source", default="")
    p.add_argument("--unit", default="")
    a = p.parse_args()
    ext = a.output.suffix[1:].lower()
    if ext not in ("svg", "png", "pdf"):
        p.error("Use .svg, .png or .pdf")
    with a.csv.open(encoding="utf-8-sig", newline="") as stream:
        rows = []
        for row in csv.reader(stream):
            if len(rows) > 2000 or len(row) > 6 or any(len(v) > 256 for v in row):
                p.error("Input exceeds chart limits")
            rows.append(row)
    data = plot(rows, a.kind, a.title, a.source, a.unit).encode()
    if ext != "svg":
        data = subprocess.run(
            ["rsvg-convert", "-f", ext],
            input=data,
            stdout=subprocess.PIPE,
            check=True,
            timeout=30,
        ).stdout
    with a.output.open("xb") as out:
        out.write(data)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, ArithmeticError, subprocess.SubprocessError) as error:
        sys.exit(f"Chart failed. {error}")

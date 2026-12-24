"""Full offline macOS export and review. The guest transfer is a synthetic tar."""

import json
import os
import runpy
import subprocess
import sys
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(dir=root) as d:
    data = Path(d).resolve()
    os.environ.update(
        CELL_HOME=d,
        CELLS_DIR=str(data / "cells"),
        CELL_KEY_DIR=str(data / "keys"),
        PATH=str(data) + ":/usr/bin:/bin",
    )
    cli = runpy.run_path(str(root / "bin/cell"))
    cell = data / "cells" / "example"
    (cell / "in").mkdir(parents=True)
    (cell / "in" / ".canary").write_text("example_marker")
    (data / "keys").mkdir()
    out = data / "guest" / "out"
    out.mkdir(parents=True)
    (out / "report.md").write_text("synthetic delivery")
    (out / "held.py").write_text("print(1)")
    tool = data / "limactl"
    tool.write_text(
        '#!/bin/bash\ncase "$1" in\nlist) echo "cell-example Running";;\nshell) exec /usr/bin/tar --format ustar -C "$CELL_HOME/guest" -cf - out;;\n*) exit 1;;\nesac\n'
    )
    tool.chmod(0o700)

    def command(*args):
        return subprocess.run(
            [sys.executable, "-I", root / "bin/cell", *args], capture_output=True
        )

    def ok(*args):
        p = command(*args)
        assert p.returncode == 0, p.stderr
        return p.stdout

    args = ["data", "export", "example", "--deliverables-only"]
    ok(*args)
    path = cell / "export" / "deliverables.db.enc"
    assert ok("show", path, "--cat", "report.md") == b"synthetic delivery"
    report = ok("show", path, "--review")
    assert b"hold " in report and b"held.py" in report
    dest = data / "review"
    ok("show", path, "--extract-all", "--dest", dest)
    assert not (dest / "held.py").exists()
    assert (dest / "report.md").read_text() == "synthetic delivery"
    assert command("show", path, "--extract-all", "--dest", dest).returncode != 0
    assert (
        command(
            "show",
            path,
            "--extract",
            "held.py",
            "--approve-sha256",
            "0" * 64,
            "--dest",
            dest,
        ).returncode
        != 0
    )
    assert not (dest / "held.py").exists()
    before = path.read_bytes()
    run_id = "a" * 32
    rows = cli["ingest"](cell, cli["parse"](args), [], live="out")
    sealed = cli["private_package"](cell, dict(generation="b" * 32), rows, run_id)
    cli["publish_private"](cell, run_id, sealed)
    private = cell / "export" / ("private-" + run_id + ".db.enc")
    import cell_export

    export_args = cli["parse"](["export", "example", "--private", run_id, "operator"])
    packet = cli["review_output"](
        cell, dict(schema=3, generation="b" * 32), export_args, 0
    )
    sid, tree = cell_export.unpack(packet, run_id)
    assert tree == {"report.md": b"synthetic delivery", "held.py": b"print(1)"}
    assert private.read_bytes() == sealed and b"synthetic delivery" not in sealed
    assert ok("show", private, "--cat", "report.md") == b"synthetic delivery"
    for table in ("--audit", "--trace"):
        assert json.loads(ok("show", private, table, "--json")) == []
    assert path.read_bytes() == before
    assert not list(data.rglob("*.db"))
    (out / "report.md").write_text("example_marker")
    assert command(*args).returncode != 0
    assert path.read_bytes() == before
    print(
        "sandboxed export, authentication, read, extraction, overwrite refusal and failed publication passed"
    )

"""Synthetic outboxes only. No real workspace, credentials or VM."""

import contextlib
import io
from pathlib import Path
import runpy
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import cell_export as ex
import cell_store
import cell_transcript

ROOT = Path(__file__).resolve().parents[1]

cli = runpy.run_path(str(ROOT / "bin/cell"))
SID = "a" * 32


def rows(items):
    for path, data in items:
        yield (
            path,
            "dir" if data is None else "file",
            0o777,
            len(data or b""),
            0,
            "",
            None if data is None else ex.SHA(data),
            None,
            data,
        )


def parse(*args):
    return cli["parse"](["export", "pilot", *args])


class Export(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.dest = self.root / "new"
        self.files = {
            "chart": None,
            "chart/.hidden": b"abc",
            "empty": None,
            "chart/二.foo": b"\x00\xff",
            "z": b"",
        }
        self.raw = ex.packet(SID, rows(self.files.items()))
        self.tree = ex.unpack(self.raw, SID)[1]

    def test_parser(self):
        self.assertEqual(parse("-w", "notes", "--list").workspace, "notes")
        self.assertEqual(parse("chart/", "--yes", "dest").paths, ["chart/", "dest"])
        self.assertEqual(parse("--private", SID, "dest").private, SID)
        self.assertEqual(cli["parse"](["data", "export", "pilot"]).cmd, "export")
        for args in (
            (),
            ("a", "b", "c"),
            ("--list", "a"),
            ("--list", "--yes"),
            ("-w", "x", "-w", "y", "a"),
            ("--private", SID, "-w", "x", "a"),
            ("--session", "bad", "d"),
        ):
            with self.subTest(args=args), self.assertRaises(ValueError):
                parse(*args)

    def test_recursive_private_modes(self):
        ex.publish(self.dest, self.tree)
        for path, data in {"": None, **self.files}.items():
            saved = self.dest / path
            self.assertEqual(
                saved.stat().st_mode & 0o777, 0o700 if data is None else 0o600
            )
            if data is not None:
                self.assertEqual(saved.read_bytes(), data)
            if sys.platform == "darwin":
                self.assertTrue(
                    subprocess.check_output(
                        ["/usr/bin/xattr", "-p", "com.apple.quarantine", saved]
                    ).startswith(b"0081;")
                )
        self.assertEqual(list(self.root.iterdir()), [self.dest])

    def test_subtree_and_file(self):
        ex.publish(self.dest, ex.selection(self.tree, "chart/"))
        self.assertEqual({p.name for p in self.dest.iterdir()}, {".hidden", "二.foo"})
        one = self.root / "one"
        ex.publish(one, ex.selection(self.tree, "chart/二.foo"))
        self.assertEqual(one.read_bytes(), b"\x00\xff")
        with self.assertRaises(ValueError):
            ex.publish(str(self.root / "file") + "/", ex.selection(self.tree, "z"))
        for name in ("missing", "z/", "../file", "/", "chart//", "Chart"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                ex.selection(self.tree, name)

    def test_no_merge_links_or_parent_traversal(self):
        self.dest.mkdir()
        link = self.root / "link"
        link.symlink_to(self.dest)
        for dest in (link, link / "new", self.dest, self.dest / ".." / "new2"):
            with self.subTest(dest=dest), self.assertRaises((OSError, ValueError)):
                ex.publish(dest, self.tree)
        self.assertFalse(list(self.dest.iterdir()))
        with self.assertRaises(ValueError):
            ex.publish(self.root / "other", {"../foreign": b"bad"})

    def test_exclusive_publish_race(self):
        commit = ex.commit

        def race(*args, **kw):
            self.dest.mkdir()
            return commit(*args, **kw)

        with (
            patch.object(ex, "commit", side_effect=race),
            self.assertRaises(FileExistsError),
        ):
            ex.publish(self.dest, self.tree)
        self.assertEqual(list(self.root.iterdir()), [self.dest])
        self.assertFalse(list(self.dest.iterdir()))

    def test_signal_cleans_up_partial_output(self):
        old = signal.getsignal(signal.SIGTERM)

        def interrupt(*args, **kw):
            signal.raise_signal(signal.SIGTERM)

        with (
            patch.object(ex, "commit", side_effect=interrupt),
            self.assertRaises(SystemExit),
        ):
            ex.publish(self.dest, self.tree)
        self.assertEqual(signal.getsignal(signal.SIGTERM), old)
        self.assertFalse(list(self.root.iterdir()))

    def test_wire_and_names(self):
        for bad in (self.raw[:-1], self.raw + b"x", b"", self.raw[:32] + self.raw[35:]):
            with self.assertRaises(ValueError):
                ex.unpack(bad)
        with self.assertRaises(ValueError):
            ex.unpack(self.raw, "b" * 32)
        for paths in (
            ["../x"],
            ["/a"],
            ["a/b"],
            ["a", "a/b"],
            ["a", "A"],
            ["é", "e\u0301"],
            ["x\nfoo"],
            ["."],
        ):
            with self.subTest(paths=paths), self.assertRaises(ValueError):
                ex.unpack(ex.packet(SID, rows((name, b"x") for name in paths)))
        for index, bad in (
            (1, "socket"),
            (1, "symlink"),
            (6, "bad"),
            (7, "target"),
            (3, 33),
        ):
            row = list(next(rows([("one", b"x")])))
            row[index] = bad
            with self.assertRaises(ValueError):
                ex.packet(SID, [row])

    def test_private_reader_binds_package_to_generation_cell_and_session(self):
        db, _ = cell_store.database(
            list(rows(self.files.items())),
            "pilot",
            "default",
            extra=dict(scope="deliverables", session=SID, generation="c" * 32),
        )
        for name, sid, gen in (
            ("pilot", SID, "c" * 32),
            ("pilot", SID, "d" * 32),
            ("pilot", "e" * 32, "c" * 32),
            ("other", SID, "c" * 32),
        ):
            proc = subprocess.run(
                [
                    sys.executable,
                    "-IB",
                    ROOT / "bin/cell_reader.py",
                    "outbox",
                    "--session",
                    sid,
                    "--generation",
                    gen,
                    "--cell",
                    name,
                ],
                input=db,
                capture_output=True,
            )
            if (name, sid, gen) == ("pilot", SID, "c" * 32):
                self.assertEqual(proc.returncode, 0, proc.stderr)
                self.assertEqual(ex.unpack(proc.stdout, SID)[1], self.files)
            else:
                self.assertNotEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout, b"")

    def test_confirmation_and_service_scope(self):
        self.enterContext(patch.object(ex.resource, "setrlimit"))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        service = self.enterContext(
            patch.object(
                ex.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, self.raw),
            )
        )
        terminal = self.enterContext(patch.object(cell_transcript, "require_terminal"))
        ask = self.enterContext(patch("cell_prompt.ask", return_value=""))
        args = parse("chart/.hidden", str(self.dest))
        with self.assertRaises(SystemExit):
            ex.operator(["service"], args, b"keys")
        terminal.assert_called_once()
        ask.assert_called_once()
        self.assertFalse(self.dest.exists())
        self.assertEqual(
            service.call_args.args[0],
            ["service", "--workspace-pipe", "export", "pilot", "operator"],
        )
        self.assertEqual(service.call_args.kwargs["input"], b"keys")
        ex.operator(["service"], parse("--yes", "chart/.hidden", str(self.dest)), None)
        ask.assert_called_once()
        self.assertEqual(self.dest.read_bytes(), b"abc")
        with contextlib.redirect_stdout(io.StringIO()) as out:
            ex.operator(["service"], parse("--list"), None)
        self.assertIn("chart/.hidden", out.getvalue())
        self.assertNotIn("abc", out.getvalue())

"""Read-only host shares. Synthetic files, no VM or credentials."""

import io
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
lib = cli["cell_mounts"]
import cell_directory as directory  # noqa: E402


class Mounts(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.source = self.home / "Knowledge Library" / "published"
        self.source.mkdir(parents=True)
        self.file = self.source / "one"
        self.file.write_text("fixture")
        self.uid = os.getuid()
        self.identity = lib.directory_id(self.source, self.home, self.uid)
        self.mount = lib.Mount("books", self.source)
        self.share = lib.Shares((self.mount,), self.home, self.uid, (self.identity,))

    def test_constrained_root_and_renames(self):
        self.share.check()
        for name in ("..", "${HOME}", "{{.Home}}", 'quote"', "a\nb", "test|x", "a:b"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                lib.directory_id(self.source / name, self.home, self.uid)
        for path in (self.home, self.home.parent, Path("relative")):
            with self.assertRaises(ValueError):
                lib.directory_id(path, self.home, self.uid)
        self.source.rename(self.home / "old")
        self.source.symlink_to(self.home / "old")
        with self.assertRaises(ValueError):
            self.share.check()
        self.source.unlink()
        self.source.mkdir()
        with self.assertRaisesRegex(ValueError, "changed"):
            self.share.check()

    def test_moved_mount_and_denied_parent_have_distinct_private_diagnostics(self):
        self.source.parent.rename(self.home / "moved")
        with self.assertRaisesRegex(ValueError, "books.*does not exist") as missing:
            self.share.check()
        self.assertNotIn("Knowledge Library", str(missing.exception))
        with patch.object(Path, "lstat", side_effect=PermissionError(str(self.source))):
            with self.assertRaisesRegex(ValueError, "cannot traverse.*books") as denied:
                self.share.check()
        self.assertNotIn("Knowledge Library", str(denied.exception))

    def test_distinguish_missing_source_from_disappearing_entry(self):
        mount = lib.Mount("books", Path("/Users/fixture/library/published"))
        with (
            patch.object(sys, "platform", "darwin"),
            patch.dict(os.environ, CELL_OPERATOR="fixture"),
            patch.object(
                lib.pwd,
                "getpwnam",
                return_value=SimpleNamespace(pw_dir="/Users/fixture", pw_uid=501),
            ),
            patch.object(os, "geteuid", return_value=502),
            patch.object(
                lib, "directory_id", side_effect=FileNotFoundError("private")
            ) as identify,
            patch.object(
                lib, "inspect_tree", side_effect=FileNotFoundError("private")
            ) as inspect,
            patch.object(Path, "stat", return_value=self.home.stat()),
        ):
            with self.assertRaisesRegex(ValueError, "books.*does not exist"):
                lib.authorize((mount,))
            inspect.assert_not_called()
            identify.side_effect = None
            identify.return_value = (1, 2)
            with self.assertRaisesRegex(ValueError, "entry disappeared") as changed:
                lib.authorize((mount,))
            self.assertNotIn("private", str(changed.exception))

    def test_metadata_only_and_unsafe_entries_rejected(self):
        def scan():
            lib.inspect_tree(self.source, self.uid, self.identity[0])

        with patch("builtins.open", side_effect=AssertionError):
            scan()
        extra = self.source / ".extra"
        for make in (
            lambda: extra.symlink_to(self.home),
            lambda: os.link(self.file, extra),
            lambda: os.mkfifo(extra),
        ):
            make()
            with self.assertRaises(ValueError):
                scan()
            extra.unlink()
        self.file.chmod(0o666)
        with self.assertRaises(ValueError):
            scan()
        self.source.chmod(0o777)
        with self.assertRaises(ValueError):
            self.share.check()

    def test_effective_mount_is_exact_and_platform_specific(self):
        mount = dict(
            location=str(self.source), mountPoint=self.mount.guest, writable=False
        )
        conf = dict(vmType="vz", mountType="virtiofs", mounts=[mount])
        self.assertTrue(self.share.matches(conf, "darwin"))
        self.assertFalse(self.share.matches(conf, "linux"))
        for bad in (
            dict(vmType="qemu"),
            dict(mountType="reverse-sshfs"),
            dict(mountInotify=True),
            dict(mounts=[]),
            dict(mounts=[mount, mount]),
            dict(mounts=[dict(mount, writable=True)]),
            dict(mounts=[dict(mount, writable=0)]),
            dict(mounts=[dict(mount, location=str(self.home))]),
            dict(mounts=[dict(mount, mountPoint="/input")]),
        ):
            self.assertFalse(self.share.matches(dict(conf, **bad), "darwin"))

    def test_multiple_effective_mounts_must_match_exactly(self):
        other = lib.Mount("papers", self.home / "papers")
        other.source.mkdir()
        shares = lib.Shares(
            (self.mount, other),
            self.home,
            self.uid,
            (self.identity, lib.directory_id(other.source, self.home, self.uid)),
        )
        a, b = [
            dict(location=str(m.source), mountPoint=m.guest, writable=False)
            for m in shares.mounts
        ]
        conf = dict(vmType="vz", mountType="virtiofs")
        self.assertTrue(shares.matches(dict(conf, mounts=[b, a]), "darwin"))
        for bad in (
            [a, a],
            [a, dict(b, writable=True)],
            [a, dict(b, location=str(self.source))],
            [a, dict(b, mountPoint="/mnt/unexpected")],
            [a],
        ):
            self.assertFalse(shares.matches(dict(conf, mounts=bad), "darwin"))
        other.source.rename(self.home / "moved")
        other.source.mkdir()
        with self.assertRaisesRegex(ValueError, "changed"):
            shares.check()

    def test_cli_and_platform_gate(self):
        opts = ["folio", "--mount", str(self.source)]
        with (
            patch.object(sys, "platform", "linux"),
            self.assertRaisesRegex(ValueError, "macOS VZ"),
        ):
            cli["parse"](["run", *opts])
        with patch.object(sys, "platform", "darwin"):
            for cmd in ("run", "test-egress"):
                arg = cli["parse"]([cmd, *opts])
                self.assertEqual(arg.mounts[0], lib.Mount("published", self.source))
            with self.assertRaises(ValueError):
                cli["parse"](["run", *opts, "--keep-warm"])
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                cli["parse"](["run", "folio", "--library", str(self.source)])
            a = cli["parse"](["run", *opts, "--incognito", "--prompt-stdin"])
            self.assertEqual(a.cmd, "run")
            self.assertEqual(a.policy.mode, "incognito")
            self.assertEqual(cli["parse"](["run", *opts]).cmd, "open")

    def test_operator_normalizes_before_sudo(self):
        with (
            patch.object(sys, "platform", "darwin"),
            patch.dict(os.environ, CELL_OPERATOR="", HOME=str(self.home)),
        ):
            argv = [
                "run",
                "folio",
                "--mount=books=~/Books:ro",
                "-m",
                ".",
                "--prompt",
                "read -m .",
            ]
            a = cli["parse"](argv)
            self.assertEqual(
                a.mounts,
                (
                    lib.Mount("books", self.home / "Books"),
                    lib.Mount(Path.cwd().name, Path.cwd()),
                ),
            )
            forwarded = lib.forward(argv, a.mounts)
            self.assertEqual(forwarded[-1], argv[-1])
            with patch.dict(
                os.environ, CELL_OPERATOR="operator", HOME="/opt/cell/home"
            ):
                self.assertEqual(cli["parse"](forwarded).mounts, a.mounts)
                with self.assertRaisesRegex(ValueError, "absolute"):
                    cli["parse"](argv)

    def test_reject_conflicts_and_unsupported_modes(self):
        with patch.object(sys, "platform", "darwin"):
            for args in (
                ["/a:rw"],
                ["/a:cow"],
                ["/a:ro:rw"],
                ["/a:"],
                ["a="],
                ["=/a"],
                ["../dest=/a"],
                ["secret;id=/a"],
                ["/a", "b=/a"],
                ["/a", "/a/b"],
                ["/a/b", "/a"],
                ["/one/books", "/two/Books"],
                ["a=/a", "a=/b"],
            ):
                with self.subTest(args=args), self.assertRaises(ValueError):
                    lib.parse(args)

    def test_snapshot_and_forward_each_mount(self):
        folder = self.home / "input"
        folder.mkdir()
        (folder / "x").write_bytes(b"ok")
        other = self.home / "second"
        other.mkdir()
        with patch.object(sys, "platform", "darwin"):
            args = cli["parse"](
                [
                    "run",
                    "folio",
                    "-t",
                    "folio",
                    "--mount",
                    self.mount.spec,
                    "-m",
                    str(other),
                    "--input",
                    str(folder),
                ]
            )
        with (
            patch.object(
                directory.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 1),
            ) as call,
            patch("sys.stderr", io.StringIO()),
        ):
            directory.directory_session("cell", "/opt/cell/bin/launch", args)
            argv = call.call_args.args[0]
            self.assertEqual(
                [argv[i + 1] for i, a in enumerate(argv) if a == "--mount"],
                [self.mount.spec, f"second={other}"],
            )
            self.assertEqual(argv[argv.index("--template") + 1], "folio")
            self.assertIn("--directory-stdin", argv)
            call.assert_called_once()

    def test_only_the_worker_gets_the_bind(self):
        runner = runpy.run_path(str(ROOT / "templates/runner.py"))
        env = runner["command"].__globals__
        for enabled in (False, True):
            with patch.dict(env, MOUNTS=self.share.bindings if enabled else ()):
                for mode in ("work", "tools", "test"):
                    cmd = runner["command"](1000, 1000, mode, [], "/out")
                    if enabled and mode == "tools":
                        pos = cmd.index("/mnt/books")
                        self.assertEqual(
                            cmd[pos - 2 : pos], ["--ro-bind", self.mount.guest]
                        )
                    else:
                        self.assertNotIn("/mnt/books", cmd)
                        self.assertNotIn(self.mount.guest, cmd)
        script = cli["guest_checks"](True, folio=True, bindings=self.share.bindings)
        self.assertNotIn(str(self.source).encode(), script)
        self.assertNotEqual(script, cli["guest_checks"](True, folio=True))
        subprocess.run(["bash", "-n"], input=script, check=True)

    def test_worker_verifies_its_own_mount_flags(self):
        worker = runpy.run_path(str(ROOT / "templates/tool_worker.py"))
        with (
            patch.object(os, "ST_RDONLY", 1, create=True),
            patch.object(os, "ST_NOSUID", 2, create=True),
            patch.object(os, "ST_NODEV", 4, create=True),
            patch.object(os, "ST_NOEXEC", 8, create=True),
            patch.object(os, "statvfs") as statvfs,
            patch.object(os, "access", return_value=False) as access,
            patch.object(os, "scandir") as listing,
            patch.object(os, "listdir", return_value=["books"]) as names,
        ):
            for missing in (1, 2, 4, 8):
                statvfs.return_value.f_flag = 15 ^ missing
                with self.assertRaises(RuntimeError):
                    worker["check_mounts"](["/mnt/books"])
            statvfs.return_value.f_flag = 15
            worker["check_mounts"](["/mnt/books"])
            listing.assert_called_once_with("/mnt/books")
            names.return_value = ["books", "other"]
            with self.assertRaisesRegex(RuntimeError, "mount set"):
                worker["check_mounts"](["/mnt/books"])
            names.return_value = ["books"]
            access.return_value = True
            with self.assertRaises(RuntimeError):
                worker["check_mounts"](["/mnt/books"])
            with (
                patch("os.path.lexists", return_value=True),
                self.assertRaises(RuntimeError),
            ):
                worker["check_mounts"]([])

    def test_guest_rejects_missing_extra_or_writable_mount(self):
        script = (ROOT / "templates/cell-check").read_text()
        section = script[
            script.index("stage mounts") : script.index("test ! -S /run/containerd")
        ]
        harness = """set -euo pipefail
stage() { :; }
findmnt() {
  case "$*" in
    *FSTYPE*) echo "$SHARES" ;;
    *VFS-OPTIONS*) echo "$FLAGS" ;;
    *) echo "${!#}" ;;
  esac
}
mount() { [[ $* == '-o remount,bind,ro,nosuid,nodev,noexec /mnt/cell-'* ]]; }
runuser() { :; }
"""
        one = "virtiofs /mnt/cell-books"
        two = "virtiofs /mnt/cell-papers"
        for enabled, shares, flags, success in (
            (True, one, "ro,nosuid,nodev,noexec", True),
            (2, two + "\n" + one, "ro,nosuid,nodev,noexec", True),
            (2, one + "\n" + one, "ro,nosuid,nodev,noexec", False),
            (2, one, "ro,nosuid,nodev,noexec", False),
            (True, one, "rw,nosuid,nodev,noexec", False),
            (True, one, "ro,nosuid,nodev", False),
            (True, one + "\n9p /other", "ro,nosuid,nodev,noexec", False),
            (True, "", "", False),
            (False, one, "", False),
            (False, "tmpfs /run", "", True),
        ):
            result = subprocess.run(
                [
                    "bash",
                    "-s",
                    "--",
                    "5000",
                    *["/mnt/cell-books", "/mnt/cell-papers"][: int(enabled)],
                ],
                input=harness + section,
                text=True,
                env=dict(os.environ, SHARES=shares, FLAGS=flags),
            )
            self.assertEqual(result.returncode == 0, success, (enabled, shares, flags))

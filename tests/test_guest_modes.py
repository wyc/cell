"""Guest-side protocol fixtures. No VM, root privileges or persistent inputs."""

import asyncio
import contextlib
import hashlib
import io
import json
import os
import runpy
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]
archive = runpy.run_path(str(ROOT / "bin/cell_store.py"))["archive"]
PRIVATE_TASK = ["run", "Read /input/request.txt and carry out the request."]


def frame(name, data=b""):
    size = None if data is None else len(data)
    digest = None if data is None else hashlib.sha256(data).hexdigest()
    return io.BytesIO(json.dumps([name, size, digest]).encode() + b"\n" + (data or b""))


def history_stream(data):
    return io.BytesIO(hashlib.sha256(data).hexdigest().encode("ascii") + data)


class Guest(unittest.TestCase):
    def test_inference_probe_checks_both_replies_and_uses_no_files(self):
        probe = self.env["probe_inference"]
        first = b'{"choices":[{"message":{"content":"first marker"}}]}'
        second = b'data: {"choices":[{"delta":{"content":"second marker"}}]}\n\ndata: [DONE]\n\n'
        for reply, valid in (
            ((b"S", second), True),
            ((b"V", b""), False),
            (
                (
                    b"S",
                    second.replace(b"data: [DONE]", b"data: invalid\n\ndata: [DONE]"),
                ),
                False,
            ),
            ((b"S", second.split(b"data: [DONE]")[0]), False),
            ((b"S", b"data: [DONE]\n\n"), False),
        ):
            send = AsyncMock(side_effect=[(b"R", b""), (b"J", first), reply])
            with contextlib.redirect_stdout(io.StringIO()) as visible:
                if valid:
                    asyncio.run(probe(send))
                else:
                    with self.assertRaises(ValueError):
                        asyncio.run(probe(send))
            self.assertNotIn("marker", visible.getvalue())
            start, one, two = send.await_args_list
            self.assertEqual(start.args, (None,))
            self.assertFalse(json.loads(one.args[0])["stream"])
            followup = json.loads(two.args[0])
            self.assertTrue(followup["stream"])
            self.assertEqual(
                followup["messages"][1],
                {"role": "assistant", "content": "first marker"},
            )
            self.assertNotIn("tools", followup)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.work = root / "workspace"
        self.disk = root / "deliveries"
        self.disk.mkdir()
        ca = root / "certs"
        ca.write_text("system")
        self.agent = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        runner = runpy.run_path(str(ROOT / "templates/runner.py"))
        self.env = runner["prepare"].__globals__
        self.env.update(WORK=self.work, BUNDLE=ca, DELIVERIES=self.disk)
        self.config = dict(
            port=4400,
            token="a" * 64,
            ca="ca",
            session=None,
            mode="incognito",
            chat=False,
        )

    def prepare(self, mode="incognito", chat=False):
        if mode in {"resume", "fresh"}:
            self.config["session"] = "f" * 32
        self.config.update(mode=mode, chat=chat)
        self.env["prepare"](self.agent, self.config)

    def stage(self, action, stream):
        self.env["stage"](self.agent, action, stream)

    def test_live_collection_requires_permission_and_stable_ordinary_files(self):
        self.prepare()
        capture = self.env["autosave"]
        self.env["drop_privileges"] = Mock()
        with self.assertRaisesRegex(ValueError, "not permitted"):
            capture(self.agent, "work", None, io.BytesIO())
        (self.work / "autosave").touch()
        with self.assertRaisesRegex(ValueError, "not permitted"):
            capture(self.agent, "input", None, io.BytesIO())
        root = self.work / "work"
        (root / "notes").mkdir()
        original = root / "notes/a.txt"
        original.write_bytes(b"original")
        buf = io.BytesIO()
        capture(self.agent, "work", None, buf)
        original.write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "changed"):
            capture(self.agent, "work", buf.getvalue().decode(), io.BytesIO())
        status = self.env["autosave_status"]
        codes = self.env["PATHS"]["SAVE_CODES"]
        self.assertEqual(
            status(self.agent, "work", buf.getvalue().decode(), io.BytesIO()),
            codes["changed"],
        )
        link = root / "link"
        for create in (link.symlink_to, link.hardlink_to):
            create(original)
            with self.assertRaisesRegex(ValueError, "unsupported"):
                capture(self.agent, "work", None, io.BytesIO())
            self.assertEqual(
                status(self.agent, "work", None, io.BytesIO()), codes["unsupported"]
            )
            link.unlink()
        for key, reason in (("MAX_PATHS", "path_limit"), ("MAX_FILE", "size_limit")):
            with patch.dict(self.env["PATHS"], {key: 1}):
                self.assertEqual(
                    status(self.agent, "work", None, io.BytesIO()), codes[reason]
                )
        self.assertEqual(status(self.agent, "work", None, io.BytesIO()), 0)

    def test_invalid_config_before_creation(self):
        for change in [
            {"mode": "private"},
            {"session": "f" * 32},
            {"chat": True},
            {"mode": "resume"},
            {"mode": "fresh", "chat": True, "session": "f" * 32},
            {"mode": "test", "session": "a" * 32},
            {"chat": 1},
            {"extra": "unused"},
        ]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.env["prepare"](self.agent, self.config | change)
        for key in self.config:
            other = self.config.copy()
            del other[key]
            with self.subTest(missing=key), self.assertRaises(ValueError):
                self.env["prepare"](self.agent, other)
        self.assertFalse(self.work.exists())

    def test_requested_reports_are_in_controller_instructions(self):
        base = self.work.parent / "base.md"
        base.write_text("Trusted defaults")
        self.env["INSTRUCTIONS"] = base
        self.config["reports"] = ["review.md", "coverage.txt"]
        self.prepare()
        notes = self.work / "AGENTS.md"
        self.assertEqual(base.read_text(), "Trusted defaults")
        self.assertEqual(notes.stat().st_mode & 0o777, 0o444)
        for text in ("Trusted defaults", "UTF-8", "non-executable", "8 MiB", "32 MiB"):
            self.assertIn(text, notes.read_text())
        for name in self.config["reports"]:
            self.assertIn("/home/agent/out/" + name, notes.read_text())
        command = self.env["command"](1010, 1010, "work", [], self.work / "out")
        pos = command.index(str(notes))
        self.assertEqual(command[pos - 1], "--ro-bind")
        self.assertEqual(command[pos + 1], "/home/agent/AGENTS.md")
        self.assertIn("/run/reports", command)
        helper = self.work / "reports"
        self.assertEqual(helper.stat().st_mode & 0o777, 0o555)
        self.assertIn("review.md coverage.txt", helper.read_text())
        worker = self.env["command"](1000, 1000, "tools", [], self.work / "out")
        self.assertNotIn("/run/reports", worker)
        for bad in (["../escape.md"], ["ok.md\ninstructions"], ["*.md"]):
            with self.assertRaises(ValueError):
                self.env["validate_config"](self.config | {"reports": bad})

    def test_report_status_never_displays_untrusted_output(self):
        status = runpy.run_path(str(ROOT / "templates/tool_mcp.py"))["report_status"]
        with (
            patch.dict(
                status.__globals__,
                call=Mock(
                    return_value={
                        "isError": False,
                        "content": [{"text": "3456\nmissing\n"}],
                    }
                ),
            ),
            contextlib.redirect_stdout(io.StringIO()) as out,
        ):
            status(["review.md", "other.txt"])
            self.assertEqual(
                out.getvalue(), "review.md  3456 bytes\nother.txt  missing\n"
            )
        with patch.dict(
            status.__globals__,
            call=Mock(
                return_value={
                    "isError": False,
                    "content": [{"text": "\x1b[2J"}],
                }
            ),
        ):
            with self.assertRaises(ValueError):
                status(["review.md"])
            with self.assertRaises(ValueError):
                status(["$(whoami).md"])

    def test_private_stage(self):
        (self.disk / "prior").mkdir()
        self.prepare()
        self.assertFalse((self.work / "AGENTS.md").exists())
        self.stage("receive", frame("request.txt", b"private"))
        self.assertEqual((self.work / "input/request.txt").read_bytes(), b"private")
        self.assertEqual(list(self.disk.iterdir()), [self.disk / "prior"])
        self.assertEqual(list((self.work / "out").iterdir()), [])
        self.assertEqual(list((self.work / "work").iterdir()), [])
        with self.assertRaises(ValueError):
            self.stage("restore", frame("notes", b"old"))
        with self.assertRaises(ValueError):
            self.stage("history", history_stream(b"old"))
        (self.work / "access").unlink()
        with self.assertRaises(FileNotFoundError):
            self.stage("receive", frame("late"))

    def test_snapshot_rejects_invalid_records(self):
        self.prepare()
        for raw in (
            b"",
            b"\x01",
            b"\x00\x04" + bytes(4) + b"../x",
            b"\x00\x02" + bytes(4) + b"/x",
            b"\x00\x01" + (1).to_bytes(4, "big") + b"x",
            b"\x00\x01" + (2**30).to_bytes(4, "big") + b"x",
            b"\x00\x01" + (2).to_bytes(4, "big") + b"x\0",
        ):
            with self.subTest(record=raw), self.assertRaises(ValueError):
                self.stage("snapshot", frame("snapshot.bin", raw))
            self.assertFalse(list((self.work / "input").iterdir()))
            (self.work / "snapshot/snapshot.bin").unlink()
            (self.work / "snapshot").rmdir()

    def test_snapshot_in_saved_workspace(self):
        self.prepare("fresh")
        self.stage("snapshot", frame("snapshot.bin", b"\x00\x01" + bytes(4) + b"x"))
        self.assertEqual((self.work / "input/x").read_bytes(), b"")

    def test_snapshot_refused_in_test_mode(self):
        self.prepare("test")
        with self.assertRaises(ValueError):
            self.stage("snapshot", frame("snapshot.bin", b"source"))
        self.assertFalse((self.work / "snapshot").exists())

    def test_private_argv(self):
        for args in ([], PRIVATE_TASK):
            self.env["check_command"](self.config, "work", args)
        for mode, args in [
            ("test", []),
            ("probe", ["input"]),
            ("work", ["run", "secret"]),
            ("work", ["--continue"]),
            ("work", [*PRIVATE_TASK, "extra"]),
        ]:
            with self.assertRaises(ValueError):
                self.env["check_command"](self.config, mode, args)
        self.env["check_command"](self.config, "probe", [])
        with self.assertRaises(ValueError):
            self.env["check_command"](
                dict(self.config, mode="resume", session="a" * 32), "probe", []
            )

    def test_guest_setup(self):
        scripts = ROOT / "templates"
        provision = (scripts / "provision.sh").read_text()
        verify = (scripts / "cell-verify").read_text()
        self.assertIn("systemctl enable dnsmasq nftables", provision)
        self.assertNotIn("restart dnsmasq nftables", provision)
        self.assertNotIn("touch /etc/cell-isolated", provision)
        self.assertIn("cell-verify", provision)
        self.assertLess(verify.index('policy="drop"'), verify.index("workspace verify"))
        self.assertLess(
            verify.index("workspace verify"), verify.index("touch /etc/cell-isolated")
        )
        check = (scripts / "cell-check").read_text()
        for required in (
            "work_paths.py",
            "swapoff -a",
            "kernel.core_pattern=/dev/null",
            "kernel.core_uses_pid=0",
            "/home/agent/work",
            "/history",
            "untrusted",
        ):
            self.assertIn(required, provision)
        for script in (provision, check):
            self.assertIn("!log_input", script)
            self.assertIn("!log_output", script)
            self.assertIn("!log_subcmds", script)
        for script in (verify, check):
            self.assertIn("/etc/cell-workspace-v3", script)
        self.assertIn("/proc/swaps", check)
        startup = (scripts / "cell-session").read_text()
        for required in (
            "ulimit -c",
            "/history",
            "/home/agent/work",
            "/home/agent/out",
            "tmpfs",
        ):
            self.assertIn(required, startup)

    def test_limits(self):
        self.prepare()
        for current in ([10000, 0], [1, 512 * 1024**2]):
            (self.work / "input.limits").write_text(json.dumps(current))
            with self.assertRaises(ValueError):
                self.stage("receive", frame("too-large", b"x"))
        self.assertFalse((self.work / "input/too-large").exists())

    def test_invalid_frame(self):
        self.prepare()
        self.stage("receive", frame("Note"))
        header = frame("x", b"x").readline()
        for stream in [
            frame("note"),
            frame("Note"),
            frame("dir/file"),
            frame("bad", None),
            frame(".canary"),
            frame("a:b"),
            frame("a\\b"),
            io.BytesIO(header.replace(b", 1,", b", true,") + b"x"),
            io.BytesIO(header.rstrip()),
            io.BytesIO(header),
            io.BytesIO(header + b"xy"),
            io.BytesIO(header.replace(b", 1,", b", 268435457,")),
            io.BytesIO(b'["x",1]\nx'),
            io.BytesIO(b'["x",1,null]\nx'),
            io.BytesIO(header + b"y"),
        ]:
            with self.subTest(frame=stream.getvalue()), self.assertRaises(ValueError):
                self.stage("receive", stream)
        self.assertEqual([p.name for p in (self.work / "input").iterdir()], ["Note"])

    def test_bad_restore_digest(self):
        self.prepare("fresh")
        file = frame("file", b"valid")
        with self.assertRaises(ValueError):
            self.stage("restore", io.BytesIO(file.readline() + b"other"))
        with self.assertRaises(ValueError):
            self.stage("restore", io.BytesIO(b'["dir", null, "unused"]\n'))
        self.assertEqual(list((self.work / "work").iterdir()), [])

    def test_batch_files_and_rejections(self):
        self.prepare("fresh")
        transfer = runpy.run_path(str(ROOT / "bin/cell"))["transfer"]
        calls = []

        def dispatch(cell, sudo, command, kind, *, input, stdout):
            calls.append(kind)
            self.stage(kind, io.BytesIO(input))

        data = {str(i): b"abc\0\n" for i in range(500)}
        with patch.dict(transfer.__globals__, guest=dispatch):
            transfer(self.disk, "restore", data, [])
        self.assertEqual(calls, ["restore-batch"])
        self.assertEqual(
            json.loads((self.work / "work.limits").read_text()), [500, 2500]
        )
        self.assertEqual((self.work / "work/499").read_bytes(), data["499"])
        for body in [
            b"1\n" + frame("499").getvalue(),
            b"2\n" + frame("a").getvalue() + frame("A").getvalue(),
            b"2\n" + frame("b").getvalue(),
            b"1\n" + frame("c").getvalue() + b"more",
            b"0\n",
            b"10001\n",
            b"1\n" + frame("f", b"abc").getvalue()[:-1] + b"x",
        ]:
            with self.assertRaises(ValueError):
                self.stage("restore-batch", io.BytesIO(body))

    def test_private_worker_has_no_access_to_chat_or_restore(self):
        config = dict(mode="exec", session=None)
        self.env["prepare"](self.agent, config)
        for action in ("history", "restore", "restore-batch", "open-transcript"):
            with self.assertRaises(ValueError):
                self.stage(action, frame("file", b"data"))
        with patch.dict(self.env, spawn=MagicMock()) as env, patch("os.umask"):
            env["spawn"].return_value.__enter__.return_value.wait.return_value = 39
            env["direct_worker"](self.agent, "exec")
        self.assertEqual((self.work / "status").read_text(), "39")
        self.assertFalse((self.work / "autosave").exists())
        self.assertFalse((self.work / "access").exists())
        self.assertEqual((self.work / "complete").read_text(), "")

    def test_host_frames(self):
        self.prepare("fresh")
        transfer = runpy.run_path(str(ROOT / "bin/cell"))["transfer"]

        def dispatch(cell, sudo, command, kind, *, input, stdout):
            self.assertEqual((sudo, command), ("sudo", "/usr/local/sbin/workspace"))
            self.stage(kind, io.BytesIO(input))

        with patch.dict(transfer.__globals__, guest=dispatch):
            transfer(self.disk, "receive", {"report": b"input"}, [])
            transfer(self.disk, "restore", {"dir/file": b"work", "dir": None}, [])
        self.assertEqual((self.work / "input/report").read_bytes(), b"input")
        self.assertEqual((self.work / "work/dir/file").read_bytes(), b"work")

    def test_fresh_files_only(self):
        self.prepare("fresh")
        self.stage("restore", frame("data", None))
        self.stage("restore", frame("data/file", b"project"))
        entry = self.work / "work/data/file"
        self.assertEqual(entry.read_bytes(), b"project")
        self.assertEqual(entry.stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.disk / ("f" * 32)).exists())
        self.assertTrue((self.work / "out").is_dir())
        with self.assertRaises(ValueError):
            self.stage("history", history_stream(b"other"))
        (self.work / "work/link").symlink_to(self.disk)
        for name in [
            "Data",
            "data/File",
            "missing/child",
            "link/escaped",
            "../evil",
            "data/../bad",
            "/evil",
            "AGENTS.md",
            "data/Agents.MD",
            "opencode.jsonc",
            ".opencode/plugins/start.js",
            "package.json",
            "data/.env",
            ".bashrc",
        ]:
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.stage("restore", frame(name, b"x"))
        with self.assertRaises(ValueError):
            self.stage("restore", frame("innocent", b"#!/bin/sh"))
        self.assertFalse((self.disk / "escaped").exists())

    def test_selected_history_only(self):
        self.prepare("resume", chat=True)
        with self.assertRaises(ValueError):
            self.stage("history", history_stream(b"x" * (4 * 1024**2 + 1)))
        with self.assertRaises(ValueError):
            self.stage("history", io.BytesIO(b"0" * 64 + b"changed"))
        self.stage("history", history_stream(b"selected"))
        self.assertEqual((self.work / "history").read_bytes(), b"selected")
        self.assertEqual((self.work / "history").stat().st_mode & 0o777, 0o444)
        with self.assertRaises(FileExistsError):
            self.stage("history", history_stream(b"another"))
        self.stage("open-transcript", history_stream(b"selected"))
        for role, chat, private, args, visible in [
            ("tools", True, False, [], False),
            ("work", False, False, [], False),
            ("work", True, True, [], False),
            ("work", True, False, ["run", "hi"], False),
            ("work", True, False, [], True),
        ]:
            cmd = self.env["command"](
                1001, 1001, role, args, "out", chat=chat, private=private
            )
            self.assertEqual("resume-terminal" in cmd, visible)
            self.assertEqual("/run/resume.json" in cmd, visible)
            if visible:
                idx = cmd.index("/run/resume.json")
                self.assertEqual(
                    cmd[idx - 2 : idx],
                    ["--ro-bind", str(self.work / "open-transcript")],
                )
        for chat in (True, False):
            cmd = self.env["command"](1001, 1001, "tools", [], "out", chat=chat)
            mounts = list(zip(cmd, cmd[1:], cmd[2:]))
            self.assertIn(
                ("--bind", str(self.work / "work"), "/home/agent/work"), mounts
            )
            self.assertEqual(cmd[cmd.index("--chdir") + 1], "/home/agent/work")
            tmpfs = {
                cmd[i + 1]: (cmd[i - 2], int(cmd[i - 1]))
                for i, value in enumerate(cmd)
                if value == "--tmpfs"
            }
            self.assertEqual(
                tmpfs,
                {
                    name: ("--size", 512 * 1024**2)
                    for name in ("/tmp", "/dev/shm", "/home/agent")
                },
            )
            self.assertEqual(
                ("--ro-bind", str(self.work / "history"), "/history") in mounts, chat
            )

    def test_ram_gate(self):
        valid = dict(
            swaps="Filename Type Size Used Priority\n",
            pattern="/dev/null\n",
            core_pid="0\n",
            crash="0\n",
            mounts=f"34 1 0:1 / {self.work} rw,nodev,nosuid - tmpfs tmpfs rw,noswap,size=2097152k\n",
        )
        gate = self.env["validate_ram"]
        gate(**valid)
        with patch.dict(self.env, SCRATCH_GIB=4):
            with self.assertRaisesRegex(RuntimeError, "unsafe workspace mount"):
                gate(**valid)
            gate(**(valid | {"mounts": valid["mounts"].replace("2097152", "4194304")}))
        for changes in [
            dict(swaps=""),
            dict(swaps=valid["swaps"] + "/swapfile file 1 1 1\n"),
            dict(pattern="|/usr/bin/apport"),
            dict(pattern="core"),
            dict(core_pid="1"),
            dict(crash="1"),
            *[
                dict(mounts=valid["mounts"].replace(old, new))
                for old, new in [
                    ("tmpfs", "ext4"),
                    ("noswap", "swap"),
                    ("2097152", "0"),
                    (str(self.work), "/run"),
                ]
            ],
        ]:
            with self.subTest(changes=changes), self.assertRaises(RuntimeError):
                gate(**(valid | changes))

    def test_gate_before_stream(self):
        source = Mock()
        with (
            patch.dict(
                self.env, check_modules=Mock(), check_ram=Mock(side_effect=RuntimeError)
            ),
            patch("sys.argv", ["workspace", "receive"]),
            patch("sys.stdin", source),
            patch("resource.setrlimit"),
            patch("pwd.getpwnam", return_value=self.agent),
            patch("os.umask"),
            self.assertRaises(RuntimeError),
        ):
            self.env["main"]()
        self.assertFalse(source.mock_calls)

    def test_module_lock_for_cold_warm_and_failed_boot(self):
        helper = self.work.parent / "modprobe"
        lock = self.work.parent / "modules_disabled"
        helper.write_bytes(b"/sbin/modprobe\n")
        lock.write_bytes(b"0\n")
        with (
            patch.dict(
                self.env,
                MODULE_HELPER=helper,
                MODULE_LOCK=lock,
                __file__="/usr/local/sbin/workspace",
            ),
            patch("os.geteuid", return_value=0),
        ):
            self.env["lock_modules"]()
            self.assertEqual(helper.read_bytes(), b"\n")
            self.assertEqual(lock.read_bytes(), b"1\n")
            with patch.object(Path, "write_bytes", side_effect=AssertionError):
                self.env["lock_modules"]()
            helper.write_bytes(b"/sbin/modprobe\n")
            with self.assertRaisesRegex(RuntimeError, "unlocked"):
                self.env["check_modules"]()
            with (
                patch.object(Path, "write_bytes", return_value=1),
                self.assertRaisesRegex(RuntimeError, "unlocked"),
            ):
                self.env["lock_modules"]()
            lock.write_bytes(b"0\n")
            self.work.mkdir()
            with self.assertRaisesRegex(RuntimeError, "clean guest"):
                self.env["lock_modules"]()
            self.assertEqual(lock.read_bytes(), b"0\n")

    def test_unlocked_guest_cannot_read_session_config(self):
        source = Mock()
        with (
            patch.dict(
                self.env, check_modules=Mock(side_effect=RuntimeError("unlocked"))
            ),
            patch("sys.argv", ["workspace", "prepare"]),
            patch("sys.stdin", source),
            patch("resource.setrlimit"),
            patch("pwd.getpwnam", return_value=self.agent),
            patch("os.umask"),
            self.assertRaisesRegex(RuntimeError, "unlocked"),
        ):
            self.env["main"]()
        self.assertFalse(source.mock_calls)

    def test_mount_and_expiry(self):
        start = Mock()
        with (
            patch("subprocess.run", start),
            patch.dict(self.env, check_ram=Mock()),
        ):
            self.env["mount_workspace"](verify=False)
        mount, expiry = start.call_args_list
        for call in (mount, expiry):
            self.assertEqual(call.kwargs["stdin"], self.env["subprocess"].DEVNULL)
            self.assertTrue(call.kwargs["check"])
        self.assertEqual(mount.args[0][-1], self.work)
        self.assertIn("noswap", mount.args[0][4])
        self.assertIn("--on-active=24h", expiry.args[0])
        self.assertEqual(expiry.args[0][-1], "poweroff")

    def collect(self, kind):
        data = io.BytesIO()
        drop = Mock()
        previous = Path.cwd()
        try:
            with patch.dict(self.env, drop_privileges=drop):
                self.env["collect"](self.agent, kind, data)
        finally:
            os.chdir(previous)
        drop.assert_called_once_with(self.agent)
        data.seek(0)
        return archive(data, 100, 1024, [], guest_paths=True)

    def test_long_guest_paths_round_trip_through_autosave_and_final_collection(self):
        self.prepare("resume")
        title = "書" * 35 + ".txt"
        folder = "a" * 200
        nested = folder + "/" + "b" * 120 + ".txt"
        files = {folder: None, nested: b"deep", title: b"book", "out.txt": b"ok"}
        for name, data in files.items():
            self.stage("restore", frame(name, data))
        (self.work / "autosave").touch()
        stamp, stream = io.BytesIO(), io.BytesIO()
        with patch.dict(self.env, drop_privileges=Mock()):
            capture = self.env["autosave"]
            capture(self.agent, "work", None, stamp)
            capture(self.agent, "work", stamp.getvalue().decode(), stream)
        stream.seek(0)
        rows = archive(stream, len(files), 1024, [], guest_paths=True)
        self.assertEqual({row[0]: row[-1] for row in rows}, files)
        (self.work / "complete").write_text("work")
        self.assertEqual(self.collect("work"), rows)
        (self.work / "out" / title).write_bytes(b"report")
        self.assertEqual(self.collect("out")[0][0], title)
        stream.seek(0)
        with self.assertRaises(ValueError):
            archive(stream, len(files), 1024, [])  # Legacy mode stays ustar-only.
        stream.seek(0)
        with self.assertRaisesRegex(ValueError, "canary"):
            archive(stream, len(files), 1024, [title.encode()], guest_paths=True)

    def test_guest_path_records_obey_regular_path_and_entry_limits(self):
        def decode(*paths, extra=None, kind=tarfile.REGTYPE):
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w", format=tarfile.PAX_FORMAT) as tar:
                root = tarfile.TarInfo("out")
                root.type = tarfile.DIRTYPE
                tar.addfile(root)
                for path in paths:
                    entry = tarfile.TarInfo("out/entry")
                    entry.type = kind
                    entry.pax_headers = {"path": path, **(extra or {})}
                    tar.addfile(entry)
            data.seek(0)
            return archive(data, 2, 1024, [], guest_paths=True)

        for path in ("outside", "out/../x", "out/sub/file", "out/" + "x" * 256):
            with self.subTest(path=path), self.assertRaises(ValueError):
                decode(path)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            decode("out/Book", "out/book")
        with self.assertRaisesRegex(ValueError, "too many entries"):
            decode("out/a", "out/b", "out/c")
        with self.assertRaises(ValueError):
            decode("out/book", extra={"mtime": "12"})
        with self.assertRaises(ValueError):
            decode("out/book", kind=tarfile.SYMTYPE)

    def test_report_collection_ignores_unselected_files(self):
        self.env["INSTRUCTIONS"] = Path(__file__)
        self.config["reports"] = ["report.md"]
        self.prepare()
        (self.work / "out/report.md").write_bytes(b"chosen")
        (self.work / "out/draft.md").write_bytes(b"discard")
        (self.work / "complete").write_text("out")
        self.assertEqual(
            [(r[0], r[-1]) for r in self.collect("reports")], [("report.md", b"chosen")]
        )
        self.assertEqual(len(self.collect("out")), 2)
        (self.work / "out/report.md").unlink()
        with self.assertRaises((ValueError, FileNotFoundError)):
            self.collect("reports")

    def test_collection_scope(self):
        self.prepare()
        (self.work / "out/deliverable").write_bytes(b"chosen")
        (self.work / "work/secret").write_bytes(b"never")
        with self.assertRaises(FileNotFoundError):
            self.collect("out")
        (self.work / "complete").write_text("out")
        for kind in ("work", "input", "../deliveries", "/etc"):
            with self.assertRaises(ValueError):
                self.collect(kind)
        self.assertEqual(
            [(r[0], r[-1]) for r in self.collect("out")], [("deliverable", b"chosen")]
        )
        (self.work / "out/link").symlink_to("../work/secret")
        with self.assertRaises(ValueError):
            self.collect("out")

    def test_final_and_selected_collection_pin_checked_files(self):
        self.env["INSTRUCTIONS"] = Path(__file__)
        self.config["reports"] = ["report.md"]
        self.prepare()
        (self.work / "complete").write_text("out")
        path = self.work / "out/report.md"
        original = os.open

        def replace(name, flags, **kwargs):
            if name == "report.md":
                self.assertTrue(flags & os.O_NOFOLLOW)
                self.assertIn("dir_fd", kwargs)
                path.rename(self.work / "previous")
                path.write_bytes(b"replacement")
            return original(name, flags, **kwargs)

        for kind in ("out", "reports"):
            path.write_bytes(b"original")
            with (
                patch("os.open", replace),
                self.assertRaisesRegex(ValueError, "changed"),
            ):
                self.collect(kind)
        path.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "invalid requested report"):
            self.collect("reports")
        for names in (None, ["../work/report.md"], ["report.md"] * 2):
            (self.work / "release.json").write_text(json.dumps(names))
            with self.assertRaisesRegex(ValueError, "invalid report names"):
                self.collect("reports")

    def test_work_collection(self):
        self.prepare("resume")
        self.stage("restore", frame("dir", None))
        self.stage("restore", frame("dir/a", b"a"))
        (self.work / "complete").write_text("work")
        self.assertEqual(self.collect("out"), [])
        self.assertEqual(
            [(r[0], r[-1]) for r in self.collect("work")],
            [("dir", None), ("dir/a", b"a")],
        )
        os.link(self.work / "work/dir/a", self.work / "work/b")
        with self.assertRaises(ValueError):
            self.collect("work")

    def test_guest_collection_limits(self):
        self.prepare("fresh")
        (self.work / "work/a").write_bytes(b"abc")
        (self.work / "work/b").write_bytes(b"def")
        (self.work / "complete").write_text("work")
        for key in ("MAX_TOTAL", "MAX_FILE", "MAX_PATHS"):
            with self.subTest(key=key), patch.dict(self.env["PATHS"], {key: 1}):
                with self.assertRaisesRegex(ValueError, "collection quota"):
                    self.collect("work")

    def test_private_collection_limits(self):
        self.prepare()
        (self.work / "out/a").write_bytes(b"abc")
        (self.work / "complete").write_text("out")
        with patch.dict(self.env["PATHS"], MAX_TOTAL=2):
            with self.assertRaisesRegex(ValueError, "collection quota"):
                self.collect("out")

    def test_worker_must_stop_before_collection(self):
        self.prepare()
        with self.assertRaisesRegex(RuntimeError, "failed to stop"):
            self.simulate_client(0, stop_error=True)
        with self.assertRaises(ValueError):
            self.collect("out")

    def simulate_client(self, result, stop_error=False):
        stopped = []

        @contextlib.contextmanager
        def tools(*args):
            self.assertFalse(
                args[-1], "interactive workers must not see a stale /history"
            )
            yield self.agent
            marker = self.work / "complete"
            self.assertFalse(marker.exists() and marker.read_bytes())
            if stop_error:
                raise RuntimeError("failed to stop")
            stopped.append(True)

        # Model only the Linux-only namespace and subprocess boundary.
        spawn = Mock()
        spawn.return_value.wait.return_value = 0
        with patch.dict(
            self.env,
            os=Mock(CLONE_NEWNET=1, O_RDONLY=0),
            pwd=Mock(),
            ssl=Mock(),
            socket=MagicMock(),
            subprocess=Mock(),
            fresh_keyring=Mock(),
            spawn=spawn,
            start_tools=tools,
            serve=AsyncMock(return_value=result),
        ):
            self.assertEqual(self.env["launch"](self.agent, "work", []), result)
        self.assertEqual(stopped, [True])
        self.assertFalse((self.work / "access").exists())
        return spawn.call_args

    def test_interrupted_run_cannot_collect(self):
        self.prepare()
        self.simulate_client(1)
        with self.assertRaises(ValueError):
            self.collect("out")

    def test_private_completion(self):
        self.prepare()
        call = self.simulate_client(0)
        self.assertEqual(call.args[-1], self.work / "out")
        self.assertFalse(call.kwargs["chat"])
        self.assertEqual(self.collect("out"), [])

    def test_normal_completion(self):
        self.prepare("resume", chat=True)
        self.stage("open-transcript", history_stream(b"selected"))
        call = self.simulate_client(0)
        self.assertEqual(call.args[-1], self.work / "out")
        self.assertTrue(call.kwargs["chat"])
        self.assertEqual(self.collect("work"), [])

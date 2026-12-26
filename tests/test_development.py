"""Synthetic operator and guest tests. No VM, account, service or network required."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
guest = runpy.run_path(str(ROOT / "templates/runner.py"))
worker = runpy.run_path(str(ROOT / "templates/tool_worker.py"))
services = runpy.run_path(str(ROOT / "templates/services.py"))
paths = cli["PATHS"]
import cell_directory
import cell_export
import cell_store


class Development(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.work = self.root / "guest"
        self.work.mkdir()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        (self.repo / "a b").write_bytes(b"before")
        (self.repo / "gone").write_bytes(b"delete\n")
        self.agent = SimpleNamespace(pw_uid=os.getuid(), pw_gid=os.getgid())
        self.enterContext(
            patch.dict(
                guest["stage"].__globals__,
                WORK=self.work,
                INSTRUCTIONS=self.repo / "gone",
                drop_privileges=lambda _: None,
            )
        )
        self.enterContext(patch("os.chown"))

    def stage(self, checkpoint=None):
        snapshot = cell_directory.snapshot(self.repo, False)
        (self.work / "input").mkdir()
        (self.work / "input.limits").write_text("[0,0]")
        (self.work / "work").mkdir()
        (self.work / "access").write_text(
            json.dumps(dict(mode="exec", session="1" * 32))
        )
        header = ["snapshot.bin", len(snapshot), hashlib.sha256(snapshot).hexdigest()]
        guest["stage"](
            self.agent,
            "snapshot",
            io.BytesIO(json.dumps(header).encode() + b"\n" + snapshot),
        )
        files = {paths["PROJECT"]: checkpoint} if checkpoint else {}
        data = cli["project_checkpoint"](SimpleNamespace(cow=True), files, snapshot)
        self.assertFalse(files)
        with contextlib.chdir(self.work):
            guest["stage"](self.agent, "project", io.BytesIO(data))
        return self.work / "project"

    def save(self):
        (self.work / "autosave").touch()
        check = io.BytesIO()
        guest["autosave"](self.agent, "work", None, check)
        tar = io.BytesIO()
        guest["autosave"](self.agent, "work", check.getvalue().decode(), tar)
        (self.work / "complete").write_text("work")
        final = io.BytesIO()
        guest["collect"](self.agent, "work", final)
        self.assertEqual(final.getvalue(), tar.getvalue())
        rows = cell_store.archive(
            io.BytesIO(tar.getvalue()), 10000, 512 * 1024**2, [], guest_paths=True
        )
        self.assertEqual(rows[0][0], paths["PROJECT"])
        return rows[0][-1]

    def test_round_trip(self):
        folder = self.stage()
        (folder / "a b").write_bytes(b"after\n")
        (folder / "pkg").mkdir()
        (folder / "pkg/package.json").write_text("{}")
        (folder / "gone").unlink()
        (folder / "empty").touch()
        data = self.save()
        # Exercise the real encrypted workspace rather than a simulated key.
        from cell_workspace import Workspace

        root, keys = self.root / "demo", self.root / "keys"
        root.mkdir()
        keys.mkdir()
        (keys / "demo.trace.key").write_bytes(os.urandom(32))
        w = Workspace(root, keys, "a" * 32, "default", create=True)
        w.checkpoint({paths["PROJECT"]: data}, "d" * 32, None, "b" * 32)
        for item in root.rglob("*"):
            if item.is_file():
                self.assertNotIn(paths["PROJECT_MAGIC"], item.read_bytes())
        _, saved, _ = Workspace(root, keys, "a" * 32, "default").launch_data(
            snapshot=True, chat=False
        )
        self.assertEqual(saved[paths["PROJECT"]], data)
        data = saved[paths["PROJECT"]]
        self.assertEqual((self.repo / "a b").read_bytes(), b"before")
        self.assertTrue((self.repo / "gone").exists())
        _, entries = cell_export.unpack(cell_export.patch_packet(data))
        other = self.root / "other"
        other.mkdir()
        self.work = other
        with patch.dict(guest["stage"].__globals__, WORK=other):
            resumed = self.stage(data)
            self.assertEqual((resumed / "a b").read_bytes(), b"after\n")
            self.assertFalse((resumed / "gone").exists())
            self.assertEqual((resumed / "pkg/package.json").read_text(), "{}")
            self.assertEqual(data, self.save())
        subprocess.run(
            ["git", "apply", "--check", "-"],
            input=entries["project.patch"],
            cwd=self.repo,
            check=True,
        )
        with self.assertRaises(ValueError):
            cli["project_checkpoint"](
                SimpleNamespace(cow=True), {paths["PROJECT"]: data}, b"changed"
            )
        with self.assertRaises(ValueError):
            cli["project_checkpoint"](SimpleNamespace(), {paths["PROJECT"]: data}, None)

    def test_refuse_link_and_malformed_delta(self):
        project = self.stage()
        (project / "link").symlink_to(self.repo)
        with self.assertRaises(ValueError):
            self.save()
        for value in (b"", paths["PROJECT_MAGIC"] + b"0" * 64 + b"xx"):
            with self.assertRaises(ValueError):
                list(paths["project_records"](value))

    def test_empty_and_binary_changes(self):
        project = self.stage()
        data = self.save()
        self.assertEqual(
            cell_export.unpack(cell_export.patch_packet(data))[1]["project.patch"], b""
        )
        (project / "binary").write_bytes(b"\0")
        data = self.save()
        with self.assertRaises(ValueError):
            cell_export.patch_packet(data)

    def test_cli(self):
        parse = cli["parse"]
        for args in ([], ["--shell"], ["--exec", "pwd"], ["edit"]):
            a = parse(["run", "demo", "--service", "redis", "-m", "./repo:cow", *args])
            self.assertEqual(a.services, ["redis"])
            self.assertTrue(a.cow)
            self.assertEqual(a.input, Path("repo"))
            self.assertFalse(a.mounts)
        self.assertTrue(parse(["diff", "demo"]).list)
        self.assertTrue(parse(["export", "demo", "--patch", "x.patch"]).patch)
        for flags in (
            "-m x:cow -m x",
            "-m x:cow --input y",
            "--service redis --service redis",
            "--fetch https://example.org -m x:cow",
            "--cow",
        ):
            with self.assertRaises(ValueError):
                parse(["run", "demo", *flags.split()])

    def test_fetch_policy(self):
        for url in (
            "http://example.com",
            "https://u:p@example.org",
            "https://example.org/?a=b",
            "https://test.local/a",
            "https://example.org:8080/",
            "https://example.org\n",
        ):
            with self.assertRaises(ValueError):
                cell_directory.Fetch(url)
        item = cli["parse"](
            ["run", "demo", "--fetch", "https://example.org/file"]
        ).input
        with patch(
            "socket.getaddrinfo", return_value=[(0, 0, 0, 0, ("127.0.0.1", 443))]
        ):
            with self.assertRaises(ValueError):
                item.read()
        with patch.object(item, "read", return_value=b"xyz"):
            self.assertEqual(
                cell_directory.snapshot(item, False)[6:], b"resource.binxyz"
            )

    def test_service_policy(self):
        raw = {"services": {"redis": {"image": "redis:7-bookworm@sha256:" + "a" * 64}}}
        pins = services["pins"](json.dumps(raw))
        first = services["run_args"]("redis", pins["redis"], None)
        self.assertIn("--network=none", first)
        self.assertIn("--cap-drop=ALL", first)
        self.assertIn("--pull=never", first)
        self.assertIn("PrivateNetwork=yes", services["engine"]())
        second = services["run_args"]("postgres", "test", "redis")
        self.assertIn("--network=container:cell-redis", second)
        for flag in (
            "ports",
            "volumes",
            "network_mode",
            "privileged",
            "build",
            "command",
            "env_file",
        ):
            with self.assertRaises(ValueError):
                services["pins"](
                    json.dumps(
                        {
                            "services": {
                                "redis": dict(raw["services"]["redis"], **{flag: True})
                            }
                        }
                    )
                )
        for bad in (
            '{"services":{"redis":{"image":"redis:latest"}}}',
            '{"services":{},"services":{}}',
        ):
            with self.assertRaises(ValueError):
                services["pins"](bad)
        with (
            self.assertRaisesRegex(ValueError, "unavailable"),
            patch.dict(services["start"].__globals__, PINS=self.root / "missing"),
        ):
            services["start"](self.work, ["redis"], pins)

    def test_jobs(self):
        jobs = worker["Jobs"]()
        self.addCleanup(jobs.close)
        jobs.capacity = 4
        self.assertEqual(jobs.request(b"start printf abcdef"), b"\0job 1")
        jobs.reaped(*os.waitpid(jobs.jobs[1]["proc"].pid, 0))
        self.assertEqual(
            jobs.request(b"logs 1"), b"\0offset=2 next=6 total=6 dropped=2\ncdef"
        )
        self.assertTrue(jobs.request(b"logs 1 4").endswith(b"\nef"))
        self.assertEqual(json.loads(jobs.request(b"status")[1:])[0]["exit"], 0)
        self.assertIn("scratch_free_bytes", json.loads(jobs.request(b"resources")[1:]))
        self.assertEqual(jobs.request(b"start exec sleep 20"), b"\0job 2")
        self.assertTrue(jobs.request(b"stop 2").startswith(b"\0"))
        jobs.reaped(*os.waitpid(jobs.jobs[2]["proc"].pid, 0))
        self.assertLess(jobs.jobs[2]["proc"].returncode, 0)

    def test_worker_extension(self):
        script = runpy.run_path(str(ROOT / "scripts/register-worker"))
        api = script["OCI"]
        folder = self.root / "custom"
        blobs = folder / "blobs/sha256"
        blobs.mkdir(parents=True)
        base = api["layer"](
            blobs,
            {
                "usr": (0o755, None),
                "usr/bin": (0o755, None),
                "usr/bin/tool": (0o755, b"tool"),
            },
        )
        addon = api["layer"](blobs, {"usr/bin/example": (0o755, b"example")})
        manifests = []
        pin = script["PIN"]["record"](api, folder, [base])
        for arch in ("amd64", "arm64"):
            manifests.append(
                api["make_manifest"](blobs, arch, [base, addon], {}, "custom", [])
            )
        (folder / "index.json").write_bytes(
            api["encode"](
                dict(
                    schemaVersion=2,
                    mediaType=api["OCI"] + "index.v1+json",
                    manifests=manifests,
                )
            )
        )
        registry = {"f" * 64: dict(version="0.1.0", amd64=pin, arm64=pin)}
        digest, record = script["review"](folder, "f" * 64, "0.2.0", registry)
        self.assertEqual(record["family"], "purple")
        self.assertNotEqual(record["arm64"]["tree"], pin["tree"])
        for name in ("etc/passwd", "usr/bin/tool", "usr/bin/.wh.tool"):
            layer = api["layer"](blobs, {name: (0o755, b"fixture")})
            with self.assertRaises(ValueError):
                script["check_extension"](folder, [base, layer], pin)
        (blobs / addon["digest"][7:]).write_bytes(b"bad")
        with self.assertRaises(ValueError):
            script["review"](folder, "f" * 64, "0.2.0", registry)

    def test_fetch_pins_connection_without_redirects(self):
        item = cell_directory.Fetch("https://example.org/data")
        with (
            patch(
                "socket.getaddrinfo",
                return_value=[(0, 0, 0, 0, ("93.184.216.34", 443))],
            ),
            patch("socket.create_connection") as conn,
            patch("ssl.create_default_context") as tls,
            patch("http.client.HTTPSConnection") as client,
        ):
            response = (
                client.return_value.getresponse.return_value.__enter__.return_value
            )
            response.status = 302
            with self.assertRaises(ValueError):
                item.read()
            conn.assert_called_once_with(("93.184.216.34", 443), timeout=10)
            self.assertEqual(
                tls.return_value.wrap_socket.call_args.kwargs["server_hostname"],
                "example.org",
            )
            response.status = 200
            response.length = None
            response.getheader.return_value = "identity"
            response.read1.side_effect = [b"hello", b""]
            self.assertEqual(item.read(), b"hello")

    def test_worker_scope(self):
        (self.work / "project").mkdir()
        (self.work / "service-net").write_text(
            json.dumps([22, 12, ["redis", "postgres"]])
        )
        cmd = guest["command"]

        def args(mode):
            return list(map(str, cmd(1000, 1000, mode, [], self.work / "out")))

        for mode in ("shell", "tools", "exec"):
            flags = args(mode)
            self.assertIn("/project", flags)
            self.assertIn("/scratch", flags)
            self.assertIn("REDIS_URL", flags)
            self.assertIn("DATABASE_URL", flags)
            self.assertNotIn("/run/cell-engine", str(flags))
        flags = args("work")
        for flag in ("/project", "/scratch", "REDIS_URL", "DATABASE_URL"):
            self.assertNotIn(flag, flags)

    def test_worker_reentry(self):
        parse = cli["parse"]
        launcher = str(ROOT / "bin/cell")
        for extra in ([], ["task"]):
            a = parse(
                [
                    "run",
                    "demo",
                    "-m",
                    str(self.repo) + ":cow",
                    "--service",
                    "redis",
                    *extra,
                ]
            )
            with patch(
                "subprocess.run", return_value=SimpleNamespace(returncode=0)
            ) as command:
                cell_directory.directory_session("cell", launcher, a)
            forwarded = command.call_args.args[0]
            self.assertNotIn(str(self.repo), str(forwarded))
            service = parse(forwarded[forwarded.index(launcher) + 1 :])
            self.assertTrue(service.cow)
            self.assertEqual(service.services, ["redis"])
            self.assertTrue(service.directory_stdin)

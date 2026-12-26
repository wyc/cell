"""Synthetic operator and guest tests. No VM, account, service or network required."""

import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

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

    def test_build_services_opt_in(self):
        archive = cli["bootstrap_archive"]
        with patch.dict(archive.__globals__, TEMPLATES=ROOT / "templates"):
            for enabled in (False, True):
                with tarfile.open(
                    fileobj=io.BytesIO(archive(services=enabled))
                ) as files:
                    self.assertNotIn("services.json", files.getnames())
                    self.assertEqual("enable-services" in files.getnames(), enabled)
                    self.assertNotIn(
                        b"docker pull", files.extractfile("provision.sh").read()
                    )
        ready = cli["ready_base"]
        with patch.dict(
            ready.__wrapped__.__globals__,
            lock=lambda _: contextlib.nullcontext(),
            state=lambda _: "Stopped",
        ):
            with self.assertRaisesRegex(ValueError, "--refresh --services"):
                with ready(services=True):
                    self.fail()

    def test_missing_service_base(self):
        stage = cli["stage_services"]
        for status in (78, 80, 93, 255):
            with (
                patch.dict(stage.__globals__, TEMPLATES=ROOT / "templates"),
                patch("cell_oci_cache.transfer", return_value=contextlib.nullcontext()),
                patch.dict(
                    stage.__globals__,
                    guest=unittest.mock.Mock(
                        side_effect=subprocess.CalledProcessError(status, "limactl")
                    ),
                ),
            ):
                expected = {
                    78: "--refresh --services",
                    80: "private container engine",
                    93: "timed out while creating a service",
                }
                error = (
                    self.assertRaisesRegex(cli["StartupError"], expected[status])
                    if status in expected
                    else self.assertRaises(subprocess.CalledProcessError)
                )
                with error:
                    stage(self.work, (None, None, {"queue": {}}, None))

    def test_worker_network_join_is_required(self):
        (self.work / "service-net").write_text(json.dumps([22, 12, ["redis"]]))
        spawn = guest["spawn"]
        runtime = unittest.mock.Mock(
            side_effect=RuntimeError("Invalid service namespace")
        )
        with (
            patch.dict(
                spawn.__globals__,
                service_runtime=lambda: {
                    "network": runtime,
                    "worker_env": lambda work: {},
                },
                fresh_keyring=lambda: None,
                restrictions=lambda mode: os.open(os.devnull, os.O_RDONLY),
            ),
            patch("subprocess.Popen") as child,
        ):
            with self.assertRaisesRegex(RuntimeError, "namespace"):
                spawn(self.agent, "exec", [], self.work / "out")
            child.assert_not_called()
            runtime.assert_called_once_with(self.work)
            spawn(self.agent, "work", [], self.work / "out")
            # The controller inherits the relay namespace created by launch().
            runtime.assert_called_once()
            (self.work / "service-net").unlink()
            spawn(self.agent, "exec", [], self.work / "out")
            self.assertIn("--unshare-net", child.call_args.args[0])
            (self.work / "service-net").write_text(json.dumps([22, 12, ["redis"]]))
            runtime.side_effect = lambda work: contextlib.nullcontext()
            spawn(self.agent, "exec", [], self.work / "out")
            self.assertNotIn("--unshare-net", child.call_args.args[0])
            self.assertEqual(len(child.call_args.kwargs["pass_fds"]), 1)

    def test_service_start_stages_and_timeout(self):
        start = services["start"]
        pins = ROOT / "templates/services.json"
        approved = services["pins"](pins.read_bytes())

        def docker(*args, **kw):
            if args[0] == "run":
                self.assertEqual(kw["timeout"], services["CREATE_TIMEOUT"])
                if "--name=cell-postgres" in args:
                    raise subprocess.TimeoutExpired(
                        "private daemon details", kw["timeout"]
                    )
            return SimpleNamespace(returncode=0, stdout=b"sha256:" + b"e" * 64)

        with (
            patch.dict(
                start.__globals__,
                ENABLED=pins,
                ENGINE=self.root / "engine",
                docker=docker,
            ),
            patch("subprocess.run"),
            self.assertRaises(services["ServiceFailure"]) as error,
        ):
            header = dict(
                services=approved, ids={n: "sha256:" + "e" * 64 for n in approved}
            )
            start(
                self.work,
                ["redis", "postgres"],
                io.BytesIO(json.dumps(header).encode() + b"\n"),
            )
        self.assertEqual(error.exception.status, 93)
        self.assertNotIn("private daemon details", str(error.exception))
        self.assertFalse((self.work / "service-net").exists())
        self.assertTrue((self.work / "engine").exists())

    def test_readiness_uses_one_exec_and_distinguishes_exit_from_delay(self):
        wait = services["wait_ready"]
        for failure, status in (
            (subprocess.CalledProcessError(1, "docker"), 84),
            (subprocess.TimeoutExpired("docker", 120), 94),
        ):
            docker = unittest.mock.Mock(side_effect=failure)
            with (
                patch.dict(wait.__globals__, docker=docker),
                self.assertRaises(services["ServiceFailure"]) as err,
                services["stage"](84),
            ):
                wait("postgres", ["pg_isready"])
            self.assertEqual(err.exception.status, status)
            docker.assert_called_once()
            self.assertEqual(
                docker.call_args.args[:3], ("exec", "cell-postgres", "/bin/sh")
            )
            self.assertEqual(docker.call_args.kwargs["timeout"], 120)

        # Exercise the exact readiness loop without Docker or a network.
        script = services["PROBE"]
        for code, expected in ((1, 0), (2, 0), (3, 1), (127, 1)):
            probe = f"if test -f ready; then exit 0; fi; touch ready; exit {code}"
            with tempfile.TemporaryDirectory() as tmp:
                result = subprocess.run(
                    [
                        "/bin/sh",
                        "-c",
                        "sleep() { :; }\n" + script,
                        "probe",
                        "/bin/sh",
                        "-c",
                        probe,
                    ],
                    cwd=tmp,
                    timeout=3,
                )
                self.assertEqual(result.returncode, expected)

    def test_service_stop_order_and_engine_cleanup(self):
        (self.work / "engine").touch()
        (self.work / "service-net").write_text(
            json.dumps([22, 12, ["postgres", "redis"]])
        )
        stop = services["stop"]
        remove = unittest.mock.Mock(
            side_effect=[None, subprocess.TimeoutExpired("docker", 5)]
        )
        with (
            patch.dict(stop.__globals__, docker=remove),
            patch("subprocess.run") as run,
        ):
            with self.assertRaises(subprocess.TimeoutExpired):
                stop(self.work)
            self.assertEqual(
                [c.args[-1] for c in remove.call_args_list],
                ["cell-redis", "cell-postgres"],
            )
            self.assertEqual(run.call_args.args[0][-2:], ["stop", services["UNIT"]])

    def test_service_policy(self):
        raw = json.loads((ROOT / "templates/services.json").read_bytes())
        pins = services["pins"](json.dumps(raw))
        first = services["run_args"]("redis", "sha256:" + "a" * 64, None, pins["redis"])
        self.assertIn("--network=none", first)
        self.assertIn("--cap-drop=ALL", first)
        self.assertIn("--pull=never", first)
        self.assertIn("PrivateNetwork=yes", services["engine"]())
        second = services["run_args"]("postgres", "test", "redis", pins["postgres"])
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
            json.dumps(raw).replace("7.4", "7/4"),
            '{"services":{"redis":{"image":"redis:latest"}}}',
            '{"services":{},"services":{}}',
        ):
            with self.assertRaises(ValueError):
                services["pins"](bad)
        with (
            self.assertRaises(services["ServiceUnavailable"]),
            patch.dict(services["start"].__globals__, ENABLED=self.root / "missing"),
        ):
            services["start_engine"](self.work)

    def test_interrupt_pilot_requires_clean_forced_shutdown(self):
        pilot = runpy.run_path(str(ROOT / "scripts/check-development"))
        interrupt = pilot["interrupt_services"]
        active = dict(
            services=["redis", "postgres"], preview=False, guest_checks="passed"
        )
        for code, errors, ok in (
            (1, b"", True),
            (0, b"", False),
            (1, b"umount: target is busy", False),
            (1, b"Workspace operation failed", False),
            (1, b"Cleanup unconfirmed", False),
        ):
            with (
                self.subTest(code=code, errors=errors),
                patch.dict(
                    interrupt.__globals__, live_network=Mock(side_effect=[active, None])
                ),
                patch("subprocess.Popen") as spawn,
                patch("subprocess.run") as stop,
            ):
                proc = spawn.return_value.__enter__.return_value
                proc.poll.side_effect = [None, code]
                proc.returncode = code
                proc.communicate.return_value = (None, errors)
                with contextlib.nullcontext() if ok else self.assertRaises(SystemExit):
                    interrupt("synthetic")
                self.assertEqual(
                    stop.call_args.args[0], ["cell", "stop", "synthetic", "--force"]
                )

    def test_development_verdict_and_cleanup(self):
        pilot = runpy.run_path(str(ROOT / "scripts/check-development"))
        for success in (True, False):
            report = self.root / f"result-{success}.json"
            deleted = []
            leaders = []

            def command(argv, **kw):
                output = b""
                if argv[0] == "git":
                    return subprocess.CompletedProcess(argv, 0)
                self.assertEqual(argv[0], "cell")
                if argv[1:3] == ["run", "--help"]:
                    output = b"DIR:cow"
                elif argv[1] == "new":
                    output = b"a" * 32
                elif argv[1] == "export":
                    Path(argv[4]).write_bytes(b"+edited\n")
                elif argv[1] == "delete":
                    deleted.append(argv[-1])
                elif argv[1] == "inspect":
                    output = json.dumps(
                        dict(cell=argv[2], vm="Stopped", gateway=None)
                    ).encode()
                elif "--service" in argv:
                    leaders.append(argv[argv.index("--service") + 1])
                    compile(argv[-1], "worker", "exec")
                    if not success:
                        raise subprocess.CalledProcessError(1, ["synthetic"])
                return subprocess.CompletedProcess(argv, 0, stdout=output)

            with (
                patch.dict(
                    pilot["main"].__globals__, interrupt_services=lambda name: None
                ),
                patch("sys.argv", ["pilot", "--services", "--report", str(report)]),
                patch.object(Path, "home", return_value=self.root),
                patch("subprocess.run", side_effect=command) as run,
                contextlib.redirect_stdout(io.StringIO()),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                with (
                    contextlib.nullcontext()
                    if success
                    else self.assertRaises(subprocess.CalledProcessError)
                ):
                    pilot["main"]()
                self.assertEqual(deleted, ["a" * 32])
                self.assertEqual(
                    leaders, ["redis", "postgres"] if success else ["redis"]
                )
                verdict = json.loads(report.read_bytes())
                self.assertEqual(verdict["passed"], success)
                self.assertEqual(verdict["checks"][-1], "delete")
                self.assertNotIn("pilot-dev-", report.read_text())
                self.assertEqual(report.stat().st_mode & 0o777, 0o600)
                run.reset_mock()
                with self.assertRaises(SystemExit):
                    pilot["main"]()
                run.assert_not_called()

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

    def test_https_transport_over_private_socket_pair(self):
        import socket
        import ssl
        from concurrent.futures import ThreadPoolExecutor

        server, certificate = runpy.run_path(str(ROOT / "egress-policy.py"))[
            "session_ca"
        ]()
        client = ssl.create_default_context(cadata=certificate)

        def exchange(payload, *, hostname="localhost"):
            item = cell_directory.Fetch("https://example.org/file")
            # Exercise the actual TLS transport with the fixture's certificate name.
            # Replace only DNS and the transport socket. No listener or external connection.
            item.host = hostname
            left, right = socket.socketpair()
            left.settimeout(3)
            right.settimeout(3)

            def reply():
                with server.wrap_socket(right, server_side=True) as channel:
                    request = channel.makefile("rb")
                    with request:
                        self.assertEqual(request.readline(), b"GET /file HTTP/1.1\r\n")
                        while request.readline() not in (b"", b"\r\n"):
                            pass
                    channel.sendall(b"HTTP/1.1 200 OK\r\n" + payload)

            with (
                left,
                right,
                ThreadPoolExecutor(max_workers=1) as executor,
                patch(
                    "socket.getaddrinfo",
                    return_value=[(0, 0, 0, 0, ("93.184.216.34", 443))],
                ),
                patch("socket.create_connection", return_value=left),
                patch("ssl.create_default_context", return_value=client),
            ):
                task = executor.submit(reply)
                result = item.read()
                task.result()
                return result

        self.assertEqual(exchange(b"Content-Length: 3\r\n\r\nabc"), b"abc")
        self.assertEqual(
            exchange(b"Transfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n"), b"abc"
        )
        with self.assertRaisesRegex(ValueError, "incomplete|HTTPS download failed"):
            exchange(b"Content-Length: 4\r\n\r\nabc")
        with self.assertRaisesRegex(ValueError, "HTTPS download failed") as err:
            exchange(b"Content-Length: 3\r\n\r\nabc", hostname="example.org")
        self.assertIsInstance(err.exception.__cause__, ssl.SSLCertVerificationError)
        with patch("socket.getaddrinfo", side_effect=socket.gaierror()):
            with self.assertRaisesRegex(ValueError, "resolve"):
                cell_directory.Fetch("https://example.org/file").read()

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
                item.read(bearer=b"synthetic")
            request = client.return_value.request
            self.assertEqual(
                request.call_args.kwargs["headers"]["Authorization"],
                b"Bearer synthetic",
            )
            self.assertEqual(request.call_count, 1)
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
            self.assertNotIn("Authorization", request.call_args.kwargs["headers"])

    def test_agent_instructions_preserve_only_selected_services(self):
        guest["service_instructions"](["REDIS_URL"])
        self.stage()
        notes = self.work / "AGENTS.md"
        text = notes.read_text()
        self.assertIn("REDIS_URL", text)
        self.assertNotIn("DATABASE_URL", text)
        self.assertIn("Edit source in /project", text)
        self.assertEqual(notes.stat().st_mode & 0o777, 0o444)

    def test_worker_scope(self):
        (self.work / "project").mkdir()
        (self.work / "service-net").write_text(
            json.dumps(
                [
                    22,
                    12,
                    ["redis", "postgres"],
                    {
                        "REDIS_URL": "redis://127.0.0.1:6379",
                        "DATABASE_URL": "postgresql://127.0.0.1:5432",
                    },
                ]
            )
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
                    "--network",
                    "outage",
                    "--preview",
                    "3000",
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
            self.assertEqual(service.network, "outage")
            self.assertEqual(service.preview, 3000)
            self.assertTrue(service.directory_stdin)

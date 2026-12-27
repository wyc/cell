"""Offline tests with real workspace encryption and synthetic registry payloads."""

import base64
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import cell_replay as replay
import cell_preview as preview
from cell_workspace import Workspace

templates = ROOT / "templates"
guest = runpy.run_path(str(templates / "replay.py"))
runner = runpy.run_path(str(templates / "runner.py"))
cli = runpy.run_path(str(ROOT / "bin/cell"))


def archive(files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        for name, body in files.items():
            entry = tarfile.TarInfo(name)
            if body is None:
                entry.type = tarfile.SYMTYPE
                entry.linkname = "elsewhere"
                tar.addfile(entry)
            else:
                entry.size = len(body)
                tar.addfile(entry, io.BytesIO(body))
    return data.getvalue()


class Replay(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "demo"
        self.root.mkdir()
        keys = self.tmp / "keys"
        keys.mkdir()
        (keys / "demo.trace.key").write_bytes(os.urandom(32))
        self.w = Workspace(self.root, keys, "a" * 32, "default", create=True)
        self.project = self.tmp / "project"
        self.project.mkdir()
        self.item = replay.profile(templates, "replay")
        self.crate = archive(
            {
                "tiny-1.0.0/Cargo.toml": b'[package]\nname="tiny"\nversion="1.0.0"\nedition="2021"\n',
                "tiny-1.0.0/src/lib.rs": b"pub fn get()->u32 {42}",
            }
        )
        self.sha = hashlib.sha256(self.crate).hexdigest()
        self.tgz = archive(
            {
                "package/package.json": b'{"name":"tiny","version":"1.0.0","main":"index.js"}',
                "package/index.js": b"module.exports=42",
            }
        )
        self.sri = hashlib.sha512(self.tgz).digest()
        self.registry = {self.sha: self.crate, self.sri.hex(): self.tgz}
        self.cargo = (
            'version = 4\n[[package]]\nname = "app"\nversion = "1.0.0"\ndependencies = ["tiny"]\n'
            '[[package]]\nname = "tiny"\nversion = "1.0.0"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n'
            f'checksum = "{self.sha}"\n'
        ).encode()
        self.package = {
            "name": "app",
            "version": "1.0.0",
            "dependencies": {"tiny": "1.0.0"},
        }
        self.npm = json.dumps(
            dict(
                lockfileVersion=3,
                packages={
                    "": self.package,
                    "node_modules/tiny": {
                        "version": "1.0.0",
                        "resolved": "https://registry.npmjs.org/tiny/-/tiny-1.0.0.tgz",
                        "integrity": "sha512-" + base64.b64encode(self.sri).decode(),
                    },
                },
            )
        ).encode()
        self.files = {"Cargo.lock": self.cargo, "package-lock.json": self.npm}
        for n, b in self.files.items():
            (self.project / n).write_bytes(b)

    def snapshot(self):
        replay.prepare(
            self.w, self.item, replay.locks(self.project), self.registry.__getitem__
        )
        return replay.payload(self.w, self.item, None)

    def stage(self):
        guest["stage"](self.tmp, io.BytesIO(self.snapshot()))
        folder = self.tmp / "replay"
        cache = self.tmp / "cache"
        cache.mkdir()
        guest["materialize"](folder, cache, json.loads((folder / "plan").read_bytes()))
        return cache

    def test_prepare_protocol(self):
        # Use the actual two-way protocol with a mock service root, no sudo.
        child = """import sys,os,pathlib
sys.path.insert(0,sys.argv[2])
from cell_workspace import Workspace
import cell_replay as r
os.umask(0o077)
p=pathlib.Path(sys.argv[1])
w=Workspace(p/'demo',p/'keys','a'*32,'default')
r.receive(w,{'dependencies':True})
"""
        args = cli["parse"](["workspace", "prepare", "demo", str(self.project)])
        with patch.object(
            replay,
            "download",
            side_effect=lambda k, u: self.tgz if k == "npm" else self.crate,
        ) as download:
            for _ in range(2):
                replay.operator(
                    [
                        sys.executable,
                        "-IB",
                        "-c",
                        child,
                        str(self.tmp),
                        str(ROOT / "bin"),
                    ],
                    templates,
                    args,
                    None,
                )
        self.assertEqual(download.call_count, 2)
        self.assertEqual(self.snapshot(), replay.payload(self.w, self.item, None))

    def test_integrity_and_atomic_publication(self):
        data = self.snapshot()
        old = self.w._index()
        for p in self.w.path.rglob("*"):
            if p.is_file():
                self.assertNotIn(self.tgz, p.read_bytes())
                self.assertNotIn(self.sha.encode(), p.read_bytes())
        self.w.snapshot()
        with self.assertRaises(ValueError):
            replay.prepare(
                self.w,
                self.item,
                {"Cargo.lock": self.cargo.replace(self.sha.encode(), b"a" * 64)},
                lambda key: b"bad",
            )
        self.assertEqual(old, self.w._index())
        with self.assertRaisesRegex(ValueError, "snapshot"):
            replay.payload(
                Workspace(
                    self.root, self.tmp / "keys", "a" * 32, "second", create=True
                ),
                self.item,
                None,
            )
        self.assertEqual(data, replay.payload(self.w, self.item, None))
        with self.assertRaises(ValueError):
            replay.payload(self.w, {**self.item, "fixtures": {}}, None)
        ref = old["replay"]["blobs"][self.sha]
        (self.w.path / "objects" / ref[0]).write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            replay.payload(self.w, self.item, None)

    def test_explicit_preparation_repairs_only_bad_artifacts(self):
        expected = self.snapshot()
        for damage, digest in (
            ("missing", self.sha),
            ("truncated", self.sri.hex()),
            ("changed", self.sha),
        ):
            with self.subTest(damage=damage):
                old = self.w._index()
                refs = old["replay"]["blobs"]
                path = self.w.path / "objects" / refs[digest][0]
                if damage == "missing":
                    path.unlink()
                elif damage == "truncated":
                    path.write_bytes(b"")
                else:
                    raw = path.read_bytes()
                    path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
                with self.assertRaises((ValueError, FileNotFoundError)):
                    replay.payload(self.w, self.item, None)
                with self.assertRaisesRegex(ValueError, "digest"):
                    replay.prepare(
                        self.w, self.item, self.files, lambda _: b"incorrect"
                    )
                self.assertEqual(old, self.w._index())
                fetch = Mock(side_effect=self.registry.__getitem__)
                replay.prepare(self.w, self.item, self.files, fetch)
                fetch.assert_called_once_with(digest)
                new = self.w._index()["replay"]["blobs"]
                self.assertEqual([d for d in refs if new[d] != refs[d]], [digest])
                self.assertEqual(replay.payload(self.w, self.item, None), expected)
                self.assertFalse(path.exists())

    def test_repair_refuses_linked_artifact(self):
        self.snapshot()
        old = self.w._index()
        path = self.w.path / "objects" / old["replay"]["blobs"][self.sha][0]
        os.link(path, self.tmp / "other")
        fetch = Mock()
        with self.assertRaisesRegex(ValueError, "invalid workspace file"):
            replay.prepare(self.w, self.item, self.files, fetch)
        fetch.assert_not_called()
        self.assertEqual(old, self.w._index())

    def test_package_pilots(self):
        pilot = runpy.run_path(str(ROOT / "scripts/check-development"))
        for kind, artifact in (
            ("npm", "is-number-7.0.0.tgz"),
            ("cargo", "itoa-1.0.15.crate"),
        ):
            with self.subTest(kind=kind):
                calls = []
                checks = []

                def run(*argv, **options):
                    calls.append(argv)
                    if argv[0] == "new":
                        return b"b" * 32
                    if argv[:2] == ("workspace", "prepare"):
                        pins = replay.requests(self.item, replay.locks(Path(argv[3])))
                        self.assertEqual(len(pins), 1)
                        self.assertTrue(
                            next(iter(pins.values()))[1].endswith("/" + artifact)
                        )
                    if argv[0] == "run":
                        self.assertEqual(
                            argv[2:6], ("--network", "replay", "--incognito", "-m")
                        )
                        self.assertTrue(argv[6].endswith(":cow"))
                        self.assertIn(
                            "--frozen" if kind == "cargo" else "--offline", argv[-1]
                        )

                pilot["packages"](run, "base", self.tmp, kind, checks)
                self.assertEqual([a[0] for a in calls].count("run"), 2)
                self.assertEqual(
                    checks[:3],
                    [
                        kind + suffix
                        for suffix in ("_prepared", "_offline_1", "_offline_2")
                    ],
                )
                if kind == "cargo":
                    self.assertEqual(
                        calls[-1], ("delete", calls[0][1], "--confirm", "b" * 32)
                    )
                else:
                    self.assertFalse(any(a[0] == "delete" for a in calls))

    def test_cargo_pilot_preserves_failure_and_removes_only_its_generation(self):
        pilot = runpy.run_path(str(ROOT / "scripts/check-development"))
        run = Mock(
            side_effect=[
                b"c" * 32,
                None,
                subprocess.CalledProcessError(101, ["cargo"]),
                None,
            ]
        )
        checks = []
        with self.assertRaises(subprocess.CalledProcessError) as failure:
            pilot["packages"](run, "base", self.tmp, "cargo", checks)
        self.assertEqual(failure.exception.returncode, 101)
        name = run.call_args_list[0].args[1]
        self.assertTrue(name.startswith("pilot-rust-"))
        run.assert_called_with("delete", name, "--confirm", "c" * 32)
        self.assertEqual(checks, ["cargo_prepared", "cargo_delete"])

    def test_rotation_and_interrupted_download(self):
        old, new = b"old response", b"new response"

        def profile(body):
            return dict(
                resource=dict(
                    url="https://artifacts.example.org/pinned",
                    sha256=hashlib.sha256(body).hexdigest(),
                )
            )

        first, second = profile(old), profile(new)
        replay.prepare(self.w, first, {}, lambda _: old)
        original = replay.payload(self.w, first, None)
        with self.assertRaises(InterruptedError):
            replay.prepare(self.w, second, {}, Mock(side_effect=InterruptedError))
        self.assertEqual(original, replay.payload(self.w, first, None))
        with self.assertRaisesRegex(ValueError, "changed network snapshot"):
            replay.payload(self.w, second, None)
        replay.prepare(self.w, second, {}, lambda _: new)
        with self.assertRaisesRegex(ValueError, "changed network snapshot"):
            replay.payload(self.w, first, None)
        self.assertTrue(replay.payload(self.w, second, None).endswith(new))

    def test_stale_input(self):
        data = self.snapshot()
        (self.project / "Cargo.lock").write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "lockfiles"):
            guest["stage"](self.tmp, io.BytesIO(data))
        self.assertFalse((self.tmp / "replay").exists())

    def test_guest_does_not_unpack(self):
        data = self.snapshot()
        with self.assertRaisesRegex(ValueError, "content"):
            guest["stage"](self.tmp, io.BytesIO(data[:-1] + bytes([data[-1] ^ 1])))
        self.assertFalse((self.tmp / "replay/plan").exists())

    def test_fail_closed(self):
        for file in (
            self.npm.replace(b"registry.npmjs.org", b"elsewhere.example"),
            self.npm.replace(b"sha512", b"sha1"),
            self.npm.replace(b"tgz", b"tgz?extra"),
            self.npm.replace(b'"lockfileVersion"', b'"packages":{},"lockfileVersion"'),
            self.cargo.replace(b"registry+", b"git+"),
            self.cargo.replace(b"tiny", b"../tiny"),
        ):
            with self.subTest(file=file[:10]), self.assertRaises(ValueError):
                replay.requests(
                    self.item,
                    {
                        "Cargo.lock"
                        if file.startswith(b"version")
                        else "package-lock.json": file
                    },
                )
        (self.project / "Cargo.lock").unlink()
        (self.project / "Cargo.lock").symlink_to("package-lock.json")
        with self.assertRaises(OSError):
            replay.locks(self.project)

    def test_no_link_or_traversal(self):
        for i, (name, data) in enumerate(
            [("x/../file", b"x"), ("x/link", None), ("/file", b"x")]
        ):
            p = self.tmp / f"crate{i}"
            p.write_bytes(archive({name: data}))
            with self.assertRaises(ValueError):
                guest["vendor"](p, self.tmp / str(i) / "x", self.sha, [99999, 5])
        self.assertFalse((self.tmp / "file").exists())

    @unittest.skipUnless(shutil.which("cargo"), "Cargo required")
    def test_real_cargo(self):
        cache = self.stage()
        (self.project / "Cargo.toml").write_text(
            '[package]\nname="app"\nversion="1.0.0"\nedition="2021"\n[dependencies]\ntiny="1.0.0"\n'
        )
        (self.project / "src").mkdir()
        (self.project / "src/main.rs").write_text(
            "fn main(){assert_eq!(tiny::get(),42);}"
        )
        cmd = ["cargo", "check", "--frozen"]
        env = dict(
            os.environ,
            CARGO_HOME=str(cache / "cargo"),
            CARGO_TARGET_DIR=str(cache / "target"),
            CARGO_NET_OFFLINE="true",
        )
        result = subprocess.run(
            cmd, env=env, cwd=self.project, capture_output=True, timeout=45
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        shutil.rmtree(cache / "vendor")
        self.assertNotEqual(
            subprocess.run(
                cmd, env=env, cwd=self.project, capture_output=True, timeout=30
            ).returncode,
            0,
        )

    @unittest.skipUnless(shutil.which("npm"), "npm required")
    def test_real_npm(self):
        cache = self.stage()
        (self.project / "package.json").write_text(json.dumps(self.package))
        cmd = ["npm", "ci", "--offline", "--no-audit", "--no-fund", "--ignore-scripts"]
        env = dict(
            PATH=os.environ["PATH"],
            HOME=str(self.tmp),
            npm_config_cache=str(cache / "npm"),
            npm_config_update_notifier="false",
        )
        result = subprocess.run(
            cmd, env=env, cwd=self.project, capture_output=True, timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.project / "node_modules/tiny/index.js").read_bytes(),
            b"module.exports=42",
        )
        shutil.rmtree(cache / "npm")
        self.assertNotEqual(
            subprocess.run(
                cmd, env=env, cwd=self.project, capture_output=True, timeout=30
            ).returncode,
            0,
        )

    def test_worker_only(self):
        self.stage()
        cmd = runner["command"]
        with patch.dict(cmd.__globals__, WORK=self.tmp):
            worker = cmd(1000, 1000, "tools", [], self.tmp / "out")
            ctrl = cmd(1000, 1000, "work", [], self.tmp / "out")
        self.assertIn("/replay", worker)
        self.assertIn("npm_config_offline", worker)
        self.assertIn("CARGO_HOME", worker)
        for value in ("/replay", "/run/replay.py", "npm_config_offline", "CARGO_HOME"):
            self.assertNotIn(value, ctrl)

    def test_authenticated_resource_tls(self):
        """A new test issuer, a real TLS exchange, the service pipe, then guest staging."""
        from concurrent.futures import ThreadPoolExecutor
        from datetime import datetime, timedelta, timezone
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        import secrets
        import ssl

        host = "artifacts.example.org"
        token = secrets.token_urlsafe(32)
        payload = secrets.token_bytes(64)
        profile = {
            "resource": {
                "url": f"https://{host}/pinned",
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        }
        (self.tmp / "networks.json").write_text(
            json.dumps({"profiles": {"isolated": {}, "test": profile}})
        )
        key = ec.generate_private_key(ec.SECP256R1())
        now = datetime.now(timezone.utc)
        subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, host)])
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .serial_number(x509.random_serial_number())
            .public_key(key.public_key())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(minutes=5))
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False
            )
            .sign(key, hashes.SHA256())
        ).public_bytes(serialization.Encoding.PEM)
        server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        pem = runpy.run_path(str(ROOT / "egress-policy.py"))["pem_pipe"]
        with (
            pem(cert) as crt,
            pem(
                key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
            ) as secret,
        ):
            server.load_cert_chain(crt, secret)
        client = ssl.create_default_context(cadata=cert.decode("ascii"))
        child = """import os,sys,pathlib
sys.path.insert(0,sys.argv[2])
from cell_workspace import Workspace
import cell_replay as r
os.umask(0o077)
p=pathlib.Path(sys.argv[1])
r.receive(Workspace(p/'demo',p/'keys','a'*32,'default'),r.profile(p,'test'))
"""
        service = [sys.executable, "-IB", "-c", child, str(self.tmp), str(ROOT / "bin")]
        args = SimpleNamespace(network="test", name="demo", workspace=None)

        def exchange(status, body, *, live=False):
            left, right = socket.socketpair()
            left.settimeout(5)
            right.settimeout(5)

            def reply():
                with server.wrap_socket(right, server_side=True) as conn:
                    with conn.makefile("rb") as stream:
                        self.assertEqual(stream.readline(), b"GET /pinned HTTP/1.1\r\n")
                        headers = {}
                        while line := stream.readline():
                            if line == b"\r\n":
                                break
                            k, v = line.split(b":", 1)
                            headers[k.lower()] = v.strip()
                    self.assertEqual(headers[b"host"], host.encode())
                    # Never print even a test token on failure.
                    self.assertTrue(
                        secrets.compare_digest(
                            headers.get(b"authorization", b""),
                            b"Bearer " + token.encode(),
                        )
                    )
                    conn.sendall(
                        f"HTTP/1.1 {status} Test\r\nLocation: https://other.example.org/\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                        + body
                    )

            # Substitute only address resolution, the connected transport,
            # the ephemeral trust root and the interactive token prompt.
            with (
                left,
                right,
                ThreadPoolExecutor(max_workers=1) as pool,
                patch("sys.stdin.isatty", return_value=True),
                patch("getpass.getpass", return_value=token),
                patch("ssl.create_default_context", return_value=client),
                patch(
                    "socket.getaddrinfo",
                    return_value=[(0, 0, 0, 0, ("93.184.216.34", 443))],
                ),
                patch("socket.create_connection", return_value=left) as connect,
            ):
                task = pool.submit(reply)
                try:
                    if live:
                        import cell_reads

                        rule = dict(
                            url=profile["resource"]["url"], max_bytes=len(payload)
                        )
                        if status == 200 and body == payload:
                            self.assertEqual(
                                cell_reads.fetch(rule, token.encode()), payload
                            )
                        else:
                            with self.assertRaises(ValueError):
                                cell_reads.fetch(rule, token.encode())
                    elif status == 200 and body == payload:
                        replay.operator(service, self.tmp, args, None)
                    else:
                        with self.assertRaises(ValueError):
                            replay.download("resource", profile["resource"]["url"])
                finally:
                    task.result()
                connect.assert_called_once_with(("93.184.216.34", 443), timeout=10)

        for status, body in [
            (302, b"redirect"),
            (401, b"denied"),
            (200, token.encode()),
            (200, payload + b"x"),
            (200, payload),
        ]:
            exchange(status, body, live=True)
        exchange(302, b"redirect")
        exchange(401, b"denied")
        exchange(200, token.encode())
        exchange(200, payload)
        with (
            patch("getpass.getpass", side_effect=AssertionError),
            patch("socket.create_connection", side_effect=AssertionError),
        ):
            replay.operator(service, self.tmp, args, None)
        for path in self.w.path.rglob("*"):
            if path.is_file():
                raw = path.read_bytes()
                self.assertFalse(payload in raw or token.encode() in raw)
        transfer = replay.payload(self.w, profile, None)
        self.assertFalse(token.encode() in transfer or host.encode() in transfer)
        guest["stage"](self.tmp, io.BytesIO(transfer))
        folder = self.tmp / "replay"
        self.assertEqual((folder / "resource.bin").read_bytes(), payload)
        self.assertEqual(
            guest["environment"](folder), {"REPLAY_RESOURCE": "/replay/resource.bin"}
        )

    def test_credential_scope(self):
        token = b"synthetic-token"
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("getpass.getpass", return_value=token.decode()),
            patch.object(replay.Fetch, "read", return_value=b"hello") as read,
        ):
            self.assertEqual(
                replay.download("resource", "https://example.org/public"), b"hello"
            )
            read.assert_called_once_with(bearer=token)
            replay.download("npm", "https://registry.npmjs.org/tiny/-/tiny-1.0.0.tgz")
            read.assert_called_with()
            read.return_value = token
            with self.assertRaises(ValueError):
                replay.download("resource", "https://example.org/public")
        item = dict(
            resource=dict(
                url="https://example.org/public",
                sha256=hashlib.sha256(b"hello").hexdigest(),
            )
        )
        replay.prepare(self.w, item, {}, lambda d: b"hello")
        data = replay.payload(self.w, item, None)
        self.assertNotIn(b"example.org", data)
        guest["stage"](self.tmp, io.BytesIO(data))
        self.assertEqual((self.tmp / "replay/resource.bin").read_bytes(), b"hello")


class Network(unittest.TestCase):
    def test_policy(self):
        parse = cli["parse"]
        for flags in (
            "--network ./local.json",
            "--network invalid",
            "--network outage --network replay",
            "--preview 8080",
            "--preview 1023",
            "--incognito --preview 3000",
        ):
            with self.subTest(flags=flags), self.assertRaises(ValueError):
                parse(("run demo " + flags + " --shell").split())
        args = parse("run demo --network outage --preview 18081 --shell".split())
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            replay.select(templates, args, {}, None)
        args = parse("run demo --network outage --exec true".split())
        item, names = replay.select(templates, args, {}, None)
        self.assertEqual(names, [])
        self.assertIn(b"orders", replay.payload(None, item, None))

    def test_combined_policy(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        network = base / "networks.json"
        item = {
            "services": ["cache"],
            "dependencies": True,
            "fixtures": {
                "orders": {"port": 18081, "status": 200, "delay_ms": 100, "body": "{}"}
            },
        }

        def install():
            network.write_text(
                json.dumps({"profiles": {"isolated": {}, "combined": item}})
            )

        install()
        specs = {
            "cache": {"ports": [6666]},
            "db": {"ports": [5555], "worker": {"DB_URL": "local"}},
        }
        select = runpy.run_path(str(templates / "services.py"))["selection"]
        args = SimpleNamespace(network="combined", services=["db"], preview=3000)
        self.assertEqual(
            replay.select(base, args, specs, select), (item, ["cache", "db"])
        )
        self.assertEqual(replay.available(base)["combined"]["fixtures"], 1)
        self.assertNotIn("body", str(replay.available(base)))
        args.preview = 6666
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            replay.select(base, args, specs, select)
        for invalid in (
            {"proxy": "https://example.org"},
            {"resource": {"url": "https://example.org/x", "sha256": "short"}},
            {"fixtures": {"opencode_test": item["fixtures"]["orders"]}},
        ):
            network.write_text(
                json.dumps({"profiles": {"isolated": {}, "combined": invalid}})
            )
            with self.assertRaises(ValueError):
                replay.profile(base, "combined")

    def test_worker_forwarding(self):
        operator = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        args = cli["parse"](
            "run demo --network outage --trace --preview 3000 --shell".split()
        )
        with patch("cell_key_operator.dispatch") as dispatch:
            operator["worker_handoff"](["service"], args, None)
            passed = cli["parse"](dispatch.call_args.args[1])
        self.assertEqual(passed.preview, 3000)
        self.assertTrue(passed.network_trace)
        self.assertEqual(passed.network, "outage")

    def test_preview_requires_a_staged_grant(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = home / "replay"
        folder.mkdir()
        plan = folder / "plan"
        plan.write_text('{"preview":null}')
        with self.assertRaisesRegex(ValueError, "No preview"):
            guest["capture"](home)
        plan.write_text('{"preview":3000}')
        for reply in (b"hello", b"x" * (256 * 1024 + 1)):
            left, right = socket.socketpair()
            server = Mock()
            server.__enter__ = Mock(return_value=server)
            server.__exit__ = Mock(return_value=False)
            server.accept.return_value = (left, None)
            request = folder / "request"
            request.touch()
            with left, right, patch("socket.socket", return_value=server):
                right.sendall(len(reply).to_bytes(4, "big") + reply[:32])
                if len(reply) > 256 * 1024:
                    with self.assertRaisesRegex(ValueError, "Invalid preview"):
                        guest["capture"](home)
                else:
                    self.assertEqual(guest["capture"](home), reply)
                self.assertFalse(request.exists())

    def test_preview_protocol(self):
        capture = Mock(return_value=b"<script>hi</script>")
        server = SimpleNamespace(
            host=b"127.0.0.1:33333", token=b"opaque", capture=capture, after=0
        )
        request = (
            b"GET /opaque HTTP/1.1\r\nHost: 127.0.0.1:33333\r\nCookie: private\r\n\r\n"
        )
        for bad in (
            request.replace(b"opaque", b"other"),
            request.replace(b"GET", b"POST"),
            request.replace(b"127.0.0.1", b"example.org"),
            request.replace(b"Cookie", b"Origin"),
            request.replace(b"Cookie", b"Sec-Fetch-Site"),
        ):
            self.assertFalse(preview.allowed(bad, server.host, server.token))
        a, b = socket.socketpair()
        with a, b:
            b.settimeout(3)
            b.sendall(request)
            preview.Handler(a, None, server)
            result = b.recv(4096)
        capture.assert_called_once_with()
        self.assertIn(b"Content-Type: text/plain", result)
        self.assertIn(b"sandbox; default-src 'none'", result)
        self.assertNotIn(b"private", result)

    def test_preview_disconnect_and_cross_origin_never_capture(self):
        capture = Mock(return_value=b"private")
        server = SimpleNamespace(
            host=b"127.0.0.1:1234", token=b"t", capture=capture, after=0
        )
        start = b"GET /t HTTP/1.1\r\nHost: 127.0.0.1:1234\r\n"
        for suffix in (
            b"",
            b"Origin: https://example.org\r\n\r\n",
            b"Sec-Fetch-Site: cross-site\r\n\r\n",
        ):
            a, b = socket.socketpair()
            with a, b:
                b.sendall(start + suffix)
                b.shutdown(socket.SHUT_WR)
                preview.Handler(a, None, server)
                a.close()
                self.assertEqual(b.recv(100), b"")
        capture.assert_not_called()

    def test_http_preview_and_fixture(self):
        from concurrent.futures import ThreadPoolExecutor

        a, b = socket.socketpair()
        client = Mock(wraps=b)
        client.setsockopt = Mock()  # AF_UNIX has no TCP_NODELAY
        server = Mock()
        server.accept.side_effect = [(a, None), StopIteration]
        row = dict(body="synthetic", status=200, delay_ms=0)
        with (
            a,
            b,
            ThreadPoolExecutor(max_workers=1) as pool,
            patch("socket.create_connection", return_value=client) as connect,
        ):
            b.settimeout(3)
            task = pool.submit(guest["fixture"], server, row)
            self.assertEqual(guest["page"](3000), b"synthetic")
            self.assertEqual(connect.call_args.args[0], ("127.0.0.1", 3000))
            with self.assertRaises(StopIteration):
                task.result()

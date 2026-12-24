import io
import os
import runpy
import subprocess
import sys
import tarfile
import tempfile
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
CLI = ROOT / "bin/cell"


class Fixture(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.env = dict(os.environ, CELL_HOME=str(self.d), TMPDIR=str(self.d))
        self.out = self.d / "out"
        self.out.mkdir()
        (self.out / "a.txt").write_text("file")
        (self.out / "run.command").write_text("skip")
        self.db = self.d / "demo.db"
        self.pack()

    def pack(self, *extra):
        return subprocess.run(
            [
                ROOT / "bin/cell-export-db",
                "--name",
                "demo",
                "--db",
                self.db,
                "--out",
                self.out,
                *extra,
            ],
            env=self.env,
            check=True,
            capture_output=True,
        )

    def show(self, *args):
        return subprocess.run(
            # Unit tests stub only the macOS profile. The smoke tests exercise the real sandbox.
            [
                sys.executable,
                "-B",
                "-c",
                "import runpy,sys; cli=runpy.run_path(sys.argv[1]); fn=cli['show']; fn.__globals__['profile']=lambda *a: []; fn(cli['parse'](sys.argv[2:]))",
                CLI,
                "show",
                self.db,
                *args,
            ],
            env=self.env,
            capture_output=True,
            text=True,
        )

    def test_no_overwrite(self):
        dest = self.d / "dest"
        dest.mkdir()
        (dest / "a.txt").write_text("original")
        self.assertNotEqual(self.show("--extract-all", "--dest", dest).returncode, 0)
        self.assertEqual((dest / "a.txt").read_text(), "original")

    def test_extract(self):
        dest = self.d / "dest"
        r = self.show("--extract-all", "--dest", dest)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((dest / "a.txt").read_text(), "file")
        self.assertFalse((dest / "run.command").exists())

    def test_trace_cap(self):
        f = self.d / "trace"
        f.write_text('{"x":"é"}\n{}\n')
        self.pack("--trace", f, "--max-trace-bytes", "11")
        r = self.show("--info", "--json")
        import json

        self.assertEqual(json.loads(r.stdout)["trace_lines"], "1")

    def test_no_reader_temp(self):
        self.assertEqual(self.show("--verify").returncode, 0)
        self.assertFalse(list(self.d.glob("cell-show.*")))

    def test_reserved(self):
        r = subprocess.run([CLI, "allow", "show"], capture_output=True, env=self.env)
        self.assertNotEqual(r.returncode, 0)

    def test_framing(self):
        self.assertTrue((ROOT / "bin/cell_store.py").exists())
        import cell_store as store

        key = os.urandom(32)
        data = store.seal(b"content", key)
        self.assertEqual(store.unseal(data, key), b"content")
        with self.assertRaises(ValueError):
            store.unseal(data[:-1] + bytes([data[-1] ^ 1]), key)

    def test_ingestion(self):
        self.assertTrue((ROOT / "bin/cell_store.py").exists())
        import cell_store as store

        s = io.BytesIO()
        with tarfile.open(fileobj=s, mode="w", format=tarfile.USTAR_FORMAT) as tar:
            tar.add(self.out, arcname="out")
        for limit, markers in [(2, []), (100, [b"file"])]:
            s.seek(0)
            with self.assertRaises(ValueError):
                store.archive(s, 10, limit, markers)
        s.seek(0)
        self.assertEqual(len(store.archive(s, 10, 100, [])), 2)

    def test_policy(self):
        cli = runpy.run_path(str(CLI))
        (self.d / "allow.txt").write_text("")
        with self.assertRaises(ValueError):
            cli["allow"](
                self.d, cli["parse"](["allow", "demo", "github.com/example/repo"])
            )

    def test_review(self):
        (self.out / "fake.txt").write_bytes(b"\x7fELF\0payload")
        (self.out / "instructions.md").write_text("hello\x1b[31m")
        (self.out / "tool.py").write_text("print(1)")
        self.pack()
        r = self.show("--review", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = {row["path"]: row for row in json.loads(r.stdout)}
        self.assertEqual(rows["a.txt"]["decision"], "text")
        for name in ("fake.txt", "instructions.md", "tool.py", "run.command"):
            self.assertEqual(rows[name]["decision"], "hold")
        dest = self.d / "released"
        r = self.show("--extract-all", "--dest", dest)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([x.name for x in dest.iterdir()], ["a.txt"])
        for digest in ["a" * 64, rows["tool.py"]["sha256"]]:
            r = self.show(
                "--extract", "tool.py", "--approve-sha256", digest, "--dest", dest
            )
            self.assertEqual(r.returncode == 0, digest == rows["tool.py"]["sha256"])
        self.assertEqual((dest / "tool.py").stat().st_mode & 0o777, 0o600)

    def test_sealed_read(self):
        import cell_store as store

        key = os.urandom(32)
        k = self.d / "review.key"
        k.write_text(key.hex())
        body = store.seal(self.db.read_bytes(), key)
        self.db = self.d / "test.db.enc"
        self.db.write_bytes(body)
        result = self.show("--key", k, "--verify")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.db.write_bytes(body[:-1])
        self.assertNotEqual(self.show("--key", k, "--verify").returncode, 0)
        self.assertFalse(list(self.d.glob("cell-show.*")))

    def test_guest(self):
        self.assertNotIn("nft flush", (ROOT / "bin/cell-egress-test").read_text())
        self.assertIn("cell-check", (ROOT / "templates/provision.sh").read_text())
        self.assertNotIn("NOPASSWD: /sbin/pfctl", (ROOT / "setup-host.sh").read_text())

    def test_package(self):
        import cell_audit as audit
        import cell_store as store
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

        key = Ed25519PrivateKey.generate()
        pub = self.d / "pub"
        pub.write_bytes(
            key.public_key().public_bytes(
                Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
            )
        )
        summary = dict(
            generation="g",
            cell="demo",
            model="demo",
            manifest=store.manifest([]),
            audit=store.SHA(b""),
            trace=store.SHA(b""),
            tip="",
            evidence={},
        )
        data, _ = store.database(
            [],
            "demo",
            "demo",
            logs={"summary": audit.signed(summary, key)},
            extra={"generation": "g"},
        )
        self.db.write_bytes(data)
        r = self.show("--verify", "--audit-pub", pub)
        self.assertEqual(r.returncode, 0, r.stderr)
        pub.write_bytes(
            Ed25519PrivateKey.generate()
            .public_key()
            .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        )
        self.assertNotEqual(self.show("--verify", "--audit-pub", pub).returncode, 0)

from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
app = runpy.run_path(str(ROOT / "bin/cell"))
env = app["main"].__globals__


class Recovery(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cells/acme"
        self.keys = self.home / "keys"
        self.root.mkdir(parents=True)
        self.keys.mkdir()
        self.generation = "9" * 32
        (self.keys / "acme.trace.key").write_bytes(b"a" * 32)
        self.w = self.workspace("default")
        self.w.add_input("file.txt", b"private-input")
        self.w.checkpoint(
            {"folder": None, "folder/plan.txt": b"private-output"},
            "f" * 32,
            b'[["user","private-chat"]]',
            "e" * 32,
        )
        self.key = app["Ed25519PrivateKey"].generate()
        self.recovery = env["cell_recovery"]

    def workspace(self, label):
        return app["Workspace"](
            self.root, self.keys, self.generation, label, create=True
        )

    def test_restriction_survives_rollback_and_encrypted_backup(self):
        self.w.snapshot()
        self.w.set_trust("local")
        self.w.rollback()
        self.assertEqual(self.w.trust(), "local")
        secret = b"test-backup-password"
        blob = self.recovery.backup(self.w, "acme", secret)
        record = self.recovery.open_backup(blob, "acme", secret)
        restored = self.recovery.restore(
            self.root, self.keys, self.generation, "copy", record, []
        )
        self.assertEqual(restored.trust(), "local")
        restored.set_trust("configured")
        self.assertEqual(restored.trust(), "configured")
        with self.assertRaisesRegex(ValueError, "inference policy"):
            restored.set_trust("any")

    def test_workspace_titles_encrypted_and_pruned(self):
        cid = "a" * 32
        self.w.checkpoint_chat(
            None, {cid: (b'[["user","question"]]', "Private topic")}, "b" * 32
        )
        secret = b"synthetic-backup-passphrase"
        blob = self.recovery.backup(self.w, "acme", secret)
        self.assertNotIn(b"Private topic", blob)
        record = self.recovery.open_backup(blob, "acme", secret)
        restored = self.recovery.restore(
            self.root, self.keys, self.generation, "copy", record, []
        )
        self.assertEqual(restored._index()["chat_titles"], {cid: "Private topic"})
        restored.delete_chat(cid)
        self.assertNotIn(cid, restored._index()["chat_titles"])
        record["chat_titles"][cid] = "bad\x1btitle"
        with self.assertRaisesRegex(ValueError, "chat titles"):
            self.recovery.restore(
                self.root, self.keys, self.generation, "bad", record, []
            )

    def test_chat_number_gaps_survive_backup_and_restore(self):
        for n in range(1, 4):
            self.w.checkpoint_chat(
                str(n) * 32, b'[["user","example"]]', str(n + 4) * 32
            )
        self.w.delete_chat("1" * 32)
        self.w.delete_chat("3" * 32)
        secret = b"test-backup-password"
        blob = self.recovery.backup(self.w, "acme", secret)
        record = self.recovery.open_backup(blob, "acme", secret)
        restored = self.recovery.restore(
            self.root, self.keys, self.generation, "copy", record, []
        )
        restored.checkpoint_chat("4" * 32, b'[["user","example"]]', "8" * 32)
        self.assertEqual([n for _, n, _ in restored.chat_rows()], [5, 3, 1])

    def test_restore_rotates_keys_and_excludes_outbox(self):
        packed = self.recovery.backup(self.w, "acme", b"unique-private-password")
        for raw in (b"private-input", b"private-output", b"private-chat", b"acme"):
            self.assertNotIn(raw, packed)
        record = self.recovery.open_backup(packed, "acme", b"unique-private-password")
        original = self.w
        self.keys = self.home / "replacement"
        self.keys.mkdir()
        (self.keys / "acme.trace.key").write_bytes(b"b" * 32)
        self.root = self.home / "replacement-cells/acme"
        self.root.mkdir(parents=True)
        self.generation = "0" * 32
        restored = self.recovery.restore(
            self.root, self.keys, self.generation, "restored", record, []
        )
        self.assertEqual(restored.files(), original.files())
        self.assertEqual(restored.history("f" * 32), original.history("f" * 32))
        self.assertEqual(restored.inputs(), original.inputs())
        self.assertFalse(restored.sessions())
        with self.assertRaises(ValueError):
            self.recovery.restore(
                self.root, self.keys, self.generation, "restored", record, []
            )

    def test_corruption_wrong_scope_and_secret(self):
        pw = b"long-enough-example"
        blob = self.recovery.backup(self.w, "acme", pw)
        for raw, name, key in (
            (blob, "peer", pw),
            (blob, "acme", b"wrong-password-123"),
            (blob[:-4], "acme", pw),
        ):
            with self.assertRaises(ValueError):
                self.recovery.open_backup(raw, name, key)

    def test_failed_restore_invisible(self):
        record = self.recovery.contents(self.w, "acme")
        for contents, markers in (
            (record, [b"private"]),
            (dict(record, name="peer"), []),
        ):
            with self.assertRaises(ValueError):
                self.recovery.restore(
                    self.root, self.keys, self.generation, "bad", contents, markers
                )
        with patch.object(
            app["Workspace"], "_put", side_effect=OSError(28, "disk full")
        ):
            with self.assertRaises(OSError):
                self.recovery.restore(
                    self.root, self.keys, self.generation, "bad", record, []
                )
        self.assertEqual(
            app["Workspace"].labels(self.root, self.keys, self.generation), ["default"]
        )
        self.assertEqual(self.w.files()["folder/plan.txt"], b"private-output")

    def test_checkpoint(self):
        self.w.snapshot()
        self.w.checkpoint({}, None, None, "b" * 32)
        token = self.recovery.anchor(self.w, self.key)
        self.recovery.check_anchor(self.w, self.key.public_key(), token)
        self.w.checkpoint({}, None, None, "c" * 32)
        self.recovery.check_anchor(self.w, self.key.public_key(), token)
        self.w.rollback()
        with self.assertRaisesRegex(ValueError, "rollback"):
            self.recovery.check_anchor(self.w, self.key.public_key(), token)
        with self.assertRaises(ValueError):
            self.recovery.check_anchor(self.w, self.key.public_key(), token[:-4])

    def test_recovery_faults(self):
        self.assertTrue(
            self.recovery.assess(
                self.w,
                self.key.public_key(),
                None,
                app["workspace_scope"]({"generation": self.generation}, self.w),
            )["healthy"]
        )
        (self.w.path / "trace.enc").write_bytes(b"partial")
        self.assertFalse(
            self.recovery.assess(self.w, self.key.public_key(), None, "x")["healthy"]
        )
        (self.w.path / "trace.enc").unlink()
        next((self.w.path / "objects").iterdir()).write_bytes(b"corrupt")
        self.assertFalse(
            self.recovery.assess(self.w, self.key.public_key(), None, "x")["healthy"]
        )

    def test_backup_cli(self):
        import sys
        import io
        import json
        import contextlib

        config = dict(
            name="acme",
            schema=3,
            generation=self.generation,
            pilot_chat=True,
            model="test",
        )
        (self.root / "config.json").write_text(json.dumps(config))
        (self.keys / "acme.audit.pub").write_bytes(
            self.key.public_key().public_bytes(
                app["Encoding"].PEM, app["PublicFormat"].SubjectPublicKeyInfo
            )
        )
        (self.keys / "acme.audit.key").write_bytes(
            self.key.private_bytes(
                app["Encoding"].PEM, app["PrivateFormat"].PKCS8, app["NoEncryption"]()
            )
        )

        def invoke(*args, stdin=b""):
            out = io.TextIOWrapper(io.BytesIO(), write_through=True)
            with (
                patch.object(sys, "argv", ["cell", *args]),
                patch.object(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin))),
                contextlib.redirect_stdout(out),
            ):
                app["main"]()
            return out.buffer.getvalue()

        with (
            patch.dict(
                env,
                HOME=self.home,
                KEYS=self.keys,
                CELLS=self.home / "cells",
                ARCHIVE=self.home / "archive",
                state=lambda vm: "Stopped",
            ),
            patch("resource.setrlimit"),
            patch.object(
                self.recovery, "password", return_value=b"test-backup-passphrase"
            ),
        ):
            blob = invoke("backup", "acme")
            self.assertTrue(blob.startswith(self.recovery.MAGIC))
            invoke("restore", "acme", "restored", stdin=blob)
            self.assertTrue(json.loads(invoke("recovery", "acme", "--json"))["healthy"])
            token = invoke("checkpoint", "acme")
            self.assertIn(b"PASS", invoke("checkpoint", "acme", "--check", stdin=token))
            (self.w.path / "index.enc").write_bytes(b"damaged")
            with self.assertRaises(SystemExit) as caught:
                invoke("recovery", "acme", "--json")
            self.assertEqual(caught.exception.code, 1)

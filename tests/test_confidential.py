"""Synthetic retained state, no vault, provider or VM access."""

import io
import errno
import json
import os
from pathlib import Path
import runpy
import tempfile
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
op = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
env = cli["dispatch"].__globals__
keys = cli["cell_keys"]
import cell_audit  # noqa: E402
import cell_workspace as storage  # noqa: E402
import cell_key_operator as operator  # noqa: E402
from cell_store import SHA  # noqa: E402

GEN = "1" * 32
RUN = "2" * 32
CHAT = "3" * 32
LIMITS = SimpleNamespace(max_bytes=4096, max_files=10)


class Confidential(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(cli["cell_linux"], "isolate"))
        self.home = Path(self.temp).resolve()
        self.root = self.home / "cells" / "pilot"
        self.keys = self.home / "keys"
        self.keys.mkdir()
        (self.root / "state").mkdir(parents=True)
        self.path = self.keys / "pilot.trace.key"
        self.master = os.urandom(32)
        cli["save"](self.path, self.master)
        self.config = dict(
            generation=GEN, name="pilot", schema=3, model="demo", port=52000, ssh=52001
        )
        (self.root / "config.json").write_text(json.dumps(self.config))
        self.inv = {"cell-pilot": "Stopped"}
        self.lima = Mock(side_effect=lambda *args: self.inv.pop(args[-1]))
        self.enterContext(
            patch.dict(
                env,
                HOME=self.home,
                KEYS=self.keys,
                CELLS=self.home / "cells",
                ARCHIVE=self.home / "archive",
                state=lambda vm: self.inv.get(vm, "missing"),
                lima=self.lima,
            )
        )
        self.token = keys.incoming.set((None, None))
        self.addCleanup(keys.incoming.reset, self.token)
        self.w = cli["workspace_for"](self.root, self.config, create=True)
        self.w.checkpoint(
            {"private.txt": b"private fixture text"},
            CHAT,
            b'[["user","private fixture chat"]]',
            RUN,
        )
        self.data = b"private fixture report"
        self.rows = [
            (
                "report.md",
                "file",
                0o600,
                len(self.data),
                0,
                "text/markdown",
                SHA(self.data),
                None,
                self.data,
            )
        ]
        self.api = SimpleNamespace(
            read_binding=op["read_binding"],
            save_binding=op["save_binding"],
            binding_path=lambda *a: self.home / "bindings.json",
            check_recording=Mock(),
        )

    def run_cli(self, *argv):
        with patch("sys.stdout", io.StringIO()) as out:
            cli["dispatch"](cli["parse"](list(argv)))
            return out.getvalue()

    def service_env(self):
        # A fresh interpreter cannot inherit setUp's state mock. Linux checks
        # the inventory even when there is no disposable VM directory.
        tools = self.home / "bin"
        tools.mkdir()
        lima = tools / "limactl"
        lima.write_text(
            '#!/bin/sh\n'
            '[ "$#" = 3 ] && [ "$1" = list ] && [ "$2" = --format ] || exit 64\n'
            'echo "cell-pilot Stopped"\n'
        )
        lima.chmod(0o700)
        return {"CELL_HOME": str(self.home), "PATH": str(tools)}

    def key_info(self, label="default"):
        return json.loads(
            self.run_cli("keys", "status", "pilot", "--json", "--scope", label)
        )[label]

    def operator_command(self, *args):
        # Exercise the real parser, operator preflight, framing and service.
        def query(command, **kw):
            _, *argv = command
            return Mock(returncode=0, stdout=self.run_cli(*argv))

        argv = list(args)
        with patch("subprocess.run", side_effect=query):
            payload = operator.prepare(
                self.api, ["service"], "launcher", cli["parse"](argv.copy()), argv
            )
        return argv, payload

    def receive(self, payload):
        fd, writer = os.pipe()
        with os.fdopen(writer, "wb") as stream:
            stream.write(payload + b"next input")
        with os.fdopen(fd, "rb") as stream:
            keys.incoming.set(keys.receive(fd))
            self.assertEqual(stream.read(), b"next input")

    def test_workspace_tables_keep_chat_text_and_keys_private(self):
        def show(*argv):
            out = io.StringIO()
            out.isatty = lambda: True
            with patch("sys.stdout", out):
                cli["dispatch"](cli["parse"](["workspace", *argv]))
            return out.getvalue()

        summary = show("ls", "pilot")
        self.assertIn("Cell key", summary)
        self.assertNotIn(RUN, summary)
        listing = show("chats", "pilot")
        self.assertIn("latest", listing)
        self.assertIn("just now", listing)
        self.assertNotIn(CHAT, listing)
        self.assertNotIn("private fixture", listing)
        self.assertEqual(show("chats", "pilot", "--ids").strip(), CHAT)
        self.w.rekey(
            self.root,
            self.keys,
            "default",
            self.key_info()["revision"],
            "1password",
            os.urandom(32),
        )
        summary = show("ls", "pilot")
        self.assertIn("1Password", summary)
        self.assertIn("locked", summary)
        self.assertNotIn(self.key_info()["id"][:12], summary)

    def test_interactive_protect_then_unprotect_defaults_to_default(self):
        self.addCleanup(keys.scoped.reset, keys.scoped.set(None))
        chosen = []

        def op_command(*args, payload=None):
            if args[0] == "account":
                return json.dumps(
                    [dict(account_uuid=i * 26, url=f"https://{i}.test") for i in "ab"]
                )
            if args[0] == "vault":
                self.assertIn("b" * 26, args)
                return json.dumps(
                    [dict(id="x" * 26, name="Personal"), dict(id="y" * 26, name="Dev")]
                )
            self.assertIn("y" * 26, args)
            chosen.append(json.loads(payload)["fields"][0]["value"].encode())
            return json.dumps(dict(id="z" * 26))

        self.api.op = op_command
        self.api.vault_key = lambda *a: chosen[0]
        with (
            patch.object(sys.stderr, "isatty", return_value=True),
            patch.object(operator, "ask", side_effect=["2", "2", "n"]),
            self.assertRaises(SystemExit),
        ):
            self.operator_command("workspace", "protect", "pilot")
        self.assertFalse(chosen)
        with (
            patch.object(sys.stderr, "isatty", return_value=True),
            patch.object(operator, "ask", side_effect=["2", "2", "y"]),
        ):
            argv, payload = self.operator_command("workspace", "protect", "pilot")
        self.receive(payload)
        self.run_cli(*argv)
        self.assertEqual(self.key_info()["backend"], "1password")
        with self.assertRaises(SystemExit) as done:
            self.operator_command("workspace", "protect", "pilot")
        self.assertEqual(done.exception.code, 0)
        self.assertEqual(len(chosen), 1)
        with (
            patch.object(sys.stderr, "isatty", return_value=True),
            patch.object(operator, "ask", return_value="y"),
        ):
            argv, payload = self.operator_command("workspace", "unprotect", "pilot")
        self.receive(payload)
        self.run_cli(*argv)
        self.assertEqual(self.key_info()["backend"], "cell")
        self.assertIn(CHAT, self.run_cli("workspace", "chats", "pilot"))

    def test_protected_creation_and_restore_have_no_automatic_intermediate(self):
        self.addCleanup(keys.scoped.reset, keys.scoped.set(None))
        secret = os.urandom(32)
        binding = dict(
            account="a" * 26,
            reference="op://" + "b" * 26 + "/" + "c" * 26 + "/credential",
        )
        with patch.object(operator, "new_vault_key", return_value=(binding, secret)):
            argv, payload = self.operator_command(
                "workspace", "new", "pilot", "protected", "--protect"
            )
        self.receive(payload)
        self.run_cli(*argv)
        self.assertEqual(self.key_info("protected")["backend"], "1password")
        with self.assertRaisesRegex(ValueError, "1Password"):
            cli["workspace_for"](self.root, self.config, "protected")
        self.api.vault_key = lambda *args: secret.hex().encode()
        self.receive(
            self.operator_command("workspace", "chats", "pilot", "protected")[1]
        )
        w = cli["workspace_for"](self.root, self.config, "protected")
        w.checkpoint(self.w.files(), CHAT, self.w.history(CHAT), RUN)
        record = cli["cell_recovery"].contents(w, "pilot")
        args = (self.root, self.keys, GEN, "restored", record, [])
        with self.assertRaisesRegex(ValueError, "--protect"):
            cli["cell_recovery"].restore(*args)
        self.assertNotIn("restored", cli["Workspace"].labels(self.root, self.keys, GEN))
        restored = cli["cell_recovery"].restore(*args, external=os.urandom(32))
        self.assertTrue(restored.protected)
        self.assertEqual(restored.chat_rows(), w.chat_rows())
        self.assertEqual(restored.files(), w.files())

    def test_scoped_vault_rekey_and_automatic_unlock(self):
        self.addCleanup(keys.scoped.reset, keys.scoped.set(None))
        self.run_cli("workspace", "new", "pilot", "books")
        book = cli["workspace_for"](self.root, self.config, "books")
        book.checkpoint({"test.txt": b"fixture"}, CHAT, b"chat", RUN)
        book.save_outbox(RUN, self.rows)
        before = book._index()
        original = self.w.trace_key
        secret = os.urandom(32)
        binding = dict(account="A", reference="op://B/C/credential")
        self.api.vault_key = Mock(return_value=secret.hex().encode())
        with patch.object(operator, "new_vault_key", return_value=(binding, secret)):
            argv, payload = self.operator_command(
                "workspace",
                "rekey",
                "pilot",
                "books",
                "--to",
                "1password",
                "--vault",
                "Dev",
            )
        self.assertNotIn("Dev", argv)
        self.assertNotIn(secret.hex(), " ".join(argv))
        self.receive(payload)
        self.assertIn("Rekeyed", self.run_cli(*argv))
        keys.incoming.set((None, None))
        self.assertFalse(book.path.exists())
        self.assertEqual(
            cli["workspace_for"](self.root, self.config).trace_key, original
        )
        self.assertIn(
            "books locked 1password", self.run_cli("workspace", "ls", "pilot")
        )
        with self.assertRaisesRegex(ValueError, "1Password"):
            self.run_cli("chats", "pilot", "books")
        for command in (
            ["run", "pilot", "--incognito"],
            ["run", "pilot"],
            ["workspace", "ls", "pilot"],
        ):
            self.assertIsNone(self.operator_command(*command)[1])
        self.api.vault_key.assert_not_called()
        _, payload = self.operator_command("run", "pilot", "-w", "books")
        self.api.vault_key.assert_called_once_with("A", binding["reference"])
        self.receive(payload)
        new = cli["workspace_for"](self.root, self.config, "books")
        self.assertEqual(new._index(), before)
        self.assertEqual(new.id, book.id)
        self.assertNotEqual(new.trace_key, book.trace_key)
        self.assertEqual(new.history(CHAT), b"chat")
        self.assertEqual(new.outbox(RUN, LIMITS, []), self.rows)
        self.assertEqual(new.files(), {"test.txt": b"fixture"})
        for path in self.home.rglob("*"):
            if path.is_file():
                self.assertNotIn(secret.hex().encode(), path.read_bytes())
                self.assertNotIn(secret, path.read_bytes())
        self.api.vault_key.return_value = os.urandom(32).hex().encode()
        with self.assertRaisesRegex(ValueError, "changed"):
            self.operator_command("workspace", "chats", "pilot", "books")
        self.api.vault_key.return_value = secret.hex().encode()
        argv, payload = self.operator_command(
            "workspace", "rekey", "pilot", "books", "--to", "cell"
        )
        self.receive(payload)
        self.run_cli(*argv)
        keys.scoped.set(None)
        self.assertIn(CHAT, self.run_cli("chats", "pilot", "books"))
        self.assertIsNone(self.operator_command("run", "pilot", "-w", "books")[1])

    def test_external_cell_and_workspace_keys_use_separate_pipe_slots(self):
        # Exercise the service in a separate process with a synthetic vault.
        item = os.urandom(32)
        wrapping = os.urandom(32)
        self.w.rekey(
            self.root,
            self.keys,
            "default",
            self.key_info()["revision"],
            "1password",
            item,
        )
        keys.incoming.set((None, wrapping))
        keys.migrate(self.path, GEN, "file", SHA(self.master))
        command = [sys.executable, "-IB", str(ROOT / "bin/cell"), "--workspace-pipe"]
        service_env = self.service_env()
        for cell, selected, success in (
            (wrapping, [item], True),
            (wrapping, [], False),
            (None, [item], False),
            (wrapping, [os.urandom(32)], False),
        ):
            result = subprocess.run(
                [*command, "workspace", "chats", "pilot", "default"],
                input=keys.frame(cell, None, selected),
                capture_output=True,
                env=service_env,
            )
            self.assertEqual(result.returncode == 0, success, result.stderr)
            self.assertEqual(CHAT.encode() in result.stdout, success)
            for raw in (item, wrapping):
                self.assertNotIn(raw.hex().encode(), result.stdout + result.stderr)

    def test_rekey_early_refusal_and_bad_snapshot_leave_original_intact(self):
        argv = [
            "workspace",
            "rekey",
            "pilot",
            "default",
            "--to",
            "1password",
            "--vault",
            "Dev",
        ]
        with patch.object(operator, "new_vault_key", side_effect=AssertionError):
            self.inv["cell-pilot"] = "Running"
            with self.assertRaisesRegex(ValueError, "Stop the cell"):
                self.operator_command(*argv)
            self.inv["cell-pilot"] = "Stopped"
            argv[3] = "absent"
            with self.assertRaisesRegex(ValueError, "unknown workspace"):
                self.operator_command(*argv)
        before = self.key_info()
        (self.w.path / "snapshot.enc").write_bytes(b"damaged")
        with self.assertRaisesRegex(ValueError, "unknown workspace format"):
            self.w.rekey(self.root, self.keys, "default", before["revision"], "cell")
        self.assertEqual(before, self.key_info())
        self.assertIn(CHAT, self.run_cli("chats", "pilot"))

    def test_legacy_rekey_preserves_trace_anchor_snapshot_and_prior(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        # Simulate a pre-envelope registry and original purpose-derived keys.
        w = self.w
        reg, master, key, context = storage._registry(self.root, self.keys, GEN)
        reg["default"] = w.id
        storage._write(
            w.path.parent / "registry.enc", storage.encode(reg), key, context
        )
        w._configure(w.path.parent, storage._descriptor(w.id), master)
        w._publish(dict(files={}, chat={}, input={}, sessions=[]))
        w.snapshot()
        w.checkpoint({"notes.txt": b"page"}, CHAT, b"old", RUN)
        w.snapshot()
        w.checkpoint({"notes.txt": b"new"}, CHAT, b"later", "5" * 32)
        w.rollback()
        signer = Ed25519PrivateKey.generate()
        cell_audit.append(
            w.path, signer, GEN, "policy", {}, {"msg": "trace data"}, w.trace_key
        )
        token = cli["cell_recovery"].anchor(w, signer)
        old_trace = (w.path / "trace.enc").read_bytes()
        meta = self.key_info()
        self.assertEqual(meta["backend"], "legacy")
        w.rekey(self.root, self.keys, "default", meta["revision"], "cell")
        new = cli["workspace_for"](self.root, self.config)
        self.assertEqual(self.key_info()["backend"], "cell")
        self.assertEqual(new.history(CHAT), b"old")
        self.assertNotEqual(old_trace, (new.path / "trace.enc").read_bytes())
        self.assertIn(b"trace data", cell_audit.open_trace(new.path, new.trace_key))
        self.assertNotEqual(new.trace_key, w.trace_key)
        self.assertEqual(new.check_rollback(), new._index())
        self.assertEqual(
            new._get("chat", new._verified_index("prior")["chat"][CHAT]), b"later"
        )
        cli["cell_recovery"].check_anchor(new, signer.public_key(), token)
        with self.assertRaisesRegex(ValueError, "changed"):
            new.rekey(self.root, self.keys, "default", meta["revision"], "cell")

    def test_rekey_preserves_sealed_traces_and_retention(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        w = self.w
        key = Ed25519PrivateKey.generate()
        for n in range(3):
            cell_audit.append(
                w.path,
                key,
                GEN,
                "policy",
                dict(kind="start", attempt=n),
                {"msg": str(n)},
                w.trace_key,
            )
            if n < 2:
                with patch.object(cell_audit, "SEGMENT_BYTES", 1):
                    cell_audit.rotate_trace(w.path, key.public_key(), GEN)
        cell_audit.prune_segments(w.path, key, GEN, 1)
        old = cell_audit.segments(w.path)[0][1].read_bytes()
        w.rekey(self.root, self.keys, "default", self.key_info()["revision"], "cell")
        new = cli["workspace_for"](self.root, self.config)
        self.assertNotEqual(cell_audit.segments(new.path)[0][1].read_bytes(), old)
        result = cell_audit.check(
            (new.path / "host-audit.jsonl").read_bytes(),
            cell_audit.TraceRecords(new.path, new.trace_key),
            (new.path / "head.json").read_bytes(),
            key.public_key(),
            GEN,
            "policy",
            False,
            allow_retention=True,
        )
        self.assertEqual(result["pruned_records"], 1)
        self.assertEqual(result["incomplete"], 3)

    def test_rekey_interruption_before_and_after_commit(self):
        args = [self.root, self.keys, "default", self.key_info()["revision"], "cell"]
        with (
            patch.object(storage, "_sync_dir", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            self.w.rekey(*args)
        self.assertEqual(
            cli["workspace_for"](self.root, self.config).trace_key, self.w.trace_key
        )
        with (
            patch.object(storage.shutil, "rmtree", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            self.w.rekey(*args)
        meta = self.key_info()
        self.assertTrue(meta["pending"])
        self.assertIn("--cleanup", self.run_cli("workspace", "ls", "pilot"))
        new = cli["workspace_for"](self.root, self.config)
        self.assertNotEqual(new.trace_key, self.w.trace_key)
        self.assertEqual(new.files(), self.w.files())
        argv, _ = self.operator_command(
            "workspace", "rekey", "pilot", "default", "--cleanup"
        )
        self.run_cli(*argv)
        self.assertFalse(self.w.path.exists())
        self.assertFalse(self.key_info()["pending"])
        self.assertIn(CHAT, self.run_cli("chats", "pilot"))

    def test_missing_or_damaged_envelope_never_falls_back(self):
        reg, _, key, context = storage._registry(self.root, self.keys, GEN)
        meta = reg["default"]
        meta["wrapped"] = "0" * 120
        storage._write(
            self.w.path.parent / "registry.enc", storage.encode(reg), key, context
        )
        with self.assertRaisesRegex(ValueError, "authentication failed"):
            cli["workspace_for"](self.root, self.config)

    def test_workspace_delete_preserves_other_state(self):
        self.run_cli("workspace", "new", "pilot", "books")
        w = cli["workspace_for"](self.root, self.config, "books")
        self.assertTrue(w.unused())
        w.add_input("sample.txt", b"fixture")
        self.assertFalse(w.unused())
        cmd = ("workspace", "delete", "pilot", "books")
        self.assertIn("Preview", self.run_cli(*cmd, "--dry-run"))
        with (
            patch.dict(env, interactive_setup=lambda: True),
            patch("sys.stdin", io.StringIO("wrong\nbooks\n")),
        ):
            with self.assertRaises(SystemExit):
                self.run_cli(*cmd)
            self.assertTrue(w.path.exists())
            self.run_cli(*cmd)
        self.assertFalse(w.path.exists())
        self.assertEqual(
            cli["Workspace"].labels(self.root, self.keys, GEN), ["default"]
        )
        self.assertIn("private.txt", self.w.files())
        self.lima.assert_not_called()

    def test_model_change_requires_unused_workspaces(self):
        with patch.dict(
            env,
            policy=lambda _: {"profile": "locked-v2", "deployments": [{}]},
            require_backend=lambda _: None,
        ):
            with self.assertRaisesRegex(ValueError, "bound to the current model"):
                self.run_cli("model", "set", "pilot", "kimi")
            self.assertEqual(cli["cfg"](self.root)["model"], "demo")

    def test_config_display_and_export(self):
        expected = self.run_cli("config", "pilot")
        self.assertEqual(self.run_cli("config", "export", "pilot"), expected)
        self.assertEqual(
            json.loads(self.run_cli("config", "show", "pilot", "--json"))["model"],
            "demo",
        )
        self.assertIn(
            f"cell delete pilot --confirm {GEN}",
            self.run_cli("delete", "pilot", "--dry-run"),
        )
        self.assertTrue(self.root.exists())

    def test_qualifier_uses_real_outbox_notice_and_encrypted_export(self):
        qualify = runpy.run_path(str(ROOT / "scripts/qualify-release"))
        workspace = self.w
        data = b"synthetic report\n"
        rows = [
            (
                "report.md",
                "file",
                0o600,
                len(data),
                0,
                "text/markdown",
                SHA(data),
                None,
                data,
            )
        ]

        def command(_, action, *args, **kwargs):
            with patch("sys.stderr", io.StringIO()) as errors:
                if action == "run":
                    request = cli["parse"]([action, *args])
                    self.assertEqual(request.cmd, "exec")
                    self.assertEqual(request.template, "acme")
                    self.assertEqual(request.policy.workspace, "default")
                    cli["collect_outbox"](self.root, LIMITS, [], workspace, RUN)
                    self.assertIn("cell export pilot --list", errors.getvalue())
                    return errors.getvalue().encode()
                if action == "export":
                    import cell_export

                    request = cli["parse"]([action, *args])
                    packet = cli["review_output"](self.root, self.config, request, 0)
                    sid, entries = cell_export.unpack(packet, request.session)
                    self.assertEqual(sid, RUN)
                    self.assertTrue(request.yes)
                    source = request.paths[0] if len(request.paths) == 2 else "."
                    cell_export.publish(
                        request.paths[-1], cell_export.selection(entries, source)
                    )
                    return b""
                self.assertEqual(action, "data")
                return self.run_cli(action, *args).encode()

        check = qualify["deliverable"]
        with (
            patch.dict(check.__globals__, run=command),
            patch.dict(env, ingest=Mock(return_value=rows), approve_access=Mock()),
        ):
            check("pilot", "acme")
        self.lima.assert_not_called()
        archive = self.root / "export" / "deliverables.db.enc"
        self.assertNotIn(data, archive.read_bytes())

    def test_plain_export_requires_complete_or_explicit_session(self):
        import cell_export

        def output(*extra):
            args = cli["parse"](["export", "pilot", "operator", *extra])
            return cell_export.unpack(
                cli["review_output"](self.root, self.config, args, 0)
            )

        self.w.save_outbox(RUN, self.rows)
        with patch.dict(env, rotation=lambda: []):
            self.assertEqual(output(), (RUN, {"report.md": self.data}))
            second = "3" * 32
            self.w.checkpoint({}, None, None, second)
            with self.assertRaisesRegex(ValueError, "No completed outbox"):
                output()
            self.w.save_outbox(second, [])
            with self.assertRaisesRegex(ValueError, "No completed outbox"):
                output()
            self.assertEqual(output("--session", RUN), (RUN, {"report.md": self.data}))
        self.lima.assert_not_called()

    def test_export_outbox_without_boot_and_legacy_selection(self):
        with self.assertRaisesRegex(ValueError, "no saved outbox"):
            self.w.outbox(RUN, LIMITS, [])
        self.w.save_outbox(RUN, self.rows)
        self.w.checkpoint({}, CHAT, None, "4" * 32)
        self.assertEqual(self.w.outbox(RUN, LIMITS, []), self.rows)
        with self.assertRaisesRegex(ValueError, "canary"):
            self.w.outbox(RUN, LIMITS, [b"fixture"])
        with self.assertRaisesRegex(ValueError, "quota"):
            self.w.outbox(RUN, SimpleNamespace(max_bytes=1, max_files=2), [])
        with patch.dict(
            env, approve_access=Mock(), session=Mock(side_effect=AssertionError)
        ):
            self.run_cli(
                "data", "export", "pilot", "--deliverables-only", "--session", RUN
            )
        self.lima.assert_not_called()
        for file in self.root.rglob("*"):
            if file.is_file():
                self.assertNotIn(b"private fixture", file.read_bytes())
                self.assertNotIn(b"report.md", file.read_bytes())
        with self.assertRaisesRegex(ValueError, "already sealed"):
            self.w.save_outbox(RUN, self.rows)
        index = self.w._index()
        ref = index["outboxes"][RUN][0][-1]
        (self.w.path / "objects" / ref[0]).write_bytes(b"changed")
        with self.assertRaises(ValueError):
            self.w.outbox(RUN, LIMITS, [])
        self.assertIsNone(self.w.outbox("7" * 32, LIMITS, []))

    def test_file_round_trip_via_operator_and_service(self):
        self.w.save_outbox(RUN, self.rows)
        path = self.home / "key with spaces"
        argv = ["keys", "migrate", "pilot", "--key-file", str(path)]
        status = self.run_cli("keys", "status", "pilot", "--json")
        with patch("subprocess.run", return_value=Mock(returncode=0, stdout=status)):
            payload = operator.prepare(
                self.api, ["service"], "launcher", cli["parse"](argv.copy()), argv
            )
        self.assertNotIn(str(path), argv)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        raw = path.read_bytes()
        self.assertEqual(payload, keys.frame(None, raw))
        keys.incoming.set((None, raw))
        self.run_cli(*argv)
        self.assertNotIn(self.master, self.path.read_bytes())
        self.assertNotIn(raw, self.path.read_bytes())
        keys.incoming.set((None, None))
        with self.assertRaisesRegex(ValueError, "Missing or mismatched"):
            self.run_cli("chats", "pilot")
        status = self.run_cli("keys", "status", "pilot", "--json")
        with patch("subprocess.run", return_value=Mock(returncode=0, stdout=status)):
            args = cli["parse"](["run", "pilot"])
            payload = operator.prepare(self.api, ["service"], "launcher", args, [])
            self.assertEqual(payload, keys.frame(raw, None))
        keys.incoming.set((raw, None))
        self.assertIn(CHAT, self.run_cli("chats", "pilot"))
        self.assertEqual(
            cli["workspace_for"](self.root, self.config).outbox(RUN, LIMITS, []),
            self.rows,
        )
        self.run_cli(
            "keys",
            "migrate",
            "pilot",
            "--to",
            "local",
            "--revision",
            json.loads(status)["revision"],
        )
        self.assertEqual(self.path.read_bytes(), self.master)
        self.assertEqual(path.read_bytes(), raw)

    def test_failed_migration_preserves_old_key(self):
        keys.incoming.set((None, os.urandom(32)))
        with self.assertRaisesRegex(ValueError, "changed"):
            keys.migrate(self.path, GEN, "file", "incorrect")
        with (
            patch.object(keys, "save", side_effect=OSError("interrupted")),
            self.assertRaises(OSError),
        ):
            keys.migrate(self.path, GEN, "file", SHA(self.master))
        self.assertEqual(self.path.read_bytes(), self.master)

    def test_wrong_key_generation_and_modified_envelope_fail(self):
        secret = os.urandom(32)
        raw = keys.wrap(self.master, GEN, "1password", secret)
        for record, generation, key in [
            (raw, GEN, None),
            (raw, GEN, os.urandom(32)),
            (raw, "4" * 32, secret),
            (raw[:-1], GEN, secret),
            (raw[:-1] + bytes([raw[-1] ^ 1]), GEN, secret),
        ]:
            with self.assertRaises(ValueError):
                keys.unlock(record, generation, key)

    def test_external_setup_and_readback(self):
        def command(*args, payload=None):
            if args[0] == "account":
                return json.dumps([dict(account_uuid="a" * 26, url="test")])
            if args[0] == "vault":
                return json.dumps([dict(id="b" * 26, name="Dev")])
            self.assertEqual(args[:3], ("item", "create", "-"))
            self.value = json.loads(payload)["fields"][0]["value"].encode()
            self.assertNotIn(self.value.decode(), " ".join(args))
            return json.dumps(dict(id="c" * 26))

        self.api.op = command
        self.api.vault_key = lambda *args: self.value
        argv = ["new", "pilot2", "--key-store", "1password", "--vault", "Dev"]
        payload = operator.prepare(
            self.api, [], "launcher", cli["parse"](argv.copy()), argv
        )
        self.assertNotIn("Dev", argv)
        self.assertEqual(payload, keys.frame(None, bytes.fromhex(self.value.decode())))
        self.assertNotIn(
            self.value, next((self.home / "bindings").iterdir()).read_bytes()
        )
        self.api.vault_key = lambda *args: b"wrong"
        with self.assertRaisesRegex(ValueError, "readback"):
            operator.new_vault_key(self.api, "pilot", "test", "Dev")

    def test_service_real_pipe_unlocks_without_key_arguments(self):
        key = os.urandom(32)
        keys.incoming.set((None, key))
        keys.migrate(self.path, GEN, "file", SHA(self.master))
        command = [
            sys.executable,
            "-IB",
            str(ROOT / "bin/cell"),
            "--workspace-pipe",
            "chats",
            "pilot",
        ]
        service_env = self.service_env()
        for candidate, ok in [(key, True), (os.urandom(32), False)]:
            result = subprocess.run(
                command,
                input=keys.frame(candidate, None),
                capture_output=True,
                env=service_env,
            )
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            self.assertEqual(CHAT.encode() in result.stdout, ok)
            self.assertNotIn(candidate.hex().encode(), result.stdout + result.stderr)

    def test_pipe_preserves_following_input(self):
        old, new = os.urandom(32), os.urandom(32)
        fd, writer = os.pipe()
        with os.fdopen(writer, "wb") as w:
            w.write(keys.frame(old, new) + b"synthetic provider\nprompt")
        with os.fdopen(fd, "rb") as r:
            self.assertEqual(keys.receive(fd), (old, new))
            self.assertEqual(r.read(), b"synthetic provider\nprompt")

    def test_incognito_skips_unlock_and_key_file_refuses_reuse(self):
        (self.home / "bindings").mkdir()
        with patch("subprocess.run", side_effect=AssertionError):
            self.assertIsNone(
                operator.prepare(
                    self.api,
                    [],
                    "launcher",
                    cli["parse"](["run", "pilot", "--incognito"]),
                    [],
                )
            )
        path = self.home / "new.key"
        operator.file_key(path, True)
        with self.assertRaises(FileExistsError):
            operator.file_key(path, True)
        path.chmod(0o644)
        with self.assertRaises(ValueError):
            operator.file_key(path)
        link = self.home / "link"
        link.symlink_to(path)
        with self.assertRaises(OSError) as err:
            operator.file_key(link)
        self.assertEqual(err.exception.errno, errno.ELOOP)

    def test_erase_preview_generation_running_and_external_boundaries(self):
        preview = self.run_cli("erase", "pilot", "--dry-run")
        self.assertIn("Preview only", preview)
        self.assertIn(f"cell erase pilot --confirm {GEN}", preview)
        with self.assertRaisesRegex(ValueError, "wrong generation"):
            self.run_cli("erase", "pilot", "--confirm", "0" * 32)
        self.inv["cell-pilot"] = "Running"
        with self.assertRaisesRegex(ValueError, "stop all"):
            self.run_cli("erase", "pilot", "--confirm", GEN)
        self.assertTrue(self.path.exists())
        self.lima.assert_not_called()
        self.inv["cell-pilot"] = "Stopped"
        self.inv["snap-" + GEN[:16]] = "Stopped"
        original = self.home / "independent.key"
        original.write_bytes(b"untouched")
        (self.keys / "pilot.key").write_bytes(b"test")
        self.assertIn(
            "No new archive", self.run_cli("erase", "pilot", "--confirm", GEN)
        )
        self.assertFalse(self.path.exists())
        self.assertFalse(self.root.exists())
        self.assertFalse((self.keys / "pilot.key").exists())
        self.assertFalse(self.inv)
        self.assertEqual(original.read_bytes(), b"untouched")

    def test_rm_shows_target_and_reports_cancel_instead_of_success(self):
        (self.home / "archive").mkdir()
        for answer in ("", "\n", "other\n", "pilot", "pilot \n"):
            with (
                patch("sys.stderr", io.StringIO()) as prompt,
                patch("sys.stdin", io.StringIO(answer)),
                self.assertRaisesRegex(SystemExit, "pilot was not removed"),
            ):
                self.run_cli("rm", "pilot")
            self.assertIn("Type pilot to confirm", prompt.getvalue())
            self.lima.assert_not_called()
            self.assertTrue(self.root.exists())
        with patch("sys.stdin", io.StringIO("pilot\n")):
            self.assertIn("Removed pilot.", self.run_cli("rm", "pilot"))
        self.assertFalse(self.root.exists())
        self.assertTrue((self.home / "archive" / ("pilot-" + GEN)).is_dir())

    def test_rm_force_before_or_after_name_only_archives_selected_cell(self):
        (self.home / "archive").mkdir()
        with patch.object(
            env["cell_prompt"], "ask", side_effect=AssertionError("unexpected prompt")
        ):
            for i, args in enumerate((("-f", "alpha"), ("bravo", "--force")), 2):
                name = next(arg for arg in args if not arg.startswith("-"))
                generation = str(i) * 32
                root = self.root.parent / name
                (root / "state").mkdir(parents=True)
                (root / "config.json").write_text(
                    json.dumps(dict(self.config, name=name, generation=generation))
                )
                self.inv["cell-" + name] = "Stopped"
                result = self.run_cli("rm", *args)
                self.assertIn(f"Removed {name}.", result)
                self.assertFalse(root.exists())
                self.assertTrue(
                    (self.home / "archive" / f"{name}-{generation}").is_dir()
                )
                self.assertEqual(self.inv, {"cell-pilot": "Stopped"})
                self.assertTrue(self.root.exists())
                self.assertTrue(self.path.exists())

    def test_rm_force_does_not_stop_a_live_vm(self):
        self.inv["cell-pilot"] = "Running"
        with self.assertRaisesRegex(ValueError, "pilot must be stopped"):
            self.run_cli("rm", "pilot", "-f")
        self.lima.assert_not_called()
        self.assertTrue(self.root.exists())

    def test_erase_interactive_requires_exact_name(self):
        with (
            patch.dict(env, interactive_setup=lambda: True),
            patch("sys.stderr", io.StringIO()) as prompt,
        ):
            for answer in ("", "\n", "other\n", "pilot", "pilot \n"):
                with (
                    patch("sys.stdin", io.StringIO(answer)),
                    self.assertRaisesRegex(SystemExit, "Nothing erased"),
                ):
                    self.run_cli("erase", "pilot")
                self.lima.assert_not_called()
                self.assertTrue(self.path.exists())
                self.assertTrue(self.root.exists())
            with patch("sys.stdin", io.StringIO("pilot\n")):
                self.assertIn("No new archive", self.run_cli("erase", "pilot"))
            self.assertIn("Type pilot to erase", prompt.getvalue())
            self.assertFalse(self.root.exists())
            self.assertFalse(self.path.exists())

    def test_erase_rejects_piped_answer_and_conflicting_options(self):
        with (
            patch("sys.stdin", io.StringIO("pilot\n")),
            self.assertRaisesRegex(SystemExit, "--dry-run"),
        ):
            self.run_cli("erase", "pilot")
        with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
            self.run_cli("erase", "pilot", "--dry-run", "--confirm", GEN)
        self.lima.assert_not_called()
        self.assertTrue(self.path.exists())

    def test_erase_rechecks_after_prompt_without_holding_registry(self):
        def start_vm():
            with cli["lock"]("_registry"):
                self.inv["cell-pilot"] = "Running"
            return "pilot\n"

        with (
            patch.dict(env, interactive_setup=lambda: True),
            patch("sys.stderr", io.StringIO()),
            patch("sys.stdin", readline=start_vm),
        ):
            with self.assertRaisesRegex(ValueError, "stop all"):
                self.run_cli("erase", "pilot")
        self.lima.assert_not_called()
        self.assertTrue(self.root.exists())
        self.assertTrue(self.path.exists())

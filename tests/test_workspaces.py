import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import cell_workspace as store
from cell_workspace import Workspace

GEN = "a" * 32
FIRST, SECOND, THIRD = ("1" * 32, "2" * 32, "3" * 32)
CHAT, FRESH = ("c" * 32, "d" * 32)
TREE = {"Drafts": None, "Drafts/brief.txt": b"working fixture"}


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "acme"
        self.keys = Path(tmp.name) / "keys"
        self.root.mkdir()
        self.keys.mkdir()
        self.secret = self.keys / "acme.trace.key"
        self.secret.write_bytes(os.urandom(32))

    def workspace(self, label="contracts", create=False):
        return Workspace(self.root, self.keys, GEN, label, create=create)

    def labels(self):
        return Workspace.labels(self.root, self.keys, GEN)

    def test_incremental_checkpoint_survives_failed_publication_and_deletion(self):
        w = self.workspace(create=True)
        w.checkpoint({"a.txt": b"one"}, CHAT, None, FIRST)
        old = w._index()["files"]["a.txt"]
        w.begin_run(SECOND, CHAT)
        rows = [("a.txt", "file", b"one"), ("b.txt", "file", b"two")]
        w.autosave(SECOND, "work", rows)
        self.assertEqual(w.pending()["files"]["a.txt"], old)
        self.assertEqual(w.files(), {"a.txt": b"one"})
        with (
            patch.object(w, "_publish", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            w.autosave(SECOND, "work", [("a.txt", "file", b"failed edit")])
        w = self.workspace()
        for operation in (w.snapshot, w.rollback):
            with self.assertRaisesRegex(ValueError, "recover"):
                operation()
        with self.assertRaises(ValueError):
            w.autosave(SECOND, "work", [(".hidden", "file", b"invalid")])
        w.checkpoint_chat(CHAT, None, SECOND)
        self.assertEqual(w.files(), {"a.txt": b"one", "b.txt": b"two"})
        w.begin_run(THIRD, CHAT)
        w.autosave(THIRD, "work", [])
        self.workspace().checkpoint_chat(CHAT, None, THIRD)
        self.assertEqual(w.files(), {})
        self.assertIsNone(w.pending())

    def test_final_collection_supersedes_drafts_and_keeps_other_sessions(self):
        w = self.workspace(create=True)

        def out(data):
            return [
                (
                    "report.md",
                    "file",
                    0o600,
                    len(data),
                    0,
                    "text/plain",
                    store.SHA(data),
                    None,
                    data,
                )
            ]

        limits = type("Limits", (), {"max_files": 10, "max_bytes": 1024})
        w.begin_run(FIRST, CHAT)
        w.autosave(FIRST, "out", out(b"prior draft"))
        w.checkpoint_chat(CHAT, None, FIRST)
        w.begin_run(SECOND, CHAT)
        w.autosave(SECOND, "work", [("plan.txt", "file", b"before")])
        w.autosave(SECOND, "out", out(b"partial"))
        w.checkpoint({"plan.txt": b"after"}, CHAT, None, SECOND)
        self.assertEqual(w.draft_sessions(), {FIRST, SECOND})
        w.save_outbox(SECOND, out(b"complete"))
        self.assertEqual(w.files(), {"plan.txt": b"after"})
        self.assertEqual(w.draft_sessions(), {FIRST})
        self.assertEqual(w.outbox(FIRST, limits, []), out(b"prior draft"))
        self.assertEqual(w.outbox(SECOND, limits, []), out(b"complete"))
        with self.assertRaisesRegex(ValueError, "sealed"):
            w.save_outbox(SECOND, out(b"overwrite"))

    def test_inconsistent_transaction_rejected_before_publication(self):
        w = self.workspace(create=True)
        w.begin_run(FIRST, None)
        w.autosave(FIRST, "work", [("good", "file", b"data")])
        before = w._index()
        for changes in (
            dict(sessions=[FIRST]),
            dict(sessions=[SECOND, SECOND]),
            dict(drafts=[SECOND]),
            dict(outboxes={SECOND: []}),
            dict(active={"session": SECOND}),
            dict(sessions=[SECOND], outboxes={SECOND: []}, chat_only=[SECOND]),
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                w._publish(before | changes)
            self.assertEqual(w._index(), before)
        for chat, history in ((CHAT, None), (None, {CHAT: (b"unexpected", None)})):
            with self.assertRaises(ValueError):
                w.checkpoint({}, chat, history, FIRST)
        w.checkpoint_chat(None, None, FIRST)
        self.assertEqual(w.files(), {"good": b"data"})
        self.assertEqual(w.incomplete_outboxes(), {FIRST})
        w.begin_run(SECOND, None)
        with self.assertRaises(ValueError):
            w.save_outbox(FIRST, [])
        w.checkpoint({}, None, None, SECOND)
        with self.assertRaises(ValueError):
            w.save_outbox(FIRST, [])
        w.save_outbox(SECOND, [])
        self.assertEqual(w.incomplete_outboxes(), {FIRST})

    def test_single_launch_view_and_snapshot(self):
        w = self.workspace(create=True)
        w.add_input("prior.txt", b"a")
        w.checkpoint(TREE, CHAT, b"history", FIRST)
        with patch.object(w, "_index", wraps=w._index) as read:
            self.assertEqual(w.launch_data(snapshot=True, chat=False), ({}, TREE, []))
            read.assert_called_once()
        self.assertEqual(
            w.launch_data(snapshot=False, chat=True),
            ({"prior.txt": b"a"}, TREE, [CHAT]),
        )
        w.begin_run(SECOND, None)
        with self.assertRaisesRegex(ValueError, "unfinished"):
            w.launch_data(snapshot=True, chat=False)

    def test_explicit_creation_only(self):
        self.assertEqual(self.labels(), [])
        with self.assertRaises(ValueError):
            self.workspace("default")
        for label in ("../bad", "A..b", "trailing.", "Run", "workspace", "chats", ""):
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.workspace(label, True)
        self.assertFalse(any(self.root.iterdir()))
        self.workspace(create=True)
        self.workspace("default", True)
        for duplicate in ("contracts", "CONtracts"):
            with self.assertRaises(ValueError):
                self.workspace(duplicate, True)
        self.assertEqual(self.labels(), ["contracts", "default"])

    def test_opaque_and_isolated(self):
        w = self.workspace(create=True)
        other = self.workspace("finance", True)
        self.assertRegex(w.id, "^[0-9a-f]{32}$")
        self.assertNotEqual(w.id, other.id)
        self.assertEqual(len(w.trace_key), 32)
        self.assertEqual(
            len({w.trace_key, other.trace_key, self.secret.read_bytes()}), 3
        )
        self.assertTrue((w.path / "state").is_dir())
        self.assertTrue((w.path / "egress.jsonl").is_file())
        w.add_input("brief.txt", b"input fixture")
        other.add_input("brief.txt", b"finance fixture")
        w.checkpoint(TREE, CHAT, b"chat fixture", FIRST)
        other.checkpoint({"brief.txt": b"other"}, FRESH, b"other", SECOND)
        w = self.workspace()
        self.assertEqual(w.inputs(), {"brief.txt": b"input fixture"})
        self.assertEqual(other.inputs(), {"brief.txt": b"finance fixture"})
        self.assertEqual(w.files(), TREE)
        self.assertEqual(w.history(CHAT), b"chat fixture")
        self.assertEqual(w.sessions(), [FIRST])
        self.assertEqual(other.sessions(), [SECOND])
        with self.assertRaises(ValueError):
            other.history(CHAT)
        for path in self.root.rglob("*"):
            data = str(path).encode() + (path.read_bytes() if path.is_file() else b"")
            for marker in (
                b"contracts",
                b"brief.txt",
                b"fixture",
                CHAT.encode(),
                FIRST.encode(),
            ):
                self.assertNotIn(marker, data)

    def test_chat_selection(self):
        w = self.workspace(create=True)
        w.checkpoint(TREE, CHAT, b"one", FIRST)
        w.checkpoint(TREE, FRESH, b"two", SECOND)
        self.assertEqual(w.chats(), [FRESH, CHAT])
        w.checkpoint({}, CHAT, b"updated", THIRD)
        self.assertEqual(w.chats(), [CHAT, FRESH])
        self.assertEqual(w.history(FRESH), b"two")
        self.assertEqual(w.history(CHAT), b"updated")
        self.assertEqual(w.sessions(), [FIRST, SECOND, THIRD])
        w.checkpoint({}, FRESH, None, "4" * 32)
        self.assertEqual(w.chats(), [CHAT, FRESH])
        with self.assertRaises(ValueError):
            w.checkpoint({}, CHAT, b"bad", FIRST)
        with self.assertRaises(ValueError):
            w.checkpoint({}, "../bad", b"bad", "5" * 32)
        with self.assertRaises(ValueError):
            w.checkpoint({}, CHAT, b"bad", "../bad")

    def test_cross_scope_and_wrong_key(self):
        w = self.workspace(create=True)
        other = self.workspace("finance", True)
        w.checkpoint({}, CHAT, b"one", FIRST)
        other.checkpoint({}, CHAT, b"two", SECOND)
        first = next((w.path / "objects").iterdir())
        second = next((other.path / "objects").iterdir())
        first.write_bytes(second.read_bytes())
        with self.assertRaises(ValueError):
            w.history(CHAT)
        (w.path / "index.enc").write_bytes((other.path / "index.enc").read_bytes())
        with self.assertRaises(ValueError):
            self.workspace()
        with self.assertRaises(ValueError):
            Workspace(self.root, self.keys, "b" * 32, "finance")
        self.secret.write_bytes(os.urandom(32))
        with self.assertRaises(ValueError):
            self.labels()

    def test_object_substitution(self):
        w = self.workspace(create=True)
        w.checkpoint({"a": b"one", "b": b"two"}, CHAT, None, FIRST)
        first, second = (w.path / "objects").iterdir()
        first.write_bytes(second.read_bytes())
        with self.assertRaises(ValueError):
            w.files()

    def test_links(self):
        redirect = self.root / "workspaces"
        redirect.symlink_to(self.keys)
        with self.assertRaises(ValueError):
            self.workspace(create=True)
        redirect.unlink()
        w = self.workspace(create=True)
        w.add_input("a", b"one")
        blob = next((w.path / "objects").iterdir())
        os.link(blob, self.root / "alias")
        with self.assertRaises(ValueError):
            w.inputs()
        (self.root / "alias").unlink()
        (w.path / "objects").rename(self.root / "outside")
        (w.path / "objects").symlink_to(self.root / "outside")
        with self.assertRaises(ValueError):
            self.workspace().inputs()
        with self.assertRaises(ValueError):
            w.checkpoint(TREE, CHAT, None, FIRST)

    def test_snapshot(self):
        w = self.workspace(create=True)
        w.checkpoint(TREE, CHAT, b"one", FIRST)
        w.snapshot()
        w.add_input("a", b"later")
        w.checkpoint({}, FRESH, b"two", SECOND)
        (w.path / "egress.jsonl").write_bytes(b"append-only")
        w.check_rollback()
        w.rollback()
        w = self.workspace()
        self.assertEqual(w.files(), TREE)
        self.assertEqual(w.inputs(), {})
        self.assertEqual(w.chats(), [CHAT])
        self.assertEqual(w.sessions(), [FIRST])
        self.assertEqual((w.path / "egress.jsonl").read_bytes(), b"append-only")
        later = self.workspace("later", True)
        later.checkpoint(TREE, CHAT, b"new", THIRD)
        later.rollback()
        self.assertEqual(later.sessions(), [])
        self.assertEqual(later.chats(), [])
        self.assertEqual(later.files(), {})
        self.assertIn("later", self.labels())

    def test_prior_references_survive_rollback(self):
        w = self.workspace(create=True)
        w.checkpoint(TREE, CHAT, b"old", FIRST)
        before = set((w.path / "objects").iterdir())
        w.rollback()
        w.checkpoint({}, CHAT, b"after", SECOND)
        self.assertTrue(all(obj.exists() for obj in before))

    def test_interrupted_publication(self):
        w = self.workspace(create=True)
        w.checkpoint(TREE, CHAT, b"one", FIRST)
        replace = os.replace

        def interrupt(src, dest):
            if Path(dest) == w.path / "index.enc":
                raise OSError("disk full")
            replace(src, dest)

        with patch("os.replace", interrupt), self.assertRaises(OSError):
            w.checkpoint({"new.txt": b"new"}, CHAT, b"two", SECOND)
        for reader in (w, self.workspace()):
            self.assertEqual(reader.files(), TREE)
            self.assertEqual(reader.sessions(), [FIRST])
            self.assertEqual(reader.history(CHAT), b"one")

    def test_untrusted_names_and_types(self):
        w = self.workspace(create=True)
        for tree in (
            {"../bad": b"x"},
            {"a/b": b"orphan"},
            {"a": b"x", "a/b": b"x"},
            {"a": None, "A/b": b"x"},
            {"é": b"x", "e\u0301": b"x"},
            {"A": None, "A/AGEnts.md": b""},
            {".OpenCode": None},
            {"opencode.jsonc": b""},
            {"package.json": b""},
            {"SiteCustomize.py": b""},
            {"lib": None, "lib/usercustomize.py": b""},
            {"bad.pth": b""},
            {"id_rsa": b""},
            {"run.command": b""},
            {"hello": b"#!/bin/sh"},
            {"a": b"\x7fELF"},
            {"a": "not bytes"},
            {"a": self.root},
        ):
            with self.subTest(tree=tree), self.assertRaises(ValueError):
                w.checkpoint(tree, CHAT, None, FIRST)
        self.assertEqual(w.sessions(), [])
        w.add_input("brief.txt", b"ok")
        for bad in ("brief.txt", "BRIEF.txt", ".canary", "a/b", "../bad"):
            with self.assertRaises(ValueError):
                w.add_input(bad, b"x")

    def test_full_workspace_can_still_be_repaired_without_ai(self):
        w = self.workspace(create=True)
        with patch.object(store, "MAX_TOTAL", 4):
            w.checkpoint({"a": b"full"}, None, None, FIRST)
            with self.assertRaisesRegex(ValueError, "quota"):
                w.begin_run(SECOND, CHAT)
            w.begin_run(SECOND, None)
            w.autosave(SECOND, "work", [("a", "file", b"ok")])
            w.checkpoint_chat(None, None, SECOND)
            self.assertEqual(w.files(), {"a": b"ok"})
            self.assertEqual(w.chats(), [])

    def test_work_rejection_keeps_paths_out_of_exception_text(self):
        for row in [
            ("secret.txt", "file", 0o755, b"bytes"),
            ("secret.txt", "symlink", 0o777, None),
        ]:
            with self.assertRaises(store.InvalidWorkTree) as caught:
                store.Workspace.work_files([row])
            self.assertEqual(caught.exception.path, "secret.txt")
            self.assertNotIn("secret.txt", str(caught.exception))

    def test_quotas(self):
        w = self.workspace(create=True)
        with self.assertRaises(ValueError):
            w.checkpoint({}, CHAT, b"x" * (4 * 1024**2 + 1), FIRST)
        with self.assertRaises(ValueError):
            w.checkpoint({str(i): None for i in range(10001)}, CHAT, None, FIRST)
        with patch.object(store, "MAX_TOTAL", 10):
            w.add_input("first", b"x" * 6)
            with self.assertRaises(ValueError):
                w.checkpoint({"a": b"x" * 5}, CHAT, None, FIRST)
        with patch.object(store, "MAX_PATHS", 1):
            with self.assertRaises(ValueError):
                w.checkpoint({"a": None}, CHAT, None, FIRST)
        self.assertEqual(w.sessions(), [])

    def test_snapshot_refuses_damaged_checkpoint(self):
        w = self.workspace(create=True)
        w.snapshot()
        w.checkpoint({}, CHAT, b"one", FIRST)
        obj = next((w.path / "objects").iterdir())
        obj.write_bytes(obj.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            w.snapshot()
        w.rollback()
        self.assertEqual(w.sessions(), [])

    def test_snapshot_role_and_tampering(self):
        w = self.workspace(create=True)
        w.checkpoint({}, CHAT, b"one", FIRST)
        obj = next((w.path / "objects").iterdir())
        w.snapshot()
        w.checkpoint({}, CHAT, b"two", SECOND)
        obj.write_bytes(obj.read_bytes()[:-1])
        with self.assertRaises(ValueError):
            w.rollback()
        self.assertEqual(w.history(CHAT), b"two")
        (w.path / "snapshot.enc").write_bytes((w.path / "index.enc").read_bytes())
        with self.assertRaises(ValueError):
            w.check_rollback()

    def test_creation_after_interrupted_initialization(self):
        with (
            patch("os.replace", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            self.workspace(create=True)
        self.assertEqual(self.labels(), [])
        self.workspace(create=True)
        self.assertEqual(self.labels(), ["contracts"])

    def test_reclaims_replaced_objects_but_preserves_snapshot(self):
        w = self.workspace(create=True)
        w.checkpoint({}, CHAT, b"snapshot", FIRST)
        w.snapshot()
        for count in range(2, 8):
            w.checkpoint({}, CHAT, str(count).encode(), f"{count:032x}")
        self.assertLessEqual(len(list((w.path / "objects").iterdir())), 3)
        self.assertEqual(w.history(CHAT), b"7")
        w.rollback()
        self.assertEqual(w.history(CHAT), b"snapshot")

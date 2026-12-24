import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))


class Audit(unittest.TestCase):
    def test_encrypted_trace_can_grow_past_public_log_bound_and_recover(self):
        import cell_audit as a
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = Ed25519PrivateKey.generate()
        secret = b"s" * 32
        self.enterContext(patch.object(a, "MAX_LOG", 8192))
        self.enterContext(patch.object(a, "_MAX_ENTRY", 4096))
        self.enterContext(patch.object(a, "MAX_TRACE_LOG", 32768))

        def record(kind, n):
            a.append(
                root,
                key,
                "g",
                "p",
                dict(kind=kind, attempt=str(n)),
                {"data": "a" * 2200 if kind == "failed" else ""},
                secret,
            )

        for n in range(3):
            record("start", n)
            record("failed", n)
        path = root / "trace.enc"
        before = path.read_bytes()
        self.assertGreater(len(before), a.MAX_LOG)
        with (
            patch.object(a, "_append_line", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            record("start", 3)
        a.recover_append(root, key.public_key(), "g")
        record("failed", 3)
        self.assertTrue(path.read_bytes().startswith(before))
        trace = a.open_trace(root, secret)
        stats = a.check(
            a.read(root / "host-audit.jsonl"),
            trace,
            a.read(root / "head.json"),
            key.public_key(),
            "g",
            "p",
            False,
        )
        self.assertEqual((stats["failed"], stats["incomplete"]), (4, 0))
        with (
            patch.object(a, "MAX_TRACE_LOG", len(before)),
            self.assertRaises(ValueError),
        ):
            a.open_trace(root, secret)
        with patch.object(a, "_MAX_ENTRY", 128), self.assertRaises(ValueError):
            a.open_trace(root, secret)
        path.write_bytes(before[:-1])
        with self.assertRaises(ValueError):
            a.open_trace(root, secret)

    def test_pruning_requires_signed_boundary_and_survives_interrupted_unlink(self):
        import cell_audit as a
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key = Ed25519PrivateKey.generate()
        secret = b"s" * 32
        public = key.public_key()

        def verify():
            return a.check(
                a.read(root / "host-audit.jsonl"),
                a.TraceRecords(root, secret),
                a.read(root / "head.json"),
                public,
                "g",
                "p",
                False,
                allow_retention=True,
            )

        for n in range(3):
            for kind in ("start", "failed"):
                a.append(
                    root,
                    key,
                    "g",
                    "p",
                    dict(kind=kind, attempt=n),
                    {"data": str(n)},
                    secret,
                )
            self.assertEqual(verify()["records"], 2 * (n + 1))
            with patch.object(a, "SEGMENT_BYTES", 1):
                a.rotate_trace(root, public, "g")
        self.assertEqual(verify()["failed"], 3)
        self.assertFalse((root / "trace.enc").exists())
        first = a.segments(root)[0][1]
        unlink = Path.unlink

        def fail(path, **kw):
            if path == first:
                raise OSError("interrupted")
            unlink(path, **kw)

        with patch.object(Path, "unlink", fail), self.assertRaises(OSError):
            a.prune_segments(root, key, "g", 1)
        self.assertEqual(verify()["pruned_records"], 4)
        a.prune_segments(root, key, "g", 1)
        self.assertEqual(len(a.segments(root)), 1)
        self.assertEqual(verify()["pruned_records"], 4)
        marker = root / a.RETENTION
        original = marker.read_bytes()
        marker.write_bytes(original.replace(b'"through":4', b'"through":6'))
        with self.assertRaises(ValueError):
            verify()
        marker.write_bytes(
            a.signed(
                dict(
                    kind="trace-retention-v1", generation="other", through=4, tip="fake"
                ),
                key,
            )
        )
        with self.assertRaises(ValueError):
            verify()
        marker.unlink()
        with self.assertRaises(ValueError):
            verify()

    def test_encrypted_append_repair_at_each_write_boundary(self):
        import cell_audit as a
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        public = key.public_key()
        secret = b"s" * 32
        for boundary in ("trace.enc", "host-audit.jsonl", "head.json", "cleanup"):
            with self.subTest(boundary=boundary), tempfile.TemporaryDirectory() as d:
                root = Path(d)
                a.append(
                    root, key, "g", "p", dict(kind="start", attempt="one"), {}, secret
                )
                real_append, real_save, finish = (
                    a._append_line,
                    a.save,
                    a._finish_append,
                )

                def append_part(path, data):
                    if path.name == boundary:
                        with path.open("ab") as stream:
                            stream.write(data[:7])
                        raise OSError("interrupted append")
                    real_append(path, data)

                def save_part(path, data):
                    if path.name == boundary:
                        raise OSError("interrupted publish")
                    real_save(path, data)

                def cleanup(path):
                    if boundary == "cleanup":
                        raise OSError("interrupted cleanup")
                    finish(path)

                with (
                    patch.object(a, "_append_line", append_part),
                    patch.object(a, "save", save_part),
                    patch.object(a, "_finish_append", cleanup),
                    self.assertRaises(OSError),
                ):
                    a.append(
                        root,
                        key,
                        "g",
                        "p",
                        dict(kind="failed", attempt="one"),
                        {"blocked": True, "text": "private marker"},
                        secret,
                    )
                pending = root / a.PENDING
                self.assertNotIn(b"private marker", pending.read_bytes())
                with self.assertRaises(ValueError):
                    a.recover_append(root, public, "different-workspace")
                a.recover_append(root, public, "g")
                self.assertFalse(pending.exists())
                trace = a.open_trace(root, secret)
                self.assertEqual(trace.count(b"private marker"), 1)
                a.check(
                    a.read(root / "host-audit.jsonl"),
                    trace,
                    a.read(root / "head.json"),
                    public,
                    "g",
                    "p",
                    False,
                )

    def test_repair_rejects_conflict_before_writing_either_log(self):
        import cell_audit as a
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            with (
                patch.object(a, "_append_line", side_effect=OSError),
                self.assertRaises(OSError),
            ):
                a.append(
                    root,
                    key,
                    "g",
                    "p",
                    dict(kind="start", attempt="one"),
                    {},
                    b"k" * 32,
                )
            audit = root / "host-audit.jsonl"
            audit.write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "conflicting"):
                a.recover_append(root, key.public_key(), "g")
            self.assertEqual(audit.read_bytes(), b"unexpected")
            self.assertFalse((root / "trace.enc").exists())
            self.assertFalse((root / "head.json").exists())
            self.assertTrue((root / a.PENDING).exists())

    def test_default_quota_upgrade_preserves_audit(self):
        import cell_audit as a
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        rules = dict(model="demo", requests=500)
        current = a.SHA(a.encode(rules))
        previous = a.SHA(a.encode(dict(rules, requests=100)))
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)

            def check():
                return a.check(
                    (root / "host-audit.jsonl").read_bytes(),
                    (root / "trace.jsonl").read_bytes(),
                    (root / "head.json").read_bytes(),
                    key.public_key(),
                    "g",
                    current,
                    False,
                    rules,
                )

            a.append(root, key, "g", previous, dict(kind="start", attempt="old"), {})
            self.assertEqual(check()["records"], 1)
            a.append(root, key, "g", current, dict(kind="start", attempt="new"), {})
            self.assertEqual(check()["records"], 2)
            head = root / "head.json"
            obj = a.unpack(head.read_bytes(), key.public_key())
            head.write_bytes(a.signed(dict(obj, policy=previous), key))
            with self.assertRaisesRegex(ValueError, "wrong chain tip"):
                check()

    def test_truncated(self):
        self.assertTrue((Path(sys.path[0]) / "cell_audit.py").exists())
        import cell_audit as a
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        key = Ed25519PrivateKey.generate()
        public = key.public_key()
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            for i in range(2):
                a.append(
                    p,
                    key,
                    "g",
                    "policy",
                    {"attempt": str(i), "kind": "start"},
                    {"id": i},
                )
            audit = (p / "host-audit.jsonl").read_bytes()
            trace = (p / "trace.jsonl").read_bytes()
            head = (p / "head.json").read_bytes()
            a.check(audit, trace, head, public, "g", "policy", False)
            for records, t in [
                (audit.splitlines(True)[0], trace),
                (audit, trace.splitlines(True)[0]),
                (audit, trace + trace),
                (audit, b""),
                (b"".join(reversed(audit.splitlines(True))), trace),
            ]:
                with self.assertRaises(ValueError):
                    a.check(records, t, head, public, "g", "policy", False)
            with self.assertRaises(ValueError):
                a.check(audit, trace, head, public, "g", "policy", True)

    def test_receipt(self):
        import time

        import cell_audit as a
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        k = Ed25519PrivateKey.generate()
        name = k.public_key().public_bytes_raw().hex()
        msg = "demo:" + "00" * 32 + ":" + "11" * 32
        ev = dict(
            gpu=dict(verified=True, devices=1),
            tcb="UpToDate",
            gateway=dict(tcb="UpToDate", composeHash="gateway"),
            signer=name,
            model="demo",
            composeHash="model",
            at=int(time.time() * 1000),
        )
        receipt = dict(
            signature_kind="provider_tee",
            signing_address=name,
            signing_algo="ed25519",
            text=msg,
            signature=k.sign(msg.encode()).hex(),
        )
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            a.append(root, k, "g", "p", dict(kind="start", attempt="one"), {})
            a.append(
                root,
                k,
                "g",
                "p",
                dict(
                    kind="provider_tee",
                    attempt="one",
                    id="fixture",
                    req="00" * 32,
                    resp="11" * 32,
                    e2ee=True,
                    receipt=receipt,
                    evidence=ev,
                ),
                {"response": "ok"},
            )
            logs = [
                f.read_bytes()
                for f in [
                    root / "host-audit.jsonl",
                    root / "trace.jsonl",
                    root / "head.json",
                ]
            ]
            result = a.check(
                *logs,
                k.public_key(),
                "g",
                "p",
                True,
                dict(model="demo", compose=["model"], gateway=["gateway"], ttl=60000),
            )
            self.assertEqual(result["verified"], 1)
            with self.assertRaises(ValueError):
                a.check(*logs, k.public_key(), "other", "p", True)

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            rules = dict(
                model="demo", compose=["model"], gateway=["gateway"], ttl=60000
            )
            bound = dict(
                rules,
                deployments=[
                    dict(
                        compose="model",
                        gateway="gateway",
                        modelLaunch="a" * 64,
                        gatewayLaunch="b" * 64,
                    )
                ],
            )
            measured = dict(
                ev,
                launchHash="a" * 64,
                gateway=dict(ev["gateway"], launchHash="b" * 64),
            )
            evidence = a.receipt_event(
                "provider_tee",
                "f" * 32,
                time.time_ns(),
                bound,
                "e" * 64,
                measured,
                receipt,
            )
            self.assertEqual(evidence["evidence"]["launchHash"], "a" * 64)
            self.assertEqual(evidence["evidence"]["gateway"]["launchHash"], "b" * 64)
            with self.assertRaisesRegex(ValueError, "unapproved"):
                a.receipt_event(
                    "provider_tee",
                    "f" * 32,
                    time.time_ns(),
                    bound,
                    "e" * 64,
                    dict(measured, launchHash="0" * 64),
                    receipt,
                )
            policy = a.SHA(a.encode(rules))
            run = "1" * 32
            attempt = "2" * 32

            def record(kind, ident=attempt, **kwargs):
                a.append_receipt(
                    root, k, "g", policy, run, ident, kind, rules, **kwargs
                )

            def verify(generation="g", run_id=run, digest=policy, locked=True):
                return a.check_receipts(
                    root, k.public_key(), generation, digest, run_id, rules, locked
                )

            record("start")
            self.assertEqual(verify(locked=False)["incomplete"], 1)
            with self.assertRaises(ValueError):
                verify()

            fields = dict(tag="3" * 64, evidence=ev, provider=receipt)
            marker = "PRIVATE_FIXTURE_9347"
            ev["gpu"]["arch"] = marker
            ev["gateway"]["tlsFingerprint"] = marker
            receipt["extra"] = marker
            for invalid in (
                dict(evidence=dict(ev, gpu=dict(verified=True, devices=True))),
                dict(evidence=dict(ev, gpu=dict(verified=True, devices=2**60))),
                dict(evidence=dict(ev, at=marker)),
                dict(provider=dict(receipt, text=marker)),
                dict(provider=dict(receipt, error_code=marker)),
                dict(provider=dict(receipt, signature="a" * 128)),
                dict(tag=marker),
            ):
                with self.assertRaises(ValueError):
                    record("provider_tee", **{**fields, **invalid})
            record("provider_tee", **fields)
            record("quota_pause", "6" * 32)
            result = verify()
            self.assertEqual(result["verified"], 1)
            self.assertEqual(result["failed"], 0)
            self.assertEqual(result["retention"], "receipts")
            head = root / "head.json"
            raw = head.read_bytes()
            for corrupt in (
                b"{}",
                raw.replace(b'"v":3', b'"v":1'),
                b'{"v":4,' + raw[1:],
            ):
                head.write_bytes(corrupt)
                with self.assertRaises(ValueError):
                    verify()
            head.write_bytes(raw)
            path = root / "receipts.jsonl"
            chain = path.read_bytes()
            self.assertNotIn(marker.encode(), chain)
            for bad in (
                dict(generation="other"),
                dict(run_id="a" * 32),
                dict(digest="bad"),
            ):
                with self.assertRaises(ValueError):
                    verify(**bad)
            for bad in (
                chain[:-1],
                chain.splitlines(True)[0],
                chain + chain,
                b"".join(reversed(chain.splitlines(True))),
            ):
                path.write_bytes(bad)
                with self.assertRaises(ValueError):
                    verify(locked=False)
            path.write_bytes(chain)
            record("start", "4" * 32)
            record("failed", "4" * 32)
            self.assertEqual(verify(locked=False)["failed"], 1)
            with self.assertRaises(ValueError):
                verify()
            record("start", "5" * 32)
            record("provider_tee", "5" * 32, **fields)
            with self.assertRaisesRegex(ValueError, "duplicate"):
                verify(locked=False)

    def test_trace_at_rest(self):
        import cell_audit as a
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

        k = Ed25519PrivateKey.generate()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            self.assertTrue(hasattr(a, "open_trace"))
            a.append(
                root,
                k,
                "g",
                "p",
                dict(kind="start", attempt="one"),
                {"response": "private data"},
                b"k" * 32,
            )
            self.assertNotIn(b"private data", (root / "trace.enc").read_bytes())
            self.assertFalse((root / "trace.jsonl").exists())
            self.assertIn(b"private data", a.open_trace(root, b"k" * 32))
            with self.assertRaises(ValueError):
                a.open_trace(root, b"x" * 32)

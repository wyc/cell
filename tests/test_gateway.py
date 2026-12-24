import asyncio
import io
import json
import runpy
import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

ROOT = Path(__file__).resolve().parents[1]


class Gateway(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def setup_policy(self, identity):
        p = runpy.run_path(str(ROOT / "egress-policy.py"))
        registry = self.d / "markers"
        registry.write_text(b"testmarker".hex() + "\n")
        p["turn"].__globals__.update(
            STATE=dict(
                token=identity,
                retention="full",
                run_id="1" * 32,
                root=str(self.d),
                policy=dict(model=identity, requests=100),
                registry=str(registry),
            ),
        )
        return p

    def test_full_review_verdict_counts_completed_calls(self):
        app = self.setup_policy("a" * 64)
        gateway = app["Gateway"]()
        gateway.calls = 2
        gateway.successful = 1
        self.assertEqual(gateway.finish(), {"calls": 2, "verified": 1})

    def test_hosted_gateway_requires_a_connected_private_broker(self):
        endpoint = self.setup_policy("test")["gateway_endpoint"]
        with patch("sys.platform", "darwin"):
            for profile in ("locked-v2", "remote-v1"):
                config = dict(port=55000, policy=dict(profile=profile))
                with self.assertRaisesRegex(ValueError, "broker"):
                    endpoint(config)
                with socket.socket(socket.AF_UNIX) as disconnected:
                    with self.assertRaisesRegex(ValueError, "broker"):
                        endpoint(dict(config, broker_fd=disconnected.fileno()))
                left, right = socket.socketpair()
                with left, right:
                    bound = dict(config, broker_fd=left.fileno())
                    self.assertEqual(
                        endpoint(bound), dict(port=55000, host="127.0.0.1")
                    )
                    left.sendall(b"ok")
                    self.assertEqual(right.recv(2), b"ok")
                    with self.assertRaisesRegex(ValueError, "broker"):
                        endpoint(dict(bound, local_socket="/tmp/local"))
            local = dict(
                port=55000, policy=dict(profile="local-v1"), local_socket="/tmp/local"
            )
            self.assertEqual(endpoint(local), dict(port=55000, host="127.0.0.1"))
            with self.assertRaisesRegex(ValueError, "broker"):
                endpoint(dict(local, broker_fd=3))
            with self.assertRaisesRegex(ValueError, "broker"):
                endpoint(dict(port=55000, policy=None, broker_fd=3))

    def test_relay_counts_only_complete_authenticated_payloads(self):
        app = self.setup_policy("a" * 64)
        env = app["turn"].__globals__
        env["STATE"].update(retention="memory", broker_fd=4)
        gateway = app["Gateway"]()
        worker = Mock(
            side_effect=[
                (b"J", b"{}"),
                (b"S", b"stream"),
                ValueError("blocked locally"),
                (b"J", b"dropped"),
            ]
        )

        class Writer(io.BytesIO):
            broken = False

            async def drain(self):
                if self.broken:
                    raise ConnectionResetError()

            def close(self):
                pass

        async def send(body, *, length=None, token=b"a", broken=False):
            reader = asyncio.StreamReader()
            size = len(body) if length is None else length
            reader.feed_data(token * 64 + size.to_bytes(4, "big") + body)
            reader.feed_eof()
            writer = Writer()
            writer.broken = broken
            await gateway.handle(reader, writer)
            return writer.getvalue()

        async def run():
            await send(b"unauthorized", token=b"b")
            await send(b"partial", length=99)
            await send(b"oversized", length=app["MAX_REQUEST"] + 1)
            await send(b"", length=0xFFFFFFFF)
            self.assertEqual(
                gateway.snapshot()["relay"],
                dict(request_bytes=0, response_bytes=0, broker_denials=0),
            )
            catalog = await send(b"")
            self.assertEqual((await send(b"abc"))[:1], b"J")
            self.assertEqual((await send(b"de"))[:1], b"S")
            self.assertEqual((await send(b"reject"))[:1], b"E")
            await send(b"gone", broken=True)
            self.assertEqual(
                gateway.snapshot()["relay"],
                dict(
                    request_bytes=15,
                    response_bytes=len(catalog) - 5 + 8,
                    broker_denials=0,
                ),
            )
            self.assertEqual(app["Gateway"]().snapshot()["relay"]["request_bytes"], 0)
            self.assertNotIn("relay", gateway.finish())

        with patch.dict(env, turn=worker):
            asyncio.run(run())
        self.assertEqual(worker.call_count, 4)

    def test_dedicated_renewal_requires_separate_connected_near_channel(self):
        endpoint = self.setup_policy("test")["gateway_endpoint"]
        turn, peer = socket.socketpair()
        renew, other = socket.socketpair()
        with (
            turn,
            peer,
            renew,
            other,
            socket.socket(socket.AF_UNIX) as disconnected,
            patch("sys.platform", "darwin"),
        ):
            config = dict(
                port=55000,
                policy=dict(profile="locked-v2"),
                broker_fd=turn.fileno(),
                renewal_fd=renew.fileno(),
            )
            self.assertEqual(endpoint(config)["port"], 55000)
            for change in (
                dict(policy=dict(profile="remote-v1")),
                dict(renewal_fd=turn.fileno()),
                dict(renewal_fd=disconnected.fileno()),
                dict(renewal_fd=True),
            ):
                with self.assertRaises(ValueError):
                    endpoint(config | change)

    def test_broker_denied_turn_and_renewal_are_separate_from_other_failures(self):
        app = self.setup_policy("a" * 64)
        env = app["turn"].__globals__
        state = env["STATE"]
        state.update(retention="memory", broker_fd=4)
        state["policy"].update(profile="locked-v2", ttl=60000)
        gateway = app["Gateway"]()
        error = app["cell_providers"].ProviderError

        async def run():
            for _ in range(2):
                reader = asyncio.StreamReader()
                reader.feed_data(b"a" * 64 + (2).to_bytes(4, "big") + b"{}")
                writer = Mock(transport=None, drain=AsyncMock())
                await gateway.handle(reader, writer)
            self.assertEqual(gateway.snapshot()["relay"]["broker_denials"], 1)
            gateway.last_evidence = int(time.time() * 1000) - 50000
            state["_evidence"] = dict(at=gateway.last_evidence)
            await gateway.refresh(state["policy"])
            snap = app["cell_inspect"].validate_status(gateway.snapshot())
            self.assertEqual(snap["relay"]["broker_denials"], 2)
            self.assertEqual(snap["renewal"], "policy")
            self.assertEqual(snap["failures"]["policy"], 1)
            self.assertEqual(snap["failures"]["provider"], 1)

        with patch.dict(
            env,
            turn=Mock(side_effect=[error(95), error(31)]),
            renew=Mock(side_effect=error(95)),
        ):
            asyncio.run(run())

    def test_provider_failures_return_only_a_fixed_frame_without_replay(self):
        app = self.setup_policy("a" * 64)
        env = app["turn"].__globals__
        env["STATE"].update(retention="memory", broker_fd=4)
        env["STATE"]["policy"].update(profile="locked-v2", ttl=60000)

        async def exercise(code, label, frame):
            gateway = app["Gateway"]()
            transient = code in (97, 98, 101, 108, 109, 110)
            turn = Mock(side_effect=app["cell_providers"].ProviderError(code))
            with patch.dict(env, turn=turn):
                for i in range(4):
                    reader = asyncio.StreamReader()
                    reader.feed_data(b"a" * 64 + (2).to_bytes(4, "big") + b"{}")
                    writer = Mock(transport=None, drain=AsyncMock())
                    await gateway.handle(reader, writer)
                    expected = b"B" if transient and i == 3 else frame
                    writer.write.assert_called_once_with(expected + bytes(4))
            self.assertEqual(turn.call_count, 3 if transient else 4)
            snap = app["cell_inspect"].validate_status(gateway.snapshot())
            self.assertEqual(snap["last_failure"], label)
            self.assertEqual(snap["failures"][label], turn.call_count)
            self.assertEqual(snap["relay"]["broker_denials"], 0)
            self.assertEqual(gateway.pause() > 0, transient)

        for row in (
            (31, "provider", b"F"),
            (96, "provider_rejected", b"X"),
            (97, "provider_server", b"Y"),
            (98, "provider_interrupted", b"I"),
            (99, "request_too_large", b"L"),
            (100, "response_too_large", b"O"),
            (101, "stream_incomplete", b"K"),
            (102, "response_format", b"M"),
            (103, "response_decryption", b"G"),
            (104, "receipt_format", b"W"),
            (105, "receipt_signer", b"W"),
            (106, "receipt_coverage", b"W"),
            (107, "receipt_signature", b"W"),
            (108, "provider_abort", b"a"),
            (109, "response_reset", b"r"),
            (110, "response_closed", b"p"),
        ):
            asyncio.run(exercise(*row))

    def test_inflight_private_turn_blocks_final_verdict(self):
        app = self.setup_policy("a" * 64)
        app["turn"].__globals__["STATE"]["retention"] = "memory"
        gateway = app["Gateway"]()

        async def exercise():
            async with gateway.lock:
                with self.assertRaisesRegex(ValueError, "inference still active"):
                    gateway.finish()
                self.assertTrue(gateway.closed)

        asyncio.run(exercise())

    def test_model(self):
        async def exercise():
            class Writer(io.BytesIO):
                async def drain(self):
                    pass

                def close(self):
                    pass

            p = self.setup_policy("a" * 64)
            gateway = p["Gateway"]()
            for auth in ("a", "b"):
                r = asyncio.StreamReader()
                r.feed_data(auth.encode() * 64 + bytes(4))
                r.feed_eof()
                w = Writer()
                await gateway.handle(r, w)
                response = w.getvalue()
                if auth == "b":
                    self.assertNotIn(b"default", response)
                else:
                    self.assertEqual(response[0:1], b"J")
                    self.assertEqual(
                        json.loads(response[5:])["data"][0]["id"], "default"
                    )
            with patch.dict(p["turn"].__globals__, turn=lambda body: (b"S", b"stream")):
                for _ in range(2):
                    r = asyncio.StreamReader()
                    r.feed_data(b"a" * 64 + (2).to_bytes(4, "big") + b"{}")
                    r.feed_eof()
                    w = Writer()
                    gateway.calls = 99 if not gateway.calls else gateway.calls
                    await gateway.handle(r, w)
                    if _ == 0:
                        self.assertEqual(
                            w.getvalue(), b"S" + (6).to_bytes(4, "big") + b"stream"
                        )
                    else:
                        self.assertNotIn(b"stream", w.getvalue())

        asyncio.run(exercise())

    def test_catalog_only_refuses_inference(self):
        class Writer(io.BytesIO):
            async def drain(self):
                pass

            def close(self):
                pass

        async def exercise():
            p = self.setup_policy("a" * 64)
            state = p["turn"].__globals__["STATE"]
            state.update(retention="receipts", policy=None)
            service = p["Gateway"]()
            with patch.dict(
                p["turn"].__globals__,
                turn=lambda *args: self.fail("model worker called"),
            ):
                for data, expected in ((b"", b"J"), (b"{}", b"E")):
                    reader = asyncio.StreamReader()
                    reader.feed_data(b"a" * 64 + len(data).to_bytes(4, "big") + data)
                    writer = Writer()
                    await service.handle(reader, writer)
                    self.assertEqual(writer.getvalue()[:1], expected)
            self.assertEqual(service.calls, 0)

        asyncio.run(exercise())

    def test_model_alias(self):
        p = self.setup_policy("private-policy")
        req = {"model": "default", "messages": []}
        self.assertEqual(p["provider_request"](req)["model"], "private-policy")
        for bad in ("private-policy", "other", None):
            with self.assertRaises(ValueError):
                p["provider_request"]({"model": bad})
        raw = {
            "model": "private-policy",
            "provider": "private",
            "system_fingerprint": "secret",
            "choices": [{"text": "private-policy"}],
        }
        for stream in (True, False):
            body = p["client_body"]([raw] if stream else raw, stream)
            view = json.loads(body.splitlines()[0].removeprefix(b"data: "))
            self.assertEqual(view, {"model": "default", "choices": raw["choices"]})
            self.assertEqual(raw["model"], "private-policy")

    def test_provider_metadata(self):
        p = self.setup_policy("private")
        raw = {
            "id": "upstream",
            "model": "private",
            "choices": [
                {
                    "provider_metadata": "private",
                    "delta": {
                        "content": "hello",
                        "provider": "private",
                        "tool_calls": [{"id": "abc"}],
                    },
                }
            ],
            "usage": {"provider": "private", "total_tokens": 2},
        }
        wire = p["client_body"]([raw, raw], True)
        self.assertNotIn(b"private", wire)
        self.assertNotIn(b"upstream", wire)
        events = [
            json.loads(line[6:])
            for line in wire.splitlines()
            if line.startswith(b"data: {")
        ]
        self.assertEqual(events[0]["id"], events[1]["id"])
        self.assertEqual(
            events[0]["choices"][0]["delta"]["tool_calls"], [{"id": "abc"}]
        )

    def test_model_route_rejects_remote_tools(self):
        p = self.setup_policy("one")
        for fields in (
            dict(tools=[{"type": "web_search"}]),
            dict(tools=[{"type": "function", "function": {"name": "shell"}}]),
            dict(
                messages=[
                    {
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {"url": "https://example.org"},
                            }
                        ]
                    }
                ]
            ),
            dict(web_search_options={}),
        ):
            with self.assertRaises(ValueError):
                p["provider_request"]({"model": "default", "messages": [], **fields})

    def signed_gateway(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
        )

        p = self.setup_policy("a" * 64)
        priv = self.d / "audit.key"
        priv.write_bytes(
            Ed25519PrivateKey.generate().private_bytes(
                Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
            )
        )
        (self.d / "trace.key").write_bytes(b"k" * 32)
        p["turn"].__globals__["STATE"].update(
            signer=str(priv),
            generation="g",
            trace_key=str(self.d / "trace.key"),
            mode="resume",
            broker_fd=5,
            session_key="mock",
        )
        p["turn"].__globals__["STATE"]["policy"]["ttl"] = 3600000
        (self.d / "state").mkdir()
        return p

    def test_workspace_storage_errors_are_not_verification_failures(self):
        p = self.signed_gateway()
        import cell_audit as audit

        gateway = p["Gateway"]()
        reply = dict(
            request={},
            output=dict(
                choices=[dict(text="demo" * 4096)],
                usage=dict(prompt_tokens=10, completion_tokens=12),
            ),
            id="demo",
            stream=False,
            evidence=dict(at=int(time.time() * 1000)),
            receipt=dict(text="demo:req:resp"),
        )
        exchange = self.enterContext(
            patch.object(
                p["cell_providers"], "exchange", return_value=json.dumps(reply).encode()
            )
        )

        async def send():
            body = b'{"model":"default","messages":[]}'
            reader = asyncio.StreamReader()
            reader.feed_data(b"a" * 64 + len(body).to_bytes(4, "big") + body)
            writer = Mock(transport=None, drain=AsyncMock())
            await gateway.handle(reader, writer)
            return writer.write.call_args.args[0][:1]

        for name in ("MAX_TRACE_LOG", "MAX_LOG"):
            with (
                self.subTest(name=name),
                patch.object(audit, name, audit._MAX_ENTRY + 1),
            ):
                self.assertEqual(asyncio.run(send()), b"z")
                self.assertEqual(gateway.last_failure, "audit_capacity")
                exchange.assert_not_called()
                for path in (
                    "trace.enc",
                    "host-audit.jsonl",
                    "head.json",
                    audit.PENDING,
                ):
                    self.assertFalse((self.d / path).exists())

        # The provider already replied. Retain usage and sign a small failed
        # verdict instead of leaving a start with no matching terminal record.
        with patch.object(audit, "_MAX_ENTRY", 4096):
            self.assertEqual(asyncio.run(send()), b"o")
        self.assertEqual(gateway.last_failure, "audit_entry")
        self.assertEqual(gateway.meter.unknown, 0)
        self.assertEqual(gateway.meter.snapshot()["prompt"], 10)
        entries = (self.d / "host-audit.jsonl").read_bytes().splitlines()
        self.assertEqual(
            [json.loads(line)["kind"] for line in entries], ["start", "failed"]
        )
        self.assertFalse((self.d / audit.PENDING).exists())
        self.assertEqual(exchange.call_count, 1)
        self.assertEqual(asyncio.run(send()), b"J")
        self.assertEqual(exchange.call_count, 2)

        with patch.object(audit, "_append_line", side_effect=OSError("disk full")):
            self.assertEqual(asyncio.run(send()), b"Z")
        self.assertEqual(gateway.last_failure, "storage")
        self.assertTrue((self.d / audit.PENDING).exists())
        self.assertEqual(asyncio.run(send()), b"Z")
        self.assertEqual(exchange.call_count, 2)

    def test_pre_send(self):
        p = self.signed_gateway()
        with self.assertRaisesRegex(ValueError, "canary"):
            p["turn"](b'{"messages":[{"content":"testmarker"}]}')
        self.assertNotIn("testmarker", (self.d / "trace.enc").read_text())
        self.assertIn("failed", (self.d / "host-audit.jsonl").read_text())

        state = p["turn"].__globals__["STATE"]
        state.pop("trace_key")
        state.update(trace_key_hex=(b"k" * 32).hex())
        with self.assertRaisesRegex(ValueError, "canary"):
            p["turn"](b"testmarker")
        for line in (self.d / "host-audit.jsonl").read_bytes().splitlines():
            self.assertEqual(json.loads(line)["run_id"], "1" * 32)

    def test_private(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            NoEncryption,
            PrivateFormat,
        )
        from types import SimpleNamespace

        p = self.setup_policy("a" * 64)
        from cell_audit import check_receipts, encode, SHA

        state = p["turn"].__globals__["STATE"]
        root = self.d / "private"
        root.mkdir()
        (root / "state").mkdir()
        audit = Ed25519PrivateKey.generate()
        signer = self.d / "audit.key"
        signer.write_bytes(
            audit.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        )
        credentials = self.d / "credentials"
        credentials.write_bytes(b'[{"value":{"key":"synthetic"}}]')
        rules = dict(
            model="demo", compose=["model"], gateway=["gateway"], ttl=60000, requests=3
        )
        state.update(
            root=str(root),
            policy=rules,
            signer=str(signer),
            generation="g",
            credentials=str(credentials),
            worker="fake",
            retention="receipts",
        )
        marker = "PRIVATE_FIXTURE_9347"
        provider = Ed25519PrivateKey.generate()
        name = provider.public_key().public_bytes_raw().hex()
        msg = "demo:" + "0" * 64 + ":" + "1" * 64
        content = dict(
            output=dict(choices=[dict(text=marker)]),
            stream=False,
            id=marker,
            request=dict(prompt=marker),
            evidence=dict(
                gpu=dict(verified=True, devices=1, label=marker),
                tcb="UpToDate",
                gateway=dict(
                    tcb="UpToDate", composeHash="gateway", tlsFingerprint=marker
                ),
                signer=name,
                model="demo",
                composeHash="model",
                at=int(time.time() * 1000),
            ),
            receipt=dict(
                signature_kind="provider_tee",
                signing_address=name,
                signing_algo="ed25519",
                text=msg,
                extra=marker,
                signature=provider.sign(msg.encode()).hex(),
            ),
        )
        body = encode(dict(model="default", messages=[dict(content=marker)]))

        # Verify in RAM without providing any disk audit key or receipt directory.
        memory = dict(state, retention="memory")
        del memory["signer"]
        with (
            patch.dict(p["turn"].__globals__, STATE=memory),
            patch(
                "subprocess.run", return_value=SimpleNamespace(stdout=encode(content))
            ) as fake,
        ):
            self.assertIn(marker.encode(), p["turn"](body)[1])
            self.assertEqual(len(memory["_tags"]), 1)
            with self.assertRaisesRegex(ValueError, "duplicate"):
                p["turn"](body)
            invalid = dict(
                content,
                id="invalid",
                receipt=dict(content["receipt"], signature="0" * 128),
            )
            fake.return_value.stdout = encode(invalid)
            with self.assertRaises(ValueError):
                p["turn"](body)
            self.assertEqual(len(memory["_tags"]), 1)
        self.assertEqual(list(root.rglob("*")), [root / "state"])

        def verify(locked=True):
            return check_receipts(
                root,
                audit.public_key(),
                "g",
                SHA(encode(rules)),
                state["run_id"],
                rules,
                locked,
            )

        with patch(
            "subprocess.run", return_value=SimpleNamespace(stdout=encode(content))
        ) as worker:
            self.assertIn(marker.encode(), p["turn"](body)[1])
            self.assertEqual(verify()["verified"], 1)
            state.pop("credentials")
            state["session_key"] = "fixture-vault-key"
            with self.assertRaisesRegex(ValueError, "duplicate"):
                p["turn"](body)
            self.assertEqual(
                json.loads(worker.call_args.kwargs["input"])["key"], "fixture-vault-key"
            )
            self.assertNotIn("fixture-vault-key", str(worker.call_args.args))
            self.assertEqual(
                json.loads(worker.call_args.kwargs["input"])["cached"],
                content["evidence"],
            )
            with self.assertRaisesRegex(ValueError, "canary"):
                p["turn"](b"testmarker")
            self.assertEqual(worker.call_count, 2)
        self.assertEqual(verify(False)["failed"], 2)

        async def quota():
            class Writer(io.BytesIO):
                async def drain(self):
                    pass

                def close(self):
                    pass

            gateway = p["Gateway"]()
            gateway.calls = rules["requests"]
            for _ in range(2):
                reader = asyncio.StreamReader()
                reader.feed_data(b"a" * 64 + len(body).to_bytes(4, "big") + body)
                writer = Writer()
                await gateway.handle(reader, writer)
                self.assertEqual(writer.getvalue(), b"Q" + bytes(4))

        asyncio.run(quota())
        self.assertEqual(verify(False)["failed"], 2)
        self.assertEqual(
            (root / "receipts.jsonl").read_bytes().count(b"quota_pause"), 1
        )
        files = [f for f in root.rglob("*") if f.is_file()]
        self.assertEqual({f.name for f in files}, {"head.json", "receipts.jsonl"})
        for path in files:
            self.assertNotIn(marker.encode(), path.read_bytes())
            self.assertNotIn(b"fixture-vault-key", path.read_bytes())

        # If the filesystem fails between the signed record and its head, never
        # return this response or send another request on the broken chain.
        other = self.d / "interrupted"
        other.mkdir()
        state.update(root=str(other), run_id="2" * 32)
        content["id"] = "second"
        from cell_audit import save

        def fail_publication(path, data):
            if json.loads(data)["count"] == 2:
                raise OSError("full disk")
            save(path, data)

        with (
            patch(
                "subprocess.run", return_value=SimpleNamespace(stdout=encode(content))
            ) as worker,
            patch("cell_audit.save", side_effect=fail_publication),
        ):
            with self.assertRaises(OSError):
                p["turn"](body)
            with self.assertRaises((ValueError, OSError)):
                p["turn"](body)
            self.assertEqual(worker.call_count, 1)
            self.assertEqual(
                len((other / "receipts.jsonl").read_bytes().splitlines()), 2
            )

    def test_session_ca(self):
        from cryptography import x509

        p = self.setup_policy("one")
        certs = []
        for name in ("one", "two"):
            _, pem = p["session_ca"]()
            raw = pem.encode()
            self.assertFalse((self.d / name).exists())
            self.assertNotIn(b"PRIVATE", raw)
            cert = x509.load_pem_x509_certificate(raw)
            self.assertEqual(cert.subject.rfc4514_string(), "CN=localhost")
            certs.append(cert.public_key().public_numbers())
        self.assertNotEqual(*certs)

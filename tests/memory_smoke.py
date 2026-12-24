"""Launch the real gateway on loopback with a synthetic, locally signed model reply."""

import json
import runpy
import shutil
import socket
import ssl
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
gateway = cli["gateway"]
rules = dict(
    profile="locked-v2",
    model="fixture",
    compose=["model"],
    gateway=["gateway"],
    ttl=60000,
    requests=1,
)


def invoke(token, ca, body):
    context = ssl.create_default_context(cadata=ca)
    with socket.create_connection(("127.0.0.1", config["port"]), timeout=8) as tcp:
        with context.wrap_socket(tcp, server_hostname="localhost") as conn:
            conn.sendall(token.encode() + len(body).to_bytes(4, "big") + body)
            with conn.makefile("rb") as reader:
                kind = reader.read(1)
                length = int.from_bytes(reader.read(4), "big")
                return kind, reader.read(length)


def session(receipts=False, require_response=True):
    return gateway(
        cell,
        config,
        rules,
        workspace=None,
        private=True,
        mode="incognito",
        history=None,
        run_id=run,
        session_key="fixture",
        receipts=receipts,
        require_response=require_response,
    )


with tempfile.TemporaryDirectory(dir="/tmp") as temp:
    home = Path(temp)
    cell = home / "cells" / "acme"
    cell.mkdir(parents=True)
    (home / "logs").mkdir()
    (home / "model").mkdir()
    keys = home / "keys"
    keys.mkdir()
    (keys / "markers").write_bytes(b"")
    shutil.copyfile(ROOT / "egress-policy.py", home / "egress-policy.py")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        config = dict(port=s.getsockname()[1], generation="d" * 32)
    run = "a" * 32
    provider = cli["Ed25519PrivateKey"].generate()
    name = provider.public_key().public_bytes_raw().hex()
    text = "fixture:" + "a" * 64 + ":" + "b" * 64
    data = dict(
        output=dict(choices=[dict(text="fixture answer")]),
        stream=False,
        id="test-id",
        evidence=dict(
            model="fixture",
            signer=name,
            tcb="UpToDate",
            composeHash="model",
            gateway=dict(tcb="UpToDate", composeHash="gateway"),
            at=int(time.time() * 1000),
            gpu=dict(verified=True, devices=1),
        ),
        receipt=dict(
            signature_kind="provider_tee",
            signing_address=name,
            signing_algo="ed25519",
            text=text,
            signature=provider.sign(text.encode()).hex(),
        ),
    )
    (home / "model/locked.mjs").write_text(
        "process.stdin.resume(); process.stdin.on('end', () => console.log(JSON.stringify("
        + json.dumps(data)
        + ")));"
    )
    request = b'{"model":"default","messages":[{"role":"user","content":"synthetic"}]}'
    with patch.dict(
        gateway.__wrapped__.__globals__,
        HOME=home,
        SHARE=home,
        KEYS=keys,
        CELLS=home / "cells",
    ):
        with session() as connection:
            assert invoke(*connection, request)[0] == b"J"
            assert invoke(*connection, request) == (b"Q", b"")
            with patch.dict(cli["main"].__globals__, state=lambda vm: "Running"):
                import io
                import contextlib
                import sys

                out = io.StringIO()
                with (
                    contextlib.redirect_stdout(out),
                    patch.object(sys, "argv", ["cell", "inspect", "acme", "--json"]),
                ):
                    cli["main"]()
                status = json.loads(out.getvalue())["gateway"]
                assert (
                    status["successful"] == status["refusals"] == 1
                    and status["evidence"] == "fresh"
                )
                assert (
                    status["retention"] == "memory"
                    and "synthetic" not in out.getvalue()
                )
            assert not list(cell.iterdir())
        with session(require_response=False):
            pass
        for body in (None, b"{}"):
            try:
                with session() as connection:
                    if body is not None:
                        assert invoke(*connection, body) == (b"E", b"")
            except ValueError as e:
                assert "private history" in str(e)
            else:
                raise AssertionError("missing or failed verification accepted")
        assert not list(cell.iterdir())
        assert not list((home / "logs").iterdir())
        worker = home / "model/locked.mjs"
        original_worker = worker.read_bytes()
        for exit_code, reason in [
            (36, "transport"),
            (37, "attestation"),
            (91, "deployment_unapproved"),
            (33, "timeout"),
        ]:
            worker.write_text(
                f"process.stdin.resume();process.stdin.on('end',()=>process.exit({exit_code}))"
            )
            try:
                with session() as connection:
                    expected = {37: b"V", 91: b"A", 36: b"C", 33: b"T"}[exit_code]
                    assert invoke(*connection, request) == (expected, b"")
                    stats = cli["cell_inspect"].read_status(
                        cli["cell_quota"].address(home, "acme")
                    )
                    assert stats["last_failure"] == reason and stats["failed"] == 1
            except ValueError as err:
                assert "private history" in str(err)
            else:
                raise AssertionError("failed worker authorized output")
        worker.write_bytes(original_worker)
        assert not list(cell.iterdir())
        audit = cli["Ed25519PrivateKey"].generate()
        (keys / "acme.audit.key").write_bytes(
            audit.private_bytes(
                cli["Encoding"].PEM, cli["PrivateFormat"].PKCS8, cli["NoEncryption"]()
            )
        )
        (keys / "acme.audit.pub").write_bytes(
            audit.public_key().public_bytes(
                cli["Encoding"].PEM, cli["PublicFormat"].SubjectPublicKeyInfo
            )
        )
        with session(receipts=True) as connection:
            assert invoke(*connection, request)[0] == b"J"
        assert cli["verify_private"](cell, config, rules, run)["verified"] == 1
        assert sorted(p.name for p in (cell / "receipts" / run).iterdir()) == [
            "head.json",
            "receipts.jsonl",
        ]
print(
    "Private gateway passed. No default files, failed and empty releases blocked, opt-in receipts verified."
)

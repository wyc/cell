"""Local inference uses a session socket and has no provider credentials."""

import json
from pathlib import Path
import runpy
import sys
import tempfile
import unittest
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PrivateFormat,
    NoEncryption,
)

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
gateway = runpy.run_path(str(ROOT / "egress-policy.py"))
cell_audit = __import__("cell_audit")

MODEL = "local/qwen"
RULES = dict(
    model=MODEL, profile="local-v1", weights="a" * 64, runtime="b" * 64, requests=500
)
REQUEST = dict(
    model="default", messages=[dict(role="user", content="hello")], stream=True
)
REPLY = dict(
    choices=[
        dict(
            index=0, message=dict(role="assistant", content="ok"), finish_reason="stop"
        )
    ]
)


class Local(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.home / "markers").touch()
        self.state = dict(
            root=str(self.home),
            registry=str(self.home / "markers"),
            retention="memory",
            policy=RULES,
            run_id="a" * 32,
            generation="g",
            local_socket="/tmp/test.sock",
        )
        self.enterContext(patch.dict(gateway["turn"].__globals__, STATE=self.state))

    def test_local_child_owns_tempdir_until_launcher_eof(self):
        local = cli["cell_local"]
        folders = []

        def fake_serve(root, folder):
            self.assertTrue(folder.is_dir())
            self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
            (folder / "model.sock").touch()
            folders.append(folder)

        with patch.object(local, "serve", fake_serve):
            local.serve_session(Path("/fixture"))
        self.assertFalse(folders[0].exists())

    def test_model_wrapper_reaps_directory_on_owner_eof(self):
        local = cli["cell_local"]
        wrapper = self.home / "synthetic.py"
        wrapper.write_text("""
import runpy, sys
from pathlib import Path
module = runpy.run_path(sys.argv[1])
def wait_for_eof(root, folder):
    (folder / "model.sock").touch()
    print("ready", folder.name, flush=True)
    assert sys.stdin.buffer.read() == b""
module["serve_session"].__globals__["serve"] = wait_for_eof
module["serve_session"](Path("/fixture"))
""")
        with patch.object(local, "__file__", str(wrapper)):
            with local.server(ROOT / "bin/cell_local.py") as path:
                self.assertTrue(Path(path).exists())
            self.assertFalse(Path(path).parent.exists())

    def test_offline_cli(self):
        self.assertEqual(cli["parse"](["new", "pilot", "--offline"]).model, MODEL)
        self.assertEqual(cli["parse"](["new", "pilot"]).model, cli["MODEL"])
        with self.assertRaises(ValueError):
            cli["cell_local"].policy(self.home)

    def test_incognito_turn(self):
        with (
            patch.object(cli["cell_local"], "complete", return_value=REPLY) as call,
            patch("subprocess.run", side_effect=AssertionError),
        ):
            kind, raw = gateway["turn"](json.dumps(REQUEST).encode())
        self.assertEqual(kind, b"S")
        self.assertIn(b'"content":"ok"', raw)
        self.assertIn(b"[DONE]", raw)
        self.assertNotIn(b"qwen", raw)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(set(p.name for p in self.home.iterdir()), {"markers"})
        self.assertEqual(gateway["Gateway"]().finish()["local"], 1)

    def test_malformed_output_no_fallback(self):
        for response in [
            {},
            dict(choices=[]),
            dict(
                choices=[
                    dict(
                        message=dict(role="assistant", tool_calls=[{}]),
                        finish_reason="tool_calls",
                    )
                ]
            ),
        ]:
            with (
                patch.object(cli["cell_local"], "complete", return_value=response),
                patch("subprocess.run", side_effect=AssertionError),
                self.assertRaises(ValueError),
            ):
                gateway["turn"](json.dumps(REQUEST).encode())
        self.assertFalse(self.state.get("_local_calls"))

    def test_workspace_chain(self):
        self.check_chain("local", RULES, cli["cell_local"])

    def test_remote_workspace_chain(self):
        self.state.pop("local_socket")
        rules = cli["policy"]("openai/test")
        self.state.update(
            session_key="test-only",
            policy=rules,
            approved_route=cli["SHA"](cli["encode"](rules)),
        )
        self.check_chain("remote", rules, cli["cell_providers"])

    def check_chain(self, kind, rules, provider):
        secret = b"1" * 32
        key = Ed25519PrivateKey.generate()
        path = self.home / "signer"
        path.write_bytes(
            key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        )
        self.state.update(
            signer=str(path), trace_key_hex=secret.hex(), retention="full"
        )
        with patch.object(provider, "complete", return_value=REPLY):
            gateway["turn"](json.dumps(REQUEST).encode())

        def check(locked):
            return cell_audit.check(
                (self.home / "host-audit.jsonl").read_bytes(),
                cell_audit.open_trace(self.home, secret),
                (self.home / "head.json").read_bytes(),
                key.public_key(),
                "g",
                cell_audit.SHA(cell_audit.encode(rules)),
                locked,
                rules,
            )

        with self.assertRaises(ValueError):
            check(True)
        self.assertEqual(check(False)[kind], 1)
        self.assertEqual(check(False)["verified"], 0)

    def test_runtime_isolation(self):
        local = cli["cell_local"]
        for os_name in ("linux", "darwin"):
            command = local.command(
                Path("/opt/cell/local"), Path("/tmp/runtime"), os_name
            )
            self.assertIn("--offline", command)
            self.assertIn("/tmp/runtime/model.sock", command)
            self.assertIn("--log-disable", command)
            self.assertIn(
                "--unshare-net" if os_name == "linux" else "/usr/bin/sandbox-exec",
                command,
            )

    def test_linux_requires_private_loopback(self):
        linux = cli["cell_linux"]
        with (
            patch("socket.if_nameindex", return_value=[(1, "lo"), (2, "eth0")]),
            self.assertRaises(ValueError),
        ):
            linux.require_network()
        with patch("socket.if_nameindex", return_value=[(1, "lo")]):
            linux.require_network()

    def test_dont_mount_operator_home_in_linux_gateway(self):
        linux = cli["cell_linux"]
        flags = linux.gateway(
            Path("/opt/cell"),
            dict(
                retention="memory",
                local_socket="/tmp/xyz/model.sock",
                registry="/opt/cell/keys/markers",
            ),
        )
        self.assertNotIn("/home", flags)
        self.assertNotIn("/opt/cell/keys", flags)
        self.assertIn("/opt/cell/keys/markers", flags)
        self.assertIn("/tmp/xyz", flags)

    def test_setup_stages_files_and_pins(self):
        setup = runpy.run_path(str(ROOT / "scripts/stage-local.py"))
        folder = self.home / "sample"
        folder.mkdir()
        model = folder / "qwen.gguf"
        model.write_bytes(b"GGUF" + b"x" * 8)
        binary = folder / "llama-server"
        binary.write_bytes(b"binary")
        library = folder / "libtest.dylib"
        library.write_bytes(b"library")
        setup["stage"](self.home, model, binary)
        local = self.home / "local"
        self.assertEqual((local / "model.gguf").read_bytes(), model.read_bytes())
        self.assertEqual(
            cli["cell_local"].fingerprint(local),
            json.loads((local / "manifest.json").read_bytes()),
        )
        model.write_bytes(b"GGUFother")
        with self.assertRaises(ValueError):
            setup["stage"](self.home, model, binary)
        self.assertNotEqual((local / "model.gguf").read_bytes(), model.read_bytes())

    def test_offline_creation_never_builds(self):
        a = cli["parse"](["new", "pilot", "--offline"])
        with (
            patch.dict(
                cli["create"].__globals__,
                model_policy_configured=lambda _: True,
                state=lambda _: "missing",
                build_base=lambda *_: self.fail("no network"),
            ),
            self.assertRaisesRegex(ValueError, "provisioned"),
        ):
            cli["create"](self.home / "pilot", a)

    def test_linux_privacy_probe(self):
        with patch("sys.platform", "linux"), patch("builtins.print") as out:
            cli["cell_assurance"].privacy(self.home, True)
        result = json.loads(out.call_args.args[0])
        self.assertIn("swap", result)
        self.assertNotIn("filevault", result)

    def test_local_request_rejects_mixed_routes(self):
        with patch.object(cli["cell_local"], "complete", side_effect=AssertionError):
            for field in ("credentials", "session_key", "worker"):
                with (
                    patch.dict(self.state, {field: "fake"}),
                    self.assertRaises(ValueError),
                ):
                    gateway["turn"](json.dumps(REQUEST).encode())

    def test_tool_contract(self):
        tool = {
            "type": "function",
            "function": {"name": "workspace_shell", "arguments": '{"command":"true"}'},
            "id": "abc",
        }
        req = dict(
            REQUEST, tools=[dict(type="function", function={"name": "workspace_shell"})]
        )
        output = dict(
            choices=[
                dict(
                    finish_reason="tool_calls",
                    message=dict(role="assistant", tool_calls=[tool]),
                )
            ]
        )
        frames = cli["cell_local"].normalize(output, req)
        self.assertEqual(frames[0]["choices"][0]["delta"]["tool_calls"][0]["index"], 0)
        self.assertEqual(frames[-1]["choices"][0]["finish_reason"], "tool_calls")
        with self.assertRaises(ValueError):
            cli["cell_local"].normalize(output, REQUEST)
        tool["function"]["name"] = "web_search"
        with self.assertRaises(ValueError):
            cli["cell_local"].normalize(output, req)

    def test_offline_cell_never_reads_stale_vault_binding(self):
        op = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        from unittest.mock import Mock

        with (
            patch.object(
                sys,
                "argv",
                [
                    "cell",
                    "service",
                    "/opt/cell/bin/launch",
                    "credential",
                    "pilot",
                    "--rebind",
                ],
            ),
            patch.dict(
                op["main"].__globals__,
                from_binding=Mock(side_effect=AssertionError("vault was read")),
                check_recording=lambda: None,
            ),
            patch(
                "subprocess.run",
                return_value=Mock(returncode=0, stdout=b'{"model":"local/qwen"}'),
            ),
            self.assertRaisesRegex(SystemExit, "credentials"),
        ):
            op["main"]()

    def test_offline_config_cannot_change_to_provider(self):
        data = dict(
            name=self.home.name,
            generation="a" * 32,
            model=cli["MODEL"],
            local_digest="b" * 64,
        )
        (self.home / "config.json").write_text(json.dumps(data))
        with self.assertRaisesRegex(ValueError, "route"):
            cli["cfg"](self.home)

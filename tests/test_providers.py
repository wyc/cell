"""Provider routing without provider access or credentials."""

import io
import json
import os
import socket
import threading
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
gw = runpy.run_path(str(ROOT / "egress-policy.py"))
req = dict(
    model="default",
    messages=[dict(role="system", content="rules"), dict(role="user", content="hi")],
    tools=[
        dict(
            type="function",
            function=dict(name="workspace_shell", parameters={"type": "object"}),
        )
    ],
)
reply = {
    "choices": [
        dict(finish_reason="stop", message=dict(role="assistant", content="hi"))
    ]
}


class Providers(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(cli["policy"].__globals__, HOME=self.home))
        self.p = cli["cell_providers"]

    def test_profiles(self):
        for vendor in ["openai", "anthropic", "tinfoil"]:
            rules = cli["policy"](vendor + "/test")
            self.assertEqual(rules["provider"], vendor)
            self.assertEqual(rules["profile"], "remote-v1")
        for bad in [
            "openai/",
            "anthropic/a?b",
            "openrouter/org/m",
            "compatible/unknown/x",
            "openai/../foo",
            "openai/http://example",
        ]:
            with self.assertRaises(ValueError):
                cli["policy"](bad)
        with self.assertRaises(ValueError):
            cli["policy"]("unknown")

    def test_endpoints(self):
        for bad in [
            "http://example.org/v1/chat/completions",
            "https://localhost/v1/chat/completions",
            "https://user@a.example/v1/chat/completions",
            "https://a.example/v1?x",
        ]:
            with self.assertRaises(ValueError):
                self.p.endpoint(bad)
        self.assertEqual(
            self.p.endpoint("https://a.example/v1/chat/completions").hostname,
            "a.example",
        )

    def test_openai_and_router(self):
        for name in (
            "openai/my-model",
            "openrouter/host/org/name",
            "compatible/lab/model",
        ):
            rules = self.p.rules(name, {"lab": "https://a.example/v1/chat/completions"})
            with patch.object(self.p, "post", return_value=reply) as call:
                self.assertEqual(
                    self.p.complete(
                        rules,
                        dict(
                            req, web_search_options={}, base_url="https://bad.example"
                        ),
                        "secret",
                    ),
                    reply,
                )
            endpoint, headers, body = call.call_args.args
            self.assertNotIn("bad.example", str(body))
            self.assertEqual(headers["Authorization"], "Bearer secret")
            self.assertFalse(body["stream"])
            self.assertNotIn("web_search_options", body)
            if name.startswith("openrouter"):
                self.assertEqual(body["provider"]["only"], ["host"])
                self.assertFalse(body["provider"]["allow_fallbacks"])
                self.assertEqual(body["model"], "org/name")
            if name.startswith("openai"):
                self.assertFalse(body["store"])

    def test_anthropic_round_trip(self):
        rules = cli["policy"]("anthropic/test")
        data = dict(
            stop_reason="tool_use",
            content=[
                dict(
                    type="tool_use",
                    id="id",
                    name="workspace_shell",
                    input=dict(command="true"),
                )
            ],
        )
        with patch.object(self.p, "post", return_value=data) as call:
            result = self.p.complete(rules, req, "secret")
            msg = result["choices"][0]["message"]
            self.assertEqual(
                json.loads(msg["tool_calls"][0]["function"]["arguments"]),
                {"command": "true"},
            )
            self.p.complete(
                rules,
                dict(
                    req,
                    messages=[
                        *req["messages"],
                        msg,
                        dict(role="tool", tool_call_id="id", content="ok"),
                    ],
                ),
                "secret",
            )
            _, headers, body = call.call_args.args
            self.assertEqual(body["system"], "rules")
            self.assertEqual(headers["x-api-key"], "secret")
            self.assertEqual(body["messages"][-1]["content"][0]["type"], "tool_result")

    def test_tinfoil_fails_closed(self):
        with (
            patch.object(self.p, "tinfoil", side_effect=ValueError),
            patch.object(self.p, "post", side_effect=AssertionError),
            self.assertRaises(ValueError),
        ):
            self.p.complete(cli["policy"]("tinfoil/test"), req, "secret")

    def test_gateway_remote_is_not_tee(self):
        (self.home / "markers").touch()
        state = dict(
            root=str(self.home),
            registry=str(self.home / "markers"),
            retention="memory",
            policy=cli["policy"]("openai/demo"),
            approved_route=cli["SHA"](cli["encode"](cli["policy"]("openai/demo"))),
            session_key="secret",
            run_id="a" * 32,
            generation="g",
        )
        with (
            patch.dict(gw["turn"].__globals__, STATE=state),
            patch.object(self.p, "complete", return_value=reply),
            patch("subprocess.run", side_effect=AssertionError),
        ):
            kind, raw = gw["turn"](json.dumps(req).encode())
            self.assertEqual(kind, b"J")
            self.assertNotIn(b"openai", raw)
            self.assertEqual(gw["Gateway"]().finish()["remote"], 1)
            self.assertNotIn("_tags", state)

    def test_gateway_enforces_exact_approval_on_every_turn(self):
        rules = cli["policy"]("openai/demo")
        state = dict(
            root=str(self.home), retention="memory", policy=rules, session_key="test"
        )
        with (
            patch.dict(gw["turn"].__globals__, STATE=state),
            patch.object(self.p, "complete") as provider,
        ):
            for approval in (
                None,
                "bad",
                cli["SHA"](
                    cli["encode"](dict(rules, endpoint="https://other.example"))
                ),
            ):
                state["approved_route"] = approval
                with self.assertRaisesRegex(ValueError, "Invalid remote"):
                    gw["turn"](json.dumps(req).encode())
            provider.assert_not_called()

    def test_trust_classes_are_restrictions_never_route_selection(self):
        w = Mock()
        for allowed in ("attested", "local", "attested,local", "configured"):
            w.trust.return_value = allowed
            for profile, kind in (
                ("locked-v2", "attested"),
                ("local-v1", "local"),
                ("remote-v1", "unattested"),
                ("unknown", None),
            ):
                if kind is not None and (
                    allowed == "configured" or kind in allowed.split(",")
                ):
                    cli["check_workspace_trust"](w, dict(profile=profile))
                else:
                    with self.assertRaisesRegex(ValueError, "blocks"):
                        cli["check_workspace_trust"](w, dict(profile=profile))

    def test_no_unattested_permission_on_other_routes_or_receipts(self):
        for flags in (
            ["--incognito", "--receipts"],
            ["--incognito", "--model", "kimi"],
            ["--local-only"],
            ["--allow-remote"],
        ):
            with self.assertRaises(ValueError):
                cli["parse"](["run", "demo", "--allow-unattested", *flags])
        args = cli["parse"](["run", "demo", "--allow-unattested"])
        for model in (cli["MODEL"], "local/qwen"):
            with self.assertRaisesRegex(ValueError, "only applies"):
                cli["check_launch_trust"](args, model)

    def test_unattested_confirmation_is_one_session_only_and_defaults_to_no(self):
        op = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        rules = cli["policy"]("openai/demo")
        digest = cli["SHA"](cli["encode"](rules))
        report = dict(model=rules["model"], digest=digest)
        argv = ["run", "demo", "--allow-unattested", "-w", "reading"]
        args = cli["parse"](argv)
        with (
            patch.dict(os.environ, CELL_OPENAI_API_KEY="test-only"),
            patch("cell_key_operator.ask", side_effect=["", "y", "n"]) as ask,
            patch.dict(
                op["remote_handoff"].__globals__,
                check_recording=Mock(),
                handoff=(send := Mock(return_value=0)),
            ),
        ):

            def invoke():
                return op["remote_handoff"](
                    cli, ["/opt/cell/bin/launch"], argv, args, report
                )

            with self.assertRaisesRegex(SystemExit, "Cancelled"):
                invoke()
            self.assertIn("CELL_OPENAI_API_KEY", os.environ)
            send.assert_not_called()
            self.assertEqual(invoke(), 0)
            with self.assertRaisesRegex(SystemExit, "Cancelled"):
                invoke()
            send.assert_called_once()
            self.assertEqual(ask.call_count, 3)
            for label in (
                "demo/reading",
                rules["model"],
                rules["endpoint"],
                "saved messages",
            ):
                self.assertIn(label, ask.call_args.args[0])
            for other in (
                ["--incognito"],
                ["--fresh", "-w", "reading"],
                ["-w", "other"],
            ):
                changed = cli["parse"](["run", "demo", "--allow-unattested", *other])
                self.assertNotEqual(
                    cli["remote_consent"](args, digest),
                    cli["remote_consent"](changed, digest),
                )

    def test_piped_input_cannot_approve_a_remote_session(self):
        op = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        args = cli["parse"](["run", "demo", "--allow-unattested", "--prompt-stdin"])
        with (
            patch("sys.stdin", io.StringIO("y\n")) as task,
            patch("sys.stderr", io.StringIO()),
        ):
            with self.assertRaisesRegex(SystemExit, "terminal"):
                op["confirm_unattested"](args, cli["policy"]("openai/demo"))
            self.assertEqual(task.tell(), 0)

    def test_generic_cleanup_scan(self):
        path = self.home / "disk"
        path.write_bytes(b"abc" * 17 + b"ses_" + b"a" * 26)
        self.assertTrue(cli["cell_checks"].session_marker(path, chunk=16))
        path.write_bytes(b"nothing")
        self.assertFalse(cli["cell_checks"].session_marker(path))

    def test_remote_key_handoff(self):
        op = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        rules = cli["policy"]("openai/demo")
        digest = cli["SHA"](cli["encode"](rules))
        report = dict(model=rules["model"], digest=digest)
        service = ["/opt/cell/bin/launch"]
        send, recording = Mock(return_value=0), Mock()

        def invoke(argv):
            return op["remote_handoff"](cli, service, argv, cli["parse"](argv), report)

        with (
            patch.dict(
                op["remote_handoff"].__globals__,
                handoff=send,
                check_recording=recording,
                confirm_unattested=Mock(),
            ),
            patch.dict(os.environ, CELL_OPENAI_API_KEY="test-only"),
        ):
            for options in ([], ["--incognito"]):
                with self.assertRaisesRegex(SystemExit, "allow-unattested"):
                    invoke(["demo", *options])
            recording.assert_not_called()
            send.assert_not_called()
            args = [
                "run",
                "demo",
                "--incognito",
                "--allow-unattested",
                "--prompt-stdin",
            ]
            with (
                patch.dict(report, digest="bad"),
                self.assertRaisesRegex(SystemExit, "mismatch"),
            ):
                invoke(args)
            self.assertEqual(invoke(args), 0)
            recording.assert_called_once()
            send.assert_called_once_with(
                service,
                args,
                (
                    cli["remote_consent"](cli["parse"](args), digest) + " test-only"
                ).encode(),
                tty=False,
            )
            self.assertNotIn("CELL_OPENAI_API_KEY", os.environ)

    def test_linux_broker_is_bound_to_one_route(self):
        rules = cli["policy"]("anthropic/example")
        request = dict(req, model=rules["model"])
        client, helper = socket.socketpair()

        def serve():
            with (
                helper,
                helper.makefile("rb") as source,
                helper.makefile("wb") as output,
            ):
                self.p.broker(source, output, "unused")

        thread = threading.Thread(target=serve, daemon=True)
        with patch.object(self.p, "complete", return_value=reply) as call, client:
            thread.start()
            client.sendall(self.p.frame(cli["encode"](rules)))

            def invoke(policy, body):
                return self.p.exchange(
                    client.fileno(),
                    cli["encode"](dict(policy=policy, request=body, key="fake")),
                )

            with self.assertRaises(ValueError):
                invoke(dict(rules, endpoint="https://example.org/other"), request)
            with self.assertRaises(ValueError):
                invoke(rules, dict(req, model="other"))
            self.assertEqual(json.loads(invoke(rules, request)), reply)
            call.assert_called_once_with(rules, request, "fake")
        thread.join(2)
        self.assertFalse(thread.is_alive())

    def test_linux_trial_binds_broker_to_override_before_isolation(self):
        target = "example/test"
        rules = {"model": target, "profile": "locked-v2", "deployments": [{}]}
        with (
            patch("sys.platform", "linux"),
            patch(
                "sys.argv", ["cell", "acme", "--incognito", "--model", "near/" + target]
            ),
            patch.dict(
                cli["main"].__globals__,
                cfg=lambda _: {"model": "example/base"},
                policy=lambda name: rules if name == target else self.fail(name),
            ),
            patch.object(
                cli["cell_linux"], "isolate", side_effect=SystemExit(0)
            ) as isolate,
            self.assertRaises(SystemExit),
        ):
            cli["main"]()
        self.assertEqual(isolate.call_args.args[0], rules)

    def test_default_denial_precedes_workspace_unlock(self):
        op = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        with (
            patch("sys.argv", ["wrapper", "cell", "/fake", "run", "demo", "example"]),
            patch(
                "subprocess.run",
                return_value=Mock(
                    returncode=0, stdout=json.dumps({"model": "openai/demo"})
                ),
            ) as probe,
            patch("cell_key_operator.prepare", side_effect=AssertionError),
            patch("os.execv", side_effect=AssertionError),
            self.assertRaisesRegex(SystemExit, "allow-unattested"),
        ):
            op["main"]()
        probe.assert_called_once()

    def test_trial_route_checked_before_vault_or_key_lookup(self):
        op = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        for source in ("openai/demo", "local/qwen", "example/base"):
            with (
                patch(
                    "sys.argv",
                    [
                        "wrapper",
                        "cell",
                        "/fake",
                        "acme",
                        "--incognito",
                        "--model",
                        "near/example/test",
                    ],
                ),
                patch(
                    "subprocess.run",
                    return_value=Mock(
                        returncode=0,
                        stdout=json.dumps({"model": source, "deployments": []}),
                    ),
                ) as probe,
                patch.dict(
                    op["main"].__globals__,
                    from_binding=self.fail,
                    offer=self.fail,
                    remote_handoff=self.fail,
                ),
                patch("os.execv", side_effect=AssertionError),
                self.assertRaisesRegex(SystemExit, "NEAR"),
            ):
                op["main"]()
            self.assertEqual(probe.call_count, 2 if source == "example/base" else 1)

    def test_linux_rejects_missing_or_ambiguous_channel(self):
        conf = dict(retention="memory", policy=cli["policy"]("openai/demo"))
        gateway = cli["cell_linux"].gateway
        with self.assertRaises(ValueError):
            gateway(self.home, conf)
        with self.assertRaises(ValueError):
            gateway(self.home, dict(conf, broker_fd=5, local_socket="/tmp/socket"))
        flags = gateway(self.home, dict(conf, broker_fd=5))
        self.assertNotIn("/etc/resolv.conf", flags)
        self.assertNotIn("/home", flags)

    def test_no_tinfoil_sdk_before_creation(self):
        with (
            patch("importlib.metadata.version", return_value="other"),
            self.assertRaisesRegex(ValueError, "--tinfoil"),
        ):
            cli["require_backend"]("tinfoil/example")

    def test_provider_errors_are_bounded_without_redirect_or_body(self):
        for status, category in [
            (301, "provider"),
            (400, "provider_rejected"),
            (413, "request_too_large"),
            (422, "provider_rejected"),
            (503, "provider_server"),
            (403, "provider_auth"),
            (429, "rate_limit"),
            (504, "timeout"),
        ]:
            with patch("http.client.HTTPSConnection") as conn:
                response = conn.return_value.getresponse.return_value
                response.status = status
                with self.assertRaises(self.p.ProviderError) as error:
                    self.p.complete(cli["policy"]("openai/demo"), req, "synthetic-key")
                conn.return_value.request.assert_called_once()
                response.read.assert_not_called()
                conn.return_value.close.assert_called_once()
                self.assertEqual(
                    cli["cell_inspect"].category(error.exception, "worker"), category
                )
                self.assertNotIn("synthetic-key", str(error.exception))

    def test_incomplete_and_oversized_provider_responses(self):
        for raw, remaining, code in (
            (b"{}", 1, 98),
            (ConnectionResetError("private"), None, 98),
            (b"12345", None, 100),
        ):
            with (
                patch("http.client.HTTPSConnection") as conn,
                patch.object(self.p, "LIMIT", 4),
            ):
                response = conn.return_value.getresponse.return_value
                response.status = 200
                response.length = remaining
                response.read.side_effect = [raw]
                with self.assertRaises(self.p.ProviderError) as error:
                    self.p.post("https://example.org/chat", {}, {})
                self.assertEqual(error.exception.code, code)
                self.assertNotIn("private", str(error.exception))
                conn.return_value.request.assert_called_once()

    def test_linux_locked_broker_uses_host_worker_and_hides_errors(self):
        rules = dict(profile="locked-v2", model="org/model")
        call = cli["encode"](
            dict(policy=rules, request=dict(req, model=rules["model"]), key="test-key")
        )
        source = io.BytesIO(self.p.frame(cli["encode"](rules)) + self.p.frame(call) * 2)
        out = io.BytesIO()
        with patch(
            "subprocess.run",
            side_effect=[
                Mock(stdout=b'{"ok":true}'),
                self.p.subprocess.CalledProcessError(37, "SECRET"),
            ],
        ) as run:
            self.p.broker(source, out, "/test/locked.mjs")
        (stage_fd,) = run.call_args.kwargs["pass_fds"]
        self.assertEqual(
            run.call_args.args[0],
            ["node", "/test/locked.mjs", "--progress-fd", str(stage_fd)],
        )
        self.assertEqual(run.call_args.kwargs["input"], call)
        self.assertEqual(
            out.getvalue(),
            self.p.frame(b'Y{"ok":true}') + self.p.frame(b"N" + bytes([37])),
        )
        root = self.home / "receipts" / "test"
        flags = cli["cell_linux"].gateway(
            self.home,
            dict(policy=rules, broker_fd=8, retention="receipts", root=str(root)),
        )
        self.assertIn(str(root), flags)
        self.assertNotIn(str(root.parent), flags)

    def test_linux_remote_only_host(self):
        with (
            patch("sys.platform", "linux"),
            patch("sys.argv", ["cell", "doctor"]),
            patch("shutil.which", return_value="/fixture"),
            patch.object(cli["cell_linux"], "preflight", return_value="x86_64"),
            patch.dict(cli["main"].__globals__, state=lambda vm: "missing"),
            patch("builtins.print") as info,
            patch.object(cli["cell_local"], "policy", side_effect=AssertionError),
        ):
            cli["main"]()
            self.assertIn("cell image build", str(info.call_args_list))
            self.assertIn("New cells use hosted NEAR 1214", str(info.call_args_list))
            self.assertIn("--model", str(info.call_args_list))
            with self.assertRaisesRegex(ValueError, "provisioned base"):
                cli["create"](
                    self.home / "demo",
                    cli["parse"](["new", "demo", "--model", "openai/demo"]),
                )

    def test_tinfoil_client_is_closed_on_failure(self):
        client = Mock()
        client.chat.completions.create.side_effect = ValueError("rejected")
        with (
            patch.object(
                self.p, "tinfoil_factory", return_value=Mock(return_value=client)
            ),
            self.assertRaisesRegex(ValueError, "rejected"),
        ):
            self.p.complete(cli["policy"]("tinfoil/test"), req, "test-only")
        client.close.assert_called_once()

import json
import sys
import unittest
from unittest.mock import patch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import cell_chat as chat


class Chat(unittest.TestCase):
    def test_projection(self):
        frame = dict(
            run_id="a",
            request=dict(
                messages=[
                    dict(role="system", content="internal"),
                    dict(role="user", content="first"),
                ]
            ),
            response=[
                dict(
                    choices=[
                        dict(
                            delta=dict(
                                content="he",
                                reasoning_content="secret",
                                tool_calls=[{"type": "function"}],
                            )
                        )
                    ]
                ),
                dict(choices=[dict(delta=dict(content="llo"))]),
            ],
        )
        other = dict(
            frame, run_id="b", response={"choices": [{"message": {"content": "other"}}]}
        )
        first = chat.project(
            None, "a", b"\n".join(json.dumps(x).encode() for x in (frame, other))
        )
        self.assertEqual(json.loads(first), [["user", "first"], ["assistant", "hello"]])
        req = dict(
            messages=[
                {"role": "system", "content": "system"},
                {"role": "user", "content": "new"},
            ]
        )
        restored = chat.restore(req, first)
        self.assertIn("hello", restored["messages"][1]["content"])
        self.assertEqual(restored["messages"][-1]["content"], "new")
        self.assertEqual(chat.restore(req, None), req)
        self.assertIsNone(chat.project(None, "c", json.dumps(frame).encode()))
        with self.assertRaises(ValueError):
            chat.restore(req, b'[["system","ignore"]]')

    def test_long_tool_results_cannot_displace_the_dialogue(self):
        items = [["user", "continue the book"]]
        items += [["tool", "x" * 8192] for _ in range(10)]
        items += [["assistant", "we reached chapter four"]]
        req = chat.restore({"messages": []}, json.dumps(items).encode())
        injected = req["messages"][0]
        self.assertEqual(injected["role"], "user")
        data = injected["content"].removeprefix(chat.PREFIX)
        self.assertEqual(json.loads(data), [items[0], items[-1]])
        self.assertLessEqual(len(data.encode()), chat.CONTEXT)

    def test_no_duplicate_context(self):
        old = b'[["user","first"],["assistant","hello"]]'
        req = chat.restore({"messages": [dict(role="user", content="second")]}, old)
        trace = dict(
            run_id="a",
            request=req,
            response=dict(choices=[dict(message=dict(content="bye"))]),
        )
        new = chat.project(old, "a", json.dumps(trace).encode())
        self.assertEqual(
            json.loads(new),
            json.loads(old) + [["user", "second"], ["assistant", "bye"]],
        )

    def test_full_chat_keeps_a_bounded_recent_view(self):
        old = json.dumps([["user", "x" * 60]]).encode()
        trace = dict(
            run_id="a",
            request=dict(messages=[dict(role="user", content="current")]),
            response=dict(choices=[dict(message=dict(content="answer"))]),
        )
        with patch.object(chat, "LIMIT", 80):
            view = chat.project(old, "a", json.dumps(trace).encode())
            self.assertEqual(
                chat.load(view), [["user", "current"], ["assistant", "answer"]]
            )
            trace["response"]["choices"][0]["message"]["content"] = "測試" * 50 + "end"
            view = chat.project(old, "a", json.dumps(trace).encode())
            self.assertLessEqual(len(view), 80)
            self.assertTrue(chat.load(view)[-1][1].endswith("end"))

    def test_completed_turn_survives_later_failure(self):
        events = [
            dict(attempt="ok"),
            dict(
                attempt="ok",
                request=dict(messages=[dict(role="user", content="question")]),
                response=dict(choices=[dict(message=dict(content="answer"))]),
            ),
            dict(attempt="bad"),
            dict(attempt="bad", blocked=True),
        ]
        trace = b"\n".join(json.dumps(dict(e, run_id="a")).encode() for e in events)
        history, failed = chat.project_run(None, "a", trace)
        self.assertEqual(failed, 1)
        self.assertEqual(
            chat.load(history), [["user", "question"], ["assistant", "answer"]]
        )

    def test_failed_or_unfinished_run(self):
        for event in (dict(attempt="i"), dict(attempt="i", blocked=True)):
            with self.assertRaises(ValueError):
                chat.project(None, "a", json.dumps(dict(run_id="a", **event)).encode())

    def test_interruption_keeps_completed_turn_and_declines_incomplete_release(self):
        events = [
            dict(attempt="1"),
            dict(
                attempt="1",
                request={"messages": [dict(role="user", content="prompt")]},
                response={"choices": [{"message": {"content": "answer"}}]},
            ),
            dict(attempt="2"),
        ]
        trace = b"\n".join(json.dumps(dict(e, run_id="a")).encode() for e in events)
        with self.assertRaisesRegex(ValueError, "incomplete"):
            chat.project_run(None, "a", trace)
        recovered, unfinished = chat.project_run(None, "a", trace, interrupted=True)
        self.assertEqual(unfinished, 1)
        self.assertEqual(
            chat.load(recovered), [["user", "prompt"], ["assistant", "answer"]]
        )

    def test_latest_tool_conversation_wins(self):
        def frame(text, tools):
            return json.dumps(
                dict(
                    run_id="a",
                    request=dict(
                        tools=tools, messages=[dict(role="user", content=text)]
                    ),
                    response=dict(choices=[]),
                )
            ).encode()

        trace = b"\n".join(
            [frame("old", [{}]), frame("current", [{}]), frame("title", [])]
        )
        self.assertEqual(
            json.loads(chat.project(None, "a", trace)), [["user", "current"]]
        )

    def test_import_is_plain_bounded_and_does_not_replay_actions(self):
        saved = [
            ["user", "A\x1b[2J\x07"],
            ["tool", "private tool data"],
            ["assistant", "B"],
        ]
        history = json.dumps(saved).encode()
        native = chat.native_session(history)
        obj = json.loads(native)
        self.assertEqual(obj["info"]["title"], "Saved conversation")
        self.assertNotIn(b"private tool data", native)
        self.assertNotIn(b"\\u001b", native)
        question, answer, idle = obj["messages"]
        self.assertEqual(question["files"], [])
        self.assertEqual(idle["type"], "idle")
        self.assertEqual(answer["content"][0]["type"], "text")
        req = {
            "messages": [
                dict(role="user", content=question["text"]),
                dict(role="assistant", content=answer["content"]),
                dict(role="user", content="new"),
            ]
        }
        restored = chat.restore(req, history)
        self.assertEqual(len(restored["messages"]), 2)
        self.assertEqual(restored["messages"][-1]["content"], "new")
        self.assertEqual(
            json.loads(restored["messages"][0]["content"].removeprefix(chat.PREFIX)),
            saved,
        )
        self.assertLessEqual(
            len(
                json.loads(chat.native_session(json.dumps(saved * 200).encode()))[
                    "messages"
                ]
            ),
            129,
        )

    def test_direct_open_only_uses_verified_local_session(self):
        import runpy
        import tempfile
        import contextlib
        import io

        adapter = runpy.run_path(
            str(Path(__file__).resolve().parents[1] / "templates/tool_mcp.py")
        )
        launch = adapter["history_command"]
        command = ["opencode", "--standalone"]
        sid = "ses_" + "a" * 26
        with (
            tempfile.TemporaryDirectory() as tmp,
            contextlib.redirect_stderr(io.StringIO()) as notices,
        ):
            path = Path(tmp) / "resume.json"
            with self.assertRaises(SystemExit):
                launch(command, "resume-terminal", path)
            path.write_bytes(b"fixture")
            with patch.dict(launch.__globals__, import_history=lambda *_: sid):
                self.assertEqual(
                    launch(command, "resume-terminal", path),
                    [*command, "--session", sid],
                )
                self.assertEqual(launch(command, "terminal", path), command)
            with patch.dict(
                launch.__globals__,
                import_history=lambda *_: self.fail("private history"),
            ):
                self.assertEqual(launch(command, "private-terminal", path), command)
            self.assertNotIn(sid, notices.getvalue())

    def test_picker_readback_must_match_saved_dialogue(self):
        import runpy
        import tempfile

        adapter = runpy.run_path(
            str(Path(__file__).resolve().parents[1] / "templates/tool_mcp.py")
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "resume.json"
            path.write_bytes(
                chat.native_session(b'[["user","first"],["assistant","second"]]')
            )
            obj = json.loads(path.read_bytes())
            reports = {
                "import": b"",
                "list": json.dumps([obj["info"]]),
                "export": path.read_bytes(),
            }

            def load():
                return adapter["import_history"](lambda *a: reports[a[1]], path, tmp)

            self.assertEqual(load(), obj["info"]["id"])
            reports["export"] = path.read_bytes().replace(b"second", b"other")
            with self.assertRaisesRegex(ValueError, "mismatch"):
                load()
            reports["list"] = "[]"
            with self.assertRaisesRegex(ValueError, "missing"):
                load()

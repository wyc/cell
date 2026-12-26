"""Run the actual command loop and launcher teardown with synthetic local data."""

import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
guest = runpy.run_path(str(ROOT / "templates/runner.py"))
start_tools = guest["start_tools"]
source = (ROOT / "templates/tool_worker.py").read_text()
# Only Linux bubblewrap and preflight are replaced. Preserve the real FD layout.
source = (
    source[: source.index("if __name__ ==")]
    + """
serve(socket.fromfd(0,socket.AF_UNIX,socket.SOCK_STREAM),
      socket.fromfd(1,socket.AF_UNIX,socket.SOCK_STREAM))
"""
)


def spawn(agent, mode, args, out, chat, **kwargs):
    assert mode == "tools"
    proc = subprocess.Popen([sys.executable, "-IB", "-c", source], cwd=out, **kwargs)
    children.append(proc)
    return proc


for case in ("success", "controller failure", "busy"):
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        path = Path(tmp)
        children = []
        with (
            patch.dict(
                start_tools.__wrapped__.__globals__,
                WORK=path,
                spawn=spawn,
                pwd=SimpleNamespace(
                    getpwnam=lambda name: SimpleNamespace(
                        pw_uid=65534 if name == "nobody" else 65533, pw_gid=65534
                    )
                ),
            ),
            patch("os.chown"),
        ):
            try:
                with start_tools(SimpleNamespace(pw_uid=os.getuid()), path, False):
                    assert children[0].poll() is None
                    if case == "success":
                        import time

                        def invoke(command):
                            with socket.socket(socket.AF_UNIX) as job:
                                job.settimeout(5)
                                job.connect(str(path / "link/socket"))
                                job.sendall(command)
                                job.shutdown(socket.SHUT_WR)
                                with job.makefile("rb") as result:
                                    return result.read(65538)

                        assert (
                            invoke(b"cell-job start printf ready && exec sleep 20")
                            == b"\0job 1"
                        )
                        for _ in range(100):
                            if invoke(b"cell-job logs 1").endswith(b"ready"):
                                break
                            time.sleep(0.01)
                        else:
                            raise AssertionError("No job output")
                        assert b'"exit": null' in invoke(b"cell-job status")
                        assert invoke(b"cell-job stop 1") == b"\0Stop requested"
                        assert invoke(b"cell-job start exec sleep 20") == b"\0job 2"
                    with socket.socket(socket.AF_UNIX) as conn:
                        conn.settimeout(5)
                        conn.connect(str(path / "link/socket"))
                        if case == "busy":
                            conn.sendall(b"touch started && sleep 30")
                            conn.shutdown(socket.SHUT_WR)
                            import time

                            for _ in range(100):
                                if (path / "started").exists():
                                    break
                                time.sleep(0.02)
                            assert (path / "started").exists()
                        else:
                            conn.sendall(b"printf test")
                            conn.shutdown(socket.SHUT_WR)
                            assert conn.recv(64) == b"\0test"
                    if case == "controller failure":
                        raise ValueError("fixture")
            except ValueError as exc:
                assert case == "controller failure" and str(exc) == "fixture"
            except RuntimeError as exc:
                assert case == "busy" and "failed to stop" in str(exc)
            else:
                assert case == "success"
            assert children[0].returncode == (1 if case == "busy" else 0)
            print("PASS worker reaped on", case)

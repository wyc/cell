"""Exercise the repository command paths with temporary storage and simulated guests.

The gateway subprocesses, TLS, transfer frames, locks, interrupted turn and
scanner are real. No Lima, provider, admin commands or existing cells are used.
"""

import asyncio
import contextlib
import io
import json
import runpy
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
forward = runpy.run_path(str(ROOT / "templates/runner.py"))["forward"]
apps = cli["main"].__globals__
states = {}
access = {}
inputs = {}
power_off = threading.Event()
pair = None


def boot(root, c, *, block_gateway=False):
    assert not block_gateway
    assert states[cli["vm_name"](root.name)] == "Stopped"
    states[cli["vm_name"](root.name)] = "Running"
    power_off.clear()


def simulated_lima(cmd, vm, *args, **kw):
    if cmd == "list":
        assert (vm, *args) == ("--format", "{{.Name}} {{.Status}}")
        inventory = states.copy()
        return subprocess.CompletedProcess(
            [],
            0,
            stdout="".join(f"{name} {status}\n" for name, status in inventory.items()),
        )
    if cmd == "clone":
        assert vm == cli["BASE"] and args[0].startswith("cellp-")
        assert args[0] not in states
        states[args[0]] = "Stopped"
        folder = home / "lima" / args[0]
        folder.mkdir()
        (folder / "disk").write_bytes(b"simulated disposable disk")
        return
    if cmd == "delete":
        name = args[-1]
        assert name.startswith("cellp-") and states[name] == "Stopped"
        folder = home / "lima" / name
        (folder / ".cell-owner").unlink()
        (folder / "disk").unlink()
        folder.rmdir()
        del states[name]
        return
    assert cmd == "stop" and states[vm] == "Running"
    states[vm] = "Stopped"
    if "--force" in args:
        power_off.set()


async def turn(name):
    config = access[name]
    assert (
        config["mode"] == "incognito"
        and config["session"] is None
        and not config["chat"]
    )
    seed = inputs[name]["request.txt"].decode().removeprefix("prompt")
    probe = cli["cell_checks"].Fixture(seed)
    assert inputs[name] == probe.inputs()

    async def call(request):
        return await forward(
            config["port"],
            config["token"],
            ssl.create_default_context(cadata=config["ca"]),
            None if request is None else json.dumps(request).encode(),
            address="127.0.0.1",
        )

    assert await call(None) == (b"R", b"")
    body = dict(
        model="default",
        messages=[dict(role="user", content=cli["PRIVATE_REQUEST"])],
        tools=[dict(function=dict(name="workspace_shell"))],
    )
    kind, data = await call(body)
    assert kind == b"J"
    command = json.loads(data)["choices"][0]["message"]["tool_calls"][0]["function"][
        "arguments"
    ]
    assert json.loads(command) == {"command": probe.command()}
    if pair:
        pair.wait(5)
    content = "".join(k + seed for k in cli["cell_checks"].OUTPUTS)
    body["messages"].append(dict(role="tool", content=content))
    task = asyncio.create_task(call(body))
    while not task.done():
        if power_off.is_set():
            task.cancel()
            raise subprocess.CalledProcessError(1, "simulated interruption")
        await asyncio.sleep(0.02)
    kind, data = task.result()
    assert kind == b"J"
    return json.loads(data)["choices"][0]["message"]["content"].encode()


def guest(name, sudo, path, mode, *args, **kw):
    assert sudo == "sudo" and path == cli["RUNNER"]
    assert states[cli["vm_name"](name)] == "Running"
    if mode == "prepare":
        access[name] = json.loads(kw["input"])
        inputs[name] = {}
    elif mode in ("receive", "receive-batch"):
        # Independent stage globals keep simultaneous simulated guests separate.
        stage = runpy.run_path(str(ROOT / "templates/runner.py"))["stage"]
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            stage.__globals__["WORK"] = work
            (work / "access").write_text(json.dumps(access[name]))
            (work / "input").mkdir()
            (work / "input.limits").write_text("[0,0]")
            stage(None, mode, io.BytesIO(kw["input"]))
            for item in (work / "input").iterdir():
                assert item.name not in inputs[name]
                inputs[name][item.name] = item.read_bytes()
    elif mode == "work":
        assert args == ("run", cli["PRIVATE_REQUEST"])
        return subprocess.CompletedProcess(
            [], 0, stdout=asyncio.run(turn(name)), stderr=b""
        )
    else:
        assert mode == "cleanup"
        inputs.pop(name)
        access.pop(name)


print(
    "Simulation only. VM operations are replaced with in-memory test doubles.",
    flush=True,
)
with tempfile.TemporaryDirectory() as folder:
    home = Path(folder)
    for name in ("logs", "home/tmp", "keys"):
        (home / name).mkdir(parents=True)
    ports = set()
    for i, name in enumerate(("pilot-a", "pilot-b")):
        root = home / "cells" / name
        root.mkdir(parents=True)
        vm = home / "lima" / cli["vm_name"](name)
        vm.mkdir(parents=True)
        states[vm.name] = "Stopped"
        (vm / "disk").write_bytes(b"temporary simulated disk")
        port = cli["port"](ports)
        ports.add(port)
        (root / "config.json").write_text(
            json.dumps(
                dict(
                    schema=3,
                    generation=str(i) * 32,
                    name=name,
                    expires=time.time() + 60,
                    port=port,
                    ssh=2222 + i,
                )
            )
        )
    original = states.copy()
    with (
        patch.object(
            cli["cell_watchdog"], "guard", return_value=contextlib.nullcontext()
        ),
        patch.dict(
            apps,
            HOME=home,
            CELLS=home / "cells",
            KEYS=home / "keys",
            lima=simulated_lima,
            guest=guest,
            start_vm=boot,
            ready_base=lambda **kw: contextlib.nullcontext(),
            check_guest=lambda *a: None,
        ),
    ):
        for args in (
            ["test", "privacy", "pilot-a"],
            ["test", "privacy", "pilot-a", "--interrupt"],
            ["test", "isolation", "pilot-a", "pilot-b"],
        ):
            if args[1] == "isolation":
                pair = threading.Barrier(2)
            with patch.object(sys, "argv", ["cell", *args]):
                cli["main"]()
            assert states == original
            assert {p.name for p in (home / "lima").iterdir()} == original.keys()
            assert power_off.is_set() == ("--interrupt" in args)
print("Simulated guest lifecycle passed")

"""Operator-run live pilot. Requires disposable credentials and makes paid calls."""

import hashlib
import json
import os
import re
import secrets
import subprocess
from pathlib import Path


def require(condition, reason):
    if not condition:
        raise SystemExit(reason)


def marker():
    return secrets.token_hex(12)


binary = Path(os.getenv("CELL_PILOT_BIN", ""))
name = os.getenv("CELL_PILOT_NAME", "")
require(
    binary.is_absolute()
    and binary.is_file()
    and binary.name == "cell"
    and binary.resolve()
    not in (Path("/usr/local/bin/cell"), Path("/opt/cell/bin/cell"))
    and re.fullmatch(r"pilot[a-z0-9-]{0,24}", name),
    "Requires CELL_PILOT_BIN pointing to a separate pilot wrapper and CELL_PILOT_NAME naming a disposable pilot cell.",
)


def call(*args, data=b""):
    result = subprocess.run(
        [binary, *args], input=data, capture_output=True, timeout=1200
    )
    require(
        result.returncode == 0,
        f"Pilot command failed ({args[0]}). Inspect the disposable installation.",
    )
    return result.stdout, result.stderr


def package(output, expected):
    paths = [
        Path(line.decode())
        for line in output.splitlines()
        if line.startswith(b"/") and line.endswith(b".db.enc")
    ]
    require(
        len(paths) == 1
        and paths[0].parent.name == "export"
        and paths[0].parent.parent.name == name
        and paths[0].name.endswith(expected),
        "Missing package",
    )
    return paths[0]


def show(path, *flags):
    return call("show", path, *flags)[0]


require(
    re.fullmatch(
        rb"cell [34]\.[0-9]+\.[0-9]+(-rc\.[1-9][0-9]{0,2})?",
        call("--version")[0].strip(),
    ),
    "Expected a Cell 3 or 4 pilot",
)
call("doctor")
call("test-egress", name)
project, sibling = "work" + marker(), "other" + marker()
for label in (project, sibling):
    call("workspace", "new", name, label)
fact, work, imported = marker(), marker(), marker()
call("import", name, "brief.txt", "--workspace", project, data=imported.encode())


def normal(label, task, *options):
    _, err = call("run", name, "--workspace", label, *options, task)
    session = re.search(rb"Work session ([0-9a-f]{32})", err)
    require(session, "Missing work session")
    call("verify", name, "--workspace", label, "--require-locked")
    out, _ = call("data", "export", name, "--workspace", label)
    path = package(out, "-export.db.enc")
    turns = json.loads(show(path, "--trace", "--json"))
    requests = [
        event["request"]
        for event in turns
        if event.get("run_id") == session[1].decode() and "request" in event
    ]
    require(requests, "Missing verified requests")
    return show(path, "--cat", "result.txt").decode().strip(), json.dumps(requests)


normal(
    project,
    f"Remember {fact} only in this conversation. Write only {work} to /home/agent/work/note.txt. Copy /input/brief.txt to /home/agent/out/result.txt.",
)
chat = call("chats", name, project)[0].splitlines()
require(len(chat) == 1, "Expected a saved conversation in the new workspace")
recall = "Write only the remembered conversation token to /home/agent/out/result.txt."
answer, request = normal(project, recall)
require(answer == fact and fact in request, "Conversation did not resume")
answer, request = normal(
    project, "Copy /home/agent/work/note.txt to /home/agent/out/result.txt.", "--fresh"
)
require(answer == work and fact not in request, "Fresh chat or work continuity failed")
answer, request = normal(project, recall, "--chat", chat[0].decode())
require(answer == fact, "Explicit chat selection failed")
empty = "Write only CLEAN to /home/agent/out/result.txt if /history, /input/brief.txt and /home/agent/work/note.txt are absent. Otherwise write DIRTY."
answer, request = normal(sibling, empty)
require(
    answer == "CLEAN" and all(value not in request for value in (fact, work, imported)),
    "Sibling isolation failed",
)
before = call("workspaces", name)[0]
for save, retain in ((False, False), (True, False), (False, True)):
    prompt_id, content, filename, reply, delivery = (
        marker(),
        marker(),
        marker() + ".txt",
        marker(),
        marker(),
    )
    task = (
        f"Task {prompt_id}. Read /input/{filename}. If /history, /input/brief.txt and /home/agent/work/note.txt are absent, write only {delivery} to /home/agent/out/result.txt. Otherwise write DIRTY. Reply with only {reply}."
    ).encode()
    frame = (
        json.dumps(dict(prompt=len(task), files=[[filename, len(content)]])).encode()
        + b"\n"
        + task
        + content.encode()
    )
    frame += hashlib.sha256(frame).digest()
    output, err = call(
        "run",
        name,
        "--incognito",
        "--bundle-stdin",
        *(["--save-out"] if save else []),
        *(["--receipts"] if retain else []),
        data=frame,
    )
    run = re.search(rb"Private receipt ID ([0-9a-f]{32})", err)
    require(reply.encode() in output + err, "Missing private response")
    require(bool(run) == retain, "Unexpected receipt retention")
    if retain:
        verdict = json.loads(
            call("verify", name, "--receipts", run[1].decode(), "--require-locked")[0]
        )
        require(
            verdict["retention"] == "receipts" and verdict["verified"] > 0,
            "Invalid private verdict",
        )
    require(
        before == call("workspaces", name)[0],
        "Private session changed workspace listings",
    )
    if save:
        path = package(output, ".db.enc")
        require(
            re.fullmatch(r"private-[0-9a-f]{32}\.db\.enc", path.name),
            "Unexpected private filename",
        )
        require(
            show(path, "--cat", "result.txt").strip() == delivery.encode(),
            "Private output mismatch",
        )
        require(b"result.txt" in show(path, "--review"), "Review failed")
        require(
            all(
                not json.loads(show(path, opt, "--json"))
                for opt in ("--trace", "--audit")
            ),
            "Private package contains history",
        )
        require(
            len(json.loads(show(path, "--list", "--json"))) == 1,
            "Unexpected private files",
        )
        raw = path.read_bytes()
        require(
            all(
                value.encode() not in raw
                for value in (prompt_id, content, filename, reply, delivery)
            ),
            "Plaintext in private package",
        )
    else:
        require(b".db.enc" not in output, "Discard published a package")
print(
    "Pilot continuity, isolation, private receipts, discard and encrypted delivery passed. System-level retention checks remain separate."
)

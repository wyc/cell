"""Optional guest-only development services. The operator controls all image pins."""

import contextlib
import json
import os
from pathlib import Path
import re
import socket
import shutil
import subprocess
import sys
import tempfile
import time

PINS = Path("/etc/cell-services.json")
ENGINE = Path("/run/cell-engine")
UNIT = "cell-services.service"
DOCKER = ["/usr/bin/docker", "--host", "unix:///run/cell-engine/engine.sock"]
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/run/cell-engine"}
SPECS = {
    "redis": ("redis:7.4", 6379, "/data", ["redis-cli", "ping"]),
    "postgres": (
        "postgres:16-bookworm",
        5432,
        "/var/lib/postgresql/data",
        ["pg_isready", "-h", "127.0.0.1", "-U", "postgres"],
    ),
}


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("Duplicate service setting")
    return dict(items)


def pins(raw):
    if len(raw) > 4096:
        raise ValueError("Service file too large")
    spec = json.loads(raw, object_pairs_hook=unique)
    if (
        not isinstance(spec, dict)
        or set(spec) != {"services"}
        or not isinstance(spec["services"], dict)
    ):
        raise ValueError("Expected a services object")
    result = {}
    for name, conf in spec["services"].items():
        if (
            name not in SPECS
            or not isinstance(conf, dict)
            or set(conf) != {"image"}
            or not isinstance(conf["image"], str)
            or not re.fullmatch(
                re.escape(SPECS[name][0]) + r"@sha256:[0-9a-f]{64}", conf["image"]
            )
        ):
            raise ValueError(
                "Expected a pinned Redis or Postgres service with only an image"
            )
        result[name] = conf["image"]
    return result


def engine():
    return [
        "/usr/bin/systemd-run",
        "--quiet",
        "--collect",
        "--unit=" + UNIT,
        "-p",
        "PrivateNetwork=yes",
        "-p",
        "KillMode=control-group",
        "-p",
        "Delegate=yes",
        "-p",
        "TimeoutStopSec=8",
        shutil.which("dockerd", path=ENV["PATH"]) or "/usr/bin/dockerd",
        "--host=unix:///run/cell-engine/engine.sock",
        "--exec-root=/run/cell-engine/exec",
        "--data-root=/var/lib/cell-engine",
        "--storage-driver=vfs",
        "--bridge=none",
        "--iptables=false",
        "--ip6tables=false",
        "--ip-forward=false",
        "--ip-masq=false",
        "--userland-proxy=false",
        "--log-driver=none",
        "--group=root",
        "--pidfile=/run/cell-engine/daemon.pid",
    ]


def run_args(name, image, leader):
    _, _, volume, _ = SPECS[name]
    args = [
        "run",
        "--detach",
        "--rm",
        "--pull=never",
        "--name=cell-" + name,
        "--network=" + ("container:cell-" + leader if leader else "none"),
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=999:999",
        "--memory=768m",
        "--memory-swap=768m",
        "--cpus=1",
        "--pids-limit=128",
        "--log-driver=none",
        "--no-healthcheck",
        "--tmpfs=/tmp:rw,nodev,nosuid,noexec,size=64m",
        "--tmpfs="
        + volume
        + ":rw,nodev,nosuid,noexec,uid=999,gid=999,mode=0700,size=384m",
    ]
    if name == "postgres":
        args += [
            "--tmpfs=/var/run/postgresql:rw,nosuid,nodev,noexec,uid=999,gid=999,size=4m",
            "--env=POSTGRES_HOST_AUTH_METHOD=trust",
        ]
    args.append(image)
    if name == "redis":
        args += [
            "redis-server",
            "--bind",
            "127.0.0.1",
            "--save",
            "",
            "--appendonly",
            "no",
        ]
    else:
        args += ["postgres", "-c", "listen_addresses=127.0.0.1"]
    return args


def docker(*args, check=True, timeout=20):
    return subprocess.run(
        [*DOCKER, *args],
        cwd="/",
        env=ENV,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=None if check and __name__ == "__main__" else subprocess.DEVNULL,
        timeout=timeout,
        check=check,
    )


# Keep routine probes short. VFS copies the image tree when creating a
# container, which can take much longer on a nested, cold virtual disk.
CREATE_TIMEOUT = 90
STAGES = {
    80: "starting the private container engine",
    81: "creating Redis",
    82: "waiting for Redis readiness",
    83: "creating PostgreSQL",
    84: "waiting for PostgreSQL readiness",
    85: "checking the private service network",
}


class ServiceFailure(RuntimeError):
    def __init__(self, code, timed_out):
        self.status = code + (10 if timed_out else 0)
        super().__init__(failure_message(self.status))


def failure_message(status):
    if status in STAGES:
        return f"Service setup failed while {STAGES[status]}."
    if status - 10 in STAGES:
        return f"Service setup timed out while {STAGES[status - 10]}."
    return None


@contextlib.contextmanager
def stage(code):
    # Only a fixed status crosses the guest boundary. No daemon output or
    # guest-controlled strings are printed to an operator's terminal.
    try:
        yield
    except (TimeoutError, subprocess.TimeoutExpired) as exc:
        raise ServiceFailure(code, True) from exc
    except (OSError, RuntimeError, subprocess.CalledProcessError) as exc:
        raise ServiceFailure(code, False) from exc


def wait_engine():
    deadline = time.monotonic() + 40
    while docker("info", check=False).returncode:
        if time.monotonic() >= deadline:
            raise TimeoutError("Guest service readiness timed out")
        time.sleep(0.3)


# One exec per service. Running a new Docker CLI, runc and process for
# every poll competes with initdb for disk and CPU on cold nested guests.
# The probe exits with the container. Its parent owns the wall-clock limit.
PROBE = """
while :; do
    "$@" && exit 0
    case $? in
        1|2) sleep 1 || exit 1 ;;
        *) exit 1 ;;
    esac
done
"""


def wait_database(name):
    timeout = {"postgres": 120, "redis": 40}[name]
    docker(
        "exec",
        "cell-" + name,
        "/bin/sh",
        "-c",
        PROBE,
        "probe",
        *SPECS[name][3],
        timeout=timeout,
    )


class ServiceUnavailable(ValueError):
    """The selected guest does not contain the operator-approved images."""


def start(work, names, approved):
    if not names or len(set(names)) != len(names) or not set(names) <= approved.keys():
        raise ValueError("Unsupported service selection")
    installed = pins(PINS.read_bytes()) if PINS.exists() else {}
    if any(installed.get(name) != approved[name] for name in names):
        raise ServiceUnavailable(
            "Service image unavailable. Refresh the service-enabled base"
        )
    with stage(80):
        ENGINE.mkdir(mode=0o700)
        (work / "engine").touch(exist_ok=False)
        subprocess.run(engine(), check=True, timeout=20)
        wait_engine()
    for i, name in enumerate(names):
        code = {"redis": 81, "postgres": 83}[name]
        with stage(code):
            docker(
                *run_args(name, approved[name], names[0] if i else None),
                timeout=CREATE_TIMEOUT,
            )
        with stage(code + 1):
            wait_database(name)
    with stage(85):
        verify_network(work, names)


def verify_network(work, names):
    # systemd can hide the engine's namespace mounts from the guest. Resolve
    # the running leader through Docker, then pin its netns identity for joins.
    def leader_pid():
        raw = docker(
            "inspect", "--format={{.State.Pid}}", "cell-" + names[0]
        ).stdout.strip()
        if not re.fullmatch(rb"[1-9][0-9]{0,7}", raw) or int(raw) <= 1:
            raise RuntimeError("Service is not running")
        return int(raw)

    pid = leader_pid()
    key = f"/proc/{pid}/ns/net"
    inode = os.stat(key).st_ino
    if leader_pid() != pid:
        raise RuntimeError("Service process changed")
    target = work / "service-net"
    target.touch(mode=0o600, exist_ok=False)
    # Persist the verified path only in this session's root-owned scratch area.
    target.write_text(json.dumps([pid, inode, names]))
    with network(work):
        for name in names:
            with socket.create_connection(("127.0.0.1", SPECS[name][1]), timeout=3):
                pass


def selected(work):
    state = work / "service-net"
    return json.loads(state.read_bytes())[2] if state.exists() else []


@contextlib.contextmanager
def network(work):
    pid, inode, _ = json.loads((work / "service-net").read_bytes())
    key = f"/proc/{int(pid)}/ns/net"
    original = os.open("/proc/self/ns/net", os.O_RDONLY)
    try:
        if (
            os.stat(key).st_ino != inode
            or os.fstat(original).st_ino == inode
            or os.stat("/proc/1/ns/net").st_ino == inode
        ):
            raise RuntimeError("Invalid service namespace")
        fd = os.open(key, os.O_RDONLY)
        try:
            if os.fstat(fd).st_ino != inode:
                raise RuntimeError("Service namespace changed")
            os.setns(fd, os.CLONE_NEWNET)
        finally:
            os.close(fd)
        if [name for _, name in socket.if_nameindex()] != ["lo"]:
            raise RuntimeError("Service network is not isolated")
        yield
    finally:
        try:
            os.setns(original, os.CLONE_NEWNET)
        finally:
            os.close(original)


def stop(work):
    if (work / "engine").exists():
        try:
            # Remove dependants before the container that owns the network.
            for name in reversed(selected(work)):
                docker(
                    "rm", "--force", "--volumes", "cell-" + name, check=False, timeout=3
                )
        finally:
            subprocess.run(["/usr/bin/systemctl", "stop", UNIT], check=True, timeout=10)


def verify_build():
    """Run only on the synthetic clean base. Never open a session or operator files."""
    approved = pins(PINS.read_bytes())
    if not approved:
        raise ValueError("Missing service images")
    with tempfile.TemporaryDirectory(dir="/run") as directory:
        work = Path(directory)
        try:
            start(work, list(approved), approved)
            if "redis" in approved:
                if (
                    docker("exec", "cell-redis", "redis-cli", "ping").stdout.strip()
                    != b"PONG"
                ):
                    raise RuntimeError("Redis readiness failed")
            if "postgres" in approved:
                result = docker(
                    "exec",
                    "cell-postgres",
                    "psql",
                    "-h",
                    "127.0.0.1",
                    "-U",
                    "postgres",
                    "-Atc",
                    "SELECT 42",
                )
                if result.stdout.strip() != b"42":
                    raise RuntimeError("Postgres query failed")
        finally:
            stop(work)
    print("PASS pinned guest services, private loopback and shutdown")


if __name__ == "__main__" and sys.argv[1:] == ["--verify-build"]:
    verify_build()
elif __name__ == "__main__":
    # Only the clean guest builder may fetch images, before any user data.
    for ref in pins(Path(sys.argv[1]).read_bytes()).values():
        print(ref)

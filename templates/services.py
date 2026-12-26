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

ENABLED = Path("/etc/cell-service-engine")
ENGINE = Path("/run/cell-engine")
UNIT = "cell-services.service"
DOCKER = ["/usr/bin/docker", "--host", "unix:///run/cell-engine/engine.sock"]
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "HOME": "/run/cell-engine"}


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("Duplicate service setting")
    return dict(items)


DIGEST = r"sha256:[0-9a-f]{64}"
IMAGE = (
    r"[a-z0-9][a-z0-9.-]*(?::[0-9]{1,5})?(?:/[a-z0-9][a-z0-9._-]*)+:[\w.-]{1,128}@"
    + DIGEST
)


def pins(raw):
    if len(raw) > 65536:
        raise ValueError("Service file too large")
    doc = json.loads(raw, object_pairs_hook=unique)
    if (
        not isinstance(doc, dict)
        or set(doc) != {"services"}
        or not isinstance(doc["services"], dict)
    ):
        raise ValueError("Expected a services object")
    for name, conf in doc["services"].items():
        if not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", name) or not isinstance(
            conf, dict
        ):
            raise ValueError("Invalid service name or definition")
        if set(conf) - {
            "image",
            "user",
            "ports",
            "tmpfs",
            "args",
            "env",
            "worker",
            "probe",
            "previous",
        }:
            raise ValueError("Unsupported service option")
        previous = conf.get("previous", [])
        if not isinstance(previous, list) or any(
            not isinstance(v, str) or not re.fullmatch(DIGEST, v) for v in previous
        ):
            raise ValueError("Expected previous image digests")
        if not re.fullmatch(IMAGE, conf.get("image", ""), re.ASCII) or not re.fullmatch(
            r"[1-9]\d{0,7}:[1-9]\d{0,7}", conf.get("user", ""), re.ASCII
        ):
            raise ValueError("Expected a pinned registry image and non-root UID:GID")
        ports = conf.get("ports")
        if (
            not isinstance(ports, list)
            or not 1 <= len(ports) <= 8
            or any(type(p) != int or not 1024 <= p <= 65535 for p in ports)
        ):
            raise ValueError("Expected unprivileged service ports")
        mounts = conf.get("tmpfs", {})
        if (
            not isinstance(mounts, dict)
            or any(
                not re.fullmatch(
                    r"/(?:var|data|run|opt|home|srv)(?:/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*",
                    k,
                )
                or type(v) != int
                or v <= 0
                for k, v in mounts.items()
            )
            or sum(mounts.values()) > 512
        ):
            raise ValueError("Invalid service temporary storage")
        for key in ("args", "probe"):
            cmd = conf.get(key, [])
            if not isinstance(cmd, list) or any(
                not isinstance(v, str) or "\0" in v for v in cmd
            ):
                raise ValueError("Expected service argument array")
        for key in ("env", "worker"):
            env = conf.get(key, {})
            if not isinstance(env, dict) or any(
                not re.fullmatch("[A-Z][A-Z0-9_]*", k)
                or not isinstance(v, str)
                or not v.isprintable()
                for k, v in env.items()
            ):
                raise ValueError("Invalid service environment")
        for key, value in conf.get("worker", {}).items():
            match = re.fullmatch(
                r"[a-z][a-z0-9+.-]*://(?:[\w.-]+@)?127\.0\.0\.1:(\d{1,5})(?:/[\w./-]*)?",
                value,
                re.ASCII,
            )
            if not key.endswith("_URL") or not match or int(match[1]) not in ports:
                raise ValueError("Worker URLs must use a selected loopback port")
    return doc["services"]


def selection(specs, names):
    if (
        not 1 <= len(names) <= 4
        or len(set(names)) != len(names)
        or not set(names) <= specs.keys()
    ):
        raise ValueError("Choose up to four different installed service definitions")
    for key in ("ports", "worker"):
        values = [v for name in names for v in specs[name].get(key, [])]
        if len(values) != len(set(values)):
            raise ValueError("Conflicting service ports or variables")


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


def run_args(name, image, leader, conf):
    uid, gid = conf["user"].split(":")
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
        "--user=" + conf["user"],
        "--memory=768m",
        "--memory-swap=768m",
        "--cpus=1",
        "--pids-limit=128",
        "--log-driver=none",
        "--no-healthcheck",
        "--tmpfs=/tmp:rw,nodev,nosuid,noexec,size=64m",
    ]
    for path, mb in conf.get("tmpfs", {}).items():
        args.append(
            f"--tmpfs={path}:rw,nodev,nosuid,noexec,uid={uid},gid={gid},mode=0700,size={mb}m"
        )
    args.extend(
        "--env=" + key + "=" + value for key, value in conf.get("env", {}).items()
    )
    return [*args, image, *conf.get("args", [])]


def docker(*args, check=True, timeout=20, stdin=subprocess.DEVNULL):
    return subprocess.run(
        [*DOCKER, *args],
        cwd="/",
        env=ENV,
        stdin=stdin,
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
    81: "loading OCI images",
    82: "checking imported image identity",
    83: "creating a service",
    84: "waiting for service readiness",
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


def wait_ready(name, probe):
    if probe:
        docker(
            "exec", "cell-" + name, "/bin/sh", "-c", PROBE, "probe", *probe, timeout=120
        )


class ServiceUnavailable(ValueError):
    """The guest lacks the optional engine."""


def start_engine(work):
    if not ENABLED.is_file():
        raise ServiceUnavailable("Rebuild the guest with the OCI engine")
    with stage(80):
        ENGINE.mkdir(mode=0o700)
        (work / "engine").touch(exist_ok=False)
        subprocess.run(engine(), check=True, timeout=20)
        wait_engine()


def start(work, names, stream):
    # Read only the framed header. Docker receives the remaining raw fd.
    header = stream.readline(131073)
    if not header.endswith(b"\n") or len(header) > 131072:
        raise ValueError("Invalid service header")
    doc = json.loads(header, object_pairs_hook=unique)
    specs = pins(json.dumps({"services": doc["services"]}))
    selection(specs, names)
    ids = doc["ids"]
    if (
        set(names) != set(specs)
        or set(ids) != set(names)
        or any(not re.fullmatch(DIGEST, x) for x in ids.values())
    ):
        raise ValueError("Invalid service identity")
    start_engine(work)
    with stage(81):
        docker("load", "--quiet", stdin=stream, timeout=300)
    with stage(82):
        for image in ids.values():
            if (
                docker("image", "inspect", "--format={{.Id}}", image).stdout.strip()
                != image.encode()
            ):
                raise RuntimeError("Unexpected image ID")
    for i, name in enumerate(names):
        with stage(83):
            docker(
                *run_args(name, ids[name], names[0] if i else None, specs[name]),
                timeout=CREATE_TIMEOUT,
            )
        with stage(84):
            wait_ready(name, specs[name].get("probe"))
    with stage(85):
        verify_network(work, names, specs)


def verify_network(work, names, specs):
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
    env = {k: v for name in names for k, v in specs[name].get("worker", {}).items()}
    target.write_text(json.dumps([pid, inode, names, env]))
    with network(work):
        deadline = time.monotonic() + 120
        for name in names:
            for port in specs[name]["ports"]:
                while True:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=3):
                            break
                    except ConnectionRefusedError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError("Port readiness failed")
                        time.sleep(0.5)


def worker_env(work):
    return json.loads((work / "service-net").read_bytes())[3]


def selected(work):
    state = work / "service-net"
    return json.loads(state.read_bytes())[2] if state.exists() else []


@contextlib.contextmanager
def network(work):
    pid, inode, *_ = json.loads((work / "service-net").read_bytes())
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
    with tempfile.TemporaryDirectory(dir="/run") as directory:
        work = Path(directory)
        try:
            start_engine(work)
        finally:
            stop(work)
    print("PASS private OCI engine and shutdown")


if __name__ == "__main__" and sys.argv[1:] == ["--verify-build"]:
    verify_build()

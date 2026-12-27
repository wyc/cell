"""Optional guest-only development services. The operator controls all image pins."""

import contextlib
from concurrent.futures import ThreadPoolExecutor
import hashlib
import stat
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
            "volumes",
            "entrypoint",
            "working_dir",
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
            or any(type(p) is not int or not 1024 <= p <= 65535 for p in ports)
        ):
            raise ValueError("Expected unprivileged service ports")
        mounts = conf.get("tmpfs", {})
        if (
            not isinstance(mounts, dict)
            or any(
                not re.fullmatch(
                    r"/(?:var|data|persisted-data|run|opt|home|srv)(?:/[a-zA-Z0-9_][a-zA-Z0-9_.-]*)*",
                    k,
                )
                or type(v) is not int
                or v <= 0
                for k, v in mounts.items()
            )
            or sum(mounts.values()) > 512
        ):
            raise ValueError("Invalid service temporary storage")
        volumes = conf.get("volumes", {})
        if (
            not isinstance(volumes, dict)
            or len(volumes) > 8
            or any(
                not re.fullmatch("[a-z][a-z0-9-]{0,30}", label)
                or not isinstance(path, str)
                or path not in mounts
                for label, path in volumes.items()
            )
            or len(set(volumes.values())) != len(volumes)
        ):
            raise ValueError("Each named volume needs a distinct incognito tmpfs")
        if volumes and any(
            a.startswith(b + "/") or b.startswith(a + "/")
            for a in volumes.values()
            for b in mounts
            if a != b
        ):
            raise ValueError("Overlapping service mounts")
        if "entrypoint" in conf and (
            not isinstance(conf["entrypoint"], str)
            or not re.fullmatch(
                r"/(?:usr/(?:local/)?)?bin/[a-zA-Z0-9_][a-zA-Z0-9_.-]*",
                conf["entrypoint"],
            )
        ):
            raise ValueError(
                "Expected an absolute service executable in a bin directory"
            )
        if "working_dir" in conf and conf["working_dir"] != "/tmp":
            raise ValueError(
                "Only the private temporary directory can override the image working directory"
            )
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


def selection(specs, names, *, error=ValueError):
    if not set(names) <= specs.keys():
        raise error("Unknown service. Check the installed service definitions.")
    if not 1 <= len(names) <= 4 or len(set(names)) != len(names):
        raise error(
            "Choose up to four different services including those already in the profile."
        )
    for key in ("ports", "worker"):
        values = [v for name in names for v in specs[name].get(key, [])]
        if len(values) != len(set(values)):
            raise error(
                "Conflicting service ports or variables. Select services with distinct ports and variables."
            )


def storage_driver():
    # Fresh ext4 guests can share lower layers. Older or prebooted guests
    # without OverlayFS support retain the portable VFS driver.
    if (
        sys.platform == "linux"
        and "overlay" in Path("/proc/filesystems").read_text().split()
    ):
        return "overlay2"
    return "vfs"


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
        "--storage-driver=" + storage_driver(),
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


VOLUMES = Path("/run/cell-volume/services")


def volumes_for(name, image, conf):
    # Only a catalogued destination and an administrator-created guest
    # directory can back a volume. Never mount Docker's own daemon state.
    result = {}
    for label, dest in conf.get("volumes", {}).items():
        ident = "cell-" + hashlib.sha256(f"{name}/{label}".encode()).hexdigest()
        folder = VOLUMES / ident
        binding = json.dumps([image, conf["user"], dest]).encode()
        data = folder / "data"
        if not os.path.lexists(folder):
            with tempfile.TemporaryDirectory(dir=VOLUMES) as tmp:
                staged = Path(tmp) / "new"
                staged.mkdir(mode=0o700)
                (staged / "binding").write_bytes(binding)
                (staged / "data").mkdir(mode=0o700)
                os.chown(staged / "data", *map(int, conf["user"].split(":")))
                staged.rename(folder)
        st = folder.lstat()
        if (
            not stat.S_ISDIR(st.st_mode)
            or st.st_uid != 0
            or st.st_mode & 0o077
            or not stat.S_ISREG((folder / "binding").lstat().st_mode)
            or (folder / "binding").read_bytes() != binding
            or not stat.S_ISDIR(data.lstat().st_mode)
        ):
            raise RuntimeError("Incompatible service volume")
        docker(
            "volume",
            "create",
            "--driver",
            "local",
            "--opt",
            "type=none",
            "--opt",
            "o=bind",
            "--opt",
            "device=" + str(data),
            ident,
        )
        result[dest] = ident
    return result


def run_args(name, image, leader, conf, volumes=None):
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
    if "working_dir" in conf:
        args.append("--workdir=" + conf["working_dir"])
    if "entrypoint" in conf:
        args.append("--entrypoint=" + conf["entrypoint"])
    for path, mb in conf.get("tmpfs", {}).items():
        if volumes and path in volumes:
            args.append(
                f"--mount=type=volume,src={volumes[path]},dst={path},volume-nocopy"
            )
            continue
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
    86: "opening service data. Check the pinned image, UID and volume path",
    87: "checking the prepared OCI inventory. Clear and prepare the selected images again",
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


def check_inventory(ids):
    # A seed must contain image layers only. No previous container, writable
    # volume or unselected image may be inherited by another launch.
    with stage(87):
        actual = docker("image", "ls", "-aq", "--no-trunc").stdout.splitlines()
        if (
            set(actual) != {image.encode() for image in ids}
            or docker("ps", "-aq").stdout.strip()
            or docker("volume", "ls", "-q").stdout.strip()
        ):
            raise RuntimeError("Unexpected prepared OCI inventory")


def load_images(stream, ids, cached=False):
    started = time.monotonic()
    if cached:
        check_inventory(ids)
    else:
        print(
            f"Loading verified images with {storage_driver()}…",
            file=sys.stderr,
            flush=True,
        )
        with stage(81):
            docker("load", "--quiet", stdin=stream, timeout=300)
    with stage(82):
        for image in ids:
            if (
                docker("image", "inspect", "--format={{.Id}}", image).stdout.strip()
                != image.encode()
            ):
                raise RuntimeError("Unexpected image ID")
    label = "Prepared images checked" if cached else "Images loaded and checked"
    print(f"{label} in {time.monotonic() - started:.1f}s.", file=sys.stderr, flush=True)


def prime(stream):
    """Import before any workspace exists. Never start a container during preparation."""
    line = stream.readline(513)
    ids = json.loads(line)
    if (
        not line.endswith(b"\n")
        or len(line) > 512
        or not isinstance(ids, list)
        or not 1 <= len(ids) <= 4
        or any(not isinstance(i, str) or not re.fullmatch(DIGEST, i) for i in ids)
    ):
        raise ValueError("Invalid OCI seed")
    with tempfile.TemporaryDirectory(dir="/run") as path:
        work = Path(path)
        try:
            start_engine(work)
            load_images(stream, ids)
            check_inventory(ids)
        finally:
            stop(work)
        # A standby can be claimed without reboot. The session engine must use
        # a fresh runtime directory and a new private network namespace.
        ENGINE.rename(ENGINE.with_name("cell-engine-retired"))


def start(work, names, stream, *, cached=False):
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
    batches = doc.get("batches", "1" * len(names))
    if (
        not isinstance(batches, str)
        or not re.fullmatch("[1-4]{1,4}", batches)
        or sum(map(int, batches)) != len(names)
    ):
        raise ValueError("Invalid service dependency order")
    start_engine(work)
    load_images(stream, ids.values(), cached)

    def launch(i):
        name = names[i]
        # Only catalog names validated by pins() and selection() cross the
        # terminal boundary. Keep image and container output private.
        print(
            f"Starting service {i + 1}/{len(names)}  {name}…",
            file=sys.stderr,
            flush=True,
        )
        started = time.monotonic()
        with stage(86):
            volumes = (
                volumes_for(name, ids[name], specs[name])
                if (work / "volume-ready").exists()
                else None
            )
        # Track partial starts too. The network record is only created once
        # every service has started and must never stand in for this inventory.
        with (work / "service-starts").open("a") as record:
            record.write(json.dumps([name, bool(volumes)]) + "\n")
        with stage(83):
            docker(
                *run_args(
                    name, ids[name], names[0] if i else None, specs[name], volumes
                ),
                timeout=CREATE_TIMEOUT,
            )
        return started

    def ready(name, started):
        wait_ready(name, specs[name].get("probe"))
        return time.monotonic() - started

    # Create containers in stable order, preserving the network leader and
    # reverse cleanup order. Overlap probes only for independent siblings.
    offset = 0
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        for count in map(int, batches):
            pending = []
            for i in range(offset, offset + count):
                started = launch(i)
                name = names[i]
                if specs[name].get("probe"):
                    print(f"Checking {name} readiness…", file=sys.stderr, flush=True)
                pending.append((name, pool.submit(ready, name, started)))
            with stage(84):
                for name, future in pending:
                    elapsed = future.result()
                    print(
                        f"Started {name} in {elapsed:.1f}s.",
                        file=sys.stderr,
                        flush=True,
                    )
            offset += count
    with stage(85):
        verify_network(work, names, specs)
        if (work / "volume-ready").exists() and any(
            s.get("volumes") for s in specs.values()
        ):
            (work / "service-volumes").touch(mode=0o600, exist_ok=False)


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
                print(
                    f"Checking {name} on private port {port}…",
                    file=sys.stderr,
                    flush=True,
                )
                while True:
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=3):
                            break
                    except ConnectionRefusedError:
                        state = docker(
                            "inspect",
                            "--format={{.State.Running}}",
                            "cell-" + name,
                            check=False,
                        )
                        if state.returncode or state.stdout.strip() != b"true":
                            print(
                                f"{name} exited before readiness.",
                                file=sys.stderr,
                                flush=True,
                            )
                            raise RuntimeError("Service exited before readiness")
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
            record = work / "service-starts"
            starts = (
                [json.loads(row) for row in record.read_text().splitlines()]
                if record.exists()
                else [
                    (name, (work / "volume-ready").exists()) for name in selected(work)
                ]
            )
            for name, persistent in reversed(starts):
                if persistent:
                    # --rm removes the container after its image's stop signal.
                    result = docker(
                        "stop", "--time=5", "cell-" + name, timeout=7, check=False
                    )
                    if result.returncode:
                        remaining = docker(
                            "ps",
                            "-aq",
                            "--filter",
                            "name=^/cell-" + name + "$",
                            timeout=3,
                        )
                        if remaining.stdout.strip():
                            raise RuntimeError("Service did not stop cleanly")
                else:
                    docker(
                        "rm",
                        "--force",
                        "--volumes",
                        "cell-" + name,
                        check=False,
                        timeout=3,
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

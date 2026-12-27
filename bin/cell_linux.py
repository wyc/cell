"""Linux VM and gateway sandboxes with a private, inherited relay listener."""

import atexit
import contextlib
import fcntl
import json
import select
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import sys


def check_kvm():
    # Linux KVM_GET_API_VERSION and KVM_CREATE_VM. Opening the device alone
    # doesn't tell us whether nested virtualization is actually usable.
    try:
        device = os.open("/dev/kvm", os.O_RDWR | os.O_CLOEXEC)
        try:
            if fcntl.ioctl(device, 0xAE00) != 12:
                raise ValueError("Unsupported KVM API version")
            os.close(fcntl.ioctl(device, 0xAE01))
        finally:
            os.close(device)
    except OSError as exc:
        raise ValueError(
            "Cannot create a KVM guest. Check /dev/kvm access for the service "
            "user and nested virtualization if running inside a VM."
        ) from exc


def preflight():
    arch = platform.machine()
    if arch not in ("x86_64", "aarch64"):
        raise ValueError("Linux guests require an x86_64 or aarch64 host")
    qemu = "qemu-system-" + arch
    for tool in (qemu, "qemu-img", "limactl", "ssh", "ssh-keygen"):
        if not shutil.which(tool):
            raise ValueError("Missing Linux VM dependency " + tool)
    result = subprocess.run(
        [qemu, "-M", "none", "-accel", "help"], capture_output=True, timeout=10
    )
    if result.returncode or b"kvm" not in (result.stdout or result.stderr).split():
        raise ValueError(qemu + " lacks KVM acceleration")
    check_kvm()
    # A minimal Ubuntu install can advertise KVM but lack the network ROM.
    # Initialize the devices paused, without a disk or a running guest CPU.
    machine = "virt" if arch == "aarch64" else "q35"
    result = subprocess.run(
        [
            qemu,
            "-machine",
            machine + ",accel=kvm",
            "-cpu",
            "host",
            "-m",
            "512",
            "-S",
            "-nodefaults",
            "-display",
            "none",
            "-monitor",
            "stdio",
            "-netdev",
            "user,id=lab,restrict=on",
            "-device",
            "virtio-net-pci,netdev=lab",
        ],
        input=b"quit\n",
        capture_output=True,
        timeout=20,
    )
    if result.returncode:
        if b"failed to find romfile" in result.stderr and b"virtio" in result.stderr:
            raise ValueError(
                "Missing QEMU virtio network firmware. Install ipxe-qemu on Ubuntu."
            )
        raise ValueError("QEMU could not initialize KVM CPU or virtio network devices")
    return arch


def check_config(config):
    if config.get("arch") != platform.machine():
        raise ValueError("Expected native Linux VM architecture")
    import cell_network

    cell_network.require_policy(cell_network.sharing_issues(config))


def require_network():
    if [name for _, name in socket.if_nameindex()] != ["lo"]:
        raise ValueError("A private loopback network is required")


def check_running(directory, proc=Path("/proc")):
    """Check the launched processes before any workload reaches this guest."""
    for name in ("ha", "qemu"):
        pid_file = directory / (name + ".pid")
        pid = pid_file.read_text(encoding="ascii").strip()
        if not pid.isdecimal() or os.readlink(proc / pid / "ns/net") != _namespace:
            raise ValueError("VM process outside the private network namespace")
        if name == "qemu":
            args = (proc / pid / "cmdline").read_bytes().split(b"\0")
            pairs = list(zip(args, args[1:]))
            if (b"-pidfile", bytes(pid_file)) not in pairs or not any(
                flag == b"-machine" and b"accel=kvm" in value.split(b",")
                for flag, value in pairs
            ):
                raise ValueError("Cannot confirm KVM acceleration for this VM")


def private_network(parent):
    current = os.readlink("/proc/self/ns/net")
    if current == parent:
        raise ValueError("Failed to enter a private network namespace")
    require_network()
    return current


# Children of Ubuntu's Bubblewrap profile cannot create another sandbox.
# Keep the trusted CLI outside both. Only this private channel can ask the VM
# helper to run limactl or hand back a TCP socket from its isolated network.
_control = None
_namespace = None
_session_route = None


def require_vm():
    if _control is None or not _namespace:
        raise ValueError("Missing isolated VM launcher")


def serve_vm(control):
    active = {}
    try:
        while True:
            # A tool turn may be interrupted by another limactl command.
            ready = select.select([control, *active], [], [], 0.05 if active else None)[
                0
            ]
            for reply, proc in list(active.items()):
                status = proc.poll()
                if status is None and reply not in ready:
                    continue
                if status is None:
                    proc.kill()
                    proc.wait()
                else:
                    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                        reply.sendall(str(status).encode())
                reply.close()
                del active[reply]
            if control not in ready:
                continue
            data, fds, flags, _ = socket.recv_fds(control, 262144, 4)
            if not data:
                return
            with contextlib.ExitStack() as cleanup:
                for fd in fds:
                    cleanup.callback(os.close, fd)
                if flags & (socket.MSG_CTRUNC | socket.MSG_TRUNC) or not fds:
                    raise ValueError("Invalid VM request")
                reply = cleanup.enter_context(
                    socket.fromfd(fds[0], socket.AF_UNIX, socket.SOCK_STREAM)
                )
                if data == b"socket" and len(fds) == 1:
                    with socket.socket() as tcp:
                        socket.send_fds(reply, [b"S"], [tcp.fileno()])
                elif len(fds) == 4:
                    args = json.loads(data)
                    proc = subprocess.Popen(
                        ["limactl", *args], stdin=fds[1], stdout=fds[2], stderr=fds[3]
                    )
                    active[reply.dup()] = proc
                else:
                    raise ValueError("Unexpected VM request")
    finally:
        for reply, proc in active.items():
            reply.close()
            proc.kill()
            proc.wait()


def vm_socket():
    if _control is None:
        raise ValueError("No VM network")
    client, reply = socket.socketpair()
    with client, reply:
        client.settimeout(10)
        socket.send_fds(_control, [b"socket"], [reply.fileno()])
        reply.close()
        data, fds, _, _ = socket.recv_fds(client, 1, 1)
        if data != b"S" or len(fds) != 1:
            raise ValueError("Missing isolated VM socket")
        os.set_inheritable(fds[0], False)
        return socket.socket(fileno=fds[0])


@contextlib.contextmanager
def vm_listener(port):
    with vm_socket() as listener:
        # The relay witness and successive gateways use the same port.
        # Allow TIME_WAIT after an active close, never concurrent listeners.
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind(("127.0.0.1", port))
        listener.listen()
        yield listener


def lima(*args, streaming=False, **kw):
    launch = subprocess.Popen if streaming else subprocess.run
    if not streaming:
        kw["check"] = True
    if _control is None:
        return launch(["limactl", *args], **kw)
    # Keep subprocess.run's input, output, PTY and timeout semantics. The
    # short-lived client passes its standard descriptors directly to Lima.
    fd = _control.fileno()
    return launch(
        [sys.executable, "-IB", __file__, "client", str(fd), *args],
        pass_fds=(fd,),
        **kw,
    )


def client(control, args):
    local, remote = socket.socketpair()
    with local, remote:
        socket.send_fds(
            control, [json.dumps(args).encode()], [remote.fileno(), 0, 1, 2]
        )
        remote.close()
        with local.makefile("rb") as stream:
            status = stream.read(16)
        return int(status) if status else 1


VM_RESOLVER = b"nameserver 127.0.0.1\n"


def vm_sandbox(resolver_fd):
    # A plain root bind makes device nodes unusable. Give Lima a fresh
    # /dev and expose only KVM. The model-free network smoke test can also
    # run on hosts without KVM. VM startup still requires check_kvm().
    # Ubuntu links /etc/resolv.conf into /run, hidden by our private tmpfs.
    # Overlay only that file, never a host resolver socket or host /run.
    resolver = Path("/etc/resolv.conf")
    target = resolver.resolve()
    if target.is_relative_to("/run"):
        resolver = target
    return [
        "/usr/bin/bwrap",
        "--unshare-net",
        "--die-with-parent",
        "--bind",
        "/",
        "/",
        "--dev",
        "/dev",
        "--dev-bind-try",
        "/dev/kvm",
        "/dev/kvm",
        "--tmpfs",
        "/run",
        "--ro-bind-data",
        str(resolver_fd),
        str(resolver),
    ]


@contextlib.contextmanager
def vm_resolver():
    """Keep the isolated resolver alive until Bubblewrap inherits its descriptor."""
    reader, writer = os.pipe()
    with os.fdopen(reader, "rb") as resolver:
        with os.fdopen(writer, "wb") as stream:
            stream.write(VM_RESOLVER)
        yield resolver.fileno()


def isolate(policy=None, worker=None):
    global _control, _namespace, _session_route
    if _control is not None:
        raise ValueError("Already running a VM helper")
    parent = os.readlink("/proc/self/ns/net")
    channel, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    with child, vm_resolver() as resolver_fd:
        proc = subprocess.Popen(
            [
                *vm_sandbox(resolver_fd),
                sys.executable,
                "-IB",
                __file__,
                "vm",
                str(child.fileno()),
                parent,
            ],
            pass_fds=(child.fileno(), resolver_fd),
            stdin=subprocess.DEVNULL,
        )
    atexit.register(close_helper, channel, proc)
    channel.settimeout(15)
    current = channel.recv(128).decode()
    if not current or current == parent:
        raise ValueError("VM helper has no private network namespace")
    channel.setblocking(True)
    _control, _namespace = channel, current
    # Bind the endpoint before entering a VM session, but own the broker
    # process only during the gateway lifetime (including failed startup).
    if policy:
        _session_route = (json.dumps(policy, allow_nan=False, sort_keys=True), worker)


@contextlib.contextmanager
def session_broker(policy, *, renewal=None):
    global _session_route
    import cell_providers

    require_vm()
    if (
        not _session_route
        or json.dumps(policy, allow_nan=False, sort_keys=True) != _session_route[0]
    ):
        raise ValueError("Missing or changed Linux provider policy")
    serialized, worker = _session_route
    _session_route = None
    options = {"renewal": renewal} if renewal is not None else {}
    with cell_providers.broker_channel(json.loads(serialized), worker, **options) as fd:
        yield fd


def close_helper(channel, proc):
    channel.close()
    try:
        proc.wait(3)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


if __name__ == "__main__":
    with socket.socket(fileno=int(sys.argv[2])) as control:
        control.set_inheritable(False)
        if sys.argv[1] == "client":
            sys.exit(client(control, sys.argv[3:]))
        if sys.argv[1] != "vm":
            sys.exit(2)
        namespace = private_network(sys.argv[3])
        if Path("/etc/resolv.conf").read_bytes() != VM_RESOLVER:
            sys.exit("Missing isolated Lima resolver configuration")
        control.send(namespace.encode())
        serve_vm(control)


def runtime(home, bin_dir=None):
    args = [
        "/usr/bin/bwrap",
        "--die-with-parent",
        "--unshare-pid",
        "--unshare-ipc",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--chdir",
        "/",
    ]
    for path in (
        Path("/usr"),
        Path("/lib"),
        Path("/lib64"),
        Path("/etc/ld.so.cache"),
        bin_dir or home / "bin",
    ):
        if path.exists():
            args += ["--ro-bind", str(path), str(path)]
    if sys.prefix != sys.base_prefix and not Path(sys.prefix).is_relative_to("/usr"):
        args += ["--ro-bind", sys.prefix, sys.prefix]
    return args


def gateway(home, conf, bin_dir=None, share=None):
    if conf.get("policy") is not None and ("local_socket" in conf) == (
        "broker_fd" in conf
    ):
        raise ValueError("Linux requires one isolated inference channel")
    path = str((share or home / "share/cells") / "egress-policy.py")
    args = runtime(home, bin_dir) + [
        "--unshare-net",
        "--as-pid-1",
        "--ro-bind",
        path,
        path,
    ]
    for name in ("registry", "signer", "local_socket", "credentials"):
        if name in conf:
            path = Path(conf[name])
            if name == "local_socket":
                path = path.parent
            args += ["--ro-bind", str(path), str(path)]
    if conf["retention"] in ("full", "receipts"):
        # For receipts the launcher passes only this run's directory.
        args += ["--bind", conf["root"], conf["root"]]
    if "control" in conf:
        logs = str(home / "logs")
        args += ["--bind", logs, logs]
    return args


def reader(home, dest):
    args = runtime(home) + ["--unshare-net"]
    if dest:
        if dest in (Path("/"), Path.home()):
            raise ValueError("Choose a dedicated extraction directory")
        args += ["--bind", str(dest), str(dest)]
    return args

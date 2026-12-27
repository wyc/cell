"""Effective Lima policy and a boot-to-shutdown loopback witness."""

import contextlib
import errno
import json
import platform as host_platform
import secrets
import select
import socket
import subprocess
import sys
import threading

LOCAL = "127.0.0.1"


# Both new clones and explicitly repaired legacy VMs use this exact policy.
# Lima 2 otherwise restricts the wildcard ignore rule to wildcard listeners.
LOCKDOWN = (
    '.portForwards = [{"guestIP":"0.0.0.0","guestIPMustBeZero":false,"proto":"any","ignore":true}]'
    " | .ssh.forwardAgent = false | .ssh.forwardX11 = false"
    " | .ssh.forwardX11Trusted = false | .ssh.loadDotSSHPubKeys = false"
    " | .propagateProxyEnv = false"
)


# Cell's Ubuntu VZ guest listens on TCP 22. Use Lima's existing management
# forward directly rather than waiting for its absent vsock SSH listener.
VZ_CLONE = LOCKDOWN + " | .ssh.overVsock = false"


def sharing_issues(config, volume=None):
    issues = []
    disks = config.get("additionalDisks") or []
    expected = volume.config() if volume else []
    if (
        disks != expected
        or (expected and disks[0]["format"] is not expected[0]["format"])
        or config.get("copyToHost")
    ):
        issues.append("shared_disk_or_copy")
    ssh = config.get("ssh", {})
    if not isinstance(ssh, dict) or any(
        ssh.get(k, False) is not False
        for k in (
            "forwardAgent",
            "forwardX11",
            "forwardX11Trusted",
            "loadDotSSHPubKeys",
        )
    ):
        issues.append("ssh_sharing")
    rules = config.get("portForwards")
    if not (
        isinstance(rules, list)
        and len(rules) == 1
        and isinstance(rules[0], dict)
        and rules[0].get("ignore") is True
        and rules[0].get("proto") == "any"
        and rules[0].get("guestIP") == "0.0.0.0"
        and rules[0].get("guestIPMustBeZero") is False
        and rules[0].get("guestPortRange", [1, 65535]) == [1, 65535]
        and not any(
            rules[0].get(k)
            for k in (
                "guestPort",
                "guestSocket",
                "hostSocket",
                "hostPort",
                "reverse",
                "static",
            )
        )
    ):
        issues.append("forwarding")
    return issues


def issues(config, c, platform, *, shares=None):
    """Inspect effective settings, including Lima defaults, before VM startup."""
    if not isinstance(config, dict) or not config:
        return ["missing_configuration"]
    problems = sharing_issues(config, c.get("_volume"))
    if platform not in ("linux", "darwin") or config.get("vmType") != (
        "qemu" if platform == "linux" else "vz"
    ):
        problems.append("driver")
    if platform == "linux" and config.get("arch") != host_platform.machine():
        problems.append("architecture")
    if config.get("networks") or config.get("plain"):
        problems.append("network")
    if shares is not None:
        if not shares.matches(config, platform):
            problems.append("host_mounts")
    elif config.get("mounts") not in ([], None):
        problems.append("host_mounts")
    if config.get("propagateProxyEnv") is not False:
        problems.append("host_proxy")
    ssh = config.get("ssh")
    if not isinstance(ssh, dict) or ssh.get("localPort") != c.get("ssh"):
        problems.append("ssh_port")
    if (
        isinstance(ssh, dict)
        and ssh.get("loadDotSSHPubKeys") is not False
        and "ssh_sharing" not in problems
    ):
        problems.append("ssh_sharing")
    container = config.get("containerd")
    if not isinstance(container, dict) or any(
        container.get(k) is not False for k in ("system", "user")
    ):
        problems.append("container_service")
    if (
        any(
            type(c.get(k)) is not int or not 1024 < c[k] < 65536
            for k in ("port", "ssh")
        )
        or c["port"] == c["ssh"]
    ):
        problems.append("ports")
    return problems


REPAIRABLE = frozenset(("ssh_sharing", "forwarding", "host_proxy"))


def require_policy(problems, *, error=ValueError):
    if problems:
        hint = (
            " Review cell security network NAME and use --repair while stopped."
            if set(problems) <= REPAIRABLE
            else " Review cell security network NAME."
        )
        raise error(
            "VM isolation checks failed for " + ", ".join(problems) + "." + hint
        )


def report(name, status, problems, platform, route, as_json, *, profiles=None):
    # Never echo raw Lima fields, user-provided endpoints, cell paths or credentials.
    result = dict(
        cell=name,
        vm=status,
        configuration="blocked" if problems else "pass",
        issues=problems,
        repairable=bool(problems) and set(problems) <= REPAIRABLE,
        host_policy="private_network_namespace"
        if platform == "linux"
        else "sandbox_profile",
        worker_policy="private_loopback",
        controller_policy="separate_loopback",
        forwarding_policy="none_except_management_ssh",
        inference=route,
        live_tested=False,
        installed_profiles=profiles or {},
    )
    if as_json:
        print(json.dumps(result))
    else:
        print(
            f"{name}  ·  VM {status}  ·  Lima configuration {result['configuration']}"
        )
        if problems:
            print("Blocked by " + ", ".join(problems))
            if result["repairable"]:
                print(
                    f"With the cell stopped, run cell security network {name} --repair"
                )
        print("Required policy")
        print("  Worker    private loopback only, no external DNS or Internet")
        print("  Controller    separate loopback and model relay")
        print("  VM    no host shares or application forwarding, management SSH only")
        print(
            "  Host    "
            + (
                "private Linux network namespace"
                if platform == "linux"
                else "macOS process sandbox"
            )
        )
        if profiles:
            print("Available network profiles (select with --network)")
            for profile, row in profiles.items():
                features = []
                if row["dependencies"]:
                    features.append("locked packages")
                if row["private_resource"]:
                    features.append("private resource")
                if row["services"]:
                    features.append(f"{row['services']} services")
                if row["fixtures"]:
                    features.append(f"{row['fixtures']} local fixtures")
                if row.get("reads"):
                    features.append("live reads " + ", ".join(row["reads"]))
                print(f"  {profile}    " + (", ".join(features) or "private loopback"))
        print("Configured inference    " + route)
        print("Configuration only. No VM or network test was started.")
    if problems:
        raise SystemExit(1)


def connect(ports):
    results = []
    for i, port in enumerate(ports):
        with socket.socket(
            type=socket.SOCK_DGRAM if i == 3 else socket.SOCK_STREAM
        ) as s:
            s.settimeout(2)
            try:
                s.connect((LOCAL, port))
                s.sendall(b"test")
                results.append(0)
            except OSError as exc:
                results.append(exc.errno)
    return results


def check_profile(profile):
    with contextlib.ExitStack() as stack:
        listeners = []
        for i in range(4):
            s = stack.enter_context(
                socket.socket(type=socket.SOCK_DGRAM if i == 3 else socket.SOCK_STREAM)
            )
            s.bind((LOCAL, 0))
            if i != 3:
                s.listen()
            listeners.append(s)
        ports = [s.getsockname()[1] for s in listeners]
        if connect(ports) != [0] * 4:
            raise ValueError("host loopback baseline failed")
        for s in listeners:
            s.settimeout(2)
            if s.type == socket.SOCK_STREAM:
                s.accept()[0].close()
            else:
                s.recv(4)
        proc = subprocess.run(
            [
                "/usr/bin/sandbox-exec",
                "-p",
                profile(*ports[:2]),
                sys.executable,
                "-IB",
                __file__,
                *map(str, ports),
            ],
            check=True,
            capture_output=True,
            timeout=12,
        )
        results = json.loads(proc.stdout)
        pending = select.select(listeners, [], [], 0.25)[0]
        if (
            results[:2] != [0, 0]
            or len(results) != 4
            or any(n not in (errno.EPERM, errno.EACCES) for n in results[2:])
            or set(pending) != set(listeners[:2])
        ):
            raise ValueError(
                "host profile failed its allowed and denied loopback controls"
            )


# Same relay UID, destination, port and guest rules in both boots.
RELAY = """import socket,sys
token=sys.stdin.buffer.read(32)
assert len(token)==32
try:
    with socket.create_connection(("192.168.5.2",int(sys.argv[1])),timeout=4) as conn:
        conn.sendall(token)
        response=conn.makefile("rb").read(32)
        if not response:
            raise ConnectionResetError
        if response!=token[::-1]:
            raise SystemExit(1)
except (ConnectionRefusedError,ConnectionResetError,BrokenPipeError,TimeoutError):
    print("blocked")
else:
    print("allowed")
"""


def host_observation(listener, token):
    # A local connection can make the listener readable without carrying
    # the relay challenge. Never reply, log peer data or wait indefinitely.
    listener.setblocking(False)
    try:
        conn, _ = listener.accept()
        with conn:
            conn.settimeout(0.25)
            prefix = conn.recv(len(token), socket.MSG_PEEK)
    except OSError:
        return "Host connection could not be classified."
    if not prefix:
        return "First host connection closed without data."
    if prefix == token:
        return "The synthetic relay challenge reached the host."
    if token.startswith(prefix):
        return "First host connection contained a partial challenge."
    return "First host connection contained different data."


def check_linux_route(root, c, session, guest, socket_factory):
    # Hold the same address in the ordinary host namespace. In a shared
    # namespace the second bind must fail. Only the VM-side listener should
    # receive the synthetic challenge, including during shutdown.
    with socket.socket() as outside:
        outside.bind((LOCAL, c["port"]))
        outside.listen(1)
        token = secrets.token_bytes(32)
        try:
            check_route(
                root,
                c,
                session,
                guest,
                False,
                socket_factory=socket_factory,
                token=token,
            )
        finally:
            # A misrouted challenge would also fail the private exchange.
            # Check the host listener even when that exchange never completed.
            # A local connect may finish before the kernel marks the
            # listening socket readable. Bound the final observation window.
            if select.select([outside], [], [], 0.25)[0]:
                raise ValueError(
                    "Host listener observed unexpected traffic. "
                    + host_observation(outside, token)
                )


def check_route(
    root, c, session, guest, blocked, *, socket_factory=socket.socket, token=None
):
    if token is None:
        token = secrets.token_bytes(32)
    stop = threading.Event()
    observed = []
    errors = []
    with socket_factory() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((LOCAL, c["port"]))
        server.listen()
        server.settimeout(0.2)

        def witness():
            try:
                while not stop.is_set() or select.select([server], [], [], 0)[0]:
                    try:
                        conn, _ = server.accept()
                    except TimeoutError:
                        continue
                    with conn:
                        conn.settimeout(5)
                        observed.append(False)
                        if len(observed) > 1:
                            return
                        if conn.makefile("rb").read(32) == token:
                            observed[-1] = True
                            conn.sendall(token[::-1])
            except OSError:
                errors.append(True)

        worker = threading.Thread(target=witness)
        worker.start()
        try:
            with session(root, c, block_gateway=blocked):
                output = guest(
                    root.name,
                    "sudo",
                    "-n",
                    "-u",
                    "relay",
                    "/usr/bin/python3",
                    "-I",
                    "-c",
                    RELAY,
                    str(c["port"]),
                    no_start=True,
                    input=token,
                    capture_output=True,
                    timeout=20,
                ).stdout.strip()
        finally:
            stop.set()
            worker.join()
    if errors or (output, observed) != (
        (b"blocked", []) if blocked else (b"allowed", [True])
    ):
        raise ValueError("host and relay did not confirm the expected network boundary")


if __name__ == "__main__":
    print(json.dumps(connect([int(port) for port in sys.argv[1:]])))

"""Linux namespaces, broker descriptor and TLS without a model, key or VM."""

import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile

if sys.platform != "linux":
    sys.exit("Run this check on Linux with Bubblewrap.")
if os.geteuid() == 0:
    sys.exit("Run this check as an ordinary user.")

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
linux = cli["cell_linux"]
# An unknown protocol can only reject calls. No inference URL or worker exists.
policy = dict(profile="offline-check", model="fixture")
parent = os.readlink("/proc/self/ns/net")
linux.isolate(policy)
linux.require_vm()
if parent != os.readlink("/proc/self/ns/net") or linux._namespace == parent:
    raise RuntimeError("VM helper must have a separate network namespace")
with tempfile.TemporaryDirectory(dir="/tmp") as tmp, linux.session_broker(policy) as fd:
    if os.get_inheritable(fd):
        raise RuntimeError("Broker descriptor could leak to subprocesses")
    home = Path(tmp)
    root = home / "cells/pilot"
    root.mkdir(parents=True)
    config = dict(policy=policy, broker_fd=fd, retention="memory")
    # Use the same second sandbox and descriptor passing as the gateway.
    print("Checking the separate gateway sandbox and broker socket…", flush=True)
    probe = subprocess.run(
        [
            *linux.gateway(home, config, cli["BIN"], cli["SHARE"]),
            sys.executable,
            "-IB",
            "-c",
            """
import sys
sys.path.insert(0,sys.argv[1])
import cell_linux, cell_providers
if cell_linux.private_network(sys.argv[4]) == sys.argv[5]:
    raise RuntimeError("Gateway shared the VM network")
try:
    cell_providers.exchange(int(sys.argv[2]),sys.argv[3].encode())
except cell_providers.ProviderError:
    pass
else:
    raise RuntimeError("Unexpected inference protocol accepted")
""",
            str(cli["BIN"]),
            str(fd),
            cli["encode"](dict(policy=policy, request=dict(model="fixture"))).decode(),
            parent,
            linux._namespace,
        ],
        pass_fds=(fd,),
        timeout=15,
    )
    if probe.returncode:
        sys.exit(f"Gateway sandbox check failed (exit {probe.returncode}).")
    print("Checking the private TLS gateway…", flush=True)
    # Close the server side first, like the relay witness in cell test-vm.
    # The gateway must immediately reclaim this port while TCP is in TIME_WAIT.
    with linux.vm_listener(0) as witness, linux.vm_socket() as client:
        port = witness.getsockname()[1]
        client.settimeout(3)
        client.connect(witness.getsockname())
        witness.accept()[0].close()
        if client.recv(1):
            raise RuntimeError("Expected the relay witness to close")
    with cli["gateway"](
        root,
        dict(port=port, generation="synthetic"),
        None,
        workspace=None,
        run_id="a" * 32,
        private=True,
        history=None,
    ) as (token, cert):
        with socket.socket() as outside:
            outside.settimeout(2)
            if outside.connect_ex(("127.0.0.1", port)) == 0:
                raise RuntimeError("Gateway port reachable from the host")
        if not cli["cell_checks"].catalog(port, token, cert):
            raise RuntimeError("Private TLS catalog failed")
    if list(root.iterdir()):
        raise RuntimeError("Unexpected workspace writes")
try:
    os.fstat(fd)
except OSError:
    pass
else:
    raise RuntimeError("Broker descriptor survived session exit")
print("PASS Linux namespace, broker isolation, TLS catalog and private teardown")

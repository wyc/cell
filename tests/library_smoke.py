"""macOS integration test. Boot a disposable VZ clone with two synthetic directories."""

import json
import os
from pathlib import Path
import runpy
import socket
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
lib = cli["cell_mounts"]
net = cli["cell_network"]


def main():
    lib.check_platform(sys.platform)
    if os.geteuid() == 0:
        raise SystemExit("Run as an ordinary user.")
    with tempfile.TemporaryDirectory(dir="/private/tmp", prefix="cell-ro.") as tmp:
        home = Path(tmp)
        mounts = tuple(lib.Mount(name, home / name) for name in ("books", "papers"))
        for m in mounts:
            m.source.mkdir()
            m.source.chmod(0o755)
            sample = m.source / "sample.txt"
            sample.write_text(m.name)
            sample.chmod(0o644)
        share = lib.Shares(
            mounts,
            home,
            os.getuid(),
            tuple(lib.directory_id(m.source, home, os.getuid()) for m in mounts),
        )
        env = dict(os.environ, LIMA_HOME=str(home / "lima"))

        def lima(*args, **kwargs):
            return subprocess.run(
                ["limactl", *args, "--tty=false", "--log-level=warn"],
                env=env,
                check=True,
                timeout=180,
                **kwargs,
            )

        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        settings = {"ssh": port, "port": port - 1}
        try:
            lima(
                "create",
                "--name=base",
                "--vm-type=vz",
                "--cpus=2",
                "--memory=2",
                "--disk=10",
                "--containerd=none",
                "--mount-none",
                "--set",
                net.LOCKDOWN,
                "template:ubuntu-24.04",
            )
            lima(
                "clone",
                "base",
                "check",
                "--set",
                net.VZ_CLONE,
                "--set",
                share.settings(),
                "--ssh-port",
                str(port),
            )
            entry = json.loads(
                lima(
                    "list", "check", "--all-fields", "--json", stdout=subprocess.PIPE
                ).stdout
            )
            net.require_policy(
                net.issues(
                    entry.get("config") or entry.get("Config"),
                    settings,
                    "darwin",
                    shares=share,
                )
            )
            print("PASS disposable clone policy", flush=True)
            subprocess.run(
                [
                    "/usr/bin/sandbox-exec",
                    "-p",
                    cli["vm_profile"](port, port),
                    "limactl",
                    "start",
                    "check",
                    "--tty=false",
                    "--timeout=2m",
                    "--log-level=warn",
                ],
                env=env,
                check=True,
                timeout=160,
            )
            script = (ROOT / "templates/cell-check").read_text()
            checks = script[
                script.index("stage mounts") : script.index("test ! -S /run/containerd")
            ]
            probe = (
                """set -euo pipefail
stage() { echo "$1"; }
useradd -M agent
for dir in books papers; do
  test "$(cat "/mnt/cell-$dir/sample.txt")" = "$dir"
  if touch "/mnt/cell-$dir/should-not-exist" 2>/dev/null; then exit 1; fi
done
"""
                + checks
                + """
for dir in books papers; do
  runuser -u agent -- cat "/mnt/cell-$dir/sample.txt" | grep -qx "$dir"
  test ! -e "/mnt/cell-$dir/should-not-exist"
done
"""
            )
            subprocess.run(
                [
                    "limactl",
                    "shell",
                    "--tty=false",
                    "--workdir=/tmp",
                    "check",
                    "--",
                    "sudo",
                    "-n",
                    "bash",
                    "-s",
                    "--",
                    "5000",
                    *(m.guest for m in mounts),
                ],
                env=env,
                check=True,
                input=probe.encode(),
                timeout=30,
            )
            for m in mounts:
                sample = m.source / "sample.txt"
                if list(m.source.iterdir()) != [sample] or sample.read_text() != m.name:
                    raise RuntimeError("Unexpected host changes")
            print("PASS VZ read-only fixture and guest mount controls")
        finally:
            for name in ("check", "base"):
                if (home / "lima" / name / "lima.yaml").exists():
                    lima("delete", "--force", name)


if __name__ == "__main__":
    main()

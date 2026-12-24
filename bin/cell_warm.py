"""Single-use standby for clean macOS boots. No session state or VM memory image."""

import fcntl
import os
from pathlib import Path
import runpy
import signal
import sys

# Runs as guest root, before the first session. The timer is owned by the
# guest so a closed terminal or dead host helper cannot strand an idle VM.
IDLE_SECONDS = 600
# Allow the claim and the host watchdog registration to finish before expiry.
CLAIM_MARGIN = 5
IDLE = rb"""set -euo pipefail
umask 077
test ! -e /run/workspace
test ! -e /run/systemd/transient/workspace-expiry.timer
ps -eo uid= | awk -v a="$(id -u agent)" -v b="$(id -u relay)" '$1==a || $1==b {bad=1} END {exit bad}'
"""
ARM = IDLE + rb"""
test ! -e /run/cell-ready
if test "$1" = purple; then
    if ! mountpoint -q /opt/worker; then
        mount --bind /opt/worker /opt/worker
        mount -o remount,bind,ro /opt/worker
    fi
    findmnt -n -o VFS-OPTIONS --mountpoint /opt/worker | grep -Eq '(^|,)ro(,|$)'
fi
head -c 32 /dev/urandom | od -An -tx1 -v | tr -d ' \n' > /run/cell-ready
systemd-run --quiet --unit=cell-idle --on-active=600s --timer-property=AccuracySec=1s \
    /bin/sh -c 'mv /run/cell-ready /run/cell-expired && /usr/bin/systemctl poweroff'
systemctl is-active --quiet cell-idle.timer
cat /run/cell-ready
"""
READY = IDLE + rb"""
if test "$1" = purple; then
    findmnt -n -o VFS-OPTIONS --mountpoint /opt/worker | grep -Eq '(^|,)ro(,|$)'
fi
systemctl is-active --quiet cell-idle.timer
"""
PROBE = READY + b"cat /run/cell-ready\n"
CLAIM = READY + rb"""
mv /run/cell-ready /run/cell-claimed
systemctl stop cell-idle.timer
cat /run/cell-claimed
rm /run/cell-claimed
"""


def worker(name, lock_fd):
    # The launcher passes just its locked file description to a fresh
    # interpreter. Do not accept a public CLI option to bypass locking.
    os.set_inheritable(lock_fd, False)
    cli = runpy.run_path(str(Path(__file__).with_name("cell")))
    import cell_watchdog

    root = cli["validate"](name)
    path = cli["HOME"] / "logs/locks" / (name + ".lock")
    if not os.path.samestat(os.fstat(lock_fd), path.lstat()):
        raise ValueError("Invalid preboot lock")
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    for sig in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(sig, lambda *_: sys.exit(1))
    try:
        with (
            cli["cell_stop"].listening(root),
            cell_watchdog.guard(root, lock_fd, private=True) as guard,
        ):
            cli["preboot"](root)
            if (root / "state/private-warm.json").exists():
                guard.warm()
    except Exception:
        cli["save"](root / "state/warm-failed", b"failed")
        raise
    finally:
        (root / "state/warming").unlink(missing_ok=True)


if __name__ == "__main__":
    worker(sys.argv[1], int(sys.argv[2]))

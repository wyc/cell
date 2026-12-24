#!/bin/bash
# Exercise the checkout's runner inside a build VM, without publishing
# the VM, modifying the installed launcher or writing a readiness marker.
set -euo pipefail
[[ ${1:-} =~ ^build-[0-9a-f]{10}$ ]] || { echo "Expected build VM name" >&2; exit 2; }
cd "$(dirname "$0")/../templates"
build=$1
build_lima() {
  sudo -u cell env HOME=/opt/cell/home LIMA_HOME=/opt/cell/lima \
    /opt/homebrew/bin/limactl "$@"
}
case "$(build_lima list "$build" --format '{{.Status}}')" in
  Stopped)
    build_lima start "$build" --tty=false --timeout=3m
    trap 'build_lima stop "$build" --tty=false' EXIT ;;
  Running) ;;
  *) echo "Build unavailable" >&2; exit 1 ;;
esac
check=$(cat <<'GUEST'
set -euo pipefail
trap 'echo "Check failed at $BASH_COMMAND" >&2' ERR
test ! -e /run/workspace || { echo "Workspace busy"; exit 1; }
for unit in nftables dnsmasq; do
  echo "Checking $unit"
  systemctl is-active "$unit" || journalctl -b --no-pager -u "$unit" -n 8
done
rules=$(nft -n list chain inet cell out)
printf '%s\n' "$rules"
grep -q 'policy drop' <<<"$rules"
namei -l /opt/runtime/bin/opencode || find /opt/runtime -name 'opencode*' -ls | head -15
test -x /opt/runtime/bin/opencode
python3 -I -c 'from os import setns, unshare, CLONE_NEWNET'
stage=$(mktemp -d /run/check-build.XXXXXXXX)
trap 'rm -rf "$stage"' EXIT
tar -C "$stage" -xf -
chmod 755 "$stage/cell-session"
# Only this mount namespace sees the revised preflight script.
mount --bind "$stage/cell-session" /usr/local/libexec/check
# /run may be noexec. Match the installed check on this one file only.
mount -o remount,bind,ro,exec,nosuid,nodev /usr/local/libexec/check
echo "Testing the local runner in the isolated workspace"
python3 -I -u - "$stage/runner.py" <<'PY'
import runpy, sys
sys.argv = [sys.argv[1], "verify"]
sys.exit(runpy.run_path(sys.argv[0])["main"]())
PY
echo "Offline workspace and OpenCode checks passed"
GUEST
)
COPYFILE_DISABLE=1 tar -cf - runner.py work_paths.py tool_worker.py tool_mcp.py cell-session |
  build_lima shell --tty=false "$build" -- \
    sudo -n timeout -k 5 135 unshare --mount --propagation private bash -ec "$check"

#!/bin/bash
# Offline regression suite. Loopback listeners only, no VM or provider access.
set -euo pipefail
cd "$(dirname "$0")/.."
py=${CELL_TEST_PYTHON:-/opt/cell/venv/bin/python}
for f in setup-host.sh templates/provision.sh templates/cell-check templates/cell-verify scripts/check-pilots.sh scripts/test-linux-vm scripts/linux-lab scripts/linux-development scripts/linux-deps.sh scripts/install-linux scripts/install-linux-node scripts/check-linux; do
  bash -n "$f"
done
"$py" -B -m unittest discover -s tests
npm --prefix model run check
npm --prefix model test
for name in lifecycle boundary gateway memory quota control opencode_history worker reader export network diagnostics pilot_flow; do
  printf '\nChecking %s\n' "$name"
  "$py" -IB "tests/${name}_smoke.py"
done
echo "PASS offline release checks. Live VM and provider evidence are separate."

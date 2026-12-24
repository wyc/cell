#!/bin/bash
# Exercise the installed launcher. Never reuse, overwrite or remove a previous pilot.
set -euo pipefail
cd "$(dirname "$0")/.."
keep=0
if [[ $# == 1 && $1 == --keep-pilots ]]; then
  keep=1
elif (( $# )); then
  echo 'Usage: bash scripts/check-pilots.sh [--keep-pilots]' >&2
  exit 2
fi
cell new --help | grep -F -- '--print-generation' >/dev/null || { echo 'Install the updated Cell launcher before running pilots.' >&2; exit 1; }
cell test privacy -h >/dev/null
cell security network -h >/dev/null
cell run --help | grep -F -- '--exec' >/dev/null || { echo 'Update Cell before running the worker pilot.' >&2; exit 1; }
suffix=$(openssl rand -hex 4)
left="pilot-a-$suffix"
right="pilot-b-$suffix"
printf 'Creating one-day pilots %s and %s. No provider setup needed.\n' "$left" "$right"
left_id=
right_id=
create_pilot() {
  local result
  result=$(cell new "$1" --days 1 --print-generation) || return 1
  result=${result##*$'\n'}
  if [[ ! "$result" =~ ^[0-9a-f]{32}$ ]]; then
    echo "Creation unconfirmed. Inspect $1 before manual cleanup." >&2
    return 1
  fi
  printf '%s' "$result"
}
erase_pilot() {
  [[ -n "$2" ]] || return 0
  if (( keep )); then
    echo "Pilot retained for review. Remove with cell delete $1." >&2
    return 0
  fi
  if ! cell delete "$1" --confirm "$2" </dev/null; then
    echo "Erasure unconfirmed. Review with cell delete $1 --dry-run" >&2
    return 1
  fi
}
finish_pilots() {
  local status=$?
  trap - EXIT
  erase_pilot "$right" "$right_id" || status=1
  erase_pilot "$left" "$left_id" || status=1
  if (( status == 0 )); then
    echo 'PASS both privacy cases, host network controls, concurrent isolation and worker continuity.'
  fi
  exit "$status"
}
trap finish_pilots EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
left_id=$(create_pilot "$left")
right_id=$(create_pilot "$right")
cell inspect "$left"
failed=0
check() {
  printf '\nRunning cell %s\n' "$*"
  if ! cell "$@"; then
    printf 'FAIL cell %s\n' "$*" >&2
    failed=1
  fi
}
check security network "$left"
check security network "$right"
check test egress "$left"
if [[ $(uname -s) == Darwin ]]; then
  check system warm "$left" --incognito
  check system warm "$left"
  check inspect "$left"
  check stop "$left"
  check security cleanup "$left"
  check system warm "$left"
  check stop "$left" --force
fi
check test privacy "$left"
check test privacy "$left" --interrupt
check test network "$left"
check test isolation "$left" "$right"
if ! python3 -IB tests/worker_pilot.py "$right"; then
  failed=1
fi
if (( failed )); then
  echo 'One or more pilot checks failed.' >&2
  exit 1
fi

# Cell session hardening implementation plan

## 4.9.0 pilot status

All three phases are integrated in the checkout. The checklists below describe the original acceptance criteria. Live release gates remain open.

| Check | Result |
| --- | --- |
| Offline Python suite | 448 tests passed |
| Model worker | Type check and 34 tests passed |
| Lifecycle simulation | 100 cycles with real launcher and watchdog processes, simulated Lima and synthetic storage. 50 clean exits and 50 abrupt exits. The longest observed wait after owner exit was 0.05 seconds. This excludes VM shutdown time on a real host. |
| Host policy | The sandbox prevented the nested macOS sandbox test. Run `bash scripts/check-release.sh` on the host. |
| VM and provider checks | Pending on macOS and Linux, including host sleep and wake, recovery latency under load and live provider compatibility. Use synthetic pilots first. |

The [operator guide](../../../README.md#session-recovery) covers upgrades, recovery and status. The strict broker disables Tinfoil. Emergency cancellation uses the launcher's existing owner-only FIFO and a private watcher channel. No permanent daemon is installed.

## Original plan

Use the executing-plans skill for inline execution. Review each phase independently. All commands and deadlines below are proposed unless identified as existing.

**Goal**  
Make a dead launcher's resources recoverable without losing another session's work, and make the permitted inference path measurable.

**Architecture**  
Keep the CLI and existing per-cell locks. Add one unprivileged, short-lived watchdog for each live launch. Keep network policy independent of cleanup so it can ship separately. No permanent `celld`, privileged packet capture, TLS interception or new telemetry service.

**Stack**  
Python 3.12+, unittest, Lima, macOS VZ, Linux QEMU/KVM, guest systemd, the existing Python gateway and Node verification worker.

## Global constraints

- Keep ordinary cells, their last valid checkpoints and historical exports intact. No automatic deletion of a named disk, base, backup, credential or unknown VM.
- Keep Incognito single-use. No new persistent per-session journal, prompts, request bodies, destination histories or receipt defaults. Retain the existing explicit report, archive and receipt choices.
- One cleanup authority per cell generation and boot. A matching prefix, PID, elapsed time or stale file alone never authorizes deletion.
- No inferred approval to force-stop a normal session. No report publication on interruption, failed verification or unconfirmed teardown.
- Preserve the 10-minute warm window. A long inference, terminal inactivity, system sleep or a provider outage does not prove abandonment.
- Keep the worker offline. Preserve hardware verification, gateway identity checks, approved rotation policy and local-only enforcement.
- Test with synthetic pilots. No experiments on Acme, Purple or a live user's workspace. No implicit install, commit or deployment.

## Current behavior to preserve

Cell 4.6.1 uses `cell-NAME` for named guests and `cellp-<20 hex>` for disposable clones. `bin/cell_stop.py` already provides a cooperative stop channel. The gateway watches parent EOF and the local model wrapper watches stdin. `bin/cell_warm.py` arms a ten-minute guest timer. `templates/runner.py` arms a 24-hour timer after workspace creation. The latter leaves a long recovery window and does not cover all early boot failures.

`cell cleanup NAME` checks remaining artifacts. It cannot scan a removed clone. Keep `cell test-privacy` as the separate pre-deletion synthetic scan. A successful scan is limited evidence about the tested markers.

## Phase 1 · Make cleanup bounded and truthful

### 1. Establish an observable completion contract

**Files**  
Create `bin/cell_lifecycle.py` and `tests/test_lifecycle.py`. Integrate with `bin/cell` (`session`, `take_warm`, `gateway`, `cleanup_status`, `stop_vm`, `remove_clone`), `bin/cell_local.py`, `bin/cell_checks.py` and `bin/cell_inspect.py`.

- [ ] Add the following cases to the new unittest module. Run the focused command below and expect the missing module to fail first.

```python
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
from cell_lifecycle import verdict

class Lifecycle(unittest.TestCase):
    def test_cleanup_requires_positive_evidence(self):
        self.assertEqual(verdict({}), "unknown")
        self.assertEqual(verdict({"vm": True, "socket": None}), "unknown")
        self.assertEqual(verdict({"vm": False, "socket": None}), "incomplete")
        self.assertEqual(verdict({"vm": True, "socket": True}), "clean")
```

- [ ] Implement the shared reducer. Callers construct a complete checklist before probing. Initialize every applicable check to `None`. Omit only resources known never to have been allocated.

```python
def verdict(checks: dict[str, bool | None]) -> str:
    if any(value is False for value in checks.values()):
        return "incomplete"
    if checks and all(value is True for value in checks.values()):
        return "clean"
    return "unknown"
```

- [ ] Populate checks from fresh observations under the cell lock. Require named VM stopped, disposable instance absent from inventory and storage, session child processes reaped, quota socket and stop FIFO gone, local server stopped if started, and owned temporary directories released. Report guest unmount separately if an abrupt poweroff made it unobservable. A dead VM can be confirmed without claiming a successful unmount.
- [ ] Move the final summary outside `cell_stop.listening` and inside the operation lock. Keep the existing reader publication gate closed until successful teardown. Preserve the original error when reporting a secondary cleanup failure.
- [ ] Reuse one monotonic deadline per teardown, passing the remaining time to every status, guest cleanup, stop, wait, delete and confirmation call. Start with 15 seconds for graceful VM stop and 30 seconds total for VM teardown after finalization. Bound checkpointing separately. On timeout return a failing status with the exact unchecked resources. Never convert a failed inventory command into “absent”.
- [ ] Extend `tests/test_stop.py` with a stalled stop, stale socket, failed inventory and a late exit. Prove repeated stop is safe and a blocked backup stays untouched.

```sh
py=/opt/cell/venv/bin/python
"$py" -B -m unittest discover -s tests -p 'test_lifecycle.py'
"$py" -B -m unittest discover -s tests -p 'test_stop.py'
"$py" -B -m unittest discover -s tests -p 'test_directory_session.py'
```

**Gate**  
All three suites pass. No false clean result, unbounded stop or partial report publication. A normal run with a failed save retains the previous valid checkpoint.

### 2. Reconcile abandoned resources

**Files**  
Extend `bin/cell_lifecycle.py`, `bin/cell` (`dispatch`, `parse`, `lifecycle`, `discard_private`), `bin/cell_labels.py`, `bin/cell_opencode.py`, `tests/test_lifecycle.py`, `tests/test_warm.py` and `tests/test_linux_vm.py`.

- [ ] Add table tests for a busy cell, expired standby, valid standby, missing config, malformed marker, replaced generation, symlink, normal disk and unknown inventory. Expected decisions are skip, reclaim, preserve, unknown, unknown, unknown, unknown, preserve and unknown.
- [ ] Use a single decision function after acquiring the existing nonblocking lock. Re-read the generation, expected clone name, inventory, directory identity and applicable standby proof immediately before mutation. Require trusted ownership evidence from Cell's service-controlled registry and storage. Reject ambiguous associations. For a live orphan require a verified owner loss or an explicit targeted stop.

```python
def reclaim_action(*, locked: bool, owned: bool, standby: str,
                   state: str, owner_gone: bool) -> str:
    if not locked:
        return "skip"
    if not owned or standby not in {"absent", "valid", "expired"}:
        return "unknown"
    if state == "missing" or standby == "valid":
        return "preserve"
    if state == "Stopped" or (state == "Running" and owner_gone):
        return "reclaim"
    return "unknown"
```

- [ ] Reconcile only the selected cell before `run` and `warm`. Preserve the existing single-use claim protocol. Block unresolved ownership with actionable recovery guidance. Do not scan the entire machine on the launch path.
- [ ] Add `cell gc` as a read-only inventory by default, accept `--dry-run` as an alias, and require `cell gc --apply` for verified stale resources. Enumerate registered cells individually, skip locked cells and unknown instances, and retry a second time to prove idempotence. Reserve the command name without silently changing existing named-cell identities.
- [ ] Verify normal and Incognito standby expiry, stale crash recovery and cross-cell isolation.

```sh
"$py" -B -m unittest discover -s tests -p 'test_lifecycle.py'
"$py" -B -m unittest discover -s tests -p 'test_warm.py'
"$py" -B -m unittest discover -s tests -p 'test_linux_vm.py'
```

**Gate**  
All suites pass. A second collection removes nothing. Unknown ownership is reported and left alone. A valid warm VM survives collection.

## Phase 2 · Recover when the launcher cannot run cleanup

### 3. Add a per-session watchdog and guest fallback

**Files**  
Create `bin/cell_watchdog.py` and `tests/test_watchdog.py`. Integrate with `bin/cell`, `bin/cell_stop.py`, `bin/cell_warm.py`, `bin/cell_linux.py`, `templates/runner.py` and `setup-host.sh`.

- [ ] Use the subprocess fixture pattern from `tests/test_stop.py`. Terminate only the disposable test launcher before boot, after clone creation, during staging, during an inference fixture and during finalization. Expect the initial orphan tests to fail without a watcher.
- [ ] Start the watcher under the service account before resource allocation. Give it a private socketpair and minimal identity data. Close unused endpoints immediately. Keep the owner endpoint out of child processes, including SSH, the gateway and Qwen. Never inherit the interactive terminal, provider key, input pipes or model traffic.
- [ ] Require a ready acknowledgement before boot. Use EOF to detect owner exit. A normal close requires confirmed teardown or an acknowledged warm handoff. Hold the per-cell lock across the handoff or reacquire it and revalidate the exact incarnation. A watcher that loses the race must exit without touching the successor.
- [ ] Reuse the existing Linux namespace helper for cleanup while it exists. Test loss of the helper independently. If the original guest cannot be identified, report recovery required and prohibit a replacement session.
- [ ] Give the guest an independent renewable lease before staging the first byte. Start with 30-second renewals and a five-minute Incognito fallback. Keep the existing absolute lifetime as a separate cap. Use a dedicated control path independent of model latency. On host wake, check the guest boot identity and lease before admitting another request. Explicitly test a suspended host and a slow provider.
- [ ] Keep the watcher alive for an unclaimed warm clone until expiry. Transfer ownership under lock when claimed. Test a claim racing the expiry callback. When both owner and watcher die, the guest timer can power off the VM. Host disk reclamation then waits for the next launch or explicit collection.

```python
def owner_event(message: bytes) -> str:
    return {b"": "owner-exited", b"C": "verify-clean",
            b"W": "verify-handoff"}.get(message, "reject")
```

- [ ] Test EOF with an unrelated child still running, stale handoff, sleep, a long model call, a watcher failure, two concurrent cells and a replacement boot.

```sh
"$py" -B -m unittest discover -s tests -p 'test_watchdog.py'
"$py" -B -m unittest discover -s tests -p 'test_warm.py'
```

**Gate**  
On an awake healthy host the target is verified cleanup within 60 seconds of confirmed launcher loss. Timeout or loss of Lima must produce an explicit unresolved state. No destructive action based on missed heartbeats alone.

### 4. Add targeted emergency termination

**Files**  
Modify `bin/cell`, `bin/cell_stop.py`, `bin/cell_watchdog.py`, `bin/cell_labels.py`, `tests/test_stop.py` and `README.md`.

- [ ] Add cancellation tests using a real temporary FIFO and test child. Assert that a delayed request for the previous generation cannot affect a replacement, backup, restore, or unrelated VM.
- [ ] Keep `cell stop NAME` cooperative. Route `cell kill NAME` to the current watchdog through an owner-only control endpoint bound to that launch. Invalidate inference first, abandon release and stop only the identified guest and children. Warn about unsaved edits. Never delete the named disk. Without a verified watcher or orphan identity, fail safely.

```sh
"$py" -B -m unittest discover -s tests -p 'test_stop.py'
"$py" -B -m unittest discover -s tests -p 'test_watchdog.py'
```

**Gate**  
Repeated termination is idempotent. A busy maintenance task remains untouched. A fresh launch can proceed only after reconciliation succeeds.

## Phase 3 · Restrict and measure network use

### 5. Separate the hosted provider connection

**Files**  
Modify `bin/cell_providers.py`, `bin/cell_linux.py`, `bin/cell_assurance.py`, `bin/cell`, `egress-policy.py`, `model/locked.mjs`, `model/verify.ts`, `model/dstack.ts`, `tests/test_providers.py`, `tests/test_gateway.py` and `tests/model.test.mjs`.

- [ ] Inventory required destinations for inference, discovery, evidence renewal and hardware collateral separately using synthetic requests. Include the SDK's actual verification transports. Verify this inventory for each enabled provider before switching it on. Preserve the existing offline Qwen path.
- [ ] Reuse Linux's policy-bound broker protocol on macOS. Give the gateway its relay listener and broker socket, deny direct outbound IP and DNS, and keep credentials out of guest configuration. Reject missing broker channels on hosted routes. No fallback to a direct connection.
- [ ] Restrict the broker by operation, configured HTTPS origin, method and path. Construct requests from validated policy, resolve only approved hosts, validate all returned addresses and connect to a validated address while preserving TLS hostname and pin checks. Reject redirects, unexpected proxies and non-public destinations. Keep the model key and request body out of collateral requests. Distinguish broker application checks from OS enforcement in the status display.
- [ ] Test model switching, an unapproved route, redirects, mixed public/private DNS results, forbidden proxy settings, rate-limited evidence renewal, broker exit and local-only refusal. Use fake transports. Require zero prompt transmissions on failed checks. A provider whose SDK cannot be confined stays unavailable under the strict policy.

```sh
"$py" -B -m unittest discover -s tests -p 'test_providers.py'
"$py" -B -m unittest discover -s tests -p 'test_gateway.py'
npm --prefix model run check
npm --prefix model test
```

**Gate**  
Both hosts pass positive and negative route tests. The broker is the only hosted inference path. An unavailable verifier cannot downgrade the route.

### 6. Expose counters with explicit coverage

**Files**  
Modify `egress-policy.py`, `bin/cell_providers.py`, `bin/cell_inspect.py`, `bin/cell_quota.py`, `tests/test_inspect.py` and `tests/test_gateway.py`.

- [ ] Feed known-size synthetic requests through the gateway and assert exact byte totals for success, stream, rejection and interruption. Test old gateways without these counters.
- [ ] Count request and response payload bytes at the authenticated relay boundary. Count denied broker operations separately. Use the existing live status channel, typed nonnegative integers and bounded field names. Keep Incognito counters in RAM. Never retain raw payloads or URLs for diagnostics.
- [ ] Label these as relay bytes and broker decisions. Display unavailable evidence as unknown. Do not report machine-wide traffic, zero unexpected connections or current firewall enforcement from application counters alone.

```sh
"$py" -B -m unittest discover -s tests -p 'test_inspect.py'
"$py" -B -m unittest discover -s tests -p 'test_gateway.py'
```

**Gate**  
Interactive and JSON status agree, older installations show missing coverage, and the next session starts at zero.

## Release checks for every phase

- [ ] Run the full offline suite and repository release checks. Report any skipped platform-specific tests separately.

```sh
"$py" -B -m unittest discover -s tests
bash scripts/check-release.sh
```

- [ ] Extend `scripts/check-pilots.sh` with the new cases using its two randomly named credential-free pilots. Run real macOS standby, clean exit, interrupted staging, launcher death, concurrent handoff and expiry. Repeat the applicable lifecycle cases inside `scripts/test-linux-vm`. Record timings by phase and count remaining resources. Use synthetic data only.
- [ ] In a release soak, run 100 mixed clean and interrupted cycles. Require zero cross-cell actions, false clean verdicts, unexpected report releases and residual owned resources on healthy hosts. Verify that normal work resumes from the last successful checkpoint and that Incognito starts empty.
- [ ] Update `README.md`, `docs/INCOGNITO-PRIVACY.md` and `CHANGELOG.md` only for demonstrated behavior. Record the measured recovery time and remaining limitations. Review before moving to the next phase.

The first useful release ends after Phase 1. Reconsider a permanent supervisor only if unattended operations, automatic reclamation after reboot or multi-user scheduling become requirements.

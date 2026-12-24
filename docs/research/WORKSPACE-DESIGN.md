# What should survive a Cell session?

Reviewed 21 December 2026 against Cell 4.27.0. This is a design record for contributors. The comparisons draw on published designs. They establish neither comparative security nor performance.

**Keep the workspace durable and the execution environment disposable.** A reader should be able to resume a book review tomorrow without restoring yesterday's processes, temporary files, credentials or network connections. A private reading session should be able to use the same tools without unlocking that review.

## Four questions to ask about any change

| Question | Cell's current boundary | What still requires trust |
| --- | --- | --- |
| Can a tool affect the host? | A disposable Lima VM contains an isolated command worker. The controller and worker have separate loopbacks. | Host service, hypervisor, guest isolation and any explicitly shared resources. |
| Where can content go during a run? | The worker has no general Internet route. The controller can submit tool results for inference. | The selected provider, operator terminal and recipients of released files. |
| What survives exit or a crash? | Normal work uses encrypted checkpoints. Incognito skips saved workspace state and model traces. | Explicit exports, metadata, backups, OS diagnostics and recovery after interrupted cleanup. |
| Who can read live plaintext? | The host unlocks normal work. Remote attestation covers specific inference components. | A privileged local operator or compromised host can observe live data. |

These questions need separate tests. A successful network check says nothing about saved chat. A clean disk scan says nothing about what a model received.

## What other projects taught us

| Evidence | Decision for Cell |
| --- | --- |
| [Qubes templates](https://doc.qubes-os.org/en/latest/user/templates/templates.html) separate shared system software from each qube's private data. Its [ephemeral volume option](https://doc.qubes-os.org/projects/core-admin-client/en/latest/manpages/qvm-volume.html) has a specific storage scope. | Keep tool upgrades independent of workspace keys and history. Spell out exactly which files persist. Restore validated data into a clean guest and rebuild the client database. |
| [Docker Sandboxes offers an agentless shell](https://docs.docker.com/sandboxes-cli/agents/shell/). Its [security guide](https://docs.docker.com/sandboxes/security/) describes the implications of workspace sharing and SSH agent access. | A shell is useful for inspecting inputs and reproducing a result without invoking a model. Keep host directories opt-in and read-only. Keep host agents and container sockets outside the guest. |
| [SecureDrop's workstation logs](https://docs.securedrop.org/en/latest/admin/maintenance/workstation/workstation_logs.html) illustrate how timing and identifiers remain meaningful even when message text is omitted. [Cryptomator's security target](https://docs.cryptomator.org/security/security-target/) describes the limits of vault protection once other applications read files. | Treat paths, titles, counters and timing as sensitive. Keep private receipts opt-in. Check terminal output, logs, staging and released copies alongside encrypted storage. |
| [Whonix's warnings](https://www.whonix.org/wiki/Warning) cover the dependence of a VM on its host. Apple documents [encrypted virtual memory](https://support.apple.com/guide/mac-help/mh11852/mac) and [APFS snapshots](https://support.apple.com/guide/disk-utility/dskuf82354dc/mac). | Distinguish paging from historical copies of disk files. Neither guest teardown nor workspace deletion establishes forensic erasure across a host. Test each host platform separately. |
| The [Confidential Computing Consortium](https://confidentialcomputing.io/wp-content/uploads/sites/10/2023/04/CCC-A-Technical-Analysis-of-Confidential-Computing-v1.2_updated_2022-11-02.pdf#page=5) defines protection of data in use in a hardware-backed, attested environment. [Apple's Private Cloud Compute design](https://security.apple.com/blog/private-cloud-compute/) also addresses what service operators can observe. | Describe Cell as local isolation with encrypted persistence and optional attested inference. The local workspace still trusts the host. Attestation alone cannot establish model weights, provider retention or runtime administration. |

The [Solitary comparison](../SOLITARY.md) is a historical workflow reference for Cell 4.21.0 and Solitary 0.19.0. Recheck both versions before using it to justify feature parity.

## Current behavior worth preserving

**Workspace identity matters more than chat identity.** An existing reader uses `cell run folio -w reading`. Running `cell run reading -t folio` creates a different cell if absent, with its own default workspace. A template supplies creation defaults. Changing the [worker image](../MANAGEMENT.md#change-a-worker-without-moving-saved-work) on a stopped cell preserves saved work. Image rollback also preserves edits made since the upgrade.

**A fresh conversation still shares files.** Normal interactive runs open OpenCode and restore saved dialogue. The last completed turn determines which chat opens next. `--fresh` skips importing history and saves new conversations. Use a separate workspace for a separate project. New workspaces have their own [wrapped data keys](../WORKSPACE-KEYS.md), with optional 1Password protection. The guest never needs the wrapping key.

**Retention and inference are independent.** Incognito skips the workspace key and its saved inference restrictions. For local inference, use `--local-only` with a configured local model. With hosted inference, assume anything read from a book can reach the model. Automatic NEAR rotation accepts software changes under the selected policy after hardware checks. A verification failure must block that request. Never silently switch providers or downgrade to unattested inference. See [provider policy](../PROVIDERS.md) and [Incognito retention](../INCOGNITO-PRIVACY.md).

**Input and output have different risks.** Prefer an input snapshot for repeatable work. A [live read-only mount](../NETWORK.md#read-only-mounts) can change underneath the reader and expose host path metadata. Explicit plaintext releases can quote source material. Treat them as untrusted even after format validation. Batch stdout, optional receipts, encrypted outbox saves and shared budget counters each have their own lifetime.

## Lessons from the December pilots

These observations came from earlier Mac runs. They explain the regression checks to keep. Repeat them on the target release before drawing conclusions.

| Observation | Consequence for future changes |
| --- | --- |
| After an interrupted Folio session, recovery returned a saved chat ID, yet OpenCode opened blank. | Test three outcomes independently. The encrypted chat survives, the user sees the right thread, and the next model request contains only that thread's dialogue. See the [history smoke test](../../tests/opencode_history_smoke.py) and [release history](../../CHANGELOG.md). |
| The same inference error appeared for quota exhaustion, changed deployment pins and a rate-limited evidence service. | Give the operator separate failure categories without logging prompts. Retry transient evidence fetches within a deadline. A higher quota cannot fix failed verification. |
| A private run reported a busy unmount. The stopped VM disk and logs changed, but a search found neither the session ID nor title. | Report cleanup failures separately from marker matches. Include tool results, drafts and replies in synthetic tests. A missing title alone cannot establish that those other contents disappeared. |

## Decisions in the 4.25 pilot

1. **Keep a single run command.** [Worker modes](../CLI.md#working-without-ai) add `--shell` and `--exec` under `cell run`. They share isolation, mounts, workspace keys, leases and teardown with AI sessions. They skip the provider, OpenCode and chat creation. Leave the default alone until there is usage evidence for changing it. Concurrent attachment still needs single-writer ownership of each checkpoint.
2. **Offer repairs before discarding a rejected shell save.** Keep the last valid checkpoint, explain the category, ask before showing a known rejected path and offer a fresh Bash process in the same disposable VM. Keep validated data separate from mutable home directories and caches. See [worker tests](../../tests/test_worker_run.py) and [cross-run recovery tests](../../tests/test_mode_flow.py).
3. **Measure startup before replacing the runtime.** One mounted Folio pilot with prepared tools spent 1.0 s on mount checks, 7.5 s on boot and SSH, and 3.6 s on isolation and tools. Boot dominated that 12.2 s run. On macOS, benchmark mounted cold starts with and without a prepared image. Compare clean preboot with cold boot separately on unmounted runs. Live mounts currently require cold boot so idle guests have no share. Report time to usable input before proposing a new VM backend.

An offline Mac fixture restored 500 small files through the real host encoder and guest decoder with an in-process transport. Batching cut calls from 500 to one and elapsed time in that sample from 432 ms to 69 ms. This excludes Lima, SSH, encryption and VM boot. Repeat on real hardware before estimating user-visible savings. Measure time to first stdout from `cell run NAME --incognito --exec printf ready`, separately from shutdown. Compare the same image and resources, then repeat after `cell system warm NAME --incognito` without a live mount.

## Lifecycle invariants in the 4.26 pilot

1. A queued stop must get the next turn before another launch. [Stop tests](../../tests/test_stop.py) use a separate process and a pipe barrier to force the gap between sending a request and acquiring the lock. A new session cannot inherit that request.
2. Only an unused boot can enter standby. A claim retains the original identity until confirmed shutdown. [Standby tests](../../tests/test_warm.py) race the guest's claim and expiry operations with simulated services. [Watchdog tests](../../tests/test_watchdog.py) cover owner death and illegal lease transitions.
3. Final collection joins the autosave writer. A file checkpoint can survive a failed outbox collection. [Session tests](../../tests/test_mode_flow.py) block the writer across client exit and inject failure between those two commits. Exercise the [live worker pilot](../../tests/worker_pilot.py) separately from these simulations.

## Performance and renewal in 4.27

The 4.26.0 macOS pilot used the base worker with 4 CPUs and 8 GiB of RAM. First output took 8.38 s cold and 0.99 s after preboot. The remaining time through cleanup was 1.42 s and 1.51 s respectively. Both synthetic privacy cases, host network controls, concurrent isolation, save on nonzero exit and restoration after private use passed. This single run measured neither live inference nor mounted Folio and Purple sessions.

4.27 starts tool verification on boot in newly prepared templates. Compare end-to-end time on the same mounted directory and machine after rebuilding the template. Keep the full tree check, a fresh boot for live mounts and the single-use standby rule. The [renewal tests](../../tests/test_renewal.py) simulate a day of failures and recovery. The [broker tests](../../tests/test_broker.py) hold a synthetic renewal open while a separate foreground turn completes. Real provider timing remains unmeasured.

## Evidence to collect before changing a boundary

- Exercise normal resume, a second chat, `--fresh`, Incognito and interrupted exit with synthetic markers. Verify the visible OpenCode conversation and next model context separately. Check that exit restores the terminal without printing the title or resume command.
- Use [offline pilot checks](../../README.md#offline-pilot-checks) on disposable, credential-free pilots. Include network, concurrent isolation, normal teardown and forced interruption. The interruption test deliberately stops a VM. Never point it at real work.
- Record release, host OS and architecture, worker pin, mode, failure point, inspected locations and exclusions. [Storage checks](../../bin/cell_checks.py) look for known marker representations in selected locations. Absence there supports only that bounded claim. Keep personal paths, transcripts, identifiers and secrets out of research notes.

Update the review date, behavior and test evidence together when a recommendation ships. Keep untested Linux and live-provider claims visible in the [roadmap](../../ROADMAP.md).

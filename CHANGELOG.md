# Cell releases

## Cell 4.32.0-rc.2 · 2026-12-27

The [macOS release gate and Linux development gate](docs/RELEASE.md#rc2-results) passed. Linux remains experimental.

- Reuse [prepared public OCI images](docs/DEVELOPMENT.md#prepare-a-set-of-service-images-on-macos) on macOS. Preboot with an existing encrypted disk locked until a matching session claims it. Check independent Compose service probes concurrently.
- Test acknowledged Redis and PostgreSQL writes across forced shutdown and replacement on macOS and Linux. Use `--temporary-services` to discard service data while keeping a normal worker cache.
- Add GCC, G++, binutils and native headers in [Purple 0.2.0](images/purple/README.md). Existing cells keep their pinned image.

- Show registry waits, layer sizes, transfer progress and elapsed time during `cell image pull`. Service pulls also summarize cache reuse. Progress goes to stderr.
- Add optional [bounded network tracing](docs/NETWORK-PROFILES.md#trace-a-network-profile) for offline HTTP and HTTPS fixtures and fixed broker reads. The recent decisions stay in memory.
- Explain missing cells, invalid options and network preparation errors in incognito. Report the failing session stage even after cleanup starts. See [troubleshooting](docs/CLI.md#if-a-run-fails).
- Run an [offline HTTPS site](docs/NETWORK-PROFILES.md#emulate-a-website-over-https) with `cell run NAME --network staging --shell`. Use exact routes, delayed responses and worker-local counters with a temporary test CA.
- Review network and service selections with `cell run NAME --plan`. Choose the installed `data` group or explicitly import a [limited Compose file](docs/NETWORK-PROFILES.md#select-services-from-compose).
- Allow administrator-defined [fixed HTTPS reads](docs/NETWORK-PROFILES.md#live-https-reads) in saved sessions. Show live usage and denials in `cell inspect`. All shipped profiles keep live reads disabled.
- Save and resume editable projects after case-only renames and file-to-directory changes in either direction. Direct temporary build files to `/scratch`.
- Repair missing and damaged package artifacts during explicit preparation. Offline launches still require a verified local copy.
- Distinguish service startup, forced shutdown and next-session failures. Check the Linux host listener even if the private relay exchange fails.
- On a forced stop, end host renewal and dispose of the VM without asking the guest to unmount under a running worker. Normal exits still verify guest cleanup.
- Require the development pilot in full macOS qualification and add a separate Linux KVM development check. Inspect the live profile, services, preview and startup checks with `cell inspect NAME`.
- Pilot [network profiles](docs/NETWORK-PROFILES.md) with workspace-scoped Cargo and npm replay, pinned credentialed downloads, HTTP fixtures and a text-only local preview. macOS and nested Linux pilots passed the preview and outage checks and installed a pinned public npm package in two fresh offline workers each. Two fresh Purple VMs on macOS compiled a Rust library with a pinned crate offline. The authenticated HTTPS test used a synthetic token.
- Add optional [encrypted workspace disks](docs/DEVELOPMENT.md#encrypted-workspace-disk) for `/data`, worker caches and service volumes. Normal service runs enable the disk. Incognito never attaches it. Portable backups exclude disk contents.
- Prepare approved [OCI services](docs/DEPENDENCY-REPLAY.md) in the workspace and verify their identities before starting containers in each disposable VM.
- Keep supervised sessions running across the 24-hour boundary, including incognito, shell and command runs. Preserve the five-minute guest lease and rearm the independent backup timer on renewal.
- Check timer reactivation in `cell test egress NAME` and clarify which cleanup action was unconfirmed.
- Move detailed instructions into the [operator guide](docs/GUIDE.md). Start with a model-free example in the [README](README.md).

## Cell 4.32.0-rc.1 · 2026-12-24

- Use one cell name for creation, resume, recovery and export. Keep `-w` available for existing named workspaces without moving or rekeying them.
- Move plaintext retrieval out of `run`. Use `cell export NAME [SOURCE] DEST` for files and directories and `cell data export` for encrypted packages. Incognito requires `--save-out` for later retrieval.
- Allow 12 seconds for Base and 20 seconds for prepared Folio and Purple cold starts. Keep warm, inspection and cleanup targets unchanged.
- Reuse stopped macOS templates after a uniform filesystem device number change. Honor `cell stop NAME --force` on verified standby VMs and identify the failing standby step in release reports.
- Check Acme before the VM pilots and before live inference. Distinguish a busy cell from setup, execution and cleanup failures without saving private output.
- Recover final work and encrypted outbox drafts when the client finishes but gateway finalization fails before the first autosave. A failed session cannot release a report automatically.
- Warn about near-full workspaces and deferred chats at launch. Show the file count and the exact review command after a successful outbox save.
- Retry a temporary verification service outage once during discovery. Distinguish it from invalid evidence and restart idle renewal after a quota increase while evidence remains valid.
- Check both VMs against one Lima inventory during teardown. Keep routine clone deletion messages off the terminal.
- Recognize release candidates in the installer, compatibility wrapper, guest status and Linux validator. Retire two obsolete templates and compare the installed runtime fingerprint to the checkout.
- Automatically erase only the pilot generations created by each test run. Keep ordinary deletion confirmations.
- Verify the pilot export without interactive outbox browsing. Distinguish checkout changes from installed runtime changes and record cold startup phases. Reuse one Lima inventory for clone source and destination checks.
- Test first-run template creation offline, resume live work by project name and check individual report and full outbox exports on all three pilot images.
- Add [release qualification](docs/RELEASE.md) with separate offline, VM and billable inference checks. The storage schema remains v3.

## Cell 4.31.2 pilot · 2026-12-22

- Let valid working files use the chat reserve during autosave and final collection. Defer completed turns when the combined checkpoint would exceed the workspace quota.
- Transfer long and Unicode file and directory names through bounded path records during live collection.
- Reconcile a leftover signed audit journal when listing chats, even after the session checkpoint has finished.
- Match encrypted export to the newest completed outbox with files. Require explicit selection across newer drafts, incomplete deliveries and pending recovery.

## Cell 4.31.1 pilot · 2026-12-22

- Mark chats deferred by workspace quotas separately from saved files. Recover completed turns from verified traces after freeing space, even after another run or trace rotation.
- Skip empty outboxes when listing reports. Warn about newer interrupted output and require an explicit session to preview or save an earlier result.

## Cell 4.31.0 pilot · 2026-12-22

- Keep encrypted report drafts when work validation fails. Offer an offline repair shell after interactive chats without automatic release.
- Review and save text reports with `cell output` on all templates. Interrupted drafts require explicit selection and a separate confirmation.
- Seal encrypted traces between runs, retain them by default and preview optional pruning with `cell workspace traces`. Full evidence checks require unpruned history.
- Distinguish authenticated workspace health from historical incomplete attempts and pending recovery.
- Report provider aborts, response resets and premature stream closes individually without replaying requests.

## Cell 4.30.2 pilot · 2026-12-22

- Show separate reasons for skipped work and outbox saves in `cell inspect`, the dashboard and the final autosave notice. Reasons include changing files, unsupported entries, path restrictions, sensitive data checks, size limits, timeouts and host storage errors.
- Publish only fixed reason codes in the live status locks. Filenames, file contents and exception messages stay out of the diagnostic. Successful retries clear the warnings.

## Cell 4.30.1 pilot · 2026-12-22

- Raise the per-workspace encrypted trace limit from 128 to 512 MiB. Existing records remain in place. Signed audit logs retain their 128 MiB limit.
- Check room for the start and completion before sending a normal request. Report a full log, an oversized record and a storage failure separately from model verification errors.
- Show evidence usage in `cell workspace recovery`, warn near capacity and read encrypted traces one record at a time. Preserve the original signed history, including unfinished attempts.

## Cell 4.30.0 pilot · 2026-12-22

- Accept encrypted streams with comments, multiline data and a delayed completion ID. Require a consistent decrypted ID, authenticated frames, final count, completion marker and a provider signature over the original bytes.
- Distinguish incomplete streams, malformed responses, decryption failures and four receipt failures in `cell inspect`. A signer mismatch retires cached evidence for the next turn. Submitted requests are never replayed.
- Reuse a verified TLS connection for the same turn's receipt when possible. Recheck new connections and derive the response key once per reply.

## Cell 4.29.1 pilot · 2026-12-21

- Live inspection and OpenCode distinguish request rejection, server errors, interrupted replies and request or response size limits. The relay sends fixed messages and never forwards upstream error bodies.
- Repeated server errors and interrupted replies trigger the existing cooldown. Cell does not replay a submitted inference request. Earlier live sessions retain their aggregate provider count.

## Cell 4.29.0 pilot · 2026-12-21

- Cold and prebooted guests disable module autoloading and lock kernel module loading and removal for the current boot. Startup requires confirmation from the installed guest runner.
- `cell inspect` distinguishes the installed launcher from the runtime checked at boot. Unconfirmed sessions show an unknown guest version. Inspection JSON adds `guest_version` and `guest_modules_locked`.
- Exit any active sessions normally and reinstall before testing. Run `cell test egress NAME` to check the guest module lock and worker on each template.

## Cell 4.28.0 pilot · 2026-12-21

- Guest sandbox launches replace the inherited Linux session keyring and deny keyring operations. Worker startup checks the actual process credentials, capabilities, core limits and filter state.
- The unprivileged OpenCode tool supervisor runs as non-dumpable PID 1 in its own PID namespace and reaps adopted children. Worker syscall rules restrict direct control of namespace init. The supervisor and commands still use the same guest UID.
- Final checkpoints and outbox releases use the same file descriptor checks as live saves. Selected reports reject executables, repeated names and files that change during collection.
- Run `cell test egress NAME` on each installed template to exercise the new checks. Updates apply on the next clean launch.

## Cell 4.27.0 pilot · 2026-12-21

- Newly prepared Folio and Purple templates start the full worker tree check during boot. Existing templates continue to verify after SSH until rebuilt.
- Repeated warm requests check the idle boot without consuming it or extending its deadline. An immediate launch waits through the final standby lock handoff.
- NEAR renewals have a dedicated channel in the session broker. Requests with valid evidence can proceed during renewal. Expired evidence waits for verification. A failed route change retires older cached evidence for that deployment.
- The macOS pilot now checks repeated warm requests and an immediate private launch after background preparation. The cleanup instructions use `cell delete` to avoid retaining test archives.

## Cell 4.26.0 pilot · 2026-12-21

- A waiting stop takes priority over a new launch. Normal worker shutdown finishes the checkpoint before releasing the lock. Emergency stops can still lose edits.
- A claimed standby retains its boot identity through shutdown. Changed boots block handoff and automatic removal. Watchdogs reject reuse of a session boot as standby.
- Inspection and the dashboard show staging, chat restore, worker activity, skipped autosaves and final collection. Quota and hardware verification failures have separate advice.
- Startup reads saved files and inputs from one authenticated index and checks chat capacity before boot. Workspace recovery shows usage. Incomplete outboxes are excluded from Folio's completed sessions.
- The offline pilot script compares first output on cold and prebooted macOS workers and checks normal persistence across an Incognito run.

## Cell 4.25.0 pilot · 2026-12-21

- Added `cell run NAME --shell` and `cell run NAME --exec PROGRAM [ARG ...]`. They use the isolated worker with no model or chat. Plain `cell run` still opens OpenCode.
- Rejected interactive shell checkpoints can reopen the worker for repairs. The terminal asks before showing a rejected path. Recovery keeps validated drafts separate from failed work.
- Small workspace files transfer in bounded batches. Startup reports staging time separately from VM boot. Cold starts still verify all worker contents.

## Cell 4.24.0 pilot · 2026-12-21

- OpenCode's session picker shows saved conversations from the current workspace. Press Ctrl+X then L to switch. A normal launch opens the chat with the last completed turn.
- Each interactive request uses the active chat's context. The command worker no longer receives an interactive `/history` mount. One-shot runs retain their selected history.
- Checkpointing and interruption recovery save multiple updated chats together. Generated titles are encrypted with the workspace and travel in encrypted backups. OpenCode's database remains disposable.
- `--fresh` skips prior chats for this run. Incognito continues to skip workspace reads and writes.

## Cell 4.23.0 pilot · 2026-12-21

- Use `cell template ls` and `cell template inspect folio` to review the bundled Acme, Folio and Purple recipes.
- `cell run reading -t folio` creates a new cell on first use. Resume with `cell run reading`. Repeating `-t` checks the saved image, model and resources before launch.
- Template creation skips incognito sessions. Existing workspaces stay in their original cells. Release fingerprints now include the three installed recipes.

## Cell 4.22.1 pilot · 2026-12-21

- Bare `cell` lists cells and exits. Use `cell -i` or `cell --interactive` to open the dashboard. Listing takes one Lima inventory for all cells.

## Cell 4.22.0 pilot · 2026-12-21

- Added explicit Folio PDF and image preview and save from encrypted workspace outboxes.
- Added checkout and installed upgrade plans, rollback previews and signed worker registry checks.
- Added an interactive dashboard with live phases and per-cell actions.
- Added a local-only inference probe and a native Linux validation command. Native Linux results are pending.

## Cell 4.21.0 pilot · 2026-12-21

- Added five NEAR shortcuts with billing estimates and attestation checks. Use `glm`, `qwen`, `qwen-abliterated`, `deepseek` or `kimi-pro`. Existing defaults are unchanged.
- `cell model ls` shows each route's configured policy offline. Provider trust is now separate from installation. The old `--follow-near` flag prints migration instructions. Run `cell model trust --provider near` to enroll the new routes in automatic rotation. Existing pins for those five routes are preserved.

## Cell 4.20.0 pilot · 2026-12-21

- Hosted APIs without attestation now require `--allow-unattested` and terminal approval for each run. The old `--allow-remote` flag and unattended API launches are blocked. Local Qwen and verified NEAR runs keep their existing commands.
- Use `cell config set NAME -w WORKSPACE --trust attested` to restrict a saved workspace. Restrictions survive rollback, rekeying and backups. Earlier launchers cannot enforce them.

## Cell 4.19.2 pilot · 2026-12-21

- Setup distinguishes first installs, updates, reinstalls and downgrades. First-run instructions account for Linux and offline models.
- `cell rm NAME` displays the selected name before archival. Cancelling or entering the wrong name now returns a nonzero status. The help explains how `-f` skips confirmation.

## Cell 4.19.1 pilot · 2026-12-21

- Edit visible Cell prompts with arrow keys, Home, End, Ctrl+A, Ctrl+E and word shortcuts. Use Up and Down for numbered choices.
- Confirmations still require the exact requested text. The editor keeps no history and rejects multiline bracketed paste.

## Cell 4.19.0 pilot · 2026-12-21

- Normal runs check work and outbox changes every 20 seconds. Recovery reconnects completed turns to their original chat and retains encrypted drafts for explicit export. Incognito skips autosave.
- Normal workspace audit writes can complete after an interruption using a signed journal. Conflicting records still block recovery.
- Use `cell workspace chats folio reading --delete NUMBER_OR_ID` to remove one saved chat after confirmation. Encrypted model traces and existing snapshots remain. Keep this release or newer after deleting a chat so numbering gaps and backups remain supported.

## Cell 4.18.0 pilot · 2026-12-20

- Use `cell workspace ACTION CELL WORKSPACE` consistently. Chat numbers work for `--chat` and `--view`. Piped listings retain full IDs. Similar workspace names require confirmation on first run.
- Use `cell workspace protect` or `unprotect` to change a workspace’s 1Password requirement. New and restored workspaces support `--protect` from the first write.
- New encrypted backups retain chat numbers and the separate vault requirement. Use this release or newer to read them.

## Cell 4.17.0 pilot · 2026-12-20

- New and restored workspaces use independent wrapped keys by default. Existing workspaces stay readable without automatic migration.
- Rotate one stopped workspace with `cell workspace rekey NAME WORKSPACE --to 1password --vault VAULT` or `--to cell`. The launcher retrieves the selected key automatically. Incognito skips workspace keys.
- `cell workspace ls NAME` shows each key store and flags interrupted cleanup. Keep the new launcher once a workspace uses wrapped keys.

## Cell 4.16.5 pilot · 2026-12-20

- Normal interactive runs open the workspace's latest saved chat directly in OpenCode. Prior messages appear on screen at startup. Use `--fresh` to start with an empty chat and keep working files. Incognito still starts empty.

## Cell 4.16.4 pilot · 2026-12-20

- Batch macOS file metadata checks for live mounts, with a per-entry fallback for unsupported attributes. Recheck access on each run and keep mounted folders out of standby.
- Use Lima's configured local SSH port directly for macOS disposable clones. Report mount validation separately from VM startup and show their combined time.

## Cell 4.16.3 pilot · 2026-12-20

- Distinguish missing mount sources, permission failures and files that disappear during validation. Update the Folio examples for the library under `work/ops`.

## Cell 4.16.2 pilot · 2026-12-20

- Interactive `--chat ID` opens the verified conversation directly. Without a chat ID, OpenCode keeps the initial screen blank and offers the saved conversation in its session picker.
- Read large Workbench files in parallel during the guest check. Keep the complete tree digest and ownership checks. Existing prepared templates work without a rebuild.

## Cell 4.16.1 pilot · 2026-12-20

- Verify the disk, configuration and ownership marker across Lima's directory change when publishing a stopped template. Allow explicit cleanup of an unfinished 4.16.0 move from the same cell.

## Cell 4.16.0 pilot · 2026-12-20

- Interactive resume imports recent text from the selected workspace chat into the disposable OpenCode session list as **Saved conversation**. Cell verifies the listing and reads the text back before opening the prompt. Fresh, batch and incognito runs skip this step.
- Add `cell image prepare NAME` for Folio and Purple on macOS. Matching runs can now clone a stopped guest with the tools already installed, including runs with live mounts.

## Cell 4.15.3 pilot · 2026-12-20

- Display saved messages only on an explicit `cell workspace chats NAME WORKSPACE --view`. Normal resume keeps the model context and opens a blank interface.
- Require a single interactive terminal for viewing. The operator launcher refuses viewing if it detects sudo I/O recording or cannot check that policy. Terminal scrollback, recording software and screen sharing can still capture displayed text.

## Cell 4.15.2 pilot · 2026-12-20

- Show recent saved dialogue in the terminal before an interactive resume. Press Enter to continue in OpenCode. Use `cell workspace chats NAME WORKSPACE --view` to read the saved dialogue without starting the VM.
- Keep the conversation in model context when long tool results would crowd it out.
- Time Workbench setup separately. Hash incoming layers as they arrive and verify each digest before extraction.

## Cell 4.15.1 pilot · 2026-12-20

- Filter interactive OpenCode window titles and exit summaries in normal and incognito sessions.
- Preserve completed chat turns when the interface exits with pending inference. Incomplete runs still cannot publish reports.
- Add `cell workspace chats NAME WORKSPACE --recover` to reconstruct the latest unsaved normal chat from authenticated local evidence.

## Cell 4.15.0 pilot · 2026-12-20

- Add request stages, latency, provider usage and estimated NEAR costs to live status.
- Add per-launch `--budget USD`, optional daily cell and monthly credential budgets, and `cell system usage`. See [accounting and privacy](docs/BILLING.md).
- Pause repeated transient failures, bound provider connection waits, and propagate disconnects to queued requests.

## Cell 4.14.2 pilot · 2026-12-20

- First interactive setup now offers to link OpenCode’s default NEAR key and continue the current launch. Multiple cells can opt into shared billing without storing separate plaintext copies. The link persists for future launches, including incognito. Existing credentials stay unchanged.

## Cell 4.14.1 pilot · 2026-12-20

- Distinguish missing cells, legacy cells with `cell.conf`, and incomplete configuration during model lookup. Use the same cell name throughout the Folio examples.

## Cell 4.14.0 pilot · 2026-12-20

- Organize help around six everyday commands and eight administrative groups. See the [CLI reference](docs/CLI.md) for signatures and the earlier spellings.
- Accept piped prompts through the installed operator launcher. Add `-w` and `-o`. A normal run creates a missing named workspace unless you requested an existing chat.
- Add confirmed workspace deletion, scoped disposable VM cleanup and model selection on unused NEAR cells. Keep existing history bound to its model.
- Use `cell stop NAME --force` for an emergency stop. Preview local removal with `cell delete NAME --dry-run`. Use `cell delete NAME --archive` to retain an archive. Legacy `rm` still archives.

## Cell 4.13.0 pilot · 2026-12-20

- Replace `--library DIR` with repeatable `--mount [NAME=]DIR[:ro]` (short form `-m`). Live directories now appear under `/mnt/NAME` on macOS VZ. Use `--mount books=DIR` and refer to `/mnt/books` in existing prompts. See [mount restrictions](docs/NETWORK.md#read-only-mounts).

## Cell 4.12.0 pilot · 2026-12-20

- Add a [live read-only library](docs/NETWORK.md#read-only-mounts) to a single disposable macOS VZ run. Check it offline with `cell test-egress NAME --library DIR`. Linux continues to use snapshots.
- Confirm `cell erase NAME` by typing the cell name at the prompt. Use `--dry-run` for previews or `--confirm GENERATION` for scripts.

## Cell 4.11.0 pilot · 2026-12-20

- Run both session modes in disposable clones. Collect normal outboxes from guest RAM into encrypted workspace objects. Preserve the legacy export reader.
- Add 1Password and operator-owned file wrapping keys, workspace key migration and generation-confirmed local removal. See [scope and recovery](docs/WORKSPACE-KEYS.md).
- Check effective Lima forwarding, sharing and proxy settings before boot and standby handoff. Use `cell network NAME` to check existing cells and `--repair` for supported changes while stopped.
- Reinstall the guest firewall at startup and restrict new outbound connections to the relay account and its assigned destination.
- Check worker and controller loopback separation at startup. Extend the synthetic worker and Linux host network tests.

Review [network isolation](docs/NETWORK.md) before upgrading existing cells.

## Cell 4.10.0 pilot · 2026-12-20

- List, cache and verify pinned native worker images. Select a worker at creation or switch a stopped cell with one level of rollback.
- Preview and export portable Cell recipes. Configure CPU, RAM, disk and workspace scratch for normal and disposable runs.
- Add live status across cells with VM state, standby time, request counts and relay bytes.

See the [management guide](docs/MANAGEMENT.md) before upgrading. Install between sessions. Existing cells retain their image and resource defaults.

## Cell 4.9.0 pilot · 2026-12-19

- Bound VM teardown and check storage and control channels before reporting success. Preview abandoned clones with `cell gc` and remove confirmed leftovers with `cell gc --apply`.
- Add a per-launch watchdog, standby expiry, a renewable Incognito guest lease and `cell kill NAME` for emergencies. The local Qwen wrapper owns its temporary directory.
- Route hosted sessions through a separate policy-bound broker. Show live relay byte counts and rejected broker operations in `cell inspect`. Tinfoil is unavailable until dynamic discovery can follow the same restrictions.

Exit sessions and stop standby VMs before upgrading. Earlier unmarked clones are left for review. Run the offline checks and synthetic pilots before using sensitive inputs.

## Cell 4.6.1 · 2026-12-19

- Fix Lima rejecting the generated VM name on Incognito startup and standby. Disposable instances now use a separate `cellp-` prefix. Existing named cells keep their original VM names.

Install between sessions with `sudo ./setup-host.sh`. No base rebuild is needed.

## Cell 4.6.0 · 2026-12-19

- Incognito report delivery now keeps only requested plaintext reports. Add `--save-out` to also archive the entire outbox. Normal mode and preexisting exports are unchanged.
- Run Incognito on disposable macOS clones. A fresh clone uses the local base and may need to unpack Purple's cached tools. Prepare it ahead of time with `cell warm purple --incognito`. Standby is single-use and expires after ten minutes.
- Separate boot and SSH timing from isolation and tool checks. Recheck the boot identity and isolation on standby handoff.
- Limit private interactive output to the full-screen UI, suppress terminal title updates and omit the continuation footer. Add `--local-only` to reject any cell configured for hosted inference.
- Scan the synthetic disposable VM before removing it in `cell test-privacy`.

Install between sessions with `sudo ./setup-host.sh`. No new model approval or cell recreation is required.

## Cell 4.5.0 · 2026-12-19

- Save normal work before collecting reports. A missing report or failed shutdown leaves the new checkpoint intact and prevents automatic publication.
- Recover completed chat turns from the authenticated normal trace on handled interruptions or rejected work trees. Keep prior files and refuse exports from chat-only sessions. Incognito has no recovery path.
- Keep Cargo and pytest caches and Cargo build output on disposable guest scratch. Disable Python bytecode writes in the command worker.
- Renew NEAR evidence earlier after throttling. Bound queue waits before submitting a request and distinguish busy, timed out, authorization, connection, receipt and verification failures.
- Add `cell test-inference NAME` for two billable synthetic turns through the guest transport and host verifier. The check uses no saved chat or input files.
- Reject duplicate run targets, including input directories, output directories and workspace names.

Install between sessions with `sudo ./setup-host.sh`. Existing rotation settings remain in place.

## Cell 4.4.1 · 2026-12-19

- Report invalid cell names before credential lookup. A trailing period now has a specific error.
- Show the `1214` and `kimi` shortcuts in `cell models`.

## Cell 4.4.0 · 2026-12-19

- Retire 1017 from active routing. Saved Acme work and private sessions use DeepSeek 1214. The migration preserves original audit rules and leaves files and credentials in place.
- `sudo ./setup-host.sh --follow-near` enrolls an existing 1214 administrator installation in automatic hardware-verified rotation for 1214 and Kimi K3.1 Pro Abliterated. This delegates software approval to NEAR. The host reports accepted deployment measurements.
- A changed cached gateway TLS key can trigger one fresh verification before submission. Transient receipt lookups retry by completion ID. Requests that might already have reached the provider are never replayed by the shim.
- Added a one-minute pause on repeated deployment mismatches in strict mode. Inspect reports receipt and route failures separately.

## Cell 4.3.0 · 2026-12-19

- NEAR sessions renew verified evidence before expiry. Background checks use no inference quota, prompt or API key.
- `cell trust NAME --add` and `--retire NUMBER` let an administrator manage overlapping reviewed deployments. The verifier still requires an exact match for one complete set of pins.
- OpenCode distinguishes an approval issue from a failed hardware check. `cell inspect NAME` reports renewal state, cooldowns and deployment changes. The launcher prints guidance after the terminal is restored.

## Cell 4.2.2 · 2026-12-19

- `cell test-egress NAME` explains how to finish an active session before testing. It leaves the session and its lock intact.
- `cell inspect NAME` can read the earlier 4.1 gateway counters after a launcher update.

## Cell 4.2.1 · 2026-12-19

- AMD KDS rate limits pause inference in the current gateway. Check the countdown with `cell inspect NAME`. Attempts during the pause use no additional request quota.
- Normal sessions save working files and completed turns on clean exit when a failed model request blocks report release. In OpenCode shell mode, `/run/reports` checks requested report sizes without inference.
- NEAR verification now handles variable-length TDX v4 certificate chains with the observed 70-byte zero padding. Hardware verification and deployment approvals still apply.
- `cell inspect NAME` distinguishes quote format errors from unavailable verification data. `./scripts/check-near 1214` checks one model without a prompt or key.
- OpenCode disconnects during response delivery no longer print a relay traceback over the terminal.
- Interactive sessions now notify OpenCode when the guest terminal changes size so it can redraw at the new width.

Install with `sudo ./setup-host.sh` between sessions. No guest or Purple rebuild is needed.

## Cell 4.2.0 · 2026-12-19

- `cell warm NAME` prepares a clean macOS VM for one normal run. The idle VM shuts down after ten minutes.
- `cell run NAME --keep-warm` starts the next clean boot in the background after the current guest shuts down. `cell inspect NAME` shows standby status. `cell stop NAME` cancels it.
- Incognito always starts cold. The Linux VM lifecycle is unchanged.

Install with `sudo ./setup-host.sh` between sessions. No guest or Purple rebuild is needed.

## Cell 4.1.0 · 2026-12-19

- `cell trust NAME --rotate` reviews a changed NEAR deployment, repeats the live check and requires explicit administrator approval. Retired policies verify historical evidence only.
- Interactive terminal input stays raw while exit text returns to the first column. Mouse reporting and pending input are cleared on exit.
- A blocked model call no longer prevents an ordinary interactive file checkpoint. Completed turns remain resumable and failures stay visible in the audit.

Install between sessions with `sudo ./setup-host.sh`. Existing cells and approvals stay in place. No VM or Workbench rebuild is needed.

## Cell 4.0.3 · 2026-12-19

Fix interactive startup when sudo starts the service in the background with a credential, input or report pipe. Cell requests foreground access before changing terminal modes. This prevents the macOS `Interrupted system call` at `tty.setraw`. Install between sessions with `sudo ./setup-host.sh`. No VM or Workbench rebuild is needed.

## Cell 4.0.2 · 2026-12-19

Cell now sets raw input on the interactive terminal before starting Lima. On exit or a handled interruption it restores the terminal settings, disables mouse reporting and clears buffered input. Batch tasks and report pipes stay separate. Install between sessions with `sudo ./setup-host.sh`.

## Cell 4.0.1 · 2026-12-19

Interactive sessions now pass the actual terminal to Lima after reading a credential or directory bundle from a pipe. This addresses an incorrect 80 × 24 window size on macOS. Mouse events could still appear as text. Exit the affected session, run `sudo ./setup-host.sh` and reopen it. No image rebuild is needed.

## Cell 4.0.0 · 2026-12-19

**Update batch commands before upgrading.** `cell run NAME` opens an interactive prompt, including with `--input` and `--release`. Add `--review` for the former built-in directory review. Supply a positional task, `--prompt TEXT` or `--prompt-stdin` for a one-shot task. Custom incognito tasks require stdin. The old interactive shorthand remains available.

**Normal workspaces now resume saved chats by default.** Recent chat text goes to the model even if the input directory changes. Use `--fresh` to start a new saved chat with the same files, `--chat ID` to resume another chat, or `--incognito` to skip workspace state and trace retention. Older files-only traces remain encrypted and do not become chats. The chat view keeps the most recent 4 MiB independently of the full encrypted trace.

Install between sessions with `sudo ./setup-host.sh`. Workspace schema 3 and the Purple image are unchanged. Signed installations need approval of the changed runtime files.

## Cell 3.3.1 · 2026-12-19

`cell stop NAME` can interrupt a live interactive or batch session started with this version. It waits for cleanup and verifies the VM is stopped. Maintenance locks remain exclusive. Interrupted work may be lost. Directory reviews now distinguish interactive and batch mode at launch and show progress without printing guest output during automatic batch release.

## Cell 3.3.0 · 2026-12-19

**Review your input directory before upgrading.** Both modes now include hidden, ignored, untracked, binary and credential-bearing files in `--input`. Limits rise to 100,000 paths and 512 MiB per snapshot. Directory structure checks, isolation, model traffic checks and report release rules still apply. See [input scope](images/purple/BUILD.md#review-a-directory).

Use `cell credential purple --opencode` to explicitly share OpenCode’s saved NEAR key and billing. Cell checks the key against a stored fingerprint at launch. No changes to the Purple image or workspace schema are required.

## Cell 3.2.0 · 2026-12-19

Normal sessions now accept directory snapshots and optional report release. A batch run with input and no task defaults to a source review. Interactive and batch sessions in both modes receive exact guest filenames and constraints in temporary, read-only instructions. The host checks all requested files before publication. Invalid directory options get an actionable error before credential lookup.

Install with `sudo ./setup-host.sh` between sessions. Workspace schema 3 and the Purple image are unchanged. Signed installations still need approval of changed runtime files.

## Cell 3.1.0 · 2026-12-19

The first numbered release following the `cell 3` pilots adds filtered read-only directory input and exact output selection for incognito sessions. See [directory review](images/purple/BUILD.md#review-a-directory) for commands and limits. The persisted Cell schema remains 3.

Update the host between sessions with `sudo ./setup-host.sh`. Existing v3 pilots keep their VM disks, workspace state, provider selection and image pins. Cell stages the updated guest tools on the next launch. This change needs no Ubuntu or Purple rebuild. Signed installations still require approval of changed runtime files.

## Purple 0.2.0 · 2026-12-26

The local preview adds GCC 13, G++, GNU binutils, pkg-config and headers for OpenSSL, SQLite and zlib. The amd64 and arm64 images reproduced offline with OCI index `sha256:ad49a20bb5b272ac40dcb9ecac4ecbf010b0cf6a2dfb8e2e2270b37ebd6d24f3`. The arm64 Lima test linked and ran a C++ program using a C library and a Rust binary with an offline Cargo build script. Native amd64 execution is pending. Existing cells keep their previous pins.

## Purple 0.1.0 · 2026-12-19

The first named preview identifies the existing combined amd64 and arm64 Workbench image. Its OCI index digest is `sha256:c1c223b832ee4087cbea22d2172f59b7d4d79706e2e0ffa596ef21bc09d5f3c8`. The image remains unsigned. Existing Purple cells keep this digest when newer versions are registered.

## Checking a machine

| Command | What it identifies |
| --- | --- |
| `./bin/cell --version` | Release in this checkout |
| `cell --version` | Launcher selected by the shell |
| `cell --version --json` | Release, cell schema, runtime and guest bootstrap hashes, and every registered Purple image |
| `cell inspect purple --json` | Installed launcher version, selected cell's Purple version and exact OCI digest, plus normal status |

The runtime hash covers the file digest map used for local base approval. Extra installed templates can change it. The bootstrap hashes describe what this launcher would stage on a future boot. These are local diagnostics. They do not authenticate an installation, measure a running guest or verify a model.

## Release policy

Bump the Cell version in [cell_release.py](bin/cell_release.py) for each release. Use a patch for fixes, a minor version for compatible features and a major version for incompatible interfaces. Change the persisted schema only when its format changes. Update these notes and run the offline release checks.

Version Purple independently when pinning a reviewed OCI digest. Use patch releases for tool updates, minor releases for new capabilities and major releases for incompatible changes. The [pinning workflow](images/purple/BUILD.md#review-an-update) preserves previous digest associations. Model deployments continue to use their own approvals.

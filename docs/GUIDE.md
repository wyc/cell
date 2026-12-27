# Cell operator guide

[Cell overview and quick start](../README.md) · [CLI reference](CLI.md) · [Release checks](RELEASE.md)

Run shell examples from the repository root. Start with synthetic data and verify your own installation before using sensitive files. The host service account can access multiple cells. Use a host and operators you trust.

- **Install** · [First cell on macOS](#first-cell-on-macos) · [Linux pilot](#linux-vm-pilot) · [Upgrade](#replace-the-installed-launcher)
- **Run** · [Sessions](#run-a-cell) · [Templates](#cell-images) · [Live mounts](#read-a-live-library-on-macos) · [Exports](#export-files)
- **Models** · [Selection](#model-selection) · [Approval](#model-approval) · [Credentials](#shared-near-credentials) · [Costs](#inference-costs)
- **Operate** · [Inspect](#inspect-a-running-cell) · [Stop](#stop-a-session) · [Session recovery](#session-recovery) · [Retention](#choose-what-to-keep)
- **Verify** · [Network isolation](#network-isolation) · [Offline pilots](#offline-pilot-checks) · [Verification](#verification)

**Check your launcher first.** Run `command -v cell` and `cell --version`. This checkout reports `cell 4.32.0-rc.2`. A launcher that only prints `cell 3` predates numbered releases and may lack directory review. See the [release notes](../CHANGELOG.md) and [RC2 qualification and rollback instructions](RELEASE.md). If OpenCode reports `Unrecognized flag: --incognito`, the flag reached the wrong program. The legacy Cell CLI forwards it directly to OpenCode. Stop and [replace the launcher](#replace-the-installed-launcher) or [install a separate pilot](#upgrade-with-a-separate-pilot). Both require a new v3 guest. See [private launch troubleshooting](research/INCOGNITO.md#which-launcher-owns-the-flag).

## Run a cell

Choose a template once. For example, if the Folio tools are [loaded](MANAGEMENT.md#reuse-a-local-build), start a new cell for reading.

```sh
cell template ls
cell template inspect folio
cell run reading -t folio
```

Use one cell per project. `reading` is its name. `folio` chooses the tools. Resume with `cell run reading`. Retrieve files after exit with `cell export reading ./results`. Another project can use the same template with its own files and chat history.

**Already using `cell run folio -w reading`?** Keep that command for your existing history. Creating `reading` starts a separate project. See [existing workspaces](CLI.md#one-name-per-project).

See the [CLI overview](CLI.md) for command groups, run options and full command signatures. At a [Cell prompt](CLI.md#editing-a-cell-prompt), use Left and Right to edit, Ctrl+A and Ctrl+E to jump to either end, and Ctrl+C to cancel.

```sh
cell run purple
cell run purple "Summarize the last review"
cell run purple < task.txt
cell run purple --fresh
cell run purple --incognito
```

At a terminal, `cell run NAME` opens a chat. A positional or piped prompt runs once. Incognito always starts empty and rejects workspace selectors.

**Normal runs resume the last saved chat in that cell.** Recent text, including tool results, goes to the model even if you change `--input`. Use a separate cell for a different project. Use `--fresh` for a new conversation with the same working files, or `--incognito` to skip saved files, chat and model traces.

Use `cell inspect reading` from a second terminal to see what is still starting, whether the last file check passed and what to do after an inference failure. For saved work, `cell workspace recovery reading` checks the stopped workspace and shows its storage usage. See [live status and interrupted saves](CLI.md#live-status-and-interrupted-saves).

### Use the tools without AI

```sh
cell run reading --shell
cell run reading --exec ls -la
cell run reading --incognito --input ./papers --exec ls /input
```

Put Cell options before `--exec`. Everything after it belongs to the program. Use `--shell` for interactive Bash. Both use the isolated worker without starting OpenCode or a model gateway. Neither requests a provider credential. A protected workspace still needs its key.

Normal runs save validated working files and the outbox, even when a program returns a nonzero status. Existing chats stay unchanged. A future AI session in that workspace can read saved files. Incognito opens no saved workspace and discards edits. Terminal output and redirected stdout can still persist on the host. See [worker modes and recovery](CLI.md#working-without-ai).

### Faster startup on macOS

Run `cell system warm purple` before you start work. It boots the VM and checks the Purple tool tree without opening a workspace or loading a model. When ready, the VM stays idle for up to ten minutes and still uses RAM. Cell creates no VM memory snapshot.

```sh
cell system warm purple
cell inspect purple
cell run purple --keep-warm
```

The next compatible run without a live mount automatically uses the prepared boot once. Repeating `cell system warm purple` checks the idle VM and reports the remaining time. It leaves the deadline unchanged. A changed runtime or a boot within five seconds of expiry gets a fresh VM. Add `--keep-warm` to a normal run to prepare another clean boot in the background after a successful exit. The used VM shuts down first. Run `cell stop purple` to cancel preparation or shut down standby early.

A run waits for preparation in progress. Cell checks the boot identity, read-only tools mount, current runtime and guest isolation before handing over any session data. The usual input snapshot, model checks and workspace restore still take time. Linux keeps its per-run VM network namespace.

For [disk-backed projects and services](DEVELOPMENT.md#prepare-a-set-of-service-images-on-macos), preboot with `cell system warm NAME --volume` and repeat the same service selection on launch. The existing disk stays locked until a matching normal session starts. Disk-backed runs cannot use `--keep-warm`.

An empty standby without a disk can serve either mode. For example, to preboot for incognito, run the following commands.

```sh
cell system warm purple --incognito
cell run purple --incognito
```

Standby holds no prompt, credential, history or loaded model. The first run consumes the clone. The guest powers off after ten idle minutes. Cell removes an abandoned clone on `cell stop NAME` or the next launch. Incognito does not accept `--keep-warm`.

Cold-start timing separates Lima startup and SSH from guest checks and tool preparation. VM time includes clone creation. Mounted runs also report mount validation and the combined time, excluding credential prompts, workspace loading and OpenCode startup. Disposable macOS clones use Lima's local management SSH port directly, skipping the vsock probe. A fresh Purple clone may spend additional time installing the cached tool layers. Preboot moves this work ahead of the run. It still consumes RAM while waiting.

To test without inference, run `cell system warm purple && cell test egress purple`. Look for the preboot message and `PASS workspace unmounted`. This consumes the prepared boot.

## Cell images

The [image directory](../images/README.md) contains the shared base, Acme recipe and versioned tool workers. For ebooks, document search, multilingual OCR, TeX, charts and fonts, use the [Folio build guide](../images/folio/README.md). Start with `./scripts/build-folio` from this repository.

With the current launcher installed, use `cell image ls` to see which builds are cached. A new cell can use the base or a specific worker. For example, after building Folio, run

```sh
cell image load .folio-build
cell new folio --image folio --model 1214
cell test egress folio
cell system status --watch
```

See [managing cells](MANAGEMENT.md) for portable TOML recipes, registry pulls, resizing, worker upgrades and rollback. Use `cell config export NAME` to print a recipe without private state.

## Purple Workbench preview

Follow the [Purple build and pilot guide](../images/purple/BUILD.md) to build one multi-architecture worker, test it in Lima, and create a separate Cell pinned to NEAR DeepSeek Flash 1214 Abliterated. The [Workbench overview](../images/purple/README.md) covers offline inputs. The [catalog](../images/purple/CATALOG.md) tracks the larger proposed tool set.

## Model selection

Run `cell model ls` for available routes and `cell model trust NAME --json` to check an existing cell. Pin a model at creation with `cell new NAME --model PROVIDER/MODEL`. See [provider setup](PROVIDERS.md) for NEAR, OpenAI, Anthropic, OpenRouter and compatible endpoints. The strict broker disables Tinfoil because its SDK chooses endpoints dynamically. API providers receive messages and tool results. Normal and incognito sessions using unattested hosted APIs require `--allow-unattested` and a fresh terminal confirmation. To require verified NEAR inference for a saved workspace, use `cell config set reading --trust attested`. This restriction persists through rollback and backup. Only NEAR provides Cell's locked verification.

## Local Qwen

See [single-node setup and testing](LOCAL.md) for the installed Qwen3.8 27B model, a non-admin test with `./scripts/test-local`, and Linux requirements. After provisioning, `cell new pilotqwen --offline` selects a private llama.cpp process on the host. Local sessions need no provider key. They use host-signed records and cannot claim NEAR verification. The NEAR instructions below apply only to NEAR cells.

## Linux VM pilot

For a first install on Ubuntu 24.04 with KVM, run [`./scripts/install-linux`](LOCAL.md#test-on-a-linux-host) as your regular user. It uses sudo for the host install and runs a synthetic VM test without a model key.

Run `./scripts/test-linux-vm` on a Mac with nested virtualization to exercise Linux inside a disposable Ubuntu lab. On an installed Linux host, run `cell system doctor`, `cell image build` and `cell test vm`. Both paths use synthetic inputs and need no inference model or credentials. See the [Linux setup and limits](LOCAL.md#linux-vm-pilot) before starting.

The Mac lab script prints its owner-only log path at startup. You can follow it during the run or review it after teardown. Only the synthetic lab uses this logger.

## How Cell isolates commands

The OpenCode controller and command worker run in [separate Bubblewrap sandboxes](NETWORK.md#where-opencode-runs) inside one VM. They have different Unix identities, PID and network namespaces, home directories and scratch space. A Unix socket carries tool calls and results between them.

| Surface | Command environment |
| --- | --- |
| Identity | Hostname `workspace`, unprivileged `agent`, no procfs or sysfs |
| Files | Read-only `/input`, optional read-only `/mnt/NAME` and batch-only `/history`, writable `/home/agent/work` and `/home/agent/out` |
| Network | Private loopback with no controller, model relay or external route |
| Runtime | No OpenCode installation, configuration, password, session DB, or controller socket mount |

OpenCode uses [permission rules](https://opencode.ai/docs/permissions/) to expose a single [local MCP tool](https://opencode.ai/docs/mcp-servers/), `workspace_shell`. The model can run arbitrary Bash commands in the worker without approval. File reading, editing and search use that tool. Native OpenCode tools, including subagents, are disabled. Commands start in the work directory, with a fresh shell, a 60 second timeout and a 64 KiB output cap. Utilities that require procfs may fail. The controller sees tool results and conversation text and has no task directory mounts. Its own runtime and instructions are read-only.

The controller connects to `local/default` on a separate loopback network. A relay discards client headers and sends model requests to the host over TLS with a per-session certificate and token. The host maps the alias to the approved model. The only accepted tool definition is `workspace_shell`. Model requests may contain data the tool reads. The controller and its adapter remain trusted components of this boundary.

The guest starts without host shares unless you explicitly attach a [read-only library](#read-a-live-library-on-macos). Each `cell data import` saves an authenticated, encrypted copy in one workspace. Before normal work the host verifies the copies and streams them into temporary guest storage. Each staged file has a length and SHA-256 digest. Other files placed in the host input directory are ignored. The staging area uses guest RAM and large sets of inputs can exhaust it. Import filenames, file contents, prompts, notes and earlier sessions can all reveal information. Review them before use.

The marker now stays on the host. This removes the guest-readable tripwire that Acme printed into a transcript. The host still screens known current, rotated and retained markers before credential lookup and after parsing requests. A rejected body stays out of the trace. Literal matching cannot detect arbitrary encodings, paraphrases or split messages.

A shell can still infer Linux, architecture, kernel release, resource limits and signs of virtualization. User input, tool output and the model can reveal additional details. Guest root, kernel compromise, hardware fingerprinting and traffic analysis remain outside this privacy claim.

## Trust, privacy and recovery

See [host checks and recovery](OPERATIONS.md) for the dedicated installer, reviewed launch measurements, base signing, key rotation and backup drill.

```sh
cell model trust acme
cell system doctor --privacy
cell workspace recovery acme
```

The first two commands read local settings. Recovery checks a stopped workspace. Add `--json` for structured output. `cell model trust acme --live` requests a fresh provider report. It sends no prompt or credential and saves no pins.

### Automatic NEAR rotation

Installation leaves provider policies unchanged. On a host with an existing four-pin administrator policy for 1214, close all cells, install the update and review NEAR's model and gateway updates.

```sh
sudo ./setup-host.sh
cell model trust --provider near
```

Approval enables automatic rotation for `1214` and `kimi` and enrolls the five new [NEAR shortcuts](PROVIDERS.md#near-model-compatibility) unless they already have explicit pins. Cell backs up the policy, retains earlier rules for signed history and migrates any remaining 1017 cells to 1214. A resumed chat can send earlier context to the new deployment.

Review the affected models and type `trust near` to approve future software changes on enrolled routes. Press Return to cancel. Hardware evidence, identity, encryption, freshness and response signature checks still apply. This permits previously unseen software and rollbacks to older software. Loaded weights, administration and retention remain unverified. Use exact pins instead if you need to review each release.

`cell model trust` reports `match` for the baseline or `accepted` for another verified deployment covered by automatic rotation. `cell inspect NAME` shows the measurements used for the last successful request. The launcher prints a notice after terminal restoration when the session used a new deployment. Incognito keeps this state in memory. To return a model to exact pins, close all sessions and run `cell model trust NAME --rotate` on a cell configured for that model.

Try Kimi with Acme’s existing key in a disposable session, or create a separate persistent cell with `cell new writing --model kimi`. A Kimi failure never changes the selected model.

```sh
cell model trust --model kimi --live
cell run acme --incognito --model kimi
```

### Test live inference

With the cell stopped, run `cell test inference acme` to check a real JSON reply and a streaming follow-up through the same gateway. To try Kimi, use `cell test inference acme --model kimi`. Each command sends up to two billable requests with synthetic messages. It uses a disposable session, reads no workspace files or chat, and prints no response text. Use `cell test egress acme` separately to check OpenCode and the isolated worker offline.

### Review a changed NEAR deployment

Cell starts a background hardware check ten minutes before the default one-hour evidence expires. Throttling and transient renewal failures can move the next check earlier. A successful refresh needs no approval. It uses no prompt, provider key or request quota. Cell schedules another refresh once the new evidence has served a turn. A long-idle session can still need a fresh check on its next request.

If inference stops, run `cell inspect purple`. The renewal line shows background activity separately from model failures. If AMD KDS throttles renewal, Cell can still use valid evidence. Once it expires, wait out the countdown before retrying. Each live trust check makes separate requests and can also be rate limited.

For `deployment_unapproved`, run `cell model trust purple --live` to see the measured deployment and compare it with your approvals. This samples one deployment. Review changes independently before approving them. A hardware verification failure cannot be fixed by changing approvals.

| After review | Command |
| --- | --- |
| Keep existing approvals during a rollout and add the observed deployment | `cell model trust purple --add` |
| Replace one existing approval with the observed deployment | `cell model trust purple --rotate` |
| List numbered approvals locally | `cell model trust purple` |
| Remove deployment 1 after another approved deployment is live | `cell model trust purple --retire 1` |

Exit all Cell sessions before changing approvals. Changes require administrator access and affect every cell using that model. In exact-pin mode, each deployment must match all four fingerprints together. Press Return to cancel. Resume with `cell run purple`. See [approval and rollback](OPERATIONS.md#model-approval).

If a model call fails in a normal session, a clean exit still saves working files and completed chat turns, including when you requested a report. Failed calls stay in the audit. A saved file alone proves nothing about model verification. Cell reports the session ID for the saved outbox. Use `cell data export purple --session SESSION_ID --deliverables-only` for an encrypted copy without a claim of verified inference.

## Inspect a running cell

From another terminal on the Mac, run `cell inspect acme` or `cell inspect acme --json`. The command reads the VM state and a bounded reply from the live gateway. It uses no model requests, leaves the quota unchanged and works while a session holds the cell lock. A stopped VM has no live report. Install the update between sessions.

Check both version lines after upgrading. The installed launcher can be newer than the guest running your session. A guest version appears once Cell confirms its runtime and kernel module lock. An older session can show `Guest runtime unknown`. Exit normally and reopen to apply the update. A fresh chat alone does not replace a running VM.

The report separates launch checks from live request counts and configured retention. The guest acknowledges startup after workspace checks and command worker initialization. The last verified attestation can expire while idle. A fresh result describes the latest verified evidence from a successful turn or background renewal. Inspect does not recheck the firewall, scan memory or predict whether the next request will succeed.

Failed attempts are grouped by cause. For NEAR, `quote_format` means an unsupported or malformed quote and `attestation_collateral` means the verifier could not fetch hardware verification data. Other attestation failures appear as `attestation`. See [live verification diagnostics](OPERATIONS.md#comparing-deepseek-deployments). Quota refusals are separate. These counters disappear when the gateway exits. The host socket returns no message content, file paths, credentials, session IDs or raw exceptions. Previously saved receipts cannot recover failure categories.

For a failed turn, run `cell inspect NAME` before closing the session. `provider_rejected` means a request rejection and `provider_server` means a server error. `provider_interrupted` means the reply ended early and the request may have been billed. For `request_too_large`, reduce the context. For `response_too_large`, ask for a shorter answer. Older sessions can only report `provider` for these cases.

For [response and receipt failures](OPERATIONS.md#response-and-receipt-failures), the current gateway reports the step that failed. A fresh attestation can coexist with a rejected reply.

## Inference costs

Use `cell run folio --budget 5` to cap estimated inference spending for one launch. All seven NEAR shortcuts have [built-in rates](BILLING.md#reading-estimates). Check `cell inspect folio` for token counts, timing, uncertain charges and provider cooldowns. [Billing and limits](BILLING.md) covers pricing updates and optional shared budgets. Shared budgets retain aggregate spending even in incognito.

## Session quota

The default is 500 model requests per launch. Every model attempt consumes a request, including failed attempts and background calls. The Mac terminal warns at 400 and 500. A quota pause returns a distinct HTTP 429 error. Keep the session open and use a second terminal on the Mac.

```sh
cell system quota acme
cell system quota acme --add 100
```

Retry the interrupted turn after extending. A positive increase applies only to the running gateway. The local approval path allows up to 10,000 requests per session. An administrator policy caps additions at `requests` unless an explicit `max_requests` raises that ceiling. A quota pause alone does not invalidate verified outputs. Failed inference attempts still block locked verification. Exiting incognito discards temporary work.

Install the updated launcher between sessions. Existing v3 guests receive the new runtime on the next boot without a base rebuild. An already running gateway retains its old limit and cannot accept the new command. Run `cell test egress acme` before opening sensitive work.

## Operator workflows

Run `cell` or `cell ls` for a one-time list. Use `cell -i` or `cell --interactive` to open the dashboard. Select a cell with the arrow keys. Enter inspects it, `r` resumes its default workspace, `u` previews a worker upgrade, `g` previews cleanup and `q` quits. Use `cell system status --json` in scripts.

After a normal run, use `cell output ls acme` to find [text reports](CLI.md#output). Empty sessions are skipped. If a newer draft exists, select it with `cell output ls acme --draft` or use the displayed `--session ID` to review the earlier result. Preview a report with `cell output preview acme report.md` or save it with `cell output save acme report.md -o "$HOME/ReviewedReport"`. Folio also previews PDFs and images in a disposable guest. Saving plaintext requires a separate confirmation.

See [upgrade planning and rollback](MANAGEMENT.md#change-a-worker-without-moving-saved-work) and the [native Linux validation procedure](LOCAL.md#native-x86_64-validation).

## Session recovery

### Long jobs

Starting with RC2, normal and incognito sessions, including shell and command runs, can run past 24 hours. Keep the launcher and its watchdog running. An idle terminal counts as supervised, so close unused sessions. Disconnecting SSH can terminate a foreground launcher. A cell's access period controls when you can start sessions.

The [guest runner](../templates/runner.py) arms a 24-hour backup timer during preparation. The [watchdog](../bin/cell_watchdog.py) renews a five-minute lease every 30 seconds. Each successful renewal restarts the backup timer. If supervision stops, the guest requests shutdown when the short lease expires. The backup covers a stalled lease watcher or a launch that never armed its lease. A stopped or suspended guest may delay cleanup.

Run `cell test egress reading` with the cell stopped to check timer renewal in the guest. Look for `PASS guest lease renewed and backup timer rearmed`. A session started with RC1 still has the original 24-hour cutoff even during active work. Exit normally and update between sessions.

### When a session stops unexpectedly

If SSH resets, check the VM state before starting another session. A Lima warning that the host agent is running without its driver can appear while the guest shuts down.

```sh
cell inspect reading
```

If cleanup was unconfirmed, the items in parentheses are checks Cell could not confirm. For example, `gateway socket removal` (RC1 printed `gateway socket absent`) means a control socket may remain. Once you know the session has ended, run `cell stop reading` to check for stale state. Avoid stopping an active session with unsaved work.

For a stopped **normal** session, check the saved state and list the draft using the work session ID printed at launch.

```sh
cell workspace recovery reading
cell output ls reading --draft --session SESSION_ID
```

A recovery message describes what Cell saved. A skipped work checkpoint can leave earlier files alongside newer chat turns. An interrupted outbox may be incomplete. To keep a separate encrypted copy of the draft without chat or traces, run the following before resuming.

```sh
cell data export reading --session SESSION_ID --deliverables-only
```

This package uses a [separate export key](#review-and-release). For a single report, see [reviewing draft output](CLI.md#output). If Cell also flagged an unapproved NEAR deployment, check `cell model trust reading --live` before resuming with `cell run reading`. The trust check does not approve a change.

Incognito has no saved workspace to recover after interruption. See [private work](#private-work) for the conditions for retaining output.

### Upgrades and abandoned VMs

Before upgrading, exit running sessions normally and stop any warm VMs with the existing launcher. Earlier disposable clones lack the ownership record that 4.9 checks before removal. Install between sessions and use the synthetic pilots before trusting the new runtime with sensitive work. Sites enforcing signed base manifests need to review and sign the updated runtime.

```sh
sudo ./setup-host.sh
cell system gc
bash scripts/check-pilots.sh
```

A short-lived watchdog shares the session lock and watches a private control socket. If the launcher disappears, it checks the cell generation and VM identity before recovery. See [long jobs](#long-jobs) for session lease timing. Warm VMs still expire after ten minutes.

`cell system gc` previews abandoned disposable clones. `cell system gc --apply` rechecks ownership under lock and removes only confirmed leftovers. Both skip busy cells, valid standbys, unknown directories and named disks. An unknown result needs review. A missing Lima entry alone cannot establish that storage is gone.

On Linux, the unscoped preview also identifies incomplete disposable clones left outside any registered cell. If Lima reports a missing `lima.yaml`, look for `would quarantine and keep the disk`. Applying the preview moves verified partial clones into private directories under `/opt/cell/archive/incomplete-*`. This keeps the original disk and boot files and uses the same disk space. Review the whole preview first, since `--apply` also removes other confirmed abandoned clones.

## Stop a session

```sh
cell inspect purple
cell stop purple
```

From another terminal, `cell stop` asks the active interactive or batch launcher to exit. It works even if its original terminal has gone away. The command waits up to two minutes for the lock, then checks VM shutdown. A session that has finished its client work can complete verification and checkpointing. Stopping an active client can lose unsaved edits and skip report delivery. For a normal save, exit OpenCode from inside the session.

If the client is stuck, `cell stop purple --force` requests emergency termination. It can lose unsaved edits and pending reports. Cell will keep the named disk and the previous successful checkpoint. A maintenance operation can still return a busy error. Preview deletion with `cell delete NAME --dry-run`.

VM teardown has a shared 30-second budget, including up to 15 seconds for a graceful stop. Lock waits, model shutdown and checkpointing have separate timing. If shutdown is unconfirmed, inspect the cell before retrying. Use `cell security cleanup purple` after a private session to check remaining artifacts.

During a run, `cell inspect purple --json` includes live relay payload byte counts and broker denials when available. The counters reset on the next run. They exclude transport overhead and other host traffic. The broker enforces application rules. Test host networking separately on a disposable pilot.

If an older session left the shell printing mouse movements, press Ctrl+C at the shell prompt and run `reset` in that tab. Use Ctrl+J if Return does not work. Cell 4.0.3 restores terminal input and turns off mouse reporting on normal exit and handled interruptions.

## Network isolation

Run `cell security network purple` to check the effective Lima configuration without booting the VM. If it reports a repairable mismatch, stop the cell and run `cell security network purple --repair`. Then run `cell test egress purple` to exercise the isolated worker with a synthetic model. See [network boundaries and live tests](NETWORK.md).

## Choose what to keep

| Launch | Files at startup | Conversation | Retention |
| --- | --- | --- | --- |
| `cell run pilot` | Saved project files | Resume last saved chat | Working files, chats, outbox and full evidence |
| `cell run pilot --fresh` | Saved project files | Empty, older chats stay available | Same normal retention |
| `cell run pilot --incognito` | Explicit private inputs only | Empty | No saved session or receipts |
| `cell run pilot --incognito --save-out` | Explicit private inputs only | Empty | Encrypted outbox only, after successful verification |
| `cell run pilot --incognito --receipts` | Explicit private inputs only | Empty | Signed verification metadata only |

One cell runs one session at a time. Use separate cells for mutually untrusted clients. Workspaces share a registry, provider credentials and model policy. Each new workspace has its own encryption key. Each run gets a disposable VM, a fresh home and an empty outbox. Workspace labels and chat selectors stay on the host. See [long jobs](#long-jobs) for what happens if the launcher disappears.

### Resume sensitive work

On a cell already configured for local Qwen, use `cell run personal --local-only` to require local inference on each visit.

Save working files in `/home/agent/work` and exit cleanly. Both modes stage output in guest RAM. Normal runs encrypt validated files, imported inputs, the saved chat, model traces and collected outboxes. Signed audit metadata remains readable. A hosted model can receive prior conversation and tool results on resume. Incognito skips the saved workspace entirely.

**Workspace keys** require no setup. Cell wraps a fresh random key for each new workspace using the cell’s key by default. To require 1Password for one existing workspace, close the session and run `cell workspace protect reading`. Choose the account and vault when prompted. Check the result with `cell workspace ls reading`. For cell-wide settings, use `cell security keys status reading`. See the [1Password, file key and erasure guide](WORKSPACE-KEYS.md). Earlier VM disks and snapshots can still contain plaintext output. Migration leaves these intact.

### Projects and chats

Check saved data with `cell workspace recovery acme` while stopped. Normal sessions store encrypted model traces separately from working files and chats. Cell seals the active trace at the next normal AI launch after it reaches 128 MiB. The active segment has a 512 MiB ceiling. Cell retains every segment by default. Run `cell workspace traces acme` to see storage use. Starting a fresh chat shares this history. If chat updates exceed capacity, free space and run `cell workspace chats acme --recover` to recover the latest deferred session. See [workspace limits and recovery](CLI.md) for details.

```sh
cell data import pilot brief.txt < brief.txt
cell run pilot "Read /input/brief.txt and draft /home/agent/work/notes.txt"
cell run pilot --fresh
cell data verify pilot --require-locked
cell export pilot --list
```

On normal exit Cell saves validated files and chat before collecting the outbox. If file validation fails, Cell still tries to save the latest valid outbox as an encrypted draft. Normal outboxes are encrypted on the host under independent session IDs. Home files outside work and out, package installations, client databases and caches are disposable. The command worker uses `/home/agent/.cache` for pytest and, in Purple, Cargo home and build output. These share the guest scratch budget.

The current workspace limit is 512 MiB across files, inputs and saved chats, with 10,000 file and directory entries and 256 MiB per file. AI runs require 4 MiB of free workspace capacity at launch. File saves can use that space. If the files fit but updated chats do not, Cell keeps the files and defers chat recovery. Use `--shell` to free space even when that reserve is unavailable. Only regular data files and directories can be checkpointed. Hidden paths, links, executables, startup files and some configuration names cause rejection. All restored content remains untrusted. A fresh chat can see what older chats left in working files.

**Switch conversations inside OpenCode.** Run `cell run reading` to open the last saved conversation. Press Ctrl+X then L to search the workspace's session list. Start another chat with `/new`. You can work in multiple threads during one run. They share workspace files. The chat with the last completed turn opens next time. Opening a chat without sending a message leaves that order unchanged.

Normal interactive launches import the workspace’s saved dialogue into a disposable OpenCode database. Use a trusted terminal. Titles and messages are visible on screen. Cell keeps generated titles in the encrypted workspace and labels older untitled conversations by number. Renaming or removing an entry only in the disposable UI does not change the stored copy. For a run without importing earlier chats, use `--fresh`. Its new conversations are saved. Incognito skips both import and saving.

For scripts and offline maintenance, `cell workspace chats pilot` lists conversations with stable numbers. `--chat 3` or a full chat ID still selects the opening conversation. `--ids` lists full IDs.

**Read a saved chat locally.** With the cell idle, use `cell workspace chats reading --view`. Append a chat number or full ID to read an older conversation. This opens a read-only terminal view of the saved user and assistant messages without starting a VM or sending a prompt. The viewer omits tool output and filters control characters. Anyone who can see or record the terminal can see this view.

Use `p` for older messages and `n` for newer ones. Press Enter to close. The installed viewer requires a single interactive terminal. It refuses redirected streams, detected sudo I/O recording and failed sudo policy checks. Clearing the screen cannot remove terminal logs, scrollback or recordings. View sensitive content only in a trusted terminal.

**What OpenCode sees.** Each chat gets a new temporary OpenCode ID and up to 128 recent user and assistant messages marked `[Saved]`. The controller imports plain dialogue without tool results, attachments, actions or prior permissions. It checks the session list and reads back every imported dialogue before opening the interface. Verification failure stops launch. The combined import is limited to 32 MiB. Larger histories can take longer because each chat requires an import and a readback. The command worker has no access to this database or the interactive transcript bundle.

**Delete one saved chat.** Run `cell workspace chats reading --delete 3` with the workspace idle. A full chat ID also works. Confirm the displayed chat number. The next run resumes the most recently saved remaining chat. Existing chat numbers stay unchanged. Cell removes the saved conversation from this workspace and prunes its unreferenced objects. Files, outboxes, signed records, encrypted model traces and copies in other conversations remain. A snapshot rollback or an older backup can restore the chat.

**After an interruption**, start the workspace again or run the following while the cell is idle. Listing chats can finish recovery locally without starting a VM.

```sh
cell workspace chats reading
```

Cell associates completed turns with their workspace conversations in the authenticated encrypted trace. Automatic recovery checks this trace and restores each thread once. To recover as separate conversations instead, run `cell workspace chats reading --recover` before the next launch or listing. Incomplete replies are skipped. Conflicting audit records stop recovery. Both interactive modes suppress OpenCode's title updates and final session banner.

During normal sessions, Cell checks the work directory and outbox independently about every 20 seconds. It transfers each changed tree, validates it and encrypts changed files under the workspace key. Recovery uses the most recent successful checkpoint of each tree. Files edited since then can be lost. A changing, oversized or unsupported tree can skip multiple checks. Exit normally to save the latest edits. Incognito skips this feature.

**Interrupted reports stay private.** Look for a `draft` session in `cell workspace ls reading --verbose`. To export it explicitly, run `cell data export reading --session SESSION_ID --deliverables-only`. The package uses the separate local export key. A draft may be incomplete and is never released automatically as plaintext. Sessions marked `chat only` have no outbox.

**What resumes.** For each active chat, Cell saves the latest verified tool-capable exchange, falling back to the latest conversation request. The view retains recent entries up to 4 MiB, with tool results limited to 8,192 characters each. Model context can omit earlier turns after compaction. The gateway strips the temporary session ID and imported dialogue copies, then supplies up to 48 KiB of recent history from the active chat as untrusted context. One-shot batch runs keep using a single selected chat and can read its history at `/history`. Working files remain shared across chats, so use separate workspaces for unrelated projects.

### Read a live library on macOS

For repeat use, run `cell image prepare folio` once with the cell stopped. This optional [stopped template](MANAGEMENT.md#prepared-worker-templates-on-macos) avoids reinstalling the worker on matching cold launches. Templates prepared with 4.27 start the full worker check during boot. Older templates keep checking after SSH until rebuilt. Each mounted run still boots its own disposable VM.

Cell checks the directory on each launch. On macOS, Cell reads file metadata and effective access in batches for larger directories, cross-checks the entries against the directory listing and uses individual checks if required attributes are unavailable. Mounts remain session-only.

For a collection too large for a RAM snapshot, point a disposable VM at a published folder. For the reading project, run

```sh
books="$HOME/Books"
cell test egress reading --mount books="$books"
cell run reading -m books="$books"
```

This opens a prompt with `/mnt/books` in the command worker. No catalog import or full copy is needed. Supply each mount again on later runs. The same flag works with any Cell image on macOS.

Use `-m [NAME=]DIR[:ro]` or `--mount [NAME=]DIR[:ro]`. The last directory component supplies the default name. For example, `-m ~/Books` creates `/mnt/Books`. To attach multiple directories, give each a distinct name and keep their host paths separate.

```sh
cell run reading -m books="$HOME/Books" -m papers="$HOME/Papers" --fresh
cell run purple -m project=. "Describe the layout of /mnt/project."
```

Live mounts are read-only. To edit a private copy instead, use an [editable snapshot](DEVELOPMENT.md#edit-a-project). Live mounts can accompany a separate `--input` snapshot. Keep outputs outside every mount. Trees containing symlinks or special files fail the live mount check. Use `--input` for smaller trees where skipping those entries is appropriate.

**Choose a folder whose entire contents you are comfortable sharing.** Files added during a run can become visible. The model can receive excerpts, and normal chats and traces can retain them. Even in incognito, the host path can appear in command history, system logs and temporary Lima settings. Use `--input` for a fixed snapshot. See [mount requirements and limits](NETWORK.md#read-only-mounts).

### Directory reviews

`--input` takes a read-only snapshot at `/input`. It includes hidden, ignored and untracked regular files, Git metadata, dependencies, binaries and local secrets. The agent can send anything it reads to the model. See [directory limits](../images/purple/BUILD.md#review-a-directory).

```sh
cell run purple --input "$HOME/project"
```

Ask the agent to write deliverables under `/home/agent/out`. For a one-shot architecture and test coverage review, add `--review`. For your own task use `--prompt-stdin < task.txt`. Close the session before exporting. Normal runs save an encrypted outbox.

### Export files

```sh
cell export purple --list
cell export purple ./results
cell export purple report.md ./review.md
cell export purple charts/ ./figures/
```

The examples copy the full outbox, one file or the contents of one directory. Choose a new destination under an existing, trusted parent. Keep it outside projects, live mounts and watched folders. Cell refuses existing destinations and links in the destination path. On macOS use `/private/tmp` instead of the symlink `/tmp`.

The latest recorded outbox must be complete and contain files. Select an earlier completed session with `--session ID`. For interrupted drafts use `cell output ls purple --draft`. For a separate encrypted package use `cell data export purple --deliverables-only`.

**Exported data is untrusted.** Cell copies bytes and names, including hidden files and configuration. It checks structure, links, collisions and quotas without filtering by extension. It creates private directories (0700) and non-executable files (0600), applies quarantine on macOS and never opens the results. Editors, Git and shell integrations may act on files even without execute permission. Type `export` to confirm once, or use `--yes` only for trusted automation. A hard kill can leave a private staging directory beside the destination.

**Migration.** Replace `run --output DIR --release FILE` with a run followed by `cell export NAME FILE DEST`. For a file, `DEST` includes the new filename. Sessions never export outbox files to plaintext automatically. Terminal output may still be captured.

### Private work

```sh
cell run pilot --incognito
cell run pilot --incognito --prompt-stdin < task.txt
cell run purple --incognito --input "$HOME/project" --save-out --prompt-stdin < task.txt
cell export purple --private SESSION_ID ./private-results
cell data bundle brief.txt < task.txt | cell run pilot --incognito --bundle-stdin --save-out
cell data bundle --interactive brief.txt | cell run pilot --incognito -i --bundle-stdin
cell run pilot --incognito --receipts
cell data verify pilot --receipts RUN_ID --require-locked
cell data show /path/printed/by/cell/private-RUN_ID.db.enc --review
```

Incognito discards the outbox by default. `--save-out` keeps the entire outbox in a separate encrypted package after successful verification. Use the printed ID with `cell export NAME --private ID --list` or `cell export NAME --private ID [SOURCE] DEST`. The package uses the local export key, independently of workspace protection. See [Incognito privacy](INCOGNITO-PRIVACY.md).

Private batch prompts must arrive on stdin. Never put a private task on the command line. Use a pipe from a trusted source to avoid creating a prompt file. The bundle helper reads files as the operator and writes a framed stream to a pipe. Interactive bundles require a controlling terminal and still need a live sudo and TTY check. The old `--ephemeral` flag and `cell-incognito pilot` select private mode. Failed verification, interrupted collection or failed encryption produces no recoverable private export. There is no restart-to-export path. An agent can copy sensitive content into a deliverable. Review everything before sharing it.

For data that must stay on this host, use a cell configured for local Qwen and add `--local-only`, for example `cell run personal --incognito --local-only`. This rejects hosted inference and model overrides. It never reconfigures the cell. The interactive adapter forwards the private full-screen UI and suppresses the exit summary and terminal title updates. Terminal recording and redirected batch output can still capture content.

The application is designed to avoid persistent plaintext writes of private session content. Private runs bypass workspace imports, chats, normal audit traces and disk outboxes. The guest checks swap and crash handling, stages inputs, work and private output on a bounded nonswappable tmpfs (2 GiB by default), and gives home, temporary files and shared memory 512 MiB each. The gateway keeps private attestation caches in memory. The host assembles an opted-in package in memory and writes ciphertext. Explicit release or extraction writes plaintext. It requires a clean run before release. NEAR also requires valid provider receipts.

By default, a NEAR cell checks each provider receipt in memory and discards it. It creates no run directory or audit trail for the private session. After exit there is no way to audit the run. Choose `--receipts` before launch for later verification. It can be combined with `--save-out`. Only this explicit receipt option retains signed attempt status, timing, model identity, policy and provider evidence, cryptographic digests and opaque IDs. These can permit correlation. Verification covers recorded model events. It cannot prove what a prompt said or whether an answer is correct. An idle interactive launch can end without a model receipt. The implementation does not guarantee that plaintext can never reach physical media. Original source files, explicit extraction, terminal scrollback, external logging, host paging, sleep images, VM suspension, diagnostics, backups, administrator access and provider retention need separate controls.

After an incognito session, `cell security cleanup NAME` checks for a leftover disposable VM, stopped state, the gateway control socket, receipt and export counts, and plaintext OpenCode session ID patterns on the named VM disk and in its Lima logs. The removed clone is unavailable for this scan. It needs no pasted ID, prints no matches and deletes nothing. Counts and matches can include older runs. Missing patterns cannot prove erasure or rule out other retained content.

Existing receipts survive an upgrade. With the cell stopped, use `cell security receipts pilot` to count stored runs. Add `--run RUN_ID` to delete one run or `--all` to delete every private receipt directory for that cell. This permanently removes local verification history. Workspaces, keys and encrypted exports are separate. The command recognizes an older gateway’s leftover `state/ready` marker only when it contains the expected process ID and nonce. It checks all selected directories before deletion and refuses symlinks or unexpected files.

## Replace the installed launcher

From the Cell source directory, run the following to replace the default CLI, installed helpers and service sudo rule in place. Export any needed legacy work before switching. The installer leaves existing guest disks, keys and cell directories in place. It creates no fallback launcher.

```sh
sudo ./setup-host.sh
/usr/local/bin/cell --version
```

Setup checks the installed version against this checkout. An update shows the previous and new versions. Reinstalling the same version prints one line unless a follow-up step applies. Setup can flag legacy cells or a missing base readiness marker without booting a VM. Use `cell system doctor` for a separate readiness check.

A v1 guest cannot run private sessions. Its name remains reserved while its files and VM exist.

## First cell on macOS

Use an unused name. With the default model, you can create workspaces and import synthetic files before configuring a provider.

```sh
cell new pilot
cell run pilot --incognito
```

The first `cell new` uses Lima's cached Ubuntu image or downloads it, installs the runtime, then restarts the VM to check the firewall and run an offline OpenCode test. Allow several minutes and an internet connection. Later cells clone the verified, stopped base without installing packages. Defaults are 4 virtual CPUs, 8 GiB of memory, a 64 GiB virtual disk, 30 days of access and saved files and chat history.

If verification fails, the name stays available. Repeating `cell new pilot` retries verification on the recorded, stopped build VM when the provisioning files are unchanged. An incomplete install or changed provisioning files require a new build. Only a successful check publishes the base.

`cell system doctor` checks local prerequisites without building anything. Use `cell image build` to prepare the image early or `cell image build --refresh` to rebuild a stopped base that fails the readiness check. The egress test uses a local model catalog with inference disabled.

The first interactive launch offers [one-time NEAR approval](#model-approval) and a choice of linking OpenCode’s saved NEAR key or entering a separate key. An existing cell only needs `cell run pilot` or `cell run pilot --incognito` after a launcher update. Run `cell-egress-test pilot` for a separate, local diagnostic without provider setup.

## Upgrade with a separate pilot

For a side-by-side installation, create fresh cells. Avoid carrying old agent histories or environment reports into the new workspace. Preserve old exports and keys together in protected storage. The installer replaces wrappers, the service sudo rule and installed code. It removes the old general PF command grant from that rule. It does not reload PF, change any existing PF configuration, migrate VM disks or delete old plaintext temporary files. Review old service permissions, backups and any remaining v1 processes separately.

For a parallel pilot, choose a distinct service account, root and bin directory. The sudoers file must also be distinct for a parallel install. Use the pilot bin directory explicitly. Example from this directory on a Mac with Lima 2.2.1, Node 24.22.1+ and Python 3.12+ with SQLite serialization support.

```sh
sudo ./setup-host.sh --user cellpilot --root /opt/cellpilot --bin-dir /opt/cellpilot/bin-public
export PATH="/opt/cellpilot/bin-public:$PATH"
command -v cell
cell --version
```

Follow the [first cell](#first-cell-on-macos) steps with the pilot launcher.

### Rebuilding the model bundles

The installer uses the included `model/wire.mjs`, `model/dcap.bundle.js` and `model/near.bundle.mjs`. These build from this directory with the pinned [model dependencies](../model/package-lock.json). No sibling checkout or OpenCode plugin installation is required. The guest image and host Python environment still need their own dependencies.

```sh
npm --prefix model ci --ignore-scripts
npm --prefix model run check
npm --prefix model test
```

Run `node --test tests/near-transport.test.mjs` with OpenSSL available to check receipt lookup on loopback with temporary certificates. Run `CELL_FRAME_BENCH=1 node --test tests/near-frames.test.mjs` to time decoding 4,096 synthetic frames. Neither test needs a provider account.

After an intentional change to verifier sources or pinned versions, run `npm --prefix model run build`, inspect all three generated files, then repeat the checks. The [research manifest](research/README.md#keeping-this-current) records which upstream sources were reviewed.

### Model approval

New cells on macOS and Linux default to NEAR DeepSeek V4.1 Flash 1214 Abliterated. Existing cells keep their saved model. Use `cell new NAME --offline` to choose a staged local Qwen model. Cell can set up NEAR at first interactive launch on a new installation. The host needs Node.js 24.22.1 or newer for the dstack verifier. No policy file or credential export is required.

1. Cell checks NEAR production attestation before starting the VM. The host contacts NEAR and the hardware verification services without sending a key, a prompt or workspace files.
2. Review the model and gateway fingerprints. Typing `trust` approves those exact builds for this Cell installation. Return cancels. This is **trust on first use**. Hardware verification binds the fingerprints to the running workloads. It supplies no independent review of the software. If you require that review, cancel and use an administrator policy.
3. If the host has OpenCode on PATH and the cell has no key, type `y` to link its saved NEAR key, press Return to save a separate key with hidden manual entry or type `q` to cancel. The operator wrapper runs [OpenCode's provider-specific export](https://opencode.ai/docs/cli/commands/#auth) for `nearai` only after consent. It passes a single key to Cell over a pipe. If the export is missing or ambiguous, use a separate key.

A link shares billing and spending limits with your host OpenCode account. Cell keeps the executable path and a key fingerprint. It fetches the key at each launch. The link belongs to the cell and persists across workspaces and incognito runs. OpenCode’s own storage stays unchanged.

For separate billing, enter a dedicated key. Manual entry stores that key as unencrypted JSON with mode `0600` in `keys/NAME.provider.json`, even during incognito setup. Existing separate credentials and 1Password bindings are preserved.

#### Shared NEAR credentials

Run `cell model auth near` once to share billing for all existing and future NEAR cells on this installation that have no override. This includes incognito runs. Configuring a key does not approve a deployment. Choose one storage option.

| Command | Storage |
| --- | --- |
| `cell model auth near` | Hidden entry. The service stores plaintext in `/opt/cell/keys/_near.provider.json` with mode `0600`. |
| `cell model auth near --opencode` | Link the operator's saved OpenCode NEAR key on this host. |
| `cell model auth near --onepassword` | Choose an existing API Credential item in 1Password. Use its concealed credential field for the NEAR key. |

The linked options fetch the key at launch and check it against a saved fingerprint. Run `cell model auth ls` to see configured sources without retrieving external keys. A cell's own key takes precedence. A missing or mismatched link blocks launch. Local Qwen and other providers ignore this default.

To rotate the default, repeat the original command for a local key or OpenCode. If you changed the key in the linked 1Password item, run `cell model auth near --rebind` after reviewing the change. New sessions pick up the change. Active sessions keep their original key.

To give one stopped cell separate billing, use `cell model auth near --cell purple`. The older `cell model auth purple` form still works. For a cell literally named `near`, use `cell model auth near --cell near`. Deleting a cell leaves the shared key in place.

#### Share OpenCode’s default NEAR key

```sh
cell model auth purple --opencode
```

This explicitly opts Purple into shared billing. It works even if another cell uses the same key. The operator checks OpenCode’s single saved NEAR credential, pins the executable path and key fingerprint, then checks the launch handoff locally. This does not boot a VM or test provider access. The service stores a fingerprint. The operator fetches the key at each launch and hands it to the service in memory. The guest receives no provider key. OpenCode’s own credential storage is unchanged.

A missing or changed key stops the launch. After reviewing an intentional rotation, run the same command to approve the new key. This option refuses to replace a separate credential or a 1Password binding.

#### Optional 1Password storage

For a cell using the same NEAR key as OpenCode, the `credential` command supports `--onepassword` with `--account` (sign-in address or account ID) and `--vault` (name or ID). Close the cell first. This requires the 1Password desktop app and CLI integration on the operator's Mac.

Cell checks that the OpenCode key matches the saved credential before creating a concealed API Credential named `Cell NEAR - NAME`. It reuses an exact match and refuses ambiguous or mismatched items. After reading the key back and checking it again, Cell replaces its JSON key with a SHA-256 fingerprint. OpenCode keeps its original copy. This does not erase historical backups.

The operator keeps only account, vault and item references under `~/.config/cell/1password/`. Each launch reads the concealed field using the operator's 1Password CLI and passes the key through a pipe to the host service. The guest gets no vault access. A locked vault may require desktop approval, including for batch runs. Missing or changed credentials block startup. The service can still see the key in memory while running.

Local approval pins the measured build. Automatic rotation requires explicit administrator enrollment. One-shot tasks do not prompt for setup. Complete setup with an interactive launch first.

#### Administrator policy

A root-owned `policy.json` in the installation root (default `/opt/cell`) takes precedence over local approval. A missing entry or invalid policy blocks that model. Custom models require this policy. For pinned 1214 use one complete [verified deployment](OPERATIONS.md#model-approval) per row. Replace the placeholders with approved lowercase SHA-256 digests.

```json
{
  "deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated": {
    "compose": ["REVIEWED_MODEL_COMPOSE_SHA256"],
    "gateway": ["REVIEWED_GATEWAY_COMPOSE_SHA256"],
    "deployments": [{
      "compose": "REVIEWED_MODEL_COMPOSE_SHA256",
      "gateway": "REVIEWED_GATEWAY_COMPOSE_SHA256",
      "modelLaunch": "REVIEWED_MODEL_LAUNCH_SHA256",
      "gatewayLaunch": "REVIEWED_GATEWAY_LAUNCH_SHA256"
    }],
    "ttl": 3600000,
    "requests": 500
  }
}
```

You may omit `ttl` and `requests` to use the defaults shown above. The TTL is milliseconds, bounded between one minute and twelve hours. The request quota resets at session start. Use a separate provider key with provider-side spending controls per engagement. The verifier accepts historical 100-request records under the new default when all other policy fields match. Other policy changes can invalidate the prior generation's audit comparison. Export and close the old generation first.

```sh
cell system doctor
cell data import pilot brief.md < brief.md
cell run pilot "Write a short summary to /home/agent/out/summary.md"
cell data verify pilot --require-locked
cell data export pilot
cell data export pilot --deliverables-only
```

To replace the key, run `cell model auth pilot` for hidden entry. For automation, `cell model auth pilot < export.json` accepts a single-entry JSON array with the secret at `[0].value.key`. Ordinary imports reject duplicate keys. Only explicit `--opencode` bindings permit sharing. The guest never receives the key.

The network route supports text chat, streaming and client-side function tools. Direct package installs from registries, Git fetches, remote media and provider-hosted tools are unavailable. Existing allowlists have no effect. Acquire and review required dependencies outside the workspace and import them as files. `cell allow` rejects new routes.

For normal work the CLI prints a session ID before launch. `cell workspace ls pilot` lists retained session IDs. `cell data export pilot` selects the newest completed outbox with files in the default workspace. Empty outboxes and chat-only checkpoints are skipped. If a newer delivery is interrupted, pending or unconfirmed, select the earlier session explicitly. Use `--session ID` for an earlier one and `--workspace LABEL` for a named project. Named packages use opaque filename prefixes. If no outbox contains files, previous exports remain in place. Evidence includes the selected workspace’s full audit history, including earlier conversations and failed attempts. The signed summary identifies the selected outbox.

### Review and release

```sh
root=/opt/cellpilot
evidence="$root/cells/pilot/export/export.db.enc"
delivery="$root/cells/pilot/export/deliverables.db.enc"
cell data show "$evidence" --verify --audit-pub "$root/keys/pilot.audit.pub"
cell data show "$delivery" --review
cell data show "$delivery" --cat summary.md
cell data show "$delivery" --extract summary.md --dest ./pilot-review
```

Treat every file as untrusted. The read-only review worker verifies hashes, classifies paths and inspects bytes without rendering or executing content. Use `--review --json` for structured output. `--cat` displays text with terminal control characters filtered. Every extraction first repeats review in a separate sandbox with no destination access, then uses a worker limited to the extraction directory for writes.

Bulk extraction admits ordinary directories and UTF-8 `.txt`, `.md` and `.log` candidates up to 8 MiB. It skips hidden or instruction paths, executables, binary and active-content indicators. A text classification cannot rule out malicious instructions, links or markup. Review as inert text and keep extracted files out of trusted projects. For a held regular file that you have separately assessed, use `cell data show "$delivery" --extract report.pdf --approve-sha256 DIGEST --dest ./pilot-review` with the exact reviewed digest. This releases only the selected file with mode 0600. Blocked paths, links and special files remain unavailable. The old bulk override and sandbox bypass have been removed.

The per-cell export key is `$root/keys/pilot.key`. Operator access uses named ACLs. A copied package needs an explicit `--key`. Keep an independent copy of the trusted audit public key and signed checkpoint if rollback by the host is in scope. `show --verify` checks file hashes. Adding `--audit-pub` checks the signed evidence summary. `cell data verify` checks the local chain, trace links, policy and provider receipts against the current host checkpoint. A host administrator who can replace the entire trust store remains trusted.

The evidence package contains private model inputs, outputs and network metadata. Keep it private. The separate deliverables package contains files and package metadata only. Review and release selected ordinary files. A separate deliverables export makes no attestation claim and remains available when a failed request prevents a locked evidence export. A cap that would drop signed records rejects the export. The live guest transfer accepts a single bounded POSIX path record per file or directory for long and Unicode names. Other archive extensions, hard links, special files and unsafe names are rejected. Symbolic links remain metadata only. Use a new destination directory. Existing files require explicit force. The debug packer creates plaintext and is for disposable test data only.

For legacy ciphertext use `cell data show FILE --legacy --key PATH` with a trusted package. CBC has no authentication tag. For a running legacy VM use `cell data export NAME --deliverables-only` before migration. Old VM configurations are never sourced as shell code. Keep the previous installation to export older generations. Create a fresh v3 cell for new work. There is no automatic migration.

### Retention

- The default 30-day expiry blocks new work. It does not delete data. Use `cell config renew pilot --days 7` for a deliberate extension.
- `cell security rotate pilot` changes the input marker and retains previous markers for detection. Re-import a fresh provider credential to replace one and revoke the old one at the provider.
- Cell blocks snapshots and rollback when a workspace has an [encrypted disk](DEVELOPMENT.md#encrypted-workspace-disk). For cells without one, `cell system snapshot pilot` clones a stopped guest. `cell system rollback pilot` restores the snapshot and keeps the earlier disk as a fallback. Inputs, working files, chat selections and selectable outboxes roll back with the snapshot. Later workspaces remain registered and return to empty state. Audit evidence, private receipts, exported packages and keys remain outside rollback. Repeat `cell system rollback pilot` after interruption to finish a pending switch. Other state changes are blocked until completion. A failed staging clone can leave an unused restore VM. Only one snapshot and one prior disk are supported.
- `cell delete pilot` asks you to type `pilot` once and removes the stopped generation without an archive. Use `cell delete pilot --dry-run` for a preview. Review [the deletion limits](WORKSPACE-KEYS.md#deletion) before confirming.
- `cell delete pilot --archive` requires interactive confirmation. Export first. It deletes managed disks, local provider and signing secrets, and moves the remaining evidence, inputs and review keys to an archive. `cell system purge FULL_ARCHIVE_NAME` requires a second explicit confirmation. Keep backup retention and provider revocation separate. Filesystem deletion is not cryptographic erasure.
- Previously generated `/private/tmp/cell-show.*/export.db` files may contain plaintext. Review ownership and active use before removing any stale copies. The new reader never writes a decrypted database to disk.

## Offline pilot checks

After installation, run `bash scripts/check-pilots.sh` from this repo. It creates two one-day pilots from the verified base and runs the checks below. A missing base still triggers first-time setup. The script deletes both pilots without an archive on exit, including after a failed check. Use `bash scripts/check-pilots.sh --keep-pilots` to retain them for review.

The [worker pilot](../tests/worker_pilot.py) also measures elapsed time to the first synthetic output and the remaining time through cleanup. On macOS it checks that the second run actually consumed the preboot. A separate check saves a file on exit code 23, writes a different file at the same path in Incognito and verifies the original after reopening. It reopens the second pilot by name alone, using the same default workspace each time. These timings exclude inference.

To repeat an individual check, use the pilot names from a run with `--keep-pilots`.

| Command | Passing result |
| --- | --- |
| `cell test privacy pilot-a` | The actual OpenCode client and worker process a synthetic prompt, input, work file, outbox file, tool result and reply. The guest unmounts and shuts down. |
| `cell test privacy pilot-a --interrupt` | The worker confirms the writes. The local model holds the turn open while Cell force-stops the VM before normal cleanup. |
| `cell test network pilot-a` | The Mac profile admits two required TCP listeners and blocks unrelated TCP and UDP. The same relay reaches a temporary listener on one boot and fails when the host removes its permission on a second boot. |
| `cell test isolation pilot-a pilot-b` | Both VMs, local gateways and workers run together. Each accepts its own token and certificate and rejects the other pair. Each tool sees its own inputs, writes its own outputs and returns its own marker. |

Start with stopped v3 cells. The forced interruption, network and concurrent tests require names beginning with `pilot` and no saved provider credential. Choose disposable cells because a force-stop can damage guest disk state. The tests use temporary gateway credentials and a synthetic model. They do not contact NEAR or test provider billing.

Both privacy cases compare the cell storage tree and scan the stopped disposable VM disk before deletion plus new or changed regular files under its Lima directory, Cell logs and service temporary directory. They look for a random per-run marker in raw bytes, UTF-16LE and base64. A pass covers the scanned files and encodings. Deleted blocks, snapshots, host swap, terminal history, crash reports and provider storage remain outside the scan.

The network test keeps the guest firewall enabled. The Mac listens on the chosen port from before startup through shutdown and checks a random challenge on the allowed boot. This tests the relay route only. Other VM interfaces, other destinations and other host processes need separate evidence.

## Verification

On macOS, `/opt/cell/venv/bin/python -IB tests/terminal_smoke.py` tests the interactive credential, directory and report handoffs with real sudo terminals. Run as your usual account. It requires sudo to allow execution as the same user without a password. It uses synthetic data and starts no VM.

Run `./scripts/qualify-release` for a JSON report or `bash scripts/check-release.sh` for verbose offline checks. Both include file boundary checks and simulated outages. See [release qualification](RELEASE.md) for the opt-in VM and inference checks, including template selection and both file and directory exports on every pilot. Individual checks follow.

Use Python 3.12+ with cryptography and h11 for these checks. The host runtime needs cryptography and the Ubuntu base installs python3-h11. The macOS checks require permission to start a sandbox. The following smoke tests use synthetic data without a provider or a real VM.

```sh
py=/opt/cell/venv/bin/python
"$py" -m unittest discover -s tests
npm --prefix model test
"$py" -B -I tests/gateway_smoke.py
"$py" -B -I tests/memory_smoke.py
"$py" -B -I tests/quota_smoke.py
"$py" -B -I tests/diagnostics_smoke.py
"$py" -B -I tests/pilot_flow_smoke.py
"$py" -B -I tests/network_smoke.py
"$py" -B -I tests/control_smoke.py
"$py" -B -I tests/worker_smoke.py
"$py" -B -I tests/reader_smoke.py
"$py" -B -I tests/export_smoke.py
```

The pilot flow smoke test simulates guest operations with real loopback gateways, transfer frames, locking and storage scans. Only the installed pilot checks boot VMs. The memory smoke test runs a temporary local gateway with a synthetic worker and checks default discard, failed verification and opt-in receipts. The controller smoke test uses a local OpenCode 2.4.3 executable at `~/.opencode/bin/opencode` and a synthetic model. Building the base runs the isolated launcher, checks visible accounts, processes, mounts, networking, privileges and kernel identifiers, and requires the pinned OpenCode client to return a random marker from a synthetic local chat response without contacting a provider. Each session repeats the core checks before work begins. `cell-egress-test` uses the same launcher with an empty input directory.

The worker smoke test exercises shutdown after a successful command, a controller failure and an interruption during a command. It uses a local child process. Run `cell test egress NAME` in the updated guest to check the actual isolation and unmount. Look for `PASS workspace unmounted` and a successful command exit.

Before using client data, complete these live checks in two disposable pilots.

1. Repeat Acme’s inventory using synthetic names and files. Confirm the agent sees only the expected view above, with no operator identity, VM name, other workspaces, marker, private IP or proxy credential. Check the configured ports, host user-mode networking, guest privileges and session lifecycle. Confirm enforcement independently of guest nftables from boot to shutdown. The host profile depends on Lima's process topology. A profile parse or a DNS failure is insufficient evidence.
2. Confirm that the two gateways reject crossed credentials. The offline `tests/gateway_smoke.py` uses paired sockets, real TLS and synthetic completions. Confirm isolation after simultaneous startup, a restart and a failed gateway.
3. Verify the client uses `local/default` and the audit records the approved model. Test a cold and a warm inference with approved measurements and a disposable key. Check streaming, tool calls, failure receipts, budget, latency and the service-to-operator ACL handoff. The agent receives stream frames only after the whole response verifies.
4. Run the live smoke test below on a **separate synthetic pilot**. It creates two named workspaces and makes billable model requests. Check the interactive bundle path separately. Inspect held files, rejected digests and independent keys with the macOS review profiles.
5. Repeat discard and encrypted release with cancellation, forced process exit, quota exhaustion, failed attestation and restart. Inspect process arguments, guest disks, logs, host temporary paths, crash reports, snapshots and backups for distinct synthetic markers and encodings. Check decrypted retained artifacts, paging, sleep, diagnostics, sudo policy and terminal recording. Review the write paths independently. The smoke test alone cannot establish physical-media privacy.

```sh
CELL_PILOT_BIN=/opt/cellpilot/bin-public/cell CELL_PILOT_NAME=pilotchat "$py" -B -I tests/mode_smoke.py
```

The pilot test refuses to select an installation or client implicitly.

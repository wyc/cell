# Incognito privacy in Cell 4.32.0-rc.2

The [retention table](GUIDE.md#choose-what-to-keep) lists the current defaults. This update addresses the December 19 review of 4.5.0. Existing exports, receipts and keys remain intact.

The service keeps empty coordination files under `logs/locks`. A stop request uses a shared lock on a per-cell `.stopping` file. Its existence alone says nothing about a pending stop. The launcher uses byte-range locks on an empty `.phase` file for progress. Kernel locks disappear on process exit. Filenames, filesystem times and a leftover empty file can reveal activity. Incognito publishes no saved workspace or autosave details.

## What crosses the boundary

Incognito never attaches the [encrypted workspace disk](DEVELOPMENT.md#encrypted-workspace-disk). The worker has no `/data` and selected databases start with temporary storage. Explicitly selected replay inputs and service images can still come from a saved cache. A [prepared macOS template](DEVELOPMENT.md#prepare-a-set-of-service-images-on-macos) can retain unpacked public image layers after the session. Clearing the workspace does not clear that shared template.

With `--shell` or `--exec`, Cell starts no inference service and requests no model key. Commands and results can still appear in host command history, process listings or terminal recordings. Redirected output persists wherever the caller writes it.

For AI runs, Incognito skips persistent workspace restrictions. Unattested hosted APIs require `--allow-unattested` and confirmation in a terminal every time. A failed NEAR verification never switches providers. See [workspace inference policy](PROVIDERS.md#workspace-inference-policy).

| Data | Destination | What survives |
| --- | --- | --- |
| [Shared inference limits](BILLING.md) | Optional host ledger | Daily cell or monthly credential totals and stable hashes. A session-only budget uses RAM. |
| Explicit input, working files and private outbox | Disposable guest memory | Original input on the host. Incognito skips the workspace autosave timer and audit journal. |
| Optional `--mount [NAME=]DIR[:ro]` | Live read-only share in the disposable VM | Original files, possible access metadata and host path in process arguments, command history, system logs or leftover VM settings. |
| Prompts and tool results | Selected inference service | Cell keeps no private conversation or model trace. Provider retention is unverified. |
| Interactive output | Operator terminal | The full-screen view is visible. Window title updates and the normal exit summary are suppressed. Recordings can capture visible content. |
| Batch answers | Standard output unless retaining an encrypted outbox | Redirection or a calling program can save them. |
| `cell export NAME --private ID DEST` | New operator path | Untrusted plaintext copies. The original encrypted package remains. |
| `--save-out` | Cell export storage | On success, the entire encrypted outbox remains available for later export. |
| `--receipts` | Cell verification storage | Signed metadata, timing, digests and identifiers that can link events. |

The [snapshot](../bin/cell_directory.py) includes eligible hidden, untracked and ignored files. Attaching a directory does not upload it wholesale. Tool results may include file contents. A read-only snapshot still allows reads. NEAR automatic rotation trusts changes to gateway and model software after hardware checks. Loaded weights, runtime administration and provider retention remain unverified. Provider accounts can associate usage with billing.

For data that must stay on the host, use a [local Qwen cell](LOCAL.md) with `--local-only`. A mismatch stops the run. Neither the selected provider nor the all-files input policy changes automatically.

## Guest process isolation

After the guest mounts and firewall are ready, Cell clears the Linux module autoload helper and sets `kernel.modules_disabled=1` for this boot. The guest verifies both settings before accepting session data. A missing or mismatched setting blocks startup. Already loaded drivers remain available. Tools that need additional kernel modules after this point cannot load them. This policy runs inside the guest only. See the [Linux kernel settings](https://docs.kernel.org/admin-guide/sysctl/kernel.html#modules-disabled).

The launcher publishes the checked runtime version using byte-range locks on the existing empty phase file. The standby record includes the checked version while the unused guest waits. Inspection does not open a guest connection.

Before launching each sandbox, Cell creates an anonymous Linux session keyring and verifies its identity. The sandbox filter denies keyring operations, kernel crypto sockets, kernel module changes and additional kernel interfaces. The filter remains a denylist. OpenCode runs under a separate guest account. Its command worker checks UID and GID, supplementary groups, capability sets, core limits, no-new-privileges, seccomp mode and keyring denial before reporting readiness.

The MCP tool supervisor runs as non-dumpable PID 1 with no signal forwarding to commands. Worker filters restrict signal and process-control operations aimed at PID 1. The supervisor and its commands still share an unprivileged guest UID. Treat that worker as a single trust domain. A failed supervisor shutdown prevents final collection. Earlier autosaves in normal sessions may remain. Direct shell, exec and preview sessions retain Tini.

## Report delivery

The outbox lives on guest tmpfs. The guest reads final files through pinned descriptors, checks identity and rejects links and special files. It never mounts the operator’s export destination. Without `--save-out` the private outbox is discarded. On success, `--save-out` retains the entire encrypted outbox under a local export key.

`cell export NAME --private ID DEST` checks package authentication, cell generation, session, manifest and file digests. The operator process receives the complete outbox in memory and selects the requested file or subtree locally. The output is untrusted and may contain secrets or active configuration. Destination and source arguments may appear in shell history and process listings.

A handled interruption unwinds staging. A power loss or uncatchable kill during publication can leave a private `.cell-*` directory beside the destination. See [export files](GUIDE.md#export-files).

## Disposable VMs

On macOS and Linux, [Incognito](../bin/cell) uses a disposable VM cloned from the prepared local base. Normal runs also use fresh clones. Only normal runs unlock saved workspace data. The macOS command `cell system warm NAME --incognito` prepares one empty clone. Before use, Cell checks identity, expiration, runtime binding, guest readiness and isolation. The idle guest powers off after ten minutes. A crash can leave a clone until the next launch or `cell stop NAME`. The launcher holds the cell lock and derives the disposable name from the cell generation.

The launcher starts a [watchdog](../bin/cell_watchdog.py) before VM allocation. A private socket signals launcher exit independently of model traffic. The watchdog shares the cell lock and checks the generation before recovery. A disposable directory carries an ownership marker tied to its generation, filesystem and inode. It contains no prompts, credentials or chat identifiers. It remains with the clone if removal fails.

After workspace preparation, the guest starts a five-minute lease in tmpfs before input staging. The watchdog renews it every 30 seconds. The relay checks expiry before connecting, and the guest requests shutdown on expiry. Each accepted renewal also restarts the independent 24-hour backup timer. Supervised sessions can remain active indefinitely, including an idle incognito terminal. Exit explicitly when finished. A suspended guest may stop counting time during host sleep. Simultaneous loss of the host and watcher can leave disk files until the next launch or `cell system gc --apply`. Preview with `cell system gc` first. The collector leaves unidentified or unmarked storage alone.

A private run does not erase the operator's input files, credentials, terminal recordings, backups, host paging, snapshots or diagnostics. The host administrator remains trusted.

## What cleanup can establish on macOS

Cell can confirm that its disposable VM was removed and check for specific synthetic plaintext markers. It cannot certify forensic erasure, meaning that no data can be recovered from any copy on the host. These limits do not imply that a chat was recorded.

- The guest requires swap to be off and workspace storage to use `noswap`. The Mac manages its own memory. Apple documents [automatic encryption of virtual memory](https://support.apple.com/guide/mac-help/mh11852/mac). An allocated swap file alone says nothing about whether a particular session used it.
- [APFS snapshots](https://support.apple.com/guide/disk-utility/dskuf82354dc/mac) preserve a volume at a point in time. They can retain files that existed on disk, including an explicitly released report, after those files are deleted. A filesystem snapshot does not capture arbitrary guest RAM.
- [Crash reports](https://developer.apple.com/documentation/xcode/analyzing-a-crash-report) can include process details, exception information and stack traces. A crash report differs from a core dump, which can contain process memory. Cell disables core dumps for the launcher and checks guest crash handling.

Use `cell system doctor --privacy` for host settings. Its observations do not identify the contents of swap, snapshots, or diagnostic reports.

## Verification

- [Report tests](../tests/test_directory_session.py) cover missing files, truncation, unrequested drafts, cancellation, explicit archives and ordinary sessions.
- [Terminal tests](../tests/test_terminal.py) use synthetic pseudo-terminals, split control sequences, title changes, resizing and failure exits.
- [Lifecycle tests](../tests/test_warm.py) cover standby consumption, expiry, changed proof, interruption and orphan cleanup.
- `cell test privacy NAME` uses a synthetic model. A forced interruption test requires a credential-free pilot cell. The [scanner](../bin/cell_checks.py) checks the stopped disposable disk and changed files before clone removal. `cell security cleanup NAME` checks remaining state after exit. Neither check proves complete erasure.

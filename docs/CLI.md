# Cell 4.32.0-rc.2 CLI

Install from the repository with `sudo ./setup-host.sh` between sessions. Check `cell --version` before using the new commands. The cell storage schema stays at v3.

## Development pilot

Choose an unused project name and a small repository. The first command opens a shell at `/project`. Edit a file and exit the shell before reviewing the diff.

```sh
cell run example -m ./repo:cow --shell
cell diff example
cell export example --patch ./example.patch
```

Use the same source snapshot to resume. The agent works in a private copy at `/project`. The [development guide](DEVELOPMENT.md) explains temporary scratch space, job controls, one-file downloads, optional services and limits.

For an existing cell, select an installed [network profile](NETWORK-PROFILES.md) for one run. Review the plan before launch. The shipped profiles keep the worker offline. Only administrator-configured profiles can enable [live HTTPS reads](NETWORK-PROFILES.md#live-https-reads).

```sh
cell security network example
cell run example --network staging --plan
cell run example --network staging --incognito --trace --shell
cell run example --network data --plan
cell run example --compose ./compose.yaml --plan
cell workspace prepare example ./repo
cell run example --network replay -m ./repo:cow --shell
cell run example --network outage --preview 3000 --shell
```

With [network tracing](NETWORK-PROFILES.md#trace-a-network-profile), query `curl -sS "$ORDERS_URL/_cell/trace"` in the staging shell. The most recent 64 fixture decisions remain in memory. Named HTTPS reads have a separate 16-event history in `cell inspect NAME` during a saved run. Both histories disappear on exit. This is independent of encrypted model history.

### If a run fails

Use the cell name in place of `NAME`. Run host commands in a separate terminal.

| Symptom | Next step |
| --- | --- |
| No cell named NAME | Run `cell ls` or create it with `cell new NAME` before using incognito. |
| Unknown network profile | List installed profiles with `cell security network NAME`. |
| Missing network snapshot | Repeat `cell workspace prepare NAME DIR --network PROFILE` with the intended lockfiles. |
| Busy, boot timeout or cleanup incomplete | Check `cell inspect NAME` before starting another session. |
| Model verification failed | Check Live inference in `cell inspect NAME` while the session is open. |
| Save or restore interrupted | After shutdown, check `cell workspace recovery NAME`. For saved runs, check `cell output ls NAME --draft` for interrupted output. |

## One name per project

```sh
cell run reading -t folio
cell run reading
cell export reading ./results
```

`reading` is the project name. `folio` chooses the tools on the first run. After exit, the same name selects the same files, chats and outbox. Choose another name for a separate project. The template and cached tool layers can be reused.

**Existing named workspaces.** Keep `cell run folio -w reading` and `cell export folio -w reading ./results` for work already saved under `folio`. A new cell called `reading` is independent. Cell never guesses which existing workspace you meant, renames one or copies its keys.

## Editing a Cell prompt

Use these keys when Cell asks a visible question. The answer appears on its own line. Press Return to submit or Ctrl+C to cancel.

| Action | Keys |
| --- | --- |
| Move one character | ← / → or Ctrl+B / Ctrl+F |
| Jump to the beginning or end | Ctrl+A / Ctrl+E or Home / End |
| Move one word | Alt+B / Alt+F or Ctrl+← / Ctrl+→ |
| Remove a character before or after the cursor | Backspace / Delete |
| Remove the preceding word | Ctrl+W |
| Clear from the cursor to the beginning or end | Ctrl+U / Ctrl+K |
| Cycle numbered choices | ↑ / ↓ |

Cell keeps no prompt history. In terminals that support bracketed paste, pasting a single line lets you edit it before submitting. Multiline pastes cancel the question. Hidden keys and passphrases use separate input. OpenCode handles its own shortcuts.

## Working without AI

```sh
cell run reading --shell
cell run reading -m books="$HOME/work/ops/knowledge-library/published" --exec ls /mnt/books
printf 'one two three\n' | cell run reading --incognito --exec wc -w
```

- Plain `cell run NAME` opens OpenCode. A prompt argument or piped prompt runs one AI task.
- `--shell` needs an interactive terminal. Bash starts in `/home/agent/work` with startup files and history storage disabled. Use `exit` or Ctrl+D to finish.
- `--exec PROGRAM [ARG ...]` passes arguments directly. Place every Cell option before `--exec`. Your host shell still expands unquoted variables and globs. Pipe data to the program or redirect stdin from a file. With terminal stdin the program receives EOF. Use `--shell` for interactive programs.
- Both worker modes accept a workspace, read-only snapshot or supported live mount. They have no model, chat, inference budget or automatic plaintext release. The worker retains its private loopback. The operator sees program output directly. Treat it as untrusted and keep sensitive values out of command arguments, shell history and redirect targets.
- Normal runs check for changes about every 20 seconds and save on exit, including a completed program's nonzero exit. After successful collection and cleanup, Cell returns the program's status. A launch, checkpoint or cleanup failure can override it. Incognito skips autosave and discards the entire working tree and outbox.
- A normal run with `--volume` or any service selection (including a network profile or Compose) enables an [encrypted workspace disk](DEVELOPMENT.md#encrypted-workspace-disk). Future normal runs mount it automatically. Changes to `/data` and declared service volumes are independent of checkpoints. Portable backups exclude them. Incognito never attaches the disk.

### If a checkpoint fails

Keep ordinary data under `~/work` and deliverables under `~/out` inside the worker. Keep scratch files in `/tmp`. The [workspace limits](GUIDE.md#projects-and-chats) exclude links, executable files, hidden paths and reserved names. On a rejected interactive shell save, Cell offers to reopen Bash with the same work and outbox in the current VM. A new Bash process has fresh temporary storage. Cell asks before revealing an identified path. Fix the issue and exit again, or decline to keep the last validated save. Unsaved edits can be lost.

An interactive chat can also offer an offline repair shell after the model connection closes. Batch runs skip that prompt. When work validation fails, Cell independently checks the final outbox and retains a valid report as an encrypted draft. If that check fails, any earlier valid draft remains. Cell keeps verified completed turns and withholds automatic releases. A storage or authentication error requires separate investigation.

## Live status and interrupted saves

**Long sessions.** From RC2, all supervised runs can continue past 24 hours, including incognito. Keep the launcher running. Exit idle sessions explicitly. After an interruption, see [session recovery](GUIDE.md#session-recovery).

At launch, Cell warns when the saved workspace uses at least 90% of its byte or path allowance. It reports any sessions with deferred chats. These checks use the same authenticated index as the launch.

After saving a nonempty encrypted outbox, Cell prints the number of files and a review command for the workspace. If the client exits successfully and the gateway then fails, Cell tries to collect final work and an encrypted draft before teardown. An interrupted client relies on earlier validated autosaves. Use `cell output ls NAME -w WORKSPACE --draft` to review drafts. Incognito has no workspace recovery.

In `cell inspect NAME --json`, `cell_version` identifies the installed launcher. The running guest reports `guest_version` and `guest_modules_locked` at startup. Both are null for a stopped VM, an older unreported session or an unconfirmed boot. They describe startup checks only. A launcher update applies when you exit and reopen the workspace.

During an active worker session, `cell inspect NAME --json` includes a `network` object with the selected profile, services started, preview status, worker policy and guest startup checks. Service names describe startup. Cell does not continuously probe their health. When available, `network.reads` reports live read budgets, attempts, latency, failures, denials and response bytes separately from inference. The launcher reports host enforcement as `not_tested` because it does not run a host probe on every launch. Use `cell test network NAME` separately. No URLs, tokens, response bodies or host paths appear in the network object. The field disappears when the worker exits.

Run `cell inspect NAME` while a session is open. Use `cell -i` to watch several cells. The optional `phase` and `autosave` fields in inspection JSON are live observations. A missing value means the status was unavailable or the operation has ended. Incognito has no workspace autosave.

- A successful file check covers work and outbox at the last check. Newer edits may still be in memory. Normal sessions retry skipped saves every 20 seconds. Run `cell inspect acme` while the session is open for the separate work and outbox reasons. `cell inspect acme --json` reports them under `autosave_reasons.work` and `autosave_reasons.out` when available.
- If files changed during the scan, pause writes for one check. Keep generated executables and caches in `/tmp`. Check links, special files, permissions, reserved names and quotas according to the reported reason. A skipped work save can still leave a valid outbox draft. Wait for a successful check before exiting when possible.
- The status contains no filenames or file contents. The terminal shows any remaining autosave warnings before the separate final save. Live reasons disappear at shutdown. Older sessions can only show the generic skipped status.
- A normal stop takes priority over a concurrent launch. Once the client has exited, wait for saving and VM removal. Use `cell stop NAME --force` only if you accept losing pending changes.
- If the VM identity changes during standby handoff, Cell refuses to use the replacement or force-delete it. Inspect the VM and establish ownership before intervening.
- Run `cell workspace recovery reading` with the cell stopped to see the published input, work and chat usage. The outbox has separate limits. If the chat reserve is unavailable, `cell run reading --shell` can still open the files.
- Cell reserves room for a completion of up to 16 MiB before sending a normal request. The active encrypted trace has a 512 MiB ceiling. After it reaches 128 MiB, the next normal AI launch verifies history, recovers pending saves and seals the segment before starting a new trace. For an active trace at capacity, exit and reopen the same workspace. The signed audit log has a separate lifetime limit of 128 MiB per workspace. If that fills, start a separate cell, for example `cell run next -t folio`.
- A verified chain can contain incomplete attempts. The next normal launch recovers pending completed turns. Incomplete attempts stay in the audit and still count against strict verification. A reply that was never saved cannot be recovered from the trace.
- An incomplete outbox means the files were checkpointed but no final outbox was recorded. Check `cell workspace ls reading --verbose` for the affected session. A saved draft is labeled separately. Check the session ID when reviewing an earlier completed report.

### Trace retention

With the cell stopped, run `cell workspace traces acme` to see usage. Cell keeps all segments unless you explicitly prune them. Use `cell workspace traces acme --keep 2` to preview keeping the two newest sealed segments plus the active trace. Adding `--apply` permanently removes older sealed segments. Zero keeps only the active trace. Pruning does not remove chat, saved work, outboxes, backups or the signed audit. It does not guarantee erasure of storage media.

**Pruning prevents full evidence verification and export.** Export evidence first if you need it. A combined plaintext trace larger than 512 MiB exceeds the single export limit. Cell signs the retention boundary and verifies the audit chain and all remaining records during recovery. A missing segment without a valid boundary fails verification. Use the current launcher for segmented workspaces.

`cell workspace recovery acme --json` reports workspace health separately from historical failures, incomplete requests and intentionally pruned records. A healthy workspace can resume even with historical incomplete requests. Strict verification still requires complete verified evidence. Pending saves, an unfinished append and corrupted data need recovery.

## Everyday use

```sh
cell template ls
cell template inspect folio
cell run reading -t folio
cell run reading
```

The first normal run with `-t` creates a cell if the name is unused. An existing cell must match the template's image, model and resources. Omit `-t` to keep using the saved settings after a template update. Incognito requires an existing cell. See [template defaults and prerequisites](MANAGEMENT.md#start-from-a-template).

Run `cell` to list cells and exit, just like `cell ls`. Use `cell -i` or `cell --interactive` for the live [dashboard](MANAGEMENT.md#watch-cells). Use `cell run NAME -i` for an interactive chat in one cell.

```sh
cell run reading -m books="$HOME/work/ops/knowledge-library/published"
cell run reading "Summarize our previous discussion."
cell run reading --incognito < task.txt
cell ls
cell inspect reading
cell stop reading
cell delete reading --dry-run
```

Each live mount lasts for one run. Repeat `-m books=DIR` when you need `/mnt/books`. [Read-only mounts](NETWORK.md#read-only-mounts) require macOS VZ. On either platform, `--input DIR` takes a snapshot at `/input`. Both can expose sensitive material to the selected model.

| Intent | Command |
| --- | --- |
| Prepare a reusable, stopped tool template on macOS | `cell image prepare reading` |
| Reopen the latest saved conversation in reading | `cell run reading` |
| Start another project using Folio | `cell run fiction -t folio` |
| Switch conversations in OpenCode | Press Ctrl+X then L and search the session list |
| Start a new conversation in OpenCode | `/new` |
| Open the same files without importing prior chats | `cell run reading --fresh` |
| Create an encrypted report | `cell run reading --input ./notes "Summarize /input in /home/agent/out/report.md"` |
| Copy one file after exit | `cell export reading report.md ./review.md` |
| Copy all outbox files after exit | `cell export reading ./results` |
| Require a separate 1Password key for reading | `cell workspace protect reading` |
| Rotate back to the cell’s key store | `cell workspace unprotect reading` |
| Preview removal of the project | `cell delete reading --dry-run` |
| Force a stuck session to stop, risking unsaved work | `cell stop reading --force` |
| Retain an archive when removing a stopped cell | `cell delete reading --archive` |

Workspace encryption requires no setup. Use `cell workspace ls reading` to check each workspace’s key store. Close the session before rekeying. Choose an account and vault at the prompt, or pass `--account ACCOUNT_ID --vault VAULT`. See [workspace keys and recovery](WORKSPACE-KEYS.md).

A normal run opens the most recently active chat. Use OpenCode’s session picker for other chats. They share the project’s files. `--fresh` skips prior chats and keeps the files. `--incognito` starts with neither and skips normal saves. Pipe private tasks through stdin so the prompt stays out of process arguments.

See [export files](GUIDE.md#export-files) for plaintext retrieval and the migration from `run --output`.

## Model and maintenance choices

`cell new NAME` and the built-in templates default to hosted NEAR 1214 on macOS and Linux. For local inference with staged Qwen, use `cell new NAME --offline` or `cell run NAME -t acme --local-only`. Existing cells keep their saved model.

Use `cell model auth near` for a shared NEAR key on this host. Add `--opencode` or `--onepassword` to link a saved key. For separate billing use `cell model auth near --cell reading` or the older `cell model auth reading`.

`cell model auth ls` shows how the default is stored and which key each NEAR cell will use. For example, a host with two cells might show

```text
NEAR default  Configured on this host
Key storage   Local plaintext file (owner only)
Billing       Shared by NEAR cells without an override

CELL     MODEL  KEY SOURCE
acme     1214   Host default
reading  kimi   Override (1Password)
Offline listing. API access was not tested.
```

The listing omits keys and fingerprints. It checks local configuration without fetching linked keys or contacting NEAR. A broken override blocks launch even when a default is available. See [NEAR credentials](GUIDE.md#shared-near-credentials).

- `cell model trust --provider near` reviews automatic software updates across all cells. Review the list of models and type `trust near` to approve, or press Return to cancel. See [automatic rotation](GUIDE.md#automatic-near-rotation).
- `cell model set NAME SHORTCUT` selects an approved [NEAR model](PROVIDERS.md#near-model-compatibility) from `cell model ls` on a stopped, unused NEAR cell. Worker image restrictions still apply. If the cell holds data, use another cell or a disposable trial such as `cell run acme --incognito --model kimi`. A trial cannot retain receipts or output. `--model local` on a run requires a local cell.
- `cell model test NAME` and `cell test inference NAME` send two billable synthetic requests. `cell test egress NAME` is offline.
- `cell image build` prepares the private VM base. Worker images have [separate build recipes](../images/). `cell image rollback NAME` changes the worker. `cell system rollback NAME` restores a VM snapshot and workspace state.
- `cell config show NAME --json` reports the image, model and configured resources. Save a creation recipe with `cell config export NAME > recipe.toml`.
- `cell system gc [NAME]` previews disposable VM cleanup. Add `--apply` to remove confirmed leftovers.
- `cell delete NAME` asks for the name and removes the stopped generation without an archive. Use `--dry-run` to preview or `--confirm GENERATION` for an exact generation. The archive option requires interactive confirmation. Separate workspace deletion also requires confirmation and protects the default workspace. Backups, external keys and released copies remain. See [deletion scope](WORKSPACE-KEYS.md#deletion).

## Compatibility

Many older flat commands still work for scripts. Update scripts that create encrypted archives to use `cell data export`. The command `cell export` writes plaintext. `cell rm NAME` removes a stopped cell and retains a local archive. Retype the displayed name to confirm. Cancellation and a mismatched name return a nonzero exit status. `cell rm -f NAME` and `cell rm NAME --force` skip the prompt and still require a stopped cell.

`cell kill NAME` maps to the emergency stop. Use `cell run NAME` for names that overlap with commands or groups. The former `--library` flag was removed in 4.13. Use `-m books=DIR`.

## Command reference

Run `cell GROUP --help` for action descriptions or `cell GROUP ACTION --help` for full options. The signatures below come from the parser.

### Top level

```text
usage: cell [-i | --interactive]
       cell COMMAND [OPTIONS]

  cell                 List cells and exit (same as cell ls)
  cell -i              Open the live dashboard (--interactive)

  cell run reading -t folio   Start a new project with Folio
  cell run reading            Resume its files and last chat
  cell export reading ./out   Copy the saved outbox

Everyday commands
  run NAME [PROMPT]          Resume a project or run one task
  new NAME                   Create with custom settings or a recipe
  diff NAME                  Review editable project changes
  export NAME [SOURCE] DEST  Copy outbox files to a new path
  ls                         List cells and expiry dates
  inspect NAME               Show VM, isolation and inference status
  stop NAME                  Stop a session or standby VM
  delete NAME                Remove a stopped cell and its saved data

More commands
  template workspace image model config output data security test system

Use cell COMMAND --help for details. Try cell run --help.
```

### Run

```text
usage: cell run NAME [OPTIONS] [PROMPT]

Use the project name to resume files and the last chat. Create one with cell
run reading -t folio. Supply or pipe a prompt to run once. For incognito
tasks, pipe the prompt to keep it out of command arguments.

positional arguments:
  name
  PROMPT                one task to run instead of opening a prompt

options:
  -h, --help            show this help message and exit
  -t, --template TEMPLATE
                        create with acme, folio or purple on first run
  --budget USD          cap estimated inference spend for this launch
  -m, --mount [NAME=]DIR[:ro]
                        mount a live directory read-only at /mnt/NAME on
                        macOS, or edit one isolated snapshot with DIR:cow at
                        /project.
  --network PROFILE     select an installed network profile for this run
  --trace               keep recent fixture and broker events in memory
  --plan                print the network and service plan without launching
  --compose FILE        select approved services from a Compose file
  --preview PORT        show a private local URL for a text preview of GET /
                        in the worker
  --volume              enable encrypted /data and worker cache for this and
                        future normal runs
  --temporary-services  discard service data on exit while keeping the
                        workspace and build cache
  --service NAME        start a private service. Declared volumes persist
                        outside incognito.
  --fetch HTTPS_URL     import one public file into /input/resource.bin before
                        launch
  --keep-warm           preboot a clean macOS VM after this run for up to 10
                        minutes
  --model MODEL         require local, or try a NEAR shortcut or
                        near/ORG/MODEL in incognito
  --input DIR           snapshot regular files at read-only /input, including
                        hidden, ignored and sensitive files
  --local-only          require a cell configured for local inference
  --allow-unattested    request one-session approval for unattested hosted
                        inference
  --incognito           disposable session with in-memory verification
  --receipts            save signed verification metadata for this incognito
                        session
  --fresh               start an empty conversation with the same working
                        files
  --save-out            retain an encrypted private outbox on success
  --bundle-stdin        read the framed output of cell data bundle
  --shell               open isolated Bash without a model
  --exec ...            run a program without a model. Put Cell options first
  -i, --interactive     open a prompt, including with an interactive bundle
  --review              run the built-in source review once with --input DIR
  --prompt-stdin        read one task from stdin and exit
```

### Everyday commands

For temporary cells, `cell new NAME --print-generation` prints the new generation ID on the last line after successful creation. Automation can pass that exact ID to `cell delete NAME --confirm GENERATION` to erase the stopped cell without a prompt or archive. If creation fails, do not delete by name. A later cell with the same name has a different generation.

```text
cell new [-h] [--print-generation | --dry-run] [--key-store {local,file,1password}] [--key-file KEY_FILE]
         [--account ACCOUNT] [--vault VAULT] [--cpus CPUS] [--memory MEMORY]
         [--disk DISK] [--scratch SCRATCH] [--config CONFIG | --image IMAGE]
         [--model MODEL | --offline] [--days DAYS]
         name
cell run NAME [OPTIONS] [PROMPT]
cell run NAME [OPTIONS] --shell
cell run NAME [OPTIONS] --exec PROGRAM [ARG ...]
cell diff NAME
cell export NAME [SOURCE] DEST [OPTIONS] | cell export NAME --list
cell ls [-h]
cell inspect [-h] [--json] name
cell stop [-h] [--force] name
cell delete [-h] [--archive | --dry-run | --confirm GENERATION] name
```

### Template

```text
cell template ls [-h] [--json]
cell template inspect [-h] [--json] {acme,folio,purple}
```

### Workspace

Use `cell workspace ACTION NAME` for maintenance, for example `cell workspace recovery reading` or `cell workspace protect reading`. The service stores each project under the internal label `default`. Existing scripts can still specify another workspace. The advanced `new`, `restore` and `delete` actions require a separate workspace name. Use `cell delete NAME --dry-run` to preview removing the entire project.

For offline maintenance and existing scripts, `cell workspace chats reading` lists chats and `cell run reading --chat 3` selects the opening thread. Normal chat selection happens inside OpenCode. The workspace saves completed turns for each thread together. The temporary OpenCode session database is discarded on exit. UI renames and deletions stay local to that run.

In a terminal, chat numbers stay with their chats across saves. Older chats have no timestamp until saved again. `cell workspace chats reading --view 3` displays a saved chat locally. Full IDs also work. Piping the listing or passing `--ids` prints one full ID per line. Session IDs for exports appear with `cell workspace ls reading --verbose` or in piped output. Listing leaves individually protected workspaces locked.

Normal runs check work and outbox changes about every 20 seconds. The next run or chat listing can recover completed turns and the last validated files. Use `--recover` first for a separate chat. Interrupted outbox drafts require an explicit session ID and `--deliverables-only` for encrypted export. Incognito skips workspace recovery.

If a file checkpoint fits but the chat updates exceed the workspace quota, Cell records the deferred session in the encrypted workspace index. Run `cell workspace recovery reading` to check capacity. After freeing space, run `cell workspace chats reading --recover`. Each invocation restores one deferred session, newest first, as separate conversations. A failed attempt leaves the session available for retry. Existing conversations, files and reports stay intact.

Deferred sessions need their encrypted traces. Cell blocks pruning while the current workspace or its snapshot still has deferred chats. Portable backups exclude traces, so recover deferred sessions before relying on a backup. Only sessions marked by Cell 4.31.1 or later support this quota recovery.

Use `cell workspace chats reading --delete NUMBER_OR_ID` to remove a saved conversation. Confirm the number in the terminal. Files, encrypted traces, outboxes, snapshots, backups and exports remain. This is not secure erasure.

Use `--protect` when creating or restoring a workspace to use 1Password immediately. New backups from individually protected workspaces require it on restore. Older backups have no protection marker, so choose explicitly.

```text
cell workspace prepare [-h] [--network PROFILE] NAME DIR
cell workspace ls [-h] [--verbose] name
cell workspace new [-h] [--protect] [--vault VAULT] [--account ACCOUNT] name workspace
cell workspace chats [-h] [--delete NUMBER_OR_ID | --recover | --ids | --view [NUMBER_OR_ID]] name [workspace]
cell workspace protect [-h] [--vault VAULT] [--account ACCOUNT] name [workspace]
cell workspace unprotect [-h] name [workspace]
cell workspace rekey [-h] (--to {cell,1password} | --cleanup) [--vault VAULT] [--account ACCOUNT] name [workspace]
cell workspace delete [-h] [--dry-run] name workspace
cell workspace backup [-h] name [workspace]
cell workspace restore [-h] [--protect] [--vault VAULT] [--account ACCOUNT] name workspace
cell workspace checkpoint [-h] [--check] name [workspace]
cell workspace recovery [-h] [--json] name [workspace]
cell workspace traces [-h] [--keep N] [--apply] name [workspace]
```

### Image

```text
cell image ls [-h] [--for PROJECT] [--json]
cell image build [-h] [--services] [--refresh | --manifest | --verify]
cell image prepare [-h] [--compose FILE] [--service NAME] [-w NAME]
                          [--clear]
                          name
cell image pull [-h] (--from REGISTRY/REPO | --for PROJECT)
                       [--replace OLD_DIGEST]
                       image
cell image load [-h] directory
cell image verify [-h] image
cell image rollback [-h] [--dry-run] [--json] name
```

### Model

```text
cell model ls [-h] [--test]
cell model set [-h] name {1214,kimi,glm,qwen,qwen-abliterated,deepseek,kimi-pro}
cell model auth [-h] [--cell NAME] [--opencode | --rebind |
                       --onepassword] [--account ACCOUNT] [--vault VAULT]
                       name
cell model trust [-h] [--model MODEL] [--incognito]
                 [--provider {near} | --add | --retire NUMBER |
                 --rotate] [--live] [--json]
                 [name]
cell model test [-h] [--model {1214,kimi,glm,qwen,qwen-abliterated,deepseek,kimi-pro} | --local-only] name
```

### Config

Use `cell config set reading --trust attested` while stopped to restrict inference for the project. Use `cell config show reading -w default` to include the stored trust policy. A stricter policy can block incompatible models.

```text
cell config show [-h] [--json] [-w WORKSPACE] name
cell config set [-h] [--cpus CPUS] [--memory MEMORY] [--disk DISK]
                [--scratch SCRATCH] [-w WORKSPACE]
                [--trust POLICY] [--cancel]
                name
cell config export [-h] name
cell config renew [-h] [--days DAYS] name
```

### Export

```text
cell export NAME [--session ID] [SOURCE] DEST [--yes]
cell export NAME --private ID [SOURCE] DEST [--yes]
cell export NAME [--session ID] --list
cell export NAME --private ID --list
```

For a project named `reading`, list the outbox after exit and choose one of the following exports.

```sh
cell export reading --list
cell export reading ./results
cell export reading report.md ./review.md
cell export reading charts ./figures
```

Use `--list` in a trusted terminal to see escaped names and sizes. Omit `SOURCE` for all files, or select an exact file or directory relative to `/home/agent/out`. The destination is a new file or directory. Existing paths, symbolic links, ambiguous trees and parent traversal are refused. Cell stages private copies beside the destination and publishes them together using an exclusive rename. A directory export includes hidden files. No file types are screened. Avoid opening exported projects in tools that trust their configuration.

Normal exports require the latest recorded outbox to be complete and nonempty unless you select a completed session explicitly. Use `--private ID` for an incognito package retained with `--save-out`. `--yes` accepts the plaintext risk without prompting. For encrypted archives use `cell data export`. For a reviewed individual report or draft use the commands below.

### Output

```text
cell output ls [-h] [--session SESSION] [--draft] name
cell output preview [-h] [--page PAGE] [--session SESSION] [--draft] name file
cell output save [-h] [--page PAGE] -o NEW_DIR [--session SESSION] [--draft] name file
```

Ask the agent to write the final file directly in `/home/agent/out` during a normal session. Close that session before retrieving it. Use a trusted terminal.

```sh
cell output ls acme
cell output preview acme report.md
cell output save acme report.md -o "$HOME/ReviewedReport"
cell output ls acme --draft
cell output save acme report.md --draft --session SESSION_ID -o "$HOME/RecoveredDraft"
cell output ls reading
cell output preview reading book.pdf --page 2
cell output save reading book.pdf --page 2 -o "$HOME/ReviewedBook"
```

By default, `cell output ls` and `cell data export` select the newest completed outbox containing files. Both skip empty outboxes and chat-only checkpoints. If a newer session has a draft, an incomplete delivery or pending recovery, the listing warns you. To preview, save or export the older result, add `--session ID` using the ID shown. An explicitly selected session never falls back to a different one.

Use `--draft` to select only interrupted drafts, newest by default. Check the displayed session and type `save draft` to release an incomplete original. Listing reads the encrypted outbox without starting a VM.

Every template supports simple top-level UTF-8 reports ending in `.md`, `.txt` or `.log` up to 8 MiB. Cell checks the file type, permissions, digest, control characters and secret patterns, then displays a bounded text excerpt on the alternate terminal screen. This path needs no VM or model. Saving releases the full file even when the excerpt is short.

Folio additionally accepts non-executable regular files with simple top-level names ending in `.pdf`, `.png`, `.jpg` or `.jpeg`, matching file headers and at most 64 MiB each. Large images and malformed documents can fail rendering.

For PDFs and images, preview and save decode a single page in a disposable Folio worker without attaching your library, launching OpenCode or contacting a provider. The terminal displays a thumbnail, session and SHA-256. Saving asks you to type `save` to release the **entire original** as plaintext in a new private directory. Return cancels. The encrypted copy stays available. Use a different directory to save another copy. Existing destinations and symlink parents are rejected.

Treat every original as untrusted. A thumbnail cannot rule out active content, hidden data or inaccurate results. Cell never opens the original on the host. Saving can expose it to indexing, backups and other host applications. A terminal recorder can retain the preview. Incognito has no saved workspace outbox for these commands.

### Data

```text
cell data import [-h] name filename
cell data export [-h] [--session SESSION] [--max-files MAX_FILES]
                 [--max-bytes MAX_BYTES] [--max-trace-bytes MAX_TRACE_BYTES]
                 [--dest DEST] [--deliverables-only]
                 name
cell data show [-h] [--info | --list | --review | --extract-all | --audit | --trace |
               --verify | --cat CAT | --extract EXTRACT] [--dest DEST] [--key KEY]
               [--audit-pub AUDIT_PUB] [--approve-sha256 APPROVE_SHA256] [--force]
               [--json] [--legacy]
               file
cell data verify [-h] [--receipts RUN] [--audit AUDIT] [--trace TRACE]
                 [--audit-pub AUDIT_PUB] [--require-locked]
                 name
cell data bundle [-h] [--interactive] files [files ...]
```

### Security

```text
cell security keys [-h] [--json] [--to {local,file,1password}] [--key-file KEY_FILE]
                   [--account ACCOUNT] [--vault VAULT]
                   {status,migrate} name
cell security network [-h] [--json] [--repair] name
cell security audit [-h] [--receipts RUN] [--audit AUDIT] [--trace TRACE]
                    [--audit-pub AUDIT_PUB] [--require-locked]
                    name
cell security receipts [-h] [--run ID | --all] name
cell security rotate [-h] name
cell security cleanup [-h] name
```

### Test

```text
cell test isolation [-h] name peer
cell test network [-h] name
cell test privacy [-h] [--interrupt] name
cell test inference [-h] [--model {1214,kimi,glm,qwen,qwen-abliterated,deepseek,kimi-pro} | --local-only] name
cell test egress [-h] [-m [NAME=]DIR[:ro]] name
cell test vm [-h]
```

### System

```text
cell system doctor [-h] [--privacy] [--json]
cell system upgrade [-h] [--dry-run] [--json] [--image IMAGE] name
cell system gc [-h] [--dry-run | --apply] [name]
cell system status [-h] [--watch | --interactive | --json]
cell system warm [-h] [--compose FILE] [--service NAME] [-w NAME]
                        [--volume] [--incognito]
                        name
cell system usage [-h] [--json]
cell system quota [-h] [--add ADD] name
cell system snapshot [-h] name
cell system rollback [-h] name
cell system purge [-h] name
```

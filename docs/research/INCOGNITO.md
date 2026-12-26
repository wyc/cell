# Session data and retention

The original incognito experiment combined a disposable OpenCode home, a plugin, an attestation artifact and a launcher. A startup race could leave the client waiting for the verifier. The v3 host owns the model decision. The guest receives a local endpoint only after the gateway signals readiness. There is no guest plugin or inherited attestation verdict.

## Which launcher owns the flag?

`--incognito` selects a Cell policy. OpenCode receives `--standalone` in both modes. Its native continue and session flags select client state, while Cell controls which files, history, credentials and evidence exist for a run.

If OpenCode prints `Unrecognized flag: --incognito in command opencode`, stop before entering any content. The old Cell wrapper passes unknown flags to OpenCode. Running OpenCode directly gives the same error. A legacy invocation has no v3 private-session guarantee.

```sh
command -v cell
cell --version
```

Compare the installed version with `./bin/cell --version` in the repository. Older pilots only reported `cell 3`. Directory input and exact output selection require Cell 3.1.0 for incognito or 3.2.0 for normal sessions. Both modes get per-session report instructions starting in 3.2.0. Use the [pilot installation](../GUIDE.md#upgrade-with-a-separate-pilot) and a newly provisioned v3 cell. A successful version check identifies the CLI only. The base marker and guest checks still have to pass. A private launch cannot inherit old workspace state.

## What survives

| Data | Normal and fresh runs | Incognito |
| --- | --- | --- |
| Imports and work | Encrypted objects scoped to one workspace and generation. A clean checkpoint replaces the active index. | Only explicit inputs. Work lives in guest RAM and is discarded. |
| Chat | Full normal evidence. The last saved text chat resumes automatically. `--fresh` starts a new saved chat. | No previous chat, trace, or new resumable conversation. |
| Home, caches, scratch | Disposable | Disposable |
| Outbox | Guest RAM, then encrypted workspace objects. Export later with `cell export NAME DEST`. | Discarded unless you use `--save-out`. Retrieve a retained package with `cell export NAME --private ID DEST`. |
| Model evidence | Signed audit, encrypted trace, signed evidence cache and gateway metadata | Verification in memory. Only `--receipts` saves a signed run-specific chain and head. |

When explicitly retained, private metadata includes the model, policy and provider evidence, timing, status, run IDs and cryptographic digests. It can correlate activity. The retained deliverable may itself contain sensitive content copied by the agent.

## Private data path

The [directory launcher](../../bin/cell_directory.py) reads source files as the operator and sends bounded, length-prefixed records through stdin. The guest validates names, types, sizes and aliases before exposing a read-only tree. For a retained private outbox, the [export command](../../bin/cell_export.py) retrieves the verified outbox in memory and selects the requested files on the operator side. Host directory paths stay out of service arguments. They can still appear in shell history and operator process listings.

1. [Launch policy](../../bin/cell_modes.py) rejects private workspace and chat selectors. A batch request arrives through stdin. A bundle carries a bounded header, prompt, selected files and SHA-256 digest. The operator helper reads source files without granting the service account access to their directories.
2. The [guest runner](../../templates/runner.py) checks swap, core handling and the dedicated temporary filesystem before staging. It validates each transfer. Private batch mode passes a constant instruction to OpenCode to read `/input/request.txt`. The actual prompt stays out of the process arguments.
3. The gateway verifies each response before releasing it. After the work process exits, the gateway stops accepting requests and sends final counts over a private socket. Output requires at least one verified response and no failed or incomplete calls. With `--receipts`, the host also checks the persisted signature chain. Discard skips collection. Opted-in collection accepts only ordinary files and directories from the live outbox, validates the archive, creates SQLite in memory and seals the package. Publication follows guest cleanup and VM shutdown.
4. An interruption can lose all private work. Through RC1 a guest poweroff timer also stopped active sessions after 24 hours. [RC2 renews the backup timer](../GUIDE.md#long-jobs) while the host supervises the session. A hard kill can prevent immediate cleanup.
5. A quota pause leaves the session open. Use `cell system quota NAME` on the host to inspect usage and `cell system quota NAME --add 100` to increase it within policy. When receipts are enabled, signed `quota_pause` events record a refusal before inference. Actual model failures and historical `quota` failures still count against locked verification. The [pilot checklist](LOCAL-CELL.md) includes failure and recovery tests.

The command worker owns a listening socket on the temporary mount. The relay uses a separate control socket to stop it and waits for its process to exit before allowing collection. A failed worker shutdown blocks collection. Cell reports discard only after the guest cleanup and VM shutdown succeed. OpenCode may print a continue command before cleanup. That command cannot restore the discarded guest home.

With default discard the host writes no per-run receipts, IDs, traces, gateway logs or TLS certificate files. The live quota socket also supports read-only `cell inspect NAME` queries. It serves fixed counters, the last failure category, launch settings, preflight status and evidence freshness. The gateway drops these counters on exit. Cell removes the socket at normal shutdown. The cell configuration, host lock files, VM disk and any earlier exports and receipts persist. `cell purge-receipts NAME` previews the number of retained runs. Use `--run ID` or `--all` only for deliberate deletion.

Cell aims to avoid writing private plaintext to persistent storage. Source files, operator extraction and terminal capture are separate copies. Use [the Mac privacy report](../OPERATIONS.md#mac-privacy) to check local settings. Host swap, sleep, virtualization, crash reporting, storage snapshots, external logging and provider behavior require platform verification. A scan with no matches cannot prove that plaintext never reached a device.

See the [operator examples](../GUIDE.md#private-work), [private lifecycle tests](../../tests/test_incognito.py) and [cross-run fixture](../../tests/test_mode_flow.py).

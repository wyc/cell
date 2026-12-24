# Cell workspaces and incognito implementation plan

> **For agentic workers** Use the executing-plans skill to implement this plan task by task. Steps use checkbox syntax for tracking. No commits or pushes without explicit user approval.

**Goal** Give Acme independent resumable projects and a separate incognito mode that never intentionally writes plaintext session content to persistent storage.

**Architecture** A cell owns the VM, policy, credentials and operator audit. A workspace owns its approved inputs, working files and conversation index. Each invocation gets a new restricted process environment, a clean home, the read-only OpenCode runtime and the local inference endpoint. Incognito bypasses the workspace store entirely.

**Tech stack** macOS, Lima VZ, Ubuntu 24.04, bubblewrap, Python 3.12+, cryptography, h11, Node 22+, pinned OpenCode 2.4.3 and the existing SQLite export reader.

## Implementation status

The source tree contains a v3 pilot. Checkmarks below cover code and offline fixtures only. The installed Acme instance is unchanged. The new base, macOS sandbox profiles, provider checks, interactive terminal handoff, forced VM shutdown and physical storage inspection still require a disposable pilot.

New v3 cells checkpoint approved files. Native OpenCode conversation import is unverified. Chat restoration stays disabled by default. A synthetic cell created with `--pilot-chat` can test a bounded text projection from the verified workspace trace. See `bin/cell_chat.py` and `tests/test_mode_flow.py`. This does not restore native client sessions. Private packages are sealed while RAM is live and published only after cleanup and VM stop. See the [operator guide](../../../README.md) for the implemented CLI and limits.

## Global constraints

- Preserve the cell lock, signed policy checks, inference quota, model-only networking, immutable runtime, private preflight, review sandbox and default-deny guest networking.
- The agent sees generic paths and `local/default`. Keep client names, workspace labels, upstream addresses, keys and other session directories outside its view.
- Keep one active invocation per cell for the first release. Separate cells are still required for mutually untrusted clients.
- No silent conversion of existing disks or histories. No fallback from a failed incognito check to a persistent run.
- Use synthetic data through the pilot. Do not change the installed Acme instance as part of development.

## Proposed operator contract

| Command | Files available at launch | Chat behavior | What survives exit |
| --- | --- | --- | --- |
| `cell acme` | Default workspace | Resume last selected chat, create on first use | Files, chats, outbox and normal evidence |
| `cell acme contracts` | Contracts workspace only | Same resume behavior | Same, scoped to contracts |
| `cell acme contracts --fresh` | Contracts files and inputs | Start empty, keep prior chats separately | Files, new chat, prior chats, outbox and normal evidence |
| `cell acme --incognito` | Only explicitly supplied inputs | Empty, no resume | Signed receipts and minimal status only |
| `cell acme --incognito --save-out` | Same | Same | Receipts plus one encrypted deliverables package |
| `cell workspaces acme` | Operator only | List named workspaces | No state change |

Use `cell workspace new acme contracts` to create a named workspace deliberately. Reserve automatic creation for the default workspace on a new cell. A typo must not silently start an empty project. Support `cell chats acme contracts` and `cell acme contracts --chat ID` to revisit a particular conversation. Keep `cell acme run TASK` and `cell run acme --workspace contracts TASK` for routine non-private runs.

These are proposed defaults. In particular, retaining an incognito outbox requires a choice **before** launching. Closing a private session without that flag discards its outbox. There is no later recovery command.

## Initial gaps and delivery order

Before v3, `--ephemeral` is parsed but both launch paths use the same work mode. The home is temporary. `bin/cell:launch` still sends all cell imports and records a session, `templates/runner.py:prepare` creates a disk outbox, and `egress-policy.py:turn` writes a recoverable trace. `bin/cell:export` can restart a stopped guest to collect that outbox. An incognito export must finish while the RAM-backed outbox still exists.

For all task commands set `py=/opt/cell/venv/bin/python` or select the equivalent test environment with cryptography and h11. Python snippets below are interface examples and assertions for the named fixtures.

Ship A first. Keep the current disposable default until B passes its continuity and isolation tests. That order prevents a persistence feature from accidentally becoming part of incognito.

## A. Incognito and its privacy boundary

### A1. Establish a single mode decision

**Files** Modify `bin/cell`, `bin/cell-incognito`, `setup-host.sh`. Create `bin/cell_modes.py` and `tests/test_modes.py`.

- [x] Write table tests for normal, fresh, explicit chat, incognito, the old wrapper and the old flag. Reject ambiguous combinations before VM startup, key access or file creation.
- [ ] Run `"$py" -B -m unittest discover -s tests -p test_modes.py`. Confirm the old CLI cannot enforce these cases.
- [x] Add a frozen launch policy. Resolve it once in the host CLI, pass fixed choices to the guest and gateway, and reject missing or unknown values at each boundary.

```python
from dataclasses import dataclass

@dataclass(frozen=True)
class LaunchPolicy:
    mode: str
    workspace: str | None
    chat: str | None
    save_out: bool

def resolve(workspace=None, *, fresh=False, chat=None, incognito=False, save_out=False):
    if incognito:
        if workspace is not None or fresh or chat is not None:
            raise ValueError("incognito cannot attach workspace state")
        return LaunchPolicy("incognito", None, None, save_out)
    if save_out or (fresh and chat is not None):
        raise ValueError("conflicting session options")
    return LaunchPolicy("fresh" if fresh else "resume", workspace or "default", chat, True)
```

- [ ] Use the existing name validation rules for normal workspace labels. Reserve CLI verbs. Split parsing from filesystem changes. Until B ships, route ordinary runs to the current disposable launcher before calling the new resolver. Reject named workspace and chat selectors during that period.
- [x] Map `--ephemeral` and `cell-incognito` to the private path with a warning about the changed retention policy. Reject literal private tasks on argv. Update CLI help and test the wrapper under a fake launcher.

```python
self.assertEqual(resolve(incognito=True), LaunchPolicy("incognito", None, None, False))
self.assertEqual(resolve("contracts", fresh=True).mode, "fresh")
for bad in [dict(workspace="contracts", incognito=True), dict(fresh=True, chat="x"),
            dict(incognito=True, fresh=True), dict(save_out=True)]:
    with self.assertRaises(ValueError):
        resolve(**bad)
```

**Gate** All aliases select the same policy. Invalid combinations produce no VM, gateway or storage calls.

### A2. Remove disk-backed private inputs and outputs

**Files** Modify `bin/cell:launch, send_inputs, session`, the operator wrapper in `setup-host.sh`, `templates/runner.py:prepare, receive, command, launch`, `templates/cell-check`, `templates/provision.sh`, `tests/test_privacy.py`.

- [ ] Write a two-run fixture with an existing cell import, earlier outbox, prior chat and a synthetic secret. Assert private launch never calls the regular input enumerator, opens the old transcript, appends to `config.json` or selects a directory under `/var/lib/deliveries`.
- [x] Introduce a private input stream. For batch use, accept a framed stdin request containing the prompt and explicitly selected data. The operator-side frontend reads files under the operator's permissions and passes only bytes to the service. Reuse the bounded single-file receiver, generic names, digest checks and marker screening. Reject traversal, links, truncated frames, duplicate names and bytes beyond the declared quota. Never accept arbitrary host paths for the privileged service to open.
- [ ] For interactive use, preserve the TTY. Stage optional data through a separate pipe or private control call bound to the running session. Default to an empty input directory. Route batch prompts to a verified stdin or in-memory client interface. If the pinned client cannot consume prompts privately, ship interactive incognito first and reject private batch mode.
- [x] Give the outer guest administrator a per-run RAM mount that survives the inner process only until export. Keep the work home, conversation database, SQLite journals, caches, scratch space, inputs and outbox in memory. Never create an incognito outbox on the VM disk. Use the same generic mount targets for every mode.

```python
def output_path(mode, run_id, private_root, deliveries):
    if mode == "incognito":
        return private_root / "out"
    if mode not in {"resume", "fresh"}:
        raise ValueError("unknown mode")
    return deliveries / run_id / "out"
```

- [x] Disable guest swap before any private bytes enter the VM. Verify no active swap devices, RAM filesystem types and limits, and no persistent crash collector or core-dump path. Require the same checks on each launch. Use [Linux tmpfs controls](https://docs.kernel.org/filesystems/tmpfs.html) and check [kernel crash handling](https://www.kernel.org/doc/html/latest/admin-guide/sysctl/kernel.html). Check pipe-based core handlers separately from resource limits.
- [x] Prohibit snapshots, suspend and rollback while private work is active. Keep the host lock through teardown. On failure to verify any prerequisite, stop before sending the prompt or inputs.

**Gate** `"$py" -B -m unittest discover -s tests -p test_privacy.py` passes. In a disposable VM, deliberately enable swap or substitute a disk-backed staging directory and confirm startup aborts without receiving private data.

### A3. Make receipt verification independent of transcripts

**Files** Modify `egress-policy.py:turn, log`, `bin/cell_audit.py`, `bin/cell:gateway, verify, launch`, `tests/test_audit.py`, `tests/test_gateway.py`. Reuse `model/locked.mjs` for live verification.

- [x] Extend the signed fixture in `tests/test_audit.py:test_receipt` with successful, interrupted, denied, duplicate, reordered, truncated and cross-cell cases. Verify legacy full evidence still rejects a missing trace.
- [x] Keep the existing v2 full-trace verifier intact. Add a distinct signed receipt format and independent chain per private run under an opaque random ID. Use a versioned signed head with generation, policy digest, retention type, count and tip. Never interpret a missing normal trace as receipt-only evidence.
- [x] In the private gateway branch, verify the real response and receipt in memory. Sign and persist only a strict projection of validated fields. Use a keyed, run-scoped tag for duplicate completion detection. Reconstruct nested receipt and attestation objects from their required fields. Reject unexpected types, free-form provider errors and unbounded values. Keep signed provider digests required by `receipt()`. Do not add a separate plaintext prompt hash.
- [x] Use a new `append_receipt` writer with no transcript parameter. Do not pass `secret=None` to the existing writer. That branch writes plaintext `trace.jsonl`. Exclude prompts, responses, tool arguments, filenames, workspace labels, raw upstream IDs and exception strings from private logs. Never load the normal trace key. Keep per-run evidence caches in memory.
- [x] Verify signatures, policy, receipt, sequence, run identity, uniqueness and completion count independently. Return a distinct receipt-only verdict. It proves the recorded verification events and cannot replay or recover the conversation.

```python
for filename in ("trace.enc", "trace.jsonl", "gateway.log", "evidence.json"):
    self.assertFalse((private_run / filename).exists())
for path in private_run.rglob("*"):
    if path.is_file():
        self.assertNotIn(b"PRIVATE_FIXTURE_9347", path.read_bytes())
```

- [x] Run `"$py" -B -m unittest discover -s tests -p test_audit.py` and `"$py" -B -m unittest discover -s tests -p test_gateway.py`. Check that success, denial and quota exhaustion produce only approved metadata.

**Gate** A private session verifies without a transcript. Removing a trace from a normal session still fails. Private verification never materializes normal cell transcripts.

### A4. Export while memory is live, then tear down

**Files** Modify `bin/cell:launch, ingest, export, session`, `templates/runner.py`, `bin/cell_store.py`, `tests/export_smoke.py`. Create `tests/test_incognito.py`.

- [x] Separate live collection, packaging and publication from the existing restart-to-export workflow. Test that no private path starts a second VM or touches the normal latest-export pointer.
- [x] After the agent exits, stop accepting inference and reap descendants. For `--save-out`, stream only ordinary outbox files through the existing bounded, sandboxed ingest worker. Allow the administrator to read only the fixed private outbox. The current `sudo -u agent tar` cannot traverse a root-only staging parent without a scoped helper.
- [x] Serialize in memory, seal before writing and publish atomically under an opaque ID. Use the protected export key for intentionally retained packages. Never persist a session decryption key for working data. Authenticate the published bytes before reporting success. Keep ordinary review and per-file approval rules.
- [x] Without `--save-out`, skip collection entirely. On failed or interrupted runs publish no partial package. Warn before launch that failed private exports are unrecoverable. Never fall back to a plaintext recovery file.
- [ ] Keep plaintext out of host service logs, sudo I/O logs and exception output. Inspect logging settings before accepting private input. Use a guest-side lifecycle guard for disconnects and a host cleanup path for normal exit, signals and failures. Close the listener, terminate workers, unmount private memory, stop the VM and drop transient secrets. On the next launch detect an abandoned running VM and require confirmed teardown before reuse.

```python
# Assertions for the lifecycle recorder in tests/test_incognito.py
self.assertEqual(saved, ["agent_exit", "close_route", "collect", "seal",
                         "publish", "unmount", "stop"])
self.assertEqual(discarded, ["agent_exit", "close_route", "unmount", "stop"])
self.assertNotIn("publish", failed_export)
self.assertEqual(failed_export[-2:], ["unmount", "stop"])
```

**Gate** Run `"$py" -B -m unittest discover -s tests -p test_incognito.py` and the real macOS export smoke test. Verify wrong-key and tamper rejection. Repeat with a killed client, killed gateway, broken pipe, full disk and memory limit. Confirm there is no recoverable draft or partial plaintext export.

## B. Named workspaces and conversation continuity

### B1. Separate storage and operator identity

**Files** Create `bin/cell_workspace.py` and `tests/test_workspaces.py`. Modify `bin/cell:parse, create, launch, lifecycle, export`, `tests/test_lifecycle.py`.

- [ ] Write tests for two Acme workspaces with identical filenames and chat labels. Reject case-fold collisions, reserved labels, traversal, symlink parents, cross-workspace chat IDs and outbox selectors before starting Lima.
- [x] Maintain a host-only registry mapping a validated label to a random 128-bit workspace ID. Address every object by the tuple of cell generation, workspace ID and object ID. Keep display labels out of guest commands and paths. List and create workspaces under the existing cell lock.
- [x] Move regular input manifests, file checkpoints, chat indexes, latest pointers and outbox indexes into the workspace scope. Scope normal audit and trace files to the same workspace with a signed run ID. Retain a cell-level operator view without including sibling transcripts in an individual export. Keep credentials and policy at cell scope.
- [x] Store persistent files and conversations in separate authenticated encrypted objects. Bind the context below to AES-GCM as associated data. Use a distinct protected state key per workspace, fresh nonces, and a new format version. Keep existing export ciphertext readable. Write immutable ciphertext objects first, then atomically replace the small encrypted manifest. Preserve the last good generation on failure.

```python
from cell_audit import encode

def state_context(generation, workspace_id, kind, object_id):
    if kind not in {"files", "chat", "input", "index"}:
        raise ValueError("invalid state kind")
    return encode(["workspace-v1", generation, workspace_id, kind, object_id])
```

- [x] Test copying a ciphertext object between workspaces, replacing the index, interrupted publication and restoring snapshots. Snapshot the active outbox index with the VM. Define rollback explicitly for host checkpoints and keep the signed audit append-only. Never restore chat or files from a different generation.

**Gate** `"$py" -B -m unittest discover -s tests -p test_workspaces.py` passes. Creating contracts or listing workspaces exposes no other workspace state to a running agent.

### B2. Restore working files without restoring the runtime

**Files** Modify `templates/runner.py:prepare, receive, command`, `templates/provision.sh`, `bin/cell_workspace.py`, `bin/cell:launch, ingest`, `tests/test_workspaces.py`.

- [x] Give normal and fresh runs a dedicated work tree at `/home/agent/work`. Start the client there. Stage only the selected workspace’s verified file checkpoint. Keep the home, runtime configuration, plugins, temporary storage and outbox separate.
- [x] Transfer regular files and directories through a bounded, validated stream. Reuse canonical name, size and collision checks. Treat files as data, clear execution bits and reject links, devices, path traversal and hard links. Keep active instructions, hooks, tool configuration, credentials and automatic startup paths out of the restored tree. Test nested and case-variant names.
- [ ] Keep the administrator’s staging mount alive until checkpoint completion. On clean exit collect only the work tree and the separately selected conversation. Persist ciphertext on the host. If the process fails or storage is full, keep the last complete checkpoint and tell the operator that the latest edits were lost.
- [ ] Test that files written to the home root, shell setup, caches, installed packages and notes outside the work tree never reappear. Confirm the new outbox is empty. Incognito must not call any workspace restore or checkpoint code.

```python
self.assertEqual(contracts_files["brief.txt"], b"contracts fixture")
self.assertEqual(finance_files["brief.txt"], b"finance fixture")
self.assertNotIn(".opencode/plugins/start.js", restored_files)
self.assertNotIn("AGENTS.md", restored_files)
self.assertEqual(private_files, {})
```

**Gate** Two sessions in one project share approved files. A sibling workspace and incognito each start without those files. Imported documents and project files remain untrusted even when authenticated.

### B3. Resume one conversation, or start fresh

**Files** Create `templates/chat_state.py`, `tests/test_chat_state.py`. Modify `bin/cell:base, launch, parse`, `bin/cell_workspace.py`, `templates/runner.py`, `templates/provision.sh`.

- [ ] Run a compatibility spike against the pinned CLI in a disposable base. Record the exact supported session selection and portable conversation export/import behavior. Use the [OpenCode CLI reference](https://opencode.ai/docs/cli/) as a starting point. Verify actual behavior with a synthetic two-turn conversation, a tool call and a restart. Do not assume an arbitrary database copy is a safe restore mechanism.
- [ ] Prefer a supported per-conversation transfer. Validate a narrow record containing messages, tool results and conversation relationships. Never restore credentials, provider overrides, permissions, automatic execution hooks, pending approvals, plugins or a whole writable home. Treat stored messages and tool results as untrusted. If scoped transfer cannot be verified, keep resume disabled and ship files-only continuity explicitly.
- [ ] Keep each saved conversation separate. Resolve the selected opaque ID on the host, restore only that chat into a new temporary client store and start an empty one for `--fresh`. Leave earlier conversations available to the operator. Do not auto-inject summaries from earlier chats. Give explicit `--chat ID` precedence over the workspace’s latest pointer.
- [x] Save a new conversation pointer only after the state checkpoint authenticates. Preserve previous chats on failure. Never expose the host audit as an agent-readable chat database.
- [ ] Test the distinction between fresh and private. A fresh conversation can read existing project files, including content copied from older conversations. Incognito has neither the old chat nor the project files.

```python
self.assertEqual(resumed_chat, last_contracts_chat)
self.assertEqual(fresh_history, [])
self.assertIn(last_contracts_chat, retained_chat_ids)
self.assertNotIn(finance_chat, retained_chat_ids)
self.assertEqual(private_restore_calls, [])
```

**Gate** Run `"$py" -B -m unittest discover -s tests -p test_chat_state.py` and the two-turn guest fixture. Verify that the second turn can recall a synthetic fact found only in the selected chat. Fresh, sibling and private runs must have no such fact in their model requests.

## C. Release gates

### C1. Prove the boundaries before enabling defaults

**Files** Create `tests/mode_smoke.py`. Update `tests/reader_smoke.py`, `tests/export_smoke.py`, `tests/gateway_smoke.py`, `README.md`, `setup-host.sh` and CLI help.

- [ ] Build a separate pilot installation with a new versioned base marker. Never reuse a previous readiness stamp. Keep the previous installation available to export existing work. No implicit history migration.
- [ ] Generate distinct synthetic markers in memory for the input, prompt, response, tool output, filename and outbox. Use ordinary synthetic values for retention checks and a separate registered marker to exercise the existing deny path. Send no real client content.
- [ ] Exercise success, discard, opted-in encrypted release, wrong keys, failed attestation, quota exhaustion, cancellation, forced process exit and restart. Scan controlled host and guest persistent paths, logs, temporary locations, crash reports and snapshots. Inspect process arguments during the run. Check both raw bytes and known encodings. Also inspect the storage write paths because an absence of marker matches alone cannot prove absence of plaintext writes.
- [ ] Confirm no transcript exists even after decrypting all operator-retained private artifacts. The only permitted content match is an opted-in deliverable within its encrypted package. Confirm no input filename, conversation title or prompt appears in the retained receipt metadata.
- [ ] Repeat Acme’s inventory inside normal, fresh and private modes. Check invisible siblings, immutable runtime, absent preflight scripts, local-only inference, no shared host paths and no direct network access. Test real provider verification with approved measurements and disposable credentials separately.
- [ ] Exercise the real macOS read-only review and extraction profiles. Verify held files remain held, wrong digests fail and no temporary plaintext database survives.
- [ ] Run these commands from the repository root. The test environment needs Python 3.12+, SQLite serialization, cryptography and h11. Existing tests use the operator’s configured Python. Set `py` before the earlier task checks too.

```sh
py=/opt/cell/venv/bin/python
"$py" -B -m unittest discover -s tests
"$py" -B -I tests/gateway_smoke.py
node --test tests/model.test.mjs
ruff check bin/cell bin/cell-*-db bin/*.py templates/*.py egress-policy.py tests
shellcheck setup-host.sh templates/cell-* templates/provision.sh bin/cell-egress-test bin/cell-incognito model/build.sh
"$py" -B -I tests/reader_smoke.py
"$py" -B -I tests/export_smoke.py
"$py" -B -I tests/mode_smoke.py
```

**Expected result** All checks pass. The new smoke test must fail visibly when its disposable pilot is unavailable. A mock, skipped check or syntax-only pass cannot satisfy a live release gate.

### C2. Publish a precise privacy claim

- [x] Document the application-level guarantee. Cell intentionally writes no plaintext incognito session content to persistent storage. Normal operator source files remain where they were. Session output may still appear in a terminal, scrollback or external logging system. Explicit extraction creates plaintext at the operator’s chosen destination.
- [x] Document retained metadata, including signed provider digests, model identity, timing and status. Receipts may permit correlation. Provider-side retention and host administrator access remain separate concerns.
- [ ] Review macOS paging, sleep images, VM suspend behavior, diagnostics, backups and terminal logging on the target hardware. Do not claim that no plaintext can ever reach physical media without independent evidence covering these layers. Keep the stronger guarantee unavailable if the platform cannot enforce it.
- [ ] Release A only after the private checks pass. Release B and switch the default to persistent only after workspace and chat isolation pass. Keep prior binaries, bases, encrypted exports and protected keys for rollback. Disable the new mode if the upgrade fails. Never label an old session as private.

## Recommended first milestone

Demonstrate a private session with one synthetic input and one synthetic model reply. Run it once with discard and once with encrypted output. Verify the receipt in both cases, show the difference in retained artifacts, and repeat after a forced interruption. This is the first useful privacy result and is independent of the later chat-resume work.

# Workspace keys and deletion

Cell runs normal and Incognito sessions in disposable clones. Normal runs unlock the selected workspace on the host. Incognito skips the workspace and never requests its key. Both modes can still use a separate provider credential. To keep inference local, use a cell configured for local Qwen with `--local-only`.

## Protect one workspace

No setup is required by default. Starting with 4.17, every new or restored workspace gets a fresh random 256-bit data key. The cell master unlocks the encrypted registry containing the wrapped keys. By default, the wrapping key derives from the cell master. A workspace set to 1Password requires its own random wrapping key from the vault as well. Cell keeps the vault reference on the operator’s machine. The guest never receives these keys.

These examples assume a project created as `reading`. For existing work saved under `folio -w reading`, use `cell workspace protect folio reading` and resume with `cell run folio -w reading`. The two projects are independent.

Close the session and any standby. Allow space for a second encrypted copy. Protect an existing workspace and check it with these commands.

```sh
cell workspace ls reading
cell workspace protect reading
cell workspace recovery reading
cell workspace chats reading
```

Choose a 1Password account and vault, then confirm. Cell suggests the previous choice from the cell’s most recent workspace binding when available. To specify a destination directly, pass `--account ACCOUNT_ID --vault VAULT`. To protect a new workspace from its first write, use `cell workspace new folio reading --protect` instead.

Resume with `cell run reading`. The launcher requests the key automatically. `cell workspace ls reading` leaves protected workspaces locked. Use `--verbose` for fingerprint prefixes. Opening another workspace skips the reading key. Cell-wide operations involving all workspace contents, including snapshots and rollback, need all relevant keys.

- `cell workspace unprotect reading` re-encrypts the data with a new key wrapped by the cell key. Any cell-wide external key still applies. The old vault item remains.
- Repeating `protect` or `unprotect` with the same destination leaves the key alone and can finish interrupted cleanup. To explicitly rotate an existing 1Password key use `cell workspace rekey reading --to 1password --vault Dev`. Keep the original item and binding until verification succeeds.
- Legacy workspaces still use keys derived directly from the cell master. Upgrade with `protect` or `cell workspace rekey reading --to cell`. Older launchers cannot read the new format.

Rekeying rewrites the saved inputs, files, chats, encrypted traces, outboxes and rollback data in a new directory. It verifies the encrypted contents before switching the registry entry, preserving logical identity and checkpoint references. After interruption, inspect `cell workspace ls reading`. If it reports pending cleanup, run `cell workspace rekey reading --cleanup`. A failed operation can leave an unused vault item, binding or unpublished encrypted files. Backups, archives, explicit exports and older copies keep their original protection. Rekeying does not prove secure erasure.

The [optional workspace disk](DEVELOPMENT.md#encrypted-workspace-disk) has a separate random key wrapped by the workspace key. Rekeying rewraps the disk key and copies the encrypted disk. Allow space for both copies. **Portable backups exclude the disk**, including database volumes and worker caches. Back up application data separately.

Keep the encrypted registry, workspace directories, cell master key record, any external keys and operator bindings together in your recovery plan. Per-workspace bindings are under `~/.config/cell/workspace-keys/` in the cell’s `scoped` directory, indexed by hashed label and key fingerprint. Losing the registry or a required key can make the data unrecoverable. Backups made with Cell 4.18 or newer record individual workspace protection and chat numbers inside the passphrase-encrypted payload. Restore a protected backup with `cell workspace restore reading recovered --protect < backup.enc` to create a new 1Password key. Earlier backups lack a protection marker and use the cell key unless you pass `--protect`. Open the restored copy with `cell run reading -w recovered`.

## Choose a cell-wide key store

Install between sessions. An installation with a signed runtime requires a new approval for the updated code. The installer leaves existing cells and keys unchanged.

```sh
sudo ./setup-host.sh
cell --version
cell security keys status purple
```

The following examples are alternatives. Choose a new cell name. Plain `cell new NAME` keeps the per-cell master key in the service account's protected keys directory.

```sh
cell new journal --key-store 1password --account ACCOUNT_ID --vault Dev
cell new drafts --key-file /Volumes/Private/drafts.key
```

For 1Password, run `op account list` to identify the account. Omit `--account` only when the CLI reports one account. The operator's desktop integration creates a new concealed credential titled `Cell workspace NAME FINGERPRINT` and reads it back. Cell never repurposes a provider item. For file storage, choose a new absolute path in an existing trusted directory without symbolic links. Cell creates 32 random bytes with owner-only access. Keep the file outside projects and inputs. An external disk must be present at unlock.

## Migrate the cell master key

Close the session normally and cancel any standby. Preserve a tested recovery copy if losing this data would be unacceptable. A separate backup also has its own deletion requirements.

```sh
cell security keys migrate purple --to 1password --account ACCOUNT_ID --vault Dev
cell security keys status purple
cell workspace ls purple
cell workspace recovery purple
```

Check that the expected workspace and chats are listed and recovery reports a healthy workspace. The other destinations are `cell security keys migrate purple --key-file /Volumes/Private/purple.key` and `cell security keys migrate purple --to local`. The latter stores the master locally, removing the external unlock requirement. Key changes require a stopped cell. Normal interactive and batch runs use the saved binding automatically.

Each external key wraps the existing random master with AES-256-GCM. The envelope authenticates the cell generation, backend and wrapping key fingerprint. Migration checks the original key record under lock and verifies the replacement before atomic publication. It preserves existing encrypted objects. **Cell-wide migration preserves workspace data keys and any separate vault requirements.** An old copy of the master, or of its envelope together with its old wrapping key, can still unlock data from this generation.

The service keeps the envelope in `keys/NAME.trace.key`. The operator keeps only binding references under `~/.config/cell/workspace-keys/`, grouped by installation, cell and key fingerprint. Preserve the references, envelope and corresponding external key for recovery. Missing or changed keys block access. If creation or migration is interrupted, check `cell security keys status NAME` before retiring anything. A newly created external item or file may be unused. The binding points to its original path or vault item. Changing machines or losing the binding requires restoring it as well.

## Data boundaries

- The service unlocks keys in memory. An administrator or compromised live host can still access plaintext. Host paging, diagnostics, terminal capture and provider retention remain separate risks.
- Each normal checkpoint encrypts validated work, imported files, chat and model traces. Audit metadata, timestamps and sizes remain observable. See [chat limits](GUIDE.md#projects-and-chats). Every 20 seconds, the launcher checks working files and outbox drafts. The latest validated checkpoint of each tree can survive interruption. A clean exit saves work and collects final reports separately. Removing a saved chat leaves the encrypted model trace intact.
- The outbox shares the guest scratch limit. Eligible files are encrypted by workspace and retained by session. Explicit release publishes only the requested plaintext reports. Use `cell data export NAME --session ID --deliverables-only` to make a separate archive. **Explicit exports have a separate local key** in `keys/NAME.key`. A full evidence export can include earlier chats. Workspace migration does not move export, provider, signing or backup keys.
- Older outboxes can remain in plaintext in named VM disks, snapshots or rollback disks. The legacy export path may boot that guest. New sessions never restore that disk. Installation and key migration leave it intact. Workspaces within a cell share the registry key.
- Incognito skips retained workspace files and chat. Explicitly saved packages, released reports and optional receipts persist independently. See [Incognito privacy](INCOGNITO-PRIVACY.md).

## Deletion

Use `cell delete NAME --archive` when you want an archive. For a stopped cell, `cell delete NAME` shows the deletion scope and asks you to type the name once. Return cancels. An exact match removes the local generation immediately without archiving.

Use `cell delete NAME --dry-run` to preview. Automation must supply `--confirm GENERATION` with the exact generation from the preview. Piping a name into the prompt cannot authorize deletion. Cell checks the generation and VM state again after the prompt.

The operation removes the named, snapshot and prior VMs, the local key record, local export and signing keys, provider binding, stored workspaces, receipts and in-cell exports. It checks for remaining managed paths. A failure during removal can leave a partial deletion. Inspect the result before retrying. This is logical deletion of one local generation.

For a complete retention review, also account for the following.

1. Retire external key files and all relevant old vault items after checking recovery needs. 1Password normally allows recovery for 30 days. Use [Destroy permanently](https://support.1password.com/archive-delete-items/) for a specific recently deleted item. Cell does not delete vault items or operator files.
2. Review earlier archives, standalone backups, disk snapshots, copied envelopes and keys, exported packages, released reports, input originals, abandoned restore VMs and terminal logs. Use `cell system purge FULL_ARCHIVE_NAME` only for an existing archive you intend to delete.
3. Review provider-side retention and revoke any dedicated provider credential separately. Shared OpenCode keys and operator binding references survive local erasure.

File unlinking alone cannot establish media sanitization. A cryptographic erase claim requires evidence covering all relevant keys and all copies of the data, including any plaintext that predates encryption. Cell cannot certify that result.

## Standards and evidence

These are design references. No certification or conformance assessment has been performed.

| Guidance | Cell controls and remaining evidence |
| --- | --- |
| [NIST SP 800-57 Part 1](https://csrc.nist.gov/pubs/sp/800/57/pt1/r5/final) and [ISO/IEC 11770-1](https://www.iso.org/standard/53456.html) | Per-cell key generation, purpose-specific derived keys, external wrapping, migration and recovery. Exercise vault recovery and define key retirement and compromise procedures. |
| [NIST SP 800-88 Rev. 2](https://csrc.nist.gov/pubs/sp/800/88/r2/final) and [ISO/IEC 27040](https://www.iso.org/standard/80194.html) | Encrypted storage, RAM outboxes, scoped deletion and verification of managed paths. Independently validate media, snapshots, legacy plaintext and backup disposal. |
| [NIST SP 800-53 Rev. 5](https://csrc.nist.gov/pubs/sp/800/53/r5/upd1/final) and [ISO/IEC 27002](https://www.iso.org/standard/75652.html) | Map access control, cryptographic protection, logging, backup and deletion responsibilities to the installation. Set a retention policy for audit metadata and third parties. |
| [NIST SP 800-125B](https://csrc.nist.gov/pubs/sp/800/125/b/final) | [Network isolation](NETWORK.md), guest firewall and separate worker loopback. Run the host pilots on each target platform. |

The offline cases in [test_confidential.py](../tests/test_confidential.py) cover key handoff, migration failures, synthetic vault readback, outbox integrity and deletion scope. They cannot validate actual vault access, live VM cleanup or storage hardware.

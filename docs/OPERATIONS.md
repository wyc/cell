# Cell host checks and recovery

Run these commands from the Mac. Install updates between sessions. A command that reads live deployment evidence contacts external verification services. All other checks here run locally unless you build a fresh base or start a real model session.

## Before confidential work

```sh
cell model trust acme
cell security network acme
cell system doctor --privacy
cell workspace recovery acme
```

Each accepts `--json`. The trust report identifies local approval or administrator configuration, model and gateway pins, launch combinations and evidence lifetime. The privacy report summarizes host settings. Unknown means the tool could not determine a setting or the observation is outside its scope. Recovery takes the cell lock and authenticates the selected workspace and available audit chain. A healthy workspace can have no audit. Check `failed` and run `cell data verify acme --require-locked` when a successful inference audit is required.

The [network report](NETWORK.md) checks effective Lima settings without sending traffic. A blocked configuration may require a stopped-cell repair before a live test.

### Model approval

`cell model trust acme --live` requests fresh hardware evidence and compares the returned deployment with the saved rules. It sends the configured model name and a nonce. It requires no provider credential or prompt. It never saves pins. A missing approval, a mismatch or a failed verification returns a nonzero status. A mismatch on the selected deployment does not establish the status of other provider instances.

Automatic rotation is a separate administrator decision. [Enrollment](GUIDE.md#automatic-near-rotation) accepts any hardware-verified deployment for the two named routes. Both compose and launch digests remain mandatory. In this mode the baseline is informational. A live status of `accepted` indicates hardware verification under the standing approval. Policy digests distinguish these records from earlier exact-pin records. Historical pins cannot authorize a new request. An automatic policy also accepts a previously used software version if it can still pass fresh verification.

The standard approval retains the two compose hash lists. For a reviewed installation an administrator can also include a nonempty `deployments` array in the applicable model's policy object. Each item contains exactly four lowercase 64-character hex digests.

| Field | Bound value |
| --- | --- |
| `compose` | Model configuration, also required in the model compose list |
| `gateway` | Gateway configuration, also required in the gateway list |
| `modelLaunch` | SHA-256 of the model launch fields described below |
| `gatewayLaunch` | The same measurement for the gateway |

Exact-pin verification checks all four in one combination. The v4 launch digest covers quote bytes 48 through 519 inclusive. The v5 digest covers the ASCII prefix `cell-tdx-quote-v5` followed by one zero byte, the six-byte type and size descriptor, the first 472 bytes of the report body, and any extension after the first 584 body bytes. Both formats check RTMR3 replay, the nonce and the attested key separately. Intel DCAP receives the complete, unmodified quote. A v4 approval cannot authorize a new v5 measurement. Changes in platform measurements can require review. The extra digests provide continuity for those fields. Loaded weights, administrative interventions, software provenance and data retention require independent evidence. Keep review records outside the service account. A live response alone is insufficient grounds for approval.

For an administrator policy with four-pin rows, close all Cell sessions and use `cell model trust NAME --rotate` after reviewing the deployment. Add `--incognito` to select the disposable route. The change applies across the installation to that model. When multiple rows exist, choose the one to replace. The operator must type the displayed approval. Cell checks the live deployment again as the service user, takes the registry and cell locks, checks the original policy bytes and atomically replaces the file. A busy cell, failed verification or changed deployment cancels the update. No provider key or prompt is needed.

During a rolling deployment, `cell model trust NAME --add` keeps all existing approvals and adds the verified four-pin combination after review. An already approved observation leaves the policy unchanged. Keep both deployments only while both remain trusted. List the active numbers with `cell model trust NAME` and use `cell model trust NAME --retire NUMBER` to remove one. Retirement requires a live match for another approved deployment and cannot remove the last one. Both commands use the same approval, second observation, locking and backup steps as rotation. A policy can have up to 64 active combinations.

Cell saves a root-only backup and retains up to 64 prior policies per model for audit verification. The active gateway receives only the active policy. Workspace history and retained private receipts are checked against the policy digest signed into each record. A rotated policy cannot erase failed attempts or make an incomplete audit pass. Keep independent signed checkpoints. See the [deployment review and rollback procedure](research/NEAR-APPROVAL.md).

### Comparing DeepSeek deployments

Run `./scripts/check-near qwen-abliterated` from the checkout to test one model. Use `./scripts/check-near --help` to list shortcuts offline or omit the shortcut to compare all seven. The diagnostic uses the repository verifier, contacts attestation services without a credential or prompt, and reads the installed policy. It does not change the policy or start a guest.

The diagnostic prints the HTTP status, gateway quote format and up to four model quote formats before verification. These fields can help diagnose missing data, unexpected lengths or a different quote version. Only the hardware verdict covers verified measurements. The comparison reports the first verified replica for each model and exits nonzero if either fails verification or falls outside its active policy. An observed mismatch does not identify every replica. During inference Cell continues checking candidates until one satisfies the complete policy or all fail.

The diagnostic runs synthetic verifier tests before contacting NEAR. Cell accepts exact quote lengths and one padded TDX v4 layout observed on NEAR. The certificate chain can vary in size. Observed buffers include 4,936 bytes in 5,006 and 4,940 bytes in 5,010. For the padded layout, the nested certificate lengths must agree and exactly 70 zero bytes must follow the declared quote. The verifier passes the original buffer to DCAP. Each eligible model candidate must also supply its own CPU and GPU evidence.

After a successful NEAR turn, the gateway schedules one background renewal per used attestation. The initial lead is ten minutes. After a throttle or transient renewal failure, the next lead can grow to twenty minutes. It decreases by two minutes after each first-attempt success until it reaches the initial value. The lead never exceeds a third of the evidence lifetime. Idle sessions do not refresh repeatedly. Each check has a 90-second worker limit. Transient network and collateral failures get at most two retries while the old evidence remains valid. Renewal uses the active policy and a fresh nonce, with no model prompt, provider key, quota charge or inference receipt. A refreshed result stays in memory until a normal turn uses it. Private sessions keep it in memory throughout. The worker checks the lifetime and deployment policy again on each request. macOS can use valid cached evidence during renewal. Linux queues calls on the shared broker.

`cell inspect NAME` shows renewal status separately from the last failed inference. `scheduled` means the timer is armed, `checking` means verification is underway and `ready` means a renewal succeeded. `deployment_unapproved` identifies a verified deployment outside the current approvals. OpenCode receives a generic operator approval message. Provider names, measurements and host commands stay on the operator side.

If `cell inspect NAME` shows an expired attestation, the next request needs a fresh verification. A `quote_format` failure means the verifier rejected the quote structure. An `attestation_collateral` failure means it could not retrieve verification data such as a certificate or revocation list. The diagnostic identifies requests to AMD KDS, Intel PCS, Phala PCCS and NVIDIA NRAS as they begin and reports observed HTTP failures and transport errors without exposing paths or hardware identifiers. A failed fetch can be retried by the SDK. Wait for the final verdict, which has a 90-second limit per model.

These failures do not call for rotating pins. For `attestation_rate_limit`, leave the session open and wait for the countdown in `cell inspect NAME` to end. When the AMD certificate service returns HTTP 429 and the SDK cannot finish verification, Cell stops checking additional replicas. It rounds the retry interval up to one, five, fifteen or sixty minutes, with a one-hour cap. Another throttle doubles the previous pause up to that cap. A successful renewal clears the backoff. During the cooldown, requests may use still-valid evidence. Once it expires, requests stay local and consume no quota until the cooldown ends. This timer applies only to the running gateway. Independent diagnostics and other sessions can still make requests. Avoid polling live trust checks.

For other failures, run `cell model trust NAME --live --json` once to check the installed verifier. A match or automatic acceptance means the sampled deployment passed its configured policy. A live trust check alone does not refresh the running session's evidence.

A changed gateway TLS key discovered within the first 20 seconds before sending a cached request allows one fresh attestation and encryption attempt. A request waiting more than 100 seconds for the gateway is declined before submission, without using quota. Submitted requests retain their separate worker deadline. A conflict or a key change during receipt lookup clears the stale route for the next turn. The shim retries a transient receipt lookup up to twice within a 15-second budget, using the same completion ID and gateway key. It never resends inference on a lost connection or failed signature. A failed receipt lookup can still incur provider charges. A strict policy mismatch triggers at most one extra report sample, then a 60-second pause without additional quota charges.

### Response and receipt failures

A temporary NEAR discovery fetch failure or HTTP 5xx gets one further discovery attempt with a new nonce after 500 ms. No prompt is submitted in that step. After both attempts fail, look for `attestation_unavailable` in `cell inspect NAME`. Wait for the verification service to recover. Keep the existing approvals. A failed background renewal can leave earlier evidence usable until its original expiry. Adding quota can restart an idle renewal that stopped at the previous request limit.

Run `cell inspect NAME` while the session is open. Hardware evidence describes the deployment. Each reply still needs its own checks. The relay withholds a failed reply, and the request may have been billed. A new prompt starts a separate request.

| Live counter | What failed |
| --- | --- |
| `stream_incomplete` | The encrypted stream ended without both the terminal frame and the completion marker. |
| `response_format` | The envelope, completion ID, event sequence or final count was invalid. |
| `response_decryption` | Cell could not authenticate or decode an encrypted frame. |
| `receipt_unavailable` | Cell could not retrieve the receipt. Transient lookup failures have a bounded retry budget. |
| `receipt_format` | Cell could not parse the receipt or required fields. |
| `receipt_signer` | The signing identity or signer type differed. Cell discards cached evidence and checks again on the next request. |
| `receipt_coverage` | The signed text did not match the selected model and exact request and response bytes. |
| `receipt_signature` | The signature check failed. |

For repeated failures, record the counter name and both version numbers. Keep the existing trust policy. Older gateways combine several causes under `verification`, and upgrading cannot reconstruct the missing details.

### Recovering a report during an outage

After exit, use `cell export NAME --list` to see completed outbox paths and sizes. Use `cell export NAME FILE DEST` to copy a file, or `cell data export NAME --session ID --deliverables-only` for an encrypted package. A normal clean exit after failed requests can still save files and completed turns.

On pre-4.11 installations with a named Purple VM only, an administrator can explicitly recover a plaintext copy during an active normal session with `./scripts/rescue-report`. Run it as the operator from this checkout. It reads only `report.md` from the current worker's outbox or, if absent, the top of its working directory. The latter can contain restored work. It validates the file and writes a checked copy to a fresh private directory under the operator's home. This manual copy is untrusted text and carries no evidence of inference or completeness. It does not repair or erase any audit failures.

[NEAR's model attestation guide](https://docs.near.ai/cloud/verification/cloud-api/model-attestations) also describes `dstack_attestation`, which can carry AMD SEV-SNP or Intel TDX evidence. Cell uses the bundled NEAR inference SDK 0.5.0 when this field is present. A failed dstack check rejects that candidate even if there is also a standalone quote. The verifier requires the fresh nonce, TLS fingerprint binding, Ed25519 key, verified NVIDIA evidence, an up-to-date CPU verdict and an authenticated compose configuration. The gateway still requires its own verified TDX quote and a matching TLS peer.

In strict mode, dstack inference requires an exact deployment row. The Intel launch pin uses the TDX rules above. The AMD pin is SHA-256 of the ASCII string `cell-dstack-snp-v1`, one zero byte and the 48 verified SNP launch measurement bytes. Cell rejects a missing or all-zero SNP measurement. The SDK may fetch certificate and revocation data from AMD KDS or Intel collateral services, as well as GPU verification data from NVIDIA. These checks run on the host. The guest receives no provider credentials or additional network access.

### Account and file boundaries

The macOS gateway sandbox covers the inference subprocess too. It blocks data reads under Cell's key, cell, log, archive, Lima and service home directories, with explicit exceptions for the current credential file if used, marker registry, selected signing key if used and retained scope. Default incognito grants no workspace read access. Writes go to the selected retained scope, the quota socket and the null device. This restriction covers the gateway. The host launcher manages all cells in its installation.

For a new isolated engagement, pick a new lowercase name of 2 to 16 characters, beginning with a letter. The following example creates a separate service identity, Lima home, base and key store. It leaves the default installation in place.

```sh
sudo ./setup-host.sh --dedicated matterone
tool=/opt/cell-matterone/bin-public/cell
"$tool" new matterone
"$tool" credential matterone
"$tool" trust matterone
```

Repeat the same installer option for updates. Use a separate provider key and set provider-side spending limits. Separate installations cannot compare credentials across accounts. The same Mac administrator and operator still have authority over both. A new installation requires its own base and policy. Two-cell tests require a shared disposable test installation. A dedicated account does not migrate existing data automatically.

If the provider rotates a key linked to 1Password, update the existing vault item, close the session and run `cell model auth acme --rebind`. This explicitly replaces the stored fingerprint with the key read from the existing binding. It checks for duplicates within the installation. Verify the replacement before revoking the old key at the provider. Changing a local fingerprint cannot revoke an upstream credential.

### Mac privacy

The Mac report lists FileVault, System Integrity Protection, current swap and compressor observations, sleep mode, kernel core dump setting, Time Machine inclusion and snapshot status. The launcher sets the process core limit to zero for the operator and service. The kernel setting is system-wide. Terminal capture, crash reports, unified log contents and sleep image contents remain unverified.

An included directory is eligible for backup. Confirm destination encryption, access and retention separately. Backing up ciphertext with its keys can give the backup operator access to the contents. Consider independently protected workspace backups before excluding service paths. The check makes no settings changes and deletes no snapshots.

## Base approval

Use the [release qualification and rollback procedure](RELEASE.md) for an RC. It checks the installed runtime against the checkout before starting pilot VMs.

Use `bash scripts/check-release.sh` in the repo to run the offline suite on macOS with the installed Python environment, local model build dependencies and local OpenCode. Repeat [the disposable pilot checks](GUIDE.md#offline-pilot-checks) for each candidate release. The suite uses no production prompts or provider keys.

New builds use the NodeSource [signed APT repository](https://github.com/nodesource/distributions/blob/master/scripts/deb/setup_22.x) with Node.js 22.24.0-1nodesource1. The build fetches its repository key over HTTPS. It checks the OpenCode 2.4.3 CLI tarball against the SHA-512 value from cached npm metadata. The guest records installed package versions and its executable digest in `/var/lib/cell-build`. Older bases lack this inventory. Ubuntu updates, the Lima image, repository key delivery and npm platform dependencies still affect a clean rebuild. Retain the actual reviewed image. Byte-identical regeneration has not been established.

1. With the base stopped, run `cell image build --manifest > candidate.json`. It reads the disk, optional basedisk, Lima YAML, installed Cell Python sources, templates and model runtime. Keep the manifest alongside the build evidence.
2. Compare those digests with independently reviewed artifacts. Use a separate trusted signing environment with Python and cryptography. Run `python3 scripts/sign-base.py candidate.json release-key.pem > base.signed` with an Ed25519 private key. Keep that private key outside Cell and preferably off the Mac.
3. Independently authenticate the matching PEM public key. Install the public key as `/opt/cell/base.pub` and the signed manifest as `/opt/cell/base.signed` with root ownership and mode 0644. Use the installation's own root for dedicated deployments. The presence of either file requires both.
4. Run `cell image build --verify`. Cell compares image and runtime before new clones. Session startup checks the installed runtime against the same approval. An existing clone's writable disk is separate from the approved base.
5. Prepare updates in a separate installation. Signed installations refuse in-place base refresh. Keep the known-good deployment for fallback. A runtime update without a matching approval blocks launches.

This is local image approval. The Mac, installer, host runtimes, service launcher, signer and operator remain trusted. Cell cannot defend against an administrator replacing both the verifier and trust anchor.

## Worker approval

For a signed installation using Folio or Purple, review the multi-architecture registry, including the rollback versions and native layer and tree digests. On the signing machine use the same Ed25519 release key as the base.

```sh
python3 scripts/sign-base.py --workers templates/workbench-images.json release-key.pem > workers.signed
```

Distribute the signed registry approval separately from the OCI layout or registry blobs. Install it with administrator ownership and mode 0644 at `/opt/cell/workers.signed` on each destination. Cell requires the approved registry digest to match the exact bytes in the signed local runtime as well. A destination needs its own reviewed base manifest. The signature covers the registry, including its layer digests. It does not sign a registry tag or certify the build process.

Run `cell image build --verify`, `cell image load DIRECTORY` and `cell image verify folio` on the destination. A configured signature without the corresponding base approvals fails closed. Signed installations always clone the approved base directly. Dedicated installations still exclude workers.

## Recovery drill

This drill covers the checkpointed workspace. Portable backups omit the [encrypted workspace disk](DEVELOPMENT.md#encrypted-workspace-disk). For disk-backed projects, also take an application backup of important data in `/data` and service volumes. Verify restoration in a separate workspace before relying on it. VM snapshots and rollback are disabled for cells with a workspace disk.

Use a stopped synthetic cell with a small workspace. Set restrictive permissions and use new file names. Keep copies and passphrases in separate protected locations.

```sh
umask 077
set -C
cell workspace checkpoint pilot > pilot.checkpoint
cell workspace backup pilot > pilot.workspace.enc
cell workspace restore pilot recovered < pilot.workspace.enc
cell workspace recovery pilot recovered
cell workspace checkpoint pilot --check < pilot.checkpoint
```

`set -C` protects existing files from shell redirection. A failed command can leave an empty or partial output file. Check the exit status and verify restoration before relying on a copy. Use `--workspace LABEL` to select the source for backup or checkpoint. Enter a unique high-entropy passphrase at the hidden prompt. Backup and restore process the bounded workspace in memory using scrypt and authenticated AES-GCM encryption. Allow extra RAM for encoding and encryption.

On a replacement machine use the same cell name and a new workspace label. Restored chats resume by default. Use `--fresh` to keep prior chat text out of the next request. Restore publishes the new workspace only after authentication, path and content checks, quota checks and encryption with the destination keys. It carries inputs, saved work files and retained chat. It excludes VM disks, credentials, outboxes, provider evidence, private sessions and old session IDs. Recover exports and independent audit evidence separately. A passphrase authenticates the portable copy. It does not prove the old cell's audit history.

A checkpoint contains signed commitments to the workspace state, ordered session list and audit tip. Retain the token independently. Checking it accepts matching history or an extension with the original prefix. An import or saved chat deletion without a new session changes state and requires review. An intentional rollback may also fail this check. Keep old tokens. The check applies within one original generation and workspace. It cannot detect a rollback to a point after the latest retained checkpoint or defend against a compromised signing service.

| Failure | Action |
| --- | --- |
| Interrupted normal session | Once idle, run `cell workspace chats NAME WORKSPACE` to finish recovery, then `cell workspace recovery NAME WORKSPACE` to check the result. Use `--recover` on the first listing to save completed turns separately. Edits since the last validated checkpoint and incomplete replies can be lost. Conflicting audit data stops recovery. |
| Interrupted incognito run | Stop any abandoned VM. Never resume or publish its partial output. |
| Missing disk | Back up the available workspace and recover to a new installation. |
| Interrupted rollback | Repeat `cell system rollback NAME` to continue the existing journal. |
| Corrupt state, truncated chain or disk full | Preserve evidence, restore capacity and recover to a fresh workspace from a known-good backup. Keep the damaged original for investigation. |
| Provider timeout, failed attestation or gateway exit | Inspect live counters if available. Check trust before retrying. Failed private runs cannot publish an outbox. |

Before unattended deployment, test an actual reboot, storage exhaustion and restore on a second Mac. Define operational alerts, provider budgets and recovery time targets. Preserve the backup and key recovery procedure outside the affected installation.

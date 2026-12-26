# Cell v1 readiness review

> Historical findings from the original installation. File names and line numbers below refer to that revision. See the [current operator guide](docs/GUIDE.md) and [v3 pilot checklist](docs/research/LOCAL-CELL.md) for the updated implementation and outstanding checks.

18 December 2026 · Single-operator Mac · Lima 2.2.1 · mitmproxy 12.3.1

**Use Cell for public or synthetic pilots. Hold confidential engagements.** The VM and host model service make accidental context sharing less likely. Three properties needed for client use remain unproven or contradicted by the implementation. A cell must stay within its own network policy, the agent must only act on verified completions, and reviewing deliverables must leave the operator in control of plaintext and files.

**Immediate housekeeping.** Successful synthetic reads left decrypted databases in private temporary directories. A separate metadata check found eight existing operator-owned `/private/tmp/cell-show.??????/export.db` files totaling 1,400,832 bytes. I did not inspect their contents or remove them. Treat them as potentially sensitive. Review ownership and active use before removing stale copies. This finding establishes unintended retention in the test, with no evidence of access by another party.

## What was built

The original `bin/cell` managed VM and export operations. The separate `attested-shim.mjs` owned the credential and signed decisions. The research plugin supplied inference and attestation libraries. The [v3 architecture](docs/research/ARCHITECTURE.md) moves those functions into this tree.

| Boundary | Current behavior | Assessment |
|---|---|---|
| Workspace | A stopped Ubuntu base is cloned into a Lima VZ VM. The intended single virtiofs input mount is read-only. A non-sudo agent works on guest disk. | Good separation for ordinary work. Actual mounts and guest identity need a check at every start, including old clones. |
| Model route | Plain OpenCode uses a dummy key and the standard API URL. A host proxy routes requests to a local shim that selects one model and encrypts requests. | Sound placement of the provider key. Every cell shares one host principal and provider credential. |
| Inference | The shim verifies TDX model evidence and provider signatures over the wire bytes. The default client configuration disables plaintext fallback. | Non-streaming verification is materially stronger than streaming. Measurement approval and GPU requirements remain incomplete. |
| Evidence | Ed25519 signatures cover host verdicts, including hashes of individual trace records. | Useful tamper detection for records that are present. Coverage, sequence and provenance across a whole run need separate proof. |
| Deliverables | Guest-only outbox, encrypted SQLite package, file hashes, review and extraction commands. | Useful workflow. Host ingestion, plaintext cleanup, package authenticity and overwrite protection need work. |
| Lifecycle | Stop, remove, archive on name reuse, retained evidence and keys. | The original retention, rollback and secure destruction goals remain open. |

The review used the original `TASKS.md`, `LOCAL-CELL.md`, `PLAN.md` and `DESIGN.md`. The [research index](docs/research/README.md) maps these sources to their maintained counterparts.

## Release blockers

### 1. The export boundary starts too late

**Code review** · `bin/cell:959–1064,1089–1123`, `bin/cell-export-db:125–205`

The CLI expands the guest archive onto the host and adds host evidence inside that same guest-supplied tree. The later Python walk takes precautions with links, but earlier copies, redirections and permission changes assume safe destination paths. The top-level outbox and reserved log paths lack that guarantee. The host process doing the work can access every cell's data and keys. An untrusted outbox should never determine where that account writes.

The host has already unpacked the archive before quotas apply. The packer reads each complete regular file before checking sizes and holds all blobs in memory. Directory and special entries escape the file count. The reader rejects blobs over 256 MiB while the writer can accept larger ones. A failed guest directory check can produce an empty outbox, and a failed scan can print “canary clean.”

**Change first.** Stream validated entries into bounded storage in a worker without access to keys or other cells. Require a real outbox directory, keep host evidence separate and treat links as metadata. Reject unsupported entries, duplicate normalized names and quota violations before materialization. Distinguish absent data, transport failure and scan error. Use an immutable export generation and atomically change a pointer after validation. The current remove-then-move sequence preserves the previous export on early failures only. Restrict destinations to a dedicated export area using resolved paths.

### 2. Reading an export retains plaintext and can replace files

**Reproduced** · `bin/cell:1172–1232`, `bin/cell-show-db:204–286`

The EXIT trap references a function-local `tmp` after the function returns. All five successful unsandboxed fixture reads left a decrypted SQLite database, as did the attempted sandboxed read. The directories were mode 0700. Decryption happens before reader sandboxing. Regular-file extraction replaced an existing test file without `--force`. Only the symlink branch checks that flag. Dangerous-name checks also happen before path normalization.

**Change first.** Give a single process ownership of the temporary directory through cleanup, with success, failure and interruption tests. Decrypt only after authenticating the package. Default to a fresh private destination, use exclusive creation, reject links in the destination walk and check collisions and dangerous names after normalization. Apply the same rules to single and bulk extraction.

The reader uses read-only immutable SQLite, a query authorizer and several useful restrictions. Two purported PRAGMAs, `defensive` and `load_extension`, were absent from this Mac's SQLite 3.54.0 pragma list. [SQLite silently ignores unknown pragmas](https://www.sqlite.org/pragma.html). Use supported connection controls and verify effective settings. Bound reads before `fetchall()`, escape terminal output and fail if required sandboxing is unavailable. The generated profile allows broad file reads and additional write locations beyond the selected destination. See [SQLite’s guidance for untrusted databases](https://www.sqlite.org/security.html).

### 3. The network boundary still depends on guest integrity

**Code review and prior machine test** · `bin/cell:354–440,456–487,549–590,656–672`, `egress-policy.py:55–97`, `setup-host.sh:220–249,278–306`

The research reports that VZ NAT traffic did not hit the intended host filter. Per-cell PF enforcement defaults off, and the installed wrapper clears the environment. The doctor checks permission to query PF. Its green status says nothing about filtering a VM. Guest nftables still provides meaningful protection against an ordinary unprivileged process. Startup ignores failures while adding its proxy rule and never validates the complete effective policy.

Separate cells can also be assigned the same saved port while stopped. Startup accepts any listener on the egress port and any successful health response on the shim port. That can mix policy, spend, audit and trace ownership between otherwise isolated VMs. Neither a TCP connection nor loopback identifies a cell. [Lima documents the host loopback mapping](https://lima-vm.io/docs/config/network/user/).

**Change first.** Establish an externally enforceable network path before guest work starts. Verify it from a disposable clone and keep enforcement through shutdown. Reserve endpoints atomically and authenticate each cell and service instance. Fail startup on identity or policy mismatch. Remove the service account's unrestricted root PF command grant or replace it with a narrow helper. A separate account limits exposure of the operator's home, but a shared service compromise still spans engagements.

**Proxy policy.** The proxy listens on all IPv4 interfaces. CONNECT checks the peer, while the model request branch returns before the ordinary peer and method check. Request routing uses `pretty_host`, which [mitmproxy warns may differ from the destination](https://docs.mitmproxy.org/stable/api/mitmproxy/http.html#Request.pretty_host). Bind only where required and enforce peer, destination, port, method and normalized path consistently. Limit the model route to required API operations. A repository rule permits both fetch and push operations in the offline test. Make write access explicit. DNS independently forwards several domains even with an empty proxy allowlist. Treat these permissions as outbound data channels.

### 4. A streamed answer can reach the agent before verification

**Code review** · original plugin `e2ee.ts` lines 148–197, 511–609 and 637–692, `../priv/attested-shim.mjs:269–357`

The non-streaming path checks the receipt before returning success. The streaming path immediately forwards authenticated chunks, then handles a failed final receipt by recording a failure. It still emits the normal completion marker. The stream parser does not require a verified terminal event and matching chunk count on flush. A missing ID can leave the final verification path without a verdict. This is especially consequential when output triggers tools.

**Change first.** Use verified non-streaming responses for locked work, or buffer model output until the authenticated end, count, provider receipt and durable verdict all pass. Treat aborts, missing evidence and transport failures as distinct terminal states. No tool call should be released before those checks. This matches the [NEAR v4 protocol and receipt guidance](https://docs.near.ai/cloud/guides/e2ee-chat-completions) and the tradeoff already identified in the [streaming research](docs/research/TEE-VERIFY.md#what-the-research-observed).

### 5. Locked verification proves less than the policy calls for

**Code review and synthetic verification** · original plugin `verify.ts` lines 289–425, `../priv/attested-shim.mjs:123–155`, `bin/cell:805–916`

The implementation checks nonce and key binding, replays RTMR3, checks compose consistency, verifies model DCAP status and checks GPU evidence when supplied. The cell does not require a GPU payload or pass approved compose hashes. The gateway receives structural checks and a separate TLS probe, while the DCAP call covers the selected model quote. The default evidence cache lasts 12 hours. A cached record missing TCB status can pass cache selection. Compare the stricter policy in the [updated verification policy](docs/research/TEE-VERIFY.md#what-the-locked-worker-checks). The code cannot establish the exact weight bytes or absence of logging.

The CLI checks the host's signed conclusion. It does not independently replay the provider receipt from the package. The verifier prefers a public key beside the audit when one is available. Individual signatures do not bind a complete ordered run, a cell generation or an enforced profile. In a two-record fixture, locked verification accepted one retained signed line alongside both trace lines. It correctly rejected a changed signature and a missing referenced trace. The automatic trace lookup also allows an absent trace file.

**Change first.** Define the required policy, record its digest, enforce the same evidence requirements on cache hits and fresh fetches, and anchor the audit key independently. Bind a unique cell generation, ordered records, final count, trace coverage and file manifest to a signed run summary. Record every attempt including failures. Require a complete linked trace when promised. Preserve the underlying signed receipts and evidence for any independent verification claim.

## Operational findings

| Priority | Finding and evidence | Recommended action |
|---|---|---|
| High | The export encrypts with AES-CBC and PBKDF2 without a package authentication tag. `show --verify` compares blobs with hashes in the same database and skips null blobs. It does not verify audit, trace or metadata. `bin/cell:1106–1118`, `bin/cell-show-db:290–313`. | Adopt a versioned authenticated format and verify the whole package before opening SQLite. Use a supported library or container. [OpenSSL enc does not support AEAD](https://docs.openssl.org/3.5/man1/openssl-enc/). Label file checks and provenance checks separately. |
| High | The operator runs `show`, but the shim launcher changes the cell directory to 0700. The operator could not traverse the observed cell directory. Key directory modes alternate between 0700 at shim startup and 0750 at export, with 0640 export keys under the shared staff group on macOS. `../priv/attested-shim:99–108`, `bin/cell:494,1071–1109`, `setup-host.sh:127–140,278–289`. | Create an operator-only handoff using a dedicated ACL or broker. Keep service keys private. Test the full installed path after a shim restart. Provide a controlled input import too, since the default service-owned inbox is not operator-writable. |
| High | The canary checks only the current token. Another synthetic cell's marker was reported clean. There is no general secret scan. `bin/cell:1046–1064`. | Check all active and retained engagement markers without mounting a marker registry in any VM. Add secret scanning and an explicit human release step. Treat canaries as detection, since an export scan occurs after network activity. |
| High | The default package combines deliverables, plaintext model trace, and network logs. Bulk extraction also writes the network sidecars. Host trace, inputs, keys and archives can survive removal. The guest outbox is lost on VM deletion unless exported. `bin/cell:720–747,997–1044`. | Separate the private evidence vault from a minimal shareable deliverable. Warn before removing unexported work. Define expiration, backup handling, key rotation and deletion for both sets. Never distribute the entire review package as a deliverable by default. |
| High | Every open attempts to remove the OpenCode database and its sidecars. `cell-incognito` dispatches the normal workflow. A full plaintext trace still exists on the host. `bin/cell:673–688`, `bin/cell-incognito:14–24`. | Separate authentication from session storage. Choose persistent or disposable state explicitly, then test reopen and concurrent use. Do not rely on this wrapper for ephemeral sessions. |
| Medium | The base is considered ready on VM state alone, including after incomplete provisioning. Fresh setup writes a proxy file under an agent config directory that the template never explicitly creates. Service enablement and several setup failures are ignored. `bin/cell:435–439,1271–1305`, `templates/provision.sh:33–40,56–95`. | Version the base with a completion marker, verify the installed guest state and exercise a clean rebuild. Preserve the last good base until a replacement passes. |
| Medium | The trace writer can return a hash when overflow or a write failure prevented persistence. The CLI advertises a trace cap it rejects. The helper reports pre-cap counts and counts characters as bytes. `../priv/e2ee.bundle.js:3775–3798`, `bin/cell:943–955`, `bin/cell-export-db:208–233,264–280`. | Fail explicitly on required evidence loss. Expose actual UTF-8 byte counts, stored record counts and truncation state. Take a consistent snapshot before scanning and packaging. |
| Medium | Only creation validates names. Subcommand names may shadow dispatch. Config files are sourced as shell. `--no-strict` is stored while the host always requests UpToDate. `new --audit` does not set the actual host log location. Removal stops services before confirmation. `bin/cell:78–92,243–315,518–528,728–746,1313–1339`. | Use one name validator, reserve commands, parse data-only config, remove ineffective flags and confirm before changing state. Lock concurrent lifecycle operations. |
| Medium | The test script attempts a real firewall flush if privilege unexpectedly exists. Several negative probes count command failures as denials. The model check accepts HTTP error responses and only queries a local model listing. GitHub success depends on a rule. npm and PyPI are untested by the script. `bin/cell-egress-test:26–84`. | Use non-mutating privilege checks. Distinguish blocked, allowed and indeterminate. Assert status and content, run explicit empty-policy and enabled-policy cases, and verify a real signed inference in a disposable environment. |

## What I verified

- The installed five executables, templates, policy and shared `priv` tree matched the working files. Both bundles rebuilt byte-for-byte from the research source using the existing local esbuild installation. The reviewed CLI SHA-256 begins `b0d02995dd79`, E2EE `92d7b9f81a07`, and shim `d48a51f1a85c`. This workspace had no Git metadata.
- The installed `cell doctor` returned ready. Bash syntax passed under system and Homebrew Bash. The Python files parsed and the JS shim passed Node syntax checking. ShellCheck reported warnings including unused variables and dynamic config sourcing.
- The following tests used isolated temporary directories, synthetic files, disposable Ed25519 keys, a local Lima command stub and in-memory mitmproxy requests. The actual CLI, encryption, packing, verification and reading code ran. These are local behavior tests. No client contents, existing credentials or production model calls were needed.

| Check | Observed result |
|---|---|
| File and evidence round trip | Six entries verified. Audit and trace returned byte-for-byte. Both exported signatures and trace links passed. |
| Modified signed record or missing referenced trace | Both rejected. |
| One signed record omitted while both trace records remained | Accepted under locked verification with explicit trace. |
| Same-cell canary and tiny byte limit | Both exports rejected. Previous ciphertext digest unchanged. |
| Foreign canary | Accepted and reported clean. |
| Bulk extraction | Skipped three dangerous entries and omitted the symlink. A separate ordinary extraction overwrote an existing file without force. |
| Decrypted temporary storage | Six databases remained after five successful reads and one sandbox startup failure. These were isolated from the eight pre-existing files noted above. |
| Trace limit | CLI rejected the advertised option. With a 65-byte cap the helper stored one 47-byte line and reported two lines totaling 94 bytes. |
| Offline policy decisions | Allowed scoped GitHub read, fetch and push. Denied an unrelated path, a PUT and an unlisted registry. Model listing was rewritten to the local shim. |

**Limits.** macOS rejected nested sandbox startup. Automatic approval review denied the escalated installed-reader test because it required running outside the sandbox with temporary files outside the workspace. Reader results use the explicit debug mode on synthetic data. Production sandbox behavior remains unverified. I did not change host setup, start or alter live VMs, run the mutating egress suite, send prompts, or validate provider availability. Historical fresh-cell results and the PF finding come from the research. No live compromise or external disclosure was demonstrated.

## Order of work and acceptance criteria

1. **Contain local data first.** Repair cleanup, export ingestion, permissions, non-overwrite behavior and authenticated packaging. Require zero leftover plaintext after normal and failed reads, unchanged prior exports after interrupted publication, and successful operator-only review after restart. Ensure the review package and client deliverable have separate contents.
2. **Prove isolation with two disposable cells.** Use different markers, rules and credentials. Check mounts, non-sudo identity and effective DNS and TCP policy from boot through teardown. Include simultaneous starts, restarts, unavailable services and endpoint conflicts. Require a clean refusal or the correct cell identity on every route. Verify independent host enforcement before relying on it.
3. **Make locked inference enforceable.** Test missing or stale evidence, unexpected measurements, absent GPU evidence, incorrect model, malformed or incomplete streams, bad receipts and audit write failures with synthetic fixtures. Require no actionable output on failure. Confirm a fresh and cached real turn separately. Require missing, reordered and substituted evidence to fail review.
4. **Finish the engagement lifecycle.** Verify retention, redaction, backups, restore and deletion against an explicit policy. Test unexported work, a cancelled removal and name reuse. Check that a second engagement cannot inherit the first one's marker, keys or evidence. Replace stale instructions for writable output mounts, guest credentials and guest plugins with one current runbook.

Defer VPS, Drive and mail integration until these checks pass. The narrow single-Mac design is worth keeping. The next investment should be repeatable evidence for the current boundaries.

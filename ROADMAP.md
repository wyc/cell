# Cell roadmap

## Proposed priorities

Keep the daily workflow small. A developer chooses a template once, resumes a project by name and exports deliverables explicitly. The [workspace design notes](docs/research/WORKSPACE-DESIGN.md) explain how we arrived at this workflow.

| Owner | Responsibility |
| --- | --- |
| Cell | VM lifecycle, isolation, network policy, model access, encrypted state, resources, input and export |
| Image maintainers | Toolchains, utilities, documentation, offline datasets, dependency caches and image releases |
| Project owners and CI | Build instructions, lockfiles and project-specific dependencies prepared for the target Linux architecture |

Keep package resolution, language-specific setup, tool installation and registry credentials outside the worker runtime. Developers can supply prepared files through snapshots, supported read-only mounts or a compatible worker image.

## 4.32 RC1 · Qualified for the macOS arm64 pilot

**2026-12-25.** Runtime `a4b610bb52b3` passed all 61 checks, including 790 unit tests. The release pilots reused the existing Folio and Purple templates after reboot. Normal and forced standby shutdown, all three pilot erasures, verified NEAR JSON and streaming turns, and the final installation check passed. The local report is `rc1-20261225-004050.json`. Repeat [full qualification](docs/RELEASE.md) for a changed runtime.

Before wider use, run a synthetic session across an attestation renewal, a temporary provider outage and an interruption. Verify that unverified replies stay blocked and the last completed work survives. Check that a new developer can start, export, resume and delete a project using the guide alone.

## 4.32 RC2 · macOS qualified and Linux development passed

**2026-12-27.** The [RC2 results](docs/RELEASE.md#rc2-results) cover all 63 Mac checks and the separate 21-step native Linux development pilot. Both platforms recovered acknowledged Redis and PostgreSQL updates after a forced stop, restored worker cache and disk markers, isolated incognito data and removed their test generations.

Before wider deployment, repeat the Mac gate with the stock catalog and test Linux inference independently. Exercise abrupt host loss, interrupted disk rekey, restore from application backups and cleanup after a disconnected operator session. The four-service startup benchmark passed the cold target and missed the warm target by 175 ms. Collect more samples before tuning.

## 4.33 · Python maintainability

Keep the public CLI, stored workspaces and isolation policy compatible with RC2. Make each change small enough to review and qualify independently. Use the qualified RC2 behavior as the reference.

1. **Establish the baseline.** Add a shared Python project configuration, reproducible development dependencies and CI for the host and guest alongside the image checks. Provide Make targets for formatting, linting, type checks, unit tests, branch coverage and qualification. Use Ruff and one strict type checker for new core modules. Keep developer tools out of the installed runtime.
2. **Make the launcher importable.** Keep a thin executable. Extract command parsing, dispatch and presentation in stages. Pass paths, clocks, storage and VM operations explicitly. Replace dynamic launcher loading in the operator, watchdog and standby worker, then migrate tests away from patching function globals. Cover package installation and release fingerprinting as modules move.
3. **Resolve policy before execution.** Validate CLI and persisted data into immutable typed configuration. Build one execution plan for resources, inference, retention, networking, inputs and exports. Use it for previews and launches. Keep live checks at the point of use. Give operational errors stable codes, safe explanations, retry guidance and a save status when known.
4. **Centralize VM ownership.** Define a small backend interface around Lima. Document legal transitions, lock order and cleanup obligations from clone through standby, handoff, shutdown and recovery. Reconcile recorded intent with observed VM state and generation ownership after interruptions. Keep platform-specific enforcement explicit.
5. **Prove behavior as components move.** Add CLI compatibility fixtures, previous workspace formats, backend contract tests, deterministic clocks, stateful tests and injected storage and provider failures. Exercise concurrent stops, interrupted checkpoints and repeated standby cycles. Split guest setup, restrictions and command execution behind tested interfaces. Profile before optimizing.

**Done when** RC2's 924 unit tests and 63 qualification checks remain covered and pass alongside the new tests. Existing workspaces open without migration. Production code imports the application directly. New core modules pass strict type checks. Preserve the release timing targets and isolation checks without adding a mandatory service. Compare cold and warm timings on the same host and investigate regressions before release.

## 4.34 proposal · Bring your own OCI worker

Today, [Cell loads pinned workers](docs/MANAGEMENT.md#reuse-a-local-build) from the installed registry. Start with one independently built Linux worker. Keep the trusted Lima base and controller separate from the image.

1. **Publish the compatibility requirements.** Specify supported OCI layouts, architectures, filesystem paths, tool permissions and offline behavior. Provide a minimal example built outside the Cell repository.
2. **Validate before use.** Extend the existing image commands to check platform, digest, layer integrity, filesystem compatibility and approval policy. Require signed provenance for signed deployments. Explain rejections before attaching project data.
3. **Pin and roll back.** Reuse cached layers by digest. Keep existing projects pinned until an explicit upgrade. Verify rollback with saved files and chat intact. Allow Purple and Folio to release independently of the launcher.
4. **Prove isolation.** Run the same network, privacy, continuity, export and cleanup checks on the independent worker as on the built-in workers. Reject incompatible images without starting their entrypoints or changing workspace state.

**Done when** a developer can build, validate, load, run, upgrade and roll back a compatible worker without editing Cell source or granting it extra privileges. Cell controls the command, mounts, user and network. Never mount the host container socket.

## Network development pilot

Keep the same workflow for command-line tools, data pipelines, background jobs and servers. Interactive browser previews are outside Cell’s scope. The existing `--preview` option stays limited to the text of one HTTP response.

The checkout includes [network plans, service profiles, Compose selection, offline HTTPS sites and named HTTPS reads](docs/NETWORK-PROFILES.md). Use `cell inspect` for live read counters and model relay activity. Private loopback packet accounting is outside this pilot. No shipped profile permits live worker reads.

**Acceptance.** Use a synthetic upstream to check an approved read, denial, timeout, byte and request limits, revocation and cleanup. Check that the upstream sees only the approved request, that diagnostics omit synthetic secrets, and that no incognito counters survive exit. Exercise the same environment from a shell and an unattended command on both supported hosts. Verify service startup order, persistent data and private-session separation.

## Network policy across releases

Preserve the [existing network boundary](docs/NETWORK.md). The worker can use its own loopback. It has no direct Internet, external DNS, LAN, host or cross-project access. The controller uses a separate model relay. A hosted model can receive content read by tools, including during incognito sessions.

- RC2 shows live network selections and distinguishes guest startup checks from independent host enforcement tests. Repeat enforcement tests for cold starts, standby handoffs and worker upgrades.
- Keep image pulls on the operator side. An image, repository or agent cannot request wider access. A failed inference check must never enable a different provider or relax isolation.
- The [development pilot](docs/DEVELOPMENT.md) adds optional private Redis and PostgreSQL, one operator-specified HTTPS download, editable snapshots, background jobs and additive OCI layers. Repeat the service recovery checks on each target host after changing the engine or storage policy. General Internet access, host port publishing, deep packet inspection and package proxies remain out of scope.
- The [RC2 development gate](docs/RELEASE.md) covers browser disconnects, cross-origin denial, preview teardown, offline packages, service interruption and next-session separation. Keep the native Linux report separate. Test credential rotation with an approved integration before using a real private resource.

## Independent validation tracks

### Single-node pilot

[Local Qwen](docs/LOCAL.md) keeps execution and inference on one host. The [Linux VM pilot](docs/LOCAL.md#linux-vm-pilot) passed on nested Ubuntu arm64 and native x86_64 with synthetic inputs, including a guest tool turn, normal exit and forced interruption. Next, validate real inference on Linux and host egress enforcement before using sensitive inputs. The remote server roadmap below is separate.

### Folio document image

[Folio](images/folio/README.md) has an unsigned worker recipe for digital libraries, comparative reading and publishing. Validate both architectures in Lima, test the release workflow and check that readers can trace quotations across scans, PDFs, EPUBs and DOCX manuscripts back to the right edition and passage.

### Solitary feature comparison

See the [Cell 4.21 and Solitary 0.19 gap analysis](docs/SOLITARY.md) for the evidence, intentional differences and acceptance checks. The comparison uses a versioned Solitary baseline.

1. [Folio output review](docs/CLI.md#output) implemented. Validate the guest renderer and release path on live Folio images.
2. [Upgrade planning](docs/MANAGEMENT.md#change-a-worker-without-moving-saved-work), signed registry verification and rollback implemented. Verify a published worker on a second physical host and repeat the interruption drill.
3. [Interactive dashboard](docs/MANAGEMENT.md#watch-cells) implemented. Exercise live concurrent workloads on both host platforms.
4. [Native Linux pilot](docs/LOCAL.md#native-x86_64-validation) prepared. Native x86_64 KVM results with real inference remain outstanding.

Evaluate additional agent adapters separately against the isolation and retention tests.

## Longer term · Remote execution on an owned server

### Phase 1 · One confidential workload

Run a single incognito workload on a trusted Linux server from a connected Mac. Return selected deliverables to the Mac after inference verification and leave no intentional workload content on the server. Preserve the existing local Mac workflow.

This is a proposed milestone. The example commands below describe the intended interface.

```sh
cell server add lab user@server
cell new acme --server lab
cell run acme --incognito
cell run acme --incognito --input "$HOME/documents" --save-out
cell export acme --private ID report.md "$HOME/report.md"
```

### Where data lives

| Mac | Owned Linux server |
| --- | --- |
| CLI, 1Password, NEAR credentials and inference verifier | KVM, reusable base image and disposable guest |
| Original files and any persistent workspace checkpoints | Read-only input snapshot, writable scratch space and outbox in guest RAM |
| Output validation, encryption, review and release | Isolated OpenCode controller and command worker |

The server and its administrator are trusted with live workload data. Attestation covers remote inference. Server-side execution attestation is deferred. No server GPU is required.

### Build order

1. **Separate the execution backend.** Keep the local Lima backend working while separating VM lifecycle, guest commands and transfer from workspace and verification logic.
2. **Add Linux execution.** Boot a disposable KVM guest from a reusable image. Enforce network restrictions on the host and verify isolation before accepting data. Keep the command worker offline.
3. **Connect over SSH.** Authenticate the server and operator. Keep the Mac connected throughout the run. Limit the first release to one owner and one active workload.
4. **Stage inputs.** Stream selected files into guest RAM, validate paths, lengths and hashes, then expose a read-only snapshot at `/input`. Use no shared host mounts, live synchronization or persistent input cache.
5. **Route inference through the Mac.** Give only the controller access to the model relay. Keep provider credentials, policy enforcement and NEAR verification on the Mac.
6. **Collect outputs.** Discard the outbox by default. With explicit output selection and successful inference verification, stream deliverables back, validate them locally and publish an encrypted package. Require review before extracting files into the destination. Verification does not establish output correctness.
7. **Handle interruptions.** Give the server an independent timeout and cleanup path for disconnects, client crashes and guest failures. Reconcile abandoned resources on reboot. Never resume incognito work or publish partial results.
8. **Validate on real hardware.** Exercise success, discard, cancellation, disconnect, failed verification, interrupted transfer and reboot with synthetic data. Repeat local Mac regression tests.

### Release checks

- A remote run produces the expected reviewed deliverable. A default incognito run saves no package or receipts.
- The command worker cannot reach the controller, relay, unrelated host resources or external services. No provider key reaches the server.
- Failed or interrupted runs publish no partial output. Cleanup completes even when the Mac disappears.
- Check guest storage, host temporary files, logs, swap, crash dumps and snapshots for synthetic markers after each scenario. Document coverage and residual risks. A clean scan alone cannot prove physical erasure.

### Later remote execution phases

| Phase | Scope |
| --- | --- |
| 2 | Workload profiles and larger read-only inputs, including externally prepared dependencies |
| 3 | Headless execution without a connected Mac |
| 4 | Jobs, scheduling, workload budgets and orchestration |
| 5 | Hardware-attested workspace execution |

## Linux read-only mounts

Keep the same per-run `--mount [NAME=]DIR[:ro]` and worker-only `/mnt/NAME` contract. Evaluate QEMU with the Rust virtiofsd implementation inside the existing Linux host isolation policy. Require host-enforced read-only exports, a narrowly scoped daemon and private socket, and support for both native architectures. Test mount flags, guest reads, rejected writes, namespace isolation, crashes, standby handling and cleanup of the daemon, socket and clone. Keep the feature disabled until those checks pass on Linux. Do not fall back to SSHFS or writable sharing.

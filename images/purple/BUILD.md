# Build and test Purple Workbench

Run commands from the Cell repository root. The output is one unsigned OCI image named `sec-purple-preview` for Linux amd64 and arm64. The builder uses the same five layers on each architecture. Every tool is available together, with stable Rust as the default.

## Try the existing build on this Mac

For the current approved preview, start here. The first command checks the layout and looks up its native image pin without booting a guest. The second runs a disposable Lima test.

```sh
./scripts/test-purple-cell --check
make smoke
```

Look for `PASS combined Workbench image`. If the build is missing, follow [Build from scratch](#build-from-scratch). If the digest is new, follow [Review an update](#review-an-update).

Between sessions, update the installed launcher and guest templates. This requires administrator access. Use a regular unsigned pilot installation with a prepared Cell base and an approved NEAR 1214 policy. Signed-base and dedicated installations reject this preview. Keep existing cells stopped during the host update. The installer updates shared runtime code. It preserves existing VM disks, workspaces, keys and model selections.

```sh
sudo ./setup-host.sh
./scripts/test-purple-cell
```

The helper creates a **new** Cell named `purple` with `near/deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated`. It reuses the prepared Ubuntu base and sends only the native image layers. If no base exists, run `cell image build` once while connected. To use a fresh name, run `./scripts/test-purple-cell purple2`. An existing name is never overwritten.

The helper runs `cell test egress purple` with a synthetic OpenCode response and stops the VM. This test exercises the actual isolated command worker without sending a prompt to NEAR. Look for `PASS Workbench worker` and `PASS workspace unmounted`. To repeat the test on the same pilot, use `cell test egress purple`. Use `cell inspect purple` to see the pinned OCI index digest, even while stopped.

### First live chat

```sh
cell model trust purple --live --json
cell run purple --incognito
```

Check for a live match before chatting. A mismatch requires reviewing the new deployment. Never relax the pins to make a test pass. Use `cell model auth purple --opencode` for shared OpenCode billing or `cell model auth purple` for a separate key. The helper never reads Acme's key. Live NEAR inference sends prompts and tool results to the provider and may incur charges. Use synthetic data for this pilot.

Try this prompt inside the session.

> Use workspace_shell to print the Python, Rust stable, Rust nightly and Gitleaks versions. Run a SQLite query that returns 42. Report the actual output and any failures. Use no network or project files.

Exit and run `cell security cleanup purple` for the normal private-session cleanup check. The installed tool files persist between sessions. Project files, dependencies and credentials are excluded from the image.

## Review a directory

Cell includes hidden files, dependencies, Git data and secrets in the selected directory. Choose the directory accordingly. To share the operator’s OpenCode NEAR key, run `cell model auth purple --opencode` once. It verifies the local handoff before you run a review.

```sh
cell run purple --input "$HOME/project"
```

This opens an interactive prompt. For a one-shot run add `--review` for the built-in static review or `--prompt-stdin < evaluation.md` for your own task. The worker receives a read-only snapshot at `/input` in place of saved imports for this run. There is no live host mount. The snapshot expires on exit. The agent can still copy source into work, reports and model requests.

**Normal retention.** Cell checks work and outbox changes about every 20 seconds and saves the final validated work and chat on normal exit. The last chat resumes even when you change directories. Use `--workspace NAME` for a separate project or `--fresh` for a new chat with the same files. Under `/opt/cell/cells/purple/workspaces/<workspace-id>/`, `trace.enc` holds encrypted model requests and responses. `host-audit.jsonl` and `egress.jsonl` contain readable metadata. Encrypted outbox drafts stay under the workspace key. Use `cell export` after closing the run to retrieve plaintext. Older guest disks and exports can still contain prior deliveries.

**Incognito.** Provide a task on stdin for a private batch run. Add `--save-out` to retain the entire encrypted outbox. Substitute the ID printed at exit.

```sh
cell run purple --incognito --input "$HOME/project" --save-out --prompt-stdin < evaluation.md
cell export purple --private SESSION_ID report.md "$HOME/project-review.md"
```

**Input scope.** Cell copies regular files as read-only bytes, including untracked and ignored files, `.env`, `.git`, `node_modules`, nested repositories, hidden paths and binaries. It never runs Git to select files. It skips symlinks, multiply linked files and special files. It rejects unsafe or conflicting paths, filesystem crossings and oversized snapshots. Root `request.txt` is reserved. Allow up to 100,000 paths including directories and the task, 256 MiB per file and 512 MiB including framing and the task. Links such as npm command shims are absent. Native modules built for macOS may be unsuitable for the Linux worker.

The input is visible to the command worker. Model requests can include tool results. Existing gateway and report checks still apply and cannot guarantee detection of all secrets. The older `scripts/review-purple` tar helper keeps its filtered selection.

**Output scope.** Ask the agent to write files under `/home/agent/out`. After a normal exit, run `cell export purple --list` to see paths. Use `cell export purple ./results` to copy everything recursively or `cell export purple report.md ./review.md` for one file. The destination must be new. Treat the resulting files as untrusted, including hidden configuration. See [export files](../../docs/GUIDE.md#export-files).

## Build from scratch

You need Python 3.11 or newer, curl and, before Python 3.14, zstd. For native tests install Lima. Linux hosts also need QEMU and working KVM. Budget 6 GiB per build, extra space for the download cache, and another build's worth of temporary space during pinning. The pilot also stores a native layer cache in the Cell service home and unpacks the worker inside the VM.

```sh
./scripts/build-purple
```

This fetches missing pinned inputs, verifies hashes and sizes, assembles both architectures without running package installers, and tests the native architecture in a disposable Lima VM. The lab uses two CPUs, 4 GiB RAM and a 16 GiB sparse disk. Lima may fetch a pinned Ubuntu cloud image. No shared folders, forwarded SSH agent or container socket are required. The native test runs with a read-only root, private network namespace and UID 1000. A Mac with Apple silicon executes only arm64.

The tools layer includes GCC 13, G++, GNU binutils, pkg-config and development files for glibc, Linux, OpenSSL, SQLite and zlib. Both architectures are checked for compiler helpers, headers and startup objects. Look for these lines in the native Lima test.

```text
PASS native C and C++ linking with OpenSSL, SQLite and zlib
PASS offline Cargo build script and linked Rust executable
```

Purple 0.1.0 lacks this linker. Building a new preview leaves earlier pins and installed cells unchanged. Follow [Review an update](#review-an-update) to register and pilot a new version. A Cargo project still needs its locked dependencies available offline.

For disconnected assembly, stage the inputs on a connected machine first. Transfer the digest-named files in `.purple-build/cache/` into a private, user-owned directory on the builder. The full catalog and project caches are optional.

| Task | Command |
|:---|:---|
| Show selected sources and pins | `./scripts/build-purple --plan` |
| Fetch the exact image inputs only | `./scripts/build-purple --fetch-only` |
| Assemble offline without a VM | `make build-tools` |
| Recheck the most recent image | `make verify` |
| Test that image in native Lima | `make smoke` |
| Run synthetic builder tests | `make test-workbench` |
| Check the Ubuntu packages with a preloaded Trivy database | `make scan` |

Each build writes a fresh private `.purple-build/build-*/` directory. Its `sec-purple-preview/` subdirectory contains the OCI layout, inventories and SBOMs. Only successful builds update `.purple-build/latest.json`. A null `native_test` means the build skipped VM execution. A separate `make smoke` writes its result to the printed `.purple-build/run.*` log and leaves the build report intact.

## Review an update

1. Run `make check-updates` on a connected staging machine. Exit 2 reports candidates for review. It checks signed Ubuntu package indexes, GitHub release assets, and both Rust channels. It leaves pins unchanged. Use `./scripts/check-purple-updates --from-report PATH/TO/report.json` for a saved full metadata snapshot. Reviewing an old snapshot cannot tell you which release is currently newest.
2. Review origin, architecture, license, release signature where available, size, hash and runtime dependencies. Update [the core and scanner lock](inputs.lock.json), [the additional tools lock](tools.lock.json) and [the catalog](CATALOG.md) together as applicable. Keep each Rust channel's compiler, Cargo and libraries on the same manifest. For a new tool, add an explicit file selection in [image.py](image.py), a [native test](guest-smoke) and an offline regression test. A lock entry alone cannot install a new executable.
3. Run `make test-workbench`, `./scripts/build-purple`, `make verify` and `make scan`. Evaluate database age and findings. The scan checks Ubuntu package coverage. It does not establish coverage of every upstream binary or embedded library.
4. Run `./scripts/pin-purple` after review. A new digest gets the next patch number by default. Choose a higher version explicitly for a larger change, for example `./scripts/pin-purple --version 0.2.0`. A repeat build of a pinned digest keeps its existing version. It repeats assembly offline, compares the index, and records the native layer sizes, hashes and expected filesystem measurements in [the pilot registry](../../templates/workbench-images.json). It preserves previous entries and refuses conflicting measurements. This is a local pilot pin. Signing and production release approval remain separate.
5. Review the new registry entry, reinstall with `sudo ./setup-host.sh` and create a fresh pilot such as `./scripts/test-purple-cell purple2`. Compare `cell inspect purple` and `cell inspect purple2`. Keep the old cell and its pins available until the replacement passes. There is no automatic in-place upgrade of worker images.

## What gets versioned

Run `cell --version` for the installed launcher and `cell inspect purple` for the image pinned to that cell. `cell --version --json` lists all registered image versions by digest. These labels live in the registry, so adding a version to a known digest leaves the OCI bytes and existing VM unchanged. See the [release notes](../../CHANGELOG.md) for the update policy.

| Component | Source of truth | When it changes |
|:---|:---|:---|
| Ubuntu boot VM | [Cell base provisioning](../../templates/provision.sh) and Lima configuration | Kernel, administrative services, firewall or base runtime changes |
| Worker userspace | The two locks, builder and OCI digest | Reviewed tool or library change |
| Pilot selection | [Pilot registry](../../templates/workbench-images.json) and the digest recorded at cell creation | A new pilot selects an approved build |
| Model route | Cell configuration and NEAR deployment policy | Separate model and attestation review |
| Project inputs and scanner data | Project lockfiles and separately dated snapshots | Per project revision or data refresh |

The host checks every incoming layer against the installed pins. The guest checks the bytes before extracting as an unprivileged user, then verifies the resulting tree on installation and subsequent boots. Only the command worker receives read-only mounts of the image's userspace and Rust toolchains. The controller, relay, firewall and VM boot path remain under Cell control. An unavailable or changed pilot tree stops startup.

Keep the builder, runner, tests and pilot registry in this repository while they evolve together. Store large archives and layouts outside source control. A future standalone builder can publish signed OCI digests and SBOMs for more consumers once the worker interface stabilizes.

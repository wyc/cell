# Development pilot

These features are under test in the checkout. Install between sessions and check with a new project first. The pilot creates one short-lived cell, uses synthetic data, verifies a patch with Git and deletes only the generation it created. It needs an installed base. No model or API key is used.

```sh
sudo ./setup-host.sh && ./scripts/check-development
```

To keep a local verdict, append `--report PATH` to `./scripts/check-development`. Choose a new file in an existing directory. The JSON includes the service option, completed checks, elapsed time and final status. It omits command output, file paths and cell identifiers.

Add `--network` to test [offline dependency replay, simulated failures and a host text preview](NETWORK-PROFILES.md). This uses synthetic input and requires no registry downloads. The pilot reads the temporary preview URL in memory and leaves it out of the report.

For real package checks, add `--packages npm`, `--packages cargo` or `--packages both`. The host downloads pinned public packages. Two fresh offline workers independently install and use the npm dependency or compile a Rust library. Cargo requires a registered Purple image. The npm test uses the base image.

## Edit a project

```sh
cell run example -m ./repo:cow --shell
cell run example -m ./repo:cow --exec pwd
cell diff example
cell export example --patch ./example.patch
```

The worker starts in `/project`. Use the same mount when returning to that project, including for an interactive agent session. The snapshot includes hidden, ignored and sensitive regular files. Links, special files, executable modes and empty directories are outside this format. The agent can send file contents to a hosted model. Use a small, trusted source tree for the pilot.

Cell copies the snapshot into private guest RAM before editing. This first implementation copies eagerly, so allow space for both copies plus build products. No host directory is mounted for this option. The baseline stays outside the worker. Build in `/scratch` for disposable files and write deliverables in `/home/agent/out`.

Normal saves encrypt the changed files' original and new bytes with the workspace. Resume requires the same snapshot digest. A changed checkout requires a separate cell or the original input. Incognito discards edits. Use one editable snapshot per run, without live mounts or other input options. The snapshot limit is 512 MiB and 100,000 entries. The change record is limited to 256 MiB within the existing workspace quota. Generated links or special files can prevent saving. Keep build caches outside the project.

`cell diff` shows escaped text on a trusted terminal. Terminal recording and scrollback can retain it. Patch export creates one new plaintext file. Unsupported names, Git metadata changes, NUL bytes and oversized changes stop patch export. Limits are 8 MiB and 50,000 newline characters per changed file across both versions, and 32 MiB for the patch. Review the result before applying. It can change scripts and tool configuration. Cell never runs Git against the supplied repository or writes back to it.

## Background commands

The agent can send the following commands directly to its existing `workspace_shell` tool. They are worker controls available through the agent tool. An interactive shell has Bash job control.

```text
cell-job start make test
cell-job status
cell-job logs 1
cell-job logs 1 60000
cell-job resources
cell-job stop 1
```

Use the returned `next` byte offset to continue reading. Each job keeps a rolling MiB of combined output. The header counts bytes dropped before the requested offset. Eight slots are available and completed jobs can be evicted. Status includes elapsed time, output size and exit code. Resources covers the shared scratch filesystem and completed child CPU time and peak RSS. Keep the job in the foreground inside its process group. Stopping a job kills the group. Jobs and their log buffers end with the worker. Tool results may still appear in saved chats or model traces.

## One public input

```sh
cell run reference --fetch https://example.org/ --exec wc -c /input/resource.bin
```

The operator downloads one public HTTPS response before launch. The worker receives bytes only. The host resolves the name and contacts the server. The URL is visible in operator command history, so never include secrets. Only standard HTTPS on a public IPv4 address is supported. No URL credentials, query strings, redirects, proxies or private addresses. The body must be nonempty, uncompressed and at most 32 MiB. Inspect or verify downloaded content before use. The agent cannot request a follow-up download.

## Optional OCI services

Cell can replay approved service images offline. Docker Engine lives inside the disposable guest. Ordinary builds omit it. Install [ORAS](https://oras.land/docs/installation/) on the operator host to prepare service images. Review [the installed catalog source](../templates/services.json) before installing Cell. The two entries are examples used by the pilot.

Build the engine once. Omit `--refresh` for a first build. Refresh replaces the local base. Recreate prepared templates that used the old base. Signed installations require an updated approval.

```sh
cell image build --refresh --services
```

For an existing project, [prepare and replay images](DEPENDENCY-REPLAY.md) independently of the base.

```sh
cell image pull redis:7.4 --for app
cell image pull postgres:16-bookworm --for app
cell image ls --for app
cell run app --service postgres --service redis --shell
```

Each run uses fresh storage. The example services accept passwordless development connections on private loopback. Use synthetic data. The worker gets `DATABASE_URL` and `REDIS_URL` for those selections. All selected services and the worker can talk to each other. The controller has separate loopback. The guest uses a private Docker socket, no published ports, no project volumes and no external network. Each container runs as a non-root user with a read-only root, one CPU, 768 MiB RAM and 128 processes.

### Add a service

Add a named entry to `templates/services.json` and reinstall Cell. Use a registry repository, explicit tag and reviewed SHA-256 index digest in `image`. Provide a numeric non-root `user` in UID:GID form and a `ports` array of required TCP listeners from 1024 to 65535. Up to four services can share loopback. Ports and worker variables must be unique.

Optional settings include `args` (argv after the image), `env` (container variables), `worker` (loopback connection URLs with names ending in `_URL`), `tmpfs` (absolute paths mapped to MiB, 512 MiB combined) and `probe` (readiness argv, requires an in-image shell and sleep). Without a probe, readiness uses TCP. Keep secrets out of the catalog. Cell does not interpret Compose files or accept arbitrary engine options.

Run `./scripts/check-development --services` on an installed test host, or `./scripts/test-linux-vm --development` on Apple Silicon with nested virtualization. These test the sample catalog. See the [macOS and Linux arm64 pilot results](DEPENDENCY-REPLAY.md) for the platforms tested and staging times.

## Independent worker layers

`scripts/register-worker LAYOUT --base DIGEST --version X.Y.Z` validates a local extension of a registered Purple or Folio index without executing the image. It expects the [Cell OCI layout](../images/base/cell_oci.py), both Linux architectures, per-platform inventory and CycloneDX files, and the unchanged pinned layers followed by one to eight uncompressed layers. The inventory profile matches the layout directory name. New files and directories must be root-owned, beneath existing parents in `usr/bin` or `usr/share`, with modes 0644 or 0755 for files and 0755 for directories. Replacements and links are refused.

Review the source, provenance, licenses, inventory and digest. Repeat with `--write SHA256` using the printed index digest to add the next version to the checkout. This changes which version a bare family name selects after installation. It does not sign, install, or load the worker. Follow the existing [worker installation and rollback procedure](MANAGEMENT.md#reuse-a-local-build). Existing cells retain their pins. General-purpose distribution images and entrypoints are outside this pilot.

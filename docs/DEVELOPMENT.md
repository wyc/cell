# Development pilot

Start with a new project on a host with a verified base. Install between sessions. The default pilot creates a short-lived cell, edits synthetic files, verifies a patch with Git and deletes only the generation it created. It uses no model or API key. See the [RC2 results](RELEASE.md#rc2-results) for the tested configurations.

```sh
sudo ./setup-host.sh && ./scripts/check-development
```

To keep a local verdict, append `--report PATH` to `./scripts/check-development`. Choose a new file in an existing directory. The JSON includes the service option, completed checks, elapsed time and final status. It omits command output, file paths and cell identifiers.

Add `--network` to test [offline dependency replay, simulated failures and a host text preview](NETWORK-PROFILES.md). This uses synthetic input and requires no registry downloads. The pilot reads the temporary preview URL in memory and leaves it out of the report.

For real package checks, add `--packages npm`, `--packages cargo` or `--packages both`. The host downloads pinned public packages. Two fresh offline workers independently install and use the npm dependency or compile a Rust library. Cargo requires a registered Purple image. The npm test uses the base image.

Add `--services` with the [optional service base](#optional-oci-services) and ORAS to test persistence. The pilot downloads pinned public images, forces a stop after acknowledged database updates, then checks the replacement VM and cleanup. It uses disposable pilot cells.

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

You can replace a file with a directory, replace a directory with a file, or rename a file by changing only its capitalization. Each tree must still have unambiguous paths. For example, renaming `Readme` to `README` works, while keeping both names in one tree prevents a save.

`cell diff` shows escaped text on a trusted terminal. Terminal recording and scrollback can retain it. Patch export creates one new plaintext file. Unsupported names, Git metadata changes, NUL bytes and oversized changes stop patch export. Limits are 8 MiB and 50,000 newline characters per changed file across both versions, and 32 MiB for the patch. Review the result before applying. It can change scripts and tool configuration. Cell never runs Git against the supplied repository or writes back to it.

Git may refuse to apply a case-only rename directly on a case-insensitive filesystem. In a separate checkout with the original files staged, `git apply --cached --check PATH` checks the patch against the index without modifying files. To apply the reviewed patch to the index only, use `git apply --cached PATH`. Review the staged changes before updating the working tree.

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

## Encrypted workspace disk

For durable application files and build caches, enable the disk once in a normal run. The first normal run with a service also enables it, including when service data is temporary. Use a base built with this checkout. Older bases may lack cryptsetup. To refresh a service base, follow the next section.

```sh
cell run app --volume --exec sh -c 'printf "saved\n" > /data/example'
cell run app --exec cat /data/example
cell run app --incognito --exec test ! -e /data
```

| Location | Normal run with a disk | Incognito |
| --- | --- | --- |
| `/data` | General worker files, including hidden paths and executables | Absent |
| `~/.cache` in the worker | Persistent except during replay, fixture, live read and preview runs, which use fresh scratch caches | Temporary |
| Declared service volumes | Persistent per workspace, service and volume name | Bounded RAM filesystems |
| `~/work`, `/project`, chat and outbox | Existing checkpoint and export rules | Existing private session rules |
| `/scratch`, `/tmp`, container root | Disposable | Disposable |

The disk is separate from the checkpointed workspace. Use `df -h /data` in the worker to see available space. Files, caches and service volumes share one 8 GiB LUKS2 image inside a 10 GiB sparse Lima disk. These sizes are independent of the VM boot disk and scratch RAM. Keep free space on the host. First use requires a cold boot. For an existing disk on macOS, explicitly request standby with `cell system warm app --volume`. Automatic `--keep-warm` remains unavailable for disk-backed runs.

**Data changes take effect during the run.** A failed command or failed workspace checkpoint does not undo them. Stop services normally. Abrupt VM loss can lose buffered writes and requires the application's own crash recovery. Treat the disk and cache as writable by code from previous sessions. Use separate workspaces for unrelated projects. An AI session can send readable data to its provider.

**Back up important service data separately.** Portable Cell backups, file exports and project patches exclude the disk. Use the application's backup tools and verify the result independently. Cell blocks VM snapshots and rollback when a workspace has a disk. Archiving retains the disk. Deleting the workspace or erasing the cell removes its local copy. There is no automatic migration, separate volume reset or disk resize command.

Cell wraps a random disk key under the workspace key. Rekeying a workspace to 1Password rewraps that key and clones the encrypted disk before switching keys. Allow extra storage for a sparse copy on filesystems without copy-on-write support. This does not revoke old backups of the keys and disk. Lima attaches a raw disk through a temporary hard link on the same host filesystem. Only the guest opens the encrypted filesystem. Host and guest administrators remain trusted. Filesystem size, allocation and access timing can be observable. If a launch reports a stale registration, run `cell stop app` before retrying. Preserve a damaged disk and its workspace keys.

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

Normal runs reuse declared [service volumes](#encrypted-workspace-disk). Add `--incognito` for empty, disposable databases. Select the services on each run. The example services accept passwordless development connections on private loopback. Use synthetic data. The worker gets `DATABASE_URL` and `REDIS_URL` for those selections. All selected services and the worker can talk to each other. The controller has separate loopback. The guest uses a private Docker socket, no published ports, no project volumes and no external network. Each container runs as a non-root user with a read-only root, one CPU, 768 MiB RAM and 128 processes.

For repeatable tests with cached builds, use a dedicated workspace with `--temporary-services`. Each selected service gets its approved temporary filesystems. Existing database volumes remain detached. The normal workspace and its encrypted disk persist, including executable build artifacts. Only reuse a cache across runs you trust equally. To discard the build cache as well, use `--incognito` alone.

```sh
cell run app --volume --temporary-services --service postgres --service redis --plan
cell run app --volume --temporary-services --service postgres --service redis --shell
```

Check for `"storage": "temporary"` on every selected service. Keep Cargo's target directory inside `/home/agent/.cache` and put disposable products in `/scratch`. Network profiles with replay can replace the worker cache with temporary storage.

### Prepare a set of service images on macOS

Use the same Compose selection for preparation, standby and launch. Start with a stopped test cell, a service-enabled base, approved images already pulled for this workspace and an existing encrypted disk for the standby example.

```sh
cell run app --compose compose.yaml --plan
cell image prepare app --compose compose.yaml
cell system warm app --volume --compose compose.yaml
cell run app --volume --compose compose.yaml --shell
```

Preparation is optional. It imports the verified OCI layers into a fresh guest without starting any containers, checks the image IDs, stops the engine and publishes a stopped template. **Use public images only.** This creates an unpacked copy on the host in a shared Lima template outside the workspace encryption boundary. The template can outlive the source workspace. No application volume, workspace disk, project mount, model or runtime service configuration is staged into that template. Clear the matching copy with `cell image prepare app --compose compose.yaml --clear` before removing the source cache. Ordinary runs can still load images from the encrypted cache when no matching template exists.

Standby lasts ten minutes and supports one claim. The optional `--volume` attaches an existing disk and keeps its LUKS filesystem locked until a matching normal launch. No service runs while idle. Omit the flag for incognito. Use `-w NAME` consistently for a named workspace. A changed image set, disk identity, live mount or expired boot requires a fresh launch. Stop an unused standby with `cell stop app`. If only standby is requested, Cell can load the images into the disposable VM during preboot.

The same commands accept repeated `--service NAME` selections. With Compose alone, Cell groups services in stable dependency order. Readiness probes within a group run concurrently. The next group waits for all of them. Direct selections and combinations with a network profile start serially. The worker starts only after all probes and private TCP checks pass. Each launch checks current catalog approval, architecture and manifest metadata. Prepared images also require the exact engine image IDs and an empty container and volume inventory. The host does not rehash each unpacked guest file. Protect the service-owned Lima storage.

For an existing disposable test workspace, measure first output and total elapsed time with `./scripts/check-service-startup app --compose compose.yaml --report timings.json`. This prepares the shared template and runs two normal sessions with the encrypted disk, temporary service data, no project input and no model. The JSON includes timings and target comparisons. The functional verdict covers image reuse and shutdown. First-output measurements exclude preparation and preboot. The service timings overlap and should not be added together.

### Add a service

For a site-specific test fixture, put additional definitions in `templates/services.local.json` using the same schema. The installer copies this Git-ignored file into the runtime and includes it in the runtime fingerprint. The installed file is readable by other host users. Use public test fixtures only. Never include real credentials. Names and image tags must be distinct across both catalogs. Removing the local file and reinstalling retires its entries. It leaves previously cached artifacts on disk.

Add a named entry to `templates/services.json` and reinstall Cell. Use a registry repository, explicit tag and reviewed SHA-256 index digest in `image`. Provide a numeric non-root `user` in UID:GID form and a `ports` array of required TCP listeners from 1024 to 65535. Up to four services can share loopback. Ports and worker variables must be unique.

If a service writes startup files in its working directory, the catalog can set `"working_dir": "/tmp"`. This uses the container's existing private tmpfs. For an image that normally starts with relative paths, the catalog can specify an absolute `entrypoint` under `/bin`, `/usr/bin` or `/usr/local/bin` and an `args` array with absolute paths to application files. These settings belong to the installed catalog. Project Compose files cannot override them.

For any service, declare a stable logical name mapped to an existing `tmpfs` destination. For example:

```json
{
  "tmpfs": {"/srv/data": 256, "/run": 16},
  "volumes": {"data": "/srv/data"}
}
```

In normal sessions Docker uses a named local volume backed by a private directory on the guest's encrypted disk. The service receives an empty directory owned by its configured UID and GID on first use. Image contents at that path are hidden. The application must write its state there. Incognito uses the declared RAM limit instead. Undeclared temporary paths stay in RAM. A changed image configuration digest, service user or destination blocks reuse. Restore the original approved image and definition to recover access before migrating. Use a new logical name only if a fresh empty volume is intended.

Optional settings include `args` (argv after the image), `env` (container variables), `worker` (loopback connection URLs with names ending in `_URL`), `tmpfs` (absolute paths mapped to MiB, 512 MiB combined) and `probe` (readiness argv, requires an in-image shell and sleep). Without a probe, readiness uses TCP. Keep secrets out of the catalog. A [Compose selection](NETWORK-PROFILES.md#select-services-from-compose) can specify approved images and dependency order. It cannot override these settings or pass arbitrary engine options.

Run `./scripts/check-development --services` on an installed test host, or `./scripts/test-linux-vm --development` on Apple Silicon with nested virtualization. These test the sample catalog. See the [RC2 results](RELEASE.md#rc2-results) for tested platforms and the [timing criteria](RELEASE.md#timing-criteria) for performance measurements.

## Independent worker layers

`scripts/register-worker LAYOUT --base DIGEST --version X.Y.Z` validates a local extension of a registered Purple or Folio index without executing the image. It expects the [Cell OCI layout](../images/base/cell_oci.py), both Linux architectures, per-platform inventory and CycloneDX files, and the unchanged pinned layers followed by one to eight uncompressed layers. The inventory profile matches the layout directory name. New files and directories must be root-owned, beneath existing parents in `usr/bin` or `usr/share`, with modes 0644 or 0755 for files and 0755 for directories. Replacements and links are refused.

Review the source, provenance, licenses, inventory and digest. Repeat with `--write SHA256` using the printed index digest to add the next version to the checkout. This changes which version a bare family name selects after installation. It does not sign, install, or load the worker. Follow the existing [worker installation and rollback procedure](MANAGEMENT.md#reuse-a-local-build). Existing cells retain their pins. General-purpose distribution images and entrypoints are outside this pilot.

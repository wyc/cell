# Offline OCI dependency replay

Cell runs approved OCI services inside the disposable VM. Image preparation needs registry access on the operator host. Launch and recovery work offline.

The [RC2 macOS and Linux checks](RELEASE.md#rc2-results) verified both service orders, isolated incognito runs and recovery of acknowledged Redis and PostgreSQL writes after a forced stop. Run `./scripts/check-development --services --report PATH` on a host with the service base and ORAS. Choose a new report file.

For package replay and offline test sites, see [Network profiles](NETWORK-PROFILES.md).

## What the developer gets

The [optional service base](DEVELOPMENT.md#optional-oci-services) provides a private engine. The operator prepares pinned OCI images once per workspace. A service update can then ship independently of the guest engine or worker tools. The encrypted image cache and [workspace disk](DEVELOPMENT.md#encrypted-workspace-disk) have separate lifecycles. Normal runs reuse declared data volumes. Incognito starts with fresh service data.

## CLI

These commands assume an existing project named `myapp` and the sample catalog. Worker image pulls with `--from` remain separate.

```sh
cell image pull redis:7.4 --for myapp
cell image pull postgres:16-bookworm --for myapp
cell image ls --for myapp
cell run myapp --service redis --service postgres --shell
```

Only an explicit pull can contact a registry. Listing shows the selected digest, guest platform, size and local availability for each service. A cache miss during a run names the preparation command the operator can use later. The agent cannot authorize a download.

## How image replay works

1. **Select.** Resolve the requested name against the administrator's [service catalog](../templates/services.json). Accept only installed definitions. Redis and PostgreSQL are sample entries. A tag selects a catalog entry. A registry tag change alone cannot change the approved digest.
2. **Prepare.** Cell selects the native Linux guest platform, either arm64 or amd64. A downloader outside the worker retrieves the pinned index over HTTPS, selects the matching platform manifest and downloads only its configuration and layers. Check descriptors, sizes and digests before publishing. Never execute the image during import.
3. **Seal.** Store blobs by digest within the workspace. Atomically publish a manifest recording the service, registry, index digest, platform, platform manifest digest, configuration, layer digests and sizes. A failed update leaves the previous selection intact. Reuse verified layers within that workspace.
4. **Replay.** Check the selected snapshot against current policy and guest architecture. A fresh guest imports the selected layers. On macOS, a matching [prepared template](DEVELOPMENT.md#prepare-a-set-of-service-images-on-macos) skips that transfer. It holds unpacked public images outside the encrypted cache. Cell checks image IDs and rejects an unexpected image, container or volume in the prepared inventory. Runtime pulls remain disabled.
5. **Update and roll back.** Show the operator the old and new digests before switching the workspace selection. Keep running sessions pinned. Permit rollback to a retained digest only while administrator policy still approves it. Reclaim unreferenced blobs after active sessions release them.

Cell enforces common launch restrictions and resource limits. Selected images share private loopback with the worker. The controller retains its separate network. The worker gets only the selected connection variables. It receives no registry credentials, Docker socket, host port mappings or writable image cache. An explicitly selected [Compose file](NETWORK-PROFILES.md#select-services-from-compose) can choose approved images and dependencies. Cell rejects arbitrary image references, builds and host mounts.

## Updating a selection

After an administrator updates a catalog pin, run the pull command again. Cell prints the old and new index digests. Add `--replace sha256:OLD_DIGEST` with the full displayed value to accept the change. One previous selection is retained per service. To allow rollback, include its full index digest in the catalog entry's `previous` array for the same repository. Select it with `NAME@sha256:OLD_DIGEST` and confirm the current digest with `--replace`. Rollback reads the retained blobs locally. A removed approval blocks replay. The cell lock prevents switching a running project.

The cache accepts OCI and Docker schema 2 indexes with Linux images and gzip or plain OCI layers. Limits are 4 MiB per metadata object, 256 MiB per layer, 512 MiB per image and 1 GiB of unique blobs per workspace index including retained selections. Workspace snapshots may keep older objects alive. The workspace key protects the cache. Rebuild it after restoring a portable backup. Incognito can read explicitly selected images from the default workspace. No workspace files or conversation are attached by this option.

## Later phases

- **Portable OCI bundles.** Export a verified snapshot for offline transfer. Recheck policy, platform, digests and size limits on import. Review redistribution rights before sharing images.
- **Language dependencies.** Start with a fully pinned, hash-checked Python requirements file and [pip download](https://pip.pypa.io/en/stable/cli/pip_download/). Record the lockfile digest, platform, Python version and ABI. Accept wheels only and install offline from a read-only snapshot into scratch space. Later evaluate [Go's local module proxy](https://go.dev/ref/mod#module-cache). Keep dependency resolution in the ecosystem tools.

## Traffic visibility and TLS

Keep the [existing network boundary](NETWORK.md). The operator's downloader is the HTTPS client. It can report registry decisions, bytes, elapsed time and cache hits without intercepting TLS. A live proxy would let worker-controlled requests reveal information even to an approved registry. Offline replay avoids that channel.

Use [bounded network tracing](NETWORK-PROFILES.md#trace-a-network-profile) for fixture and broker decisions. The trace excludes private service traffic and model requests. Use application instrumentation for more detail. General TLS interception and a guest-wide inspection CA are out of scope.

## Privacy and lifecycle

- Pull and startup progress includes service names, image digests and download sizes. Keep terminal recordings private. The development report stores status and timings without raw command output.
- Protect saved manifests and artifacts with the workspace's storage policy. Include them in quota accounting and workspace deletion. Avoid cross-workspace cache lookups.
- Incognito may consume a snapshot explicitly selected by the operator. It must leave no new cache entries, access history or persistent diagnostics.
- Treat every dependency as untrusted code. A matching digest confirms the selected bytes. It says nothing about what the package will do when imported.

## Acceptance checks

- After preparation, two fresh VMs start both services with zero registry requests. Verify Redis PING and a PostgreSQL query from the worker. Write synthetic records to both in a normal run. Confirm incognito starts empty, then verify the records in the next normal VM.
- Remove a layer, alter a blob, revoke a digest and select the wrong architecture in separate tests. Each run stops before worker startup with a specific error and no online fallback.
- Change the upstream tag and confirm offline replay stays pinned. Update Redis explicitly and confirm PostgreSQL, the VM base and an active session retain their original digests.
- Verify the worker cannot reach the engine socket, controller relay or external network. Confirm the guest removes both services on exit and forced shutdown.
- A different workspace cannot list or read the snapshot. An interrupted preparation leaves no usable partial snapshot.
- Incognito exit and forced shutdown leave the saved snapshot and its metadata unchanged. Synthetic private markers stay out of diagnostic logs.
- Existing isolation and inference checks still pass on macOS and Linux. Report the platforms actually exercised.

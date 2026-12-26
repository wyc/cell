# Offline OCI dependency replay

**Status** · The live service pilot passed on Apple Silicon macOS with Lima VZ and on nested Linux arm64 with QEMU/KVM on 2026-12-26. Linux amd64 service replay remains unverified.

The pilot prepared both sample images once, then ran Redis and PostgreSQL together in two fresh incognito VMs with reversed startup order. Each run checked fresh storage and wrote synthetic data. A third VM without services confirmed both ports were closed. The separate Linux VM checks passed for network isolation, normal exit and forced interruption. The lab was removed.

The encrypted cache stores verified image blobs. Each fresh guest still imports the images and starts the containers.

- On macOS, the operator confirmed the pilot passed and exited cleanly. No development pilot remained. One-second process sampling observed roughly 12 s and 11 s in the guest service startup command. These estimates exclude VM boot and other session setup.
- In the nested Linux lab, full session staging took 118.3 s and 51.3 s with both services, and 0.3 s without services. These measurements include transfer, import and service startup.

The two runs measured different intervals. Neither isolates individual layer costs. Use `./scripts/check-development --services --report PATH` for a status-only verdict and overall elapsed time. Choose a new file.

For the separate Cargo and npm pilot, read [Network profiles](NETWORK-PROFILES.md). The OCI results above cover service images only.

## What the developer gets

The [optional service base](DEVELOPMENT.md#optional-oci-services) provides a private engine. The operator prepares pinned OCI images once per workspace. A service update can then ship independently of the guest engine or worker tools. Only the image bytes are reusable. Each session starts with fresh service data.

## CLI

These commands assume an existing project named `myapp` and the sample catalog. Worker image pulls with `--from` remain separate.

```sh
cell image pull redis:7.4 --for myapp
cell image pull postgres:16-bookworm --for myapp
cell image ls --for myapp
cell run myapp --service redis --service postgres --shell
```

Only an explicit pull can contact a registry. Listing shows the selected digest, guest platform, size and local availability for each service. A cache miss during a run names the preparation command the operator can use later. The agent cannot authorize a download.

## First pilot · OCI service images

1. **Select.** Resolve the requested name against the administrator's [service catalog](../templates/services.json). Accept only installed definitions. Redis and PostgreSQL are sample entries. A tag selects a catalog entry. A registry tag change alone cannot change the approved digest.
2. **Prepare.** Cell selects the native Linux guest platform, either arm64 or amd64. A downloader outside the worker retrieves the pinned index over HTTPS, selects the matching platform manifest and downloads only its configuration and layers. Check descriptors, sizes and digests before publishing. Never execute the image during import.
3. **Seal.** Store blobs by digest within the workspace. Atomically publish a manifest recording the service, registry, index digest, platform, platform manifest digest, configuration, layer digests and sizes. A failed update leaves the previous selection intact. Reuse verified layers within that workspace.
4. **Replay.** Before starting the worker, check the requested snapshot against current policy and the guest platform. Transfer only the selected artifacts to a trusted guest importer. Verify the imported identity and start the exact image with runtime pulls disabled. Refuse a missing snapshot or incompatible engine. Never silently substitute a baked image, another platform or a newer tag.
5. **Update and roll back.** Show the operator the old and new digests before switching the workspace selection. Keep running sessions pinned. Permit rollback to a retained digest only while administrator policy still approves it. Reclaim unreferenced blobs after active sessions release them.

Cell enforces common launch restrictions and resource limits. Selected images share private loopback with the worker. The controller retains its separate network. The worker gets only the selected connection variables. It receives no registry credentials, Docker socket, host port mappings or writable cache. Arbitrary images and repository-supplied Compose files are outside this pilot.

## Updating a selection

After an administrator updates a catalog pin, run the pull command again. Cell prints the old and new index digests. Add `--replace sha256:OLD_DIGEST` with the full displayed value to accept the change. One previous selection is retained per service. To allow rollback, include its full index digest in the catalog entry's `previous` array for the same repository. Select it with `NAME@sha256:OLD_DIGEST` and confirm the current digest with `--replace`. Rollback reads the retained blobs locally. A removed approval blocks replay. The cell lock prevents switching a running project.

The cache accepts OCI and Docker schema 2 indexes with Linux images and gzip or plain OCI layers. Limits are 4 MiB per metadata object, 256 MiB per layer, 512 MiB per image and 1 GiB of unique blobs per workspace index including retained selections. Workspace snapshots may keep older objects alive. The workspace key protects the cache. Rebuild it after restoring a portable backup. Incognito can read explicitly selected images from the default workspace. No workspace files or conversation are attached by this option.

## Later phases

- **Portable OCI bundles.** Export a verified snapshot for offline transfer. Recheck policy, platform, digests and size limits on import. Review redistribution rights before sharing images.
- **Language dependencies.** Start with a fully pinned, hash-checked Python requirements file and [pip download](https://pip.pypa.io/en/stable/cli/pip_download/). Record the lockfile digest, platform, Python version and ABI. Accept wheels only and install offline from a read-only snapshot into scratch space. Later evaluate [Go's local module proxy](https://go.dev/ref/mod#module-cache). Keep dependency resolution in the ecosystem tools.

## Traffic visibility and TLS

Keep the [existing network boundary](NETWORK.md). The operator's downloader is the HTTPS client. It can report registry decisions, bytes, elapsed time and cache hits without intercepting TLS. A live proxy would let worker-controlled requests reveal information even to an approved registry. Offline replay avoids that channel.

For application debugging, consider a separate opt-in mode for developer-owned test services inside the disposable VM. Start with request counts, latency, status codes and connection failures. Use application instrumentation for more detail. Keep the inference broker, provider credentials and attestation traffic outside this feature. General TLS interception and a guest-wide inspection CA are out of scope.

## Privacy and lifecycle

- Default to aggregate counters. Keep URLs, headers, bodies, credentials and image or package names out of routine logs. Show artifact details only to the operator on request.
- Protect saved manifests and artifacts with the workspace's storage policy. Include them in quota accounting and workspace deletion. Avoid cross-workspace cache lookups.
- Incognito may consume a snapshot explicitly selected by the operator. It must leave no new cache entries, access history or persistent diagnostics.
- Treat every dependency as untrusted code. A matching digest confirms the selected bytes. It says nothing about what the package will do when imported.

## Acceptance checks

- After preparation, two fresh VMs start both services with zero registry requests. Verify Redis PING and a PostgreSQL query from the worker. Write synthetic records to both and confirm the next VM starts empty.
- Remove a layer, alter a blob, revoke a digest and select the wrong architecture in separate tests. Each run stops before worker startup with a specific error and no online fallback.
- Change the upstream tag and confirm offline replay stays pinned. Update Redis explicitly and confirm PostgreSQL, the VM base and an active session retain their original digests.
- Verify the worker cannot reach the engine socket, controller relay or external network. Confirm the guest removes both services on exit and forced shutdown.
- A different workspace cannot list or read the snapshot. An interrupted preparation leaves no usable partial snapshot.
- Incognito exit and forced shutdown leave the saved snapshot and its metadata unchanged. Synthetic private markers stay out of diagnostic logs.
- Existing isolation and inference checks still pass on macOS and Linux. Report the platforms actually exercised.

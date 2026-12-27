# Purple Workbench

**[Build, test and update Purple](BUILD.md)**

One unsigned Linux OCI image, `sec-purple-preview`, contains all implemented worker tools for amd64 and arm64. The default environment includes Python 3.12, CBOR, SQLite, OpenSSL, Make, Ninja, GitHub CLI, Cosign, Gitleaks, Syft, OSV-Scanner, Trivy and the Rust tools. Cargo runs offline. Stable Rust is the default. Use `cargo +nightly` or `rustc +nightly` for one command. Miri uses nightly automatically.

Purple 0.2.0 adds GCC 13, G++, GNU binutils, pkg-config and native headers for building C, C++ and Rust executables offline. Existing 0.1.0 cells keep their original toolchain. See the [native build checks](BUILD.md#build-from-scratch) before pinning a replacement.

The [catalog](CATALOG.md) also covers planned capabilities, source archives and project libraries. Downloading a catalog archive does not install it. The [core lock](inputs.lock.json) and [tools lock](tools.lock.json) define the current image. Each build records the actual inputs and CycloneDX SBOMs for both architectures.

## Offline inputs

To stage shared public package archives from the repo root, run `./scripts/fetch-purple-packages`. For a separate project cache in the same run, use

```sh
./scripts/fetch-purple-packages --npm-lock /path/to/repo/package-lock.json
```

Add `--project-only` to skip the shared catalog or `--local-only` to use existing local files without making requests. Requires Python 3.11+ and curl. A full run may download several GiB. Verified files survive interruption. Rerun the same command to retry missing or mismatched files.

* Shared archives go under `.purple-build/cache/`. The script includes both Linux architectures, checked Rust component indexes, and the worker lock. It skips operator-licensed integrations and project-specific tables. The manifest pins cover direct archives and selected Rust components. Other transitive build inputs, OCI base layers, advisory databases and browser engines need separate preparation.
* A project cache goes under `.purple-build/projects/<lock SHA-256>/`. The script reads only the supplied npm v2 or v3 lock and accepts public registry tarballs with SHA-512 integrity. The registry sees requested package names and versions. No credentials, checkout, package scripts or private registry configuration are used. The cache contains npm content blobs, including platform-specific optional packages. Test an offline installation with lifecycle scripts disabled in a separate disposable job before relying on it.
* Each cache has a private `packages.json` with URLs, hashes, counts and failures. A partial run exits nonzero. Unverified new bytes are discarded. No package is installed or added to an image by this step.

Keep three lifecycles separate.

| Scope | Examples | Refresh |
|:---|:---|:---|
| Reusable worker image | Shell, interpreter, scanners, approved SDKs | Reviewed tool release |
| Shared read-only data | Advisory databases, scanner rules, standards, SDK docs, public test vectors | Dated snapshot with freshness checks |
| Private repository input | Reviewed commit, matching dependency cache, generated sources, local schemas and integration fixtures | Per commit, platform, ABI and lockfile |

Keep repository files, private dependencies and credentials out of the worker image. Supply a reviewed tree and matching offline artifacts for the target Linux architecture. Use [dependency replay](../../docs/NETWORK-PROFILES.md#prepare-packages-once) for supported lockfiles and [OCI services](../../docs/DEVELOPMENT.md#optional-oci-services) for approved integration fixtures. Supply any remaining native libraries, schemas and test data separately.

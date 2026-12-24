# Purple Workbench for Cell

**Current implementation** · [Build and pilot guide](BUILD.md). One combined worker ships for both architectures. The profiles below are design and sourcing references. The guide and lockfiles describe what is installed.

**Catalog review · 2026-12-19 · Linux amd64 and arm64**  
For the first workload, review a repository snapshot in `sec-appsec`, return a Markdown report, then discard the VM. Use `sec-purple` only when development and detection tools are also needed. No images have been built, scanned or signed.

Run `./scripts/collect-purple-metadata --all` as a regular user with Python 3.11+, curl, gpg and gpgv. Use `--all --plan` for a source preview. The combined report in `.purple-metadata/all-*/report.json` includes base digests, signed Ubuntu indexes, release data, ecosystem pins and current formula source records. Review changed sources even when collection succeeds. No image layers or package binaries are downloaded.

## Metadata review · 2026-12-19

The combined collection completed with zero errors across 3 image records, 6 Ubuntu suites, 13 upstream records, 54 formulae and 42 ecosystem records. All 26 Ubuntu package paths and hashes matched the signed indexes on each architecture. The 31 npm tarball URLs and SHA-512 pins matched. Eight GitHub release records changed, but their asset names, URLs, sizes and digests stayed the same.

**Three changes await review.** Keep the proposed pins below until the replacements pass the acceptance checks. The observed Buildpack Deps image shares the first Ubuntu layer on both architectures according to the image records. No image layers were fetched.

Source | Proposed pin | Observed candidate
:---|:---|:---
[Buildpack Deps Noble](https://github.com/docker-library/repo-info/blob/master/repos/buildpack-deps/remote/noble.md) | Index `2dbc0876…` | Index `sha256:a0d10ee2f90330d0edd3cd4031828cae6c68b40b1b735b015e99481dcf91a2bb`<br>amd64 `sha256:95775b359277925d6ddb41faf9d36b86c56d7f5c1141b80bb8107be119e54c5c`<br>arm64 `sha256:b3586f22bb92f51ade030295de2ac89593ce0ef744dfcaaeda40b1d8c8da233a`
[TypeScript](https://formulae.brew.sh/api/formula/typescript.json) | 7.0.2 | 7.1.2 for the general compiler. Keep typed lint on 6.0.3
[uv](https://formulae.brew.sh/api/formula/uv.json) | 0.13.17 | 0.14.0

## Integration decision

Keep the existing [Cell VM provisioning](../../templates/provision.sh), [guest checks](../../templates/cell-check) and [isolated worker](../../templates/runner.py). Use OCI to distribute a versioned **worker filesystem**. The Ubuntu cloud image still supplies the kernel, boot, administrative channel, firewall and controller. An OCI image cannot replace that boot disk directly.

After approval, the trusted image preparer would verify an offline OCI layout, choose exactly one native architecture, unpack it rootlessly with umoci and install the approved worker tree in the reusable base. Reject device nodes, path escapes, unsafe link targets, setuid/setgid files and file capabilities. Bind the reviewed userspace and only the required configuration read-only into the worker. Preserve Cell’s synthetic identity, private loopback, seccomp, PID boundary and controller separation. Do not import OCI entrypoints, environment variables, hooks or VOLUME directives into Cell. Include the profile, child digest and normalized tree hash in the signed base approval. Fail closed on a missing or different tree.

Use the existing read-only `/input`, scratch `/home/agent/work` and outbox `/home/agent/out`. For OpenCred, supply a reviewed commit archive, ignore repository instructions and disable execution during static review. A separate, explicitly requested test job may use the sealed builder. Do not mount a live checkout, credentials, the host socket or the container engine. Keep current cells unchanged.

## Reusable images and updates

Use **Ubuntu 24.04 for the worker** and **Buildpack Deps Noble for native builds**. Publish the reviewed language layers once per architecture and reuse them across cells. The Ubuntu VM boot disk stays separate. No package installation at session launch.

Image | Where it helps | What still needs work
:---|:---|:---
[Ubuntu Noble](https://github.com/docker-library/repo-info/blob/master/repos/ubuntu/remote/24.04.md) | Small common userspace for Cell, compatible with the existing Ubuntu package pins below | Copy only the selected runtime closure into the worker
[Buildpack Deps Noble](https://github.com/docker-library/buildpack-deps/blob/master/ubuntu/noble/Dockerfile) | [Both architectures](https://github.com/docker-library/official-images/blob/master/library/buildpack-deps), [Git](https://github.com/docker-library/buildpack-deps/blob/master/ubuntu/noble/scm/Dockerfile), GCC, G++, Make, OpenSSL, SQLite, libffi, XML and compression headers | Build stage only. Reconcile versions with the catalog. Reuse matching packages, keep GCC as a bootstrap compiler and Clang for LLVM jobs. Add pinned language SDKs and identity libraries separately
[Microsoft Dev Containers Universal](https://github.com/devcontainers/images/blob/main/src/universal/README.md) | Broad preinstalled language selection | Exclude from this family. Published for x86-64 only, with SSH and additional package managers
[Playwright Noble](https://playwright.dev/docs/docker) | Browser engines and system libraries in a dedicated test VM | Supply matching Playwright packages separately. Keep browser sandboxing and a non-root user. Hold redistribution pending browser license review

Candidate image digests for review, in addition to the Ubuntu pins below. The [Buildpack Deps record](https://github.com/docker-library/repo-info/blob/master/repos/buildpack-deps/remote/noble.md) and the [Microsoft registry index](https://mcr.microsoft.com/v2/playwright/manifests/v1.66.1-noble) provide metadata only. Check every child against the approved index and reconcile its SBOM, licenses, signatures and base ancestry before use.

Image | Target | Digest
:---|:---|:---
`docker.io/library/buildpack-deps:noble` | Index | `sha256:2dbc0876e35c0a654cd04173009caf54e604e45d7e2f1433c3830706f1496149`
Buildpack Deps | linux/amd64 | `sha256:e7c1127bc05aef9c25df6220f117b77e22ddc366743b872d47d91932b85223d8`
Buildpack Deps | linux/arm64/v8 | `sha256:ae04d58a8e5517c86dc034f07f732dfb142e8952e1299be1075cff05a2683e37`
`mcr.microsoft.com/playwright:v1.66.1-noble` | Index | `sha256:6e51ecafc37cbc4a35e851b5610767561f89e7f0de7d2e91032b74a24f854199`
Playwright | linux/amd64 | `sha256:6e4815b5ff11cda4a541946976a4d75be8ad3aa034198628327e1e251067d79e`
Playwright | linux/arm64 | `sha256:741f0fb6d90c109928b4b38fa577acc2e2205993c6c4ed2a297ce0d14b2d1fc7`

**Proposed refresh cycle.** Check upstream digests weekly and on urgent advisories with `./scripts/collect-purple-metadata --bases`. Compare the observed index and both children in `.purple-metadata/bases-*/report.json` with this review. Check package and database updates separately even if the base digest is unchanged. Propose changed pins for review, rebuild affected layers offline, rerun isolation and compatibility checks, scan and sign both platforms. Promote by digest only. Retain the prior approved digest for rollback. Existing cells keep their selected version until explicitly migrated.

**What to load first**

Job | Components | Keep separate
:---|:---|:---
OpenCred read-only review | `sec-appsec`, identity protocol checklist, lockfile and test inventory | No project installs, local servers or browser
OpenCred interoperability | Build with `sec-hermetic` and Node 22, run the approved harness in `sec-integration` with synthetic credentials | Reference issuer, wallet and browser run only in the disposable test environment
Wallet library development | `sec-dev` with the selected Rust, Wasm, JVM, Swift or web modules and test vectors | Device entitlements, production keys, HSMs and signing services
Authorization review | OPA on local policy and signed fixture data, add OpenFGA for relationship models | Provisioning or service tests use isolated synthetic tenants

## Layer plan

[Debugging, protocol analysis and integration tests](#runtime-analysis-and-test-jobs) run as separate jobs. None of these three profiles is inherited by `sec-purple` or added to a normal agent session.

Profile | Composition | Runtime contract
:---|:---|:---
`sec-core` | Ubuntu 24.04 + core | Small read-only inspection shell. No network or background daemons.
`sec-toolchains` | core + shared language and native components | Build inputs only. Keep package caches separate from tool layers.
`sec-dev` | toolchains + dev | Local builds, review and tests. GitHub API access belongs to a separate CI context.
`sec-appsec` | core + appsec + Python runtime | Default static repository review. Use Hurl only with a synthetic fixture in a separate test job.
`sec-blue` | core + blue + Python runtime | Read copied host events, traffic captures and inventory snapshots. No kernel collector.
`sec-forensics` | core + forensics + SQLite + LLVM object utilities | Separate disposable evidence VM. No model route for samples or dumps.
`sec-red` | blue + signed synthetic event fixtures | Opt-in detection validation only. Never inherited by purple. No offensive toolchain.
`sec-purple` | dev + appsec + blue components | Share one runtime per language. Exclude forensics, runner and red assets.
`sec-hermetic` | toolchains + one repository’s signed dependency closure | Strict, networkless build. No automatic package resolution or credentials.
`sec-debug` | core + selected language runtime, symbols and diagnostics | Disposable VM for an approved child process. No host or agent process access.
`sec-protocol` | core + format readers, validators and selected protocol clients | Offline fixture analysis. Use private loopback for a paired test service only.
`sec-integration` | core + sealed application artifacts, harness and selected test services | Disposable VM for application and identity flows. Optional isolated browser job. No production credentials.
`sec-runner` | core + Git + Actions runner + required CA/runtime dependencies | Dedicated ephemeral CI VM only. No agent session or workstation context.

For core, copy the minimal runtime closure from the pinned Ubuntu stage into a clean filesystem. Exclude package-manager state, extra shells, privileged utilities and writable system paths. Retain required notices. Generate a signed external inventory mapping each retained file to its package, source version and digest before stripping package metadata. Reconcile it against the final tree and scan that inventory alongside the image. Fail on a missing package, an empty scan or incomplete inventory.

The compositions describe reusable components. Emit a linear OCI layer sequence per profile, avoiding duplicate runtime files. Use one normalized core layer sequence per architecture. Never overlay complete sibling root filesystems. BuildKit and umoci run outside the worker. Cell keeps containerd and shared mounts disabled.

## Pin evidence

The three counts below cover the original 60 selections. The [runtime profiles](#runtime-analysis-and-test-jobs) add 28 records. Additional component evidence appears under [Identity, mobile and application ecosystems](#identity-mobile-and-application-ecosystems).

The [official Ubuntu image record](https://github.com/docker-library/repo-info/blob/master/repos/ubuntu/remote/24.04.md) identifies `docker.io/library/ubuntu:24.04`. Resolve by the following SHA-256 values. Ubuntu is a collection of packages with individual licenses, so retain each package copyright and source obligations.

Target | OCI digest
:---|:---
Index | `sha256:b70dd3c4c01054b2d52f59986b17a9b070612a0a8eee1bc8a8dde885bd120e18`
linux/amd64 | `sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a`
linux/arm64/v8 | `sha256:90aa95dc2dc1c90f4757324b71c82f19bcafc69e46b22ac44fa3aeef7541a563`

**How to read the records.** Each heading gives the first consuming profile. Each hash covers the linked file, SHA-256 unless explicitly marked SHA-512. A single source pin is shared by both native builds. A binary pair pins distinct Linux inputs. No macOS binaries enter the images.

- **24 Ubuntu package selections.** [The collector](../../scripts/collect-purple-metadata) verified six InRelease signatures against the [Ubuntu archive signing identity](https://wiki.ubuntu.com/Security/FAQ) `F6ECB3762474EDA9D21B7022871920D1991BC93C` and checked the length and SHA-256 of all 12 main and universe indexes. The linked package paths and hashes come from those indexes. Match the base package versions before assembly and reject downgrades.
- **12 upstream selections.** The GitHub release assets, [Microsoft SDK release data](https://github.com/dotnet/core/blob/main/release-notes/10.0/releases.json) and Python package records supply platform hashes. The collector also saved the Ubuntu OCI record. These are published digests retrieved over HTTPS. They do not establish publisher signatures.
- **24 archive selections.** Verified the local Homebrew formula metadata signature using RSA-PSS/SHA-512 and its installed `homebrew-1.pem` key. The snapshot was generated 2026-12-17 22:55:33 UTC. Its UTF-8 payload SHA-256 is `38b0239e7c098fd7bbf75111ebd7c2a0155e1f2347ed1ad49badf64d57a69c98`. The PEM SHA-256 is `ef2d2c9e0219d485df9f07fff7b037feadc36c93085be9ffefb1390f31a3de1d`. Only the recorded upstream release URLs, stable versions, licenses and source checksums are used. Compiled outputs need their own platform hashes.

The table records top-level license families. Review bundled notices, patches, dependency licenses and any required source offers before publishing. No commercial or separately licensed components are approved for redistribution. Review is based on distribution maintenance or upstream release metadata. Artifact availability, signed provenance and current advisory status must be rechecked against the actual bytes before admission. No unverified input is allowed to fall back to a newer version.

To refresh the public evidence, inspect `./scripts/collect-purple-metadata --plan` and run `./scripts/collect-purple-metadata` as a regular user with Python 3, curl, gpg and gpgv. Each run creates a separate `.purple-metadata/run-*/report.json` and retains the indexes. Require an empty errors map, six Ubuntu suites across the two architectures and thirteen upstream records. The Homebrew snapshot is a separate local input. Refreshing metadata never changes the proposed versions automatically.

## Tool catalog

### Minimal worker · `sec-core`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
Bash · `bash` | `5.2.21-2ubuntu4` | GPL-3.0-or-later | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/b/bash/bash_5.2.21-2ubuntu4_amd64.deb) `73de311a21e094e29ac01527d2b52226cc87fde0a5b57032902251b426d92c66`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/b/bash/bash_5.2.21-2ubuntu4_arm64.deb) `1cb8aa182b8124a5304b5d5cf24300e295c9f6ff22a2565fcecae686c0492f09` | Run the existing Cell command worker with a predictable shell.
GNU coreutils · `coreutils` | `9.4-3ubuntu6.3` | GPL-3.0-or-later | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/c/coreutils/coreutils_9.4-3ubuntu6.3_amd64.deb) `e1e9a17892be0cc83b7cea747edf331ffeb6d6c010b4db296e60d888e8e9274c`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/c/coreutils/coreutils_9.4-3ubuntu6.3_arm64.deb) `1a0b163febf032934ecc3c7a71769c90a9b68cdbdd8c3afa7f3ef985b4c962da` | Hash files and perform basic file operations.
GNU tar · `tar` | `1.35+dfsg-3ubuntu0.5` | GPL-3.0-or-later | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/t/tar/tar_1.35+dfsg-3ubuntu0.5_amd64.deb) `179af9f65a1823b510bd298b4007b7948b339c939e5e2bd48c1d441051c4d8ef`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/t/tar/tar_1.35+dfsg-3ubuntu0.5_arm64.deb) `615f7cd4df806ad057c15000fbe676af9067e9adecbb0b02c80185a1440f8f08` | Inspect operator-supplied repository snapshots.
GNU findutils · `findutils` | `4.9.0-5build1` | GPL-3.0-or-later | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/f/findutils/findutils_4.9.0-5build1_amd64.deb) `96490acdee09245bb47ff4684dc59a7ac3b29619da868ef3e9d8323c61a02ac4`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/f/findutils/findutils_4.9.0-5build1_arm64.deb) `260f15b1da771ce33c9179970aab3fbc0104620628d1826b8b9de19ea4483fe4` | Enumerate work trees without following links.
jq · `jq` | `1.7.1-3ubuntu0.24.04.3` | MIT | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/j/jq/jq_1.7.1-3ubuntu0.24.04.3_amd64.deb) `da7ab71a9a6f83fa43578bc73cb04c215c5d505cdd49e3a50d488d439d7cafbf`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/j/jq/jq_1.7.1-3ubuntu0.24.04.3_arm64.deb) `59a3914f2b73efe9f5df6c7c0a885f6b4e3944a0cdcee99c2baa46970d9a5bcc` | Select fields from JSON evidence and policy reports.
ripgrep · `ripgrep` | `14.1.0-1` | Unlicense OR MIT | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/r/rust-ripgrep/ripgrep_14.1.0-1_amd64.deb) `c5ae63c7bee915b1cfc9f0bd07c55b4ce7f2bcd1133cba4da56719aac26101a4`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/r/rust-ripgrep/ripgrep_14.1.0-1_arm64.deb) `71fe8a5667bc87d2bca175a3426c6ec518e0679cc821d23ae7056de7096f04de` | Search a snapshot without a persistent index.

### Compilers and native development · `sec-toolchains`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
glibc headers · `libc6-dev` | `2.39-0ubuntu8.13` | LGPL-2.1-or-later | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/g/glibc/libc6-dev_2.39-0ubuntu8.13_amd64.deb) `130349d4f3ac508d349fcd822aa7b27516c27d21996e6fd1c448bc36741c2a49`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/g/glibc/libc6-dev_2.39-0ubuntu8.13_arm64.deb) `36fa41ee151b706365f87075c58a531d80dded104d453d1c4d1d759a2ccbf667` | Compile against the same C ABI as the worker.
Linux UAPI · `linux-libc-dev` | `6.8.0-155.155` | GPL-2.0-only WITH Linux-syscall-note | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/l/linux/linux-libc-dev_6.8.0-155.155_amd64.deb) `e262d0bc15e79084d4d2b4f56bb208716f2cc4d4361309d9a6ea7d6a01f00a40`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/l/linux/linux-libc-dev_6.8.0-155.155_arm64.deb) `4fa314d1a031cdb27b3a14d437cc777bd40a3a037aac79d99196cedd7ffe0b77` | Provide userspace ABI headers without kernel build access.
libstdc++ · `libstdc++-13-dev` | `13.3.0-6ubuntu2~24.04.2` | GPL-3.0-or-later WITH GCC-exception-3.1 | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/g/gcc-13/libstdc++-13-dev_13.3.0-6ubuntu2~24.04.2_amd64.deb) `5e1ad07b7381a525c63f02bf0132ca4d57d496f1500812dbf0ef2d16ba584f59`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/g/gcc-13/libstdc++-13-dev_13.3.0-6ubuntu2~24.04.2_arm64.deb) `f4c79e5cbc1885f6f92978a2b4e345f60d30bba2a8beebfd07cc582750ac9af4` | Provide the standard C++ headers and libraries used by Clang.
OpenSSL headers · `libssl-dev` | `3.0.13-0ubuntu3.18` | Apache-2.0 | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/o/openssl/libssl-dev_3.0.13-0ubuntu3.18_amd64.deb) `a45c99ce55d665a421ad64762bd9d764c6036e0c88fe8355108522497989e74e`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/o/openssl/libssl-dev_3.0.13-0ubuntu3.18_arm64.deb) `41afe6daff79a70fc920829f5eff00e8e116c43905c7511d8649138a41c5433b` | Link TLS libraries for local builds.
libffi · `libffi-dev` | `3.4.6-1build1` | MIT | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/libf/libffi/libffi-dev_3.4.6-1build1_amd64.deb) `7009959b8a3b77206325026917fb45150ac81bf6139468abc0841d5a29c8619d`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/libf/libffi/libffi-dev_3.4.6-1build1_arm64.deb) `887755d6aa91c12ee0eb3404b61f6dc138c4c59234aa2add0264baf270337708` | Build native language bindings.
zlib · `zlib1g-dev` | `1:1.3.dfsg-3.1ubuntu2.3` | Zlib | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/z/zlib/zlib1g-dev_1.3.dfsg-3.1ubuntu2.3_amd64.deb) `419902a649e1078f24596cdf31ced9c839519828790f59888056fcdcd58e8a28`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/z/zlib/zlib1g-dev_1.3.dfsg-3.1ubuntu2.3_arm64.deb) `5ad30e35e9bb0a66a1af4d1bac3d9f2035658040affec533e058001259e2796f` | Support compression bindings in native modules.
SQLite headers · `libsqlite3-dev` | `3.45.1-1ubuntu2.12` | Public domain | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/s/sqlite3/libsqlite3-dev_3.45.1-1ubuntu2.12_amd64.deb) `64062a6050a3f00902d6e4289f81ccc602343c71757a4ee5a60f438f8e3e292d`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/s/sqlite3/libsqlite3-dev_3.45.1-1ubuntu2.12_arm64.deb) `ac1dc66447be8e44d93a30fe3b19e67901966c2ee43a54bc62c543c2ad9e5bc3` | Link embedded databases in application tests.
pkgconf · `pkgconf` | `1.8.1-2build1` | ISC | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/p/pkgconf/pkgconf_1.8.1-2build1_amd64.deb) `834a58031069d97d7cfb8b2f5bfd5effc69cecf7f30cc362071875f1f8dc1828`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/p/pkgconf/pkgconf_1.8.1-2build1_arm64.deb) `818ac3b4ae09f3747098872c7d5a9e387118798155b0107bb1625c2ab675664b` | Resolve dependency flags inside the locked sysroot.
GNU Make · `make` | `4.3-4.1build2` | GPL-3.0-or-later | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/m/make-dfsg/make_4.3-4.1build2_amd64.deb) `1fe6a815b56c7b6e9ce4086a363f09444bbd0a0d30e230c453d0b78e44b57a99`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/m/make-dfsg/make_4.3-4.1build2_arm64.deb) `3bbbf5d426bc68fc232fc4e20f135aaf3eb76a514839acf82eeffa0dce9c81d4` | Honor existing Makefiles.
CMake · `cmake` | `3.28.3-1build7` | BSD-3-Clause | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/c/cmake/cmake_3.28.3-1build7_amd64.deb) `4b0a7f8c0daf27b26b46997d994ae5d1ee7a3d11dfcda9f7627bb1462c162295`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/c/cmake/cmake_3.28.3-1build7_arm64.deb) `0bf2a58f636ad286e7f4552e709dfd1209a4d70056548a6c0c4965d7067e95a5` | Generate native builds from project definitions.
Ninja · `ninja-build` | `1.11.1-2` | Apache-2.0 | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/n/ninja-build/ninja-build_1.11.1-2_amd64.deb) `6a17f76a0f75586f1292f6c61a9b07fd0dec963baf6a102b17673f601c6b323a`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/n/ninja-build/ninja-build_1.11.1-2_arm64.deb) `b261a758b0c07e7ffa0d56b34e577d5c2d0122aa14f806a176e9b2609b2706b0` | Execute generated build graphs without reimplementing Makefiles.
LLVM, Clang, LLD, compiler-rt and llvm-objdump | `22.1.8` | Apache-2.0 WITH LLVM-exception | [source](https://github.com/llvm/llvm-project/releases/download/llvmorg-22.1.8/llvm-project-22.1.8.src.tar.xz) `922f1817a0df7b1489272d18134ee0087a8b068828f87ac63b9861b1a9965888` | Use a single release for C/C++, clang-tidy, sanitizers and libFuzzer.
Rust, Cargo and Clippy | `1.100.1` | Apache-2.0 OR MIT | [source](https://static.rust-lang.org/dist/rustc-1.100.1-src.tar.gz) `67a6e519b177b5f62cb3685a200527fc0fc685df40a33ca2017f14bafd6bf710` | Use one stable toolchain for compilation, dependency resolution and lint.
Go | `1.27.5` | BSD-3-Clause | [source](https://go.dev/dl/go1.27.5.src.tar.gz) `72b8bac669666b1a72706f0703babf8936f316183afd4cdc479adb2a59b34779` | Bundle vet, test and native fuzz support with the compiler.
CPython · `python3.12` | `3.12.3-1ubuntu0.19` | PSF-2.0 | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/p/python3.12/python3.12_3.12.3-1ubuntu0.19_amd64.deb) `c24a9c2ad1185acaaec0850920d8c99c15180bda1d61c7f70144c3533060e5a4`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/p/python3.12/python3.12_3.12.3-1ubuntu0.19_arm64.deb) `b1e721efded12261ebc1c13cb058ce36cfd6314d8a01ae916f5dd732afe7f7e3` | Match Ubuntu’s supported Python ABI for tooling and applications.
CPython headers · `python3.12-dev` | `3.12.3-1ubuntu0.19` | PSF-2.0 | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/p/python3.12/python3.12-dev_3.12.3-1ubuntu0.19_amd64.deb) `df6665acf9a7f5b4f21e14f2a5b1e49bba1f13c22e3f02c8642de2e6ab37b75b`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/p/python3.12/python3.12-dev_3.12.3-1ubuntu0.19_arm64.deb) `854390cdc0573bc5739134af2bc6ea505521bcd1d468421738483338727b92e0` | Build native extensions against that exact interpreter.
venv · `python3.12-venv` | `3.12.3-1ubuntu0.19` | PSF-2.0 | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/p/python3.12/python3.12-venv_3.12.3-1ubuntu0.19_amd64.deb) `e3cf0c8d7cbe500cdf031fdd935c4e37ea560136f732d5546760c1403c365de6`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/p/python3.12/python3.12-venv_3.12.3-1ubuntu0.19_arm64.deb) `590892dd190634cda0eb01bbce1a7c386e4ed73a611bc8fa44663e42150f3746` | Isolate Python tools from the system interpreter.
uv | `0.13.17` | Apache-2.0 OR MIT | [source](https://github.com/astral-sh/uv/archive/refs/tags/0.13.17.tar.gz) `7571ba3b4ff03a0151f543f2f5ec3de24c4895c117724b55f909a9be6293016b` | Install hash-locked Python environments from a wheelhouse.
Node.js with bundled npm | `22.24.0` | MIT | [source](https://nodejs.org/dist/v22.24.0/node-v22.24.0.tar.xz) `96126a642227a60dc2c2b30d8ded771141da9e126903618e6ce2a6ac6d452102` | Match the Cell guest’s existing Node major and patch release.
TypeScript | `7.0.2` | Apache-2.0 | [source](https://github.com/microsoft/TypeScript/archive/refs/tags/v7.0.2.tar.gz) `8472f284b1465f5c4826a64c88853eccba667446f31a435ed1d0b28d373dbc0b` | Type-check TS sources with the native project compiler.
OpenJDK 21 · `openjdk-21-jdk-headless` | `21.0.13.1+2-1~24.04.1` | GPL-2.0-only WITH Classpath-exception-2.0 | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/o/openjdk-21/openjdk-21-jdk-headless_21.0.13.1+2-1~24.04.1_amd64.deb) `db23fc27acd8e3931a94a1bd0ce3f6c9cdac0f0f5fd2ff655529b35b858b4bbb`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/o/openjdk-21/openjdk-21-jdk-headless_21.0.13.1+2-1~24.04.1_arm64.deb) `3756b954d936379ca5fade1c7affbb72fe5ef6db0f80a876b95e5b198baf82c6` | Compile Java and run JVM tests without a GUI.
Apache Maven | `3.10.3` | Apache-2.0 | [JVM archive](https://archive.apache.org/dist/maven/maven-3/3.10.3/binaries/apache-maven-3.10.3-bin.tar.gz) `b1700e1b386c37af31b844749c33b478b7074646af6bd7f399eede47538176a1` | Resolve Java plugin graphs in staging and run the sealed cache offline.
.NET SDK | `10.0.405` | MIT + third-party notices | [amd64 SHA-512](https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.405/dotnet-sdk-10.0.405-linux-x64.tar.gz) `04194d97c08e371b9a91fa0617ad23dc6b228d3f7c776201c01af1433d569f95f3f30c88c6617c3bbc70f54eb8b4c4333a8b02bdb3ec80fb684dce54e2a37da5`<br>[arm64 SHA-512](https://builds.dotnet.microsoft.com/dotnet/Sdk/10.0.405/dotnet-sdk-10.0.405-linux-arm64.tar.gz) `edd11c67120c01ca567547f5eaf018fbff6dad7f3bf09b2528b81f4e52c99aec931be3a486552578b988937ef3fabf7a097e9d9fdc91473c79503ae3cee8d7bb` | Provide MSBuild, NuGet and Roslyn analyzers in one SDK.
OpenTofu | `1.13.12` | MPL-2.0 | [source](https://github.com/opentofu/opentofu/archive/refs/tags/v1.13.12.tar.gz) `f50b8eeb3b017477484ca6de1b628a0a031dac70a0b7ce585cde81c480ce2b3c` | Check IaC syntax and validate local modules with pinned providers.

### Development and GitHub workflow checks · `sec-dev`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
Git · `git` | `1:2.43.0-1ubuntu7.5` | GPL-2.0-only + notices | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/g/git/git_2.43.0-1ubuntu7.5_amd64.deb) `ed3a35ddf6bc131de8153dcbb66ffacb62285504d4fbb9ee8f6ef0507b71b77e`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/g/git/git_2.43.0-1ubuntu7.5_arm64.deb) `10e1c3b8ae696529518a1b7e01b80caa1ee833d30845b684a1ef1b959bcd3a6c` | Inspect local history only when explicitly supplied.
GitHub CLI | `2.108.0` | MIT | [amd64](https://github.com/cli/cli/releases/download/v2.108.0/gh_2.108.0_linux_amd64.tar.gz) `09e70fd99387e52be0194131aafbac111d3404970ccc0a936f77654bba5f691e`<br>[arm64](https://github.com/cli/cli/releases/download/v2.108.0/gh_2.108.0_linux_arm64.tar.gz) `46bb1b078dc84ce817b6a14dc1eeb3e1d7c7e6c16f61a84b73ed8a2f4466df02` | Format GitHub results in CI with runtime credentials. Cell workers get no tokens.
actionlint | `1.7.12` | MIT | [source](https://github.com/rhysd/actionlint/archive/refs/tags/v1.7.12.tar.gz) `454800bd4f854592bcfe79b161f71d56e35940eb7016e48a26dd356adc9d400a` | Validate workflow structure and expressions without running a job.
act | `0.2.99` | MIT | [source](https://github.com/nektos/act/archive/refs/tags/v0.2.99.tar.gz) `4dd92764a93c82e8a6a088424677b8eac4f77456e52d3de2b91bb9b21f43232c` | Exercise trusted shell-only workflow steps inside a disposable VM.
Ruff | `0.17.8` | MIT | [source](https://github.com/astral-sh/ruff/archive/refs/tags/0.17.8.tar.gz) `53c5da87b7e8741be2d75889d4ad9481518e2877194fec9454d6f50446fe6965` | Lint Python and replace multiple overlapping style tools.
ESLint | `10.17.0` | MIT | [npm](https://registry.npmjs.org/eslint/-/eslint-10.17.0.tgz) `a162884e80353f0a7931c38b55885104700a563b90e9d0994c00a9e7c4067248` | Check JS semantics alongside the TypeScript type checker.
Checkstyle | `14.5.0` | LGPL-2.1-or-later | [JAR](https://github.com/checkstyle/checkstyle/releases/download/checkstyle-14.5.0/checkstyle-14.5.0-all.jar) `7c0244e749b5265b0ee0c5af17b9eedfe89cb67224b7b25403953d0fa98f2b01` | Enforce Java source conventions before compilation.
ShellCheck | `0.12.0` | GPL-3.0-or-later | [source](https://github.com/koalaman/shellcheck/archive/refs/tags/v0.12.0.tar.gz) `613e86f171ea29e9078e0503c7a97e0059fec6f9d77f10e314d7c7aea81dac2a` | Catch quoting and portability issues in shell code.
Hypothesis | `6.177.1` | MPL-2.0 | [source](https://files.pythonhosted.org/packages/5d/5b/57425c671965a1f4e599be2d2df4dde47fcfb0b7cc957acb0ea42d49f69a/hypothesis-6.177.1.tar.gz) `5f77c923efcdcf832dfd61a952261052a248fa82b7c32cf39b975841c3f8881b` | Generate and shrink seeded property-test cases for local fixtures.

### Application and configuration assurance · `sec-appsec`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
Gitleaks | `8.30.1` | MIT | [amd64](https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_x64.tar.gz) `551f6fc83ea457d62a0d98237cbad105af8d557003051f41f3e7ca7b3f2470eb`<br>[arm64](https://github.com/gitleaks/gitleaks/releases/download/v8.30.1/gitleaks_8.30.1_linux_arm64.tar.gz) `e4a487ee7ccd7d3a7f7ec08657610aa3606637dab924210b3aee62570fb4b080` | Detect secret patterns offline and redact matched values.
Semgrep Community Edition | `1.189.0` | LGPL-2.1-or-later | [amd64](https://files.pythonhosted.org/packages/0b/79/02f1fcff3b474a5f46d3502f51c894bf4f1d99e401061474b0bf4cb723f0/semgrep-1.189.0-cp310.cp311.cp312.cp313.cp314.cp315.py310.py311.py312.py313.py314.py315-none-manylinux_2_34_x86_64.whl) `9e811f0c93b0ca03a3c7400aa9ba9626ff665ca077172070a0d0f97c45f88739`<br>[arm64](https://files.pythonhosted.org/packages/bd/d9/c7e0cb98348a3f58860c0c0b8d27710a2bf82e6258e880e6baca6094cf4b/semgrep-1.189.0-cp310.cp311.cp312.cp313.cp314.cp315.py310.py311.py312.py313.py314.py315-none-manylinux_2_34_aarch64.whl) `bc5fb129ae1b58aa8451eac40f2ddcf79a6b15af436c701186414f615a1b743c` | Run reviewed local source policies with telemetry disabled.
OSV-Scanner | `2.7.1` | Apache-2.0 | [amd64](https://github.com/google/osv-scanner/releases/download/v2.7.1/osv-scanner_linux_amd64) `fb7dab19a8bd9bbe5c3189f09d4b7ee1820c9553a23bac202648a56efd2f6ee8`<br>[arm64](https://github.com/google/osv-scanner/releases/download/v2.7.1/osv-scanner_linux_arm64) `983d22fbad9724514e3fcc6acc83b5fa64c5ffa6b0d9f510028f22c1b223ff81` | Match application lockfiles and SBOM components to a local advisory snapshot.
Syft | `1.58.0` | Apache-2.0 | [amd64](https://github.com/anchore/syft/releases/download/v1.58.0/syft_1.58.0_linux_amd64.tar.gz) `8bf6b1b9f1cd0b9eaca595f8f4b45f5d2815850a5b0f78d31fac0023772d24e8`<br>[arm64](https://github.com/anchore/syft/releases/download/v1.58.0/syft_1.58.0_linux_arm64.tar.gz) `3d9c44f7ce58599d3bd81461dfec1db79d0df5590485376831b079896448b1e2` | Inventory both images and directories for SPDX and CycloneDX.
Trivy | `0.77.0` | Apache-2.0 | [amd64](https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-64bit.tar.gz) `c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6`<br>[arm64](https://github.com/aquasecurity/trivy/releases/download/v0.77.0/trivy_0.77.0_Linux-ARM64.tar.gz) `fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595` | Cover OS packages, offline rootfs and IaC configuration with one scanner.
Hurl | `8.1.0` | Apache-2.0 | [source](https://github.com/Orange-OpenSource/hurl/archive/refs/tags/8.1.0.tar.gz) `2e45678806a8a1c7307d4b4298b11aab6d947799bdce986c67fd9c693dac98a5` | Check response headers and API contracts on a synthetic local fixture only.
OPA | `1.23.3` | Apache-2.0 | [source](https://github.com/open-policy-agent/opa/archive/refs/tags/v1.23.3.tar.gz) `7bb693a6243252a5ebc02fa3e1e96defc4a53a4f2e2d17fdeec4241b5a21d0e8` | Evaluate organization-specific rules over JSON configurations and supplied host baselines.

### Detection and incident review · `sec-blue`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
Suricata | `8.0.9` | GPL-2.0-only | [source](https://www.openinfosecfoundation.org/download/suricata-8.0.9.tar.gz) `fcf4f12278cce0670633b91c9dd87b73d1939cdc86a08572e0f7632d56dcf518` | Read supplied PCAPs offline and emit EVE events without packet capture privileges.
Chainsaw | `2.18.1` | GPL-3.0-only | [source](https://github.com/WithSecureLabs/chainsaw/archive/refs/tags/v2.18.1.tar.gz) `68b9abf1037ab0460554cfc3fa1d2d79505204fa2fea2b2b0547e39d5a99603e` | Run Windows event-log triage with curated rules.
Sigma CLI | `4.2.0` | LGPL-2.1-or-later | [source](https://files.pythonhosted.org/packages/a3/c5/7ee657a77f7e32405730034ab03ff014c5818c1fef6be8ff5b7c43f62c94/sigma_cli-4.2.0.tar.gz) `da9113177c9cced45c7bc02de5d2175c9550372d249ff2e363848c1219d451f4` | Validate portable detection rules for downstream SIEM use.
SQLite CLI · `sqlite3` | `3.45.1-1ubuntu2.12` | Public domain | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/s/sqlite3/sqlite3_3.45.1-1ubuntu2.12_amd64.deb) `43a01e0e48a0bf999c608dacfe45470ae20b5460b07dd090ddc9a30d6f61daf0`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/s/sqlite3/sqlite3_3.45.1-1ubuntu2.12_arm64.deb) `65240b2c0350fea97db4afcf862830f6424295042642c75c3535f051a50e5914` | Correlate normalized incident events, timestamps and supplied indicators offline.

### Evidence analysis · `sec-forensics`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
The Sleuth Kit | `4.15.0` | IPL-1.0 AND CPL-1.0 AND GPL-2.0-or-later | [source](https://github.com/sleuthkit/sleuthkit/releases/download/sleuthkit-4.15.0/sleuthkit-4.15.0.tar.gz) `3a8c1e7d18a9b81f3e5e8aa78313974aceaafc6e051d636bc92cd7168286eca9` | Read disk images as files without mounting evidence.
ExifTool | `13.68` | Artistic-1.0-Perl OR GPL-1.0-or-later | [source](https://downloads.sourceforge.net/project/exiftool/Image-ExifTool-13.68.tar.gz) `5924f8d1c12f1ac2327eaa0fc59516506d3ae14fdaf5e691b025a0946c2453ef` | Extract metadata for incident timelines from copied evidence.
YARA-X | `1.25.0` | BSD-3-Clause | [source](https://github.com/VirusTotal/yara-x/archive/refs/tags/v1.25.0.tar.gz) `4ecb118f9b6d2bef8123bb553d4d8f0c46ae2b43c24a5607521f5904cc55a624` | Classify inert samples offline using signed rules in a disposable VM.

### Single-job CI · `sec-runner`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
CA trust store · `ca-certificates` | `20261130ubuntu0.24.04.1` | MPL-2.0 trust data + package notices | [both architectures](https://archive.ubuntu.com/ubuntu/pool/main/c/ca-certificates/ca-certificates_20261130ubuntu0.24.04.1_all.deb) `6feae1120bdccd6ed2c8895b965f83868e6d9bbe02ea95a37c1546ac86608364` | Verify CI transport certificates without a private key in the image.
GitHub Actions runner | `2.339.1` | MIT + third-party notices | [amd64](https://github.com/actions/runner/releases/download/v2.339.1/actions-runner-linux-x64-2.339.1.tar.gz) `54f810059f43463d2caf9d57fec2fc04fab8f57fd207c6d77be57ff7f07ba11f`<br>[arm64](https://github.com/actions/runner/releases/download/v2.339.1/actions-runner-linux-arm64-2.339.1.tar.gz) `e281e58381a03c67a5f4387b0323ac57c879e24872a46e14570b1ef0690f49d0` | Execute one trusted job per disposable CI VM with just-in-time registration.

### Build and signing plane only · `release`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
BuildKit | `0.35.2` | Apache-2.0 | [source](https://github.com/moby/buildkit/archive/refs/tags/v0.35.2.tar.gz) `7912de3a25c79658ce09e48fdc54da27b46d4c118b7d1290b90c0b2e6b932c45` | Assemble multi-platform OCI layouts in isolated build VMs.
umoci | `0.6.0` | Apache-2.0 | [source](https://github.com/opencontainers/umoci/archive/refs/tags/v0.6.0.tar.gz) `400a26c5f7ac06e40af907255e0e23407237d950e78e8d7c9043a1ad46da9ae5` | Unpack a verified OCI rootfs without starting an image or a daemon.
Cosign | `3.1.7` | Apache-2.0 | [amd64](https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-linux-amd64) `51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe`<br>[arm64](https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-linux-arm64) `c84ae4e7cf6e53144927a255cc74f160d737d916332d2e78eec681ec33b90977` | Sign and verify artifact digests and provenance outside workloads.

### Operator-provided integrations only · `opt-in`

Tool and capability | Version | License | Source and hash | Selection rationale
:---|:---|:---|:---|:---
CodeQL CLI | `2.27.7` | GitHub CodeQL Terms | [amd64](https://github.com/github/codeql-cli-binaries/releases/download/v2.27.7/codeql-linux64.zip) `f325d37889af1cc74222b40cf6e2fd4c399dde5b93783ddda8c268165823901f`<br>[arm64](https://github.com/github/codeql-cli-binaries/releases/download/v2.27.7/codeql-linux-arm64.zip) `124892b1434a922e32f47af6a96307bf2d7d1a65cc4bc8e2e0bc832ea01b70a4` | Provide optional licensed data-flow analysis outside all published layers.
Volatility 3 | `2.28.2` | VSL 1.0 | [source](https://files.pythonhosted.org/packages/ac/12/342025bb34b611970e0ca89e2b622e74a29f60995851cf9dab6a473d0505/volatility3-2.28.2.tar.gz) `3c54d44100e4a0f222f2e47e4fb2266669d354a55782844ddbfd3f5d9856706e` | Inspect approved memory snapshots offline after separate license review.

## Identity, mobile and application ecosystems

These are optional components of the existing profiles. The 104 records include project libraries, Rust component indexes and tool packages. They are not 104 globally installed programs. Keep optional tools out of the default static worker. Use a separate execution VM for all project code, plugins, test services and browsers. Component headings identify the first consumer. Reuse selected modules and their dependency closures in the dedicated jobs below.

**Evidence.** The first 60 entries above use the three source groups in Pin evidence. The additions reuse the signed Ubuntu indexes and Homebrew snapshot, alongside upstream Rust manifests, Cargo checksums, GitHub release digests and npm SHA-512 integrity records. The initial ecosystem collection returned 44 metadata records. TypeScript 6.0.3 comes from locally cached npm registry metadata. The OpenCred tables use its lockfile at commit `7f7efc4e7af90ea29766446363c4406bff5e6642`, SHA-256 `9e28babf7df9bef2d949d6318b842cd7a581f12ce09a7d5d647ce7bea507a2d5`. Lockfile records describe compatibility inputs only. Audit them before execution.

Review the sources with `./scripts/collect-purple-metadata --ecosystems --plan`. Run without `--plan` using Python 3.11+ and curl to save a fresh `.purple-metadata/stack-*/report.json`. This checks the selected npm versions, tarball URLs and SHA-512 values against the catalog. Review Rust and browser metadata separately. Neither a registry checksum nor a local lockfile establishes a publisher signature.

### Interoperability checks to require

Use synthetic issuers, wallets, keys, users and tenants. Freeze clocks, trust anchors, schemas, DID documents, JSON-LD contexts and status data. Require a passing fixture and an explicit rejection reason for each negative case. Keep untrusted inputs bounded. Report only test IDs and decisions. Do not export claims, tokens, raw credentials or secret keys.

Area | Tools | Required fixtures
:---|:---|:---
[VC Data Model 2.0](https://www.w3.org/TR/vc-data-model-2.0/) and DIDs | Digital Bazaar VC, DID drivers, JSON-LD and Data Integrity | Separate proof validity from trusted issuer, permitted proof purpose, verification method, validity window and holder binding. Reject unknown remote contexts
[Credential status](https://www.w3.org/TR/vc-bitstring-status-list/) | Bitstring status list library | Distinguish revoked, suspended, valid, stale and unavailable. Never silently accept missing required status
[Selective disclosure](https://www.rfc-editor.org/rfc/rfc9901.html) | SD-JWT VC, jose, optional BBS suite | Separate core SD-JWT, the VC profile and BBS derived proofs. Check disclosed claims, audience, nonce and replay. Confirm unrequested attributes stay absent
[Issuance](https://openid.net/specs/openid-4-verifiable-credential-issuance-1_0.html) and [presentation](https://openid.net/specs/openid-4-verifiable-presentations-1_0.html) | OpenID4VC libraries and OpenCred fixtures | Test proof binding, DCQL selection, client identifiers, encrypted responses and mixed credential requests. Keep final and draft 18 expectations separate
mdoc, mDL and wallet transport | @auth0/mdl, CBOR, HPKE, X.509, ZXing | Check COSE signatures, certificate trust, device binding and transcript mismatches. Exercise ISO 18013-7 Annex C and Apple and Google Digital Credentials API response fixtures separately
[OAuth](https://www.rfc-editor.org/rfc/rfc9700.html) and OIDC | openid-client, oidc-provider, jose | Require exact redirect, PKCE, issuer, audience, state, nonce, expiry and approved algorithms. Test local key rotation and token type confusion
[WebAuthn](https://www.w3.org/TR/webauthn-3/) | SimpleWebAuthn, libfido2 and Playwright | Match RP ID, origin, challenge and user verification policy. Test registration, authentication, cancellation and reused challenges
Enterprise federation and lifecycle | Node SAML, xmlsec1 and SCIMMY | Require the consumed assertion to be signed and bound to the recipient and request. Test clock limits, group removal and deactivation
Authorization | OPA, OpenFGA and zcap | Cover default deny, role and attribute changes, cross-tenant isolation, revocation and delegated scope. A successful login must confer no implicit resource access
Cryptographic interoperability | OpenSSL, libsodium, jose and SoftHSM2 | Use published vectors and throwaway PKCS#11 keys. Check certificate usage, chain ordering, algorithm policy and malformed encodings. Record hardware-backed results separately

Start with OpenCred’s existing `test/bedrock` cases for native presentations, client IDs, holder binding, X.509, DCQL, Annex C and Apple and Google wallet responses. These were identified by inspection. No suite has been run. Bedrock integration needs a separately approved MongoDB environment. PostgreSQL applies only to projects that use it.

### Identity protocol fixtures · optional `sec-dev`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
openid-client | `6.9.1` | MIT | [npm SHA-512](https://registry.npmjs.org/openid-client/-/openid-client-6.9.1.tgz) `c32b12463b4d451a6ed52fc7095690ecb44f48d738da5852d6ccc1d528a1553700da401aae9ccacaf01dfac8c55f8d64cbb8836e519eace442f004b0a6ddf3a8` | Exercise an OIDC relying party against a private test issuer.
oidc-provider | `9.16.1` | MIT | [npm SHA-512](https://registry.npmjs.org/oidc-provider/-/oidc-provider-9.16.1.tgz) `27c6fb258f4e498a007ebb84c1acc861ea354e8bb902e161e3d73e2581f83b1730fd4a4b8494e18ab510029eec96a3452964ae3036616a8d28812f2a8b907407` | Provide the other end of the authorization flow with a synthetic tenant and locally generated keys.
@openid4vc/oauth2 | `0.11.0` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/@openid4vc/oauth2/-/oauth2-0.11.0.tgz) `e5c0a474691332e07702d561956d7cef1f44711e86b103c6a2a18ff94a4e0c97d23ecbaf87057c216ec03c2b31b4403b11b0d1ec06f0db434049300e07aa2d1e` | Supply the OAuth implementation used by the issuance and presentation libraries.
@openid4vc/openid4vci | `0.11.0` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/@openid4vc/openid4vci/-/openid4vci-0.11.0.tgz) `4762ec8e408c4f0d158a90f82a2dc781be7e34ce81a63366bbbd6267b2617306df2a4e5a4d1ca40fa87539a274b0fa6cabc6dc85a66c525b53493bf7e6b77e5b` | Test issuance offers, proofs, metadata and nonce handling.
@openid4vc/openid4vp | `0.11.0` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/@openid4vc/openid4vp/-/openid4vp-0.11.0.tgz) `417016e4cb4df383b4cf707acc86471d00b6d244591d7613b3e363c205a2df47b6af290d746916c2f70a12ca1615196d06ed93ef61d32f1c65ac5e80458bbebf` | Test presentation requests, DCQL selection and response binding.
jose | `6.3.1` | MIT | [npm SHA-512](https://registry.npmjs.org/jose/-/jose-6.3.1.tgz) `9a4f77897fb11b16062eb1380a551943b7a37c122be813bc659274fec14794c000d6524946455337578e39ff8e587bd7e9dd321008b1c723ce13b3faa1984e12` | Use modern JOSE in the independent reference harness. Keep OpenCred’s locked v5 separate.
@sd-jwt/sd-jwt-vc | `0.25.1` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/@sd-jwt/sd-jwt-vc/-/sd-jwt-vc-0.25.1.tgz) `4de3dc6b2cf1df2222a099f4de1401451d09bb9996a912b54c95c5e4dc6e8a0baf977c4888070e5fd370a7ec0de0d3828fc25b248589383956a214255b7320fd` | Check selective disclosure and key binding. Gate each draft revision against matching vectors.
@simplewebauthn/server | `14.2.1` | MIT | [npm SHA-512](https://registry.npmjs.org/@simplewebauthn/server/-/server-14.2.1.tgz) `49757da0e56c5684b6db06b123942f3958d4499fa7ec14c86db324976328009d83f84a022da4d43959b8e78c1549c2c39aefff1f74a935fbc35abc197ec33678` | Exercise relying-party registration and assertion verification offline.
@simplewebauthn/browser | `14.2.0` | MIT | [npm SHA-512](https://registry.npmjs.org/@simplewebauthn/browser/-/browser-14.2.0.tgz) `350948dcfa8604227a1cdfd574496d196af87ea3dac1b0dfb6050b80c24a77d1fce2b709fc8eeed75cd78c2cfb8411dfdff46584e85721eb8f268ee36c986eef` | Test browser ceremony serialization separately from server verification.
@node-saml/node-saml | `5.2.0` | MIT | [npm SHA-512](https://registry.npmjs.org/@node-saml/node-saml/-/node-saml-5.2.0.tgz) `6d68c6ad26667a737e4a215c0f143b0e2d82d74f272b68e87c9d0d4f9e82fcd0bf10b9a3652fba40ea5fe9807233a7fe78b4e07e2b2b615770b0d455f9766cc6` | Validate SAML responses and metadata in an isolated service provider.
scimmy | `1.3.5` | MIT | [npm SHA-512](https://registry.npmjs.org/scimmy/-/scimmy-1.3.5.tgz) `253ad43a8a87d60307db3661824d35846818edc1fdbf8a94962e5bdce19554ece303063c878676992347f245e35b6a73f32a73a6246e304b45181696416273ef` | Model provisioning, group changes and deactivation with in-memory resources.
@digitalbazaar/bbs-2023-cryptosuite | `2.0.1` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/bbs-2023-cryptosuite/-/bbs-2023-cryptosuite-2.0.1.tgz) `530eda0d2b827a12d4b224ac4e2da86f5850f00815abe8d5dce82f3ec3b3cbf026221db21bd920dad342bfa3e78163f23a6dd50b3a25c21fb93335b24804a2c3` | Optional BBS derived-proof interoperability with versioned test vectors.

### Credential and wallet interoperability · sec-hermetic project inputs

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
@digitalbazaar/vc | `7.3.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/vc/-/vc-7.3.0.tgz) `9623dde1f0906065c1dda4d463b5cdb76038d441b0c1d08976a42f3a35e9d724b02e9b6f89f39803f12f9558897c58230de5390da484781fb6575fc163aa0c1c` | Use the verifier’s own VC and presentation API for fixture compatibility.
jsonld | `9.0.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/jsonld/-/jsonld-9.0.0.tgz) `a633087645df0b54f6c2b5fd07d8b6b978467720a681e737aa0321b7e4c38fe4b4a97ddb8d631051f2fb35ea8486e4538bc1b9112ce62fdb869524fb9f34845a` | Expand and normalize linked data with a local-only document loader.
@digitalbazaar/did-io | `2.2.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/did-io/-/did-io-2.2.0.tgz) `9a972d8127ff096b2bfce28c8bb860297129eb3bf4fba8f7f5341c79e8583b5fcdb2ab293f808eefabed963382fca391a45b85f16e72212c85de791c44716049` | Dispatch DID resolution only to approved local drivers.
@digitalbazaar/did-method-key | `5.3.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/did-method-key/-/did-method-key-5.3.0.tgz) `6e77157210c9804a351be8c951e79c28cb2475ceb97e288710805be38ca38feff7f8fde5f96316f68cc21f892d4081dffb6fc5941144b07f81e3608e784d4156` | Resolve self-contained key fixtures without network access.
@digitalbazaar/did-method-jwk | `2.0.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/did-method-jwk/-/did-method-jwk-2.0.0.tgz) `238dba1e3f75bfb0b0c11d163c7deba86072d9a4c19754800928876307bf7831f3fb57b146c65fe896f19fbd83ba0713c22f3eb81cc06add5828e0a5251d0e04` | Resolve JWK-form DID fixtures independently of did:key.
@digitalbazaar/did-method-web | `1.0.1` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/did-method-web/-/did-method-web-1.0.1.tgz) `63383a355fa7f6e20415ea9e2b391a3a428d7e84d3efca7676207eab63564726fcdd6b128a440fa016e8dd83139fa4db41c2c1f1c2697c5ceb40e6ae4ea26d6b` | Replay a fixed local DID document for the web method. No outbound lookups.
@digitalbazaar/data-integrity | `2.5.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/data-integrity/-/data-integrity-2.5.0.tgz) `a2122278b7e0b4f414f4161f8f478a362cf9e7f6433a4e58484f4537f1e7d1e5f323c590ccb93346f0bca6f067ceecd70e00ac8cf752a98bf3a24e4fa0294c05` | Apply purpose and verification-method checks for Data Integrity proofs.
@digitalbazaar/ecdsa-rdfc-2019-cryptosuite | `1.3.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/ecdsa-rdfc-2019-cryptosuite/-/ecdsa-rdfc-2019-cryptosuite-1.3.0.tgz) `46183ef869c6587276f50c964c55b4b51a9dfee18b00322c2d512ad74cc420063b0fd49ca122edc98cf067fcc1b9e0535c75ebb435042f949fad2bdc2932c5ca` | Check ECDSA proofs over RDF canonicalization fixtures.
@digitalbazaar/eddsa-rdfc-2022-cryptosuite | `1.3.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/eddsa-rdfc-2022-cryptosuite/-/eddsa-rdfc-2022-cryptosuite-1.3.0.tgz) `21cc582a7c5811a275c4b11cb1d74861bfa8a103d0f29339e0d2830c7e5e0e917ca4463913f76aae426ffa8eb21d4ba85c38f08e1bcf4128fa9c4d2b177d90ff` | Check EdDSA proofs using the matching canonicalization suite.
@digitalbazaar/vc-bitstring-status-list | `2.0.1` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/vc-bitstring-status-list/-/vc-bitstring-status-list-2.0.1.tgz) `ab80c937d3dcfac89df09bb7a5eaf0896703d583af05887061550460c44e2cde22e26ea7db81e57242a6b2b2c861a078928f4c76e67c79e453c7100334b8e4bc` | Evaluate suspended, revoked, valid and unknown status using frozen lists.
@digitalbazaar/zcap | `9.0.1` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/@digitalbazaar/zcap/-/zcap-9.0.1.tgz) `2b207ff3c60b6870e048bffb46b0bf218f86eb442c7575fa0f0d737a1d38f8cb0814a9808607e84d1a14b5b7a7fdc8a4aa0f8e62c8e1267fb0c163527f92c9c0` | Exercise capability delegation boundaries in local authorization tests.
did-jwt-vc | `4.0.16` | ISC | [npm SHA-512](https://registry.npmjs.org/did-jwt-vc/-/did-jwt-vc-4.0.16.tgz) `8aceff7b629d2f0b433f72539dff6c2e151e05017d021c868c1b8900056ce54d947fc0817214700f2733b474090b1d6fa0169b569aeb9806bd34931dfaa59c48` | Retain compatibility with the project’s legacy JWT credential format.
@auth0/mdl | `3.0.1` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/@auth0/mdl/-/mdl-3.0.1.tgz) `0f54ab78174a3d0b600b704f3347f2a07cae34c58d7d14bedc6c0d034b1d0b9392242317a1ca161b03ed82ee27940545d10f8b9a73ab7287c8d9f3733bc7188e` | Parse and validate synthetic ISO mdoc and mDL presentations.
cbor-x | `1.6.5` | MIT | [npm SHA-512](https://registry.npmjs.org/cbor-x/-/cbor-x-1.6.5.tgz) `c8eeb80b19d287a929fa91cd44af487f09ccbc207e73c1ef9948d063ff65f58445d3f7003e46bfb541cbc12eb842a529142ab7fceb5b2b38952585c7d846918a` | Inspect binary CBOR encoding and preserve original signed bytes.
@hpke/core | `1.9.0` | MIT | [npm SHA-512](https://registry.npmjs.org/@hpke/core/-/core-1.9.0.tgz) `a45c569759cd25e40249416cefe1806e51ef5c10a39fd10f37ae6f74a95842297669445a4717c630eeaf04a1aa9b56074cac2203125034423bd0f6d2a3030ff5` | Exercise wallet response encryption with published test vectors.
@peculiar/x509 | `2.0.0` | MIT | [npm SHA-512](https://registry.npmjs.org/@peculiar/x509/-/x509-2.0.0.tgz) `af5d2592ecba04d7d19b261d4407e0bba76ad073a6c8857638b857584de00c43c1757d5bf268b3b495725ff5315a12f07a63720cfdc22d91e90f10f0498d3168` | Run certificate tests with the project’s own WebCrypto parser and compare with OpenSSL.
@bedrock/oauth2-client | `7.2.0` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/@bedrock/oauth2-client/-/oauth2-client-7.2.0.tgz) `e6bf30c16d67e38c34cd51f4d65351ff3a8d4919278845f5f2d3fbfaf07fac09dd8e434fbc7a20c657f60adc0d2898eefb36a0709e82301c4df76ddb7a5a977d` | Exercise the application’s OAuth integration with a local issuer.
jose | `5.10.0` | MIT | [npm SHA-512](https://registry.npmjs.org/jose/-/jose-5.10.0.tgz) `b3edc097fa7d837d88abea2a5f1916fffee393656283a145d4216acd55e84d45eddaacfcf5859b2fe3b04b5ecd15812fc42df99f414a7863b62c6612c5e3361a` | Reproduce the application’s locked JOSE version. Do not treat this as the baseline for new projects.

### Cryptographic formats and trust · optional sec-dev

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
openssl | `3.0.13-0ubuntu3.18` | Apache-2.0 | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/o/openssl/openssl_3.0.13-0ubuntu3.18_amd64.deb) `613feb6d98ad1d1b11738063dd075c4d1695295f4fe62e6b28ea020bedb534cd`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/o/openssl/openssl_3.0.13-0ubuntu3.18_arm64.deb) `13b2fc0a23be567e53e2012707c7aa8bd8d8ef187ba22470b5e1b546c877b80f` | Validate X.509 paths, certificate purposes and test signatures with the same ABI as libssl-dev.
libsodium | `1.0.22` | ISC | [source](https://download.libsodium.org/libsodium/releases/libsodium-1.0.22.tar.gz) `adbdd8f16149e81ac6078a03aca6fc03b592b89ef7b5ed83841c086191be3349` | Cross-check supported Ed25519 and X25519 vectors with an independent native implementation.
SoftHSM2 | `2.7.0` | BSD-2-Clause | [source](https://github.com/softhsm/SoftHSMv2/archive/refs/tags/2.7.0.tar.gz) `be14a5820ec457eac5154462ffae51ba5d8a643f6760514d4b4b83a77be91573` | Simulate PKCS#11 object permissions in a disposable token store with throwaway keys only.
libfido2 | `1.17.0` | BSD-2-Clause | [source](https://github.com/Yubico/libfido2/archive/refs/tags/1.17.0.tar.gz) `ace062d14a482ff9325410ff63d06c8b5fe87e79ebc18dda07add2bc0188c77f` | Parse synthetic FIDO2 assertion and attestation fixtures offline. No USB device access.
XML Security Library and xmlsec1 | `1.3.13` | MIT | [source](https://github.com/lsh123/xmlsec/releases/download/1.3.13/xmlsec1-1.3.13.tar.gz) `7e500061eed734c55d74c786998e7562e55b1aaa72a2dff8ce3130b4c5b832d5` | Check XML signatures in explicit SAML fixtures with external references and network resolution disabled.

### Service contracts and access control · optional sec-dev

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
openfga | `1.23.1` | Apache-2.0 | [source](https://github.com/openfga/openfga/archive/refs/tags/v1.23.1.tar.gz) `269340955d60fc18a8d6f0fb0cc5bc49d0d72b35ee3ea65044dee1301eed3719` | Test relationship tuples and authorization models in an isolated disposable service. OPA handles attribute-based policy.
buf | `1.76.0` | Apache-2.0 | [source](https://github.com/bufbuild/buf/archive/refs/tags/v1.76.0.tar.gz) `03f461d8e5a325bc67a86172994a8e9ec7de167a5aca0d256e4d72c314ee1f49` | Lint protobuf schemas and compare API changes to an offline baseline.
PostgreSQL 17 | `17.12` | PostgreSQL | [source](https://ftp.postgresql.org/pub/source/v17.12/postgresql-17.12.tar.bz2) `9cf136a703d8ee2f83465c43be4e9e8e7930c82b0bfba13be7e2537be769ac55` | Test tenant isolation and migrations against a temporary database only when a project declares PostgreSQL.

### Mobile boundaries

Use Linux for Kotlin/JVM, portable Swift, React Native’s JavaScript, Android package and Apple plist inspection, and QR fixtures. Require pinned Gradle wrappers, plugin checksums and offline dependency verification or Swift Package.resolved plus mirrored archives. Keep Android SDKs and emulators in separately licensed jobs. Use a dedicated [Xcode Mac](https://developer.apple.com/support/xcode/) for iOS builds and a separate device lab for wallet entitlements, hardware keys, biometrics, NFC and BLE. Wire fixtures cannot validate those properties. Add Flutter and Dart only with a project-specific SDK and pub lock.

### Mobile and wallet artifacts · optional sec-dev

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
kotlin | `2.5.0` | Apache-2.0 | [source](https://github.com/JetBrains/kotlin/releases/download/v2.5.0/kotlin-compiler-2.5.0.zip) `eed3e0c994d7588d27f74e80c5623a97118006d78ed2c5bb756af97903815a27` | Compile portable wallet and serialization modules on the pinned JVM.
gradle | `9.9.4` | Apache-2.0 | [source](https://services.gradle.org/distributions/gradle-9.9.4-all.zip) `69da9326e9172e435e986b750a438985ebd0b5ba2b908150f4e04b3be18f15d1` | Use only with a matching project wrapper and verification metadata. Maven remains the separate Maven build path.
ktlint | `2.0.0` | MIT | [source](https://github.com/ktlint/ktlint/releases/download/2.0.0/ktlint-2.0.0.zip) `e3d007d6140127f5323a9c8ddc619ce95ababab3868f87998371cef75ee3b1f6` | Lint Kotlin sources without loading project Gradle scripts.
bundletool | `1.18.3` | Apache-2.0 | [source](https://github.com/google/bundletool/releases/download/1.18.3/bundletool-all-1.18.3.jar) `a099cfa1543f55593bc2ed16a70a7c67fe54b1747bb7301f37fdfd6d91028e29` | Read Android App Bundle manifests and validate reviewed bundle structure offline.
apksigner | `31.0.2-1ubuntu1` | Apache-2.0 | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/a/android-platform-tools-apksig/apksigner_31.0.2-1ubuntu1_all.deb) `37a04ceb8c80b6956dd702b99d3a6b7cae1c0e8085d1334adc77b8f92a3117e6`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/a/android-platform-tools-apksig/apksigner_31.0.2-1ubuntu1_all.deb) `37a04ceb8c80b6956dd702b99d3a6b7cae1c0e8085d1334adc77b8f92a3117e6` | Verify supported APK signatures against fixture certificates. Require SDK-specific verification for newer schemes.
Swift for Linux | `6.4.3` | Apache-2.0 | [source](https://github.com/swiftlang/swift/archive/refs/tags/swift-6.4.3-RELEASE.tar.gz) `bb81b230b21c408b5dd9aae46063961a129c7fbf1b68e844fef4f1871c96a5f2` | Compile and test Swift packages that support Linux. Gate on the complete Swift toolchain and SDK inputs.
swiftformat | `0.64.8` | MIT | [source](https://github.com/nicklockwood/SwiftFormat/archive/refs/tags/0.64.8.tar.gz) `587b2d2eb33da484bc5d7649f5953bb622528bd3540e1aec84d4c19550617976` | Check Swift formatting from a trusted configuration without invoking Xcode.
libplist | `2.8.1` | LGPL-2.1-or-later | [source](https://github.com/libimobiledevice/libplist/releases/download/2.8.1/libplist-2.8.1.tar.bz2) `2a1792e5820e1657c173735fde75baeebd6dd967d2ac47be1e3891ddc64ebefa` | Inspect static Apple property lists with plistutil, including declared URL schemes.
zxing-cpp | `3.2.2` | Apache-2.0 | [source](https://github.com/zxing-cpp/zxing-cpp/releases/download/v3.2.2/zxing-cpp-3.2.2.tar.gz) `b862b3207e482f9259be0f9bde70c009e632969d0caf35807143c80153182dfb` | Round-trip synthetic QR engagements from supplied images. No camera or live links.

### Web isolation

Use Node 22.24.0 with npm 10.9.9 for OpenCred. The lock has 1,140 dependency entries with SHA-512 integrity. Review the five install-script flags individually (`@parcel/watcher`, `@scarf/scarf`, `cbor-extract`, `core-js`, `fsevents`). Exclude Darwin-only inputs on Linux. In a sealed job, begin with [npm ci](https://docs.npmjs.com/cli/v10/commands/npm-ci) using `--offline --ignore-scripts --no-audit --no-fund`. Require explicit review of native steps and block telemetry. Match pnpm or Yarn to the repository manager and lock. Require frozen offline installs with no implicit Corepack downloads. Keep Vue, React, Next, Angular and Svelte versions in each project’s own cache.

Run [Playwright](https://playwright.dev/docs/docker) only in an isolated browser VM using private IPC and fixture origins. Check keyboard navigation, accessibility and visual baselines. Require Chromium revision 1260, Firefox 1589 and WebKit 2413 per the [revision file](https://raw.githubusercontent.com/microsoft/playwright/v1.66.1/packages/playwright-core/browsers.json) SHA-256 `d70d76f8d6962534df5511563dc88340e0e88d47482d525e2dbee2430f9a403a`. Fail the job if a sandboxed engine is unavailable. Do not relax Cell seccomp.

### Web build options · `sec-toolchains`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
Node.js 24 | `24.24.0` | MIT | [source](https://nodejs.org/dist/v24.24.0/node-v24.24.0.tar.xz) `8ee4652b61182ed3770d20d2d2e3ac9cdab571328ebd3f0289359ae2392fbbdd` | Separate LTS environment for projects and package managers requiring newer Node. Select exactly one major per job.
pnpm | `12.30.1` | MIT | [npm SHA-512](https://registry.npmjs.org/pnpm/-/pnpm-12.30.1.tgz) `d097715d3b7b03933428fe0674dbcebd8feba73d08a05d9e0280138846b4aefecf56d8bf809fca0cd7e7362f28e16cb5fdd5fcd9effd5b44269da9895d4ac7a9` | Only for pnpm locks. Mirror the exact platform-specific content store.
@yarnpkg/cli-dist | `4.19.0` | BSD-2-Clause | [npm SHA-512](https://registry.npmjs.org/@yarnpkg/cli-dist/-/cli-dist-4.19.0.tgz) `8e3bf83483e5cfdef8094c4621d403b8aee645bd5fdba04521d90292e15c33feb82d3f6d4d1563eff52a12ff5b701f03285bed530ebcd02568ef56c406c1e3b8` | Only for modern Yarn locks. Require checked plugin hashes and an immutable cache.
node-gyp | `13.2.0` | MIT | [npm SHA-512](https://registry.npmjs.org/node-gyp/-/node-gyp-13.2.0.tgz) `851346ce097e8a4759a2eadce5c8bf5fec6ce1bb088b75eca49b5d4d3a540d63b893d4b9bc900587f407e8f7df16ddb6f46ca5f9894ef94e6918ae2e8e463f18` | Compile authorized native modules against mirrored headers for the selected Node ABI.

### Web development · `sec-dev`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
prettier | `3.10.3` | MIT | [npm](https://registry.npmjs.org/prettier/-/prettier-3.10.3.tgz) `ffa3b7561988ecf005bf73684c2a04364470f11c8c12834224bc8915d797467c` | Format supported files with pinned plugins. Check mode by default.
stylelint | `18.2.0` | MIT | [npm](https://registry.npmjs.org/stylelint/-/stylelint-18.2.0.tgz) `3db58fafe9dda8152e06097c3cc25059fe0bea49fdbefd31d09ac8bb6d144b77` | Enforce stylesheet rules that ESLint does not cover.
typescript-eslint | `8.76.0` | MIT | [npm SHA-512](https://registry.npmjs.org/typescript-eslint/-/typescript-eslint-8.76.0.tgz) `3d66ae4bcb7db66172b07ec9c2d58f9d173b3f0d81f9bf2fe98bea089245bb8aba4a5e63e36c88537782a2945d12e1fe1fa3b5f46f5eb18067d00d5795c6ead2` | Typed ESLint rules with a compatible local compiler and parser pair.
vue-tsc | `3.4.3` | MIT | [npm SHA-512](https://registry.npmjs.org/vue-tsc/-/vue-tsc-3.4.3.tgz) `47bffae5d5c639691f13aeb1bb8417eb8288db81ad7cd294bed77bd7cbd635520cb9297da6a5dd6c784159a86cab1131d932953a13f1029be67b7a55309a92b5` | Type-check Vue single-file templates alongside script types.
knip | `6.56.2` | ISC | [npm SHA-512](https://registry.npmjs.org/knip/-/knip-6.56.2.tgz) `376d010c6f0b2cc8fcc7a29d36e126cef5ef63224efe211e0a337071bb78499e04971df38963ebc2ac2d569a170acb008b9b2a76833ef060f71516723ea2e327` | Identify unused exports and dependencies with a reviewed framework configuration.
vite | `8.4.4` | MIT | [npm](https://registry.npmjs.org/vite/-/vite-8.4.4.tgz) `8a387f5517df1a0252a493749654ebf5061f8f9704b8ad6578725c4896445146` | Build Vite-native workspaces from pinned plugins. Retain Webpack for existing Webpack projects.
vitest | `5.1.2` | MIT | [npm SHA-512](https://registry.npmjs.org/vitest/-/vitest-5.1.2.tgz) `5486b6c17576d3c5ab69751bcc7f9d414ac6705a4fb9a89103c1e58574bc47afeccbd7329f0e8e32a1a3f1f980947d61a2dee1b930ad594135e3e15d5d4dde2f` | Run native Vite tests. Do not replace existing project test frameworks.
@vitest/coverage-v8 | `5.1.2` | MIT | [npm SHA-512](https://registry.npmjs.org/@vitest/coverage-v8/-/coverage-v8-5.1.2.tgz) `546d092efd13e24af57d1e9001f7bc3d3a2ef85adce2dd2ee23fa82a00c7ddd8c9a456b0cc17c6c97d78ff3e7a357a024cd7a6dce12987308985ce03904eb6c5` | Use V8 coverage with the matching Vitest version.
fast-check | `5.0.1` | MIT | [npm SHA-512](https://registry.npmjs.org/fast-check/-/fast-check-5.0.1.tgz) `421ab32391f00c195889ed3e45e96016f6ff33cbda7526aadb79c01ac554f0a0d8ad502883edb1309ece38b2e1404b0247886343e50c48d3176810672a367b7c` | Generate typed JS and TS properties and retain minimal reproducer seeds in scratch.
jsdom | `31.3.0` | MIT | [npm SHA-512](https://registry.npmjs.org/jsdom/-/jsdom-31.3.0.tgz) `8727f61c057b7a98521031499890c480da8f6f7d3775350b7008122569db34ccd277545c6a3fc2359e8d50a9c0ddbe7d5af94c9eae23b9f4c9d71f53358d5f99` | Unit-test DOM behavior without launching a browser.
@testing-library/dom | `10.4.2` | MIT | [npm SHA-512](https://registry.npmjs.org/@testing-library/dom/-/dom-10.4.2.tgz) `cb3af64bd1f2008761cf6ffaa8781bb3aeb943b3ca55c0c5d39bec3a51cfc46d66a37ea02957ac75855e0cb9d781f8c9d370ab291934f249dcebe13ff66f2fd9` | Assert user-visible semantics and accessible names in DOM tests.
msw | `3.0.11` | MIT | [npm SHA-512](https://registry.npmjs.org/msw/-/msw-3.0.11.tgz) `f86723a8d104a3c675bfac6d188d7ee1bf33326a818dbf276a324a29fa974911e7d3cbaec15ad2765b3747f2bd6add091804b391a849d3c9fa6f78ab4e14be04` | Provide deterministic synthetic API responses. Reject unhandled requests.
@stoplight/spectral-cli | `6.17.1` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/@stoplight/spectral-cli/-/spectral-cli-6.17.1.tgz) `fde789f33e2787b4db61f3b4ab0242fb2fd9e9f1e2b0cb37a1b6ec51af585b9dac91f51c028d0ef602dcb48710e8306cd38464f7812b3c3948ffbbce3b44db47` | Check OpenAPI contracts using local schemas and reviewed rules.
TypeScript for typed lint | `6.0.3` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/typescript/-/typescript-6.0.3.tgz) `cb64efbb14993c3c906a490544f6472859be28a56a222b1d83dfc26709bd7edbca5cb3fc3515a3dfcfce0e335baf8dd2b285ea36e022b047f519d0b1a9671d07` | Isolate this compiler for typescript-eslint 8.76.0, which requires TypeScript below 6.1.

### OpenCred UI compatibility · sec-hermetic project inputs

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
vue | `3.5.43` | MIT | [npm SHA-512](https://registry.npmjs.org/vue/-/vue-3.5.43.tgz) `a39a99a24b1d9e320abd6d6cad9dda6fba5c0cd6007ab06345ee780f42c12df45d09816b4a0047557a2431ab37e5ccd0734fff966c78fedb98e19350f917f636` | Render the application using its locked component runtime.
@vue/compiler-sfc | `3.5.43` | MIT | [npm SHA-512](https://registry.npmjs.org/@vue/compiler-sfc/-/compiler-sfc-3.5.43.tgz) `1426eb1b75cd09197e8ecde1bae2b1e0854704b4ef32426155ea636f148fbb5827e3258b698b4635076324665a332b5707aa9befaa900c398348bcbfbe49a579` | Compile Vue SFCs with the matching Vue version.
quasar | `2.15.4` | MIT | [npm SHA-512](https://registry.npmjs.org/quasar/-/quasar-2.15.4.tgz) `e91b63d0aaec540d0857dccc67a47b53b84ea702d2ffa134ea1b084951d13e7db52849b75c0c0776fcbdc56cf9930a96ada1d195c8ac1520eefca3cbe1540ad7` | Reproduce application-specific wallet views and dialogs.
webpack | `5.107.2` | MIT | [npm SHA-512](https://registry.npmjs.org/webpack/-/webpack-5.107.2.tgz) `bfb4615da25ba4c955d03ee10bb95bd846e7c64a1e52a7fdaa12abea5a33c77438f29985aeaa8d4666455041a68bba52c26e9f090d87d488ef0a41ea76955d8d` | Use the existing bundler and module resolution path for this project.
tailwindcss | `3.4.19` | MIT | [npm SHA-512](https://registry.npmjs.org/tailwindcss/-/tailwindcss-3.4.19.tgz) `de87e9f8b2fc13ea4afc9b8f2cf82054021a12e86f233e2a35c7f79c0d579f6a3fedf6fbb3f4d8a47870183bf5654dcf90196e515685f0fc821dc9b8f1c28b59` | Preserve the application’s v3 CSS pipeline and class generation.
postcss | `8.5.29` | MIT | [npm SHA-512](https://registry.npmjs.org/postcss/-/postcss-8.5.29.tgz) `e3d7068546d78fc41e9efd224ccc40d5c141cf15e872da42f548ddefbb7559c6c922bea717f788ee0ffc320c6b62574546e017be36bbc504706afa16ee482bc5` | Apply the project’s pinned stylesheet processing pipeline.
eslint | `10.9.0` | MIT | [npm SHA-512](https://registry.npmjs.org/eslint/-/eslint-10.9.0.tgz) `e4a7843896417c4540e3b6e816206c7fee8c9a62697df33ba84060e292e56b67b89e52a074a96a096d2848b386b13f16979b82189a6d2d5d5b91a892863f741b` | Keep the project version separate from the generic developer lint job.
eslint-plugin-vue | `10.9.2` | MIT | [npm SHA-512](https://registry.npmjs.org/eslint-plugin-vue/-/eslint-plugin-vue-10.9.2.tgz) `e20ed93f7a5872ea9ded9a74a7350a728b345be4648c1cf810676127dd8571893abf4dd38bf18ae4dc2382c8f11cafbdf1e5c36c778aed5b57d5acfbffc76864` | Check template rules outside generic JS lint coverage.
mocha | `11.8.0` | MIT | [npm SHA-512](https://registry.npmjs.org/mocha/-/mocha-11.8.0.tgz) `57209e51d18ddc0f659824d3806e32baf63d8b1c5a0e4fb1b7647fefffb500fe84a8d1be1bd38a933070855b55628357f18b3135280097c98ebf720078ea456f` | Run the existing unit suite without porting it to Vitest.
sinon | `22.1.0` | BSD-3-Clause | [npm SHA-512](https://registry.npmjs.org/sinon/-/sinon-22.1.0.tgz) `9f56a3176ac158c4ed1306ca730e147458389c29c376afd4e910e8c6d39dee86a93a5468279ca7c05c7ad28c113b2843a40f5084c662d2908eff1b66c058c6ef` | Control clocks for expiry tests and stub external services.

### Browser checks · optional `sec-dev` test job

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
@playwright/test | `1.66.1` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/@playwright/test/-/test-1.66.1.tgz) `24356416f18900e1b2a1df290b0eadb3f5f3fc859a2f4ce8f5514b311c1986b1e872ada31288662c9a35bab6414c84878f6386a1d6895fdcbe3b92698bce5380` | Drive deterministic end-to-end flows and visual assertions against fixture pages.
playwright | `1.66.1` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/playwright/-/playwright-1.66.1.tgz) `75cf49322d6650f4e7d2534a9312d940115b155de9536c498e308ac7a98d8b6d22a48237e968d61ac7fe621fc9ec7acbe5dc65e10b51dc6f3dd8afc52da6cc3f` | Supply the API backing the runner and the accessibility adapter.
playwright-core | `1.66.1` | Apache-2.0 | [npm SHA-512](https://registry.npmjs.org/playwright-core/-/playwright-core-1.66.1.tgz) `94fe5e7c097e8185a29c0c58e7bc3d366af1f38286e714f1c0d90ca7ec328041555c72cb8d222856a46a5b40e02652dc4ddaf8a8e2a3ca2c8c6f7b4b1f124102` | Bind the browser protocol and revisions to the exact Playwright release.
axe-core | `4.14.1` | MPL-2.0 | [npm SHA-512](https://registry.npmjs.org/axe-core/-/axe-core-4.14.1.tgz) `1477dafa598d8d065f273d6af302aa203c02e83131707b7fa648cd41bd3d6b734f8c22a0dab86ee6a6f64b8afbe804b214d36db85a2826965edfb3a0b9d546b5` | Run automated accessibility checks with no scripts fetched from a CDN.
@axe-core/playwright | `4.14.1` | MPL-2.0 | [npm SHA-512](https://registry.npmjs.org/@axe-core/playwright/-/playwright-4.14.1.tgz) `7123758a3ad62e794ea1fdb6b0f37846d5864a83e9b7b1b3395c8e2a89b28673eccb57cf36845d0622405338ae091b3c2a82b9d242ae7e231416dee2b40bb03a` | Inject the reviewed axe engine in the Playwright fixture context.

### Rust isolation

Use [frozen Cargo builds](https://doc.rust-lang.org/cargo/commands/cargo-build.html#option-cargo-build---frozen), vendored sources and pinned [components](https://rust-lang.github.io/rustup/concepts/components.html). Stage the complete target sysroot for each compiler. Resolve [Kani’s own toolchain](https://github.com/model-checking/kani/blob/kani-0.68.0/rust-toolchain.toml) separately. Never fetch channels at runtime. Restrict build scripts, procedural macros, doctests and compiler plugins to the execution VM. Disable shared caches for private sessions. Run Miri, bounded proofs and local fuzz tests only on approved unit harnesses. Report unsupported targets explicitly.

### Rust components · optional `sec-toolchains`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
Stable component index | `1.100.1 (20ddd0171 2026-11-25)` | Apache-2.0 OR MIT + component notices | [manifest](https://static.rust-lang.org/dist/channel-rust-1.100.1.toml) `5b7037aed7436905b9c8ebc5af92554df9e045408a294a8f08f216ff7687d273` | Use the compiler version above for every stable component.
rustfmt | `2026-11-27` | Apache-2.0 OR MIT | [amd64](https://static.rust-lang.org/dist/2026-11-27/rustfmt-1.100.1-x86_64-unknown-linux-gnu.tar.xz) `26c96dbf9253c9be9c340233d91ca9e385095335fd8a97a2698373e188620461`<br>[arm64](https://static.rust-lang.org/dist/2026-11-27/rustfmt-1.100.1-aarch64-unknown-linux-gnu.tar.xz) `c6a64e6b7fd254fb1aa30c64dc41df583f55a3366f42831b1a2d3103701eeea4` | Check formatting in CI.
rust-analyzer | `2026-11-27` | Apache-2.0 OR MIT | [amd64](https://static.rust-lang.org/dist/2026-11-27/rust-analyzer-1.100.1-x86_64-unknown-linux-gnu.tar.xz) `ccabb1ce7b77e7522f8ff857182630d3c2a459405b31a01dcb2541e8042d41b5`<br>[arm64](https://static.rust-lang.org/dist/2026-11-27/rust-analyzer-1.100.1-aarch64-unknown-linux-gnu.tar.xz) `4b2544b54a61c6922679291cdd202db72fb671bbd45c2fc369b8670a8ace2cd7` | Provide symbol navigation in the development VM.
LLVM tools for Rust | `2026-11-27` | Apache-2.0 WITH LLVM-exception | [amd64](https://static.rust-lang.org/dist/2026-11-27/llvm-tools-1.100.1-x86_64-unknown-linux-gnu.tar.xz) `0b5daa0ac9606041741552495a5bd8824623afe723a05d7f5deb657264c696bd`<br>[arm64](https://static.rust-lang.org/dist/2026-11-27/llvm-tools-1.100.1-aarch64-unknown-linux-gnu.tar.xz) `9d5ffafd47bbdc409ec6e8ae7c8ed12f9b056da495d4af9d1d0ebd9f7e6ca9fa` | Keep profiling tools aligned to rustc.
Wasm standard library | `2026-11-27` | Apache-2.0 OR MIT | [wasm32](https://static.rust-lang.org/dist/2026-11-27/rust-std-1.100.1-wasm32-unknown-unknown.tar.xz) `8021de8ffd8f11cd1f745fc9ea3cb3f48f6f4de453684aea7fd6e6d75c37a1f1` | Target wasm32-unknown-unknown for browser and wallet modules.
Miri and fuzz toolchain index | `1.102.0-nightly (995a63205 2026-12-14)` | Apache-2.0 OR MIT + component notices | [manifest](https://static.rust-lang.org/dist/2026-12-15/channel-rust-nightly.toml) `a87304c25be55afa7b78cf2b6755b7c48060a86fc4194761fe718807687a0589` | Stage matching rustc, Cargo, standard library and sources for the opt-in nightly job.
Miri | `2026-12-15` | Apache-2.0 OR MIT | [amd64](https://static.rust-lang.org/dist/2026-12-15/miri-nightly-x86_64-unknown-linux-gnu.tar.xz) `cdb8c092f5e28b6ff0997a6c17beb1d52cb787562b3a39e071097b0d0200dc93`<br>[arm64](https://static.rust-lang.org/dist/2026-12-15/miri-nightly-aarch64-unknown-linux-gnu.tar.xz) `767258f89ae5a4050c99c4574b6d77320686bb137276828e5add25f8f1e3717e` | Check supported unsafe Rust unit tests under the interpreter.
Rust sources | `2026-12-15` | Apache-2.0 OR MIT | [source](https://static.rust-lang.org/dist/2026-12-15/rust-src-nightly.tar.xz) `991f5d167d94f3a1a4fa4bc71477a19ea6c44eb5c15402f0e703b9cc875a7c67` | Build the Miri sysroot offline.
Kani toolchain index | `1.100.0-nightly (8925ea358 2026-08-20)` | Apache-2.0 OR MIT + component notices | [manifest](https://static.rust-lang.org/dist/2026-08-21/channel-rust-nightly.toml) `3c30cc655a7549d0b30015cd032f949e8723da5ad039f672d04520bbaea4e76d` | Keep the verifier’s compiler, rustc-dev, standard library, sources and LLVM tools private to Kani.

### Rust developer tools · `sec-dev`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
cargo-nextest | `0.9.154` | Apache-2.0 | [source](https://github.com/nextest-rs/nextest/archive/refs/tags/cargo-nextest-0.9.154.tar.gz) `a28b89f691c23ad41b0181598be87863878dc1b2be4a8e24716abbe39c6e6205` | Schedule test binaries with per-test isolation. Retain Cargo for doctests.
cargo-llvm-cov | `0.9.4` | Apache-2.0 OR MIT | [source](https://static.crates.io/crates/cargo-llvm-cov/cargo-llvm-cov-0.9.4.crate) `3b3c5d7dcee217b17526b88398dd92f95ff43929bc454eaaeccfced90f86f19f` | Collect source coverage with the stable compiler’s own llvm-tools component.
cargo-expand | `1.0.130` | Apache-2.0 OR MIT | [source](https://github.com/dtolnay/cargo-expand/archive/refs/tags/1.0.130.tar.gz) `0b76148a916ea2af5ccd62d259aee5501b99726e9052a1db017ab1763893ecc9` | Inspect generated code only in the execution VM since it may run procedural macros.
cargo-bloat | `0.12.1` | MIT | [source](https://github.com/RazrFalcon/cargo-bloat/archive/refs/tags/v0.12.1.tar.gz) `8195cebb94a740cd3b89611ae79d7d3e2d8fd8ec297f5a0f07efa7069ef05be7` | Attribute optimized artifact size to crates and functions.
cargo-machete | `0.10.1` | MIT | [crate](https://static.crates.io/crates/cargo-machete/cargo-machete-0.10.1.crate) `5b8da2cbb0a4e456c929614f45e7ca3f849c27497c347a7e9229bb3dd4a4570f` | Flag unused direct dependencies for review. Do not edit manifests.
cargo-semver-checks | `0.52.0` | Apache-2.0 OR MIT | [crate](https://static.crates.io/crates/cargo-semver-checks/cargo-semver-checks-0.52.0.crate) `2f944dd6f5bc545c207bd3380f3175f1ee61e4bcf7a6c363b4bf9c8983422101` | Compare the public API against an approved local baseline without fetching past versions.
proptest | `1.12.0` | MIT OR Apache-2.0 | [crate](https://static.crates.io/crates/proptest/proptest-1.12.0.crate) `b8530004ccb15eae51c7e40009fbe317f341f804db54dc033eec1c50be28cfa0` | Native typed property tests with shrinking. Include as a project-locked dev dependency.

### Rust interoperability and build acceleration · `sec-toolchains`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
bindgen-cli | `0.73.2` | BSD-3-Clause | [source](https://github.com/rust-lang/rust-bindgen/archive/refs/tags/v0.73.2.tar.gz) `5fc3277dd334e4bbbd7bdb8cad5d4fb87a667b2e95a2bae350a8d5424c280629` | Generate FFI bindings using the cataloged libclang and target sysroot.
sccache | `0.21.0` | Apache-2.0 | [source](https://github.com/mozilla/sccache/archive/refs/tags/v0.21.0.tar.gz) `9c4e1b4f0da88a35b4018141d8331535b538a662027d8138b39d1f8099df7027` | Optional local compilation cache scoped to one job. No remote backends or reusable private outputs.
wasm-bindgen-cli | `0.2.130` | Apache-2.0 OR MIT | [source](https://static.crates.io/crates/wasm-bindgen-cli/wasm-bindgen-cli-0.2.130.crate) `c37f6904387d19a319525c74af274c73912f3871c35555aa49f3ea64ebb2fc7a` | Generate bindings only when the project’s wasm-bindgen schema matches this CLI.
wasm-tools | `1.264.0` | (Apache-2.0 WITH LLVM-exception) OR Apache-2.0 OR MIT | [source](https://github.com/bytecodealliance/wasm-tools/archive/refs/tags/v1.264.0.tar.gz) `7e5377e651a477f7353030fba84b05d1c03673cb7d3c20cba799cc6009b653f9` | Validate and inspect WebAssembly modules without running them.

### Rust assurance · optional `sec-hermetic` test jobs

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
cargo-deny | `0.22.3` | Apache-2.0 OR MIT | [source](https://github.com/EmbarkStudios/cargo-deny/archive/refs/tags/0.22.3.tar.gz) `74d762e76b79d1d09250ae21f85a0461c2904c0de9558e13400c55dc843c9276` | Enforce license, source and dependency bans. OSV owns advisory findings.
cargo-auditable | `0.7.8` | Apache-2.0 OR MIT | [source](https://github.com/rust-secure-code/cargo-auditable/archive/refs/tags/v0.7.8.tar.gz) `42dc4181cccccac38b38d877febece32e324c3f72b2664c628113c1686926adc` | Embed dependency inventory in approved release builds only. Syft inventories the resulting artifact.
cargo-fuzz | `0.13.2` | MIT OR Apache-2.0 | [source](https://github.com/rust-fuzz/cargo-fuzz/archive/refs/tags/0.13.2.tar.gz) `88e179805e4fe4c9903720a004ef6903b0f28b27a22e74660cd72f58612f6b46` | Opt-in, bounded unit fuzzing of synthetic fixtures with nightly and libFuzzer.
Kani | `0.68.0` | Apache-2.0 OR MIT + notices | [amd64](https://github.com/model-checking/kani/releases/download/kani-0.68.0/kani-0.68.0-x86_64-unknown-linux-gnu.tar.gz) `32e2b484d73ede0bbf64a2cf0879c4259422497d8aec4ee67d448de9ae7843d3`<br>[arm64](https://github.com/model-checking/kani/releases/download/kani-0.68.0/kani-0.68.0-aarch64-unknown-linux-gnu.tar.gz) `0042d2688bf1550270def4a79c96aaeea138631818cb4ab5480120f2d51a942c` | Opt-in bounded proofs. Record harness, bounds and unsupported operations. Use the matching Kani toolchain.

## Runtime analysis and test jobs

The three new profiles are opt-in test environments. They add 24 records to the 164 earlier selections, plus four core prerequisites. The resulting 192 records include libraries, indexes and grouped tool releases. No executable or platform has passed a Workbench runtime test yet.

Use `./scripts/collect-purple-metadata --runtime` for the 11 additional non-Ubuntu sources. This saves metadata under `.purple-metadata/runtime-*/`. Use `--all` to include the Ubuntu indexes and the earlier sources. The combined collection recorded above predates this extension. The collector flags changed formula releases, checks the .NET checksum list and compares both Collector artifacts and the pycose wheel against these pins. A completed refresh does not approve a release.

**Runtime refresh, 2026-12-19.** All 11 metadata sources returned successfully. Seven formula records matched. Delve 1.28.0 is available for review alongside the proposed 1.27.2. The published OpenTelemetry and pycose digests matched. Keep pycose on hold pending maintenance review. No executable files were downloaded.

**Execution model.** The operator selects a commit, job type, approved harness, fixture set, target architecture and resource limits. Start a fresh VM with a read-only image and a separate non-root test identity. Mount only the signed build outputs, matching symbols and fixture data. Writable storage is bounded, nonswappable scratch. Disconnect external networking, DNS, host mounts, devices, provider access, CI credentials and the Cell controller. Use private loopback only where a test needs it. An application under test cannot select its own harness, write its verdict or change the test policy.

**Results.** The harness returns a bounded, schema-validated report with input hashes, tool versions, platform, case IDs, expected and observed outcomes, coverage gaps and normalized timing or counters. Use separate pass, fail, blocked and unsupported outcomes. A missing required test, timeout, truncated result, unknown platform or incomplete teardown prevents a pass. Drop raw application logs, headers, key material, packet bytes, stack locals, memory dumps and trace payloads at the job boundary. Treat all reported strings as untrusted. Export only through the existing explicit encrypted outbox flow. Destroy the VM and scratch on success, cancellation, timeout and failure.

**Cell integration gates.** These changes are required before the first repository pilot. They are design requirements, with no change to the installed runner.

1. Use the [directory importer](../../bin/cell_directory.py) for filtered working files, including repeated basenames. It sends a bounded tree through the existing [private bundle](../../bin/cell_modes.py) and the guest reconstructs ordinary read-only files on tmpfs. The [directory review guide](BUILD.md#review-a-directory) covers Git selection, exclusions and explicit output names. A filtered working tree does not establish provenance for a particular commit.
2. Give static review fixed operations for listing, reading, searching, scanning and writing a report. Remove [arbitrary shell access](../../templates/tool_worker.py) in that mode. Accept only reviewed scanner arguments, rules and configuration. Disable project plugins, hooks and automatic configuration discovery. Test that a fixture containing a project script, plugin and build instruction produces no execution marker.
3. Bind the verified worker tree in place of the [guest runtime mounts](../../templates/runner.py) for the tool worker only. Preserve the isolated controller and minimal synthetic environment. Verify the interpreter, loader, libraries and launch helpers under the actual worker UID. Reject missing components and any fallback to the guest tree.
4. Dispatch an approved test job outside the worker’s 60-second command and 64 KiB output limits. Only the trusted supervisor may start it. No general command interface, debugger endpoint or VM control channel is exposed to the agent. The ordinary worker retains its current seccomp and namespace restrictions.

**Pin evidence.** Seventeen new Ubuntu package pairs come from the signed Noble indexes below. Eight upstream releases use the signed formula snapshot above. The remaining three records use [Microsoft’s diagnostics release](https://github.com/dotnet/diagnostics/releases/tag/v10.0.750501), [PyPI](https://pypi.org/project/pycose/1.1.0/) and the [OpenTelemetry release assets](https://github.com/open-telemetry/opentelemetry-collector-releases/releases/expanded_assets/v0.167.0). Require binary hashes, provenance, transitive dependency locks and redistribution review before inclusion. The .NET CSV pin covers the checksum list. The [six artifact pins](#net-diagnostics-artifact-pins) below come from that list.

### Cell worker prerequisites · `sec-core`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
python3 | `3.12.3-0ubuntu2.1` | PSF-2.0 + notices | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/p/python3-defaults/python3_3.12.3-0ubuntu2.1_amd64.deb) `e691b9cc40841c41bbdc50bd794c876cb1b1801306ea27b06e9a1458180df1e9`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/p/python3-defaults/python3_3.12.3-0ubuntu2.1_arm64.deb) `ea792b91e0fc9e249b96b960d14e04a8b7107029988546e8dd3511b74a693a6c` | Provide /usr/bin/python3 for the isolated worker. Include the pinned 3.12 interpreter above and its standard library.
util-linux | `2.39.3-9ubuntu6.7` | GPL-2.0-or-later for setpriv + notices | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/u/util-linux/util-linux_2.39.3-9ubuntu6.7_amd64.deb) `87935e6e31f3619836c2976dfd3febf4c0f9a4a5b9c63a40adc77934f2ad5086`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/u/util-linux/util-linux_2.39.3-9ubuntu6.7_arm64.deb) `88779eb2d821a5d27f800dcb8123a3c34032ab25ccc9a2719e8013b05b78754d` | Stage only setpriv and its dependencies for the existing privilege drop.
tini | `0.19.0-1` | MIT | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/t/tini/tini_0.19.0-1_amd64.deb) `91119fce795e668bb4db2c94d1416127688242e1856f2fcf8cf2112dde8da57d`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/t/tini/tini_0.19.0-1_arm64.deb) `4846e4f601a17110f67e0128d41b6003217a2e55cd43286697229d2acd4f8cda` | Reap worker descendants and forward termination signals.
mawk | `1.3.4.20240123-1build1` | GPL-2.0-or-later | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/m/mawk/mawk_1.3.4.20240123-1build1_amd64.deb) `dc7f7f4dad4b48f6012ea65de3198d8376604afef39f06d65ec6167740e203c9`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/m/mawk/mawk_1.3.4.20240123-1build1_arm64.deb) `a6fa75e49de6327ccdbf664e905cde229df77116a966c310e81c778eba756dca` | Satisfy the existing synthetic awk alternative without exposing guest utilities.

### Debugging and performance · `sec-debug`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
gdb | `15.1-1ubuntu1~24.04.1` | GPL-3.0-or-later | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/g/gdb/gdb_15.1-1ubuntu1~24.04.1_amd64.deb) `7069c23ce3bc350646498e6607749c568f5c403b0db2204310a94baff3d85745`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/g/gdb/gdb_15.1-1ubuntu1~24.04.1_arm64.deb) `02c05784365c1f6b183c905d7f7074ff82316ca239bbc122cbefeee2b9aac3a5` | Source breakpoints and backtraces for a native child using matching symbols. Disable automatic project startup files.
Delve | `1.27.2` | MIT | [source](https://github.com/go-delve/delve/archive/refs/tags/v1.27.2.tar.gz) `8ea5979dfc5978c9690dc1dd533a830815441dd33617f4a61bcdff7d2c3c7e90` | Use Go-aware goroutine and stack inspection on a launched test binary.
python3-debugpy | `1.8.0+ds-4ubuntu4` | MIT + bundled notices | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/d/debugpy/python3-debugpy_1.8.0+ds-4ubuntu4_all.deb) `d6ab993369195aede2d084f43249a10b3edbdb15ba2277066d322ee9694fc64d`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/d/debugpy/python3-debugpy_1.8.0+ds-4ubuntu4_all.deb) `d6ab993369195aede2d084f43249a10b3edbdb15ba2277066d322ee9694fc64d` | Automate Python Debug Adapter Protocol sessions. Keep pdb for in-process inspection.
valgrind | `1:3.22.0-0ubuntu3` | GPL-2.0-or-later + notices | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/v/valgrind/valgrind_3.22.0-0ubuntu3_amd64.deb) `744e081e5cf3d5c598b499dbb7d2250ea3f2869dde4a4d7b231fe6114f347d7d`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/v/valgrind/valgrind_3.22.0-0ubuntu3_arm64.deb) `14c11555cadda5b14fdd383340146afe98408728aba403d6240583d85d36d05f` | Check a non-instrumented fixture with Memcheck when a sanitizer rebuild is unavailable.
strace | `6.8-0ubuntu2` | LGPL-2.1-or-later + notices | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/s/strace/strace_6.8-0ubuntu2_amd64.deb) `d588810ae26b06fee6678dc81e5b54f6efcde8e718e4589adb4d11d254b9820b`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/s/strace/strace_6.8-0ubuntu2_arm64.deb) `41a1f7409e46251b6e66db834456cbda1e4f0bf58c52d015a0130630f6ef0a24` | Compare syscall counts for a test child. Suppress argument and data capture.
linux-tools-6.8.0-155 | `6.8.0-155.155` | GPL-2.0-only + notices | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/l/linux/linux-tools-6.8.0-155_6.8.0-155.155_amd64.deb) `b10530bb328899c21e8a6429cff9dd2817c6584224672a1592a98aedf678daa2`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/l/linux/linux-tools-6.8.0-155_6.8.0-155.155_arm64.deb) `1b9be526fffb72692fa37dd22a465bfae3fe23f5fb88658cdd700005466399ad` | Use the perf binary for a matching test kernel only. Mark unavailable events explicitly.
FlameGraph | `1.0` | CDDL-1.0 | [source](https://github.com/brendangregg/FlameGraph/archive/refs/tags/v1.0.tar.gz) `c5ba824228a4f7781336477015cb3b2d8178ffd86bccd5f51864ed52a5ad6675` | Render sanitized folded stacks from local profiles. Stage the Perl runtime and disable external links.
hyperfine | `2.0.0` | Apache-2.0 OR MIT | [source](https://github.com/sharkdp/hyperfine/archive/refs/tags/v2.0.0.tar.gz) `f4b71df3c78e4cf752ca6fb6ebc4b025f7ea6a5ca5c48fea75f8a1fdb4c7d721` | Compare repeated fixture runs with fixed warmups and a recorded resource budget.
dotnet-counters, dotnet-trace, dotnet-dump | `10.0.750501` | MIT + notices | [checksum CSV](https://github.com/dotnet/diagnostics/releases/download/v10.0.750501/checksums.csv) `ddd3861df86687e2d031d5d7bb78a02dc2a3cc22f2c9a5e78ce6489a790a9c53` | Read counters, correlate EventPipe traces and analyze synthetic dumps. Verify the six platform artifacts against the pins below.

### .NET diagnostics artifact pins

Microsoft release 10.0.750501. These are published SHA-512 values from the pinned checksum list. Verify the bytes of all six downloads before admission.

Tool | Linux target | Artifact and SHA-512
:---|:---|:---
dotnet-counters | amd64 | [linux-x64](https://download.visualstudio.microsoft.com/download/pr/dotnet-diagnostics_20261005.1/E71238BF2ACD521D7A16828A648B3A182100B5E4942BFE7332EFFE86AD459EE8/dotnet-counters) `4c69d2d30ced60c36b403d64a1853b1b109c5cc1c43e2edb3164c74bd9db0fc4f2f787fe361f9e7b1925d82b12e6beac49f4df9728355ddaeaa41988318e2bf0`
dotnet-counters | arm64 | [linux-arm64](https://download.visualstudio.microsoft.com/download/pr/dotnet-diagnostics_20261005.1/58E390A7B28187B9FFFBE222D6264D1F2D085D56DCB49C5F1C75F73CCCF98BB0/dotnet-counters) `fc1fb8f6da139bc10512175ac062432c8b4eae4448449b202a70e9e24bb9fae9b0207cb4af0e30344a9e9a93168c132fdf2a8bf8f20bc7a659a5ab8dfe16a3eb`
dotnet-trace | amd64 | [linux-x64](https://download.visualstudio.microsoft.com/download/pr/dotnet-diagnostics_20261005.1/2243FF7AD095CE742D70C2276FF3317E2C9CC3E881FF171D0D89C2FBA8B76ABB/dotnet-trace) `a8528ade7e3ca6766903a3fb92441e75cc1d32be149079f7999de13d015b2169bf328a8145721a3d068959ae7c261cf1658b8070ef81ad72e96c4f67996baed1`
dotnet-trace | arm64 | [linux-arm64](https://download.visualstudio.microsoft.com/download/pr/dotnet-diagnostics_20261005.1/4362A506A076616A1D9C05804B4DFC3646B5D57A9518204F1C5CC03238BB41D8/dotnet-trace) `38958e5b38efb664a644514a7e9980b82d73864f648c86fe26aaffbe2d18523db6b270bc033b2d66d3885b0a4bcb707410c71e1900be2416f0c1737d3254684d`
dotnet-dump | amd64 | [linux-x64](https://download.visualstudio.microsoft.com/download/pr/dotnet-diagnostics_20261005.1/390423FFAC2E83313BCA324D67EE598D74E62E1592026CA511CDE24F1ADD5330/dotnet-dump) `7a757434aaa8baf8d4afedbd886ef4f832a17b730cef8816eb9839ff3a48f572ed58cf8386f74f582fdebed7d0bbf9087b5d359b32d520870e323c4e36697599`
dotnet-dump | arm64 | [linux-arm64](https://download.visualstudio.microsoft.com/download/pr/dotnet-diagnostics_20261005.1/DED4BA55D112C1AC63984B2179A93E1CA9EC415E60E2255E8D4990036C0E3F81/dotnet-dump) `854907dd1ffd4d70b4cb0d359b42538a50d2b408994d25b442c931d4a23d1e4c1d7aee1dd5b0ed269a0382c3d8ae7c185f253752514be85d40fb9803cc531c51`

### Debugger acceptance cases

Launch only the supplied test process and its descendants. No attach to existing sessions, system-wide recording, host tracing, privileged container mode or administrative capability. Debug adapters use local pipes where available. Keep any necessary listener on isolated VM loopback with no forwarding. Disable automatic downloads, project initialization and unreviewed pretty-printers. If a kernel or sandbox disallows child tracing or performance counters, record the limitation and leave protections in place.

Target | Tool selection and reason | Required demonstration
:---|:---|:---
C, C++ and Rust | GDB for GNU symbols, LLDB from LLVM 22.1.8 for LLVM workflows, rust-gdb and rust-lldb from Rust 1.100.1 for Rust types | Stop at a known line, inspect a synthetic local value, step and assert the expected call stack. Verify symbol build IDs and reject a mismatched symbol set
Go and Python | Delve for goroutines, CPython pdb for local debugging and debugpy for automated stepping | Pause a known worker, verify a named frame and resume to a deterministic test exit
JavaScript and TypeScript | Node Inspector from the selected Node major, Chrome DevTools Protocol through pinned Playwright for Chromium | Use local source maps to resolve a TypeScript breakpoint. Verify an asynchronous stack and expected exception. Reject remote source map fetches
JVM | OpenJDK 21 jdb, jcmd, JFR and jfr | Step through a fixture method, observe a named thread and assert a known allocation event in a bounded recording
.NET | dotnet-counters for time series, dotnet-trace for event order, dotnet-dump for offline snapshots | Observe an allocation increase, a tagged event and a known synthetic frame. Keep dumps in scratch and verify deletion. This covers diagnostics only, with no managed stepping claim
Memory and concurrency | LLVM compiler-rt ASan, UBSan and TSan in separate builds, Valgrind for eligible uninstrumented binaries | Pair a clean unit fixture with a known failing diagnostic fixture for each supported tool. Require the expected diagnostic class and fail on unexpected findings
Timing and system calls | hyperfine, strace, perf and FlameGraph | Compare a fixed workload with its baseline on the same architecture. Require repeat count, median, spread and a known stack marker. Keep sampling optional when counters are unavailable

### Protocol analysis · `sec-protocol`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
curl | `8.5.0-2ubuntu10.17` | curl | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/c/curl/curl_8.5.0-2ubuntu10.17_amd64.deb) `b981dd27b940902363c8d29a508971b0158e910c80600fed8b4067bad7c52faa`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/c/curl/curl_8.5.0-2ubuntu10.17_arm64.deb) `61e49e4502a1d392f7feac55d1b49dcfb5c5ef39812522d3ff3f3c808708e6bb` | Check HTTP/1.1 redirects, headers and negotiation at a fixture origin. Hurl supplies declarative assertions.
nghttp2-client | `1.59.0-1ubuntu0.5` | MIT | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/n/nghttp2/nghttp2-client_1.59.0-1ubuntu0.5_amd64.deb) `3f37e6f098e8ce343a4329dfc55565ecac74faadf9b184b7f1738b5c2222af49`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/n/nghttp2/nghttp2-client_1.59.0-1ubuntu0.5_arm64.deb) `f47236cd8cb871ac65b14f0f1f8ee8b325d554de49c5aadc52e8636951decb49` | Inspect HTTP/2 stream and frame behavior with nghttp against the same fixture.
python3-websockets | `10.4-1` | BSD-3-Clause | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/p/python-websockets/python3-websockets_10.4-1_all.deb) `d6e73f4b5188844a246c925d5b9f070b5c52b48ac370f46d3946c3b6fdb3cece`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/p/python-websockets/python3-websockets_10.4-1_all.deb) `d6e73f4b5188844a246c925d5b9f070b5c52b48ac370f46d3946c3b6fdb3cece` | Exercise both sides of a local WebSocket session, including close codes and cancellation.
python3-dnslib | `0.9.24-1` | BSD-2-Clause | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/p/python-dnslib/python3-dnslib_0.9.24-1_all.deb) `92806e77ba371656d1b83ecf275d974082b4fd9020ac8fbec16ff62247b261a3`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/p/python-dnslib/python3-dnslib_0.9.24-1_all.deb) `92806e77ba371656d1b83ecf275d974082b4fd9020ac8fbec16ff62247b261a3` | Encode and decode local DNS packets. Serve a fixed zone without recursion or upstream forwarding.
grpcurl | `1.9.4` | MIT | [source](https://github.com/fullstorydev/grpcurl/archive/refs/tags/v1.9.4.tar.gz) `bea899ba2f483a951bf40aa05d41e069dd2f7bfe52d2a229717abfdb5620cb7c` | Use a checked descriptor set to test unary and streaming gRPC methods on a fixture. Disable reflection.
TShark | `5.0.1` | GPL-2.0-or-later | [source](https://www.wireshark.org/download/src/all-versions/wireshark-5.0.1.tar.xz) `5be0b0432a0d9db9a178d71ac3f58b7fc6b53471bfcbdd18be93d4caf79aa251` | Build only the offline TShark reader. Omit dumpcap, capture helpers and the GUI. Suricata handles detection rules.
node-ajv | `8.12.0~ds+~2.1.1-4` | MIT | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/n/node-ajv/node-ajv_8.12.0~ds+~2.1.1-4_all.deb) `08cb4c57671b3df2a223c453f5d2a1a9abe15c95538f947fb1ee6136c878d1dc`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/n/node-ajv/node-ajv_8.12.0~ds+~2.1.1-4_all.deb) `08cb4c57671b3df2a223c453f5d2a1a9abe15c95538f947fb1ee6136c878d1dc` | Validate JSON with a pinned dialect and local schema registry outside the project module graph.
python3-cbor2 | `5.6.2-1build1` | MIT | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/c/cbor2/python3-cbor2_5.6.2-1build1_amd64.deb) `1a645910b77631447df9477e565286a2b72c9b129f8e5bccad00974695b37b56`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/c/cbor2/python3-cbor2_5.6.2-1build1_arm64.deb) `a5be4125fb474101b84857772fc80c2d61514cae012f450430b2e7f5d8bd037f` | Cross-check CBOR values with cbor-x. Retain original bytes for signature validation.
pycose | `1.1.0` | BSD-3-Clause | [wheel](https://files.pythonhosted.org/packages/b3/60/c43d3d844a674cd3fcdfaac829e2c2816a070055ec0792e326f8b9354a06/pycose-1.1.0-py3-none-any.whl) `52b524e9d314d6ec89462a7666afdb398a6e7beeede26104617d8246b8c79692` | Independent COSE fixture decoder. Hold for maintenance review and compare with the project implementation.
python3-asn1crypto | `1.5.1-3` | MIT | [amd64](https://archive.ubuntu.com/ubuntu/pool/universe/a/asn1crypto/python3-asn1crypto_1.5.1-3_all.deb) `92be3d563557d1b84792acd8b815159e0566ba2cad8612b8c83805dce6fb832c`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/universe/a/asn1crypto/python3-asn1crypto_1.5.1-3_all.deb) `92be3d563557d1b84792acd8b815159e0566ba2cad8612b8c83805dce6fb832c` | Read ASN.1 and DER structures independently of OpenSSL trust decisions.
libxml2-utils | `2.9.14+dfsg-1.3ubuntu3.10` | MIT + notices | [amd64](https://archive.ubuntu.com/ubuntu/pool/main/libx/libxml2/libxml2-utils_2.9.14+dfsg-1.3ubuntu3.10_amd64.deb) `1ea59a53932b642e0d6b6dfe0cf97cbae8be4da595d4ed0e7bbfbf3c9dc26be7`<br>[arm64](https://ports.ubuntu.com/ubuntu-ports/pool/main/libx/libxml2/libxml2-utils_2.9.14+dfsg-1.3ubuntu3.10_arm64.deb) `1628f4f3b5c353bf009b35e8a09a2a083a71cfa706bee05a7f8f77eea7fa73ef` | Check XML structure and local schemas with xmllint. Use xmlsec1 separately for signatures.

### Protocol and identity acceptance cases

Run offline decoders on supplied, synthetic captures. Use the integration harness for live exchanges with known fixture endpoints. No live capture, proxying of operator traffic, network discovery or external trust lookups. Keep the original signed bytes in scratch. A successful parse alone cannot establish trust.

Fixture | Tools | Required pass and rejection cases
:---|:---|:---
HTTP/1.1, HTTP/2, WebSocket | curl, Hurl, nghttp, python3-websockets | Check redirect constraints, status, headers, negotiated protocol, stream completion and expected close codes. Reject a response with the wrong schema or transport
TLS, DNS and PKI | OpenSSL, dnslib, asn1crypto | Test a known trust chain, service name, expiry, usage and a local revocation fixture. Include unknown issuer, wrong name, NXDOMAIN and timeout. Assert zero forwarding
gRPC and Protobuf | Buf for schema compatibility and grpcurl for local exchanges | Check a unary result, streaming order, expected error status and rejection of a breaking descriptor change
Structured messages | Ajv, Spectral, xmllint and xmlsec1 | Check a pinned JSON Schema dialect, OpenAPI example, XML schema and signed assertion. Reject a missing required claim, external schema reference or untrusted signer
Recorded exchanges | TShark for protocol fields and Suricata for detection results | Compare known transaction counts and event order with fixture expectations. Flag incomplete captures and encrypted fields as unavailable
Wallet formats | cbor2, cbor-x, pycose, @auth0/mdl, jose and OpenSSL | Cross-check CBOR, COSE and JOSE vectors. Reject changed signed data, untrusted issuer, wrong device key, incorrect transcript or unmatched disclosure. Preserve separate outcomes for decoding, cryptographic verification and application policy

### Application services · `sec-integration`

Tool | Pin | License | Artifact and digest | Use and boundary
:---|:---|:---|:---|:---
WireMock standalone | `3.13.3` | Apache-2.0 | [JAR](https://search.maven.org/remotecontent?filepath=org/wiremock/wiremock-standalone/3.13.3/wiremock-standalone-3.13.3.jar) `baf145ab716e450b541d29e991d15bd9d54a413ef443c526b0db1298cef6b5ac` | Mock server-side HTTP dependencies and deterministic error sequences. MSW remains the browser and unit test adapter.
Valkey | `9.2.2` | BSD-3-Clause AND BSD-2-Clause AND BSL-1.0 AND MIT AND (CC0-1.0 OR BSD-2-Clause) | [source](https://github.com/valkey-io/valkey/archive/refs/tags/9.2.2.tar.gz) `3f9c5968701a17f16497f77396e2d1ea658c65533a455a0584d7d93fb6c072c8` | Exercise cache TTL and invalidation on the Redis-compatible subset a project requires. Disable snapshots and append-only files.
Toxiproxy | `2.13.0` | MIT | [source](https://github.com/Shopify/toxiproxy/archive/refs/tags/v2.13.0.tar.gz) `6fe013a718a2d3595b26cd51536dfe3f32a1e346df7a7692e85c65c2cb1b680a` | Apply bounded transport delay and connection loss between synthetic services. WireMock controls HTTP responses.
OpenTelemetry Collector core | `0.167.0` | Apache-2.0 + notices | [amd64](https://github.com/open-telemetry/opentelemetry-collector-releases/releases/download/v0.167.0/otelcol_0.167.0_linux_amd64.tar.gz) `e8a6ff7207221f7db70772c3eb9fdacee8d90153c8809fb34cfc2bf3037b02b2`<br>[arm64](https://github.com/open-telemetry/opentelemetry-collector-releases/releases/download/v0.167.0/otelcol_0.167.0_linux_arm64.tar.gz) `03c2c318ad6fce769098ad860c860c30a2a8069b9881e158f2c78daaacbdcf89` | Collect local OTLP spans and metrics from instrumented test services. Use an in-memory fixture sink and no external exporters.

### Running application acceptance cases

Use only the services selected by a repository’s approved test plan. Start from a sealed build in `sec-hermetic`. Confirm readiness with a bounded health check, seed synthetic records, run the positive case, run one controlled failure, reset state and repeat. Require the second clean run to match the first. Never use real users, keys, services or wallet accounts.

Job | Components | Acceptance case
:---|:---|:---
Issuer, wallet and verifier | oidc-provider, openid-client, OpenID4VC libraries, jose and the project verifier | Complete a synthetic issuance and presentation. Assert minimum disclosure, holder binding and single-use challenges. Repeat with expired, replayed and wrong-audience fixtures. Use an injected clock and Sinon for JS, never change the host clock
Browser authentication | Playwright, Chromium virtual authenticator, SimpleWebAuthn, axe-core | Register and authenticate a synthetic credential. Check origin, RP ID, cancellation, user verification and keyboard flow. Test supported engines separately and distinguish virtual credentials from hardware tests
Authorization and provisioning | OPA, OpenFGA, SCIMMY and zcap | Record the expected decision before and after group removal, delegated scope reduction and tenant change. Verify stale grants stop working within a declared bound
State and migrations | PostgreSQL 17 and Valkey when declared | Apply locked migrations to a fresh database, verify rollback or restore, invalidate cached permissions and confirm no state survives recreation. OpenCred’s MongoDB suite stays blocked until an operator-approved MongoDB dependency is pinned and available
Service resilience | WireMock and Toxiproxy | Exercise an expected response, bounded delay, timeout and recovery. Assert retry count, deadline and idempotency with no duplicate write. Reject unmatched requests
Observability | OpenTelemetry Collector core, project instrumentation and jq | Correlate a request across two test services. Check parent-child relationships, error outcome, counters and a structured log allowlist. Seed a fake sensitive marker and reject any export that contains it

**First pilot.** Use the OpenCred snapshot for a static report, then a separate approved unit job. Run the Bedrock wallet suite only when its dependencies are available. Compare fixture IDs with the interoperability checklist above. Report missing suites as blocked. Keep native Apple and Google wallet tests in a separate device lab.

## Coverage and exclusions

Language | Lint and policy | Offline audit inputs | Generated test inputs
:---|:---|:---|:---
Rust | Clippy, rustfmt and cargo-deny | OSV-Scanner on Cargo.lock | proptest and opt-in cargo-fuzz on local unit fixtures
Go | go vet | OSV-Scanner on module inventory | Native go test fuzz targets
Python | Ruff | OSV-Scanner on resolved environment SBOM | Hypothesis directly
Node and TypeScript | ESLint, tsc and Stylelint | OSV-Scanner on project lock | fast-check and local DOM fixtures
JVM | javac lint and Checkstyle | OSV-Scanner on resolved Maven SBOM | Hypothesis drives an isolated JVM test process
.NET | Roslyn SDK analyzers | OSV-Scanner on resolved NuGet SBOM | Hypothesis drives a test assembly
C and C++ | clang-tidy | Syft and OSV-Scanner on identified dependencies | Clang libFuzzer with compiler-rt sanitizers on synthetic unit fixtures
Shell | ShellCheck | Trivy on interpreter packages, Semgrep on local policy | Hypothesis generates inert data arguments for fixture scripts
IaC | OpenTofu validate | Trivy configuration rules and OPA policy | Hypothesis generates JSON input for local policy tests

Use one shared generator where the language lacks an included native fuzz engine. Subprocess property tests do not measure coverage. Never interpolate generated strings as shell programs. Report unresolved dependencies, unrecognized C/C++ vendoring and missing ecosystem data as coverage gaps. Source audits belong in the appsec stage. The hermetic build receives no advisory service or network access.

- **Supply chain.** Syft owns the SBOM. OSV-Scanner owns application libraries. Trivy owns OS package findings and configuration checks. Gitleaks owns secret scanning. Disable overlapping passes. OPA handles organization-specific decisions. Freeze dated Trivy and OSV databases, Semgrep rules, Sigma and Suricata rules, YARA-X rules and test corpora as signed data inputs outside the tool layers. Require local-only modes and exercise a known positive and a clean control for each scanner. Fail required checks when data are missing, stale or incompatible. Semgrep runs local, redistribution-approved rules only. No remote rule pulls or project-supplied rules by default.
- **GitHub.** actionlint catches structural issues before execution. act runs trusted non-container steps in an expendable VM using local execution with no socket. Mark unsupported container/service actions explicitly. Validate final workflow parity on a [single-job GitHub runner](https://docs.github.com/en/actions/reference/runners/self-hosted-runners). Pin actions to commit IDs and archive hashes. Register just in time outside the image, restrict egress to the approved CI control plane, isolate untrusted jobs from credentials and destroy the VM after one job. Keep runner state on bounded temporary storage. Refresh the pinned release before GitHub’s update deadline.
- **Runtime, host and network.** Evaluate exported process, configuration and audit snapshots against OPA rules. Use Suricata for recorded traffic, Chainsaw for copied event logs, Sigma CLI for detection review and SQLite for offline timelines. A SIEM receives reviewed event exports separately. No running SIEM, live kernel sensor, network discovery or privileged host scan is part of the agent image. Hurl exercises only expected responses on an isolated fixture. It provides limited dynamic verification.
- **Opt-in exercises.** Map simulated discovery to Suricata event fixtures, web controls to Hurl, directory-service alerts to Chainsaw, cloud policy to OPA, beacon alerts to recorded Suricata events and patch status to OSV-Scanner. Use synthetic evidence with known expected alerts. Offensive reconnaissance, credential attacks, C2 operation and exploitation are excluded.
- **Evidence.** Use Sleuth Kit for read-only disk analysis, ExifTool for metadata and the LLVM release above for static object inspection. Use jq to normalize supplied indicator sets and SQLite to join them to incident timelines. Preserve original evidence hashes. Keep malware and memory work in separate disposable offline VMs without model or provider access. Never run samples. Volatility 3 stays external under its [VSL terms](https://pypi.org/project/volatility3/2.28.2/). Approve symbols per evidence set. No automatic symbol downloads.
- **Licensed integrations.** [GitHub CodeQL terms](https://github.com/github/codeql-cli-binaries/blob/main/LICENSE.md) apply separately. An eligible operator may supply the exact [CLI release](https://github.com/github/codeql-cli-binaries/releases/tag/v2.27.7) and separately authorized frozen query packs in a private job. No CodeQL bytes or query packs in public layers, caches or build contexts.

## Proposed acceptance contract after review

1. **Freeze inputs.** Materialize the full dependency graph including compilers used to bootstrap toolchains, libc, Python wheels, Maven plugins, CI actions, native helpers, runtime libraries and scanner databases. Mirror immutable bytes by hash. Verify Ubuntu's signed index chain or authenticated upstream provenance. For sources lacking publisher signatures require recorded independent review and a trusted internal signature, clearly labeled. If publisher signatures are mandatory, hold those sources until they can meet that rule. Require a signed intake record for each accepted tool and base. Reject stale, revoked, missing or mismatched evidence.
2. **Separate acquisition from execution.** A trusted staging job prewarms only dependencies declared for a particular repository, commit, architecture, ABI and toolchain digest. Never prewarm by running repository scripts on a connected host. Export signed, read-only caches and use per-job scratch for writes. Require Cargo.lock plus vendored crates, pinned Go modules with go.sum and a verified vendor tree, uv.lock or hash-locked wheels, npm lock plus cached tarballs, a complete Maven artifact and plugin hash manifest, NuGet packages.lock.json and local feed, native sysroot and source hashes, and locked OpenTofu providers and module archives. Reject floating refs, unpinned wrappers and implicit SDK downloads. A plain pom.xml or go.sum alone is insufficient.
3. **Prove offline behavior.** Remove network interfaces except private loopback, block external DNS and use offline package-manager modes. Seal the build plane as well as [individual build steps](https://docs.docker.com/reference/dockerfile/#run---network). No remote contexts, socket mounts, SSH agent, build secrets or metadata endpoints. Remove one cached dependency per ecosystem and require a nonzero failure identifying the missing package, version and platform. Record no network retries.
4. **Verify execution.** Build all thirteen profiles natively on both architectures. Run as an unprivileged UID with read-only rootfs, no capabilities, no privilege escalation, resource limits and isolated temporary writes. Check each CLI with its documented version command, including explicit exceptions such as `go version`, `java -version` and `fls -V`. Use header compile/link tests and package version checks for non-CLI components. Require fixture results for every claimed capability, including false positives and expected failures.
5. **Verify outputs.** Normalize timestamps, ownership, ordering, build paths and image configuration. Compare two clean builds per architecture before attaching detached attestations. Record any remaining divergence as a blocker. Produce an SBOM and provenance for each image digest, scan final layers and build inputs with pinned, dated data, and require zero unresolved findings under the approved policy. Missing or stale scan data fails the gate. Never silently discard findings. Sign each child manifest, multi-platform index, SBOM and provenance with a separate release identity. Confirm rejection of a modified layer or signature.
6. **Test Cell integration.** Confirm the worker cannot reach the controller, model relay, host, network or provider key. Test a read-only repository snapshot and encrypted report export, normal and forced-stop cleanup, and concurrent isolation. Do this on both a macOS VZ Cell and a Linux KVM Cell before replacing a reusable base.

## Signed archive references

The following SHA-256 values identify the exact Ubuntu metadata used for this review. The local collector stores raw metadata in an ignored, private directory. A future run may observe newer packages. A changed record requires review before updating a pin.

Architecture and suite | InRelease | main Packages.xz | universe Packages.xz
:---|:---|:---|:---
[amd64/noble](https://archive.ubuntu.com/ubuntu/dists/noble/InRelease) | `cdb2f31d809f589719a53c6ad15f255b27569c4059542ada282aaa21b8e164b0` | `2a6a199e1031a5c279cb346646d594993f35b1c03dd4a82aaa0323980dd92451` | `ba9057fa1b91438cc8a1d26808d00c85389fe101d0c1496254df97236405599a`
[amd64/noble-security](https://archive.ubuntu.com/ubuntu/dists/noble-security/InRelease) | `5bdd6e0042e9cb01b1dc66b0f7cc25eeb3a76d53685412401fbfb4fc855600f7` | `bbf90267c1264ce8aeddfd326852d6e6e7da48f73ee9b8b4cb74844d931aa727` | `d80d18dd19c1b2afca4b1ff72bfcf6926f8dd834e9b9d637fa2ee02876bab688`
[amd64/noble-updates](https://archive.ubuntu.com/ubuntu/dists/noble-updates/InRelease) | `d8bcd037b705688931c1fcfccc38f6e2091e061eefa60b434c78f60fb03a067a` | `ea0b9a7c2e73e14d1cadeb6024a7c103ed1187396a209b717965527c63532801` | `5984d1a3917eeac914b5f8f3bd5b2fd01b7952f04852837790a132e01354159e`
[arm64/noble](https://ports.ubuntu.com/ubuntu-ports/dists/noble/InRelease) | `cdb2f31d809f589719a53c6ad15f255b27569c4059542ada282aaa21b8e164b0` | `4a1901e6124fb0a111f5dffc8f5c14474f449e2ecfa71f2eaf0b29917edb53f9` | `6df230cf5cfebcbd59e4e2713b8eed07dc0aaed66fb471ebf046cb70ccb07275`
[arm64/noble-security](https://ports.ubuntu.com/ubuntu-ports/dists/noble-security/InRelease) | `5bdd6e0042e9cb01b1dc66b0f7cc25eeb3a76d53685412401fbfb4fc855600f7` | `a59b2feb399550e0215a6033528b3d930d139129cb64f9bf3d8a0614017c8300` | `b9f7a7092970df9b2f395a5d3144b038e78266519e00bffe4d783ff6f253682b`
[arm64/noble-updates](https://ports.ubuntu.com/ubuntu-ports/dists/noble-updates/InRelease) | `d8bcd037b705688931c1fcfccc38f6e2091e061eefa60b434c78f60fb03a067a` | `c6f42b570d6ec9d413c5aa18a7e0752ad1563f5f8644d07e87104ee3ac4f235f` | `8add5afa82b5309dfdff6ad580e29114fe75e37d07f573a618b8617bd2aca742`

**Review gate.** Approve or revise the profile boundaries, intake signing rule and tool selections before creating the manifest, images, CI, build commands or release documentation.

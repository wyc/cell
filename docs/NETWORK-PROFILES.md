# Network profiles

A project can run a server, talk to temporary databases, install prepared dependencies and simulate an upstream outage while its worker has only private loopback. A separate host command prepares approved inputs. A browser preview is opt-in for one saved run.

```text
Operator on host                         Disposable VM
  prepare
    |  HTTPS to pinned artifact sources
    v
  encrypted workspace  ------>  read-only /replay --> worker cache in RAM
                                                      |
  browser on 127.0.0.1                                | private loopback
    |  private session URL                            |
  text preview  ------------->  one GET / --------> application
                                                      |
                                            fixtures and OCI services

  model gateway  <----------->  relay <-----------> OpenCode controller
                                                      |
                                                tool calls to worker
```

The host decides which profile, images and port to use. Run options apply once. A project file cannot request a profile, change the destinations, supply authorization headers or grant a listening port. The inference gateway keeps its own credentials and policy. Tool output, including any private data a worker reads, can still reach the model. Use a shell or a single command for work that must stay local.

## Try it

Install this checkout on a development host with a working Cell base. No provider key or Docker engine is needed for this check.

```sh
sudo ./setup-host.sh
./scripts/check-development --network --report "network-$(date +%Y%m%d-%H%M%S).json"
```

This creates a temporary pilot, stages a dependency-free lockfile, tests a simulated outage and a local preview, verifies editable workspace continuity and removes the pilot. The report omits the private URL. The separate offline unit tests use synthetic packages with real Cargo and npm when available. Release qualification requires Cargo and npm on the test host to exercise both package managers.

To exercise real public registry packages, choose a package check. Use `--packages both` to run both on a Mac with Purple installed.

```sh
./scripts/check-development --packages npm
./scripts/check-development --packages cargo
```

The operator downloads one pinned archive per package. Each check launches two fresh incognito workers from the same prepared selection. The base worker installs and calls `is-number@7.0.0`. Purple builds a native Rust library that uses `itoa 1.0.15` and checks the resulting `.rlib`. The current Purple image lacks the default C linker driver and startup files for native executables. Projects with build scripts, procedural macros or native dependencies may need a different toolchain.

On Apple Silicon, `./scripts/test-linux-vm --network` runs the network pilot and npm check in a [temporary Ubuntu lab](LOCAL.md). The separate authenticated download test uses an ephemeral TLS server and synthetic bearer token. It exercises the operator and service, redirect and authentication errors, token reflection, cache reuse and the bytes staged for the guest. It does not contact a private account.

**Live results, 2026-12-26.** The macOS network pilot passed in 45.3 seconds. It checked read-only staging and the offline npm setting in incognito, two simulated 503 responses, two text previews with cookie filtering in both directions, workspace resume, patch export, shutdown and deletion. The Mac and nested Ubuntu arm64 pilots each installed and used the pinned npm package in two fresh offline workers. The synthetic HTTPS test passed on both platforms. The nested Ubuntu lab also passed the outage, preview, encrypted resume, patch export, relay isolation, normal exit, forced interruption and teardown checks. On macOS, two fresh Purple VMs each compiled `itoa 1.0.15` and its consumer library offline from one prepared archive. The original executable test exited with Cargo status 101. Native executable linking remains unverified.

For the full development pilot, run `./scripts/check-development --network --packages both --services` on a Mac with both workers, ORAS and the optional service base. The pilot checks preview rejection and shutdown, verifies the live service selection, force-stops its own temporary service session and checks both ports are closed in the next worker. Append `--report PATH` to keep a status-only result. The [release gate](RELEASE.md) also verifies the check sequence and pilot deletion.

## Choose a profile

```sh
cell security network app
cell run app --network outage --shell
```

The report lists installed profiles, separate from the current Lima settings. With the shipped outage profile, the shell receives `ORDERS_URL=http://127.0.0.1:18081`. GET requests receive a synthetic 503 after a 250 ms delay. No DNS lookup or upstream request occurs. The default profile is isolated. Explicit service selections still work with it.

## Prepare packages once

Run these commands on the host for an existing cell named `app` with the required tools in its worker image.

```sh
cell workspace prepare app ./repo
cell run app --network replay -m ./repo:cow --shell
```

For Rust, use `cargo check --frozen` inside the worker. For npm, copy the project to disposable storage first so generated links and dependencies stay out of the saved tree.

```sh
cp -R /project /scratch/build
cd /scratch/build
npm ci --offline --ignore-scripts --no-audit
```

Use a worker image with the corresponding package manager. Preparation supplies archives only. The current Purple image includes Cargo. Check `command -v npm` before using the npm example.

* Review the lockfiles first. Their package names and versions are visible to registries at preparation time. An untrusted repository can choose those names. The operator computes the allowed requests locally and never executes a package manager or project script during preparation.
* Supported inputs are root Cargo.lock v3/v4 with crates.io SHA256 checksums and package-lock.json v2/v3 with canonical public npm tarball URLs and SHA512 integrity. Local Rust packages travel with the project. Git dependencies, npm workspace links, private registries, nested lockfiles and arbitrary URLs are outside this version.
* Both sides of the operator handoff verify the pins. Publication replaces one encrypted selection per workspace after every artifact passes. An interrupted update leaves the last selection in place. Preparing the same selection reuses valid blobs. Reprepare after restoring a portable backup. Older workspace snapshots can retain earlier selections.
* At startup the guest verifies the staged lockfile bytes, including restored project edits, and checks every blob before the worker starts. A missing snapshot or changed lock fails without a download. Ordinary dependency resolution errors still come from Cargo or npm. A changed editable source tree may require a new cell under the existing checkpoint rules.
* The worker gets a read-only staging directory. The worker UID constructs a vendored Cargo source and npm content cache in session RAM. Treat packages as untrusted. Running a build can execute package code. Incognito can explicitly read a prepared public dependency selection without updating it.
* Limits per selection are 4 MiB per lockfile, 2,000 unique artifacts, 16 MiB each, 128 MiB combined. Crate tar streams have a 64 MiB per-crate limit, 256 MiB combined and 60,000 entries. Extraction rejects links and special files. VM scratch limits also apply.

## Preview one local response

```sh
cell run app --preview 3000 --shell
```

Start the application on worker loopback port 3000. Paste the printed URL into a browser **on the same host**. Each successful request asks the worker for a new GET of the root path. The port is in the range 1024 to 65535, excluding 8080 and selected service or fixture ports. An SSH session on a remote host does not put a listener on your laptop.

Only a saved session with terminal stderr can open a preview. The host binds a random IPv4 loopback port, checks the Host header and a random session path, and accepts at most one upstream request per second. The worker receives no browser path, headers, credentials or body. A guest-owned Unix socket carries a bounded reply. The host presents up to 256 KiB of UTF-8 text from a direct HTTP 200 response, dropping upstream headers and disabling active content. HTML appears as source. Redirects, interactive pages and arbitrary TCP forwarding are unsupported.

Treat that URL as a temporary secret. Local processes with the URL can read the response. Browser history and terminal recording may retain it. A GET can have application side effects. Never preview content you are unwilling to release to the host. The listener closes on session exit. A 503 can mean the server is still starting, another request arrived too soon or the response was unsuitable.

## Administrator policy

Review [networks.json](../templates/networks.json) in a trusted checkout and reinstall between sessions. Profiles can combine `dependencies`, `services` (installed service names), `fixtures` and one `resource`. Prepare each OCI image using [image pull](DEPENDENCY-REPLAY.md). An explicit service flag may add non-conflicting services. The combined limit is four real services and four fixtures. Each fixture name produces an uppercase variable ending in `_URL`. Service data and fixtures are session-local.

For a credentialed integration, a profile can declare a single resource. Replace the example endpoint and placeholder digest with an independently approved URL and the exact expected body hash before installation.

```json
{
  "resource": {
    "url": "https://artifacts.example.org/reference.json",
    "sha256": "REPLACE_WITH_64_LOWERCASE_HEX_DIGITS"
  }
}
```

Add that object as a named profile such as `reference`. Run `cell workspace prepare app . --network reference` and then `cell run app --network reference --shell`. Without the dependencies option the directory is unused. The operator prompts on a cache miss for a scoped read token in a terminal. Obtain a short-lived token from the issuer. Cell cannot enforce its expiration. It sends the token only to the configured public HTTPS destination on port 443. The fetch uses a checked IPv4 address, normal certificate verification and no redirects, query parameters or proxy. The token is never placed in worker configuration or the cache. An exact token reflection is rejected. The response itself must be safe to retain and expose.

Only the pinned response is replayed, at `$REPLAY_RESOURCE`. Removing upstream access does not revoke an already cached copy. Remove the profile to block future selection, handle existing workspaces and backups separately, and assume already released bytes may persist. Private resources and previews are unavailable in incognito. Dedicated installations disable these extensions. There is no live API proxy, TLS interception, guest certificate authority or automatic fallback to online access.

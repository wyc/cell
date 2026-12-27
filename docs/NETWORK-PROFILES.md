# Network profiles

A project can run jobs, talk to private databases, install prepared dependencies and simulate an upstream outage while its worker has only private loopback. A separate host command prepares approved inputs. For one saved run, `--preview` can show the text returned by `GET /` on a selected worker port.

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

The host decides which profile, images and port to use. Run options apply once. A project file cannot request a profile, change the destinations, supply authorization headers or grant a listening port. The inference gateway keeps its own credentials and policy. A saved session can separately use [named HTTPS reads](#live-https-reads) if the operator selects a profile that enables them. Tool output, including any private data a worker reads, can still reach the model. For local-only work, use a shell or single command without live reads, public fetches or previews.

## Try it

Install this checkout on a development host with a working Cell base. No provider key or Docker engine is needed for this check.

```sh
sudo ./setup-host.sh
./scripts/check-development --network --report "network-$(date +%Y%m%d-%H%M%S).json"
```

This creates a temporary pilot, stages a dependency-free lockfile, checks the offline HTTPS site, tests a simulated outage and a local preview, verifies editable workspace continuity and removes the pilot. The report omits the private URL. The separate offline unit tests use synthetic packages with real Cargo and npm when available. Release qualification requires Cargo and npm on the test host to exercise both package managers.

For a public HTTPS check without changing installed policy, run `/opt/cell/venv/bin/python -IB scripts/check-live-read`. This runs the guest bridge and broker as local processes with a temporary policy. It makes one credential-free GET for the pinned `is-number@7.0.0` archive from registry.npmjs.org, verifies SHA-512 in memory, checks budget and unknown-operation denials, reads the live counters and checks teardown. It never executes the package. This check does not exercise the Lima transport.

To exercise real public registry packages, choose a package check. Use `--packages both` to run both on a Mac with Purple installed.

```sh
./scripts/check-development --packages npm
./scripts/check-development --packages cargo
```

The operator downloads one pinned archive per package. Each check launches two fresh incognito workers from the same prepared selection. The base worker installs and calls `is-number@7.0.0`. Purple builds a native Rust library that uses `itoa 1.0.15` and checks the resulting `.rlib`. With `cc` installed, the pilot also runs a linked executable that checks the library result. Purple 0.1.0 supports the library check only. The [new Purple build](../images/purple/BUILD.md#build-from-scratch) requires native linking during its VM smoke test.

On Apple Silicon, `./scripts/test-linux-vm --network` runs the network pilot and npm check in a [temporary Ubuntu lab](LOCAL.md). The separate authenticated download test uses an ephemeral TLS server and synthetic bearer token. It exercises the operator and service, redirect and authentication errors, token reflection, cache reuse and the bytes staged for the guest. It does not contact a private account.

**Live results, 2026-12-26.** The macOS network pilot passed in 45.3 seconds. It checked read-only staging and the offline npm setting in incognito, two simulated 503 responses, two text previews with cookie filtering in both directions, workspace resume, patch export, shutdown and deletion. The Mac and nested Ubuntu arm64 pilots each installed and used the pinned npm package in two fresh offline workers. The synthetic HTTPS test passed on both platforms. The nested Ubuntu lab also passed the outage, preview, encrypted resume, patch export, relay isolation, normal exit, forced interruption and teardown checks. On macOS, two fresh Purple VMs each compiled `itoa 1.0.15` and its consumer library offline from one prepared archive. The original executable test exited with Cargo status 101. The Purple 0.2.0 arm64 image later passed a standalone offline Cargo build and executable test. The linked replay pilot is still pending.

For the full development pilot, run `./scripts/check-development --network --packages both --services` on a Mac with both workers, ORAS and the optional service base. The pilot checks preview rejection and shutdown, verifies the live service selection, force-stops its own temporary service session and checks both ports are closed in the next worker. A separate forced stop checks that acknowledged writes on the encrypted disk survive replacement. Append `--report PATH` to keep a status-only result. The [release gate](RELEASE.md) also verifies the check sequence and pilot deletion.

## Choose a profile

```sh
cell security network app
cell run app --network outage --shell
```

The report lists installed profiles, separate from the current Lima settings. With the shipped outage profile, the shell receives `ORDERS_URL=http://127.0.0.1:18081`. GET requests receive a synthetic 503 after a 250 ms delay. No DNS lookup or upstream request occurs. The default profile is isolated. Explicit service selections still work with it.

## Emulate a website over HTTPS

Use `staging` to run an offline test site inside a worker. Choose an existing cell from `cell ls`. The example assumes `acme` exists. If the list is empty, create it with `cell new acme` first. Incognito never creates a cell. The plan describes network policy without checking whether the cell exists. The shell needs no model or API key.

```sh
cell ls
cell run acme --network staging --plan
cell run acme --network staging --incognito --shell
```

In that shell, try these requests. Normal certificate and hostname verification stays on.

```sh
curl -sS "$ORDERS_URL/"
curl -sS "$ORDERS_URL/v1/orders"
curl -i -d '{}' "$ORDERS_URL/v1/orders"
curl -i "$ORDERS_URL/v1/outage"
curl -sS "$ORDERS_URL/_cell/stats"
```

`ORDERS_URL` is `https://orders.test:8443`. The first two requests return HTML and a JSON order. The POST returns a fixed 201 response and discards the body. It never changes the order list. The last business route waits 250 ms and returns 503. An unmatched method or path, including an unexpected query string, gets a local 404. There is no upstream fallback.

Each HTTP and HTTPS fixture serves `GET /_cell/stats` on its own port. It reports valid request counts, matches, misses, rejected exchanges and the last request's handling time in milliseconds, including configured delay. Reading the counters does not increment them. They live in the worker helper until it exits. Cell stores no request log. These are local debugging counters, separate from the host's broker counters in `cell inspect`.

### Trace a network profile

```sh
cell run acme --network staging --trace --incognito --shell
```

In the worker shell, exercise the site and read the results.

```sh
curl -sS "$ORDERS_URL/v1/orders"
curl -sS "$ORDERS_URL/v1/outage"
curl -sS "$ORDERS_URL/_cell/trace" | python3 -m json.tool
```

The trace holds the last 64 decisions per fixture in worker memory. Each entry gives the elapsed time since the listener started, handling time in milliseconds, outcome, HTTP status (zero for a rejected connection without a response), and a one-based route number. Use the route order in `cell run acme --network staging --plan`. A plain HTTP fixture has one response. Misses and rejections have no route number. The counters measure decisions even if the client disconnects before receiving a response.

For a saved run using an administrator-configured read profile, `cell inspect NAME` on the host shows the last 16 broker decisions with `--trace` enabled on the run. JSON puts them under `network.reads.trace`. Only configured operation names are shown. Unknown requests are grouped together. Each recorder counts overwritten entries. The host and worker clocks are relative to their own start times.

The trace is optional and ends with the listener or broker, including in saved sessions. No trace file is created. Without `--trace`, only counters are maintained and the fixture trace endpoint returns 404. Neither recorder stores raw URLs, headers, bodies, or credentials. Displayed results can still enter terminal scrollback, chat or model history. Fixture results are worker-local diagnostics and can be influenced by code in the worker.

Only installed fixture and named read profiles support this option. Service traffic, model requests, DNS, arbitrary connection attempts and filesystem operations are outside its scope. Selecting a profile never redirects arbitrary third-party sites or expands the broker's approved operations.

### Test a client offline

Use a disposable test cell and synthetic inputs. In the incognito staging shell, point the client at `$ORDERS_URL`. Compare `curl -sS "$ORDERS_URL/_cell/stats"` before and after each test. Try a client that handles a successful order and one that handles the delayed 503 response. Check the client's output and scratch files before exiting.

Keep host mounts, real credentials and live reads out of this test. A program can ignore the configured endpoint or change its behavior in isolation. The counters describe traffic that reached this fixture. They cannot establish that the program made no other connection attempts or that it is safe to run elsewhere.

### Define another site

Add a profile to the trusted [network catalog](../templates/networks.json) and reinstall between sessions. This example exposes `LIBRARY_URL` in the worker.

```json
{
  "library": {
    "fixtures": {
      "library": {
        "host": "library.test",
        "port": 9443,
        "routes": [
          {"method": "GET", "path": "/books", "status": 200, "body": "{\"books\":[]}"},
          {"method": "GET", "path": "/slow", "status": 503, "delay_ms": 500, "type": "text/plain", "body": "Try later"}
        ]
      }
    }
  }
}
```

- Choose a unique, single lowercase label under `.test` and an unused port from 1024 to 65535 except 8080. No wildcard names, public domains, arbitrary redirects or proxy destinations are supported.
- Each of up to four fixtures can define 1 to 16 exact method and path pairs. Methods are GET, POST, PUT, PATCH and DELETE. The response type defaults to `application/json`. Other options are `text/plain` and `text/html`. Combined response bodies are limited to 32 KiB per site. Delays range from 0 to 5000 ms.
- This is a small HTTP/1.x simulator. Clients must send the expected TLS name and Host with port. Request headers are limited to 8 KiB and fixed-length bodies to 64 KiB. Use synthetic data only. Chunked uploads, connection upgrades and interactive browser previews are unsupported.

The guest creates a fresh test CA and server certificate in memory-backed storage for each worker launch. Only the command worker receives the extra hosts entries and trust material. The guest removes the signing key before starting the worker and the worker unlinks the server key file before starting user commands. The certificates expire after seven days. Relaunch a long-running worker to renew them. Clients using their own trust store may need the public certificate at `/run/fixture-ca.crt`. Keep verification enabled. No changes are made to host DNS, host trust or OpenCode's controller.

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
* Both sides of the operator handoff verify the pins. Publication replaces one encrypted selection per workspace after every artifact passes. An interrupted update leaves the last selection in place. Repeat `cell workspace prepare app ./repo` to replace missing or damaged artifacts and reuse verified ones. Only explicit preparation downloads packages. Reprepare after restoring a portable backup. Older workspace snapshots can retain earlier selections.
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

Review [networks.json](../templates/networks.json) in a trusted checkout and reinstall between sessions. Profiles can combine `dependencies`, `services` (installed service names), `fixtures`, named `reads` and one prepared `resource`. Prepare each OCI image using [image pull](DEPENDENCY-REPLAY.md). An explicit service flag may add non-conflicting services. The combined limit is four real services and four fixtures. Each fixture name produces an uppercase variable ending in `_URL`. Fixtures and service processes end with the session. In normal runs, [declared service volumes](DEVELOPMENT.md#encrypted-workspace-disk) persist in the encrypted workspace. Incognito starts with empty temporary storage.

### Group services

The shipped `data` profile gives a batch job and an interactive shell the same services. To define another group, add an entry under `profiles` in the trusted policy and reinstall between sessions. The [service catalog](../templates/services.json) supplies the approved images, ports, readiness checks and volume definitions.

```json
{
  "data": {"services": ["postgres", "redis"]}
}
```

With a service-enabled base and both [images prepared](DEVELOPMENT.md#optional-oci-services) for `app`, choose the profile for each run.

```sh
cell security network app
cell run app --network data --plan
cell run app --network data --shell
cell run app --network data --exec python3 -c 'import os; assert os.environ["DATABASE_URL"] and os.environ["REDIS_URL"]'
```

The services share private loopback with the worker. Selecting this profile grants no Internet access.

### Select services from Compose

The operator can explicitly select a [Compose file](https://docs.docker.com/reference/compose-file/services/) instead of repeating service flags. Save this example as `compose.yaml`.

```yaml
services:
  cache:
    image: redis:7.4
    depends_on: [database]
  database:
    image: postgres:16-bookworm
    expose: ["5432/tcp"]
```

```sh
cell run app --compose ./compose.yaml --plan
cell run app --compose ./compose.yaml --shell
```

`--plan` prints JSON from installed policy before any VM, key lookup or download. It shows the approved image pins, start order, internal ports, storage lifetime, network profile and read budgets. It does not check the workspace cache. Confirm prepared images separately with `cell image ls --for app`. Compose selection requires the prepared digest to match the current catalog pin. Cell rereads the file on each explicit invocation. Review any changes before running.

The subset accepts a single regular UTF-8 file up to 64 KiB, optional top-level `name`, and one to four `services`. Each entry selects an approved tagged image, optionally with its digest. Short `depends_on` lists order startup. Optional `expose` entries must match catalog TCP ports. The catalog controls readiness, storage, resource limits, environment and loopback connections. Compose names only order dependencies. There is no service DNS or separate project namespace. The same workspace and catalog service use the same data regardless of the Compose name.

The operator parses YAML as data without running Docker Compose. Unknown fields, published ports, build steps, mounts, environment overrides, interpolation, tags, anchors, duplicate keys and cycles fail before launch. No automatic file discovery. The operator passes the resolved catalog selections, pins and startup groups to the service account. Independent readiness checks can overlap when Compose is the only service selector. Compose cannot grant outbound access.

### Live HTTPS reads

No shipped profile enables live reads. To approve an integration, add an entry under `profiles` in the trusted `templates/networks.json`, replace the example URL with a reviewed public endpoint and reinstall between sessions.

```json
{
  "reference": {
    "reads": {
      "calendar": {
        "url": "https://api.example.org/calendar.json",
        "requests": 3,
        "max_bytes": 65536,
        "timeout": 10
      }
    }
  }
}
```

Review with `cell run app --network reference --plan`, then use `cell run app --network reference --shell`. In the worker, run `/replay/cell-read calendar > /scratch/calendar.json`. Only successful response bytes go to stdout. A denial or failed read exits nonzero. Any code running in the worker can use the selected reads. The upstream can observe timing and which operation was chosen. Treat response content as untrusted and potentially visible to the model or saved by the workspace.

Each operation is a fixed HTTPS GET. The guest sends one operation number through a dedicated session channel. Only the host knows the URL and credentials. The host uses public IPv4, certificate verification, a fixed port of 443, no redirects, no query parameters and no user-supplied headers or body. Only a nonempty, uncompressed HTTP 200 response is accepted. Each profile supports up to four operations, each with 1 to 100 attempts per run, 1 to 1,048,576 response bytes per attempt and a 1 to 30 second deadline. Failures consume attempts. There is no automatic retry. Changing or removing a rule blocks subsequent calls from the old session. After 64 denials the channel closes. Incognito and dedicated installations cannot use live reads.

For an authenticated operation add `"bearer": true`. Provision a short-lived, read-only token separately in `/opt/cell/read-keys/PROFILE/HOST/OPERATION`, using the lowercase hostname. Each directory below `/opt/cell` in that path must belong to the Cell service account with mode 0700. Use a regular, single-link file owned by that account with mode 0600 and only the token on one line. This is host-local plaintext. The broker rereads it for each request. Remove the file to stop new authenticated calls. Never put credentials in Compose or a URL. Use only endpoints trusted to receive the credential and return safe data. Exact token reflection is rejected, but the upstream could still encode or transform a secret.

From another terminal, `cell inspect app --json` reports live counters under `network.reads.operations`, with unknown operation denials under `network.reads.unknown_denials`. Counts cover attempts, failed reads, policy denials, successful response bytes and the last completed attempt in milliseconds. They exclude protocol overhead. Counters live only for the run. An absent field means no observation. Host preparation reports downloads and reuse separately. Cell does not count traffic between private processes or capture packets.

### Prepare one authenticated resource

For a credentialed integration, a profile can declare a single resource. Replace the example endpoint and placeholder digest with an independently approved URL and the exact expected body hash before installation.

```json
{
  "resource": {
    "url": "https://artifacts.example.org/reference.json",
    "sha256": "REPLACE_WITH_64_LOWERCASE_HEX_DIGITS"
  }
}
```

Add that object as a separate named profile such as `snapshot`. Run `cell workspace prepare app . --network snapshot` and then `cell run app --network snapshot --shell`. Without the dependencies option the directory is unused. The operator prompts on a cache miss for a scoped read token in a terminal. Obtain a short-lived token from the issuer. Cell cannot enforce its expiration. It sends the token only to the configured public HTTPS destination on port 443. The fetch uses a checked IPv4 address, normal certificate verification and no redirects, query parameters or proxy. The token is never placed in worker configuration or the cache. An exact token reflection is rejected. The response itself must be safe to retain and expose.

Only the pinned response is replayed, at `$REPLAY_RESOURCE`. Removing upstream access does not revoke an already cached copy. Remove the profile to block future selection, handle existing workspaces and backups separately, and assume already released bytes may persist. Private resources and previews are unavailable in incognito. Dedicated installations disable these extensions. There is no live API proxy, TLS interception, guest certificate authority or automatic fallback to online access.

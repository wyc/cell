# Cell

Run a coding agent, a shell or a single command in a disposable Linux VM. Give each project a name. Cell restores its encrypted working files and last saved chat in a fresh VM the next time you run it.

[Quick start](#first-cell-on-macos) · [Linux setup](docs/LOCAL.md#test-on-a-linux-host) · [CLI reference](docs/CLI.md) · [Development](docs/DEVELOPMENT.md) · [Isolation](docs/NETWORK.md) · [Release checks](docs/RELEASE.md)

**The worker has no direct internet access.** Run tools offline, replay pinned dependencies or start private services alongside your code. In an AI session, OpenCode runs in a separate sandbox inside the VM. It can send prompts, previous turns and file contents returned by tools to your chosen model. The host and its administrators remain trusted.

## First cell on macOS

Use a trusted checkout on an Apple silicon Mac with Lima, Python 3.12+ with SQLite serialization and Node.js 24.22.1 or newer. On Ubuntu 24.04 with KVM, use the [experimental Linux installer](docs/LOCAL.md#test-on-a-linux-host).

From the repository root, install Cell and choose an unused project name. Setup creates a service account, a sudo rule, `/opt/cell` and the `cell` command. The first build needs internet access and takes several minutes. Subsequent projects clone the verified base.

```sh
sudo ./setup-host.sh
cell --version
cell new demo
cell test egress demo
```

The test uses synthetic data. Look for `PASS workspace unmounted`.

### Write a file without an API key

```sh
cell run demo --exec sh -c 'echo "hello from Cell" > /home/agent/out/hello.txt'
cell export demo --list
cell export demo hello.txt "$HOME/cell-hello.txt"
```

Choose a destination that doesn't exist. Type `export` when prompted. The file on your Mac should contain `hello from Cell`. The VM that produced it has already shut down.

## Work by project name

| Task | Command |
| --- | --- |
| Open an interactive shell without a model | `cell run demo --shell` |
| Open OpenCode or resume the last saved chat | `cell run demo` |
| Ask once and exit | `cell run demo "Summarize the files in ~/work"` |
| Start a new chat with the same files | `cell run demo --fresh` |
| Start empty and discard session work | `cell run demo --incognito` |
| Check progress from another terminal | `cell inspect demo` |

The default agent uses hosted NEAR inference. First use may ask you to review a deployment and configure a [credential](docs/GUIDE.md#shared-near-credentials). Hosted calls can incur charges. You can also configure [other providers](docs/PROVIDERS.md) or [local Qwen](docs/LOCAL.md). Shell and command runs leave chat history unchanged.

Use separate cells for unrelated projects. Changing inputs preserves prior chat context. **Incognito skips saved files, chat and the workspace disk.** An agent can still send data to its model. Terminal history, redirected output and provider records can persist. Read the [privacy limits](docs/INCOGNITO-PRIVACY.md) before using sensitive material.

## Bring in a repository

Choose how the worker sees your files. Start with a small repository and check for secrets. Snapshots include hidden, ignored and untracked regular files.

| Access | Example | Worker path |
| --- | --- | --- |
| Read a snapshot | `cell run demo --input ./repo --shell` | `/input` |
| Edit a private copy | `cell run demo -m ./repo:cow --shell` | `/project` |
| Read a live directory on macOS | `cell run demo -m books="$HOME/Books" --shell` | `/mnt/books` |

Try an edit without changing the host checkout. Resume with the same unchanged source tree. Review the diff before exporting a plaintext patch to a new path.

```sh
cell run demo -m ./repo:cow --exec sh -c 'echo "Hello" > cell-example.txt'
cell diff demo
cell export demo --patch ./demo.patch
```

See [editable snapshot limits](docs/DEVELOPMENT.md#edit-a-project) and [live mount permissions](docs/NETWORK.md#read-only-mounts).

## Choose tools and services

The base includes OpenCode and a command worker. Build and load [Purple](images/purple/BUILD.md) for development and code analysis or [Folio](images/folio/README.md) for books, OCR, charts and typesetting. Choose the template once for a new project, then resume by name.

```sh
cell run reading -t folio
cell run reading
```

To test a client against a local HTTPS fixture, inspect the plan and then query the simulated site. This works without a model or live upstream.

```sh
cell run demo --network staging --plan
cell run demo --network staging --incognito --exec curl -fsS https://orders.test:8443/v1/orders
```

- [Network profiles](docs/NETWORK-PROFILES.md) support offline npm and Cargo replay, test sites and bounded tracing. Live HTTPS reads require administrator policy and are disabled in the shipped profiles.
- [OCI services](docs/DEVELOPMENT.md#optional-oci-services) use an optional Docker Engine inside the guest. Select approved images by name or with a [restricted Compose file](docs/NETWORK-PROFILES.md#select-services-from-compose). The worker gets private loopback access. No host Docker socket is mounted.
- [Prepared images and standby](docs/DEVELOPMENT.md#prepare-a-set-of-service-images-on-macos) reduce startup time on macOS. Prepare public images only. The shared template stores unpacked layers outside workspace encryption.

## What survives a run

| Location | Normal session |
| --- | --- |
| `~/work` | Encrypted working files restored on the next run |
| `~/out` | Encrypted deliverables available through `cell export`. Each run starts with an empty outbox. |
| `/data` and declared service volumes | Separate encrypted disk enabled by `--volume` or a normal service run |
| `/scratch` and `/tmp` | Discarded with the VM |

**Portable workspace backups exclude the [encrypted disk](docs/DEVELOPMENT.md#encrypted-workspace-disk).** Back up databases separately. Exporting an outbox with `cell export demo ./results` writes plaintext, including hidden files. Review untrusted output before opening it in tools that load configuration or execute hooks.

Keep the launcher running during long jobs. Supervised runs can continue past 24 hours. A disconnected terminal can interrupt work. See [session recovery](docs/GUIDE.md#session-recovery) and [workspace keys](docs/WORKSPACE-KEYS.md).

## Project status

[4.32.0-rc.2](CHANGELOG.md) passed all 63 macOS arm64 qualification checks on December 27, 2026, including 924 unit tests and two verified NEAR turns. The separate Linux x86_64 KVM development gate passed all 21 steps. Linux remains experimental. See [tested configurations and limits](docs/RELEASE.md#rc2-results) and run the [pilot checks](docs/GUIDE.md#offline-pilot-checks) on your own host.

[Operator guide](docs/GUIDE.md) · [Architecture and research](docs/research/README.md) · [Image maintenance](images/UPDATES.md) · [Operations](docs/OPERATIONS.md) · [Roadmap](ROADMAP.md)

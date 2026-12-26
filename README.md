# Cell

Run OpenCode, a shell, or a single command in a disposable Linux VM. Give each project a name. Cell restores its working files and last chat on the next run, even though the VM is gone.

[Quick start](#first-cell-on-macos) · [Linux setup](docs/LOCAL.md#test-on-a-linux-host) · [CLI](docs/CLI.md) · [Operator guide](docs/GUIDE.md) · [Release checks](docs/RELEASE.md)

[Development pilot](docs/DEVELOPMENT.md) covers editable snapshots, patch export, long builds, public file imports, [offline OCI services](docs/DEPENDENCY-REPLAY.md), [network profiles and local previews](docs/NETWORK-PROFILES.md) and custom worker layers. These checkout features still need live VM qualification.

## First cell on macOS

Use a trusted checkout on an Apple silicon Mac with Lima, Python 3.12+ with SQLite serialization, and Node.js 24.22.1 or newer. You need administrator access to install and internet access for the first build. On Ubuntu 24.04 with KVM, follow the [experimental Linux instructions](docs/LOCAL.md#test-on-a-linux-host).

From the repository root, install Cell and create a project with an unused name. The installer sets up a service account, a sudo rule, `/opt/cell` and the `cell` command.

```sh
sudo ./setup-host.sh
cell --version
cell new demo
cell test egress demo
```

The first build can take several minutes. Cell prepares Ubuntu and OpenCode once, then clones the verified base for later projects. The egress test uses synthetic data and should finish with `PASS workspace unmounted`.

### Write a file without an API key

```sh
cell run demo --exec bash -c 'echo "hello from Cell" > /home/agent/out/hello.txt'
cell export demo --list
cell export demo hello.txt "$HOME/cell-hello.txt"
```

Choose a destination that doesn't exist. Type `export` when prompted. You should now have a file on your Mac containing `hello from Cell`. Use `cell run demo --shell` for an interactive Bash session.

## Work with an agent

```sh
cell run demo
```

This opens OpenCode. The default model runs on NEAR. First use may ask you to review a deployment and configure a [provider credential](docs/GUIDE.md#shared-near-credentials). Hosted inference can incur charges. See [other providers](docs/PROVIDERS.md) and [local Qwen](docs/LOCAL.md).

**OpenCode and the command worker run in [two separate Bubblewrap sandboxes](docs/NETWORK.md#where-opencode-runs) inside one VM.** The worker has no internet route. OpenCode can send prompts, previous turns and file contents returned by tools to the selected model, even in incognito. Start with synthetic files.

| Task | Command |
| --- | --- |
| Resume the project and last saved chat | `cell run demo` |
| Ask once and exit | `cell run demo "Summarize the files in ~/work"` |
| Start a new chat with the same files | `cell run demo --fresh` |
| Skip saved state and discard session work | `cell run demo --incognito` |
| Check progress from another terminal | `cell inspect demo` |

**Long jobs** can run past 24 hours in RC2 while the host watchdog keeps renewing the guest lease. Keep the launcher running. A disconnected terminal can still interrupt the job. See [session recovery](docs/GUIDE.md#session-recovery).

## Bring files in and take results out

- **Snapshot** a directory with `cell run demo --input ./papers`. The worker reads it at `/input`. Hidden, ignored and untracked regular files are included. Check for secrets first.
- **Mount** a live directory on macOS with `cell run demo -m books="$HOME/Books"`. Changes on the host are visible under `/mnt/books`, read-only.
- **Save** working files in `/home/agent/work` and deliverables in `/home/agent/out`. Cell encrypts normal checkpoints on the host. Each run starts with an empty outbox.
- **Export** the completed outbox with `cell export demo ./results`. This writes plaintext, including hidden files. Inspect the contents before opening a project in tools that may execute hooks or load configuration.

Use separate cells for different projects. Changing inputs does not clear prior chat context. The operator and host service account remain trusted. Review [network boundaries](docs/NETWORK.md), [workspace keys](docs/WORKSPACE-KEYS.md) and [incognito limits](docs/INCOGNITO-PRIVACY.md).

## Choose tools for a project

The base works out of the box. Build and load [Folio](images/folio/README.md) for books, OCR, charts and typesetting, or [Purple](images/purple/BUILD.md) for development and code analysis. After loading Folio, choose the template once and resume by name.

```sh
cell run reading -t folio
cell run reading
```

## Project status

[4.32.0-rc.2](CHANGELOG.md) is under test. RC1 passed [qualification on one Apple silicon Mac](ROADMAP.md). Linux remains experimental. Run the [pilot checks](docs/GUIDE.md#offline-pilot-checks) on your host before using sensitive material.

[Architecture and research](docs/research/README.md) · [Image maintenance](images/UPDATES.md) · [Operations](docs/OPERATIONS.md) · [Roadmap](ROADMAP.md)

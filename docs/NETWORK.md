# Cell network isolation

Open the [interactive Linux isolation diagram](isolation.html) locally in a browser to compare hosted AI, local Qwen and direct shell sessions. Switch retention modes to see what persists.

## Where OpenCode runs

In an AI session, **OpenCode and the command worker run inside the same disposable VM, in separate Bubblewrap sandboxes**. Each sandbox has its own network namespace. A Unix socket carries tool calls and results between them without joining their networks.

```text
Host (macOS or Linux)
┌─ Disposable Linux VM ─────────────────────────────┐
│                                                   │
│  ┌─ Bubblewrap sandbox A ──────────────────────┐  │
│  │ Command worker · Bash and project tools     │  │
│  │ Worker localhost · no model listener        │  │
│  └─────────────────────┬───────────────────────┘  │
│                        │ Unix socket              │
│                        ↕ Tool calls and results   │
│  ┌─ Bubblewrap sandbox B ──────────────────────┐  │
│  │ OpenCode controller · MCP adapter           │  │
│  │ Controller localhost · 127.0.0.1:8080       │  │
│  └─────────────────────┬───────────────────────┘  │
│                        ↕ Model traffic            │
│                  Guest relay                      │
└────────────────────────┬──────────────────────────┘
                         ↕ Pinned TLS
                  Host model gateway
```

For example, the worker can bind its own `127.0.0.1:8080` while the relay listens on the same address in the controller's namespace. Connecting to that address from Bash reaches only a worker-local service. The relay is a separate guest process with a connection to the host gateway.

With `--shell` or `--exec`, only the worker sandbox runs. The guest runner connects its standard streams to the operator. Cell starts no OpenCode controller, relay or model gateway.

## Optional network profiles

[Network profiles](NETWORK-PROFILES.md) select offline package and resource snapshots, private OCI services, HTTP fixtures and [worker-only HTTPS sites](NETWORK-PROFILES.md#emulate-a-website-over-https). An explicitly selected profile can grant [named HTTPS reads](NETWORK-PROFILES.md#live-https-reads). A separate host broker handles these bounded requests over the management channel. It accepts only an operation number from the guest. Service processes end at shutdown and declared data volumes persist in normal sessions. The operator can opt into a text preview of one worker HTTP endpoint for a saved run. This adds a host loopback listener with a private URL and a bounded guest request over the existing management channel. It does not enable Lima application forwarding. A worker can influence the displayed text. A local browser, its history and anyone with the session URL on that host enter the trust boundary for that content.

## Network enforcement

The command worker has its own loopback network. It can run a local server and client together in a single tool call. It has no direct route to external DNS, the LAN, the host, another cell or the model controller. Cell does not publish the worker's application ports. Supply offline dependencies as inputs or through the worker image.

OpenCode runs on a separate loopback network. Tool output can flow back through OpenCode to the selected model. A guest relay uses a session-specific TLS identity and token to reach the host gateway. At startup Cell replaces the guest output rules with a default drop policy, allowing loopback, replies to established or related connections and the relay account's assigned TCP destination.

On macOS the VM process sandbox restricts outbound TCP to the loopback management and relay ports. On Linux the VM runs in a private network namespace and the gateway receives a listener from that namespace. The hosted inference broker can contact external services, including NEAR verification services. Base builds and image downloads also need network access.

During Linux sessions, Lima sees a read-only resolver file pointing to loopback. Cell mounts it with [Bubblewrap](https://manpages.ubuntu.com/manpages/noble/man1/bwrap.1.html) after masking the host's `/run`, so Ubuntu's resolver symlink works without exposing the host's resolver sockets. The VM helper checks the file before accepting commands. The separate inference broker uses the host's DNS configuration.

**Incognito changes retention.** A hosted model can still receive prompts, files quoted in tool output and other context. For local inference use a local Qwen cell with `--local-only`. See [what survives a run](GUIDE.md#choose-what-to-keep).

## Optional development paths

An explicit `--fetch HTTPS_URL` asks the operator process to download a single public file before launch. URLs may be recorded in local command history. The worker receives a read-only snapshot. A `DIR:cow` input is also a snapshot and never creates a live share.

With the optional [service pilot](DEVELOPMENT.md#optional-oci-services), selected OCI containers and the worker share one loopback inside the disposable VM. They can communicate in both directions. The OpenCode controller stays in its own network namespace. Only a base explicitly built with `cell image build --services` includes the engine. Only an explicit operator pull contacts a registry. Cell verifies the selection and transfers images over the guest management channel unless a matching prepared macOS template already contains them. See [dependency replay](DEPENDENCY-REPLAY.md). The service engine runs inside the guest with private networking. Cell uses [Docker's none network](https://docs.docker.com/engine/network/drivers/none/) for the first service and the same network namespace for subsequent services. The worker has no daemon socket. The ordinary host network test does not qualify this path. Test it separately with `./scripts/check-development --services`.

## Read-only mounts

By default Cell rejects all host directory shares. On macOS, each `--mount [NAME=]DIR[:ro]` explicitly authorizes one directory for the lifetime of a single disposable VM. The option works with `cell run` and [offline checks](GUIDE.md#read-a-live-library-on-macos). The idle VM has no share, so a run with mounts always starts cold. Cell rejects `--keep-warm` with this option.

- Select a directory beneath the operator’s local home in `/Users`. Cell expands relative paths and `~/` before handing off to the service account. Parent traversal is rejected. Use simple letters, digits, spaces, periods, hyphens or underscores in the root path. Document names can be multilingual.
- Use a unique name beginning with an ASCII letter or digit and containing only letters, digits, periods, underscores or hyphens. The default is the directory basename. For a folder with spaces in its name, use a label such as `-m papers="$HOME/My Papers"`. Host directories cannot overlap. The guest sees the mount name. No writable or copy-on-write mode is available.
- Publish a tree of operator-owned, service-readable regular files and directories. The service account needs directory traversal. Cell checks metadata before boot and refuses links, multiple hard links to files, special files, mixed ownership, nested filesystems and group or world writes in the tree. It does not change permissions.
- The operator and publishing process must remain trustworthy. The preflight is a point-in-time check. Avoid republishing, replacing directories or moving new material into the share during a run. A live share exposes file metadata and increases the guest’s access to host filesystem services. The read-only flag limits writes through the share. It cannot prevent copying text into chat, saved work or model requests.
- The disposable clone uses [Lima VirtioFS](https://lima-vm.io/docs/config/mount/) on Apple VZ with `writable: false`. Cell checks the configured path, target and driver before and after startup. The guest checks the mount list, sets `ro,nosuid,nodev,noexec`, and binds the approved directories into the command worker. The worker checks the flags again. The OpenCode controller gets instructions about `/mnt/NAME` and no direct mount. An interpreter can still read source files.
- The share is independent of `/input` and its size limits. Checkpoint and output limits still apply to files the worker copies. `cell inspect NAME` reports the live mount count without printing host paths. `cell security network NAME` checks the named VM configuration, which remains share-free.
- Linux currently rejects the option before boot. Continue using `--input` there.

## Check without booting

```sh
cell security network purple
cell security network purple --json
```

The command checks the effective Lima configuration and exits unsuccessfully if it violates policy. It reports the configured inference route and the installed profile options. It does not test live packets, verify a provider or print raw VM settings. Cell checks the configuration before boot and on standby handoff.

[Lima forwarding rules](https://lima-vm.io/docs/config/port/) can expose guest services on host loopback. Cell requires a catch-all ignore rule for application ports. Management SSH is separate. If the report says the configuration is repairable, close the session and run the following while stopped.

```sh
cell security network purple --repair
cell test egress purple
```

Repair replaces forwarding rules, disables SSH sharing and proxy inheritance, and reads back the result. It refuses other changes, including removing mounts or disks. The synthetic guest test checks worker-local TCP, controller separation, the local model route and workspace teardown without sending a prompt to a provider.

## Test the host boundary

Run `bash scripts/check-pilots.sh` after installation. It creates two one-day pilots and deletes them on exit unless you specify `--keep-pilots`. It includes synthetic privacy, forced interruption, host network and simultaneous isolation checks. Use pilot cells without credentials for these tests.

On macOS `cell test network` exercises the host profile and compares guest relay delivery with the required port allowed and denied. On Linux it binds the same port on the host and inside the private network namespace and checks which listener received the synthetic challenge. `cell inspect NAME` shows session counters and startup status. It does not perform these tests.

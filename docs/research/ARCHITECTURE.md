# Cell trust boundaries

A client engagement has one cell. A project inside an engagement has one workspace. A conversation belongs to a workspace. A private invocation skips workspace storage. This distinction matters when deciding which data may meet in a single model request.

## What can go wrong

The original design identified four failures. Each requires a different control.

| Failure | Control in the v3 pilot | Residual risk |
| --- | --- | --- |
| A draft for one matter quotes another | Separate VMs and credentials across clients. Explicit workspace selection and per-workspace keys within a cell. | The operator can import a document into the wrong project. Workspaces share the VM and host service account. |
| Someone treats a transcript as an approved deliverable | Separate evidence and deliverables packages. Inspect individual files before release. | An agent can put a transcript or instructions inside an ordinary text file. |
| An instruction in a document abuses a credential | Keep credentials on the host. Only the controller has access to the model endpoint. Commands run separately with read-only inputs. | Tool results can include sensitive content. A malicious document can still induce the model to request more data or consume quota. |
| A model sees information outside its remit | Decide what may go to the model before import. Enforce a model policy and verify each completion. | The selected inference workload processes the plaintext. Attestation cannot grant permission to disclose data. |

## Where a request travels

```text
Operator on macOS
  Cell wrapper and dedicated host service account
    Lima VZ guest
      command worker <- Unix socket <- OpenCode controller
      controller -> local/default on a separate loopback network
      separate relay -> pinned TLS plus a per-run token
    Host gateway -> locked Node worker -> encrypted inference request
                                      -> provider receipt check
    Host gateway -> verification -> buffered answer to the relay
```

The host is trusted with plaintext in memory. The operator, host administrator, service account, VM boundary and approved inference workload all matter. A compromise of the shared service account can affect more than one cell. The [gateway file profile and dedicated installer](../OPERATIONS.md#account-and-file-boundaries) reduce that exposure. Separate accounts still trust the same Mac.

## Startup and ownership

| Stage | Host | Guest |
| --- | --- | --- |
| Install | [Installer](../../setup-host.sh) places the CLI, policy code and model bundles under root ownership. | No VM is required at install time. |
| Create | [Cell CLI](../../bin/cell) allocates a generation, VM ports, signing key, state master key and default workspace. Local setup with the default model can precede provider approval. | On first use, [provision](../../templates/provision.sh) and check the pinned runtime and separate agent and relay accounts. Clone the stopped v3 base with no shared host directories. |
| Open | Take the cell lock, check expiry, approved measurements and per-cell credential, resolve mode, verify VM settings and start the constrained VM. | [Administrative checks](../../templates/cell-check) inspect the guest before work. The [runner](../../templates/runner.py) validates RAM staging and receives only selected files. |
| Work | The [gateway](../../egress-policy.py) maps the local alias to the approved model. The key stays in host processes. | A separate preflight runs before OpenCode. OpenCode and commands run under separate UIDs and bubblewrap namespaces. The shell worker has no procfs or controller mounts. |
| Close | Stop inference, checkpoint normal work, encrypt eligible output and remove the disposable VM. Release selected reports only after successful cleanup. | Both modes stage outboxes in temporary memory. |

The guest administrator and relay have information the work process does not need. The host sends the gateway port, session token and public certificate to the administrator through stdin. The agent receives no workspace selector, upstream URL, provider key or marker registry through this configuration. The user, documents, tool output and model can still disclose names. Linux, architecture and resource constraints remain observable. The controller alone sees the local endpoint. The operator can query or increase the live quota through a host-only Unix socket.

## Why the network changed

The original design used a transparent proxy and allowed selected registry paths. The Mac experiments showed why a shared IP range or an authenticated registry is too broad for a model-only session. Current work sessions have no general HTTP proxy, Git, package registry or arbitrary DNS route. The relay accepts a local model listing and chat completions. The host accepts only the workspace shell tool, reconstructs an allowlisted request and discards client headers. See [network rules](../../templates/nftables.conf) and [guest checks](../../templates/cell-test).

The model route, guest firewall and host enforcement are separate controls. The [local pilot](LOCAL-CELL.md) must verify that the host restriction covers the actual Lima networking processes, including startup and shutdown.

## Future integrations

A remote token carries its own authority. Giving an agent a mailbox or storage token extends its reach beyond the guest. The Drive and mail proposal keeps tokens in a separate broker, provides a bounded metadata snapshot for planning, validates proposed operations against allowed resource IDs and requires human review before external writes. Sending, sharing and deleting would each need an explicit policy. No such broker, VPS backend or browser identity is part of v3.

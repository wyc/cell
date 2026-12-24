# Choosing a model

Run `cell model ls` to see route formats and installed policies. It makes no network requests. The list does not check model availability or account access. A cell keeps the route selected at creation. Use another cell for a persistent change. A provider failure stops the request. Cell never switches to a different provider.

On macOS and Linux, `cell new NAME` uses NEAR DeepSeek V4.1 Flash 1214 Abliterated. Hosted inference can receive prompts and tool results. To keep inference local, stage Qwen and use `cell new NAME --offline`. Existing cells retain their original model. Prepare the Linux base once with `cell image build` while online. See [Linux prerequisites](LOCAL.md#linux-vm-pilot).

| Value after `--model` | Host credential | What Cell checks |
| --- | --- | --- |
| `local/qwen` or the separate flag `--offline` | None | Hashes of the staged weights and runtime |
| `near/ORG/MODEL` | Existing NEAR credential flow | NEAR hardware evidence, configured measurements and signed responses |
| `openai/MODEL` | `CELL_OPENAI_API_KEY` | HTTPS and response format |
| `anthropic/MODEL` | `CELL_ANTHROPIC_API_KEY` | HTTPS and Messages response conversion |
| `openrouter/PROVIDER/OWNER/MODEL` | `CELL_OPENROUTER_API_KEY` | HTTPS and a request restricted to one upstream provider |
| `compatible/ALIAS/MODEL` | `CELL_COMPATIBLE_ALIAS_API_KEY` | Administrator-selected HTTPS endpoint and response format |
| `tinfoil/MODEL` | Unavailable | SDK endpoint discovery cannot be constrained by this broker |

## NEAR model compatibility

| Shortcut | Canonical model | Route |
| --- | --- | --- |
| `1214` | `deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated` | Default NEAR model for new cells and migrated 1017 cells |
| `kimi` | [`moonshotai/kimi-k3.1-pro-abliterated`](https://near.ai/models/moonshotai/kimi-k3.1-pro-abliterated) | Explicit opt-in, no fallback |
| `glm` | `z-ai/glm-5.3-flash` | GLM Flash |
| `qwen` | `Qwen/Qwen3.8-27B` | Hosted Qwen |
| `qwen-abliterated` | `Qwen/Qwen3.8-27B-abliterated` | Hosted Qwen Abliterated |
| `deepseek` | `deepseek-ai/DeepSeek-V4.1-Flash-1214` | Standard DeepSeek |
| `kimi-pro` | `moonshotai/kimi-k3.1-pro` | Standard Kimi Pro |

Use `local` for on-device Qwen. Every NEAR shortcut requires its own policy. Cell never switches to another model after a failure. `cell model ls` shows configured policies offline. See [billing estimates](BILLING.md#reading-estimates) for prices.

The [NEAR report specification](https://docs.near.ai/cloud/verification/cloud-api/model-attestations) describes model evidence. Cell uses the bundled NEAR SDK 0.5.0 for dstack checks. Cell handles the TLS connection, gateway verification, encrypted request and response framing and signed receipt verification. The test suite compares its receipt decisions against the SDK. A catalog listing alone cannot establish whether the currently serving instance passes all checks.

### Trying hosted Qwen Abliterated

If you already have a four-pin 1214 administrator policy and want [automatic rotation](../README.md#automatic-near-rotation), close all cells and run `cell model trust --provider near` once. The first command below checks live evidence without a key or prompt. The second opens an interactive disposable session using Acme's NEAR billing account.

```sh
cell model trust --model qwen-abliterated --live &&
  cell run acme --incognito --model qwen-abliterated
```

A one-session override requires a NEAR cell, incognito mode and no retained receipts or outbox. The next launch uses the saved route. To test JSON and streaming with up to two billable synthetic requests, stop Acme and run `cell test inference acme --model qwen-abliterated`.

For persistent use on the base image, run `cell new writing --model qwen-abliterated` and `cell run writing`. Selecting a NEAR model for a Workbench image such as Purple or Folio also requires a complete four-pin deployment baseline for that model.

## Workspace inference policy

Close the session before changing trust. The restriction applies to one existing workspace, including fresh conversations.

```sh
cell config set reading --trust attested
cell config show reading -w default
```

Use `-w default` here to include the project’s inference policy in the configuration display.

| Policy | Permitted inference |
| --- | --- |
| `attested` | NEAR with valid evidence and approved policy |
| `local` | Local Qwen with checked runtime and weights |
| `attested,local` | Either of the above |
| `configured` | Reset to the cell's pinned route. Unattested APIs still require consent each time. |

Setting a restriction never switches models or authorizes fallback. If the configured model conflicts with a restriction, Cell blocks the run. The restriction stays in the encrypted workspace across key changes, snapshot rollback and backup restoration. Older backups without a restriction use `configured`. Use Cell 4.20.0 or newer to enforce these restrictions.

Incognito opens no workspace and therefore inherits no workspace restrictions. It still requires the same provider approval as a normal run. Use `--local-only` to require a local cell for an incognito session.

## Try a hosted API

Replace MODEL with an ID available to your account that supports text and function tools. Use a new name and synthetic input for the first test.

```sh
cell new pilotapi --model openai/MODEL
cell model trust pilotapi --json
cell test egress pilotapi
cell run pilotapi --allow-unattested
```

The trust report shows the configured route. The egress test runs offline. Opening the cell and submitting a request can incur charges. Enter the key at the hidden prompt or supply the indicated environment variable through a secret manager. Avoid typing a key in a shell command or saving it in a project. The launcher passes it through a pipe for this session. Cell does not save a provider credential for these routes. Environment variables may still be visible to host processes. Existing NEAR vault bindings and OpenCode credentials apply only to NEAR.

**The hosted API receives conversation text and tool results.** These may include file contents. Incognito controls Cell's storage. It cannot enforce a provider's retention or logging policy. Each normal or incognito launch requires `--allow-unattested` and a separate terminal confirmation of the model and endpoint. Return cancels. A piped task, stored API key or the old `--allow-remote` flag cannot provide consent. Fully unattended hosted API runs are blocked. The flag cannot disable NEAR verification.

```sh
cell run pilotapi --incognito --allow-unattested
cell security cleanup pilotapi
```

During a session, use `cell inspect pilotapi` for the request counts and failure categories. After a normal run, `cell data verify pilotapi` reports host-signed completions under `remote` or `local`, with zero NEAR-verified responses. Only NEAR can use `--require-locked` or private `--receipts`. A private export on other routes requires a completed request and no failed or unfinished calls. It provides no NEAR evidence.

## Hosted session broker

The launcher selects the route before starting the gateway. The gateway needs a connected broker channel for hosted inference and cannot select another destination. The broker checks the configured model and request type. HTTPS clients check DNS answers before connecting, reject non-public addresses, and refuse redirects and proxy settings. NEAR verification has separate rules for evidence and collateral traffic. A failed check stops the request. Local Qwen uses its own Unix socket.

The broker and verifier are trusted application code. The broker processes hosted prompts and credentials in memory. The live counters in `cell inspect` cover authenticated relay payloads and reported broker denials only. They do not measure network packets or prove OS enforcement.

For NEAR, the same broker accepts hardware renewals on a second local socket bound to the launch policy. The renewal command rejects prompts, credentials and inference requests. A turn can use still-valid evidence during a slow renewal. If the evidence expires in the queue, the turn waits for verification. A superseded check drains its reply before the next renewal can use the socket. Cell never retries a submitted completion on a transport failure.

### Interrupted NEAR responses

In `cell inspect NAME`, `provider_abort` means the encrypted stream carried a valid abort event. `response_reset` means a connection reset while receiving data. `response_closed` means the stream closed prematurely. These are separate from response decryption, attestation and receipt failures. Cell withholds partial replies and does not automatically resubmit these requests. Check usage before retrying. The provider may have billed the attempt.

## Protocol limits

The command worker receives no provider keys or URLs. The controller sees the model alias `default`. Responses can still reveal the provider through their content. The new hosted adapters accept text and the client-side `workspace_shell` tool. They validate one complete response before emitting JSON or stream frames. Tool calls, parameter support and output limits depend on the selected model. Cell caps requested output at 16,384 tokens on these routes.

- The [OpenAI Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) adapter sends `store=false`. Responses-only models are unsupported.
- The [Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create) adapter translates leading system messages, text, tool calls and tool results. It rejects unsupported content blocks.
- The [OpenRouter routing](https://openrouter.ai/docs/guides/routing/provider-selection) request sets `only` to one provider slug, disables fallbacks and requires supported parameters. Choose a concrete owner and model. Automatic routing and colon variants are rejected. Routing still depends on OpenRouter honoring those settings.
- Tinfoil inference is disabled even if the optional SDK is installed. Cell rejects this route before asking for a launch key.

## Administrator-defined endpoints

For a compatible Chat Completions API, install a root-owned `/opt/cell/providers.json` readable by the operator and service. Neither the installation directory nor the file may be writable by group or others. Use a full HTTPS URL with a DNS name and no user information, query or fragment. The mapping contains no keys.

```json
{
  "lab": "https://inference.example.org/v1/chat/completions"
}
```

Use `cell new pilotlab --model compatible/lab/MODEL`. The variable for this alias is `CELL_COMPATIBLE_LAB_API_KEY`. Alias names use lowercase letters, digits and hyphens. Hyphens become underscores in the variable. Review the destination and who controls its DNS before approving it. A changed endpoint invalidates the saved route. Create a separate cell for the new destination.

## Another NEAR model

Choose an exact ID from the [NEAR model catalog](https://near.ai/models). Only models compatible with the existing attestation, encrypted request, signed response and tool protocol can work. Standalone TDX requires Node.js 22 or newer. For dstack use [Node.js 24.22.1 or newer](https://docs.near.ai/cloud/inference-sdk) on the host service PATH. The guest Node version is independent.

```sh
cell model trust --model near/ORG/MODEL --live --json
```

This checks the deployment without submitting prompts or a key. An unapproved deployment prints observations and exits nonzero. Review them independently. Preserve existing entries in the [administrator policy](../README.md#administrator-policy) and add a separate entry keyed by `ORG/MODEL`, without the `near/` prefix. Pin the model and gateway compose values and use `deployments` to restrict the exact combinations of `compose`, `gateway`, `modelLaunch` and `gatewayLaunch`. Never copy another model's measurements. Repeat the live check and require `match` before use.

```sh
cell new pilotnear --model near/ORG/MODEL
cell model trust pilotnear --live --json
cell run pilotnear
```

A matching report does not establish the loaded weights, service administration or retention. See [operations](OPERATIONS.md) for review and rotation.

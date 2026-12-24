# Inference usage and budgets

A session budget applies to one launch, even when resuming a chat. The request quota remains a separate limit. No dollar limit is enabled by default.

```sh
cell run reading --budget 5 -m books="$HOME/work/ops/knowledge-library/published"
cell run purple --incognito --budget 10
```

From a second terminal, use these while a cell is running.

```sh
cell inspect reading
cell inspect reading --json
cell system status --watch
```

The live report includes the current stage and its turn's elapsed time, queue depth, most recent queue wait, last turn latency and median of the last 128 attempts. The NEAR worker reports attestation, generation, receipt lookup and verification. Generation includes waiting for the provider. A complete response is verified before delivery. If the operator disconnects before dispatch, Cell can drop queued work. After dispatch the provider may finish and charge for it.

An upstream rate limit pauses new submissions immediately. Three consecutive transient failures also start a pause. Wait 30 seconds on the first pause, up to four minutes on repeated failures. The next user request tests recovery. No paid background probe runs. Hardware collateral delays have a separate cooldown. A pre-send TLS identity change can trigger one fresh verification. A missing receipt triggers bounded retries for that completion only. Cell never resubmits an ambiguous generation or switches providers.

## Reading estimates

The included prices are a snapshot of NEAR's public model pages on 2026-12-21. Values are USD per million tokens. Refresh them when your account rates change.

| Route | Uncached input | Cached input | Output | Input reservation in tokens |
| --- | ---: | ---: | ---: | ---: |
| [1214 · DeepSeek Abliterated](https://near.ai/models/deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated) | 0.30 | 0.006 | 1.20 | 1,100,000 |
| [kimi · Kimi K3.1 Pro Abliterated](https://near.ai/models/moonshotai/kimi-k3.1-pro-abliterated) | 2.00 | 0.20 | 10.00 | 330,000 |
| [glm · GLM 5.3 Flash](https://near.ai/models/z-ai/glm-5.3-flash) | 0.08 | 0.012 | 0.50 | 1,100,000 |
| [qwen · Qwen 3.8 27B](https://near.ai/models/Qwen/Qwen3.8-27B) | 0.04 | 0.018 | 1.35 | 270,000 |
| [qwen-abliterated · Qwen 3.8 27B Abliterated](https://near.ai/models/Qwen/Qwen3.8-27B-abliterated) | 0.04 | 0.018 | 1.35 | 270,000 |
| [deepseek · DeepSeek 1214](https://near.ai/models/deepseek-ai/DeepSeek-V4.1-Flash-1214) | 0.30 | 0.006 | 1.20 | 1,100,000 |
| [kimi-pro · Kimi K3.1 Pro](https://near.ai/models/moonshotai/kimi-k3.1-pro) | 2.00 | 0.20 | 10.00 | 330,000 |

Cell reserves a conservative estimate for the full model input window, rounded up, plus the requested maximum output, capped at 16,384 tokens. A short prompt can therefore require as much as $0.349661 of available budget on 1214 or $0.823840 on Kimi. A refusal consumes no request quota. Increasing the request quota cannot lift a dollar cap.

Cell replaces the reservation with the reported cost after a successful response. The prompt count includes cached reads. An absent cache count gets the ordinary input rate. The last usage event counts once for streamed replies. Unknown usage, ambiguous failures and interrupted work keep the full reservation. Known pre-submission failures release it. The report separates estimated, uncertain and currently reserved amounts. A provider report exceeding the configured token ceiling stops further paid calls in that session.

**These are admission estimates, not a billing guarantee.** Prices can change, token counts can be missing or inaccurate, and taxes, tiered pricing, special cache writes and external charges can differ. Cell cannot see use of the same key by OpenCode outside Cell or on other machines. Keep provider-side limits where available.

## Optional administrator policy

The bundled rates work without a file. To set shared limits, place a root-owned regular file at `/opt/cell/billing.json` readable by the Cell service with no group or other write permission. Apply changes between sessions. Each launch reads its policy once.

```json
{
  "version": 1,
  "session_usd": "5",
  "cell_daily_usd": "20",
  "key_monthly_usd": "100"
}
```

Each limit is optional. The day and month roll over in UTC. The daily limit follows the cell name across workspaces and keys. The monthly limit follows the exact credential across cells on this host. The session flag can lower the administrator cap. A limit requires a known price for every hosted route used. Local Qwen does not use provider budgets.

Add or replace prices under `rates` using the exact model string printed by Cell. For example, this policy sets a custom rate for a fictional compatible route.

```json
{
  "version": 1,
  "rates": {
    "compatible/example/demo": {
      "input": "1.00",
      "cached": "0.50",
      "output": "4.00",
      "max_input_tokens": 128000
    }
  }
}
```

Use positive decimal strings with up to six decimal places. Omit `cached` to use the input rate. Choose a safe upper bound for the entire prompt including restored history. Incorrect rates or ceilings can understate spend.

## What persists

Without shared limits, the meter is in memory. Normal encrypted traces can include provider usage. Incognito keeps no new usage file with a session-only budget. Live operator output can still be captured by the terminal.

Enabling either shared limit opts into persistent aggregates **including incognito**. The launcher keeps SQLite totals at `/opt/cell/home/spend.sqlite` with UTC periods and stable hashes of the applicable cell name or credential. These are linkable metadata. No prompts, raw keys, filenames, token histories or session IDs are included. The gateway has a dedicated reservation channel and receives no access to the database. Concurrent sessions reserve funds atomically before sending. An interrupted reservation can overstate spend until the period rolls over. Old periods are pruned on later admissions, retaining the most recent previous period for outstanding settlements. Disabling shared limits stops new writes and leaves existing totals intact.

```sh
cell system usage
cell system usage --json
```

Reports sum only enabled and recorded scopes for the current UTC periods. A daily and monthly total can include the same request. Never add them together. Machine-readable amounts use trillionths of a dollar. A missing record does not establish zero provider spend.

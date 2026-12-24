# How Cell verifies inference

The original research asked three questions. Which workload received the request? Which party signed the response? When can the agent act on it? The host worker answers these separately.

## What the research observed

The historical report for `deepseek-ai/DeepSeek-V4.1-Flash-1017-abliterated` recorded two model candidates, a matching nonce and gateway public key, ten replayed runtime events, an up-to-date Intel verdict and an NVIDIA verdict covering eight Hopper devices. The configuration referenced a base model and a LoRA adapter in a pre-staged cache. The researchers also traced a deployment file to a recorded revision.

Two experiments explain an apparent conflict in the original notes. The earlier unencrypted streaming route produced a gateway signature. The later encrypted v4 test authenticated eleven streamed frames and a terminal record, then verified a model-provider signature over the outer response bytes. The older plugin permitted plaintext fallback. Cell accepts only the encrypted path and requires a `provider_tee` receipt for streaming and non-streaming work.

These observations describe the research runs. They supply no trusted measurements for a new installation. For the default model, an operator can [approve a measured deployment on first use](../../README.md#model-approval) after the hardware checks. This trusts the current NEAR deployment and requires explicit confirmation before saving its fingerprints. A root-owned policy takes priority and supports independent review. The inference worker enforces the resulting pins in either case.

## What the locked worker checks

1. **Policy and freshness.** [Cell](../../bin/cell) loads a model name, separate gateway and model compose hash lists, evidence lifetime and request quota. Evidence can be reused within that lifetime. Normal work uses a signed cache bound to workspace and policy. Private work caches evidence only in gateway memory.
2. **Quotes and keys.** On a cold request the [verifier](../../model/verify.ts) sends a fresh 32-byte nonce. It parses TDX quote versions 4 and 5 using the bundled DCAP parser and checks report structure, debug status, the signer and TLS key binding in report data, the nonce, the replayed RTMR3 event log and the measured compose hash in MRCONFIGID. The [DCAP bundle](../../model/dcap-entry.ts) checks Intel evidence for the gateway and selected model. When a model supplies dstack evidence, the [SDK adapter](../../model/dstack.ts) verifies it with NEAR SDK 0.5.0 and requires a separate launch pin and GPU verdict. The locked worker requires both TCB statuses to be `UpToDate`. It checks each model candidate independently before selecting one. See [launch measurements](../OPERATIONS.md#model-approval) for the version-specific hashes.
3. **GPU and gateway.** The verifier checks the NVIDIA token signature, expiry, nonce and overall result. The worker requires positive device count and both approved compose hashes. It checks the live gateway public key and pins the key on the HTTPS connections carrying the credential for inference and receipt lookup.
4. **Encrypted turn.** [Wire code](../../model/wire.ts) encrypts a padded request for the selected model key. The [worker](../../model/locked.mjs) buffers the response, authenticates encrypted frames, checks terminal count and stream completion, and requires a completion ID. It verifies the Ed25519 receipt against the chosen signer, model and digests of the exact outer request and response bytes.
5. **Release.** The [host gateway](../../egress-policy.py) screens the result, verifies the provider signature in memory and returns the response with local identifiers. A rejected turn releases no model output. Buffering delays the first visible token and prevents a tool call from running before receipt verification.

## Handling repeated verification failures

The older `verification` counter cannot establish the failing step. In synthetic tests the earlier parser rejected two stream shapes supported by the bundled SDK, an initial frame without a completion ID and multiline server-sent events. Cell 4.30 accepts both while requiring the ID to come from authenticated content. Parsing does not change the bytes used for receipt verification.

The decoder binds one salt and key to each response and checks each frame's authentication, sequence and final flag. The inference connection may serve its own receipt lookup. Each new TLS connection checks the attested key again, and the worker destroys its connection pool at the end of the turn. A signer mismatch discards cached evidence for the next request without repeating inference.

See the [failure categories](../OPERATIONS.md#response-and-receipt-failures), [synthetic frame tests](../../tests/near-frames.test.mjs) and [loopback TLS tests](../../tests/near-transport.test.mjs). Live verification on the new build remains separate from the synthetic results.

## Evidence the operator can check later

| Record | What verification covers |
| --- | --- |
| Normal workspace | Host signatures, workspace and policy identifiers, sequence, chain tip, ordered trace hashes, recorded provider proofs and completion status |
| Default private run | Live verification only. No local receipt history remains after exit. |
| Private run with `--receipts` | Per-run chain, signatures, allowed evidence fields, status, duplicate checks and provider signatures over digests. No chat trace is needed. |
| Export | File hashes and package integrity. A trusted audit public key also checks the signed summary of a normal evidence package. |

See [audit verification](../../bin/cell_audit.py) and [audit fixtures](../../tests/test_audit.py). The later check relies on the host's recorded evidence. It cannot rerun the full hardware exchange from a receipt. Keep the trusted public key and checkpoint independently if host rollback matters.

## Limits that affect data selection

The [Acme deployment review](NEAR-APPROVAL.md) records the four approved measurements, the historical model revisions and the evidence still needed for a deployment change.

- A measured compose can name weight and adapter revisions without measuring the loaded bytes. The historical deployment included a management layer capable of later changes. Cell pins compose hashes and supports [reviewed launch digest combinations](../OPERATIONS.md#model-approval). Neither establishes the contents of loaded weights or a deployment ledger.
- The historical configuration included telemetry and log collection. The research did not establish whether prompt bodies entered those logs. Treat logging and retention as independent review questions.
- The encrypted request still exposes routing and account metadata, timing and ciphertext lengths. The workload sees decrypted content. Model-key compromise, vulnerable measured software and hardware trust failures remain relevant.
- A valid receipt establishes a signature over bytes. It says nothing about the truth of a generated answer, whether its instructions are safe or whether it belongs in a deliverable.

The [offline model tests](../../tests/model.test.mjs) cover selected policy and framing failures. A live, approved cold and warm turn is still required for this build.

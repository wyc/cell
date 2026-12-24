# Acme NEAR deployment review, 2026-12-18

## Decision and scope

The operator approved one combination of model and gateway compose hashes and launch digests for `deepseek-ai/DeepSeek-V4.1-Flash-1017-abliterated`. Four live observations on this Mac returned the same combination. They sampled a short interval and may have reached the same replica. This establishes a baseline for detecting changes. Independent review of the deployed software remains open.

This is a historical decision. The installer was retired with 1017. See [current NEAR routing](../PROVIDERS.md#near-model-compatibility). The root-owned `/opt/cell/policy.json` applies across this installation. It retains a one-hour evidence lifetime, 500 initial requests and a 10,000-request ceiling. A worker can reuse verified evidence during that hour. The [verification rules](../OPERATIONS.md#model-approval) require all four fields to match a single row when checking evidence.

Acme had no workspace audit history or retained private receipts at promotion. The installer preserved the local approval and made a root-only copy at `/opt/cell/near-policy.before-launch-pins.json`. That copy contains only the two older compose lists. Removing the administrator policy would allow weaker local rules.

## Evidence and gaps

- **Deployment source.** [NEAR's deployment repository](https://github.com/nearai/cvm-compose-files) describes image digests, signing identities and exceptions. The [historical research](TEE-VERIFY.md) recorded an action referencing `prod/deepseek-v4.1-flash-1017-vllm-dep4x2.yaml` at short commit `b0f89e4`. The four observations lack the full action history, commit and manifest bytes needed to tie that file to this deployment. A management service can launch workloads after boot.
- **Weights.** The earlier research recorded a pre-staged base model, `deepseek-ai/DeepSeek-V4.1-Flash-1017` at `1bae0e1088993b9b82de08f59de5be5a34e42170`, and adapter `UnderTides/DeepSeek-V4.1-Flash-1017-heretic-lora` at `196c06e3c2aad43e9688d16fa993b4333f69358a`. Treat these as leads. Confirming loaded bytes requires a verified manifest and evidence that the loader checked the files it used.
- **Logging.** [NEAR's verification walkthrough](https://near.ai/blog/assume-were-lying-how-to-verify-private-ai) describes retained gateway usage logs, disabled model request logging and temporary prefix caches. The earlier research found OpenTelemetry and Datadog log configuration. Review the active gateway, proxy, engine and collector settings, destinations, redaction and retention separately. Incognito controls local persistence. It cannot enforce provider retention.
- **Administration.** [Compose Manager](https://github.com/nearai/compose-manager) documents deployment changes and bounded service log access. The pins do not identify who holds those permissions or establish how operators used them.

## When a fingerprint changes

1. Stop sensitive work. Run `cell trust acme --live --json` directly and check its exit status. It requests fresh evidence without a prompt or API key. Distinguish a failed check from a verified but unapproved deployment. Keep the current policy in force while investigating.
2. Obtain the attested deployment action history for the serving model and gateway. Bind each to fresh verified reports, check the latest successful actions and any subsequent changes, then compare exact manifest hashes, full commits, release signatures and image digests. Resolve weight integrity, telemetry and administrator access for the intended data. Record the review independently of Cell.
3. Preserve public keys, signed checkpoints and existing evidence independently. Exit all sessions. Run `cell trust purple --rotate` for Purple’s model or `cell trust acme --incognito --rotate` for Acme’s disposable route. Both select 1214 on the original upgraded installation. The change affects every user of the selected model. Acme now uses 1214 for both routes.
4. Compare all four fields with the reviewed deployment. Press Return to cancel if any field is unexpected. After explicit approval the service repeats the live check. The administrator helper backs up the original policy to `near-policy.before-<sha256>.json` and replaces the selected row. Prior rules stay in the signed-record verification path only.
5. Require `cell trust purple --live` to return a match and test with non-sensitive data. If checks fail, keep work stopped. If a previously reviewed deployment is served again, review it through the same rotation command to preserve intervening audit history. Restoring an old policy file directly can make newer evidence unverifiable.

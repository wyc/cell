# Cell research

Start with [What should survive a Cell session?](WORKSPACE-DESIGN.md) for the 4.27.0 design decisions, primary sources, open proposals and tests. Check the [operator guide](../../README.md), [Incognito privacy](../INCOGNITO-PRIVACY.md), [network controls](../NETWORK.md) and [workspace keys](../WORKSPACE-KEYS.md) for current behavior.

The [v1 evaluation](../../EVALUATION.md) records the failures that motivated the redesign. The v3 research below was reviewed on 18 December 2026. Treat results from the original Mac and plugin as historical evidence. Repeat the [current pilot checks](../../README.md#offline-pilot-checks) on the target host.

## What moved here

| Original research in `lab/sandboxing-research` | Maintained in Cell |
| --- | --- |
| `DESIGN.md`, `ARCHITECTURE.md`, `BOOTSTRAP.md` | [Trust boundaries and startup](ARCHITECTURE.md) |
| `LOCAL-CELL.md`, `PLAN.md`, `TASKS.md` | [Local findings and release checks](LOCAL-CELL.md) and [implementation plan](../superpowers/plans/2026-12-18-workspaces-and-incognito.md) |
| `INCOGNITO.md` | [Session data and retention](INCOGNITO.md) |
| `TEE-VERIFY.md` and the attestation plugin notes | [Inference evidence and limits](TEE-VERIFY.md) |
| `near-attested/dcap-entry.ts` and package versions | [DCAP entry point](../../model/dcap-entry.ts), [build dependencies](../../model/package.json) and [lockfile](../../model/package-lock.json) |
| `near-attested/verify.ts` and `e2ee.ts` | Cell maintains its own [verifier](../../model/verify.ts), [wire format](../../model/wire.ts) and [locked worker](../../model/locked.mjs). Preserve the stricter Cell checks when reviewing upstream changes. |
| `DRIVE-MAIL.md` | The credential boundary is recorded in [future integrations](ARCHITECTURE.md#future-integrations). No account integrations ship in this pilot. |

The notes consolidate the parts relevant to a single-operator Mac. The original plugin, fallback modes, private account examples, old command recipes, cached verdicts, credentials, transcripts and VM state stay outside the distribution. The research tree is optional after this import.

## Keeping this current

The [source manifest](SOURCES.sha256) records the upstream files reviewed, including the reference DCAP bundle. To detect later changes, run the following from the Cell root with a separate research checkout. Set `research` to that checkout if it lives elsewhere.

```sh
research=../../lab/sandboxing-research
manifest="$PWD/docs/research/SOURCES.sha256"
(cd "$research" && shasum -a 256 -c "$manifest")
```

A mismatch calls for a review. Compare the changed section or source against the linked Cell component, update the local notes and tests, then refresh only the reviewed hashes. Check for newly added source files separately. Never copy the entire plugin directory into a guest or replace policy pins with measurements from a sample report.

For changes originating in Cell, update the linked note with the implementation and run the [local verification commands](../../README.md#verification). The model build check compares both generated bundles with a clean rebuild. The hash manifest tracks research revisions independently of the generated Cell code.

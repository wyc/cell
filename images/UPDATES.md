# Maintaining Purple and Folio

**Proposed policy.** Automate discovery and testing. Keep installation and the choice to move a workspace to a new version explicit. Never run package upgrades inside an active cell.

When promoting a new default worker, update the image digest in `images/folio/cell.toml` or `images/purple/cell.toml` alongside the registry. The installer copies these recipes into the signed runtime. Verify the selected digest with `cell template inspect NAME` after installation. Existing cells keep their saved digest.

## Current commands

Run from the repository root. These checks leave the image registry and existing cells unchanged.

| Task | Command |
| --- | --- |
| Check Purple's Ubuntu packages, release artifacts and Rust channels | `make check-updates` |
| Generate and compare Folio's candidate lock | [Folio update instructions](folio/README.md#verify-and-update) |
| Test both recipes offline | `make test-workbench test-folio` |
| See installed image versions and the image a cell uses | `cell --version --json` and `cell inspect NAME` |

The [CI workflow](../.github/workflows/workbench.yml) runs offline tests on selected pull requests. Manual reproduction covers Purple. No scheduled refresh runs today. The default [Folio build](../scripts/build-folio) registers a local pin after testing. Use its individual flags for candidate builds that must leave the registry untouched.

## Implementation order

1. **Share one Ubuntu core lock.** Move the common pins into `images/base/` and prove the refactor reproduces the prior core digests on both architectures. Today Folio copies Purple's core when regenerating its lock. Compare all signed Noble, updates and security candidates using Debian version ordering. Folio currently keeps the last record it reads. Test newer security builds, epochs, revisions, missing architectures, unexpected downgrades and changed hashes at the same version.
2. **Extend `make check-updates` to both families.** Print a short summary and save a machine-readable report with the metadata date, source, architecture, old and candidate versions, hashes, download size and affected images. Report incomplete checks separately from no changes. Write candidate locks outside the active recipes. Review additions, removals, licenses, origin changes and new dependencies.
3. **Give both images the same release tests.** Fetch only missing verified inputs. Rebuild twice offline and compare OCI index digests, validate inventories and compare SBOMs. Test each architecture on a matching native runner. Report untested platforms explicitly. Require both native results before calling a release validated on both platforms.
4. **Publish and retain by digest.** After review, register the new family version, record the changes and test results, and keep the verified archives and OCI layouts for the current and previous releases plus every digest still in use. Keep large artifacts outside Git. A digest alone cannot restore a deleted image if an upstream archive disappears.

## Cadence once implemented

| When | Action |
| --- | --- |
| Daily | Check security advisories against both inventories. Refresh separately dated offline scanner databases. Report stale or missing data. |
| Weekly | Produce one combined update report. Build only affected images. A shared core change triggers both. |
| Monthly | Review routine upgrades together, including a dated Rust nightly, document converters, OCR data, fonts and chart libraries. Skip releases with no accepted changes. |
| Urgent fix | Run the affected release tests immediately and flag affected installed versions. Hold use of affected images for sensitive work until reviewed. |

Purple should compile a fixture on stable and nightly and exercise its offline tools. Folio should check PDF text and OCR, DOCX and EPUB locations, Traditional Chinese typesetting, font coverage and chart rendering. Both should verify the isolated worker and workspace teardown with synthetic data.

## Rollout and rollback

Follow the [Purple](purple/BUILD.md#review-an-update) or [Folio](folio/README.md#build-a-pilot) guide. Review the registry change, install between sessions, and create a fresh pilot such as `purple2` or `folio2`. Compare its digest and output with the old cell on the same synthetic input. Keep the previous cell stopped and available during evaluation. If acceptance fails, return to the previous cell when safe. Work and chat created in the new pilot stay there.

Treat VM provisioning, the launcher and model policy as separate updates. Switching cells rolls back the worker only. Never copy credentials or private collections into CI.

After acceptance, [load the new worker](../docs/MANAGEMENT.md) and run `cell system upgrade NAME` on a stopped cell. Test with `cell test egress NAME` before resuming it. Keep the previous pin and cache for `cell image rollback NAME`. A worker rollback preserves saved work and chat.

# Cell 4.32.0-rc.2

## RC2 results

On December 27, 2026, both hosts passed their respective checks. Each result applies to the runtime and host tested. Repeat the relevant checks after changing the runtime, base, worker images or local policy.

| Platform | Runtime SHA-256 prefix | Result |
| --- | --- | --- |
| macOS arm64, Lima VZ | `768fcbdadd9a` | **Qualified**. All 63 checks passed, including 924 unit tests, 24 development steps, two verified NEAR turns and a final installation check. |
| Ubuntu 24.04 x86_64, KVM | `ead45daccc7c` | **Development passed**. The KVM checks and 21 development steps passed in 7 min 28 s. Linux inference was outside this run. |

The Mac installation included a site-specific `templates/services.local.json`. Removing just that entry from its runtime file manifest reproduces the Linux digest. The file is intentionally ignored by Git. A clean checkout has the shared catalog. Use `cell --version --json` to identify your installation. The full Mac gate has not been repeated without the local catalog.

Both runs checked recovery after a forced Cell stop. Power loss, host storage failure and provider outages during long-running sessions need separate validation. The [Linux development gate](#linux-development-gate) is independent of macOS qualification. Local Qwen has its [own validation procedure](LOCAL.md#native-x86_64-validation).

## Run the checks

Run qualification from this checkout as your usual operator account. To check just the offline portion, run the following command.

```sh
./scripts/qualify-release
```

The default uses local fixtures, loopback and Unix sockets. It needs the installed Cell Python environment or `CELL_TEST_PYTHON`, Node 22 or newer, installed model build dependencies, local OpenCode and permission to use the macOS sandbox. The synthetic renderer test needs Pillow and Poppler. If the Cell venv omits Pillow, the script tries Python 3.14 or its own interpreter for that test. Missing coverage blocks live qualification.

For a full macOS pilot run, exit sessions and stop standby VMs first. Leave `acme` stopped and keep the checkout unchanged until the report finishes. On a standard pilot installation, run the following commands. Only the installer needs sudo. The final check uses **two billable NEAR turns**.

```sh
sudo ./setup-host.sh &&
  ./scripts/qualify-release --vm --development --inference --report "rc2-$(date +%Y%m%d-%H%M%S).json"
```

The development checks require ORAS on the operator host, Git, a [service-enabled base](DEVELOPMENT.md#optional-oci-services) and cached Purple and Folio workers. The operator fetches public pinned npm, crates.io and OCI artifacts. A base refresh can invalidate prepared templates. Check their bindings below before qualification.

Omit `--inference` to skip billing, or use just `--vm` to omit the new public package and service downloads as well. Both partial runs leave `qualified` false. A requested development check must pass before paid inference.

### Linux development gate

Run `./scripts/qualify-release --linux-development --report rc2-linux.json` on a matching installed Linux checkout with ORAS, Git, KVM and a service-enabled base. It checks the runtime identity before and after the pilot, runs the doctor and VM tests, and exercises npm, previews, project continuity and OCI services. It requires neither a model nor Purple. Its report has scope `linux-development`. Check `checks["linux.development"].status`. This separate check always leaves macOS release qualification false.

On an existing Ubuntu 24.04 host, `./scripts/linux-development --replace-base` first reinstalls the checkout and replaces the shared base. Keep cells stopped. Use `--reuse-base` for another check without installation or a base change. Both choices build ORAS in temporary operator storage if missing, with Ubuntu's Go packages as a bootstrap if needed. The helper deletes temporary build tools on exit and keeps a timestamped JSON report.

If a VM check fails, look at `checks["linux.development"].reason`. The stage names `network`, `privacy` and `interrupt` identify the three successive guests. For example, `linux_vm_network_startup_failed` means the first guest failed before the startup checks completed. A host listener connection and a confirmed relay challenge reaching the host have separate failure reasons. Run `cell test vm` to see the synthetic checks directly. A standalone pass does not complete the development gate.

The development pilot creates saved data with the `data` network profile and resumes it using an explicit [Compose file](NETWORK-PROFILES.md#select-services-from-compose). Both plans must select PostgreSQL before Redis and grant no live HTTPS reads. Reinstall this checkout before testing so the operator has the pinned PyYAML 6.0.3 parser.

The pilot checks empty incognito databases in both startup orders. It waits for readiness in a third private VM, forces a stop and checks that a fresh worker has neither service listening. The report records these stages as `services_redis_first`, `services_postgres_first`, `service_interrupt_ready`, `service_interrupt` and `services_and_separation`.

The disk recovery test starts with `volume_create`. A later normal run updates both databases and waits for acknowledgement (`volume_committed`) before forcing a stop (`volume_interrupt`). A replacement VM must recover the **updated** Redis value and PostgreSQL row, the worker cache marker and the file in `/data` (`volume_resume`). The pilot also checks shutdown and deletes its own generation.

### What gets tested

- **First launch** runs offline. The operator accepts `cell run reading -t folio --exec true` with no existing project. A temporary service directory and simulated Lima inventory exercise project creation. The test reopens `reading` without `-t` or `-w` and checks the same generation and workspace ID. This test stops before guest execution.
- **VM** requires a prepared base, both cached worker families and an operator account with access to Cell. Check `cell image ls` first. Use an unsigned pilot installation for the prepared worker tests. Signed installations intentionally disallow those templates. Do not remove a signature to run the tests.
- **Live projects** use `cell new --print-generation` so the script can identify exactly which pilots to erase. It creates three one-day pilots, prepares matching stopped worker templates and tests normal exit, interruption, host network controls, isolation, standby shutdown and cleanup. Folio also gets a temporary read-only directory containing a synthetic fixture under the operator's home. Its path may appear in host logs.
- **Continuity** uses the project name alone. The base worker saves a file on exit code 23. An incognito run writes a different value at the same path. A normal run must restore the original bytes.
- **Export** runs on all three pilots. The script opens each existing pilot with `cell run NAME -t TEMPLATE --exec …` using `acme` for the base, `folio` for documents and `purple` for development. Each writes one synthetic 17-byte report. The check compares the encrypted archive metadata to the completed session and requires zero links, audit records or trace records. It then checks `cell export NAME report.md DEST` using the latest outbox and `cell export NAME --session ID DEST` for the complete tree. Both write into a temporary directory. Wrong bytes, unexpected files or incorrect permissions fail the check. Only these synthetic exports use `--yes`. Interactive browsing still needs a terminal.
- Qualification captures each new generation while Cell holds the creation lock. On exit from the VM checks it automatically erases those generations without an archive, including after a failed check. Shared templates and cached images remain. A missing generation, busy pilot or failed erase blocks qualification and paid inference. Check stderr for names that need review. A hard kill or power loss can leave pilots behind. Expiration alone does not remove them.
- **Development** checks the staging site's TLS hostname, fixed GET and POST responses, 404 misses, delayed outage and local counters in an incognito worker. It also checks a denied cross-origin request, a disconnected browser, preview closure, two independent offline builds per package manager, and the saved project and patch. It runs the private separation and persistent recovery checks described above. The Mac run adds Cargo preparation, two offline builds and removal of the temporary Purple project. Qualification requires the complete ordered report including pilot deletion. It retains only fixed check names. The offline suite also simulates more than a day of renewals, transient provider failures, encrypted autosaves and interrupted chat recovery. This is a simulated clock, not an actual day of uptime.
- **Inference readiness** checks `cell inspect acme --json` after offline and installation checks, before creating pilots. If Acme is busy the suite stops there. It checks again immediately before inference. If Acme became busy during the pilots, an interactive terminal lets you exit that session normally and press Return to recheck. Enter `q` to finish without billing. Noninteractive runs report `acme_busy` and exit unsuccessfully. The qualifier never stops Acme or retries a submitted inference request.
- **Inference** additionally uses the existing stopped Acme cell and its approved NEAR 1214 route for two billable synthetic turns, JSON and streaming. This check requires a matching install and successful VM checks, including timing targets. It uses no saved conversation or mounted documents. It never changes approvals.

### Reading the result

Look for `Qualified` and `"qualified": true`. If the result is incomplete, check the first failed or unverified entry. For example, `requires_vm_pass` means the inference test did not run.

On a standard Mac install with existing templates, check the release pilots' cache settings without starting a VM or loading any project. From a reviewed checkout, run the following diagnostic.

```sh
sudo -u cell /opt/cell/venv/bin/python -IB - < scripts/check-template-metadata
```

If both lines say `matches release pilot` and `True`, keep the templates. A similarly named project may use a different installation slot or resource limits. Its own `cell image prepare NAME` result only describes compatibility with that project. Missing templates are prepared during qualification.

| Report reason | Next step |
| --- | --- |
| `template_storage_changed`, `template_marker_invalid` or `template_volume_mismatch` | Leave the template stopped. Check the storage and marker before attempting removal. A uniform device renumbering after reboot is handled automatically. |
| `template_binding_mismatch` | Compare the worker image, resources and base with the prepared template. See [template management](MANAGEMENT.md) before replacing a shared template. |
| `template_running`, `template_unfinished` or `template_prepare_failed` | Run `cell image prepare NAME` on a stopped cell of the same family for the specific error. |
| `linux_doctor_failed` or `linux_vm_*_failed` | On the Linux host, run `cell system doctor && cell test vm` to see the synthetic diagnostic. Check the last completed phase before rebuilding anything. |
| `development_*_failed` | The named check is the first missing pilot result. Check ORAS and the service base, then run the [development pilot](NETWORK-PROFILES.md) directly to see the tool output. |
| `normal_warm_failed` or `forced_warm_failed` | The standby boot failed before the corresponding stop command ran. Check `cell system warm NAME` on an idle test cell. |
| `normal_stop_failed` or `forced_stop_failed` | Check the pilot cleanup and erase results. Reproduce on a disposable standby with `cell stop NAME` or `cell stop NAME --force` respectively. |
| `acme_busy` | Run `cell inspect acme`. Exit active work normally. If there is only a standby, cancel it with `cell stop acme`. |
| `acme_inspect_failed` or `acme_status_invalid` | Confirm `cell inspect acme --json` works with the installed launcher. |
| `acme_resize_pending` | Finish the pending resource change before testing. |
| `recording_policy_unconfirmed` | Check the local sudo policy. The probe requires confirmation that I/O recording is off. |
| `inference_setup_failed` or `inference_before_boot_failed` | Check the model route, approval and credential setup before boot. |
| `inference_run_failed` or `inference_cleanup_failed` | Check `cell inspect acme` before retrying. The provider may already have processed a request. |

For an isolated diagnostic, `cell test inference acme --model 1214` uses up to two billable turns. A standalone pass does not qualify a release.

JSON goes to stdout. `--report PATH` also creates a new mode 0600 file and refuses to overwrite an existing path. The report contains fixed check names, reasons, platform, version, runtime digest, timestamp, counts and timings. Child logs, prompts, paths and pilot identifiers are excluded. Run `bash scripts/check-release.sh` in a trusted terminal for verbose offline diagnostics.

A requested failure or unverified prerequisite exits nonzero. Skipped checks are outside the requested scope. **Only a complete pass sets `qualified` to true.** Synthetic marker scans cover the tested files. They cannot establish physical erasure or provider retention.

Keep the checkout and installation unchanged during the run. An initial mismatch reports `installed_runtime_mismatch`. Later checks distinguish a changed launcher installation (`installed_runtime_changed`) from edits to the runtime in the checkout (`checkout_changed`). Reinstall the reviewed code and rerun with a new report path after either change.

## Timing criteria

Use `--samples N` for 3 to 30 cold and warm pairs per family. The default is three. The report uses nearest-rank p50 and p95. With three samples p95 is the slowest observation. Record more samples before drawing conclusions about typical performance.

| Measurement | p95 ceiling |
| --- | ---: |
| Cold base to first worker output | 12 s |
| Cold Folio or Purple using a prepared template | 20 s |
| Prebooted worker to first output | 2 s |
| First output to process exit for a tiny incognito command | 3 s |
| Inspect a ready standby | 500 ms |

These timings include launcher overhead. Warm timing excludes preparing the VM. The worker must echo the synthetic input exactly, confirm the expected boot path and report cleanup. Standby inspection must confirm the guest version and module lock. Model latency is separate.

Each performance check includes `cold_start` samples. Boot and SSH and guest check times come from the launcher, rounded to 100 ms. Workbench time is included in guest checks. The first-output timer also includes cloning and staging. For a prepared worker, `verification: boot` means tree hashing overlapped boot. If you see `after_ssh`, [refresh the stopped template](MANAGEMENT.md#prepared-worker-templates-on-macos) to enable early verification. The same pinned tree digest is required on either path.

The separate [service startup benchmark](DEVELOPMENT.md#prepare-a-set-of-service-images-on-macos) includes a disk and running containers. One four-service Mac run measured 12.693 s cold and 5.175 s warm to first worker output. Image reuse and cleanup passed. The warm sample missed the 5 s benchmark target by 175 ms. These are single observations outside the release timing gate.

## Install and roll back

1. Keep the previous reviewed checkout, its runtime manifest, worker pins, cached layers and any signed approvals. Record `cell --version --json` before changing the installation. Review `./scripts/plan-upgrade folio` for an existing Folio installation. Follow the [backup and restore drill](OPERATIONS.md#recovery-drill) for important workspaces.
2. Exit sessions and stop standby VMs. For a standard pilot, run `sudo ./setup-host.sh` from the reviewed checkout and check `cell --version --json`. Use the original installation options for custom paths and accounts. The installer checks known templates before copying code, removes retired regular files named `egress.py` and `sniproxy.conf`, and compares source and installed fingerprints. Unknown templates require operator review. A failed install can leave mixed files. Keep sessions closed until a complete reinstall passes.
3. Run qualification. A worker selection change is separate from installing the launcher. Keep older images available for [worker rollback](MANAGEMENT.md#change-a-worker-without-moving-saved-work).
4. To revert the launcher, stop sessions, reinstall from the previous reviewed checkout using its original options and compare the resulting fingerprint with the saved manifest. Check the guest and workspace recovery status before resuming. A launcher downgrade does not undo writes to a workspace. RC1 keeps storage schema 3.
5. For signed deployments stage a separate installation and follow [base approval](OPERATIONS.md#base-approval). Keep the prior installation and its matching signatures available until acceptance.

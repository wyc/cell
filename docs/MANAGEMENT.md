# Managing Cell images and resources

Run these commands from the Cell repository with the launcher installed from this checkout. Exit sessions normally and stop standby VMs before updating the launcher. Installation preserves existing cell settings.

## Start from a template

A template chooses the worker image, model, resource limits and initial lifetime. An image supplies the worker's tools. Run `cell template ls` to see which tools are cached or `cell template inspect folio` to check the exact image and defaults. Both support `--json` and work without booting a VM.

| First normal run | Tools | Resume |
| --- | --- | --- |
| `cell run personal -t acme` | Base | `cell run personal` |
| `cell run reading -t folio` | Documents and publishing | `cell run reading` |
| `cell run development -t purple` | Development and analysis | `cell run development` |

Folio and Purple need a prepared base and the matching worker layers. See the [load steps](#reuse-a-local-build) below. Acme can build the base on first use on a connected Mac. The built-in templates use NEAR 1214 on macOS and Linux. For staged Qwen, add `--local-only` on first use. Local inference requires a prepared base.

Each new name gets its own saved files and chat history. `cell run reading` and `cell run folio -w reading` access different saved work. Repeat `-t` to require the same image, model and resources. This check leaves the expiry date unchanged. To use custom settings, create the cell with `cell new` first. Use `--incognito` on an existing cell only.

## Reuse a local build

```sh
sudo ./setup-host.sh
cell image ls
cell image load .folio-build
cell image verify folio
cell new folio --image folio --model 1214
cell test egress folio
```

Use a new name. Run `cell image build` once if the base is missing. Substitute `.purple-build` and `purple` for development tools. If your worker is already cached, skip the load. Run `cell run folio` when the offline check passes. Workers support regular pilot installations and [signed releases](OPERATIONS.md#worker-approval). Dedicated installations exclude workers. Choose an approved NEAR route or staged local Qwen. For Qwen, replace `--model 1214` with `--offline`.

The VM always starts from Cell's prepared Ubuntu base. The OCI image supplies read-only tools to the command worker. Acme is an example of a cell using the base tools. An image never supplies the VM, agent controller or launcher.

- `cell image ls` lists installed pins and checks for a regular native cache file of the expected length. Use `--json` for digests and native byte counts. Use `cell image verify IMAGE` to rehash the cache.
- `cell image load DIRECTORY` accepts an OCI layout or a Cell build directory containing `latest.json`. The operator reads the files. The service checks every native layer against the installed pins before publishing the cache. Extraction happens inside the guest and the tool tree is measured before use.
- `cell image pull folio --from REGISTRY/OWNER/REPOSITORY` uses the operator's [ORAS CLI](https://oras.land/docs/commands/oras_blob_fetch/) and registry login to fetch the exact registered native layer blobs over HTTPS. Supply a trusted repository that already hosts these blobs. No registry is configured or published by Cell. Tags, arbitrary image entrypoints and unregistered digests are unsupported.
- The short name `folio` selects the highest numeric version in the installed registry. Use `folio:0.1.0` or an exact `sha256:…` index to select a specific release. An uncached release fails explicitly. Updating the registry alone never moves an existing cell.

`cell image pull` sends progress to stderr. While a layer downloads, the terminal shows bytes, percentage and elapsed time. A wait before the first byte is labeled “Waiting for registry”. Redirected logs get occasional plain lines instead of screen updates. Service pulls also report how many layers came from the workspace cache and how many bytes were downloaded, including metadata. Wait for the final success message before launching the cell.

## Share a creation recipe

```sh
cell new folio --config images/folio/cell.toml --dry-run
cell new folio --config images/folio/cell.toml
cell config export folio > folio.toml
cell new second --config folio.toml
```

Preview shows the resolved selection and cache state. Creation checks host policy, VM availability and the prepared base. Read recipes before using them, especially the model route. A hosted model can receive sensitive data. Choose individual flags or a single recipe. Files must be regular UTF-8 TOML files up to 16 KiB. The only accepted keys are `image`, `model`, `cpus`, `memory`, `disk`, `scratch` and `days` (1 to 365). Recipes cannot run commands, mount paths, grant network access or supply keys.

`cell config export` emits the worker digest or `base`, the model and configured limits. It excludes names, keys, endpoint settings, policy, expiration, files and conversations. New cells have independent workspaces and a new lifetime, 30 days by default. Reproduction still depends on the destination's installed base and model policy.

## Resize a stopped cell

```sh
cell config set folio --cpus 6 --memory 12GiB --disk 96GiB --scratch 4GiB
cell inspect folio
cell test egress folio
```

All four options also work with `cell new`. Omitted resize options keep their current values. End active work normally first. Use `cell stop NAME` for an idle standby.

| Setting | Default | Limits |
| --- | --- | --- |
| CPUs | 4 | 1 to 128, within the host CPU count |
| Memory | 8 GiB | 4 to 1024 GiB, below physical host RAM |
| Virtual disk | 64 GiB | 64 to 4096 GiB, grow only |
| Workspace scratch | 2 GiB | At least 1 GiB, at most half of VM RAM |

Sizes are whole GiB. Scratch is a limit on the guest RAM filesystem used for staging and working files. It uses part of guest RAM. Separate input, export, saved workspace and request quotas still apply. Sizing checks do not reserve host capacity for concurrent cells or local inference.

Cell edits the stopped VM with automatic start disabled, reads back Lima's CPU, memory and disk settings, then saves the configuration. The guest checks the selected tmpfs limit and no-swap options. Future disposable clones inherit the limits. Lima settings describe virtual capacity. Filesystem growth and available space depend on the guest. If interrupted, repeat `cell config set NAME` without options to finish the pending edit. If Lima rejected the edit, `cell config set NAME --cancel` clears the pending change only after confirming the saved CPU, RAM and disk settings still match. Session launch is blocked until reconciliation succeeds.

## Change a worker without moving saved work

Before installation, run `./scripts/plan-upgrade folio` from the reviewed checkout. It compares the installed version, runtime, provisioning recipe, guest startup checks and selected worker. Older launchers may lack the recipe digest. The comparison reports that field as unknown. It checks registry and cache inventory only. Add `--image FAMILY:VERSION` to plan a specific selection or `--json` for automation.

After installing the reviewed release, run `cell system upgrade folio --dry-run`. This checks VM state, base readiness, signed runtime policy where configured, target layers and the layers needed for rollback. A base build and launcher installation are separate operations. Base disk signature checks run before cloning. Inspect `problems` in JSON mode before applying. Keep the previous pin and cached layers. Exit sessions and stop standby VMs first.

```sh
cell system upgrade folio
cell test egress folio
```

The upgrade selects the newest installed pin for the current family. To switch explicitly, use `cell system upgrade folio --image purple:0.2.0` or `--image base`. Each successful change keeps one previous selection. Newly selected workers install into separate digest-specific directories on the next boot. Older trees remain on the disk and take space. Keep the old pins and cache.

```sh
cell image rollback folio --dry-run
cell image rollback folio
cell test egress folio
```

Rollback only changes the tool selection. It preserves later edits and chats. VM snapshots use the separate `cell system snapshot` and `cell system rollback` commands. Try unfamiliar builds on a new pilot first. A hash match identifies the selected bytes and does not establish software safety.

## Watch cells

Run `cell` or `cell ls` to print the list once. Open the dashboard in a terminal with `cell -i` or `cell --interactive`. The existing `cell system status --interactive` command also works. The dashboard shows host load, memory pressure or available memory, configured limits, startup phases and live gateway activity. Use arrows or `j` and `k` to select a cell. Enter inspects it. Press `r` to resume its default workspace, `u` for an upgrade plan, `g` for a cleanup preview or `q` to quit. Actions leave the dashboard and use the ordinary CLI. Neither preview applies changes. Session phases use kernel locks on an empty temporary file. A crash releases the lock.

`cell system status` shows all cells once. `cell system status --watch` refreshes the terminal every three seconds until Ctrl+C. `cell system status --json` includes the configured limits and Lima's advertised resources when available. Relay totals count model payload bytes. They exclude protocol overhead and other network traffic. The display uses live status sockets and VM metadata without reading conversations or provider keys.

## Prepared worker templates on macOS

Run `cell image prepare folio` or `cell image prepare purple` with the named cell stopped. The argument is the cell name. This needs a provisioned base and locally cached worker layers. The first preparation boots a clean guest without a mounted library, agent, workspace or model gateway. It verifies the installed worker, shuts down and publishes a stopped template. No memory stays allocated.

Matching launches clone the stopped template and repeat isolation and installed tree checks. The **Cloning a prepared Workbench** message indicates reuse. Compare **Workbench setup** and **VM ready** times on the same machine. Boot and SSH time still apply. Mounted runs always start a fresh guest.

macOS can assign a new filesystem device number after a reboot. Cell accepts a uniform change across the stopped template, base and ready marker on the Cell volume. It still checks file ownership, permissions, inode numbers, sizes and modification times. You can rerun `cell image prepare NAME` to confirm a match without clearing the template. A changed file or a mix of volumes still blocks reuse.

Templates built with 4.27 start the tree walk during guest startup. A systemd service makes the worker mount read-only, hashes its contents and places the result in guest RAM. Cell waits for the service, checks the verifier, current boot and mount identity, and compares the tree digest with the host pin before staging data. Look for **Workbench tree verified during this boot**. Check total VM time as well as the time after SSH, since some of the verification work now counts toward boot.

Older templates still work. To enable early verification, first confirm that the pinned layers are available with `cell image ls`. With Folio stopped, replace its shared stopped template and run an offline check. Substitute `purple` for the other worker.

```sh
cell image prepare folio --clear && cell image prepare folio
cell test egress folio
```

Templates are shared locally. The architecture, base files, image digest, installation slot and resource settings must match. A second worker configuration can have its own stopped template without evicting the original. [Service image preparation](DEVELOPMENT.md#prepare-a-set-of-service-images-on-macos) adds the exact pinned OCI set to the match. A missing match falls back to a compatible worker template or the ordinary base. Unexpected template storage changes stop startup. Storage metadata identifies the cache and detects changes, without providing signed image approval. Signed installations, dedicated cells and Linux hosts do not use stopped templates.

With an intact template, run `cell image prepare folio --clear` to remove the matching shared template. For a prepared service set, repeat the same `--compose` or `--service` selection when clearing it. Run `cell image prepare folio` again to prepare a replacement after an upgrade. Clearing leaves the layer cache, workspaces and original base intact.

If 4.16.0 reported `Template handoff failed`, use `cell image prepare folio --clear` with the same cell before preparing again. Cell recognizes the unfinished move by its private ownership marker and never uses that disk for a session.

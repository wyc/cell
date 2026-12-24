# Shared base

Cell prepares a private Ubuntu VM through [guest provisioning](../../templates/provision.sh) and checks it on startup. Run `cell image build` once on an installed host. A standard cell can also prepare it on first creation.

The [guest runner](../../templates/runner.py) isolates the controller and command worker. Purple and Folio supply read-only Linux tools to that worker. Neither needs a container daemon.

- [cell_oci.py](cell_oci.py) verifies package bytes, assembles deterministic layers and writes per-architecture inventories and CycloneDX files.
- [test-lima](test-lima) transfers verified native layers to a temporary Lima VM, runs the family's test under network isolation, then removes the VM.
- [pin.py](pin.py) compares an offline rebuild and registers the image, layer and file tree digests.
- [pilot.py](pilot.py) streams the native layers to a new named cell and runs a synthetic tool turn.

Use the [family build instructions](../README.md) from the repository root. Builds are unsigned by default. Signed installations require [worker approval](../../docs/OPERATIONS.md#worker-approval). Dedicated installations reject workers.

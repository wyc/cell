# Cell images

Choose a tool set independently of the model. A cell name identifies a working environment. Several cells can use the same image without sharing a workspace or chat.

Run `cell template ls` to see the installed recipes. Use `cell template inspect folio` to see the exact worker and settings. Once the worker layers are loaded, `cell run reading -t folio` creates and opens a cell. Resume with `cell run reading`.

| Directory | Purpose | Entry point from the repository root |
| --- | --- | --- |
| [Base](base/README.md) | Shared Ubuntu VM, controller and worker build helpers | `cell image build` |
| [Acme](acme/README.md) | Standard cell recipe using the base tools | `cell new acme` on a fresh installation |
| [Purple](purple/BUILD.md) | Development and code analysis worker | `./scripts/build-purple` |
| [Folio](folio/README.md) | Books, OCR, publishing, typography and charts | `./scripts/build-folio` |

Keep recipes, package locks, tests, documentation and the [reviewed image registry](../templates/workbench-images.json) under version control. The local build directories are ignored. Keep VM disks, credentials, approval policies, indexes of private documents and session data outside this repository.

Each worker version names one multi-architecture digest within its family. A new digest gets a new version. Existing cells keep their original pins. Test an update with a new pilot name before moving work over.

See the [maintenance plan](UPDATES.md) for current checks, proposed automation, release tests and rollback.

[Manage installed images](../docs/MANAGEMENT.md) with `cell image ls`, `cell new NAME --image IMAGE`, `cell system upgrade NAME` and `cell image rollback NAME`. Preview a portable recipe with `cell new example --config images/folio/cell.toml --dry-run`. The [Acme](acme/cell.toml), [Purple](purple/cell.toml) and [Folio](folio/cell.toml) recipes all use hosted NEAR 1214.

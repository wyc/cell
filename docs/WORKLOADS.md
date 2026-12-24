# Workload scope and resources

## What to borrow

| Platform | Workload and dependencies | Resource scope | Lesson for Cell |
| --- | --- | --- | --- |
| Fly.io | A [Machine](https://fly.io/docs/machines/overview/) boots an image. [Volumes](https://fly.io/docs/volumes/overview/) hold persistent data separately. | [CPU and memory](https://fly.io/docs/apps/scale-machine/) can vary by process group. | Size the VM independently of the tool image. Reuse one Purple image across differently sized cells. |
| Cloudflare Workers | [Wrangler bundles code](https://developers.cloudflare.com/workers/wrangler/bundling/). [Bindings](https://developers.cloudflare.com/workers/runtime-apis/bindings/) grant access to named resources. | [CPU time per invocation and memory per isolate](https://developers.cloudflare.com/workers/platform/limits/) are different budgets. | Make each input, output and provider explicit. Report CPU use, time spent waiting for inference and model request counts separately. |
| Cloudflare Sandbox | [Sessions](https://developers.cloudflare.com/sandbox/concepts/sessions/) in a sandbox share its filesystem. | The [container size](https://developers.cloudflare.com/containers/platform-details/limits/) bounds the workload. | Explain which state another chat can see. A fresh conversation in a saved workspace still sees the files. |

Cell currently defaults to 4 CPUs, 8 GiB RAM and 2 GiB scratch. An offline build needs the project's resolved dependencies for the guest platform as well as the tools in the image. Before launch, show input size, scratch capacity and space needed for a writable copy. Reserve room for build products and tool caches. Report the specific exhausted resource on failure.

## Usability findings

Local synthetic runs and code inspection identified three failure modes. Cell 4.5 addresses them as follows.

1. **Missing report.** Normal sessions save validated work and chat before report collection. An empty outbox blocks plaintext export without undoing that save.
2. **Generated files.** The worker directs pytest and Cargo caches and Cargo build output to disposable scratch. Other hidden files can still cause a work tree rejection. In that case, Cell attempts to preserve completed chat turns and keeps the old files. A real offline build followed by save and resume still needs a VM test.
3. **Ambiguous scope.** Repeating a run's input, workspace, chat or model selector now fails before file or credential access. Normal sessions identify the workspace before startup.

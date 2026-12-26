# Acme

Acme is a named instance of the [shared base](../base/README.md). This recipe records how to create a similar cell. It contains no live configuration or private state.

On a fresh installation, run these commands after [host setup](../../docs/GUIDE.md#first-cell-on-macos).

```sh
cell new acme --model near/deepseek-ai/DeepSeek-V4.1-Flash-1214-abliterated
cell test egress acme
cell run acme
```

If Acme already exists, use `cell inspect acme` or give the new cell a different name. For local inference, stage [Qwen](../../docs/LOCAL.md) and use `cell new personal --offline`.

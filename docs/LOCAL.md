# Single-node Qwen

The host runs a dedicated llama.cpp process per session. OpenCode still sees only `local/default` and the restricted chat endpoint. The command worker has no model socket, provider key or model selection control. There is no remote fallback. Existing NEAR cells keep their routing.

## Test before installation

On the Mac with the installed LM Studio Qwen3.8 27B Q4_K_M and llama.cpp 2.54.0 backend, run this as the ordinary operator from the checkout.

```sh
./scripts/test-local
```

For a different machine, pass the absolute paths of an approved Qwen GGUF and a compatible native llama-server binary. Use Python 3.12+ with cryptography and h11. The script selects the Cell virtual environment if present. Override it with `CELL_TEST_PYTHON`.

```sh
./scripts/test-local /models/Qwen.gguf /opt/llama/bin/llama-server
```

This stages temporary copies, tries a tool call with a simulated result, then exercises JSON and streaming through the authenticated gateway. It does not execute generated commands or boot a guest. Allow disk space for the model plus runtime. APFS cloning can reduce the extra storage. A cold start reads the model to check SHA-256.

## Installation scope

The existing system installer is an administrator operation that installs a service account, launcher, sudo rule and root-owned code. Review those changes before deployment. Its `--offline` option stages this Mac's installed model and checks its recorded SHA-256. The portable `--qwen GGUF SERVER` option stages the two explicit files and adjacent runtime libraries. The administrator must trust their provenance. Use a dedicated directory for the distribution, with dependencies either adjacent to the server or installed under the system library paths. The files in the installed model directory are readable by local users. For restricted weights, use an access-controlled host.

Cell records hashes of the staged files. The hashes detect changes after setup. They do not establish the original source or cover system libraries and drivers. A different engine or model requires separate review and a new installation or migration. The installer refuses to overwrite a different model. Model files remain separate from the NEAR administrator policy.

On a fresh host, package installation and `cell image build` require connectivity. Prepare the base once before disconnecting. Offline creation fails if the base is missing. It never starts an Ubuntu installation. A Mac with an existing verified base can reuse it.

## Run a pilot after installation

```sh
cell model ls --test
cell new pilotqwen --offline
cell model trust pilotqwen --live --json
cell test egress pilotqwen
cell test network pilotqwen
cell test privacy pilotqwen
printf '%s\n' 'Use workspace_shell to calculate 37 times 19. Report the result.' |
  cell run pilotqwen --incognito --prompt-stdin
```

Expect 703 from the last turn. Check `cell workspace recovery pilotqwen --json` after exit. While running, use `cell inspect pilotqwen` to check the backend, failures and quota. Use `cell run pilotqwen` for persistent work or `cell run pilotqwen --incognito` for disposable work. The model is fixed at creation. Selecting `--model local/qwen` is equivalent to `--offline`. The existing Mac default remains NEAR.

The local trust command checks the staged files and their match to the cell configuration. A normal session keeps encrypted traces and a host-signed audit. The `local` count in `cell data verify` describes those completions. The provider-verified count remains zero. Locked verification and private provider receipts are unavailable for this backend. Incognito retains no Cell receipts and discards the outbox unless explicitly saved. A failed or incomplete local request prevents private publication.

## Linux VM pilot

### Test the installed development stack

Run `./scripts/qualify-release --linux-development` from the matching checkout on a Linux KVM host with a service base, Git and ORAS. The [development gate](RELEASE.md#linux-development-gate) uses synthetic workspaces and public pinned downloads, with no provider or local model setup. The [native x86_64 development pilot](RELEASE.md#rc2-results) passed on Ubuntu 24.04, including forced-stop recovery of service data. Local Qwen and hosted inference require separate checks.

### Test from a Mac

Run this from the repository as your regular user. It requires Lima, Python 3, Apple Silicon with nested virtualization, internet access during provisioning and room for a second Ubuntu VM inside the first.

```sh
./scripts/test-linux-vm
```

For the [development pilot](DEVELOPMENT.md#optional-oci-services), run `./scripts/test-linux-vm --development` instead. It installs ORAS with Go in the disposable outer lab, prepares the example OCI images there and tests the editable project, patch, service connections and session cleanup. Ordinary labs skip Docker.

For the network pilot, run `./scripts/test-linux-vm --network`. It tests a temporary HTTPS endpoint with a synthetic token, builds the regular guest, checks offline replay, a simulated outage and local text preview, then installs a pinned public npm dependency twice in fresh workers. It also runs `cell test vm`. This lab does not install Purple or test Cargo.

The script creates a new Lima home under `/private/tmp` with a 6 CPU, 14 GiB Ubuntu lab and a 96 GiB sparse disk. It disables host directory mounts and SSH agent forwarding. It streams an explicit list of source files and bundled verifiers. Inspect that list with `./scripts/test-linux-vm --pack | tar -tf -`. It installs packages in the lab, checks the [Lima 2.2.1 release manifest](https://github.com/lima-vm/lima/releases/tag/v2.2.1) and archive, then installs Cell and runs the Linux checks below. No Mac Cell installation, model, policy or credential is needed.

The Mac wrapper displays and saves both output streams in a new owner-only file named `/private/tmp/cell-linux-lab-UID.XXXXXXXX` with a random suffix. It prints the path on startup. The log survives VM teardown for troubleshooting and may contain local paths, hostnames, package versions and test failures. Delete it when finished. This applies only to the synthetic lab. The source archive and normal Cell sessions do not go through the logger.

The lab runs the ARM64 path. Run a separate native pilot for x86_64. If the outer VM has no usable `/dev/kvm`, the test stops. Expect `PASS Linux lab and teardown.` only after the outer VM is deleted. Hard kills and power loss can leave the printed temporary Lima directory behind. The outer VM is disposable, so a new lab rebuilds its base each time.

The December 19, 2026 pilot passed on Ubuntu 24.04 ARM64 under Apple Silicon with nested KVM. It exercised the isolated launcher, private TLS catalog, guest relay and a synthetic OpenCode tool turn. A second turn confirmed tool writes before a forced stop. Neither scan found the synthetic markers in the stopped disk or other files checked. The script removed the clone and outer lab.

That pilot logged a fallback to public DNS addresses because Lima could not read the system resolver. The current Linux launcher supplies and verifies a private [loopback resolver configuration](NETWORK.md) before starting Lima. The guest uses its own local resolver. Verify network policy on the target host before using sensitive data.

### Test on a Linux host

For a first install on Ubuntu 24.04 with `/dev/kvm`, sign in as the intended Cell operator with sudo access. Run `./scripts/install-linux` from a trusted checkout. Alternatively, run this from the checkout on your Mac, replacing `myhost` with your SSH alias.

```sh
(
  set -eo pipefail
  umask 077
  mkdir -p .cell-logs
  log=$(mktemp .cell-logs/install-linux.XXXXXXXX)
  echo "Local log $log"
  (
    trap 'echo "Exit status $?"' EXIT
    ./scripts/test-linux-vm --pack | ssh -a myhost 'mkdir -m 700 cell-src && tar -C cell-src -xf -' &&
      ssh -at myhost 'stty -echo && cd cell-src && ./scripts/install-linux'
  ) 2>&1 | tee "$log"
)
```

Run this in the local checkout before connecting to the server. It creates a new private `~/cell-src` directory on the server and leaves it there for follow-up checks. The local log captures transfer diagnostics and installer output. The command records output only and disables remote terminal echo. Treat the log as private because programs can print hostnames, paths and other sensitive details. If the source is already transferred, omit the transfer line including its trailing `&&`.

Review the apt transaction. The installer checks Bubblewrap, installs checksum-verified Lima 2.2.1 in `/usr/local` if absent, then calls `sudo ./setup-host.sh`. This creates the Cell account, service directory, wrapper and sudo rule for the operator. By default it leaves AppArmor policy alone and stops if the namespace probe fails. An existing Cell account or installation requires separate review. Use `sudo ./setup-host.sh` for upgrades.

The installer runs the checks below, including an Ubuntu base build and disposable KVM test. It needs network access for provisioning. It does not configure inference or import any keys. If the checks fail after installation, rerun the failed step directly from the transferred directory.

#### If Lima repeatedly warns about a missing lima.yaml

An interrupted clone can leave a `cellp-…` directory without a VM configuration. Run `cell system gc` to preview cleanup. On Linux, the preview can identify unregistered partial clones by matching their ownership marker, directory identity and remaining files. Check every proposed action before running `cell system gc --apply`. It moves verified partial clones to a private archive, prints the new path and removes other confirmed abandoned clones. It leaves ambiguous entries alone. Check `cell ls` afterward. A quarantined disk still occupies space and may contain sensitive data.

#### If Bubblewrap cannot configure loopback

If `bwrap` reports `RTM_NEWADDR: Operation not permitted` on Ubuntu 24.04, run `./scripts/install-linux --review-bwrap` from the same source directory on the Linux host. This option requires a terminal, the Ubuntu user namespace restriction enabled and no profile already at the destination. It only offers a change after a failed probe.

Review the displayed Bubblewrap profile from the Ubuntu `apparmor-profiles` package. It applies to **all users of Bubblewrap on this machine**. Press Return to cancel or type `enable` to test it. The installer downloads the package without installing unrelated profiles. It loads the profile in add-only mode, retries the unprivileged probe and on success saves it at `/etc/apparmor.d/bwrap-userns-restrict`. The profile remains installed if a later Cell setup step fails. A failed probe or file conflict triggers an unload attempt. Check for cleanup errors if interrupted. The global namespace restriction stays enabled.

#### Manual installation and checks

Use Ubuntu 24.04 with a native x86_64 or aarch64 guest. Use [Lima with QEMU](https://lima-vm.io/docs/config/vmtype/qemu/), targeting version 2.2.1 of Lima. On Ubuntu install `qemu-system-x86 ovmf` for x86_64 or `qemu-system-arm qemu-efi-aarch64` for aarch64, plus `qemu-utils ipxe-qemu bubblewrap acl python3-venv ca-certificates curl openssh-client sudo`. The helper `scripts/linux-lab` is for a fresh disposable image only. It installs system packages and a Lima distribution.

```sh
sudo ./setup-host.sh
cell system doctor
cell system doctor --privacy
./scripts/check-linux
cell image build
cell test vm
```

Ubuntu 24.04 can deny Bubblewrap permission to configure loopback in an unprivileged network namespace. When that probe fails with the Ubuntu restriction enabled, the disposable lab loads the [packaged Bubblewrap profile](https://packages.ubuntu.com/noble-updates/all/apparmor-profiles/filelist) and repeats the probe. On a managed host the installer leaves AppArmor unchanged. Ask the administrator to review `/usr/share/apparmor/extra-profiles/bwrap-userns-restrict` from `apparmor-profiles` and enable it for Bubblewrap if appropriate. Keep the [Ubuntu user namespace restriction](https://documentation.ubuntu.com/release-notes/24.04/) enabled.

The service user must be able to create a VM through the [Linux KVM API](https://docs.kernel.org/virt/kvm/api.html). The doctor checks the QEMU accelerator list, KVM API version and creation of an empty VM handle. It also initializes the CPU and virtio network device in a paused QEMU process without a disk. The first `cell image build` downloads and provisions Ubuntu. Later runs reuse the verified base. The synthetic pilot clones it without registering a cell or requesting provider credentials. It checks the guest relay, exercises a tool turn, forces a stop during a second turn, scans changed files and the stopped VM disk for synthetic markers, and removes the clone. Expect `PASS Linux VM checks. Disposable clone removed.`

### Native x86_64 validation

On an installed x86_64 Linux host with KVM, a prepared base and staged local Qwen, run as the operator. Use an existing stopped offline pilot or create one once.

```sh
cell new pilotqwen --offline
./scripts/validate-linux pilotqwen > linux-pilot.json
```

The command checks the runtime identity, doctor, local model tool call, disposable KVM network and storage checks, forced interruption and worker teardown. It runs `cell test inference pilotqwen --local-only` with two synthetic prompts through the real local gateway, then checks for a stopped cell and unchanged runtime. Hosted models are refused. The interruption test uses a separate synthetic clone. Only exit status zero with `ok` true means all stages passed. The JSON contains stage timings and runtime identity without prompts or raw logs. A nested ARM64 test cannot substitute for this run.

### Linux sessions

Both Linux session modes use a fresh stopped clone of the prepared base. The launcher checks the host agent and QEMU network namespaces and the KVM command line before passing user data to the guest. Normal workloads restore encrypted checkpoints. The stopped named VM remains for legacy exports and management. A private launch never resumes a leftover clone. If the launcher dies, inspect it with `cell inspect NAME` and discard the abandoned clone with `cell stop NAME` once the session lock is free. The cleanup scan for the named VM cannot inspect a previously deleted private disk. Review host swap, crash dumps and backups independently. These checks do not establish physical erasure. Remote execution from a connected Mac remains on the [roadmap](../ROADMAP.md).

### Linux model setup

Linux defaults to hosted NEAR 1214. No Qwen installation is needed. Existing cells keep their saved model. For another [hosted model](PROVIDERS.md) use `cell new NAME --model PROVIDER/MODEL` after preparing the base.

For local inference, stage Qwen with `sudo ./setup-host.sh --qwen /models/Qwen.gguf /opt/llama/bin/llama-server` using a trusted Linux llama.cpp build. Check GPU access separately. Choose it with `cell new NAME --offline` or `cell run NAME -t acme --local-only`. Both commands require local Qwen and stop if it is unavailable.

#### NEAR on a Linux host

Creating a base cell and using `--shell` or `--exec` do not require Node on the host. For live DeepSeek 1214 verification and inference, the host service needs Node.js 24.22.1 or newer for dstack verification. The Node installation inside the guest cannot provide it. Check the service path on the default installation with `sudo -u cell env PATH=/opt/cell/bin:/usr/local/bin:/usr/bin:/bin node --version`.

If the service's Node is missing or too old, run `./scripts/install-linux-node` from the Linux checkout as the operator. It verifies the [Node 24.24.0 archive](https://nodejs.org/en/blog/release/v24.24.0), installs only Node under `/opt/cell/bin` and leaves system Node unchanged. It skips an existing Cell-specific Node. For a fresh host, `cell model trust --model 1214 --live` can check the verifier before entering a key. A verified but unapproved deployment exits with status 1 until you approve it during interactive launch.

Open an interactive shell on the Linux host without logging the terminal session. Set the default once per host. Skip `cell new` if the 1214 cell exists.

```sh
cell model auth near
cell new acme
cell model auth ls
cell run acme
```

Enter the shared key at the hidden prompt. Cell saves it as plaintext in `/opt/cell/keys/_near.provider.json` with mode `0600`. The first run asks you to review the verified deployment before approving it for this installation. Type `trust` only if you accept those measurements. Subsequent runs use the saved approval until the deployment changes.

Alternatively use `cell model auth near --opencode` if OpenCode on the Linux host has a saved NEAR key. Your Mac’s OpenCode settings do not transfer over SSH. Existing per-cell credentials retain priority. Use `cell model auth near --cell acme` for a dedicated key. See [shared NEAR credentials](GUIDE.md#shared-near-credentials).

As an ordinary user, `./scripts/check-linux` checks the Python adapters, separate Bubblewrap namespaces, broker channel and TLS catalog. Set `CELL_TEST_PYTHON` to a Python 3.12+ interpreter with cryptography if the service environment is absent.

The Linux launcher starts Lima and the gateway in separate Bubblewrap sandboxes, each with its own loopback network. The trusted launcher controls Lima through an inherited Unix socket. The gateway receives a TCP listener created in Lima’s namespace. It can accept guest connections without binding an ordinary host port. Ubuntu’s packaged profile can block a sandbox from starting a second Bubblewrap process, so neither sandbox has to spawn the other. Lima's [user-mode network](https://lima-vm.io/docs/config/network/user/) carries the guest relay to the isolated host loopback. Bubblewrap gives the inference process its own network namespace and exposes the per-session Unix socket. For hosted inference, a separate helper outside the namespace accepts requests over an inherited socket pair bound to one model and policy. Neither the helper nor its socket is needed for local inference. The Linux network test checks namespace interfaces and a working guest relay. The macOS test separately checks its two-port sandbox. Validate both host egress and guest isolation on the target hardware before sensitive use.

## Limits

- Text and `workspace_shell` only. The server uses one slot, 32,768 context tokens and up to 8,192 generated tokens. The gateway validates a complete answer before returning stream frames. Expect a delay before the first visible token.
- The model process exits on session teardown. The host, its administrators, kernel, GPU runtime and llama.cpp remain trusted. Logs, snapshots, crash collection, hibernation and swap need independent review. Run `cell system doctor --privacy` and review storage settings. There is no guarantee of physical erasure.
- The real Qwen model and temporary gateway were tested on macOS. The ARM64 and native x86_64 Linux VM pilots used synthetic responses. Linux GPU inference and live hosted inference from Linux still need separate validation.

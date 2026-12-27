"""Operator-side credential handoff. The service has no vault or OpenCode access."""

import hashlib
import getpass
import warnings
import hmac
import json
import os
from pathlib import Path
import re
import resource
import runpy
import select
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cell_prompt
from cell_cli import NEAR_DEFAULT, UsageError, failure, message


def export_near(executable):
    # Use the operator's profile, outside the current project. Never request
    # an unfiltered export or forward unrelated account metadata.
    env = {
        k: os.environ[k]
        for k in (
            "HOME",
            "PATH",
            "TMPDIR",
            "XDG_DATA_HOME",
            "XDG_CONFIG_HOME",
            "XDG_STATE_HOME",
            "OPENCODE_DB",
            "LANG",
        )
        if k in os.environ
    }
    try:
        result = subprocess.run(
            [executable, "auth", "export", "nearai"],
            cwd=Path.home(),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20,
        )
        if result.returncode or len(result.stdout) > 65536:
            return None
        entries = json.loads(result.stdout)
        if not isinstance(entries, list) or len(entries) != 1:
            return None
        entry = entries[0]
        if not isinstance(entry, dict) or any(
            k in entry and entry[k] != "nearai"
            for k in (
                "integration",
                "integrationID",
                "integrationId",
                "provider",
                "providerID",
                "providerId",
            )
        ):
            return None
        key = entry["value"]["key"]
        if (
            not isinstance(key, str)
            or not key
            or not key.isprintable()
            or key.strip() != key
        ):
            return None
        return json.dumps([{"value": {"key": key}}]).encode()
    except (OSError, subprocess.TimeoutExpired, KeyError, TypeError, ValueError):
        return None


def offer(service, name, executable, path):
    # This operation can check policy and ask for approval, but never boots a
    # guest. A guest exit code must never trigger credential handling.
    status = subprocess.run([*service, "open", name, "--check-credential"]).returncode
    if status != 78:
        if status:
            raise SystemExit(status)
        return
    answer = cell_prompt.ask(
        f"Use OpenCode's saved NEAR key for {name}? Billing is shared.\n"
        "Cell remembers this link for future runs, including incognito, and fetches the key at launch.\n"
        "Type y to link, press Return to save a separate key, or q to cancel."
    )
    if answer is None:
        raise SystemExit("Cancelled. No key linked.")
    answer = answer.strip().lower()
    if answer in ("q", "quit"):
        raise SystemExit("Cancelled. No key linked.")
    if answer not in ("y", "yes"):
        return
    return link_opencode(service, name, executable, path, first_run=True)


def check_recording():
    listing = subprocess.run(
        ["/usr/bin/sudo", "-n", "-l"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    if listing.returncode or re.search(
        rb"log_(input|output|stdin|stdout|stderr|ttyin|ttyout|subcmds)",
        listing.stdout,
        re.I,
    ):
        raise SystemExit(
            "Cannot confirm that sudo I/O recording is off. Refusing to handle private data."
        )
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def op(*args, payload=None):
    # Use the operator's desktop session, never a service account or Connect.
    executable = shutil.which("op", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin")
    if not executable:
        raise SystemExit("Install the 1Password CLI and enable desktop integration.")
    try:
        result = subprocess.run(
            [executable, *args, "--cache=false"],
            input=payload,
            stdin=subprocess.DEVNULL if payload is None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env={k: v for k, v in os.environ.items() if not k.startswith("OP_")},
            timeout=125,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise SystemExit("1Password unavailable. Check the desktop app.") from None
    if result.returncode:
        raise SystemExit(
            "1Password request failed. Check account, vault and desktop approval."
        )
    return result.stdout


def vault_key(account, ref):
    if not re.fullmatch(r"[a-zA-Z0-9]{26}", account) or not re.fullmatch(
        r"op://[a-zA-Z0-9]{26}/[a-zA-Z0-9]{26}/credential", ref
    ):
        raise SystemExit("Invalid 1Password reference.")
    raw = op("read", ref, "--account", account, "--no-newline")
    if (
        not 1 <= len(raw) <= 4096
        or raw.strip() != raw
        or not raw.isascii()
        or not raw.decode("ascii").isprintable()
    ):
        raise SystemExit("Invalid NEAR credential in 1Password.")
    return raw


def binding_path(launcher, name, provider="1password"):
    # Only the operator can choose a vault reference. A service response must
    # never cause an arbitrary lookup in the operator's 1Password account.
    installation = hashlib.sha256(launcher.encode()).hexdigest()[:16]
    return Path.home() / ".config" / "cell" / provider / installation / (name + ".json")


def prepare_vault(name, account, vault, executable, service):
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    payload = export_near(executable) if executable else None
    if not payload:
        raise SystemExit("Could not read OpenCode's saved NEAR key.")
    key = json.loads(payload)[0]["value"]["key"]
    if not key.isascii() or len(key) > 4096:
        raise SystemExit("Unsupported NEAR key format.")
    # Confirm the source before writing anything to the vault. The service
    # checks again under the cell lock after the read-back.
    status = subprocess.run(
        [*service, "credential", name, "--check-match"], input=key.encode() + b"\n"
    )
    if status.returncode:
        raise SystemExit(
            "Unable to confirm the saved Cell key. Close the session and check the key before retrying."
        )
    accounts = json.loads(op("account", "list", "--format=json"))
    matches = [
        a["account_uuid"]
        for a in accounts
        if account
        in (a["account_uuid"], a["url"], a["url"].removeprefix("https://").rstrip("/"))
    ]
    if len(matches) != 1:
        raise SystemExit("Choose one 1Password account by ID or sign-in address.")
    account = matches[0]
    flags = ["--account", account, "--format=json"]
    vaults = json.loads(op("vault", "list", *flags))
    ids = [v["id"] for v in vaults if vault in (v["id"], v["name"])]
    if len(ids) != 1:
        raise SystemExit("Choose one 1Password vault by name or ID.")
    vault = ids[0]
    title = "Cell NEAR - " + name
    flags += ["--vault", vault]
    items = json.loads(op("item", "list", *flags))
    matches = [i["id"] for i in items if i["title"] == title]
    if len(matches) > 1:
        raise SystemExit("Multiple matching 1Password items. Resolve duplicates first.")
    if matches:
        item = matches[0]
    else:
        template = dict(
            title=title,
            category="API_CREDENTIAL",
            fields=[
                dict(id="credential", type="CONCEALED", label="credential", value=key)
            ],
        )
        item = json.loads(
            op("item", "create", "-", *flags, payload=json.dumps(template).encode())
        )["id"]
    ref = f"op://{vault}/{item}/credential"
    verified = vault_key(account, ref)
    if not hmac.compare_digest(verified, key.encode()):
        raise SystemExit(
            "1Password and OpenCode keys differ. No existing item was overwritten."
        )
    return dict(account=account, reference=ref), verified


def save_binding(path, binding):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        json.dump(binding, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def read_binding(path, provider):
    if (
        not path.is_file()
        or path.is_symlink()
        or path.stat().st_uid != os.getuid()
        or path.stat().st_mode & 0o077
    ):
        if provider == "workspace":
            raise SystemExit("Restore the original owner-only workspace key binding.")
        raise SystemExit(
            f"Missing or unsafe {provider} binding. Repeat credential setup."
        )
    return json.loads(path.read_bytes())


def from_binding(path):
    data = read_binding(path, "1Password")
    return vault_key(data["account"], data["reference"])


def opencode_key(executable):
    if not executable or not os.path.isabs(executable):
        raise SystemExit("OpenCode is unavailable. Check its installation.")
    payload = export_near(executable)
    if not payload:
        raise SystemExit(
            "Could not load a single NEAR API key from OpenCode. Check OpenCode or choose a separate key."
        )
    key = json.loads(payload)[0]["value"]["key"]
    if not key.isascii() or len(key) > 4096:
        raise SystemExit("Unsupported NEAR key format.")
    return key.encode()


def link_opencode(service, name, executable, path, *, first_run=False):
    check_recording()
    key = opencode_key(executable)
    digest = hashlib.sha256(key).hexdigest()
    target = ["model", "auth", "near"] if name == NEAR_DEFAULT else ["credential", name]
    command = [*service, *target, "--opencode"]
    if first_run:
        # Do not rotate a binding installed by another operation during consent.
        command.append("--if-missing")
    result = subprocess.run(command, input=digest.encode() + b"\n")
    if result.returncode:
        raise SystemExit(result.returncode)
    save_binding(path, {"executable": executable, "fingerprint": digest})
    return key


def configure_opencode(service, name, executable, path):
    link_opencode(service, name, executable, path)
    # Re-read the operator binding and exercise the service's launch-time
    # fingerprint check without booting the VM or contacting the provider.
    checked = subprocess.run(
        [*service, "open", name, "--check-credential", "--key-input=pipe"],
        input=from_opencode(path, name) + b"\n",
    )
    if checked.returncode:
        raise SystemExit("OpenCode binding saved, but local verification failed.")
    print(
        f"Verified OpenCode's NEAR key for {name}. Billing is shared. Cell keeps only a fingerprint."
    )


def from_opencode(path, name):
    binding = read_binding(path, "OpenCode")
    key = opencode_key(binding["executable"])
    if not hmac.compare_digest(hashlib.sha256(key).hexdigest(), binding["fingerprint"]):
        target = "near" if name == NEAR_DEFAULT else f"near --cell {name}"
        raise SystemExit(
            f"OpenCode's NEAR key changed. Review it before running cell model auth {target} --opencode again."
        )
    return key


def default_auth(service, launcher, args):
    """Keep the default's operator binding outside every cell's namespace."""
    vault = binding_path(launcher, NEAR_DEFAULT)
    shared = binding_path(launcher, NEAR_DEFAULT, "opencode")
    if (os.path.lexists(vault) and not (args.onepassword or args.rebind)) or (
        os.path.lexists(shared) and not args.opencode
    ):
        raise SystemExit("A different NEAR default binding already exists.")
    if args.opencode:
        link_opencode(service, NEAR_DEFAULT, shutil.which("opencode"), shared)
        return
    check_recording()
    if args.rebind:
        key = from_binding(vault)
        result = subprocess.run(
            [*service, "model", "auth", "near", "--rebind"], input=key + b"\n"
        )
        if result.returncode:
            raise SystemExit(result.returncode)
        return
    if not args.onepassword:
        if not sys.stdin.isatty() or not sys.stderr.isatty():
            raise SystemExit("Set the shared NEAR key in a terminal.")
        return os.execv(service[0], [*service, "model", "auth", "near"])

    from cell_key_operator import choose

    accounts = json.loads(op("account", "list", "--format=json"))
    account = choose(
        "account",
        [
            (a["account_uuid"], a["url"], a["url"].removeprefix("https://").rstrip("/"))
            for a in accounts
        ],
        args.account,
    )[0]
    flags = ["--account", account, "--format=json"]
    vaults = json.loads(op("vault", "list", *flags))
    vault_id = choose("vault", [(v["id"], v["name"]) for v in vaults], args.vault)[0]
    items = json.loads(op("item", "list", "--vault", vault_id, *flags))
    item = choose(
        "API credential",
        [(i["id"], i["title"]) for i in items if i.get("category") == "API_CREDENTIAL"],
        None,
    )[0]
    ref = f"op://{vault_id}/{item}/credential"
    key = vault_key(account, ref)
    result = subprocess.run(
        [*service, "model", "auth", "near", "--onepassword"], input=key + b"\n"
    )
    if result.returncode:
        raise SystemExit(result.returncode)
    save_binding(vault, dict(account=account, reference=ref))


def handoff(service, argv, key, *, tty, workspace=None):
    # The key is a single bounded line before any piped prompt or bundle.
    args = argv.copy()
    args.insert(
        args.index("--") if "--" in args else len(args),
        "--key-input=" + ("tty" if tty else "pipe"),
    )
    if workspace:
        args.insert(0, "--workspace-pipe")
    with subprocess.Popen([*service, *args], stdin=subprocess.PIPE) as child:
        try:
            with child.stdin as stream:
                stream.write((workspace or b"") + key + b"\n")
                stream.flush()
                if not tty:
                    shutil.copyfileobj(sys.stdin.buffer, stream)
        except BrokenPipeError:
            pass
        return child.wait()


def confirm_unattested(args, rules):
    # Never treat a piped task, input bundle, or provider key as confirmation.
    from cell_key_operator import ask
    from cell_cli import project

    scope = args.policy.workspace or "incognito"
    message = (
        f"Unattested inference for {project(args.name, scope)}\n"
        f"Model     {rules['model']}\n"
        f"Endpoint  {rules['endpoint']}\n"
        "The provider can receive prompts, tool results and file contents.\n"
    )
    if args.policy.mode == "resume":
        message += "Recent saved messages may also be sent.\n"
    message += (
        "Cell cannot verify execution or retention. Allow this session only? [y/N]"
    )
    try:
        answer = ask(message)
    except (OSError, ValueError):
        raise SystemExit(
            "Unattested inference requires confirmation in a terminal."
        ) from None
    if answer.lower() not in ("y", "yes"):
        raise SystemExit("Cancelled. No inference request sent.")


def remote_handoff(cli, service, argv, args, report, workspace=None):
    if report["model"].startswith("tinfoil/"):
        raise SystemExit("Tinfoil is unavailable under the strict network policy.")
    if args.cmd == "credential":
        raise SystemExit("Use a launch-time API key for this provider.")
    if args.key_input:
        raise SystemExit("Reserved Cell launcher option.")
    if not args.allow_unattested or args.policy.receipts:
        raise SystemExit(
            "Unattested inference requires --allow-unattested and cannot issue NEAR receipts."
        )
    providers = cli["cell_providers"]
    rules = providers.policy(Path(service[-1]).parent.parent, report["model"])
    digest = cli["SHA"](cli["encode"](rules))
    if digest != report["digest"]:
        raise SystemExit("Remote provider mismatch.")
    check_recording()
    confirm_unattested(args, rules)
    variable = providers.api_variable(rules)
    key = os.environ.pop(variable, None)
    if key is None:
        if not sys.stderr.isatty():
            raise SystemExit(f"Supply {variable} for this session.")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                key = getpass.getpass(
                    f"{rules['model']} API key for this session (hidden): "
                )
        except (getpass.GetPassWarning, EOFError, OSError):
            raise SystemExit(f"Hidden input unavailable. Supply {variable}.") from None
    if (
        not key
        or len(key) > 4000
        or not key.isascii()
        or not key.isprintable()
        or " " in key
    ):
        raise SystemExit("Invalid provider key.")
    return handoff(
        service,
        argv,
        (cli["remote_consent"](args, digest) + " " + key).encode(),
        **({"workspace": workspace} if workspace else {}),
        tty=sys.stdin.isatty()
        and not args.bundle_stdin
        and not getattr(args, "prompt_stdin", False),
    )


def worker_handoff(service, args, workspace):
    """Only static options and mount specs cross sudo argv, never the program."""
    import cell_cli
    import cell_key_operator
    from cell_directory import snapshot

    argv = ["run", args.name]
    if args.cmd == "shell":
        argv.append("--shell")
    if args.keep_warm:
        argv.append("--keep-warm")
    if getattr(args, "volume", False):
        argv.append("--volume")
    if getattr(args, "temporary_services", False):
        argv.append("--temporary-services")
    if args.template:
        argv.extend(["--template", args.template])
    if args.incognito:
        argv.append("--incognito")
    elif args.workspace:
        argv.extend(["-w", args.workspace])
    if getattr(args, "network", None):
        argv.extend(["--network", args.network])
    if getattr(args, "network_trace", False):
        argv.append("--trace")
    if getattr(args, "preview", None) is not None:
        argv.extend(["--preview", str(args.preview)])
    for name in getattr(args, "services", None) or ():
        argv.extend(["--service", name])
    if getattr(args, "service_batches", None):
        argv.extend(["--service-batches", args.service_batches])
    for mount in args.mounts or ():
        argv.extend(["--mount", mount.spec])
    if args.cmd == "shell" and not args.input:
        return cell_key_operator.dispatch(service, argv, workspace)
    frames = []
    if args.cmd == "exec":
        argv.append("--worker-pipe")
    if args.input:
        if getattr(args, "cow", False):
            argv.append("--cow")
        argv.append("--directory-stdin")
        try:
            frames.append(snapshot(args.input, False))
        except OSError as exc:
            raise SystemExit(
                "cell: " + failure(exc, stage="Cannot read the input directory")
            ) from None
        print(
            ("Editable /project" if getattr(args, "cow", False) else "Read-only /input")
            + " includes hidden, ignored and sensitive files.",
            file=sys.stderr,
        )
    if args.cmd == "exec":
        # The worker consumes this final frame, then inherits the remaining stdin.
        frames.append(cell_cli.command_bytes(args.program))
    if workspace:
        argv.insert(0, "--workspace-pipe")
    with subprocess.Popen([*service, *argv], stdin=subprocess.PIPE) as child:
        try:
            with child.stdin as pipe:
                if workspace:
                    pipe.write(workspace)
                for data in frames:
                    pipe.write(len(data).to_bytes(4, "big"))
                    pipe.write(data)
                pipe.flush()
                if args.cmd == "exec" and not sys.stdin.isatty():
                    while child.poll() is None:
                        # A command such as "true" can exit with an upstream
                        # producer still holding the pipe open.
                        if not select.select([sys.stdin], [], [], 0.2)[0]:
                            continue
                        chunk = os.read(sys.stdin.fileno(), 65536)
                        if not chunk:
                            break
                        pipe.write(chunk)
                        pipe.flush()
        except BrokenPipeError:
            pass
        raise SystemExit(child.wait())


def main():
    user, launcher, *argv = sys.argv[1:]
    service = ["/usr/bin/sudo", "-n", "-u", user, "--", launcher]
    cli = runpy.run_path(str(Path(__file__).with_name("cell")))
    sys.argv[0] = "cell"
    args = cli["parse_cli"](argv.copy())
    if getattr(args, "compose", None) is not None or getattr(args, "plan", False):
        import cell_environment

        try:
            argv, args = cell_environment.operator(cli, argv, args)
        except ValueError as exc:
            raise SystemExit("cell: " + failure(exc)) from None
    if args.cmd == "auth-list":
        return os.execv(service[0], [*service, *argv])
    if args.cmd == "auth-default":
        return default_auth(service, launcher, args)
    if args.cmd in ("shell", "exec"):
        if args.worker_pipe or args.directory_stdin:
            raise SystemExit("Reserved Cell launcher option.")
        if args.cmd == "shell" and not all(os.isatty(fd) for fd in (0, 1, 2)):
            raise SystemExit("--shell requires a terminal. Use --exec for scripts.")
        check_recording()
    if args.cmd == "status" and args.interactive:
        import cell_dashboard

        try:
            selected = cell_dashboard.choose(service)
        except subprocess.TimeoutExpired:
            raise SystemExit("Cell status timed out. Run cell system doctor.") from None
        if not selected:
            return
        argv = selected
        args = cli["parse_cli"](argv.copy())
    if args.cmd == "chats" and args.view is not None:
        # Check the operator's real streams before sudo can allocate a PTY
        # and before requesting a workspace key, including locally held keys.
        cli["cell_transcript"].require_terminal()
        check_recording()
    if cli["cell_cli"].piped_prompt(argv, args):
        argv.append("--prompt-stdin")
        args = cli["parse_cli"](argv.copy())
    if getattr(args, "mounts", None):
        try:
            argv = cli["cell_mounts"].forward(argv, args.mounts)
        except ValueError as exc:
            raise SystemExit("cell: " + failure(exc)) from None
    if args.cmd == "new" and args.config:
        try:
            argv = ["new", args.name, *cli["cell_resources"].recipe(args.config)]
            if args.dry_run:
                argv.append("--dry-run")
            elif args.print_generation:
                argv.append("--print-generation")
        except (ValueError, OSError) as exc:
            raise SystemExit(
                "cell: " + failure(exc, stage="Cannot load recipe")
            ) from None
        args = cli["parse_cli"](argv.copy())
    if (
        args.cmd == "images"
        and args.action in ("load", "pull")
        and not getattr(args, "name", None)
    ):
        wb = cli["cell_workbench"]
        try:
            if args.action == "pull":
                return wb.pull(service, cli["TEMPLATES"], args.image, args.repository)
            index, image, blobs = wb.layout(cli["TEMPLATES"], args.directory)
            return wb.send_image(
                service, index, image, lambda digest: wb.regular_file(blobs / digest)
            )
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise SystemExit(
                "cell: " + failure(exc, stage="Cannot load image")
            ) from None
    if getattr(args, "test_inference", False):
        check_recording()
    if args.cmd == "trust" and (
        args.provider or args.rotate or args.add or args.retire is not None
    ):
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            raise SystemExit("Review NEAR changes in an interactive terminal.")
        helper = str(Path(launcher).with_name("cell_rotation.py"))
        if args.provider:
            return os.execv(
                "/usr/bin/sudo",
                ["/usr/bin/sudo", "--", helper, "--provider", args.provider],
            )
        route = ["--incognito"] if args.incognito else []
        if args.add:
            route.append("--add")
        elif args.retire is not None:
            route.extend(["--retire", str(args.retire)])
        os.execv("/usr/bin/sudo", ["/usr/bin/sudo", "--", helper, args.name, *route])
    if (
        args.cmd == "open"
        and argv[0] == "run"
        and not args.bundle_stdin
        and not cli["interactive_setup"]()
    ):
        print(
            "cell: An interactive session needs a terminal. Supply a task or use "
            "--prompt-stdin for a one-shot run, or --review with --input DIR.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    if args.cmd in ("open", "run") and args.input:
        from cell_directory import directory_session

        cli["validate_label"](args.name)
        try:
            raise SystemExit(directory_session(user, launcher, args))
        except ValueError as exc:
            raise SystemExit("cell: " + failure(exc)) from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise SystemExit(
                "cell: " + failure(exc, stage="Directory input failed")
            ) from None
    if args.cmd in ("open", "run", "shell", "exec", "credential"):
        cli["validate_label"](args.name)
        if getattr(args, "template", None) and args.policy.mode != "incognito":
            # Do not consume a piped task or mix setup messages into a result stream.
            create = [*service, "new", args.name, "--ensure-template", args.template]
            if args.local_only:
                create.append("--offline")
            result = subprocess.run(create, stdin=subprocess.DEVNULL, stdout=sys.stderr)
            if result.returncode:
                raise SystemExit(result.returncode)
    if args.cmd in ("open", "run", "credential"):
        path = binding_path(launcher, args.name)
        # Resolve the pinned route before consulting any saved NEAR binding.
        status = subprocess.run(
            [*service, "trust", args.name, "--json"], stdout=subprocess.PIPE
        )
        if status.returncode:
            raise SystemExit(status.returncode)
        report = json.loads(status.stdout)
        try:
            cli["check_launch_trust"](args, report["model"])
        except cli["ModelSetupError"] as exc:
            raise SystemExit("cell: " + message(str(exc))) from None
        if getattr(args, "test_inference", False) and (
            cli["cell_providers"].remote(report["model"])
            or (report["model"] == cli["cell_local"].MODEL) != args.local_only
        ):
            raise SystemExit("Use --local-only for local Qwen or choose a NEAR cell.")
        if getattr(args, "trial_model", None):
            if (
                cli["cell_providers"].remote(report["model"])
                or report["model"] == cli["cell_local"].MODEL
            ):
                raise SystemExit("Model trials require an existing NEAR cell.")
            target = subprocess.run(
                [*service, "trust", "--model", "near/" + args.trial_model, "--json"],
                stdout=subprocess.PIPE,
            )
            selected = {} if target.returncode else json.loads(target.stdout)
            if not (
                selected.get("deployments") or cli["cell_assurance"].follows(selected)
            ):
                raise SystemExit("A NEAR trial requires an approved deployment policy.")
    else:
        report = None

    import cell_key_operator
    from types import SimpleNamespace

    api = SimpleNamespace(
        op=op,
        vault_key=vault_key,
        read_binding=read_binding,
        save_binding=save_binding,
        check_recording=check_recording,
        binding_path=binding_path,
    )
    try:
        workspace = None
        if not (args.cmd == "deliveries" and getattr(args, "private", None)):
            workspace = cell_key_operator.prepare(api, service, launcher, args, argv)
    except (OSError, ValueError) as exc:
        raise SystemExit(
            "cell: " + failure(exc, stage="Workspace key setup failed")
        ) from None
    if args.cmd == "prepare-deps":
        check_recording()
        try:
            return cli["cell_replay"].operator(
                service, cli["TEMPLATES"], args, workspace
            )
        except (ValueError, OSError, EOFError, getpass.GetPassWarning) as exc:
            raise SystemExit(
                "cell: " + failure(exc, stage="Network preparation failed")
            ) from None
    if args.cmd == "images" and args.action == "pull" and args.name:
        try:
            return cli["cell_oci_cache"].operator(
                service, cli["TEMPLATES"], args, argv, workspace
            )
        except (ValueError, OSError, TimeoutError) as exc:
            raise SystemExit(
                "cell: " + failure(exc, stage="Service image preparation failed")
            ) from None
    if args.cmd == "deliveries":
        import cell_output

        try:
            check_recording()
            if args.action == "export":
                import cell_export

                return cell_export.operator(service, args, workspace)
            return cell_output.operator(service, args, workspace)
        except (OSError, ValueError) as exc:
            raise SystemExit("cell: " + failure(exc)) from None
    if args.cmd in ("shell", "exec"):
        try:
            return worker_handoff(service, args, workspace)
        except ValueError as exc:
            raise SystemExit("cell: " + failure(exc)) from None
    executable = shutil.which("opencode")
    if report is not None:
        if cli["cell_providers"].remote(report["model"]):
            raise SystemExit(
                remote_handoff(cli, service, argv, args, report, workspace)
            )
        if report["model"] == cli["cell_local"].MODEL:
            if args.cmd == "credential":
                raise SystemExit("Offline cells do not use credentials.")
            cell_key_operator.dispatch(service, argv, workspace)
        default = binding_path(launcher, args.name, "opencode")
        if args.cmd == "credential" and args.opencode:
            if os.path.lexists(path):
                raise SystemExit("A 1Password binding already exists. No change made.")
            return configure_opencode(service, args.name, executable, default)
        if args.cmd == "credential" and args.rebind:
            check_recording()
            key = from_binding(path)
            raise SystemExit(
                subprocess.run(
                    [*service, "credential", args.name, "--rebind"], input=key + b"\n"
                ).returncode
            )
        if args.cmd == "credential" and args.onepassword:
            check_recording()
            if args.account:
                binding, key = prepare_vault(
                    args.name, args.account, args.vault, executable, service
                )
            else:
                key = from_binding(path)
                binding = None
            status = subprocess.run(
                [*service, "credential", args.name, "--onepassword"], input=key + b"\n"
            ).returncode
            if status == 0 and binding:
                save_binding(path, binding)
            raise SystemExit(status)
        if args.cmd in ("open", "run"):
            if args.key_input:
                raise SystemExit("Reserved Cell launcher option.")
            binding_name = args.name
            inherited = report.get("credential_scope") == "default"
            if inherited:
                if os.path.lexists(path) or os.path.lexists(default):
                    raise SystemExit(
                        "Cell binding and service settings disagree. Check cell model auth ls."
                    )
                binding_name = NEAR_DEFAULT
                path = binding_path(launcher, binding_name)
                default = binding_path(launcher, binding_name, "opencode")
            vault, shared = os.path.lexists(path), os.path.lexists(default)
            if vault and shared:
                raise SystemExit(
                    "Conflicting credential bindings. Check the operator settings."
                )
            key = None
            if vault or shared:
                if not getattr(args, "test_inference", False):
                    check_recording()
                key = (
                    from_binding(path)
                    if vault
                    else from_opencode(default, binding_name)
                )
            elif (
                not inherited
                and args.cmd == "open"
                and not args.bundle_stdin
                and not args.check_credential
                and executable
                and os.path.isabs(executable)
                and sys.stdin.isatty()
                and sys.stderr.isatty()
            ):
                key = offer(service, args.name, executable, default)
            if key is not None:
                if getattr(args, "test_inference", False):
                    # No prompt follows the key. Never read the operator's stdin.
                    raise SystemExit(
                        subprocess.run(
                            [*service, *argv, "--key-input=pipe"], input=key + b"\n"
                        ).returncode
                    )
                raise SystemExit(
                    handoff(
                        service,
                        argv,
                        key,
                        workspace=workspace,
                        tty=sys.stdin.isatty()
                        and not args.bundle_stdin
                        and not getattr(args, "prompt_stdin", False),
                    )
                )
    cell_key_operator.dispatch(service, argv, workspace)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except UsageError as exc:
        print("cell: " + str(exc), file=sys.stderr)
        sys.exit(2)
    except (
        ValueError,
        OSError,
        KeyError,
        TypeError,
        EOFError,
        subprocess.SubprocessError,
    ) as exc:
        private = any(arg in ("--incognito", "--ephemeral") for arg in sys.argv)
        sys.exit("cell: " + failure(exc, private=private, stage="Launcher failed"))

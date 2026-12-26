"""Operator-owned workspace unlock bindings. Never follow a service-supplied path."""

import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import shutil
import subprocess
import sys

import cell_keys
import cell_prompt
from cell_labels import validate_label
from cell_cli import project, maintenance_target


def file_key(path, create=False):
    if not path.is_absolute() or path.parent.resolve(strict=True) != path.parent:
        raise ValueError("Choose an absolute key path without directory links")
    if create:
        key = secrets.token_bytes(32)
        with os.fdopen(
            os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),
            "wb",
        ) as f:
            f.write(key)
            f.flush()
            os.fsync(f.fileno())
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb"
    ) as f:
        st = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or st.st_uid != os.getuid()
            or st.st_mode & 0o077
        ):
            raise ValueError("Use an owner-only regular workspace key file")
        data = f.read(33)
    if len(data) != 32 or (create and not hmac.compare_digest(data, key)):
        raise ValueError("Invalid workspace key file")
    return data


def ask(question, **options):
    # Restore reads a binary backup on stdin. Never read a choice from it.
    if not sys.stderr.isatty():
        raise ValueError("Use a terminal or supply --account and --vault explicitly")
    if sys.stdin.isatty():
        answer = cell_prompt.ask(question, **options)
    else:
        with open("/dev/tty", "r") as tty:
            answer = cell_prompt.ask(question, source=tty, **options)
    if answer is None:
        raise SystemExit("Cancelled. No change made.")
    return answer.strip()


def choose(kind, choices, requested, preferred=None):
    if requested:
        matches = [entry for entry in choices if requested in entry]
        if len(matches) != 1:
            raise ValueError(f"Choose one 1Password {kind} with --{kind}")
        return matches[0]
    if not choices:
        raise ValueError(f"No available 1Password {kind}")
    if len(choices) == 1 and kind == "account":
        return choices[0]
    if not sys.stderr.isatty():
        raise ValueError(f"Choose a 1Password {kind} with --{kind}")
    print(f"Choose a 1Password {kind}", file=sys.stderr)
    default = None
    for i, entry in enumerate(choices, 1):
        if entry[0] == preferred:
            default = str(i)
        print(f"  {i}  {ascii(entry[1])}  ({entry[0][:8]})", file=sys.stderr)
    answer = ask(
        f"Number [{default}] or q to cancel" if default else "Number or q to cancel",
        choices=len(choices),
        default=default,
    )
    answer = answer or default
    if not answer or answer.lower() == "q":
        raise SystemExit("Cancelled. No change made.")
    if (
        not answer.isdecimal()
        or len(answer) > 6
        or not 1 <= int(answer) <= len(choices)
    ):
        raise ValueError("Invalid choice. No change made.")
    return choices[int(answer) - 1]


def new_vault_key(api, name, account, vault, *, workspace=None, preferred=(None, None)):
    accounts = json.loads(api.op("account", "list", "--format=json"))
    account, url, _ = choose(
        "account",
        [
            (a["account_uuid"], a["url"], a["url"].removeprefix("https://").rstrip("/"))
            for a in accounts
        ],
        account,
        preferred[0],
    )
    flags = ["--account", account, "--format=json"]
    vaults = json.loads(api.op("vault", "list", *flags))
    vault_id, vault_name = choose(
        "vault",
        [(v["id"], v["name"]) for v in vaults],
        vault,
        preferred[1] if account == preferred[0] else None,
    )
    if workspace and sys.stderr.isatty():
        answer = ask(
            f"Use {ascii(url)} / {ascii(vault_name)} for {project(name, workspace)}? [y/N]"
        )
        if answer.lower() not in ("y", "yes"):
            raise SystemExit("Cancelled. No change made.")
    key = secrets.token_bytes(32)
    title = "Cell workspace " + name + " " + cell_keys.fingerprint(key)[:12]
    template = dict(
        title=title,
        category="API_CREDENTIAL",
        fields=[
            dict(id="credential", type="CONCEALED", label="credential", value=key.hex())
        ],
    )
    item = json.loads(
        api.op(
            "item",
            "create",
            "-",
            *flags,
            "--vault",
            vault_id,
            payload=json.dumps(template).encode(),
        )
    )["id"]
    ref = f"op://{vault_id}/{item}/credential"
    if not hmac.compare_digest(api.vault_key(account, ref), key.hex().encode()):
        raise ValueError("1Password workspace key readback failed")
    return dict(account=account, reference=ref), key


def unlock(api, folder, status):
    if status["backend"] == "local":
        return None
    ident = status["id"]
    if not re.fullmatch("[0-9a-f]{64}", ident):
        raise ValueError("Invalid workspace binding")
    binding = api.read_binding(folder / (ident + ".json"), "workspace")
    if status["backend"] == "file":
        key = file_key(Path(binding["file"]))
    elif status["backend"] == "1password":
        key = bytes.fromhex(
            api.vault_key(binding["account"], binding["reference"]).decode("ascii")
        )
    else:
        raise ValueError("Unknown key store")
    if len(key) != 32 or cell_keys.fingerprint(key) != ident:
        raise ValueError("Workspace key changed. Restore the original key.")
    return key


def scoped_folder(folder, label):
    # Bind the reference to this operator, installation, cell and label.
    return (
        folder / "scoped" / hashlib.sha256(validate_label(label).encode()).hexdigest()
    )


def selected_keys(api, service, folder, args, argv, old, normal):
    action = args.action if args.cmd == "workspace" else None
    rekey = action in ("rekey", "protect", "unprotect")
    creating = args.cmd == "restore" or action == "new"
    if args.cmd == "workspaces" or (creating and not args.protect):
        return [], None
    if args.cmd == "restore" and sys.stdin.isatty():
        raise ValueError("Redirect an encrypted backup from stdin")
    if args.cmd in ("snap", "roll", "model-set"):
        label = "*"
        location = folder / "scoped"
    else:
        label = (
            args.policy.workspace if normal else getattr(args, "workspace", None)
        ) or "default"
        location = scoped_folder(folder, label)
    if not (rekey or creating) and not location.exists():
        return [], None
    command = [*service]
    if old:
        command.append("--workspace-pipe")
    command.extend(["keys", "status", args.name, "--json", "--scope", label])
    if rekey or creating:
        command.append("--for-rekey")
    result = subprocess.run(
        command,
        input=cell_keys.frame(old, None) if old else b"",
        stdout=subprocess.PIPE,
    )
    if result.returncode:
        raise SystemExit(result.returncode)
    info = json.loads(result.stdout)
    if label != "*" and any(name != label for name in info):
        raise ValueError("unexpected workspace key request")
    if creating and label in info:
        raise ValueError("workspace already exists")
    if rekey:
        if label not in info:
            raise ValueError(f"unknown workspace. Run cell workspace ls {args.name}.")
        meta = info[label]
        if meta["pending"] and not args.cleanup:
            if action != "rekey" and args.key_store == meta["backend"]:
                args.cleanup = True
            else:
                raise ValueError(
                    f"Finish the last change with cell workspace rekey {maintenance_target(args.name, label)} --cleanup"
                )
        elif args.cleanup and not meta["pending"]:
            raise ValueError("No pending workspace cleanup")
        if not args.cleanup and action != "rekey":
            if action == "protect" and meta["backend"] == "1password":
                print(
                    "Already protected by 1Password. No change made.", file=sys.stderr
                )
                raise SystemExit(0)
            if action == "unprotect" and meta["backend"] != "1password":
                print("Already using the cell key. No change made.", file=sys.stderr)
                raise SystemExit(0)
            if action == "unprotect" and sys.stderr.isatty():
                if ask(
                    f"Remove the separate 1Password requirement for {project(args.name, label)}? Files stay encrypted. [y/N]"
                ).lower() not in ("y", "yes"):
                    raise SystemExit("Cancelled. No change made.")
    selected = []
    for name, meta in info.items():
        if meta["backend"] == "1password":
            api.check_recording()
            selected.append(unlock(api, scoped_folder(folder, name), meta))
    new = None
    if rekey:
        argv[:] = [
            "workspace",
            "rekey",
            args.name,
            label,
            "--revision",
            info[label]["revision"],
        ]
        argv.extend(["--cleanup"] if args.cleanup else ["--to", args.key_store])
    if creating:
        argv[:] = [
            "workspace",
            "new" if action == "new" else "restore",
            args.name,
            label,
            "--protect",
        ]
    if creating or (rekey and not args.cleanup and args.key_store == "1password"):
        api.check_recording()
        # Offer the previous selection without writing another preference file.
        preferred = (None, None)
        if sys.stderr.isatty() and not args.vault:
            last = max(
                (folder / "scoped").glob("*/*.json"),
                key=lambda p: p.lstat().st_mtime_ns,
                default=None,
            )
            if last is not None:
                ref = api.read_binding(last, "workspace")
                preferred = (ref["account"], ref["reference"].split("/")[2])
        binding, new = new_vault_key(
            api,
            args.name,
            args.account,
            args.vault,
            workspace=label,
            preferred=preferred,
        )
        ident = cell_keys.fingerprint(new)
        path = location / (ident + ".json")
        api.save_binding(path, binding)
        if api.read_binding(path, "workspace") != binding:
            raise ValueError("Workspace key binding readback failed")
        print(
            f"Verified 1Password key {ident[:12]}. Keep it until the operation finishes.",
            file=sys.stderr,
        )
    return selected, new


def prepare(api, service, launcher, args, argv):
    # Directory launches re-enter this path once, after bundling. Incognito
    # only unlocks the default image cache when explicitly selecting services.
    create = args.cmd == "new" and not args.dry_run
    migrate = args.cmd == "keys" and args.action == "migrate"
    normal = (
        args.cmd in ("open", "run", "shell", "exec")
        and (
            args.policy.mode != "incognito"
            or getattr(args, "services", None)
            or getattr(args, "needs_snapshot", False)
        )
        and not getattr(args, "check_credential", False)
    )
    if not (
        normal
        or args.cmd == "prepare-deps"
        or (args.cmd == "images" and getattr(args, "name", None))
        or (args.cmd in ("config", "resize") and getattr(args, "workspace", None))
        or create
        or migrate
        or args.cmd
        in (
            "model-set",
            "workspace",
            "workspaces",
            "import",
            "chats",
            "backup",
            "restore",
            "recovery",
            "checkpoint",
            "traces",
            "snap",
            "roll",
            "export",
            "deliveries",
        )
        or (args.cmd == "verify" and not args.receipts)
    ):
        return None
    validate_label(args.name)
    folder = api.binding_path(launcher, args.name, "workspace-keys").with_suffix("")
    old = new = None
    if not create and (migrate or any(folder.glob("*.json"))):
        result = subprocess.run(
            [*service, "keys", "status", args.name, "--json"], stdout=subprocess.PIPE
        )
        if result.returncode:
            raise SystemExit(result.returncode)
        status = json.loads(result.stdout)
        if status["backend"] != "local":
            api.check_recording()
            old = unlock(api, folder, status)
    if not (create or migrate):
        selected, new = selected_keys(api, service, folder, args, argv, old, normal)
        return cell_keys.frame(old, new, selected) if old or new or selected else None
    backend = args.key_store
    if migrate and status["backend"] == backend == "local":
        raise ValueError("Already using a managed local key")
    if backend != "local":
        api.check_recording()
        if backend == "file":
            if not args.key_file:
                raise ValueError("Choose a new file with --key-file PATH")
            path = Path(args.key_file).expanduser()
            binding = dict(file=str(path))
            new = file_key(path, create=True)
        else:
            binding, new = new_vault_key(api, args.name, args.account, args.vault)
        # Publish a unique binding before the service commits the envelope.
        # A failed or interrupted switch never overwrites the old binding.
        ident = cell_keys.fingerprint(new)
        api.save_binding(folder / (ident + ".json"), binding)
        print(
            f"Verified {backend} workspace key {ident[:12]}. Keep it until deletion is confirmed.",
            file=sys.stderr,
        )
    if migrate:
        argv[:] = [
            "keys",
            "migrate",
            args.name,
            "--to",
            backend,
            "--revision",
            status["revision"],
        ]
    elif backend != "local":
        # Remove operator paths and vault selectors from service arguments.
        cleaned = []
        it = iter(argv)
        for opt in it:
            if opt.split("=", 1)[0] in (
                "--key-file",
                "--vault",
                "--account",
                "--key-store",
            ):
                if "=" not in opt:
                    next(it)
            else:
                cleaned.append(opt)
        argv[:] = [*cleaned, "--key-store", backend]
    return cell_keys.frame(old, new) if old or new else None


def dispatch(service, argv, prefix):
    if prefix is None:
        return os.execv(service[0], [*service, *argv])
    tty = sys.stdin.isatty()
    flag = "--workspace-tty" if tty else "--workspace-pipe"
    with subprocess.Popen([*service, flag, *argv], stdin=subprocess.PIPE) as child:
        try:
            with child.stdin as stream:
                stream.write(prefix)
                stream.flush()
                if not tty:
                    shutil.copyfileobj(sys.stdin.buffer, stream)
        except BrokenPipeError:
            pass
        raise SystemExit(child.wait())

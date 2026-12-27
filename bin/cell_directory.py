"""Operator-side selection and delivery for directory sessions."""

from collections import Counter
import io
import os
from pathlib import Path
import re
import resource
import stat
import subprocess
import sys
import tempfile

from cell_modes import PATHS, prompt, write_bundle
from cell_store import MAX_BLOB, directory_secret

DEFAULT_REVIEW = (
    b"Review the supplied source. Explain the architecture and main data flows, "
    b"assess maintainability and test coverage, and prioritize improvements with file "
    b"and line references. Use manifests, lockfiles and resolved dependencies where relevant. "
    b"Do not print secrets. State limitations. Do not execute project code, install "
    b"dependencies or contact external services."
)

SKIP = {
    "node_modules",
    "vendor",
    "dist",
    "build",
    "target",
    "coverage",
    "__pycache__",
    "venv",
    "credentials",
    "secrets",
    "keys",
    "npm-cache",
}
PRIVATE = re.compile(
    r"(^|[._-])(env|credentials?|secrets?|id_rsa|id_ed25519|auth\.json|private[-_]?key|passwd)([._-]|$)|\.(pem|key|p12|pfx|keystore|jks|sqlite3?|db|log)$",
    re.I,
)


def excluded(name):
    return name.startswith(".") or name.lower() in SKIP or PRIVATE.search(name)


def paths(root_fd):
    # Git must never interpret project-controlled configuration, hooks or a
    # .git pointer. Give it only a pinned, read-only index and an empty repo.
    try:
        metadata = os.open(".git", os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
    except FileNotFoundError:
        return None
    try:
        index = os.open(
            "index", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=metadata
        )
    finally:
        os.close(metadata)
    with os.fdopen(index, "rb"), tempfile.TemporaryDirectory() as empty:
        info = os.fstat(index)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not 0 < info.st_size <= 32 * 1024**2
        ):
            raise ValueError("Unsupported Git index")
        meta = Path(empty) / ".git"
        (meta / "objects").mkdir(parents=True)
        (meta / "refs").mkdir()
        (meta / "HEAD").write_bytes(b"ref: refs/heads/main\n")
        result = subprocess.run(
            ["git", "--no-optional-locks", "ls-files", "--cached", "-z", "--"],
            cwd=empty,
            env={
                "PATH": os.defpath,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_INDEX_FILE": f"/dev/fd/{index}",
            },
            pass_fds=(index,),
            timeout=30,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        if result.returncode:
            raise ValueError("Cannot safely read Git index. No files sent.")
        return set(result.stdout.split(b"\0")) - {b""}


def source_files(root, counts, listing=False, *, filtered=False):
    """Only the legacy filtered tar helper opts in to source selection."""
    if root.is_symlink():
        raise ValueError("Choose a real project directory")
    root = root.absolute()
    root = root.parent.resolve(strict=True) / root.name
    canonical = root.resolve(strict=True)
    if canonical in (Path("/"), Path.home().resolve()) or (
        filtered and excluded(canonical.name)
    ):
        raise ValueError("Choose a dedicated project directory")
    fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        yield from walk_source(fd, counts, listing, filtered)
    finally:
        os.close(fd)


def walk_source(root_fd, counts, listing, filtered):
    tracked = paths(root_fd) if filtered else None
    device = os.fstat(root_fd).st_dev
    visited = 0
    total = 0

    def failed(exc):
        raise exc

    for folder, dirs, files, fd in os.fwalk(
        ".", dir_fd=root_fd, onerror=failed, follow_symlinks=False
    ):
        visited += len(dirs) + len(files)
        if visited > 200_000 or len(Path(folder).parts) > 64:
            raise ValueError("Select a smaller source directory")
        if os.fstat(fd).st_dev != device:
            raise ValueError("Refusing to cross a filesystem boundary")
        if filtered and folder != "." and ".git" in dirs + files:
            dirs.clear()
            counts["nested repository"] += 1
            continue
        kept = []
        for name in sorted(dirs):
            if stat.S_ISLNK(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                counts["links"] += 1
            elif not filtered or not excluded(name):
                kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            rel = (Path(folder) / name).as_posix()
            if (filtered and excluded(name)) or (
                tracked is not None and os.fsencode(rel) not in tracked
            ):
                counts["filtered"] += 1
                continue
            if any(
                not part.isprintable() or "\\" in part or part.startswith("-")
                for part in Path(rel).parts
            ):
                raise ValueError("Unsupported path in directory")
            info = os.stat(name, dir_fd=fd, follow_symlinks=False)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or info.st_dev != device
                or (filtered and info.st_size > 8 * 1024**2)
            ):
                counts["links or special files"] += 1
                continue
            if info.st_size > MAX_BLOB:
                raise ValueError("Snapshot file exceeds 256 MiB")
            with os.fdopen(
                os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd),
                "rb",
            ) as source:
                current = os.fstat(source.fileno())
                if not os.path.samestat(info, current) or current.st_nlink != 1:
                    raise ValueError("File changed while preparing the snapshot")
                data = source.read(info.st_size + 1)
                final = os.fstat(source.fileno())
                if (
                    final.st_nlink != 1
                    or final.st_ctime_ns != info.st_ctime_ns
                    or len(data) != info.st_size
                    or final.st_mtime_ns != info.st_mtime_ns
                ):
                    raise ValueError("File changed while preparing the snapshot")
            if filtered:
                if b"\0" in data:
                    counts["binary"] += 1
                    continue
                try:
                    data.decode("utf-8")
                except UnicodeDecodeError:
                    counts["binary"] += 1
                    continue
                if directory_secret(data) or directory_secret(rel.encode()):
                    counts["possible credential"] += 1
                    if listing:
                        print(
                            "Excluded possible credential", ascii(rel), file=sys.stderr
                        )
                    continue
                if counts["included"] >= 10000 or total + len(data) > MAX_BLOB:
                    raise ValueError(
                        "Select a smaller directory (10,000 files, 256 MiB archive)"
                    )
                total += len(data)
            yield rel, data
            counts["included"] += 1
            if listing:
                print("Include", ascii(rel), file=sys.stderr)
    if not counts["included"]:
        raise ValueError("No eligible source files")
    print(
        "Tracked working files" if tracked is not None else "Directory files",
        dict(counts),
        file=sys.stderr,
    )


class Fetch:
    """One operator-specified public HTTPS object. No worker-controlled requests."""

    limit = 32 * 1024**2

    def __init__(self, url):
        from urllib.parse import urlsplit

        if (
            not url.isascii()
            or len(url) > 2048
            or any(ord(c) <= 32 or ord(c) == 127 for c in url)
        ):
            raise ValueError("Use an ASCII HTTPS URL without whitespace")
        parsed = urlsplit(url)
        self.host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", self.host)
            or parsed.netloc.lower() != self.host
            or parsed.query
            or parsed.fragment
            or "\\" in url
            or self.host.endswith((".internal", ".local", ".localhost", ".home.arpa"))
        ):
            raise ValueError(
                "Use a public HTTPS hostname without credentials, port, query or fragment"
            )
        self.path = parsed.path or "/"

    def read(self, *, bearer=None):
        import http.client
        import ipaddress
        import socket
        import ssl
        import time

        # Resolve once, reject mixed answers and pin the actual connection.
        # IPv4 only, with the original DNS name for HTTP, TLS and certificate checks.
        try:
            records = socket.getaddrinfo(
                self.host, 443, socket.AF_INET, socket.SOCK_STREAM
            )
        except socket.gaierror as exc:
            raise ValueError("Could not resolve the HTTPS input hostname") from exc
        addresses = [ipaddress.IPv4Address(record[4][0]) for record in records]
        if not addresses or any(
            not ip.is_global or ip.is_multicast or ip.is_reserved for ip in addresses
        ):
            raise ValueError("Fetch requires a public IPv4 address")
        context = ssl.create_default_context()
        client = http.client.HTTPSConnection(self.host, timeout=10, context=context)
        try:
            deadline = time.monotonic() + 40
            with socket.create_connection((str(addresses[0]), 443), timeout=10) as conn:
                client.sock = context.wrap_socket(conn, server_hostname=self.host)
            client.request(
                "GET",
                self.path,
                headers={
                    "Connection": "close",
                    "Accept-Encoding": "identity",
                    **({"Authorization": b"Bearer " + bearer} if bearer else {}),
                },
            )
            with client.getresponse() as response:
                if (
                    response.status != 200
                    or response.getheader("Content-Encoding", "identity") != "identity"
                    or (response.length is not None and response.length > self.limit)
                ):
                    raise ValueError(
                        "Fetch requires a direct 200 response of at most 32 MiB"
                    )
                data = bytearray()
                while part := response.read1(65536):
                    data.extend(part)
                    if len(data) > self.limit or time.monotonic() > deadline:
                        raise ValueError("Fetch exceeded the size or time limit")
                if response.length or not data:
                    raise ValueError("Empty or incomplete download")
                return bytes(data)
        except (OSError, http.client.HTTPException) as exc:
            raise ValueError("Public HTTPS download failed") from exc
        finally:
            client.close()


def snapshot(root, batch):
    # Fixed-width lengths followed by UTF-8 name and contents. No link,
    # ownership, permission, timestamp or archive extraction semantics.
    tree = io.BytesIO()
    entries = {}
    files = (
        [("resource.bin", root.read())]
        if isinstance(root, Fetch)
        else source_files(root, Counter())
    )
    for rel, data in files:
        PATHS["snapshot_path"](rel, entries)
        name = rel.encode()
        if (
            tree.tell() + 6 + len(name) + len(data) > PATHS["MAX_TOTAL"]
            or len(entries) + batch > PATHS["MAX_SNAPSHOT_PATHS"]
        ):
            raise ValueError(
                "Snapshot exceeds 512 MiB or 100,000 entries including the task"
            )
        tree.write(len(name).to_bytes(2, "big"))
        tree.write(len(data).to_bytes(4, "big"))
        tree.write(name)
        tree.write(data)
    return tree.getvalue()


def directory_session(user, launcher, args):
    # Re-enter the normal credential/provider path with only service flags.
    # Snapshot paths and private prompts stay out of sudo's argv. Live shares require a path.
    mounts = getattr(args, "mounts", None) or ()
    cmd = [
        sys.executable,
        "-I",
        str(Path(__file__).with_name("cell_opencode.py")),
        user,
        launcher,
        args.cmd,
        args.name,
    ]
    if getattr(args, "template", None):
        cmd.extend(["--template", args.template])
    if getattr(args, "budget", None) is not None:
        cmd.extend(["--budget", args.budget])
    if getattr(args, "network", None):
        cmd.extend(["--network", args.network])
    if getattr(args, "network_trace", False):
        cmd.append("--trace")
    if getattr(args, "temporary_services", False):
        cmd.append("--temporary-services")
    if getattr(args, "preview", None) is not None:
        cmd.extend(["--preview", str(args.preview)])
    for name in getattr(args, "services", None) or ():
        cmd.extend(["--service", name])
    if getattr(args, "service_batches", None):
        cmd.extend(["--service-batches", args.service_batches])
    for mount in mounts:
        cmd.extend(["--mount", mount.spec])
    private = args.policy.mode == "incognito"
    if private:
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        cmd.append("--incognito")
    else:
        cmd.extend(["--workspace", args.policy.workspace])
        if args.keep_warm:
            cmd.append("--keep-warm")
        if args.fresh:
            cmd.append("--fresh")
        if args.chat:
            cmd.extend(["--chat", args.chat])
        print(
            "Normal session. Files, chats, traces and outbox are encrypted on this host.",
            file=sys.stderr,
        )
    for flag in ("allow_unattested", "receipts", "save_out", "local_only"):
        if getattr(args, flag):
            cmd.append("--" + flag.replace("_", "-"))
    if args.trial_model:
        cmd.extend(["--model", "near/" + args.trial_model])
    batch = args.cmd == "run"
    task = b""
    if batch:
        if args.prompt_stdin:
            task = prompt(sys.stdin.buffer)
        elif args.task:
            task = " ".join(args.task).encode()
        elif args.review:
            print(
                "Running the built-in architecture and test coverage review.",
                file=sys.stderr,
            )
            task = DEFAULT_REVIEW + b" Write your review to /home/agent/out/report.md."
        else:
            raise ValueError("Missing batch task")
    if getattr(args, "cow", False):
        cmd.append("--cow")
    data = snapshot(args.input, batch)
    print(
        ("Editable /project" if getattr(args, "cow", False) else "Read-only /input")
        + " includes hidden, ignored and sensitive files. The model may see their contents.",
        file=sys.stderr,
    )
    framed = io.BytesIO()
    write_bundle(task, [["snapshot.bin", len(data)]], [data], framed, snapshot=True)
    del data
    return subprocess.run(
        [*cmd, "--directory-stdin"], input=framed.getvalue()
    ).returncode

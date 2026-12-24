"""Run-scoped read-only directories. Never derive permission from a saved VM."""

from dataclasses import dataclass
import json
import os
from pathlib import Path
import pwd
import re
import stat
import sys


def check_platform(platform):
    if platform != "darwin":
        raise ValueError(
            "--mount requires macOS VZ. Use --input for snapshots on Linux."
        )


def directory_id(path, home, uid):
    # Lima evaluates templates and yq. Keep the syntax accepted here deliberately
    # narrower than POSIX paths, even though the value is also JSON quoted.
    if (
        not path.is_absolute()
        or path == home
        or not path.is_relative_to(home)
        or ".." in path.parts
        or not re.fullmatch(r"/[A-Za-z0-9_./ -]+", str(path))
        or any(part != part.strip() for part in path.parts)
    ):
        raise ValueError(
            "Choose an absolute mount directory below your home with a simple path."
        )
    for part in (*reversed(path.relative_to(home).parents), path.relative_to(home)):
        current = home / part
        info = current.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != uid or info.st_mode & 0o022:
            raise ValueError(
                "Mount directories must be operator-owned, unlinked and private to write."
            )
    if path.resolve(strict=True) != path:
        raise ValueError("Use a canonical mount path without links.")
    return info.st_dev, info.st_ino


UNSAFE = "Use a published directory of operator-owned files and directories without links, shared writes or special files."
UNREADABLE = "The Cell service account needs read access to the mounted directory."


def inspect_tree(root, uid, device):
    # Check metadata only. Never follow a link or open document contents.
    def failed(exc):
        raise exc

    reader = None
    if sys.platform == "darwin" and os.geteuid() == os.getuid():
        import cell_bulk

        reader = cell_bulk.Reader()

    for _, dirs, files, fd in os.fwalk(root, onerror=failed, follow_symlinks=False):
        if reader is not None and len(files) >= 8:
            try:
                for dev, kind, owner, mode, access, links in reader.files(
                    fd, files, dirs
                ):
                    if (
                        dev != device
                        or owner != uid
                        or mode & 0o022
                        or kind != cell_bulk.VREG
                        or links != 1
                    ):
                        raise ValueError(UNSAFE)
                    if not access & os.R_OK:
                        raise ValueError(UNREADABLE)
            except cell_bulk.Unsupported:
                reader = None
            else:
                files = []
        for names, folder in ((dirs, True), (files, False)):
            for name in names:
                item = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if (
                    item.st_dev != device
                    or item.st_uid != uid
                    or item.st_mode & 0o022
                    or (
                        not stat.S_ISDIR(item.st_mode)
                        if folder
                        else not stat.S_ISREG(item.st_mode) or item.st_nlink != 1
                    )
                ):
                    raise ValueError(UNSAFE)
                if not os.access(name, os.R_OK | (os.X_OK if folder else 0), dir_fd=fd):
                    raise ValueError(UNREADABLE)


@dataclass(frozen=True)
class Mount:
    name: str
    source: Path

    def identity(self, home, uid):
        try:
            return directory_id(self.source, home, uid)
        except FileNotFoundError:
            raise ValueError(
                f"Mount {self.name} source directory does not exist. Check the path passed to -m."
            ) from None
        except PermissionError:
            raise ValueError(
                f"The Cell account cannot traverse the path to mount {self.name}."
            ) from None

    @property
    def guest(self):
        return f"/mnt/cell-{self.name}"

    @property
    def target(self):
        return f"/mnt/{self.name}"

    @property
    def spec(self):
        return f"{self.name}={self.source}"


def parse(values):
    """Resolve relative and home paths on the operator side, before sudo."""
    check_platform(sys.platform)
    result = []
    for value in values:
        path, mode, suffix = value.partition(":")
        if mode and suffix != "ro":
            raise ValueError(
                "Only read-only mounts are available. Omit the mode or use :ro."
            )
        label, sep, raw = path.partition("=")
        raw = raw if sep else path
        if not raw or "=" in raw or raw.startswith("~") and not raw.startswith("~/"):
            raise ValueError("Use --mount [NAME=]DIR[:ro].")
        if os.environ.get("CELL_OPERATOR") and not Path(raw).is_absolute():
            raise ValueError("The service requires an absolute mount path.")
        source = Path(raw).expanduser().absolute()
        if ".." in source.parts:
            raise ValueError("Choose a mount path without parent traversal.")
        name = label if sep else source.name
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
            raise ValueError("Use --mount NAME=DIR with a simple name such as books.")
        for other in result:
            if name.casefold() == other.name.casefold():
                raise ValueError(
                    "Duplicate mount name. Give each directory a distinct name."
                )
            if other.source.is_relative_to(source) or source.is_relative_to(
                other.source
            ):
                raise ValueError(
                    "Mount directories must be distinct and cannot overlap."
                )
        result.append(Mount(name, source))
    return tuple(result)


def forward(argv, mounts):
    """Canonicalize just the parsed mount options, preserving the task verbatim."""
    args = list(argv)
    index = 0
    for mount in mounts:
        while index < len(args) and args[index] != "--":
            token = args[index]
            index += 1
            if token in ("-m", "--mount"):
                args[index] = mount.spec
                index += 1
                break
            if token.startswith(("--mount=", "-m")):
                args[index - 1] = "--mount=" + mount.spec
                break
        else:
            raise ValueError("Pass -m separately from other flags.")
    return args


@dataclass(frozen=True)
class Shares:
    mounts: tuple[Mount, ...]
    home: Path
    uid: int
    identities: tuple[tuple[int, int], ...]

    @property
    def bindings(self):
        return tuple((m.guest, m.target) for m in self.mounts)

    def check(self):
        if (
            tuple(m.identity(self.home, self.uid) for m in self.mounts)
            != self.identities
        ):
            raise ValueError(
                "Mount directory changed during startup. Retry with a stable directory."
            )

    def settings(self):
        entries = [
            dict(location=str(m.source), mountPoint=m.guest, writable=False)
            for m in self.mounts
        ]
        return (
            '.mountType = "virtiofs" | .mountInotify = false | .mounts = '
            + json.dumps(entries)
        )

    def matches(self, config, platform):
        entries = config.get("mounts")
        if not (
            platform == "darwin"
            and config.get("vmType") == "vz"
            and config.get("mountType") == "virtiofs"
            and config.get("mountInotify", False) is False
            and isinstance(entries, list)
            and len(entries) == len(self.mounts)
        ):
            return False
        expected = {m.guest: str(m.source) for m in self.mounts}
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("writable") is not False:
                return False
            dest = entry.get("mountPoint")
            if (
                not isinstance(dest, str)
                or dest not in expected
                or entry.get("location") != expected.pop(dest)
            ):
                return False
        return not expected


def authorize(mounts):
    check_platform(sys.platform)
    try:
        user = pwd.getpwnam(os.environ["CELL_OPERATOR"])
        home = Path(user.pw_dir)
        if user.pw_uid in (0, os.geteuid()) or home.parent != Path("/Users"):
            raise ValueError(
                "Use the installed Cell launcher with a separate local operator account."
            )
        ids = tuple(m.identity(home, user.pw_uid) for m in mounts)
        if len(set(ids)) != len(ids):
            raise ValueError("Choose distinct mount directories.")
        # Also catch aliasing on case-insensitive host filesystems.
        for m in mounts:
            if any(
                (st.st_dev, st.st_ino) in ids
                for st in (p.stat() for p in m.source.parents)
            ):
                raise ValueError("Mount directories cannot overlap.")
        result = Shares(mounts, home, user.pw_uid, ids)
        for m, (device, _) in zip(mounts, ids, strict=True):
            inspect_tree(m.source, user.pw_uid, device)
        result.check()
        return result
    except KeyError:
        raise ValueError("Cannot identify the local Cell operator.") from None
    except FileNotFoundError:
        raise ValueError(
            "A mount entry disappeared during validation. Retry with a stable directory."
        ) from None
    except PermissionError:
        raise ValueError(
            "The Cell account needs read and traversal permissions on the mounted tree."
        ) from None
    except OSError as exc:
        raise ValueError(
            f"Could not inspect the mounted tree (OS error {exc.errno})."
        ) from None

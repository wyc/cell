"""Stopped, clean macOS Workbench templates. Never publish a session guest."""

import os
import platform
import re
import stat

from cell_audit import encode
from cell_store import SHA, read


def identity(path, *, directory=False):
    st = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022:
        raise ValueError("Unsafe template path")
    if directory:
        return [st.st_dev, st.st_ino]
    if st.st_nlink != 1:
        raise ValueError("Linked template file")
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns]


def snapshot(path):
    # Freshness checks for service-owned files, not a signature. Every clone
    # still measures the full installed tool tree against the pinned digest.
    return dict(
        directory=identity(path, directory=True),
        disk=identity(path / "disk"),
        config=identity(path / "lima.yaml"),
        basedisk=identity(path / "basedisk")
        if os.path.lexists(path / "basedisk")
        else None,
    )


def transfer_identity(path):
    # Lima 2.2 moves the files into a newly created directory on rename.
    # Bind the handoff to the files that must survive that operation.
    files = snapshot(path)
    del files["directory"]
    owner = path / ".cell-owner"
    return files, identity(owner), read(owner, 128)


def incomplete(path, generation):
    """Recognize a stopped 4.16.0 handoff for explicit removal only, never reuse."""
    if os.path.lexists(marker(path)) or not os.path.lexists(path / ".cell-owner"):
        return False
    _, _, data = transfer_identity(path)
    dev, ino = identity(path, directory=True)
    return (
        re.fullmatch(
            rb"%s %d [1-9][0-9]*\n" % (re.escape(generation.encode("ascii")), dev), data
        )
        is not None
        and data != f"{generation} {dev} {ino}\n".encode("ascii")
        and not (path / ".cell-owner").lstat().st_mode & 0o077
    )


def _volume_view(files, current, recorded):
    # macOS can renumber the mounted volume across boots. Compare in the
    # marker's original device namespace, only for a single Cell volume.
    # Never translate individual devices or change the live handoff proof.
    if type(recorded) is not int or recorded < 0:
        raise ValueError("Invalid template device")
    result = {}
    for name, entry in files.items():
        if entry is None:
            result[name] = None
        elif entry[0] != current:
            raise ValueError("Template storage spans different devices")
        else:
            result[name] = [recorded, *entry[1:]]
    return result


def binding(home, base, config, *, device=None):
    current = home.lstat().st_dev
    files = snapshot(home / "lima" / base)
    files["stamp"] = identity(home / "logs/workspace-v3.ready")
    files = _volume_view(files, current, current if device is None else device)
    stamp = files.pop("stamp")
    return SHA(
        encode(
            dict(
                version=1,
                arch=platform.machine(),
                base=files,
                stamp=stamp,
                image=config.get("workbench"),
                slot=config.get("workbench_slot", False),
                resources=config.get("resources"),
                **(
                    {"oci_v1": config["_image_set"]} if config.get("_image_set") else {}
                ),
            )
        )
    )


def marker(path):
    return path / ".cell-template"


def publish(path, key):
    current = path.parent.parent.lstat().st_dev
    storage = _volume_view(snapshot(path), current, current)
    record = encode(dict(version=1, name=path.name, key=key, storage=storage))
    with marker(path).open("xb") as file:
        file.write(record)
        file.flush()
        os.fsync(file.fileno())


def loaded(path):
    import json

    current = path.parent.parent.lstat().st_dev
    if (
        identity(path, directory=True)[0] != current
        or identity(marker(path))[0] != current
    ):
        raise ValueError("Template storage spans different devices")
    record = json.loads(read(marker(path), 4096))
    if (
        not isinstance(record, dict)
        or record.get("version") != 1
        or record.get("name") != path.name
        or not isinstance(record.get("storage"), dict)
        or not isinstance(record["storage"].get("directory"), list)
        or len(record["storage"]["directory"]) != 2
        or not isinstance(record.get("key"), str)
    ):
        raise ValueError("Invalid stopped template marker")
    device = record["storage"]["directory"][0]
    if record["storage"] != _volume_view(snapshot(path), current, device):
        raise ValueError("Stopped template identity or storage changed")
    return record["key"], device

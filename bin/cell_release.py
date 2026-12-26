"""Independent Ed25519 approval for a stopped local base and installed runtime."""

import hashlib
import os
import stat
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cell_audit import unpack
from cell_store import read

# Software releases and persisted cell format evolve independently.
VERSION = "4.32.0-rc.2"
TEMPLATE_NAMES = ("acme", "folio", "purple")
CELL_SCHEMA = 3


def digest(path):
    with os.fdopen(
        os.open(path, os.O_NOFOLLOW | os.O_NONBLOCK | os.O_RDONLY), "rb"
    ) as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or not st.st_size:
            raise ValueError("expected a nonempty regular release file")
        sha = hashlib.file_digest(f, "sha256").hexdigest()
        after = path.lstat()
        if (st.st_dev, st.st_ino, st.st_size, st.st_ctime_ns) != (
            after.st_dev,
            after.st_ino,
            after.st_size,
            after.st_ctime_ns,
        ):
            raise ValueError("release changed during verification")
        return sha


def manifest(base, share, bin_dir):
    for directory in (base, share, bin_dir, share / "model", share / "templates"):
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("missing or linked release directory")
    image = {"disk": digest(base / "disk"), "lima.yaml": digest(base / "lima.yaml")}
    if os.path.lexists(base / "basedisk"):
        image["basedisk"] = digest(base / "basedisk")
    return dict(
        format="cell-local-base-v1", image=image, runtime=runtime_files(share, bin_dir)
    )


def runtime_files(share, bin_dir):
    runtime = {"egress-policy.py": digest(share / "egress-policy.py")}
    for name in (
        "locked.mjs",
        "wire.mjs",
        "dcap.bundle.js",
        "near.bundle.mjs",
        "package.json",
    ):
        runtime["model/" + name] = digest(share / "model" / name)
    for name in TEMPLATE_NAMES:
        recipe = f"images/{name}/cell.toml"
        runtime[recipe] = digest(share / recipe)
    for path in sorted((share / "templates").iterdir()):
        if path.name != "__pycache__" and not path.name.startswith("."):
            runtime["templates/" + path.name] = digest(path)
    for path in [
        bin_dir / "cell",
        bin_dir / "near-models.json",
        *sorted(bin_dir.glob("cell_*.py")),
    ]:
        runtime["bin/" + path.name] = digest(path)
    return runtime


def pinned(home):
    return any(
        os.path.lexists(home / file)
        for file in ("base.pub", "base.signed", "workers.signed")
    )


def approval(home):
    pub = home / "base.pub"
    approval = home / "base.signed"
    if not pub.is_file() or not approval.is_file():
        raise ValueError("signed base needs both base.pub and base.signed")
    if os.geteuid() != 0 and os.environ.get("CELL_OPERATOR"):
        for path in (home, pub, approval):
            st = path.lstat()
            if st.st_uid or st.st_mode & 0o022:
                raise ValueError("base approval requires administrator ownership")
    public = load_pem_public_key(read(pub, 4096))
    if not isinstance(public, Ed25519PublicKey):
        raise ValueError("expected Ed25519 release key")
    try:
        approved = unpack(read(approval, 65536), public)
    except (InvalidSignature, KeyError, TypeError, ValueError) as exc:
        raise ValueError("invalid base approval") from exc
    if not isinstance(approved, dict) or approved.get("format") != "cell-local-base-v1":
        raise ValueError("invalid base approval")
    return approved


def verify(home, current):
    if approval(home) != current:
        raise ValueError("base image or runtime differs from signed approval")


def worker_approval(home, templates):
    """Authorize a portable registry with the same administrator as the local base."""
    path = home / "workers.signed"
    if not os.path.lexists(path):
        raise ValueError(
            "Unsigned worker registry. Install workers.signed with the reviewed base."
        )
    release = approval(home)
    if os.environ.get("CELL_OPERATOR"):
        st = path.lstat()
        if st.st_uid or st.st_mode & 0o022:
            raise ValueError("Worker approval requires administrator ownership")
    public = load_pem_public_key(read(home / "base.pub", 4096))
    if not isinstance(public, Ed25519PublicKey):
        raise ValueError("Expected Ed25519 release key")
    try:
        doc = unpack(read(path, 4096), public)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ValueError("Invalid worker registry signature") from exc
    registry = digest(templates / "workbench-images.json")
    if (
        doc != {"format": "cell-workers-v1", "sha256": registry}
        or not isinstance(release.get("runtime"), dict)
        or release["runtime"].get("templates/workbench-images.json") != registry
    ):
        raise ValueError("Worker registry differs from approved release")
    return registry

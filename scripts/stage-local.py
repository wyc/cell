"""Install a read-only copy of the operator's Qwen GGUF and llama.cpp runtime."""

import argparse
import ctypes
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bin"))
import cell_local

# The auto-detected LM Studio file was fingerprinted before the first rollout.
QWEN = "e00082f779fa385cee8c68a3ec8833a75778cc87272240b942f74e0b8243e520"


def copy(source, dest, mode):
    if not source.is_file() or source.is_symlink():
        raise ValueError("Expected a regular file")
    # APFS clones share immutable blocks without granting access to the original.
    if sys.platform != "darwin" or ctypes.CDLL(None).clonefile(
        os.fsencode(source), os.fsencode(dest), 0
    ):
        shutil.copyfile(source, dest)
    if os.geteuid() == 0:
        os.chown(dest, 0, 0)
    dest.chmod(mode)


def stage(home, model, server, expected=None):
    server = server.resolve(strict=True)
    local = home / "local"
    if os.path.lexists(local):
        old = cell_local.fingerprint(local)
        if (
            json.loads((local / "manifest.json").read_bytes()) != old
            or old["weights"] != cell_local.digest(model)
            or cell_local.digest(server) != cell_local.digest(local / "llama-server")
            or (expected and old["weights"] != expected)
        ):
            raise ValueError(
                "A different local installation exists. Use a separate installation for changes."
            )
        return
    with tempfile.TemporaryDirectory(dir=home) as folder:
        root = Path(folder) / "local"
        root.mkdir()
        copy(server, root / "llama-server", 0o755)
        # Copy dependencies only from a self-contained runtime directory.
        if server.parent not in (Path("/usr/bin"), Path("/usr/local/bin")):
            for lib in server.parent.iterdir():
                if re.fullmatch(r"lib[\w.+-]+\.(dylib|so(\.\d+)*)", lib.name):
                    actual = lib.resolve(strict=True)
                    if actual.parent != server.parent:
                        raise ValueError(
                            "Runtime dependency outside the selected directory"
                        )
                    copy(actual, root / lib.name, 0o644)
        copy(model, root / "model.gguf", 0o644)
        with (root / "model.gguf").open("rb") as f:
            if f.read(4) != b"GGUF":
                raise ValueError("Invalid Qwen GGUF")
        rules = cell_local.fingerprint(root)
        if expected and rules["weights"] != expected:
            raise ValueError(
                "Unexpected Qwen fingerprint. Review the file and specify it explicitly."
            )
        manifest = root / "manifest.json"
        manifest.write_text(json.dumps(rules) + "\n")
        manifest.chmod(0o644)
        root.chmod(0o755)
        root.rename(local)


def mac_paths(home):
    lm = home / ".lmstudio"
    return (
        lm / "models/lmstudio-community/Qwen3.8-27B-GGUF/Qwen3.8-27B-Q4_K_M.gguf",
        lm
        / "extensions/backends/llama.cpp-mac-arm64-apple-metal-advsimd-2.54.0/llama-server",
    )


def main():
    p = argparse.ArgumentParser()
    p.add_argument("home", type=Path)
    p.add_argument("operator")
    p.add_argument("model", nargs="?", type=Path)
    p.add_argument("server", nargs="?", type=Path)
    args = p.parse_args()
    if os.geteuid() or bool(args.model) != bool(args.server):
        p.error("Use setup-host.sh --offline or supply both paths")
    auto = args.model is None
    if auto:
        if sys.platform != "darwin":
            p.error("Supply the local GGUF and llama-server paths with --qwen")
        args.model, args.server = mac_paths(Path(pwd.getpwnam(args.operator).pw_dir))
    print("Staging local Qwen and checking SHA-256…", flush=True)
    stage(
        args.home, args.model, args.server.resolve(strict=True), QWEN if auto else None
    )
    print("Local Qwen staged. Run cell models --test to verify inference.")


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        sys.exit(f"Local setup failed. {exc}")

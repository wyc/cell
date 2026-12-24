"""Offline OCI tests using synthetic ELF headers. No binaries are executed."""

import io
import json
import runpy
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
api = runpy.run_path(str(ROOT / "images/purple/image.py"))["main"].__globals__


def tar(files, mode="w"):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode=mode) as out:
        for path, body in files.items():
            info = tarfile.TarInfo(path)
            info.mode = 0o6755
            if isinstance(body, str):
                info.type = tarfile.SYMTYPE
                info.linkname = body
            else:
                info.size = len(body)
            out.addfile(info, io.BytesIO(body) if isinstance(body, bytes) else None)
    return data.getvalue()


def deb(files):
    payload = tar(files, "w:xz")
    header = f"{'data.tar.xz':16}{0:<12}{0:<6}{0:<6}{'100644':8}{len(payload):<10}`\n"
    return b"!<arch>\n" + header.encode() + payload


def elf(arch):
    return b"\x7fELF\x02\x01" + bytes(12) + api["ARCHES"][arch][1].to_bytes(2, "little")


class PurpleImage(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(api, CACHE=self.tmp))

    def add(self, content):
        h = api["sha"](content)
        (self.tmp / h).write_bytes(content)
        return dict(
            version="1", url="https://example.org/" + h, size=len(content), sha256=h
        )

    def fixture(self):
        inputs = {}
        for arch, (triplet, _) in api["ARCHES"].items():
            loader = (
                "ld-linux-x86-64.so.2" if arch == "amd64" else "ld-linux-aarch64.so.1"
            )
            files = {"./usr/bin/" + x: elf(arch) for x in api["TOOLS"]}
            files["./usr/lib/" + triplet + "/" + loader] = elf(arch)
            files["./usr/bin/unselected"] = elf(arch)
            files["./usr/lib/python3.12/sitecustomize.py"] = (
                "/etc/python3.12/sitecustomize.py"
            )
            inputs[arch] = {
                **{
                    group: {group: self.add(group.encode())}
                    for group in ("tools", "rust", "nightly")
                },
                "core": {"example": self.add(deb(files))},
                "scanners": {
                    x: self.add(
                        elf(arch) if x == "osv-scanner" else tar({x: elf(arch)}, "w:gz")
                    )
                    for x in api["SCANNERS"]
                },
            }
        return inputs

    @staticmethod
    def fixture_tree(arch, group, packages):
        return {group: (0o644, group.encode())}

    def test_repeat_build_verify_and_tamper(self):
        lock = self.fixture()
        hashes = []
        for n in ("first", "second"):
            root = self.tmp / n
            with patch.dict(api, tool_tree=self.fixture_tree):
                api["assemble"](root, lock)
            layers = api["verify"](root)
            hashes.append(api["file_hash"](root / api["IMAGE"] / "index.json"))
        self.assertEqual(*hashes)
        digest = layers["arm64"][0]["digest"][7:]
        path = root / api["IMAGE"] / "blobs/sha256" / digest
        with tarfile.open(path) as tf:
            self.assertNotIn("usr/bin/unselected", tf.getnames())
            self.assertNotIn("usr/lib/python3.12/sitecustomize.py", tf.getnames())
            self.assertEqual(tf.getmember("usr/bin/bash").mode, 0o755)
        path.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "Corrupt blob"):
            api["verify"](root)

    def test_networkless_missing_dependency(self):
        lock = self.fixture()
        (self.tmp / lock["arm64"]["scanners"]["trivy"]["sha256"]).unlink()
        with (
            patch.dict(api, fetch=self.fail),
            self.assertRaisesRegex(ValueError, "trivy 1 for linux/arm64"),
        ):
            api["prepare"](lock, True)

    def test_bad_members(self):
        for files in (
            {"../bad": b"bad"},
            {"usr/bin/bash": elf("arm64")},
            {"usr/bin/bash": "../escape"},
        ):
            with self.assertRaises(ValueError):
                list(api["package_entries"]("bash", deb(files), "amd64", False))

    def test_one_image_with_every_layer_by_default(self):
        lock = self.fixture()
        root = self.tmp / "combined"
        with patch.dict(api, tool_tree=self.fixture_tree):
            api["assemble"](root, lock)
        self.assertEqual(list(root.iterdir()), [root / api["IMAGE"]])
        layers = api["verify"](root)
        for arch in lock:
            self.assertEqual(len(layers[arch]), 5)
            inv = json.loads(
                (root / api["IMAGE"] / f"{arch}.inventory.json").read_bytes()
            )
            self.assertTrue(
                {"tools", "rust", "nightly", *api["SCANNERS"]} <= inv["packages"].keys()
            )
            self.assertEqual(inv["layers"], [layer["digest"] for layer in layers[arch]])

    def test_old_layout_cannot_pass_unified_verification(self):
        report = {"directory": "build-test", "indexes": {"sec-core": "fake"}}
        (self.tmp / "latest.json").write_text(json.dumps(report))
        with (
            patch.dict(api, OUT=self.tmp),
            self.assertRaisesRegex(ValueError, "Older preview"),
        ):
            api["review_latest"](False)

    def test_channel_mismatch_rejected(self):
        parts = api["inputs"]()["amd64"]
        spec = parts["nightly"]["cargo-nightly"]
        partial = {"manifests": parts["manifests"], "nightly": {"cargo-nightly": spec}}
        target = dict(available=True, xz_url=spec["url"], xz_hash=spec["sha256"])
        channel = {
            "pkg": {
                "cargo": {
                    "version": spec["version"],
                    "target": {"x86_64-unknown-linux-gnu": target},
                },
                "rustc": {"version": parts["manifests"]["nightly_manifest"]["version"]},
            }
        }
        api["check_channel"]("amd64", "nightly", partial, channel)
        target["xz_hash"] = parts["rust"]["cargo"]["sha256"]
        with self.assertRaisesRegex(ValueError, "manifest mismatch"):
            api["check_channel"]("amd64", "nightly", partial, channel)

    def test_rust_component_selection_and_platform(self):
        spec = {"url": "https://static.rust-lang.org/dist/rustc-fixture.tar.xz"}
        payload = tar(
            {
                "rustc-fixture/install.sh": b"never run",
                "rustc-fixture/rustc/bin/rustc": elf("arm64"),
                "rustc-fixture/rustc/bin/rust-gdb": b"omit",
            },
            "w:xz",
        )
        for name, channel in (("rustc", "stable"), ("rustc-nightly", "nightly")):
            files = list(api["rust_files"](name, spec, payload, "arm64"))
            self.assertEqual(
                files, [(f"opt/rust/{channel}/bin/rustc", 0o755, elf("arm64"))]
            )
        with self.assertRaisesRegex(ValueError, "amd64"):
            list(api["rust_files"]("rustc", spec, payload, "amd64"))
        for bad in ("rustc-fixture/rustc/bin/../bad", "rustc-fixture/rustc/lib/link"):
            with self.assertRaises(ValueError):
                list(
                    api["rust_files"](
                        "rustc", spec, tar({bad: "target"}, "w:xz"), "arm64"
                    )
                )

    def test_rust_channel_dispatch_offline(self):
        # Use synthetic shell programs only. No downloaded tool runs on the host.
        root = self.tmp / "rust"
        cargo = self.tmp / "cargo"
        cargo.write_bytes(api["RUST_LAUNCHER"].replace(b"/opt/rust", bytes(root)))
        cargo.chmod(0o700)
        for channel in ("stable", "nightly"):
            binary = root / channel / "bin/cargo"
            binary.parent.mkdir(parents=True)
            binary.write_text('#!/bin/bash\necho "$RUSTC $CARGO_NET_OFFLINE $*"\n')
            binary.chmod(0o700)
            args = [] if channel == "stable" else ["+nightly"]
            output = subprocess.check_output(
                [cargo, *args, "check", "--frozen"], text=True
            )
            self.assertEqual(
                output.strip(), f"{binary.parent}/rustc true check --frozen"
            )
        binary.unlink()
        self.assertNotEqual(
            subprocess.run([cargo, "+nightly"], capture_output=True).returncode, 0
        )

    def test_tools_have_catalog_sources(self):
        lock = api["inputs"]()
        catalog = (ROOT / "images/purple/CATALOG.md").read_text()
        for parts in lock.values():
            for group in ("tools", "manifests"):
                for r in parts[group].values():
                    self.assertIn(f"({r['url']}) `{r['sha256']}`", catalog)
            self.assertEqual(set(parts), {*api["LAYERS"], "manifests"})

    def test_reviewed_inputs(self):
        lock = api["inputs"]()
        catalog = (ROOT / "images/purple/CATALOG.md").read_text()
        for parts in lock.values():
            for name in api["SCANNERS"]:
                r = parts["scanners"][name]
                self.assertIn(f"({r['url']}) `{r['sha256']}`", catalog)
            self.assertIn("libc6", parts["core"])


if __name__ == "__main__":
    unittest.main()

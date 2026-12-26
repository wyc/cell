"""Synthetic OCI registry, real workspace encryption, no Docker or network."""

import contextlib
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import cell_oci_cache as cache
from cell_workspace import Workspace

cli = runpy.run_path(str(ROOT / "bin/cell"))
runtime = runpy.run_path(str(ROOT / "templates/services.py"))


def digest(raw):
    return "sha256:" + hashlib.sha256(raw).hexdigest()


class Replay(unittest.TestCase):
    def setUp(self):
        self.addCleanup(os.umask, os.umask(0o077))
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.tmp / "demo"
        self.keys = self.tmp / "keys"
        self.root.mkdir()
        self.keys.mkdir()
        (self.keys / "demo.trace.key").write_bytes(os.urandom(32))
        self.w = self.workspace("default")
        self.registry = {}
        self.calls = []
        self.pin = self.fixture()
        self.specs = {
            "queue": dict(
                image="registry.example/tools/queue:v1@" + self.pin,
                user="101:102",
                ports=[9000],
                worker={"QUEUE_URL": "tcp://127.0.0.1:9000"},
            )
        }

    def workspace(self, label):
        return Workspace(self.root, self.keys, "a" * 32, label, create=True)

    def store(self, media, doc):
        data = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        self.registry[digest(data)] = data
        return dict(digest=digest(data), size=len(data), mediaType=media)

    def fixture(self, version=1, arch=None, bad=None):
        arch = arch or cache.native()
        data = io.BytesIO()
        with tarfile.open(fileobj=data, mode="w") as tar:
            tar.addfile(tarfile.TarInfo("example"))
        layer = self.store(cache.LAYER[0], gzip.compress(data.getvalue(), mtime=0))
        self.layer = layer["digest"]
        if bad == "foreign":
            layer["urls"] = ["https://example.invalid"]
        if bad == "size":
            layer["size"] += 1
        if bad == "type":
            layer["mediaType"] = "text/html"
        config = self.store(
            cache.CONFIG[0],
            dict(
                os="linux",
                architecture=arch if bad != "config" else "other",
                config={
                    "Env": [f"VERSION={version}"],
                    "Volumes": {"/unexpected": {}} if bad == "volume" else {},
                },
                rootfs=dict(type="layers", diff_ids=[digest(data.getvalue())]),
            ),
        )
        manifest = self.store(
            cache.MANIFEST[0],
            dict(
                schemaVersion=2,
                mediaType=cache.MANIFEST[0],
                config=config,
                layers=[layer],
            ),
        )
        manifest["platform"] = dict(os="linux", architecture=arch)
        index = self.store(
            cache.INDEX[0],
            dict(schemaVersion=2, mediaType=cache.INDEX[0], manifests=[manifest]),
        )
        return index["digest"]

    def fetch(self, kind, digest, limit):
        self.calls.append((kind, digest))
        return self.registry[digest]

    def pull(self, replace=None, selector="queue"):
        return cache.prepare(self.w, self.specs, selector, replace, self.fetch)

    def plan(self):
        return cache.plan(self.w, self.specs, ["queue"], "demo")

    def test_operator_and_service_pipe(self):
        # Real CLI parser, framing, lock, workspace and subprocess boundary.
        # Replace only sudo, deployment paths and the network client.
        share = self.tmp / "templates"
        share.mkdir()
        shutil.copy(ROOT / "templates/services.py", share)
        (share / "services.json").write_text(json.dumps({"services": self.specs}))
        program = """
import runpy,sys
from pathlib import Path
root=Path(sys.argv[2])
cli=runpy.run_path(sys.argv[1])
func=cli["image_command"]
func.__globals__.update(CELLS=root,KEYS=root/"keys",HOME=root,TEMPLATES=root/"templates",
                        cfg=lambda r: {"schema":3,"generation":"a"*32})
func(cli["parse"](sys.argv[3:]))
"""
        service = [
            sys.executable,
            "-IB",
            "-c",
            program,
            str(ROOT / "bin/cell"),
            str(self.tmp),
        ]
        argv = "image pull queue:v1 --for demo".split()
        with (
            patch.object(
                cache, "download", side_effect=lambda repo, *a: self.fetch(*a)
            ),
            contextlib.redirect_stdout(io.StringIO()) as result,
        ):
            cache.operator(service, share, cli["parse"](argv), argv, None)
        self.assertIn(self.pin, result.getvalue())
        self.assertEqual(self.plan()[-1]["queue"]["index"], self.pin)

    def test_worker_checkpoint_and_snapshot_retain_blobs(self):
        row = self.pull()
        self.w.checkpoint({"note.txt": b"example"}, "d" * 32, None, "b" * 32)
        self.w.snapshot()
        self.w._prune(self.w._index())
        self.assertEqual(self.plan()[-1]["queue"], row)
        self.assertEqual(
            self.w._verified_index("snapshot")["oci"]["selected"]["queue"], row
        )

    def test_public_cli_and_catalog(self):
        for cmd in ("image pull queue --for demo", "image ls --for demo --json"):
            self.assertEqual(cli["parse"](cmd.split()).name, "demo")
        args = cli["parse"]("run demo --service queue --exec true".split())
        self.assertEqual(args.services, ["queue"])
        specs = runtime["pins"](json.dumps({"services": self.specs}))
        argv = runtime["run_args"]("queue", self.pin, None, specs["queue"])
        self.assertIn("--user=101:102", argv)
        self.assertIn("--network=none", argv)
        self.assertIn("--pull=never", argv)
        for changes in (
            dict(user="0:0"),
            dict(tmpfs={"/dev": 100}),
            dict(worker={"LD_PRELOAD": "tcp://127.0.0.1:9000"}),
            dict(worker={"QUEUE_URL": "https://example.com:9000"}),
            dict(volumes=["/"]),
        ):
            with self.assertRaises(ValueError):
                runtime["pins"](
                    json.dumps(
                        {"services": {"example": dict(specs["queue"], **changes)}}
                    )
                )
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            runtime["selection"](
                dict(queue=specs["queue"], other=specs["queue"]), ["queue", "other"]
            )

    def test_offline_archive_and_private_replay(self):
        row = self.pull()
        self.assertEqual(
            [k for k, d in self.calls], ["manifest", "manifest", "blob", "blob"]
        )
        self.calls.clear()
        self.pull()
        self.assertEqual(self.calls, [])
        self.w._prune(self.w._index())
        saved = {p: p.read_bytes() for p in self.w.path.rglob("*") if p.is_file()}
        self.assertFalse(
            any(
                self.pin.encode() in raw or self.registry[self.layer] in raw
                for raw in saved.values()
            )
        )
        args = cli["parse"]("run demo --incognito --service queue --exec true".split())
        plan = cli["network_plan"]
        with (
            patch.dict(
                plan.__globals__,
                approved_runtime=lambda: None,
                workspace_for=lambda root, c: self.w,
            ),
            patch.object(cache, "catalog", return_value=(self.specs, runtime)),
            patch.object(cache, "download", side_effect=AssertionError),
        ):
            for _ in range(2):
                snapshot, replay = plan(self.root, {}, args, None)
                self.assertIsNone(replay)
                with cache.transfer(snapshot) as stream:
                    header = json.loads(stream.readline())
                    self.assertEqual(header["ids"], {"queue": row["config"]})
                    raw = stream.read()
                with tarfile.open(fileobj=io.BytesIO(raw)) as tar:
                    (image,) = json.load(tar.extractfile("manifest.json"))
                    self.assertEqual(
                        digest(tar.extractfile(image["Config"]).read()), row["config"]
                    )
                    self.assertEqual(
                        tar.extractfile(image["Layers"][0]).read(),
                        self.registry[self.layer],
                    )
        self.assertEqual(
            saved, {p: p.read_bytes() for p in self.w.path.rglob("*") if p.is_file()}
        )
        self.assertEqual(
            list(cache.listing(self.workspace("other"), self.specs))[0]["status"],
            "missing",
        )

    def test_missing_corrupt_revoked_platform(self):
        with self.assertRaisesRegex(ValueError, "cell image pull queue --for demo"):
            self.plan()
        self.pull()
        with (
            patch.object(cache, "native", return_value="other"),
            self.assertRaises(ValueError),
        ):
            self.plan()
        with (
            patch.dict(self.specs["queue"], image="example.com/foo:1@" + self.pin),
            self.assertRaises(ValueError),
        ):
            self.plan()
        oid = self.w._index()["oci"]["blobs"][self.layer][0][0]
        path = self.w.path / "objects" / oid
        path.write_bytes(b"x" * path.stat().st_size)
        with self.assertRaises(ValueError):
            self.plan()
        path.unlink()
        with self.assertRaises(ValueError):
            self.plan()
        self.pull()
        self.plan()

    def test_atomic_update_rollback_and_reuse(self):
        first = self.pull()
        pin2 = self.fixture(version=2)
        self.specs["queue"].update(
            image="registry.example/tools/queue:v2@" + pin2, previous=[self.pin]
        )
        with self.assertRaisesRegex(ValueError, "--replace"):
            self.pull()
        self.calls.clear()
        with (
            patch.object(self.w, "_publish", side_effect=OSError),
            self.assertRaises(OSError),
        ):
            self.pull(self.pin)
        self.assertEqual(self.plan()[-1]["queue"], first)
        self.pull(self.pin)
        self.assertNotIn(("blob", self.layer), self.calls)
        self.calls.clear()
        self.assertEqual(self.pull(pin2, "queue@" + self.pin), first)
        self.assertFalse(self.calls)
        self.specs["queue"]["previous"] = []
        with self.assertRaises(ValueError):
            self.plan()

    def test_invalid_descriptors_never_published(self):
        for bad in ("foreign", "size", "type", "config", "volume"):
            with self.subTest(bad=bad):
                self.specs["queue"]["image"] = (
                    "registry.example/tools/queue:v1@" + self.fixture(bad=bad)
                )
                with self.assertRaises(ValueError):
                    self.pull()
                self.assertTrue(self.w.unused())
        with patch.object(cache, "QUOTA", 4), self.assertRaises(ValueError):
            self.specs["queue"]["image"] = "registry.example/tools/queue:v1@" + self.pin
            self.pull()
        self.assertTrue(self.w.unused())
        self.registry[self.layer] = b"corrupt"
        with self.assertRaisesRegex(ValueError, "digest"):
            self.pull()
        self.assertTrue(self.w.unused())

    def test_import_cannot_launch_before_identity_check(self):
        self.pull()
        stream = io.BytesIO()
        cache.write_archive(stream, *self.plan())
        stream.seek(0)
        start = runtime["start"]
        with (
            patch.dict(start.__globals__, start_engine=lambda w: None),
            patch.dict(start.__globals__, docker=unittest.mock.Mock()) as scope,
        ):
            docker = scope["docker"]
            docker.return_value.stdout = b"wrong"
            with self.assertRaises(runtime["ServiceFailure"]) as failure:
                start(self.tmp, ["queue"], stream)
            self.assertEqual(failure.exception.status, 82)
            self.assertEqual(
                [c.args[0] for c in docker.call_args_list], ["load", "image"]
            )
            self.assertIs(docker.call_args_list[0].kwargs["stdin"], stream)

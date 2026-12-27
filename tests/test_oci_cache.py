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
import cell_oci_cache as cache  # noqa: E402
import cell_pull  # noqa: E402
from cell_workspace import Workspace  # noqa: E402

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
            contextlib.redirect_stderr(io.StringIO()) as progress,
        ):
            cache.operator(service, share, cli["parse"](argv), argv, None)
        self.assertIn(self.pin, result.getvalue())
        self.assertNotIn("Checking", result.getvalue())
        self.assertIn("Checking the workspace cache", progress.getvalue())
        self.assertIn("Image ready", progress.getvalue())
        self.assertEqual(self.plan()[-1]["queue"]["index"], self.pin)

    def test_progress_distinguishes_cached_and_downloaded_layers(self):
        lines = []
        for attempt in range(2):
            lines.clear()
            self.calls.clear()
            cache.prepare(
                self.w, self.specs, "queue", None, self.fetch, progress=lines.append
            )
            self.assertIn("Verified 1 layer", lines[-1])
            if attempt:
                self.assertEqual(self.calls, [])
                self.assertEqual(len(lines), 1)
                self.assertIn("1 cached  ·  0 B downloaded", lines[-1])
            else:
                self.assertIn("Image index", lines[0])
                self.assertIn("Platform manifest", lines[1])
                self.assertIn("Image configuration", lines[2])
                self.assertIn("Layer 1/1", lines[3])
                self.assertIn("0 cached", lines[-1])

    def test_progress_never_claims_failed_download_verified(self):
        lines = []
        self.registry[self.layer] = b"bad"
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            cache.prepare(
                self.w, self.specs, "queue", None, self.fetch, progress=lines.append
            )
        self.assertIn("Layer 1/1", lines[-1])
        self.assertFalse(any("Verified" in line for line in lines))

    def test_oras_bounded_stream(self):
        tool = self.tmp / "oras"
        tool.write_text("#!/bin/sh\nprintf demo\n")
        tool.chmod(0o700)
        pin = digest(b"demo")
        with patch.object(shutil, "which", return_value=str(tool)):
            self.assertEqual(cache.download("example", "blob", pin, 4), b"demo")
            with self.assertRaisesRegex(ValueError, "ORAS"):
                cache.download("example", "blob", pin, 3)
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                cache.download("example", "blob", digest(b"other"), 4)

    def test_local_catalog_extends_without_replacing(self):
        share = self.tmp / "templates"
        share.mkdir()
        shutil.copy(ROOT / "templates/services.py", share)
        (share / "services.json").write_text(json.dumps({"services": self.specs}))
        path = share / "services.local.json"
        obj = dict(self.specs["queue"], image="example.org/db:v1@" + self.pin)
        path.write_text(json.dumps({"services": {"db": obj}}))
        self.assertEqual(set(cache.catalog(share)[0]), {"db", "queue"})
        for extra in (
            {"queue": obj},
            {"db": self.specs["queue"]},
            {"db": dict(obj, user="0:0")},
        ):
            path.write_text(json.dumps({"services": extra}))
            with self.assertRaises(ValueError):
                cache.catalog(share)

    def test_temporary_services_keep_cache_without_saved_database(self):
        from cell_environment import plan

        network = cli["network_plan"]
        self.specs["queue"].update(tmpfs={"/data": 32}, volumes={"db": "/data"})
        self.pull()
        with patch.dict(
            network.__globals__, service_catalog=lambda: (self.specs, runtime)
        ):
            for temporary in (True, False):
                extra = ["--temporary-services"] if temporary else []
                args = cli["parse"](
                    [
                        "run",
                        "demo",
                        "--service",
                        "queue",
                        "--volume",
                        *extra,
                        "--exec",
                        "true",
                    ]
                )
                snapshot, _ = network(self.root, {}, args, self.w)
                spec = snapshot[2]["queue"]
                self.assertEqual(spec["tmpfs"], {"/data": 32})
                self.assertEqual(spec["volumes"], {} if temporary else {"db": "/data"})
                self.assertTrue(args.volume)
        for mode in (
            "--temporary-services",
            "--incognito --service redis --temporary-services",
        ):
            with self.assertRaises(ValueError):
                cli["parse"](["run", "demo", *mode.split(), "--exec", "true"])
        for mode, storage in (("", "workspace"), ("--temporary-services", "temporary")):
            args = cli["parse"](
                ["run", "demo", "--service", "postgres", *mode.split(), "--plan"]
            )
            self.assertEqual(
                plan(ROOT / "templates", args)["services"][0]["storage"], storage
            )

    def test_progress_wait_and_partial_reads(self):
        meter = cell_pull.Transfer(2 * 1024**2)
        with patch("time.monotonic", return_value=meter.started + 7):
            self.assertIn("Waiting for registry", meter.line())
            payload = b"x" * 1024**2
            self.assertEqual(meter.read(io.BytesIO(payload), len(payload)), payload)
            self.assertIn("1.0 MiB / 2.0 MiB  50%", meter.line())
            self.assertIn("7s", meter.line())
            meter.total = None
            self.assertNotIn("%", meter.line())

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

    def test_prepared_archive_is_independent_of_compose_order(self):
        first = self.pull()
        raw = b'{"architecture":"arm64","variant":"fixture"}'
        other = digest(raw)
        second = dict(first, config=other, sizes={**first["sizes"], other: len(raw)})
        images = {"first": first, "second": second}
        by_digest = {**self.registry, other: raw}
        results = []
        with patch.object(cache, "_read", side_effect=lambda w, b, d, n: by_digest[d]):
            for rows in (images, dict(reversed(list(images.items())))):
                data = io.BytesIO()
                snapshot = (None, None, {}, rows)
                cache.write_archive(data, *snapshot, images_only=True)
                results.append((cache.image_key(snapshot), data.getvalue()))
        self.assertEqual(*results)

    def test_prepared_layer_identity_and_metadata_only_launch(self):
        row = self.pull()
        snapshot = self.plan()
        specs = snapshot[2]
        specs["queue"]["env"] = {"SITE": "private-fixture"}
        out = io.BytesIO()
        cache.write_archive(out, *snapshot, images_only=True)
        self.assertNotIn(b"private-fixture", out.getvalue())
        self.assertEqual(json.loads(out.getvalue().split(b"\n", 1)[0]), [row["config"]])
        key = cache.image_key(snapshot)
        self.assertEqual(cache.image_key((None, None, {}, snapshot[3])), key)
        for field in ("manifest", "index", "config", "arch", "layers"):
            changed = dict(row, **{field: ["other"] if field == "layers" else "other"})
            self.assertNotEqual(
                cache.image_key((None, None, specs, {"queue": changed})), key
            )
        stage = cli["stage_services"]
        with (
            patch.dict(
                stage.__globals__,
                guest=unittest.mock.Mock(),
                TEMPLATES=ROOT / "templates",
            ) as env,
            patch.object(cache, "transfer", side_effect=AssertionError),
        ):
            stage(self.root, snapshot, cached=True)
            call = env["guest"].call_args
            self.assertEqual(call.args[-2:], ("cached-services", "queue"))
            self.assertEqual(
                json.loads(call.kwargs["input"]),
                dict(services=specs, ids={"queue": row["config"]}),
            )

    def test_prepared_inventory_fails_closed_without_any_container_launch(self):
        row = self.pull()
        image = row["config"].encode()
        load = runtime["load_images"]
        for inventory in (
            (b"unexpected",),
            (image, b"container"),
            (image, b"", b"volume"),
            (image, b"", b"", b"other"),
            (image, b"", b"", image),
        ):
            docker = unittest.mock.Mock(
                side_effect=[unittest.mock.Mock(stdout=v) for v in inventory]
            )
            with patch.dict(load.__globals__, docker=docker):
                if inventory[-1] == image:
                    load(None, [row["config"]], True)
                else:
                    with self.assertRaises(runtime["ServiceFailure"]):
                        load(None, [row["config"]], True)
            self.assertTrue(
                all(
                    c.args[0] in ("image", "volume", "ps")
                    for c in docker.call_args_list
                )
            )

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

"""Offline CLI integration tests. No real cells, credentials or VM boots."""

import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
cli = runpy.run_path(str(ROOT / "bin/cell"))
env = cli["dispatch"].__globals__
res = cli["cell_resources"]
wb = cli["cell_workbench"]
G = res.GIB


class Management(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.home / "cells/demo"
        for d in ("cells/demo/state", "logs", "keys", "home", "lima", "templates"):
            (self.home / d).mkdir(parents=True)
        self.templates = self.home / "templates"
        self.digest = "a" * 64
        self.new = "b" * 64
        self.folio = "c" * 64
        self.layer = b"demo"
        self.sha = hashlib.sha256(self.layer).hexdigest()
        self.image = {"layers": [[self.sha, len(self.layer)]], "tree": "1" * 64}
        self.pins = {}
        for digest, version, family in [
            (self.digest, "1.9.0", "purple"),
            (self.new, "1.10.0", "purple"),
            (self.folio, "0.1.0", "folio"),
        ]:
            self.pins[digest] = dict(
                amd64=self.image, arm64=self.image, version=version, family=family
            )
            (self.home / "home" / ("workbench-" + digest)).write_bytes(self.layer)
        self.registry = self.templates / "workbench-images.json"
        self.registry.write_text(json.dumps(self.pins))
        self.conf = self.root / "config.json"
        self.config = dict(
            schema=3,
            name="demo",
            model="local/qwen",
            local_digest="a" * 64,
            generation="f" * 32,
            ssh=5011,
            port=5012,
            workbench=self.digest,
        )
        self.conf.write_text(json.dumps(self.config))
        self.output = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.lima = Mock()
        self.state = Mock(return_value="Stopped")
        self.enterContext(
            patch.dict(
                env,
                HOME=self.home,
                TEMPLATES=self.templates,
                CELLS=self.home / "cells",
                KEYS=self.home / "keys",
                state=self.state,
                lima=self.lima,
                disposable_state=Mock(return_value="missing"),
            )
        )
        self.enterContext(patch.dict(os.environ, CELL_DEDICATED=""))

    def command(self, *args):
        return cli["dispatch"](cli["parse"](list(args)))

    def test_missing_incognito_cell_fails_before_start_without_creating_it(self):
        shutil.copy(ROOT / "templates/networks.json", self.templates)
        for mode in (["--shell"], ["--exec", "true"]):
            with (
                self.subTest(mode=mode),
                self.assertRaisesRegex(
                    cli["CellConfigError"],
                    "No cell named absent.*Incognito requires an existing cell.*cell ls.*cell new absent",
                ),
            ):
                self.command(
                    "run", "absent", "--network", "staging", "--incognito", *mode
                )
        with self.assertRaisesRegex(
            cli["CellConfigError"], "No cell named absent.*cell ls"
        ):
            self.command("inspect", "absent")
        self.assertFalse((self.root.parent / "absent").exists())
        self.lima.assert_not_called()
        self.state.assert_not_called()

    def test_default_list_uses_one_inventory_and_shows_disposable_session(self):
        peer = self.root.parent / "peer"
        peer.mkdir()
        config = dict(self.config, name="peer", generation="0" * 32)
        (peer / "config.json").write_text(json.dumps(config))
        vm = cli["vm_name"](cli["private_vm"](peer, config).name)
        (self.home / "lima" / vm).mkdir()
        self.lima.return_value.stdout = (
            f"cell-demo Stopped\ncell-peer Stopped\n{vm} Running\n"
        )
        with patch.dict(
            env,
            disposable_state=cli["disposable_state"],
            cfg=lambda d: dict(
                config if d == peer else self.config, expires=1900000000
            ),
        ):
            self.command()
        self.lima.assert_called_once()
        self.assertIn("demo Stopped expires", self.output.getvalue())
        self.assertIn("peer Disposable Running expires", self.output.getvalue())

    def test_empty_list_is_silent_for_pipes(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(env, CELLS=Path(folder)),
        ):
            self.command()
            self.assertEqual(self.output.getvalue(), "")
            with patch.object(self.output, "isatty", return_value=True):
                self.command("ls")
            self.assertIn("cell new NAME", self.output.getvalue())
        self.lima.assert_not_called()

    def test_operator_preview_expands_examples_without_paths_or_mutation(self):
        wrapper = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))
        for family in ("acme", "purple", "folio"):
            source = ROOT / "images" / family / "cell.toml"
            with (
                patch.object(
                    sys,
                    "argv",
                    [
                        "cell",
                        "cell",
                        "/fake/launch",
                        "new",
                        "example",
                        "--config",
                        str(source),
                        "--dry-run",
                    ],
                ),
                patch("os.execv") as handoff,
            ):
                wrapper["main"]()
            forwarded = handoff.call_args.args[1]
            self.assertNotIn(str(source), forwarded)
            self.assertIn("--dry-run", forwarded)
            args = cli["parse"](forwarded[forwarded.index("new") :])
            self.assertEqual(args.model, cli["MODEL"])
            with (
                patch.dict(env, TEMPLATES=ROOT / "templates"),
                patch.object(res, "plan", return_value=res.DEFAULT),
            ):
                cli["dispatch"](args)
        self.assertFalse((self.home / "cells/example").exists())
        self.lima.assert_not_called()

    def seed_inventory(self):
        shutil.copyfile(
            ROOT / "templates/workbench.py", self.templates / "workbench.py"
        )
        lima = self.home / "lima"
        base = lima / cli["BASE"]
        base.mkdir()
        (base / "disk").write_bytes(b"clean")
        (base / "lima.yaml").write_bytes(b"settings")
        (self.home / "logs/workspace-v3.ready").write_bytes(b"3\n")
        inventory = {cli["BASE"]: "Stopped", "cell-demo": "Stopped"}
        self.inventory = Mock(side_effect=inventory.copy)
        env["vm_states"] = self.inventory
        self.state.side_effect = lambda vm: inventory.get(vm, "missing")

        def operate(action, *args, **kwargs):
            if action == "clone":
                source, name = args[:2]
                self.assertEqual(inventory[source], "Stopped")
                (lima / name).mkdir()
                for fn in ("disk", "lima.yaml"):
                    shutil.copyfile(lima / source / fn, lima / name / fn)
                inventory[name] = "Stopped"
            elif action == "rename":
                source, name = args
                # Lima 2.2.1 creates a new directory and moves each file.
                (lima / name).mkdir(mode=0o700)
                for item in (lima / source).iterdir():
                    item.rename(lima / name / item.name)
                (lima / source).rmdir()
                inventory[name] = inventory.pop(source)
            else:
                self.assertEqual(action, "delete")
                shutil.rmtree(lima / args[-1])
                del inventory[args[-1]]

        self.lima.side_effect = operate

        def start(root, c, *, block_gateway=False, shares=None):
            self.assertTrue(block_gateway)
            self.assertIsNone(shares)
            inventory[cli["vm_name"](root.name)] = "Running"

        def install(root, c):
            (lima / cli["vm_name"](root.name) / "disk").write_bytes(b"verified worker")

        self.enterContext(patch.object(sys, "platform", "darwin"))
        self.enterContext(
            patch.object(
                cli["cell_stop"], "listening", return_value=contextlib.nullcontext()
            )
        )
        self.enterContext(
            patch.object(
                cli["cell_watchdog"], "guard", return_value=contextlib.nullcontext()
            )
        )
        self.enterContext(
            patch.dict(
                env,
                start_vm=start,
                stop_vm=lambda vm: inventory.update({vm: "Stopped"}),
                check_guest=Mock(side_effect=install),
                guest=Mock(),
                gateway=Mock(side_effect=AssertionError("provider")),
                workspace_for=Mock(side_effect=AssertionError("workspace")),
            )
        )
        return inventory, lima / "cellimg-purple"

    @unittest.skipUnless(
        sys.platform == "darwin" and shutil.which("limactl"), "requires macOS Lima"
    )
    def test_lima_template_identity_on_real_stopped_rename(self):
        # Tiny fake media, private inventory, no network or VM boot.
        # Keep the computed SSH control socket under macOS's path limit.
        lima = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT)))
        source = lima / "cellp-00000000000000000000"
        target = lima / "cellimg-folio"
        source.mkdir()
        (source / "disk").write_bytes(b"fixture")
        (source / "basedisk").write_bytes(b"fixture")
        arch = "aarch64" if os.uname().machine == "arm64" else "x86_64"
        (source / "lima.yaml").write_text(
            f'vmType: vz\narch: {arch}\nimages:\n- location: "/nonexistent.img"\nmounts: []\n'
        )
        life, seed = cli["life"], cli["cell_seed"]
        generation = "0" * 32
        life.claim(source, generation)
        self.assertTrue(life.owned(source, generation))
        before = seed.transfer_identity(source)
        subprocess.run(
            [
                "limactl",
                "rename",
                source.name,
                target.name,
                "--tty=false",
                "--start=false",
            ],
            env=dict(os.environ, LIMA_HOME=str(lima), HOME=str(self.home)),
            check=True,
            capture_output=True,
            timeout=15,
        )
        self.assertTrue(life.absent(source))
        self.assertEqual(before, seed.transfer_identity(target))
        seed.publish(target, "fixture")
        (target / ".cell-owner").unlink()
        self.assertEqual(seed.loaded(target), ("fixture", target.stat().st_dev))

    def test_pre_reboot_template_and_base_match_only_on_one_volume(self):
        inv, path = self.seed_inventory()
        seed = cli["cell_seed"]
        self.command("image", "prepare", "demo")
        marker = seed.marker(path)
        record = json.loads(marker.read_bytes())
        # Reconstruct the exact v1 marker and base digest from an earlier boot.
        previous = self.home.stat().st_dev + 1
        base = seed.snapshot(path.parent / cli["BASE"])
        stamp = seed.identity(self.home / "logs/workspace-v3.ready")
        for entry in [*record["storage"].values(), *base.values(), stamp]:
            if entry is not None:
                entry[0] = previous
        record["key"] = seed.SHA(
            seed.encode(
                dict(
                    version=1,
                    arch=seed.platform.machine(),
                    base=base,
                    stamp=stamp,
                    image=self.config["workbench"],
                    slot=self.config.get("workbench_slot", False),
                    resources=self.config.get("resources"),
                )
            )
        )
        saved = json.dumps(record).encode()
        marker.write_bytes(saved)
        self.command("image", "prepare", "demo")
        self.assertEqual(env["check_guest"].call_count, 1)
        self.assertEqual(cli["clone_source"](self.config, inv), path.name)
        self.assertEqual(marker.read_bytes(), saved)
        # Partial device changes, replacement files and modified metadata still fail.
        for field in range(4):
            changed = json.loads(saved)
            changed["storage"]["disk"][field] += 1
            marker.write_text(json.dumps(changed))
            with self.assertRaisesRegex(ValueError, "identity"):
                cli["clone_source"](self.config, inv)
            with self.assertRaisesRegex(ValueError, "identity"):
                self.command("image", "prepare", "demo", "--clear")
        marker.write_bytes(saved)
        original = seed.identity

        def foreign_disk(file, **kwargs):
            item = original(file, **kwargs)
            if file == path / "disk":
                item[0] = previous
            return item

        with patch.object(seed, "identity", foreign_disk):
            with self.assertRaisesRegex(ValueError, "different devices"):
                cli["clone_source"](self.config, inv)
        stamp_path = self.home / "logs/workspace-v3.ready"
        os.utime(stamp_path, ns=(stamp[-1], stamp[-1] + 1_000_000_000))
        self.assertEqual(cli["clone_source"](self.config, inv), cli["BASE"])
        self.command("image", "prepare", "demo", "--clear")
        self.assertFalse(path.exists())

    def test_prepared_services_and_distinct_worker_configurations(self):
        inv, path = self.seed_inventory()
        self.command("image", "prepare", "demo")
        other = dict(self.config, resources=res.DEFAULT)
        cli["prepare_image"](self.root, other, False)
        self.assertNotEqual(cli["clone_source"](other, inv), path.name)
        self.assertEqual(cli["clone_source"](self.config, inv), path.name)
        selected = dict(self.config, _image_set="1" * 64, _service_boot=True)
        with patch.dict(env, stage_services=Mock()) as scope:
            cli["prepare_image"](self.root, selected, False, ("snapshot",))
            scope["stage_services"].assert_called_once_with(
                cli["private_vm"](self.root, selected), ("snapshot",), prime=True
            )
        name = cli["clone_source"](selected, inv)
        self.assertNotEqual(name, path.name)
        self.assertTrue(selected["_images_ready"])
        mismatch = dict(self.config, _image_set="2" * 64)
        self.assertEqual(cli["clone_source"](mismatch, inv), path.name)
        self.assertNotIn("_images_ready", mismatch)
        cli["prepare_image"](self.root, selected, True, ("snapshot",))
        self.assertNotIn(name, inv)
        self.assertTrue(path.exists())

    def test_template_reuse_with_mount_and_cache_invalidation(self):
        inv, path = self.seed_inventory()
        self.command("image", "prepare", "demo")
        self.command("image", "prepare", "demo")
        self.assertEqual(env["check_guest"].call_count, 1)
        env["guest"].assert_called_once()
        self.assertEqual(env["guest"].call_args.args[-1], "prepare")
        self.assertTrue(env["guest"].call_args.kwargs["no_start"])
        self.assertEqual(inv[path.name], "Stopped")
        self.assertFalse((path / ".cell-owner").exists())
        target = cli["private_vm"](self.root, self.config)
        shares = Mock()
        shares.settings.return_value = "fixture-share"
        self.inventory.reset_mock()
        self.state.reset_mock()
        with cli["disposable_clone"](target, self.config, shares=shares):
            self.inventory.assert_called_once_with()
            self.assertNotIn(path.name, [c.args[0] for c in self.state.call_args_list])
            self.state.assert_called_with(cli["vm_name"](target.name))
            args = self.lima.call_args.args
            self.assertEqual(args[:2], ("clone", path.name))
            self.assertIn("fixture-share", args)
            self.assertIn(cli["cell_network"].VZ_CLONE, args)
            disk = path.parent / cli["vm_name"](target.name) / "disk"
            self.assertEqual(disk.read_bytes(), b"verified worker")
            disk.write_bytes(b"user changes")
        self.assertEqual((path / "disk").read_bytes(), b"verified worker")
        for key, value in (
            ("workbench", self.new),
            ("workbench_slot", True),
            ("resources", res.DEFAULT),
        ):
            self.assertEqual(
                cli["clone_source"]({**self.config, key: value}, inv), cli["BASE"]
            )
        (path.parent / cli["BASE"] / "disk").write_bytes(b"new base")
        self.assertEqual(cli["clone_source"](self.config, inv), cli["BASE"])
        self.command("image", "prepare", "demo", "--clear")
        self.assertFalse(path.exists())
        self.assertTrue((path.parent / cli["BASE"]).exists())

    def test_failed_template_move_cannot_be_adopted_or_clear_another_generation(self):
        inv, path = self.seed_inventory()
        operate = self.lima.side_effect

        def replace_disk(action, *args, **kw):
            operate(action, *args, **kw)
            if action == "rename":
                shutil.copyfile(path / "disk", path / "copy")
                (path / "copy").replace(path / "disk")

        self.lima.side_effect = replace_disk
        with self.assertRaisesRegex(ValueError, "files changed"):
            self.command("image", "prepare", "demo")
        self.assertFalse((path / ".cell-template").exists())
        with self.assertRaisesRegex(ValueError, "Unfinished"):
            self.command("image", "prepare", "demo")
        self.assertEqual(cli["clone_source"](self.config, inv), cli["BASE"])
        marker = path / ".cell-owner"
        data = marker.read_bytes()
        marker.write_bytes(data.replace(b"f" * 32, b"a" * 32))
        with self.assertRaises(FileNotFoundError):
            self.command("image", "prepare", "demo", "--clear")
        self.assertTrue(path.exists())
        marker.write_bytes(data)
        self.command("image", "prepare", "demo", "--clear")
        self.assertNotIn(path.name, inv)
        self.assertFalse(path.exists())

    def test_template_failure_cleans_up_and_rejects_unowned_or_tampered_seed(self):
        inv, path = self.seed_inventory()
        install = env["check_guest"].side_effect
        env["check_guest"].side_effect = ValueError("failed install")
        with self.assertRaisesRegex(ValueError, "failed install"):
            self.command("image", "prepare", "demo")
        self.assertFalse(path.exists())
        self.assertFalse(any(vm.startswith("cellp-") for vm in inv))
        env["check_guest"].side_effect = install
        self.command("image", "prepare", "demo")
        inv[path.name] = "Running"
        with self.assertRaisesRegex(ValueError, "stopped"):
            cli["clone_source"](self.config, inv)
        inv[path.name] = "Stopped"
        (path / "disk").write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "identity"):
            cli["clone_source"](self.config, inv)
        with self.assertRaisesRegex(ValueError, "identity"):
            self.command("image", "prepare", "demo", "--clear")
        self.assertTrue(path.exists())

    def test_installed_templates_are_pinned_and_inspection_is_offline(self):
        files = cli["cell_release"].runtime_files(ROOT, ROOT / "bin")
        with (
            patch.dict(env, TEMPLATES=ROOT / "templates", SHARE=ROOT),
            patch.object(sys, "platform", "darwin"),
        ):
            self.command("template", "ls", "--json")
            rows = json.loads(self.output.getvalue())
            self.assertEqual([r["template"] for r in rows], ["acme", "folio", "purple"])
            self.assertEqual(rows[0]["image"], "base")
            for row in rows:
                name = row["template"]
                self.assertIn(f"images/{name}/cell.toml", files)
                self.assertEqual(row["model"], cli["NEAR_ALIASES"]["1214"])
                self.assertEqual(row["resources"], res.DEFAULT)
                if name != "acme":
                    self.assertRegex(row["image"], r"^sha256:[0-9a-f]{64}$")
                    self.assertTrue(row["worker"].startswith(name + ":"))
                    self.assertIs(row["cached"], False)
            with patch.dict(os.environ, CELL_DEDICATED="demo"):
                self.output.seek(0)
                self.output.truncate()
                self.command("template", "inspect", "folio", "--json")
                self.assertEqual(json.loads(self.output.getvalue()), rows[1])
            with patch.object(sys, "platform", "linux"):
                self.assertEqual(
                    cli["template_request"]("reading", "folio").model, cli["MODEL"]
                )
                self.assertEqual(
                    cli["template_request"]("reading", "folio", local=True).model,
                    "local/qwen",
                )
        self.lima.assert_not_called()
        self.state.assert_not_called()

    def folio_fixture(self):
        (self.home / "logs/workspace-v3.ready").write_bytes(b"3\n")
        recipe = self.home / "images/folio/cell.toml"
        recipe.parent.mkdir(parents=True)
        recipe.write_text(f'image = "sha256:{self.folio}"\nmodel = "1214"\ncpus = 3\n')
        self.state.side_effect = lambda vm: (
            "Stopped" if vm == cli["BASE"] or self.lima.called else "missing"
        )
        self.enterContext(
            patch.dict(
                env,
                SHARE=self.home,
                rotation=Mock(),
                port=lambda used: 5100 + len(used),
            )
        )
        self.enterContext(patch.object(cli["cell_linux"], "isolate"))
        self.enterContext(patch("os.cpu_count", return_value=8))
        return self.home / "cells/reading"

    def test_first_run_and_resume_by_project_name(self):
        root = self.folio_fixture()
        pins = dict(
            compose="a" * 64,
            gateway="b" * 64,
            modelLaunch="c" * 64,
            gatewayLaunch="d" * 64,
        )
        policy = dict(
            compose=[pins["compose"]], gateway=[pins["gateway"]], deployments=[pins]
        )
        (self.home / "policy.json").write_text(json.dumps({cli["MODEL"]: policy}))
        operator = runpy.run_path(str(ROOT / "bin/cell_opencode.py"))["main"]
        opened = []

        def service(cmd, **kwargs):
            # Use the real creation handler, with the test's local Lima inventory.
            self.assertEqual(cmd[-4:], ["new", "reading", "--ensure-template", "folio"])
            self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
            self.command(*cmd[-4:])
            return subprocess.CompletedProcess(cmd, 0)

        def worker(folder, config, request):
            self.assertEqual(folder, root)
            self.assertEqual(config["workbench"], self.folio)
            self.assertEqual(request.program, ["true"])
            workspace = cli["open_workspace"](folder, config, request)
            self.assertEqual(workspace.label, "default")
            opened.append((config["generation"], workspace.id))

        def start(*options):
            argv = [
                "operator",
                "cell",
                "/fixture/launch",
                "run",
                "reading",
                *options,
                "--exec",
                "true",
            ]
            with patch.object(sys, "argv", argv):
                operator()

        with (
            patch.object(sys, "platform", "darwin"),
            patch("subprocess.run", side_effect=service) as setup,
            patch("cell_key_operator.prepare", return_value=None),
            patch.dict(
                operator.__globals__,
                check_recording=Mock(),
                worker_handoff=lambda _, request, key: cli["launch"](root, request),
            ),
            patch.dict(env, launch_worker=worker),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            self.assertFalse(root.exists())
            start("-t", "folio")
            start()
            setup.assert_called_once()
            self.lima.assert_called_once()
        self.assertEqual(len(opened), 2)
        self.assertEqual(opened[0], opened[1])

    def test_template_creation_repeat_and_mismatch(self):
        root = self.folio_fixture()
        self.enterContext(patch.dict(env, policy=lambda model: dict(model=model)))
        cmd = ["new", "reading", "--ensure-template", "folio", "--offline"]
        with contextlib.redirect_stderr(io.StringIO()) as status:
            self.command(*cmd)
            self.assertIn("Created reading from folio", status.getvalue())
            c = cli["cfg"](root)
            self.assertEqual(c["workbench"], self.folio)
            self.assertEqual(c["resources"]["cpus"], 3)
            self.assertEqual(c["model"], "local/qwen")
            self.command(*cmd)
            self.lima.assert_called_once()
            for field, changed in [
                ("resources", dict(resources=res.DEFAULT)),
                ("model", dict(model=cli["NEAR_ALIASES"]["1214"])),
                ("image", dict(workbench=self.digest)),
            ]:
                with (
                    self.subTest(field),
                    patch.dict(env, cfg=Mock(return_value=c | changed)),
                ):
                    with self.assertRaisesRegex(ValueError, "different " + field):
                        self.command(*cmd)
                    with self.assertRaisesRegex(ValueError, "different " + field):
                        cli["launch"](
                            root,
                            cli["parse"](
                                ["run", "reading", "--local-only", "-t", "folio"]
                            ),
                        )
            self.assertEqual(cli["cfg"](root), c)
            self.lima.assert_called_once()

    def test_creation_binds_new_vm_and_disposable_clone_to_identical_limits(self):
        (self.home / "logs/workspace-v3.ready").write_bytes(b"3\n")
        inventory = {cli["BASE"]: "Stopped"}
        env["vm_states"] = inventory.copy

        def operate(action, *args, **kw):
            if action == "clone":
                vm = args[1]
                inventory[vm] = "Stopped"
                (self.home / "lima" / vm).mkdir()
            else:
                self.assertEqual(action, "delete")
                vm = args[-1]
                (self.home / "lima" / vm / ".cell-owner").unlink()
                (self.home / "lima" / vm).rmdir()
                del inventory[vm]

        self.lima.side_effect = operate
        self.state.side_effect = lambda vm: inventory.get(vm, "missing")
        with (
            patch.dict(
                env,
                rotation=Mock(),
                KEYS=self.home / "keys",
                port=lambda used: 5100 + len(used),
                policy=lambda model: dict(model=model),
            ),
            patch.object(cli["cell_linux"], "isolate"),
        ):
            self.command(
                "new",
                "book",
                "--offline",
                "--image",
                "folio",
                "--disk",
                "96GiB",
                "--scratch",
                "3",
            )
            root = self.home / "cells/book"
            c = cli["cfg"](root)
            self.assertEqual(c["workbench"], self.folio)
            self.assertEqual(c["resources"]["scratch"], 3)
            with cli["disposable_clone"](cli["private_vm"](root, c), c):
                pass
        clones = [
            call.args for call in self.lima.call_args_list if call.args[0] == "clone"
        ]
        self.assertEqual(len(clones), 2)
        for args in clones:
            self.assertIn("--mount-none", args)
            self.assertEqual(list(args[-3:]), ["--cpus=4", "--memory=8", "--disk=96"])

    def test_corrupt_same_length_layer_cannot_be_selected(self):
        (self.home / "home" / ("workbench-" + self.new)).write_bytes(b"oops")
        for args in [("images", "verify", "purple"), ("upgrade", "demo")]:
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                self.command(*args)
        self.assertEqual(json.loads(self.conf.read_bytes()), self.config)

    def test_plan_interrupted_switch_and_rollback_preserve_data(self):
        (self.home / "logs/workspace-v3.ready").write_bytes(b"3\n")
        before = self.conf.read_bytes()
        workspace = self.root / "workspace.enc"
        workspace.write_bytes(b"saved work")
        self.command("system", "upgrade", "demo", "--dry-run", "--json")
        plan = json.loads(self.output.getvalue())
        self.assertEqual(plan["problems"], [])
        self.assertEqual(plan["target"], "sha256:" + self.new)
        self.assertEqual(plan["rollback"], "sha256:" + self.digest)
        self.assertEqual(self.conf.read_bytes(), before)
        with (
            patch("os.replace", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.command("upgrade", "demo")
        self.assertEqual(self.conf.read_bytes(), before)
        self.command("upgrade", "demo")
        self.output.seek(0)
        self.output.truncate()
        self.command("image", "rollback", "demo", "--dry-run", "--json")
        self.assertEqual(json.loads(self.output.getvalue())["target"], plan["rollback"])
        self.assertEqual(json.loads(self.conf.read_bytes())["workbench"], self.new)
        self.command("rollback", "demo")
        self.assertEqual(workspace.read_bytes(), b"saved work")
        self.assertEqual(json.loads(self.conf.read_bytes())["workbench"], self.digest)

    def test_signed_worker_transfer_and_tamper(self):
        from cryptography.hazmat.primitives.serialization import (
            Encoding,
            PrivateFormat,
            PublicFormat,
            NoEncryption,
        )
        from cell_audit import signed

        release = cli["cell_release"]
        key = cli["Ed25519PrivateKey"].generate()
        (self.home / "base.pub").write_bytes(
            key.public_key().public_bytes(
                Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
            )
        )
        runtime = {"templates/workbench-images.json": release.digest(self.registry)}
        (self.home / "base.signed").write_bytes(
            signed(dict(format="cell-local-base-v1", image={}, runtime=runtime), key)
        )
        signing = self.home / "test-key"
        signing.write_bytes(
            key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        )
        sig = subprocess.check_output(
            [
                sys.executable,
                "-IB",
                str(ROOT / "scripts/sign-base.py"),
                "--workers",
                str(self.registry),
                str(signing),
            ]
        )
        with patch.dict(os.environ, CELL_OPERATOR=""):
            with self.assertRaisesRegex(ValueError, "Unsigned worker"):
                self.command("upgrade", "demo")
            path = self.home / "workers.signed"
            path.write_bytes(sig)
            self.command("images", "verify", "purple")
            self.command("upgrade", "demo")
            self.command("rollback", "demo")
            with tempfile.TemporaryDirectory() as target:
                target = Path(target)
                (target / "home").mkdir()
                for file in (
                    "base.pub",
                    "base.signed",
                    "workers.signed",
                    "workbench-images.json",
                ):
                    shutil.copyfile(
                        (
                            self.registry
                            if file.startswith("workbench")
                            else self.home / file
                        ),
                        target / file,
                    )
                release.worker_approval(target, target)
                wb.receive(
                    target,
                    target,
                    io.BytesIO(self.new.encode() + self.layer + b"DONE"),
                    framed=True,
                )
                wb.verify_cached(target, target, self.new)
                (target / "workbench-images.json").write_bytes(
                    self.registry.read_bytes() + b" "
                )
                with self.assertRaises(ValueError):
                    release.worker_approval(target, target)
            path.write_bytes(b"{}")
            with self.assertRaisesRegex(ValueError, "signature"):
                self.command("upgrade", "demo")

    def test_list_and_upgrade_by_numeric_version_then_rollback(self):
        (self.home / "logs/workspace-v3.ready").write_bytes(b"3\n")
        self.command("images", "--json")
        self.assertTrue(
            all(row["cached"] for row in json.loads(self.output.getvalue())["images"])
        )
        self.command("upgrade", "demo")
        updated = json.loads(self.conf.read_bytes())
        self.assertEqual(updated["workbench"], self.new)
        self.assertEqual(wb.worker_path(updated), "/opt/worker-" + self.new)
        self.command("upgrade", "demo")
        self.command("rollback", "demo")
        old = json.loads(self.conf.read_bytes())
        self.assertEqual(old["workbench"], self.digest)
        self.assertEqual(wb.worker_path(old), "/opt/worker")
        self.assertEqual(old["generation"], self.config["generation"])
        with self.assertRaisesRegex(ValueError, "No previous"):
            self.command("rollback", "demo")
        self.lima.assert_not_called()

    def test_switch_between_base_and_folio(self):
        self.command("upgrade", "demo", "--image", "base")
        self.assertNotIn("workbench", json.loads(self.conf.read_bytes()))
        self.command("upgrade", "demo", "--image", "folio:0.1.0")
        self.assertEqual(json.loads(self.conf.read_bytes())["workbench"], self.folio)
        self.command("rollback", "demo")
        self.assertNotIn("workbench", json.loads(self.conf.read_bytes()))

    def test_reject_unauthorized_or_unavailable_image(self):
        (self.home / "home" / ("workbench-" + self.new)).unlink()
        for selector in ("purple", "purple:latest", "sha256:" + "0" * 64, "unreviewed"):
            with self.assertRaises(ValueError):
                self.command("upgrade", "demo", "--image", selector)
        (self.home / "base.pub").touch()
        with self.assertRaisesRegex(ValueError, "Unsigned"):
            self.command("upgrade", "demo", "--image", "folio")
        self.assertEqual(json.loads(self.conf.read_bytes()), self.config)

    def test_active_vm_refuses_edits(self):
        self.state.return_value = "Running"
        for command in ("resize", "upgrade", "rollback"):
            with self.assertRaisesRegex(ValueError, "stop demo"):
                self.command(command, "demo")
        self.lima.assert_not_called()

    def test_resize_failed_readback_blocks_sessions_then_resumes(self):
        self.lima.return_value.stdout = json.dumps(
            dict(cpus=4, memory=8 * G, disk=64 * G)
        )
        with self.assertRaisesRegex(cli["StartupError"], "incomplete"):
            self.command("resize", "demo", "--scratch", "3GiB", "--disk", "96")
        self.assertEqual(json.loads(self.conf.read_bytes()), self.config)
        with self.assertRaisesRegex(ValueError, "interrupted resize"):
            self.command("upgrade", "demo")
        with self.assertRaisesRegex(ValueError, "pending resize"):
            self.command("resize", "demo", "--disk", "100")
        self.lima.return_value.stdout = json.dumps(
            dict(cpus=4, memory=8 * G, disk=96 * G)
        )
        self.command("resize", "demo")
        c = json.loads(self.conf.read_bytes())
        self.assertEqual(c["resources"], dict(cpus=4, memory=8, disk=96, scratch=3))
        self.assertEqual(
            self.lima.call_args_list[0].args,
            ("edit", "cell-demo", "--tty=false", "--start=false", *res.flags(c)),
        )
        with self.assertRaisesRegex(ValueError, "shrink"):
            self.command("resize", "demo", "--disk", "64")
        self.assertFalse((self.root / "state/resize.json").exists())

    def test_cancel_only_when_the_saved_vm_limits_are_intact(self):
        pending = self.root / "state/resize.json"
        pending.write_text(json.dumps(res.DEFAULT | dict(disk=96)))
        self.lima.return_value.stdout = json.dumps(
            dict(cpus=4, memory=8 * G, disk=96 * G)
        )
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.command("resize", "demo", "--cancel")
        self.assertTrue(pending.exists())
        self.lima.return_value.stdout = json.dumps(
            dict(cpus=4, memory=8 * G, disk=64 * G)
        )
        self.command("resize", "demo", "--cancel")
        self.assertFalse(pending.exists())
        self.assertTrue(
            all(call.args[0] == "list" for call in self.lima.call_args_list)
        )

    def test_bad_resources_do_not_reach_lima(self):
        for args in [
            ("--memory", "3"),
            ("--disk", "32"),
            ("--cpus", "0"),
            ("--scratch", "5"),
        ]:
            with self.assertRaises(ValueError):
                self.command("resize", "demo", *args)
        self.lima.assert_not_called()
        for updates in [dict(cpus=True), dict(scratch="4"), dict(script="no")]:
            with self.assertRaises(ValueError):
                res.validate(res.DEFAULT | updates)

    def test_guest_gets_bound_slot_and_scratch(self):
        c = dict(
            self.config, resources=res.DEFAULT | dict(scratch=3), workbench_slot=True
        )
        with patch.dict(env, TEMPLATES=ROOT / "templates"):
            startup = cli["guest_checks"](True, config=c)
        scripts = [
            base64.b64decode(raw)
            for raw in re.findall(rb"printf %s ([A-Za-z0-9+/=]+) \| base64", startup)
        ]
        runner = next(body for body in scripts if b"SCRATCH_GIB" in body)
        compile(runner, "runner", "exec")
        self.assertIn(b"SCRATCH_GIB = 3", runner)
        self.assertIn(wb.worker_path(c).encode(), runner)
        with self.assertRaises(ValueError):
            wb.worker_path(dict(c, workbench="../bad"))
        guest = Mock(return_value=Mock(stdout=b"ready"))
        wb.install(
            self.home,
            ROOT / "templates",
            guest,
            "demo",
            next(
                iter(
                    json.loads((ROOT / "templates/workbench-images.json").read_bytes())
                )
            ),
            slot=True,
        )
        self.assertTrue(guest.call_args.args[8].startswith("slot="))

    def test_recipe_is_portable_and_has_no_session_settings(self):
        self.command("config", "demo")
        recipe = self.home / "demo.toml"
        recipe.write_text(self.output.getvalue())
        args = cli["parse"](["new", "copy", *res.recipe(recipe)])
        self.assertEqual(args.image, "sha256:" + self.digest)
        self.assertEqual(args.model, "local/qwen")
        self.assertEqual(res.changes(args), res.DEFAULT)
        self.assertNotIn("generation", recipe.read_text())
        for raw in [
            'mount = "/"',
            'model = "--incognito"',
            "cpus=true",
            '[hooks]\nrun="ls"',
            "days = 1\ndays = 2",
            'image = "../../bad"',
        ]:
            recipe.write_text(raw)
            with self.assertRaises(ValueError):
                res.recipe(recipe)
        with self.assertRaisesRegex(ValueError, "alone"):
            cli["parse"](["new", "copy", "--config", "demo.toml", "--offline"])

    def test_status_separates_private_vm_and_omits_extra_fields(self):
        self.lima.return_value.stdout = f"cell-demo Stopped 4 {8 * G} {64 * G}\ncellp-{'f' * 20} Running 4 {8 * G} {64 * G}\n"
        with patch.object(
            cli["cell_inspect"],
            "read_status",
            return_value=dict(
                mode="incognito",
                used=3,
                limit=500,
                failed=1,
                secret="hidden",
                relay=dict(request_bytes=1024, response_bytes=2048),
            ),
        ):
            self.command("status", "--json")
        rows = json.loads(self.output.getvalue())
        self.assertEqual(rows[0]["vm"], "Disposable Running")
        self.assertNotIn("hidden", self.output.getvalue())
        self.assertIn("1/2", cli["cell_inspect"].dashboard(rows)[1])
        self.lima.assert_called_once()

    def test_watch_restores_the_screen_when_interrupted(self):
        args = cli["parse"](["status", "--watch"])
        with (
            patch.object(self.output, "isatty", return_value=True),
            patch("time.sleep", side_effect=KeyboardInterrupt),
        ):
            cli["cell_inspect"].status_command(args, lambda: [])
        self.assertTrue(self.output.getvalue().endswith("\033[?1049l"))

    def test_frame_requires_sender_success(self):
        raw = self.digest.encode() + self.layer
        for suffix in (b"", b"FAIL", b"DONE!"):
            with self.assertRaises(ValueError):
                wb.receive(
                    self.home, self.templates, io.BytesIO(raw + suffix), framed=True
                )
        self.assertEqual(
            wb.receive(
                self.home, self.templates, io.BytesIO(raw + b"DONE"), framed=True
            ),
            self.digest,
        )

    def test_pull_uses_pinned_layers_and_operator_client(self):
        output = self.home / "received"
        service = [
            sys.executable,
            "-IB",
            "-c",
            "import sys,pathlib;pathlib.Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())",
            str(output),
        ]
        tool = self.home / "oras"
        tool.write_text(
            '#!/bin/sh\n[ "$*" = "blob fetch --output - ghcr.io/demo/worker@sha256:'
            + self.sha
            + '" ] || exit 2\nprintf demo\n'
        )
        tool.chmod(0o700)
        with (
            patch.object(shutil, "which", return_value=str(tool)),
            contextlib.redirect_stderr(io.StringIO()) as progress,
        ):
            wb.pull(service, self.templates, "purple", "ghcr.io/demo/worker")
            self.assertIn("Layer 1/1", progress.getvalue())
            self.assertIn("4 B total", progress.getvalue())
            self.assertIn("Image ready", progress.getvalue())
            self.assertNotIn("ghcr.io", progress.getvalue())
            self.assertEqual(
                output.read_bytes(), self.new.encode() + self.layer + b"DONE"
            )
            for repo in (
                "--bad",
                "ghcr.io/test:latest",
                "http://host/path",
                "registry/path;sh",
            ):
                with self.assertRaises(ValueError):
                    wb.pull(service, self.templates, "purple", repo)

    @unittest.skipUnless(shutil.which("limactl"), "Lima not installed")
    def test_real_lima_config_edit_without_vm_boot(self):
        vm = self.home / "lima/sample"
        vm.mkdir()
        (vm / "lima.yaml").write_text(
            'images:\n- location: "/unused"\ncpus: 4\nmemory: 8GiB\ndisk: 64GiB\nmounts: []\n'
        )

        def lima(*args, **kw):
            return subprocess.run(
                ["limactl", *args],
                env=dict(os.environ, LIMA_HOME=str(vm.parent)),
                check=True,
                stderr=subprocess.PIPE,
                **kw,
            )

        res.apply(lima, "sample", dict(cpus=6, memory=12, disk=96, scratch=4))
        self.assertFalse((vm / "disk").exists())

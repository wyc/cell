"""Exercise the Workbench metadata checks without a network or image runtime."""

import hashlib
import io
import json
import runpy
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


class RuntimeMetadata(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.catalog = self.root / "CATALOG.md"
        self.api = runpy.run_path(str(ROOT / "scripts/collect-purple-metadata"))
        self.env = self.api["runtime_record"].__globals__
        self.enterContext(patch.dict(self.env, CACHE=self.root / "metadata", CATALOG=self.catalog))

    def record(self, name, data):
        raw = data if isinstance(data, bytes) else json.dumps(data).encode()
        with patch.dict(self.env, fetch=lambda url, dest: raw):
            return self.api["runtime_record"](
                self.root, name, self.api["RUNTIME"][name]
            )

    def test_plan_includes_new_sources_without_fetch(self):
        for flags in (["--runtime"], ["--all"]):
            output = io.StringIO()
            with (
                patch.object(sys, "argv", ["collect", "--plan", *flags]),
                redirect_stdout(output),
                patch.dict(self.env, fetch=self.fail),
            ):
                self.api["main"]()
            self.assertTrue(
                set(self.api["RUNTIME"].values()) <= set(output.getvalue().splitlines())
            )
        self.assertFalse((self.root / "metadata").exists())

    def test_formula_must_match_version_url_and_digest_on_same_row(self):
        pin = "a" * 64
        obj = {
            "name": "delve",
            "versions": {"stable": "1"},
            "urls": {"stable": {"url": "https://example.org/d", "checksum": pin}},
        }
        self.catalog.write_text(
            f"Delve | `1` | MIT | [source](https://example.org/d) `{pin}` | fixture"
        )
        self.assertTrue(self.record("delve", obj)["catalogued"])
        obj["versions"]["stable"] = "2"
        self.assertFalse(self.record("delve", obj)["catalogued"])
        obj["versions"]["stable"] = "1"
        obj["urls"]["stable"]["url"] += "2"
        self.assertFalse(self.record("delve", obj)["catalogued"])

    def test_otel_requires_both_distinct_platforms(self):
        obj = {
            "tag_name": "v0.167.0",
            "draft": False,
            "prerelease": False,
            "assets": [],
        }
        rows = []
        for arch in ("amd64", "arm64"):
            name = f"otelcol_0.167.0_linux_{arch}.tar.gz"
            url = "https://example.org/" + name
            pin = hashlib.sha256(name.encode()).hexdigest()
            obj["assets"].append(
                {"name": name, "browser_download_url": url, "digest": "sha256:" + pin}
            )
            rows.append(
                f"Collector | `0.167.0` | Apache | [{arch}]({url}) `{pin}` | fixture"
            )
        self.catalog.write_text("\n".join(rows))
        self.assertEqual(len(self.record("otelcol", obj)["artifacts"]), 2)
        obj["assets"][0]["digest"] = obj["assets"][1]["digest"]
        with self.assertRaises(ValueError):
            self.record("otelcol", obj)
        obj["assets"].pop(0)
        with self.assertRaises(ValueError):
            self.record("otelcol", obj)

    def test_pycose_rejects_yanked_or_changed_wheel(self):
        pin = "b" * 64
        wheel = {
            "filename": "pycose-1.1.0-py3-none-any.whl",
            "url": "https://example.org/w",
            "digests": {"sha256": pin},
            "yanked": False,
        }
        obj = {"info": {"name": "pycose", "version": "1.1.0"}, "urls": [wheel]}
        self.catalog.write_text(
            f"pycose | `1.1.0` | BSD | [wheel](https://example.org/w) `{pin}` | fixture"
        )
        self.assertEqual(self.record("pycose", obj)["artifacts"], {wheel["url"]: pin})
        wheel["yanked"] = True
        with self.assertRaises(ValueError):
            self.record("pycose", obj)
        wheel["yanked"] = False
        wheel["digests"]["sha256"] = "c" * 64
        with self.assertRaises(ValueError):
            self.record("pycose", obj)

    def test_dotnet_checks_only_the_list(self):
        data = b"fixture,checksum\n"
        url = self.api["RUNTIME"]["dotnet-diagnostics"]
        self.catalog.write_text(
            f"Diagnostics | `10.0.750501` | MIT | [list]({url}) `{hashlib.sha256(data).hexdigest()}` | fixture"
        )
        self.assertEqual(
            self.record("dotnet-diagnostics", data)["verified"], "checksum list only"
        )
        with self.assertRaises(ValueError):
            self.record("dotnet-diagnostics", data + b"changed")


if __name__ == "__main__":
    unittest.main()

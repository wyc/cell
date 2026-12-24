"""Check Workbench package staging with synthetic downloads."""

import base64
import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
api = runpy.run_path(str(ROOT / "scripts/fetch-purple-packages"))["main"].__globals__


class PackageCache(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(api, OUT=self.root, download=self.fail))
        self.lock = self.root / "package-lock.json"
        self.url = "https://registry.npmjs.org/a/-/a-1.2.3.tgz"
        self.pin = hashlib.sha512(b"package").hexdigest()
        self.entry = {
            "resolved": self.url,
            "integrity": "sha512-" + base64.b64encode(bytes.fromhex(self.pin)).decode(),
        }
        self.paths = {}

    def project(self):
        self.lock.write_text(
            json.dumps(
                {
                    "lockfileVersion": 3,
                    "packages": {
                        "": {},
                        "node_modules/a": self.entry,
                        "node_modules/b/node_modules/a": self.entry,
                    },
                }
            )
        )
        return api["project"](self.lock)

    def test_scopes_and_source_pins(self):
        sources = api["shared"]()
        labels = {r["label"] for r in sources.values()}
        self.assertTrue(api["RUST"].keys() <= labels)
        self.assertTrue(
            {"Volatility 3", "CodeQL CLI", "@auth0/mdl", "quasar"}.isdisjoint(labels)
        )
        self.assertIn("openid-client", labels)
        self.assertEqual(
            sum(
                r["url"].startswith("https://download.visualstudio.microsoft.com/")
                for r in sources.values()
            ),
            6,
        )

    def test_maven_uses_direct_binary_archive(self):
        urls = [r["url"] for r in api["shared"]().values() if r["label"] == "Apache Maven"]
        self.assertEqual(len(urls), 1)
        self.assertRegex(
            urls[0],
            r"^https://archive\.apache\.org/dist/maven/maven-3/([\d.]+)/binaries/apache-maven-\1-bin\.tar\.gz$",
        )

    def test_offline_reuse_and_integrity(self):
        key, records = self.project()
        self.assertEqual(list(records), [self.pin])
        dest = self.root / key
        cached = api["npm_path"](dest, self.pin)
        with patch.object(Path, "home", return_value=self.root):
            self.assertEqual(api["run"](records, dest, {}, True, True), 1)
            existing = api["npm_path"](self.root / ".npm", self.pin)
            existing.parent.mkdir(parents=True)
            existing.write_bytes(b"package")
            self.assertEqual(api["run"](records, dest, {}, True, True), 0)
            self.assertNotEqual(existing.stat().st_ino, cached.stat().st_ino)
            existing.unlink()
            self.assertEqual(api["run"](records, dest, {}, False, True), 0)
            cached.write_bytes(b"damaged")
            self.assertEqual(api["run"](records, dest, {}, True, True), 1)

    def test_rejected_download_never_published(self):
        item = {"url": self.url}
        target = self.root / self.pin
        with patch.dict(
            api,
            download=lambda url, tmp: tmp.write_bytes(b"other"),
            lookup=lambda *args: (),
        ):
            self.assertEqual(
                api["stage"](self.pin, item, target, {}, False), "digest mismatch"
            )
        self.assertFalse(target.exists())
        self.assertEqual(list(self.root.iterdir()), [])

    def test_reject_untrusted_lock_entries(self):
        for value in [
            "file:///a",
            "https://registry.npmjs.org.evil/a/-/a.tgz",
            self.url + "?token=test",
            "git+ssh://host/a",
        ]:
            self.entry["resolved"] = value
            with self.assertRaises(ValueError):
                self.project()
        self.entry["resolved"] = self.url
        self.entry["integrity"] = "sha512-YQ=="
        with self.assertRaises(ValueError):
            self.project()


if __name__ == "__main__":
    unittest.main()

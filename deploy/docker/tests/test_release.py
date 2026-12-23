"""Installer assembly is allowlisted and bound to the intended release and platform."""
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import yaml

DOCKER = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(DOCKER))


class ReleaseTest(unittest.TestCase):
    def test_offline_zip_has_no_build_steps_secrets_or_files_from_the_machine(self):
        import release

        records = [{"image": "aniplayer-selfhost:2.3.4", "arch": arch, "sha256": "a" * 64,
                    "id": "sha256:" + "b" * 64}
                   for arch in ("amd64", "arm64")]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            release.package(output, "2.3.4", "demo/Example", records)
            with zipfile.ZipFile(output / "AniPlayer-Installer.zip") as bundle:
                self.assertIsNone(bundle.testzip())
                self.assertIn("AniPlayer/deploy/docker/download.py", bundle.namelist())
                self.assertIn("AniPlayer/Install.cmd", bundle.namelist())
                self.assertIn(b"\r\n", bundle.read("AniPlayer/Install.cmd"))
                self.assertTrue(bundle.getinfo("AniPlayer/Install.command").external_attr >> 16 & 0o111)
                self.assertFalse(any(".env" in n or "state.db" in n or "/media/" in n for n in bundle.namelist()))
                config = yaml.safe_load(bundle.read("AniPlayer/deploy/docker/docker-compose.yml"))
                for service in config["services"].values():
                    self.assertNotIn("build", service)
                    self.assertEqual(service["image"], "aniplayer-selfhost:2.3.4")
                manifest = json.loads(bundle.read("AniPlayer/deploy/docker/bundle.json"))
                self.assertEqual(set(manifest["images"]), {"amd64", "arm64"})
                for arch, meta in manifest["images"].items():
                    self.assertEqual(meta["url"], f"https://github.com/demo/Example/releases/download/v2.3.4/AniPlayer-linux-{arch}.tar.gz")

    def test_wrong_version_platform_digest_or_duplicate_record_rejected(self):
        import release

        valid = {"arch": "amd64", "image": "aniplayer-selfhost:1.2.3",
                 "sha256": "f" * 64, "id": "sha256:" + "c" * 64}
        with tempfile.TemporaryDirectory() as tmp:
            for patch in ({"arch": "x86"}, {"image": "foreign"}, {"sha256": "bad"}, {"id": "invalid"}, {}):
                with self.assertRaises(ValueError):
                    release.package(Path(tmp), "1.2.3", "demo/Example", [valid, {**valid, **patch}])

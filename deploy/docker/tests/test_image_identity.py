"""The same single-platform archive may have two Docker image IDs."""
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def sha(blob):
    return "sha256:" + hashlib.sha256(blob).hexdigest()


def fixture(path, arch, *, corrupt=False, duplicate=False):
    config = json.dumps({"os": "linux", "architecture": arch}).encode()
    manifest = json.dumps({"schemaVersion": 2, "config": {"digest": sha(config)}}).encode()
    descriptor = {"digest": sha(manifest)}
    index = json.dumps({"schemaVersion": 2, "manifests": [descriptor] * (2 if duplicate else 1)}).encode()
    with tarfile.open(path, "w:gz") as output:
        for name, data in (("index.json", index), ("blobs/sha256/" + sha(config)[7:], config),
                           ("blobs/sha256/" + sha(manifest)[7:], manifest + (b" " if corrupt else b""))):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            output.addfile(info, io.BytesIO(data))
    return sha(config), sha(manifest)


class IdentityTests(unittest.TestCase):
    def test_same_single_image_across_engines_only(self):
        import manage

        for arch in ("amd64", "arm64"):
            with self.subTest(arch=arch), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                home = root / "deploy/docker"
                home.mkdir(parents=True)
                path = root / f"AniPlayer-linux-{arch}.tar.gz"
                config, manifest = fixture(path, arch)
                image = "test:1.2.3"

                def prepare(declared, actual, path=path, arch=arch, home=home, image=image):
                    record = {"id": declared, "sha256": sha(path.read_bytes())[7:]}
                    bundle = {"image": image, "images": {arch: record}}
                    (home / "bundle.json").write_text(json.dumps(bundle))
                    with patch.object(manage, "HOME", home), patch.object(
                            manage, "command", side_effect=["", actual]):
                        manage.prepare(arch, image, True)

                prepare(config, config)
                prepare(config, manifest)
                prepare(manifest, config)
                with self.assertRaises(manage.InstallError):
                    prepare(config, sha(b"unexpected"))
                with self.assertRaises(manage.InstallError):
                    prepare(sha(b"undeclared"), manifest)
                for variant in ({"duplicate": True}, {"corrupt": True}):
                    config, manifest = fixture(path, arch, **variant)
                    with self.assertRaises(manage.InstallError):
                        prepare(config, manifest)
                config, manifest = fixture(path, "s390x")
                with self.assertRaises(manage.InstallError):
                    prepare(config, manifest)
                path.write_bytes(b"invalid")
                with self.assertRaises(manage.InstallError):
                    prepare(config, manifest)

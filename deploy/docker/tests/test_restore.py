import sqlite3
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class RecoveryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.root = self.base / "data"
        self.static = self.base / "static"
        self.root.mkdir()
        self.static.mkdir()
        self.backup = self.base / "backup.zip"
        with closing(sqlite3.connect(self.base / "original.db")) as db:
            db.execute("CREATE TABLE users (username TEXT)")
            db.execute("INSERT INTO users VALUES ('example')")
            db.commit()
        with zipfile.ZipFile(self.backup, "w") as z:
            z.write(self.base / "original.db", "state.db")
            z.writestr("secrets/fixture", b"fixture")
            z.writestr("static/media-covers/preview.png", b"image")

    def test_recover_once_without_overwriting_live_state(self):
        from restore import restore

        restore(self.backup, self.root, self.static)
        with closing(sqlite3.connect(self.root / "state.db")) as db:
            self.assertEqual(db.execute("SELECT * FROM users").fetchall(), [("example",)])
        self.assertEqual((self.root / "secrets/fixture").read_bytes(), b"fixture")
        self.assertEqual((self.static / "media-covers/preview.png").read_bytes(), b"image")
        with self.assertRaises(ValueError):
            restore(self.backup, self.root, self.static)

    def test_fresh_nested_volume_mounts_are_not_user_state(self):
        from restore import restore

        for path in ("static/episode-thumbnails", "uploads/empty", "cache", "secrets"):
            (self.root / path).mkdir(parents=True)
        restore(self.backup, self.root, self.static)
        self.assertTrue((self.root / "state.db").is_file())
        self.assertTrue((self.root / "static/episode-thumbnails").is_dir())

    def test_nested_files_and_symlinks_are_not_fresh_mounts(self):
        from restore import restore

        mount = self.root / "static/episode-thumbnails"
        mount.mkdir(parents=True)
        entry = mount / ".user"
        for kind in ("file", "directory-link", "broken-link"):
            with self.subTest(kind=kind):
                if kind == "file":
                    entry.touch()
                else:
                    entry.symlink_to(self.static if kind == "directory-link" else self.root / "missing")
                with self.assertRaises(ValueError):
                    restore(self.backup, self.root, self.static)
                self.assertFalse((self.root / "state.db").exists())
                self.assertFalse((self.root / "secrets").exists())
                entry.unlink()

    def test_unsafe_paths_invalid_archive_and_existing_secrets_are_rejected_before_write(self):
        from restore import restore

        for name in ("../state.db", "/data/state.db", "secrets/../../file", "static/x", "static/fonts/ui/../x"):
            bad = self.base / "invalid.zip"
            with zipfile.ZipFile(bad, "w") as z:
                z.write(self.base / "original.db", "state.db")
                z.writestr(name, b"invalid")
            with self.assertRaises(ValueError):
                restore(bad, self.root, self.static)
            self.assertEqual(list(self.root.iterdir()), [])
        (self.root / "secrets").mkdir()
        (self.root / "secrets/fixture").write_text("preserve")
        with self.assertRaises(ValueError):
            restore(self.backup, self.root, self.static)
        self.assertFalse((self.root / "state.db").exists())
        self.assertEqual((self.root / "secrets/fixture").read_text(), "preserve")

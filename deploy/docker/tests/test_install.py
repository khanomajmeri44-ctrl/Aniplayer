"""Guard user-visible installer failures and state preservation."""
from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))


class LocalSite(BaseHTTPRequestHandler):
    def do_GET(self):
        status, mime, payload = self.server.routes.get(self.path, (404, "text/plain", "Not found"))
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.end_headers()
        self.wfile.write(payload.encode())

    def log_message(self, *args):
        pass


@contextlib.contextmanager
def local_site():
    with HTTPServer(("127.0.0.1", 0), LocalSite) as server:
        server.routes = {
            "/": (200, "text/html", '<script type="module" crossorigin src="/assets/app-GK372.js"></script>'),
            "/assets/app-GK372.js": (200, "text/javascript", 'console.log("ready")'),
            "/health/ready": (200, "application/json", '{"ok":true}'),
            "/api/v1/auth/state": (200, "application/json", '{"initialized": false, "authenticated":false}'),
        }
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


class InstallationTest(unittest.TestCase):
    def test_help_and_unknown_action_never_start_docker(self):
        with tempfile.TemporaryDirectory() as tmp:
            def call(arg):
                return subprocess.run([sys.executable, str(BASE / "manage.py"), arg],
                                      cwd=tmp, capture_output=True, env={**os.environ, "PATH": ""}, timeout=5)
            help_result = call("--help")
            self.assertEqual(help_result.returncode, 0)
            self.assertIn(b"upgrade", help_result.stdout)
            self.assertNotEqual(call("delete").returncode, 0)

    def test_worker_unready_foreign_page_or_spa_fallback_is_not_success(self):
        from manage import InstallError, wait_ready

        with local_site() as (site, url):
            self.assertFalse(wait_ready(url, 1))
            for path, status, kind, payload in (
                ("/health/ready", 503, "application/json", '{"ok":true}'),
                ("/health/ready", 200, "application/json", '{"ok":false}'),
                ("/api/v1/auth/state", 200, "text/html", "unauthorized"),
                ("/", 200, "text/html", '<script src="https://example.org/app.js"></script>'),
                ("/assets/app-GK372.js", 200, "text/html", "<html>404</html>"),
            ):
                with self.subTest(path=path, status=status):
                    old = site.routes[path]
                    site.routes[path] = (status, kind, payload)
                    with self.assertRaises(InstallError):
                        wait_ready(url, 0)
                    site.routes[path] = old
            site.routes["/api/v1/auth/state"] = (200, "application/json", '{"initialized":true}')
            self.assertTrue(wait_ready(url, 0))

    def test_port_conflict_and_bad_mount_fail_before_build(self):
        from manage import InstallError, check_bind, ensure_media

        with tempfile.TemporaryDirectory() as tmp, local_site() as (server, _):
            with self.assertRaises(InstallError):
                check_bind("127.0.0.1", server.server_port)
            with self.assertRaises(InstallError):
                check_bind("127.0.0.1", 0)
            custom = Path(tmp) / "not mounted"
            with self.assertRaises(InstallError):
                ensure_media(custom, Path(tmp) / "media")
            self.assertFalse(custom.exists())
            media = Path(tmp) / "media"
            ensure_media(media, media)
            video = media / "existing.mkv"
            video.write_bytes(b"test video")
            ensure_media(media, media)
            self.assertEqual(video.read_bytes(), b"test video")

    def test_offline_media_is_verified_even_when_already_present(self):
        from manage import InstallError, obtain_image

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "AniPlayer-linux-arm64.tar.gz"
            sample = b"fake compressed docker archive"
            path.write_bytes(sample)
            sha = hashlib.sha256(sample).hexdigest()
            self.assertEqual(obtain_image(path, sha, None), path)
            path.write_bytes(sample + b"changed")
            with self.assertRaises(InstallError):
                obtain_image(path, sha, None)
            self.assertEqual(path.read_bytes(), sample + b"changed")

    def test_previous_state_export_uses_consistent_sqlite_copy_and_excludes_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "state.db"
            (root / "secrets").mkdir()
            (root / "secrets/example.key").write_bytes(b"fixture")
            (root / "uploads").mkdir()
            (root / "uploads/unrelated.mkv").write_bytes(b"not in a config backup")
            with sqlite3.connect(db) as con:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("CREATE TABLE users (id INTEGER)")
                con.execute("INSERT INTO users VALUES (902)")
                con.commit()
                result = subprocess.run(
                    [sys.executable, str(BASE / "backup.py")], capture_output=True,
                    env={**os.environ, "AB_MONITOR_ROOT": tmp, "AB_MONITOR_STATE_DB": str(db),
                         "AB_MONITOR_STATIC": str(root / "static")}, timeout=8)
                self.assertEqual(result.returncode, 0)
                archive = root / "saved.zip"
                archive.write_bytes(result.stdout)
                with zipfile.ZipFile(archive) as z:
                    self.assertEqual(z.read("secrets/example.key"), b"fixture")
                    self.assertNotIn("uploads/unrelated.mkv", z.namelist())
                    clone = root / "copy.db"
                    clone.write_bytes(z.read("state.db"))
                with sqlite3.connect(clone) as copy:
                    self.assertEqual(copy.execute("SELECT * FROM users").fetchall(), [(902,)])
                    self.assertEqual(copy.execute("PRAGMA quick_check").fetchall(), [("ok",)])
                self.assertEqual(con.execute("SELECT COUNT(*) FROM users").fetchone()[0], 1)

    def test_backup_refuses_missing_state_and_symlinked_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = root / "state.db"
            def run():
                return subprocess.run([sys.executable, str(BASE / "backup.py")], capture_output=True,
                                      env={**os.environ, "AB_MONITOR_ROOT": tmp, "AB_MONITOR_STATE_DB": str(db),
                                           "AB_MONITOR_STATIC": str(root / "static")}, timeout=8)
            self.assertNotEqual(run().returncode, 0)
            self.assertFalse(db.exists())
            with sqlite3.connect(db) as con:
                con.execute("CREATE TABLE users (id INTEGER)")
            (root / "secrets").mkdir()
            try:
                (root / "secrets/ref").symlink_to(db)
            except OSError:
                self.skipTest("Symlinks unavailable")
            self.assertNotEqual(run().returncode, 0)

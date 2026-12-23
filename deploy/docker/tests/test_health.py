import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "container_health.py"


class Site(BaseHTTPRequestHandler):
    ready = True

    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        if self.path == "/health/ready":
            self.wfile.write(json.dumps({"ok": self.ready}).encode())
        else:
            self.wfile.write(b"unrelated page")

    def log_message(self, *args):
        pass


class ContainerHealthTest(unittest.TestCase):
    def run_check(self, role, **kwargs):
        return subprocess.run([sys.executable, str(CHECK), role], capture_output=True,
                              env={**os.environ, **kwargs}, timeout=7).returncode

    def test_reject_stale_and_missing_heartbeat_without_creating_state(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Path(temp) / "fixture test.db"
            def probe():
                return self.run_check("worker", AB_MONITOR_STATE_DB=str(db))
            self.assertNotEqual(probe(), 0)
            self.assertFalse(db.exists())
            with sqlite3.connect(db) as con:
                con.execute("CREATE TABLE meta_entries (key TEXT PRIMARY KEY, value TEXT)")
                for timestamp, expected in [(time.time(), True), (time.time() - 600, False),
                                            (time.time() + 600, False), ("NaN", False), ("broken", False)]:
                    con.execute("REPLACE INTO meta_entries VALUES ('worker_heartbeat',?)", (str(timestamp),))
                    con.commit()
                    self.assertEqual(probe() == 0, expected)

    def test_web_checks_ready_verdict_instead_of_status_only(self):
        with HTTPServer(("127.0.0.1", 0), Site) as server:
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                for verdict in (True, False, "false", 1):
                    Site.ready = verdict
                    result = self.run_check("web", AB_MONITOR_PORT=str(server.server_port))
                    self.assertEqual(result == 0, verdict is True)
            finally:
                server.shutdown()
                worker.join()

"""Exercise the standalone HTTP quota handler against real sparse files."""
import io
import os
import tempfile
import types
import unittest
import urllib.parse
from pathlib import Path

import ab_bangumi_monitor as mod


class _FakeVideoHandler:
    video_query_payload = mod.Handler.video_query_payload
    _parse_episode_param = staticmethod(mod.Handler._parse_episode_param)

    def __init__(self, auth, monitor, user, range_header=None):
        self.auth = auth
        self.web_auth = auth
        self.monitor = monitor
        self.services = types.SimpleNamespace(
            sources=monitor, traffic=mod._TrafficAccounting(auth.traffic_remaining_bytes, auth.record_traffic),
            private_paths=lambda: ())
        self.user = user
        self.headers = {"Range": range_header} if range_header else {}
        self.statuses = []
        self.sent_headers = {}
        self.wfile = io.BytesIO()

    def current_user(self):
        return self.user

    def send_response(self, status):
        self.statuses.append(status)

    def send_header(self, name, value):
        self.sent_headers[name] = value

    def end_headers(self):
        pass


class _FakeVideoMonitor:
    def __init__(self, path, size):
        self.path = path
        self.size = size
        with path.open("wb") as stream:
            # Reserve the unwritten part in an MP4 free box. A hole at byte
            # zero indicates an incomplete download and must fail before quota.
            header = b"\0\0\0\x10ftypisom\0\0\0\0\0\0\0\x08moov"
            stream.write(header + (size - len(header)).to_bytes(4, "big") + b"free")
            stream.truncate(size)

    def video_payload(self, bangumi_id, episode, file_index, episode_kind="tv"):
        return {"file": {"path": self.path, "size": self.size}}


class ServeVideoQuotaTests(unittest.TestCase):
    def _build(self, range_header=None, size=2 * 1024**3, limit_gb=1.0):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        auth = mod.AuthStore(Path(td.name) / "auth.json")
        user = auth.create_user("viewer", "password123", ["monitor.view"], daily_traffic_limit_gb=limit_gb)
        monitor = _FakeVideoMonitor(Path(td.name) / "episode.mp4", size)
        handler = _FakeVideoHandler(auth, monitor, user, range_header)
        parsed = urllib.parse.urlparse("/api/video?bangumi_id=1&episode=1&file=0")
        return handler, parsed

    @unittest.skipUnless(hasattr(os, "SEEK_HOLE"), "filesystem extent reporting is unavailable")
    def test_serve_video_missing_header_rejected_before_quota(self):
        handler, parsed = self._build(range_header="bytes=0-1023")
        with handler.monitor.path.open("wb") as stream:
            stream.truncate(handler.monitor.size)
        mod.Handler.serve_video(handler, parsed, include_body=False)
        self.assertEqual(handler.statuses, [400])
        self.assertIn("源文件不完整", handler.wfile.getvalue().decode("utf-8"))

    def test_serve_video_quota_without_range_returns_429(self):
        handler, parsed = self._build(range_header=None, size=2 * 1024**3, limit_gb=1.0)
        mod.Handler.serve_video(handler, parsed, include_body=False)
        self.assertEqual(handler.statuses, [429])
        self.assertIn("今日流量额度已用完", handler.wfile.getvalue().decode("utf-8"))
        self.assertNotIn("Content-Range", handler.sent_headers)

    def test_serve_video_quota_with_range_still_206(self):
        handler, parsed = self._build(range_header="bytes=0-1023", size=2 * 1024**3, limit_gb=1.0)
        mod.Handler.serve_video(handler, parsed, include_body=False)
        self.assertEqual(handler.statuses, [206])
        self.assertEqual(handler.sent_headers["Content-Range"], f"bytes 0-1023/{2 * 1024**3}")
        self.assertEqual(handler.sent_headers["Content-Length"], "1024")

        # A range beyond the quota is still clamped, keeping the 206 contract.
        quota = int(1.0 * 1024**3)
        handler, parsed = self._build(range_header="bytes=0-", size=2 * 1024**3, limit_gb=1.0)
        mod.Handler.serve_video(handler, parsed, include_body=False)
        self.assertEqual(handler.statuses, [206])
        self.assertEqual(handler.sent_headers["Content-Range"], f"bytes 0-{quota - 1}/{2 * 1024**3}")
        self.assertEqual(handler.sent_headers["Content-Length"], str(quota))

    def test_serve_video_full_quota_returns_200(self):
        handler, parsed = self._build(range_header=None, size=4096, limit_gb=1.0)
        mod.Handler.serve_video(handler, parsed, include_body=False)
        self.assertEqual(handler.statuses, [200])
        self.assertEqual(handler.sent_headers["Content-Length"], "4096")
        self.assertNotIn("Content-Range", handler.sent_headers)

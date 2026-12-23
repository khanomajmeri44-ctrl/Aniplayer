"""No network access. Simulate redirects, disconnected streams and reopened installers."""
import hashlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class Response(io.BytesIO):
    def __init__(self, body, status=200, **headers):
        super().__init__(body)
        self.headers = headers
        self.status = status
        self.url = "https://cdn.example.test/object"


class DownloadTest(unittest.TestCase):
    url = "https://example.test/archive"
    payload = b"verified archive"
    sha = hashlib.sha256(payload).hexdigest()

    def collect(self, replies):
        from download import receive

        def fetch(request, timeout):
            self.ranges.append(request.get_header("Range"))
            return next(replies)

        return receive(self.target, self.sha, self.url, fetch=fetch, pause=lambda _: None, attempts=2)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.target = Path(folder.name) / "archive.gz"
        self.ranges = []

    def test_dropped_stream_and_restart_resume_only_matching_archive(self):
        from download import TransferError

        with self.assertRaises(TransferError):
            self.collect(iter([Response(b"ver", **{"Content-Length": "16"}),
                               Response(b"if", 206, **{"Content-Range": "bytes 3-15/16"})]))
        self.assertFalse(self.target.exists())
        self.collect(iter([Response(self.payload[5:], 206, **{"Content-Range": "bytes 5-15/16"})]))
        self.assertEqual(self.ranges, [None, "bytes=3-", "bytes=5-"])
        self.assertEqual(self.target.read_bytes(), self.payload)
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_server_ignores_range(self):
        self.collect(iter([Response(b"ver", **{"Content-Length": "16"}), Response(self.payload)]))
        self.assertEqual(self.target.read_bytes(), self.payload)

    def test_bad_range_digest_and_downgrade_never_become_final_archive(self):
        from download import TransferError

        with self.assertRaises(TransferError):
            self.collect(iter([Response(b"ver", **{"Content-Length": "16"}),
                               Response(self.payload[3:], 206, **{"Content-Range": "bytes 4-15/16"})]))
        with self.assertRaises(TransferError):
            self.collect(iter([Response(b"tampered")]))
        self.assertFalse(self.target.exists())
        bad = Response(self.payload)
        bad.url = "http://example.test/insecure"
        with self.assertRaises(TransferError):
            self.collect(iter([bad]))
        self.assertFalse(self.target.exists())

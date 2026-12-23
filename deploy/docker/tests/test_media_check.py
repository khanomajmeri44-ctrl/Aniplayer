"""Verify actual media encoding and probing on the host when available."""
import os
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

CHECK = Path(__file__).resolve().parents[1] / "check_media.py"


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "Requires FFmpeg tools")
class MediaProbeTest(unittest.TestCase):
    def test_encoder_and_probe_must_be_distinct_working_tools(self):
        valid = subprocess.run([sys.executable, str(CHECK)], capture_output=True, timeout=50)
        self.assertEqual(valid.returncode, 0, valid.stderr.decode()[-300:])
        self.assertIn(b"h264", valid.stdout)
        bad_env = {**os.environ, "AB_MONITOR_FFPROBE": shutil.which("ffmpeg")}
        invalid = subprocess.run([sys.executable, str(CHECK)], capture_output=True, timeout=50, env=bad_env)
        self.assertNotEqual(invalid.returncode, 0)
        self.assertIn(b"ffprobe", invalid.stderr)

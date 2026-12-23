"""Capture source-proven original embedded subtitle and font bundle behavior."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    source = Path(args.source_root).resolve()
    author = Path(__file__).resolve().parents[1]
    script = """
import hashlib,inspect,json,sys,tempfile
from pathlib import Path
from unittest import mock
import ab_bangumi_monitor as core
from embedded_media_parity_scenarios import observations
source=Path(sys.argv[1]).resolve()
assert Path(core.__file__).resolve()==source/'ab_bangumi_monitor.py'
assert Path(core._playback_rules.__file__).resolve()==source/'backend/ab_monitor/playback/rules.py'
for method,marker in [(core.Monitor.embedded_subtitle_assets,'subtitle-assets-v3'),(core.Monitor.ensure_subtitle_font_bundle,'font-bundle-v2'),(core.Monitor.subtitle_extraction_lock,'subtitle_extract_locks.setdefault')]:
    assert marker in inspect.getsource(method), 'Refuse migrated embedded '+method.__name__
def factory(settings,cache):
    owner=core.Monitor.__new__(core.Monitor)
    owner.settings,owner.cache=settings,cache
    return owner
def probe_context(owner,callback):
    return mock.patch.object(core.MEDIA_STORAGE_GUARD,'run_probe',callback)
def clock_context(owner):
    return mock.patch.object(core,'now_iso',lambda:'2000-01-01T00:00:00')
with tempfile.TemporaryDirectory() as folder:
    result=observations(Path(folder),factory,core,probe_context,clock_context)
output=Path(sys.argv[2])
output.write_text(json.dumps(result,ensure_ascii=False,sort_keys=True,indent=2)+'\\n')
print(json.dumps({'source_root':str(source),'source_sha256':hashlib.sha256(Path(core.__file__).read_bytes()).hexdigest(),'observations':len(result),'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))
"""
    child = subprocess.run(
        [sys.executable, "-c", script, str(source), str(Path(args.output).resolve())],
        cwd=source,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join([str(source), str(source / "backend"), str(author / "tests")]),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    if child.returncode:
        raise SystemExit(child.stderr or child.stdout)
    print(child.stdout.strip())


if __name__ == "__main__":
    main()

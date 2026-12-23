"""Capture actual pre-migration authenticated thumbnail HTTP behavior."""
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
    script = '''import hashlib,inspect,json,sys,tempfile
from dataclasses import replace
from pathlib import Path
from unittest import mock
import ab_monitor.main as main
from playback_thumbnails_parity_scenarios import observations
source=Path(sys.argv[1]).resolve()
assert Path(main.__file__).resolve()==source/'backend/ab_monitor/main.py'
def app_factory(config):
    return main.create_app(replace(config,legacy_module=source/'ab_bangumi_monitor.py'))
def permit_context(client,gate):
    endpoint=next(route.endpoint for route in client.app.routes if getattr(route,'path','')=='/api/v1/library/{bangumi_id}/episodes/{episode}/thumbnail')
    assert 'video_path.stat().st_mtime_ns' in inspect.getsource(endpoint),'Refuse migrated thumbnail endpoint'
    assert Path(inspect.getfile(endpoint)).resolve()==source/'backend/ab_monitor/main.py'
    return mock.patch.object(main,'_THUMBNAIL_SEMAPHORE',gate)
with tempfile.TemporaryDirectory() as folder:
    rows=observations(Path(folder),app_factory,permit_context)
output=Path(sys.argv[2])
output.write_text(json.dumps(rows,ensure_ascii=False,sort_keys=True,indent=2)+'\\n')
print(json.dumps({'scenarios':len(rows),'source_sha256':hashlib.sha256(Path(main.__file__).read_bytes()).hexdigest(),'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))
'''
    child = subprocess.run([sys.executable, "-c", script, str(source), str(Path(args.output).resolve())], cwd=source,
                           env={**os.environ, "PYTHONPATH": os.pathsep.join([str(source / "backend"), str(author / "tests")])},
                           capture_output=True, text=True, timeout=90)
    if child.returncode:
        raise SystemExit(child.stderr or child.stdout)
    print(child.stdout.strip())


if __name__ == "__main__":
    main()

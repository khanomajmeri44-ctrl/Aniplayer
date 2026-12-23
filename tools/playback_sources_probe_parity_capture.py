"""Capture actual pre-migration source/probe behavior with controlled media."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-root', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    source = Path(args.source_root).resolve()
    author = Path(__file__).resolve().parents[1]
    script = '''import hashlib,inspect,json,sys,tempfile
from pathlib import Path
from types import SimpleNamespace
import ab_bangumi_monitor as core
from playback_sources_probe_parity_scenarios import observations
source=Path(sys.argv[1]).resolve()
assert Path(core.__file__).resolve()==source/'ab_bangumi_monitor.py'
assert 'cached_with_audio' in inspect.getsource(core.Monitor.video_metadata),'Refuse migrated probe facade'
assert 'raw_episode = safe_episode_int' in inspect.getsource(core.Monitor.video_candidates_for_item),'Refuse migrated source facade'
def probe_factory(settings,cache,probe):
    core.MEDIA_STORAGE_GUARD=SimpleNamespace(run_probe=probe)
    owner=core.Monitor.__new__(core.Monitor)
    owner.settings,owner.cache=settings,cache
    return owner
def source_factory(settings,validator,status,refresh):
    owner=core.Monitor.__new__(core.Monitor)
    owner.settings,owner.media_path_validator=settings,validator
    owner.status_item_by_id,owner.status_snapshot=status,refresh
    return owner
with tempfile.TemporaryDirectory() as folder:
    result=observations(Path(folder),source_factory,probe_factory,core.video_cache_key)
output=Path(sys.argv[2])
output.write_text(json.dumps(result,ensure_ascii=False,sort_keys=True,indent=2)+'\\n')
print(json.dumps({'observations':len(result),'source_sha256':hashlib.sha256(Path(core.__file__).read_bytes()).hexdigest(),'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))
'''
    child = subprocess.run([sys.executable, '-c', script, str(source), str(Path(args.output).resolve())],
                           cwd=source, env={**os.environ, 'PYTHONPATH': os.pathsep.join([
                               str(source), str(source / 'backend'), str(author / 'tests')])},
                           capture_output=True, text=True, timeout=30)
    if child.returncode:
        raise SystemExit(child.stderr or child.stdout)
    print(child.stdout.strip())


if __name__ == '__main__':
    main()

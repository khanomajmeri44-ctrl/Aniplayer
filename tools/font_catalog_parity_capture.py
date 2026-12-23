"""Capture actual pre-migration font catalog/upload behavior with controlled font files."""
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
import ab_bangumi_monitor as core
from font_catalog_parity_scenarios import all_observations
source=Path(sys.argv[1]).resolve()
assert Path(core.__file__).resolve()==source/'ab_bangumi_monitor.py'
assert Path(core._rules_paths.__file__).resolve().is_relative_to(source/'backend')
assert 'entries.extend(self.system_subtitle_font_entries())' in inspect.getsource(core.Monitor.subtitle_font_entries),'Refuse migrated font facade'
assert 'self.app_settings.save()' in inspect.getsource(core.Monitor.upload_subtitle_font_payload),'Refuse migrated upload facade'
def owner_factory(settings,cache,preferences,system_roots):
    owner=core.Monitor.__new__(core.Monitor)
    owner.settings,owner.cache,owner.app_settings=settings,cache,preferences
    owner.system_font_roots=system_roots
    return owner
with tempfile.TemporaryDirectory() as folder:
    result=all_observations(Path(folder),owner_factory,core)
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

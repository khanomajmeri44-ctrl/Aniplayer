"""Capture source-proven old upload planning traces without real external access."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    source = Path(args.source_root).resolve()
    author = Path(__file__).resolve().parents[1]
    script = r"""
import hashlib,inspect,json,sys,tempfile
from pathlib import Path
from types import SimpleNamespace
import ab_bangumi_monitor as core
from upload_planning_parity_scenarios import observations
source=Path(sys.argv[1]).resolve()
assert Path(core.__file__).resolve()==source/'ab_bangumi_monitor.py'
assert 'client = self.ai_client()' in inspect.getsource(core.Monitor.bulk_upload_plan_payload), 'Refuse migrated planning facade'
def make(inputs):
 owner=core.Monitor.__new__(core.Monitor)
 owner.settings=inputs.settings
 owner.ai_client=lambda: inputs
 owner.qb=SimpleNamespace(torrents=lambda:inputs.call("torrents"))
 owner.rss=SimpleNamespace(registered_purpose=lambda u:inputs.call("purpose",u),fetch_bytes=lambda u,**k:inputs.call("fetch_bytes",u,**k))
 owner.status_item_by_id=lambda n:inputs.call("status",n)
 owner.torrent_context=lambda n:inputs.call("torrent_context",n)
 owner.rss_source_context=lambda **k:inputs.call("source",**k)
 owner.source_upload_context=lambda p:inputs.call("source",p)
 owner.ensure_upload_targets_available=lambda h:inputs.call("ensure",h)
 return owner
with tempfile.TemporaryDirectory() as directory:
 value=observations(Path(directory),make,core)
Path(sys.argv[2]).write_text(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+'\n')
print(json.dumps({'observations':len(value),'source_sha256':hashlib.sha256(Path(core.__file__).read_bytes()).hexdigest(),'sha256':hashlib.sha256(Path(sys.argv[2]).read_bytes()).hexdigest()}))
"""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(source), str(source / "backend"), str(author / "tests")])}
    child = subprocess.run(
        [sys.executable, "-c", script, str(source), str(Path(args.output).resolve())],
        cwd=source,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if child.returncode:
        raise SystemExit(child.stderr or child.stdout)
    print(child.stdout.strip())


if __name__ == "__main__":
    main()

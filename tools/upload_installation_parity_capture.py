"""Capture real old upload transaction effects with source provenance checks."""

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
import inspect,json,sys,tempfile,hashlib
from pathlib import Path
from types import SimpleNamespace
import ab_bangumi_monitor as core
from upload_installation_parity_scenarios import observations
root=Path(sys.argv[1]).resolve()
assert Path(core.__file__).resolve()==root/'ab_bangumi_monitor.py'
assert 'os.replace' in inspect.getsource(core.Monitor.install_uploaded_media),'Refuse migrated upload facade'
def make(path,cache):
 owner=core.Monitor.__new__(core.Monitor)
 owner.settings=SimpleNamespace(downloads_host=path)
 owner.cache=cache
 return owner
with tempfile.TemporaryDirectory() as directory:
 result=observations(make,Path(directory))
Path(sys.argv[2]).write_text(json.dumps(result,ensure_ascii=False,indent=2,sort_keys=True)+'\n')
print(json.dumps({'observations':len(result),'source_sha256':hashlib.sha256(Path(core.__file__).read_bytes()).hexdigest(),'sha256':hashlib.sha256(Path(sys.argv[2]).read_bytes()).hexdigest()}))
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

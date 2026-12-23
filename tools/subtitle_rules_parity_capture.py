"""Capture source-proven original subtitle rules, refusing migrated facades."""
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
    script = '''import ast,hashlib,json,sys,tempfile
from pathlib import Path
import ab_bangumi_monitor as core
from subtitle_rules_parity_scenarios import EXPORTS,observations
source=Path(sys.argv[1]).resolve()
assert Path(core.__file__).resolve()==source/'ab_bangumi_monitor.py'
tree=ast.parse(Path(core.__file__).read_text())
functions={n.name:n for n in tree.body if isinstance(n,ast.FunctionDef)}
for name in EXPORTS:
    node=functions[name]
    assert all(not(isinstance(n,ast.Name) and n.id=='_subtitle_rules') for n in ast.walk(node))
with tempfile.TemporaryDirectory() as folder:
    rows=observations(core,Path(folder))
output=Path(sys.argv[2]);output.parent.mkdir(parents=True,exist_ok=True)
output.write_text(json.dumps(rows,ensure_ascii=False,sort_keys=True,indent=2)+'\\n')
print(json.dumps({'scenarios':len(rows),'functions':len(EXPORTS),'source':str(source),'source_sha256':hashlib.sha256(Path(core.__file__).read_bytes()).hexdigest(),'sha256':hashlib.sha256(output.read_bytes()).hexdigest()}))
'''
    child = subprocess.run(
        [sys.executable, "-c", script, str(source), str(Path(args.output).resolve())],
        cwd=source,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(source / "backend"), str(author / "tests")])},
        capture_output=True, text=True, timeout=60,
    )
    if child.returncode:
        raise SystemExit(child.stderr or child.stdout)
    print(child.stdout.strip())


if __name__ == "__main__":
    main()

"""Capture actual unchanged legacy function bodies from an explicit source file."""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tests'))
    from rules_parity_scenarios import RULE_NAMES, scenarios
    source = args.source_root.resolve() / 'ab_bangumi_monitor.py'
    text = source.read_text()
    tree = ast.parse(text)
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in RULE_NAMES]
    assert {node.name for node in functions} == RULE_NAMES
    for node in functions:
        if len(node.body) == 1 and isinstance(node.body[0], ast.Return) and isinstance(node.body[0].value, ast.Call):
            receiver = ast.unparse(node.body[0].value.func)
            if receiver.startswith('_rules_'):
                raise RuntimeError('Select an unchanged baseline, not the new delegating facade')
    constants = [node for node in tree.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id in {'_CHINESE_NUMERAL_DIGITS', '_BANGUMI_INSTALLMENT_IDENTITIES', 'QB_ALIAS_DIRNAME', 'DEFAULT_MAGNET_TRACKERS'} for target in node.targets)]
    namespace = {}
    prelude = 'from __future__ import annotations\nimport re, email.utils, urllib.parse\nfrom typing import Any, Iterable\nfrom pathlib import Path, PurePosixPath\n'
    body = '\n\n'.join(ast.get_source_segment(text, node) for node in constants + functions)
    exec(compile(prelude + body, str(source), 'exec'), namespace)
    with tempfile.TemporaryDirectory(prefix='rules-capture-') as directory:
        result = scenarios(SimpleNamespace(**namespace), Path(directory))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    print(f'Captured {len(result)} cases from {source}; source SHA256={hashlib.sha256(text.encode()).hexdigest()}')


if __name__ == '__main__':
    main()

"""Require fixed scanning facades and direct catalog assembly of the new owner."""
from __future__ import annotations

import ast
import copy
from pathlib import Path

SCANNING_EXPORTS = {'alternate_season_names', 'scan_path_candidates', 'scan_files'}
CONTRACT = '''
def alternate_season_names(name):
    return _catalog_scanning.alternate_season_names(name)
def scan_path_candidates(path):
    return _catalog_scanning.scan_path_candidates(path)
def scan_files(path, qb_by_host_path, manual_uploads=None):
    return _catalog_scanning.scan_files(path, qb_by_host_path, manual_uploads)
'''


def catalog_scanning_ownership_violations(root: Path) -> list[str]:
    path = root / 'ab_bangumi_monitor.py'
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError:
        return ['catalog scanning facade syntax invalid']
    # Small synthetic fixtures for unrelated domains need no scanning facade.
    if (not any(isinstance(n, ast.alias) and n.asname == '_catalog_scanning' for n in ast.walk(tree))
            and not any(isinstance(n, ast.FunctionDef) and n.name in SCANNING_EXPORTS for n in tree.body)
            and not any(isinstance(n, ast.Attribute) and n.attr == 'CatalogBuildService' for n in ast.walk(tree))):
        return []
    expected = {n.name: n for n in ast.parse(CONTRACT).body if isinstance(n, ast.FunctionDef)}

    def normalized(node):
        result = copy.deepcopy(node)
        for part in ast.walk(result):
            if isinstance(part, ast.arg):
                part.annotation = None
            elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)):
                part.returns = None
        return ast.dump(result)

    seen, violations = set(), []
    pending = list(tree.body)
    while pending:
        node = pending.pop(0)
        names = set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            names.update(alias.asname or alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.For, ast.AsyncFor, ast.NamedExpr)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names.update(part.id for target in targets for part in ast.walk(target) if isinstance(part, ast.Name))
        for name in names & SCANNING_EXPORTS:
            if name in seen or normalized(node) != normalized(expected[name]):
                violations.append(f'ab_bangumi_monitor.py:{node.lineno}: duplicate catalog scanning owner {name}')
            seen.add(name)
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            pending.extend(ast.iter_child_nodes(node))
    for name in sorted(SCANNING_EXPORTS - seen):
        violations.append(f'ab_bangumi_monitor.py: missing catalog scanning facade {name}')
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == 'CatalogBuildService'):
            keyword = next((k.value for k in node.keywords if k.arg == 'scan'), None)
            if not (isinstance(keyword, ast.Attribute) and keyword.attr == 'scan_files'
                    and isinstance(keyword.value, ast.Name) and keyword.value.id == '_catalog_scanning'):
                violations.append(f'ab_bangumi_monitor.py:{node.lineno}: legacy catalog scanning assembly')
    return violations


def check_catalog_build_ownership(root: Path, bound_names, module_execution_nodes, plain_forwarder) -> list[str]:
    path = root / "ab_bangumi_monitor.py"
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:
        return ["catalog build facade syntax invalid"]
    signature = ast.parse("def build(self, force_refresh=False): pass").body[0]
    assert isinstance(signature, ast.FunctionDef)
    violations = []
    for part in module_execution_nodes(tree):
        if bound_names(part) & {"VIDEO_EXTENSIONS"}:
            value = part.value if isinstance(part, (ast.Assign, ast.AnnAssign)) else None
            if not (isinstance(value, ast.Attribute) and value.attr == "VIDEO_EXTENSIONS"
                    and isinstance(value.value, ast.Name) and value.value.id == "_catalog_build"):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate catalog video extension rules")
        if isinstance(part, (ast.Assign, ast.AnnAssign)):
            targets = part.targets if isinstance(part, ast.Assign) else [part.target]
            if any(isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
                   and target.value.id == "Monitor" and target.attr == "build" for target in targets):
                violations.append(f"ab_bangumi_monitor.py:{part.lineno}: duplicate external catalog build binding")
        if not isinstance(part, ast.ClassDef) or part.name != "Monitor":
            continue
        for member in module_execution_nodes(ast.Module(body=part.body, type_ignores=[])):
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name == "build":
                if not plain_forwarder(member, signature, "self.catalog_builder", method=True):
                    violations.append(f"ab_bangumi_monitor.py:{member.lineno}: duplicate catalog build owner")
            elif bound_names(member) & {"build"}:
                violations.append(f"ab_bangumi_monitor.py:{getattr(member, 'lineno', 1)}: duplicate catalog build binding")
    return violations


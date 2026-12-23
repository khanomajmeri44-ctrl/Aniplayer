"""Worker controllers depend on ports; retired qB scheduler cannot be rewired."""
from __future__ import annotations

import ast
from pathlib import Path


def worker_scheduling_violations(root: Path) -> list[str]:
    violations = []
    backend = root / 'backend/ab_monitor'
    for path in backend.rglob('*.py'):
        relative = path.relative_to(backend).as_posix()
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            reason = None
            if isinstance(node, ast.ImportFrom):
                module = node.module or ''
                retired = module.endswith('stalled_downloads') or any(a.name == 'StalledDownloadScheduler' for a in node.names)
                if retired and relative != 'services/stalled_downloads.py':
                    reason = 'retired stalled scheduler cannot enter modern runtime'
                if relative.startswith('worker_scheduling/') and (module.endswith(('worker', 'runtime.factory', 'integrations.legacy'))):
                    reason = 'worker scheduling controllers must use narrow ports'
            if isinstance(node, ast.Import) and any(a.name.endswith('stalled_downloads') for a in node.names):
                reason = 'retired stalled scheduler cannot enter modern runtime'
            if isinstance(node, ast.Attribute) and node.attr in {'stalled_downloads', 'schedule_stalled_downloads'}:
                reason = 'retired stalled scheduler capability or phase'
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == 'getattr' and len(node.args) > 1
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value in {'stalled_downloads', 'schedule_stalled_downloads'}):
                reason = 'retired stalled scheduler dynamic capability'
            if reason:
                violations.append(f'{path.relative_to(root)}:{node.lineno}: {reason}')
    return violations

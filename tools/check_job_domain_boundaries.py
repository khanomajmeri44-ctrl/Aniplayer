#!/usr/bin/env python3
"""G1 gate: reject old task APIs everywhere in the modern backend.

No package or adapter file exemptions. The retired ModernMonitor composition
has no allowances. Dynamic attribute names
are resolved through literals/aliases/concatenation; unresolved Monitor access
is rejected rather than assumed harmless.
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

# 旧 Monitor 的任务管理标识符(方法/属性)。
LEGACY_JOB_IDENTIFIERS = frozenset(
    {
        "_background_jobs_unlocked",
        "_save_background_jobs_unlocked",
        "_set_background_job",
        "_background_job_cancel_requested",
        "_finish_canceled_background_job",
        "cleanup_background_jobs_unlocked",
        "mark_stale_background_jobs",
        "recover_stale_background_jobs",
        "jobs_payload",
        "job_action_payload",
        "_public_job",
        "job_lock",
        "_subscribe_job_worker",
        "_upload_finalize_job_worker",
        "enqueue_subscribe_job",
        "enqueue_upload_finalize_job",
        "ensure_upload_targets_available",
    }
)

SCAN_ROOT = Path("backend/ab_monitor")
JOB_INTERNAL_IDENTIFIERS = frozenset({"_store", "_guarded_update", "_background_job_store", "_service", "_engine"})


def iter_python_files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*.py") if "__pycache__" not in path.parts)


def find_violations(path: Path) -> list[str]:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"{path}: cannot parse ({exc})"]
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    # Keep bindings in their lexical scope and preserve every possible write.
    # A later safe assignment (or a same-name local in another function) must
    # never erase evidence of an earlier forbidden dynamic access.
    scope_nodes = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda,
                   ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)
    scopes = [node for node in ast.walk(tree) if isinstance(node, scope_nodes)]
    bindings: dict[ast.AST, dict[str, list[ast.expr | None]]] = {scope: {} for scope in scopes}

    def scope_of(node: ast.AST) -> ast.AST:
        current = parents.get(node)
        while current is not None and not isinstance(current, scope_nodes):
            current = parents.get(current)
        return current or tree

    # Python global/nonlocal declarations redirect all writes and reads in
    # that lexical scope, even when the declaration follows the access.
    symbols: dict[ast.AST, set[str]] = {scope: set() for scope in scopes}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            symbols[scope_of(node)].add(node.id)
        elif isinstance(node, ast.arg):
            symbols[scope_of(node)].add(node.arg)
    redirects: dict[ast.AST, dict[str, ast.AST]] = {scope: {} for scope in scopes}
    for node in ast.walk(tree):
        scope = scope_of(node)
        if isinstance(node, ast.Global):
            for name in node.names:
                redirects[scope][name] = tree
        elif isinstance(node, ast.Nonlocal):
            for name in node.names:
                outer = scope_of(scope)
                while outer is not tree and name not in symbols[outer]:
                    outer = scope_of(outer)
                redirects[scope][name] = outer

    def bind(scope: ast.AST, target: ast.AST, value: ast.expr | None) -> None:
        if isinstance(target, ast.Name):
            destination = redirects[scope].get(target.id, scope)
            bindings[destination].setdefault(target.id, []).append(value)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for element in target.elts:
                bind(scope, element, None)

    for scope in scopes:
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            args = scope.args
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
                if arg is not None:
                    bindings[scope].setdefault(arg.arg, []).append(None)
    for node in ast.walk(tree):
        scope = scope_of(node)
        if isinstance(node, ast.Assign):
            for target in node.targets:
                bind(scope, target, node.value)
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            bind(scope, node.target, node.value)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            bind(scope, node.target, None)
        elif isinstance(node, ast.NamedExpr):
            bind(scope, node.target, node.value)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bindings[scope].setdefault(node.name, []).append(None)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                bind(scope, ast.Name(id=alias.asname or alias.name.split(".")[0]), None)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                value = ast.Name(id=alias.name) if node.module == "builtins" else None
                bind(scope, ast.Name(id=alias.asname or alias.name), value)

    def values_for(node: ast.Name) -> tuple[ast.AST, list[ast.expr | None]]:
        scope = scope_of(node)
        while True:
            destination = redirects[scope].get(node.id, scope)
            if node.id in bindings[destination]:
                return destination, bindings[destination][node.id]
            if destination is tree or scope is tree:
                return tree, [None]
            scope = scope_of(scope)

    def accessor(node: ast.expr, seen: frozenset[tuple[ast.AST, str]] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr in {"getattr", "setattr", "delattr"}
        if isinstance(node, ast.Name):
            if node.id in {"getattr", "setattr", "delattr"}:
                return True
            scope, values = values_for(node)
            key = (scope, node.id)
            if key not in seen:
                return any(value is not None and accessor(value, seen | {key}) for value in values)
        return False

    def literals(node: ast.expr, seen: frozenset[tuple[ast.AST, str]] = frozenset()) -> set[str | None]:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return {node.value}
        if isinstance(node, ast.Name):
            scope, values = values_for(node)
            key = (scope, node.id)
            if key in seen:
                return {None}
            result: set[str | None] = set()
            for value in values:
                result.update(literals(value, seen | {key}) if value is not None else {None})
            return result
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return {left + right if left is not None and right is not None else None
                    for left in literals(node.left, seen) for right in literals(node.right, seen)}
        return {None}

    def legacy_receiver(node: ast.expr, seen: frozenset[tuple[ast.AST, str]] = frozenset()) -> bool:
        if isinstance(node, ast.Attribute):
            return node.attr in {"monitor", "legacy"} or legacy_receiver(node.value, seen)
        if isinstance(node, ast.Name):
            if node.id in {"monitor", "legacy", "core"}:
                return True
            scope, values = values_for(node)
            key = (scope, node.id)
            if key not in seen:
                return any(value is not None and legacy_receiver(value, seen | {key}) for value in values)
        return False

    def declared_internal_access(node: ast.Attribute) -> bool:
        relative = path.parts[-4:]
        ancestor = parents.get(node)
        method = None
        cls = None
        while ancestor is not None:
            if method is None and isinstance(ancestor, (ast.FunctionDef, ast.AsyncFunctionDef)):
                method = ancestor.name
            if isinstance(ancestor, ast.ClassDef):
                cls = ancestor.name
                break
            ancestor = parents.get(ancestor)
        if relative == ("backend", "ab_monitor", "hardsub", "ocr.py") and cls == "RapidOcrEngine" and node.attr == "_engine":
            # hardsub OCR 引擎是本域新类的自家私有属性, 与旧 legacy qb 引擎无关。
            return isinstance(node.value, ast.Name) and node.value.id == "self" and bool(method)
        if relative == ("backend", "ab_monitor", "jobs", "legacy_execution.py") and cls == "LegacyJobExecutionAdapter" and node.attr == "_engine":
            return isinstance(node.value, ast.Name) and node.value.id == "self" and method in {"__init__", "run_subscribe_job", "run_upload_finalize_job", "begin_commit"}
        if relative == ("backend", "ab_monitor", "jobs", "ports.py") and node.attr == "_service":
            parent = parents.get(node)
            exact_delegations = {"defer": "defer_execution", "record_post_completion_step": "record_post_completion_step"}
            if cls == "DomainJobExecution" and method in exact_delegations:
                return (isinstance(node.value, ast.Name) and node.value.id == "self"
                        and isinstance(parent, ast.Attribute) and parent.attr == exact_delegations[method]
                        and isinstance(parents.get(parent), ast.Call))
            allowed = {
                "_DomainRole": {"_owns"},
                "DomainJobQueries": {"get", "find", "public_projection", "list_for_user"},
                "DomainJobSubmission": {"submit", "submit_atomic"},
                "DomainJobExecution": {"claim", "execution_context", "execution_state", "invalidate_execution", "cancel_requested", "progress", "complete", "fail", "finish_canceled", "commit_execution", "enter_uncancelable_phase"},
                "DomainJobCoordination": {"reconcile", "resolve_series_review"},
                "PublicJobQueries": {"list_for_user"},
                "PublicJobControl": {"job_action"},
                "WorkerJobMaintenance": {"get", "queued_jobs", "recover_stale", "expire_queued"},
            }
            parent = parents.get(node)
            return (method in allowed.get(cls, set()) and isinstance(node.value, ast.Name)
                    and node.value.id == "self" and isinstance(parent, ast.Attribute)
                    and isinstance(parents.get(parent), ast.Call))
        if relative == ("backend", "ab_monitor", "jobs", "service.py") and cls == "BackgroundJobService":
            return isinstance(node.value, ast.Name) and node.value.id == "self" and node.attr in {"_store", "_guarded_update"}
        if relative == ("backend", "ab_monitor", "jobs", "store.py") and cls == "LifetimeJobStore":
            return (isinstance(node.value, ast.Name) and node.value.id == "self" and node.attr == "_store"
                    and method in {"__init__", "_locked", "read", "replace_all", "apply"})
        if relative == ("backend", "ab_monitor", "jobs", "legacy_bridge.py") and cls == "MonitorJobsBridgeMixin":
            if node.attr == "_background_job_store" and method in {"_background_jobs_unlocked", "_save_background_jobs_unlocked"}:
                return isinstance(node.value, ast.Name) and node.value.id == "self"
            if node.attr == "_guarded_update" and method == "_set_background_job":
                return (isinstance(node.value, ast.Attribute) and node.value.attr == "background_jobs"
                        and isinstance(node.value.value, ast.Name) and node.value.value.id == "self")
        return False

    execution_aliases = {"job_execution"}
    for _ in range(4):
        for item in ast.walk(tree):
            if isinstance(item, ast.Assign) and ((isinstance(item.value, ast.Attribute) and item.value.attr in execution_aliases) or (isinstance(item.value, ast.Name) and item.value.id in execution_aliases)):
                execution_aliases.update(target.id for target in item.targets if isinstance(target, ast.Name))
    def execution_receiver(value: ast.AST) -> bool:
        return (isinstance(value, ast.Attribute) and value.attr in execution_aliases) or (isinstance(value, ast.Name) and value.id in execution_aliases)
    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "jobs" and execution_receiver(node.value):
            violations.append(f"{path}:{node.lineno}: execution adapter task engine escape")
        if isinstance(node, ast.Call) and accessor(node.func) and len(node.args) >= 2 and execution_receiver(node.args[0]) and "jobs" in literals(node.args[1]):
            violations.append(f"{path}:{node.lineno}: execution adapter task engine escape")
        if isinstance(node, ast.Attribute) and node.attr in LEGACY_JOB_IDENTIFIERS:
            violations.append(f"{path}:{node.lineno}: legacy job attribute '{node.attr}'")
        elif isinstance(node, ast.Attribute) and node.attr in JOB_INTERNAL_IDENTIFIERS:
            if not declared_internal_access(node):
                violations.append(f"{path}:{node.lineno}: private job storage access '{node.attr}'")
        elif isinstance(node, ast.Call) and accessor(node.func) and len(node.args) >= 2:
            names = literals(node.args[1])
            forbidden = names & (LEGACY_JOB_IDENTIFIERS | JOB_INTERNAL_IDENTIFIERS)
            if forbidden or (None in names and legacy_receiver(node.args[0])):
                description = ", ".join(sorted(forbidden)) if forbidden else "unresolved name"
                violations.append(f"{path}:{node.lineno}: dynamic legacy job access '{description}'")
    return violations


def find_standalone_violations(path: Path) -> list[str]:
    """The standalone core may inherit the fixed facade, never regain task rules."""
    if not path.exists():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"{path}: cannot parse ({exc})"]
    owned = LEGACY_JOB_IDENTIFIERS - {"job_lock", "ensure_upload_targets_available"}
    violations = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef) or node.name != "Monitor":
            continue
        if not any(isinstance(base, ast.Name) and base.id == "_MonitorJobsBridgeMixin" for base in node.bases):
            violations.append(f"{path}:{node.lineno}: standalone Monitor must inherit the fixed task facade")
        for method in node.body:
            if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name in owned:
                violations.append(f"{path}:{method.lineno}: standalone task rule override {method.name}")
    aliases = {"Monitor"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and node.value.id in aliases:
            aliases.update(target.id for target in node.targets if isinstance(target, ast.Name))
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store)
                and isinstance(node.value, ast.Name) and node.value.id in aliases and node.attr in owned):
            violations.append(f"{path}:{node.lineno}: standalone task facade cannot be rebound: {node.attr}")
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "setattr"
                and len(node.args) >= 2 and isinstance(node.args[0], ast.Name) and node.args[0].id in aliases):
            violations.append(f"{path}:{node.lineno}: standalone task facade cannot be dynamically rebound")
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="repository root (default: cwd)")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    scan_root = root / SCAN_ROOT
    if not scan_root.exists():
        print(f"scan root missing: {scan_root}", file=sys.stderr)
        return 2

    violations: list[str] = find_standalone_violations(root / "ab_bangumi_monitor.py")
    for path in iter_python_files(scan_root):
        violations.extend(find_violations(path))

    if violations:
        print(f"job-domain boundary violations: {len(violations)}")
        for line in violations:
            print(f"  {line}")
        print(
            "\n已迁移路径不得直接调用旧 Monitor 的任务管理能力; "
            "请改用 runtime.jobs 中按角色和任务类型限定的能力。确需保留旧调用的, "
            "必须在 jobs/legacy_bridge.py 或 jobs/legacy_execution.py 中声明。"
        )
        return 1
    print("job-domain boundary check: clean")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

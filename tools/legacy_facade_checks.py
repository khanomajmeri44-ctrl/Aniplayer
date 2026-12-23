"""AST-only checks for forwarding contracts and relocated imports.

Load this tooling by path. Never import the application to inspect its code.
"""
from __future__ import annotations

import ast
import copy
from pathlib import Path


def bound_names(node: ast.AST) -> set[str]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        return {node.name}
    names: set[str] = set()
    targets: list[ast.AST] = []
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.For, ast.AsyncFor, ast.AugAssign, ast.NamedExpr)):
        targets = [node.target]
    elif isinstance(node, (ast.With, ast.AsyncWith)):
        targets = [item.optional_vars for item in node.items if item.optional_vars is not None]
    elif isinstance(node, ast.Delete):
        targets = list(node.targets)
    elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and node.name:
        names.add(node.name)
    elif isinstance(node, ast.MatchMapping) and node.rest:
        names.add(node.rest)
    elif isinstance(node, (ast.Import, ast.ImportFrom)):
        names.update(alias.asname or (alias.name if isinstance(node, ast.ImportFrom) else alias.name.split('.')[0])
                     for alias in node.names)
    # In an indexed or attribute target, the object and key are reads.
    # Destructuring can mix those reads with actual local bindings.
    names.update(
        value.id
        for target in targets
        for value in ast.walk(target)
        if isinstance(value, ast.Name) and isinstance(value.ctx, (ast.Store, ast.Del))
    )
    return names


def module_execution_nodes(tree: ast.Module) -> list[ast.AST]:
    """Visit module execution blocks without descending into callable bodies."""
    nodes: list[ast.AST] = []
    pending: list[ast.AST] = list(reversed(tree.body))
    while pending:
        node = pending.pop()
        nodes.append(node)
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        pending.extend(reversed(list(ast.iter_child_nodes(node))))
    return nodes


def normalized(node: ast.AST) -> str:
    """Type hints can evolve. Parameters, defaults, decorators and bodies must agree."""
    value = copy.deepcopy(node)
    for part in ast.walk(value):
        if isinstance(part, ast.arg):
            part.annotation = None
        elif isinstance(part, (ast.FunctionDef, ast.AsyncFunctionDef)):
            part.returns = None
    return ast.dump(value)


class Facade:
    """A fixed set of module exports and instance methods for one owner."""

    def __init__(self, name: str, imports: set[str], contract: str):
        self.name = name
        self.imports = frozenset(imports)
        self.expected: dict[str, str] = {}
        methods = set()
        for part in ast.parse(contract).body:
            keys = bound_names(part)
            if len(keys) != 1 or not isinstance(part, (ast.FunctionDef, ast.Assign)):
                raise ValueError(f"Expected one public binding in {name} contract: {ast.dump(part)}")
            key = keys.pop()
            if key in self.expected:
                raise ValueError(f"Duplicate {name} contract for {key}")
            self.expected[key] = normalized(part)
            if isinstance(part, ast.FunctionDef):
                args = part.args.posonlyargs + part.args.args
                if args and args[0].arg == "self":
                    methods.add(key)
        self.methods = frozenset(methods)
        self.exports = frozenset(self.expected) - self.methods


def _outside_writes(tree: ast.Module, owners: dict[str, Facade]) -> list[str]:
    """A second owner can also appear after class construction or inside a callback."""
    violations = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.ctx, (ast.Store, ast.Del))
            and isinstance(node.value, ast.Name)
            and node.value.id == "Monitor"
            and node.attr in owners
        ):
            violations.append(
                f"ab_bangumi_monitor.py:{node.lineno}: duplicate {owners[node.attr].name} external binding {node.attr}"
            )
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in {"setattr", "delattr"}
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Name)
            and node.args[0].id == "Monitor"
        ):
            key = node.args[1]
            if isinstance(key, ast.Constant):
                if key.value not in owners:
                    continue
                label = f"{owners[key.value].name} external binding {key.value}"
            else:
                label = "dynamic Monitor binding"
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: reflected {label}")
    return violations


def check(root: Path, *facades: Facade) -> list[str]:
    """Validate all selected contracts against one parse, keeping class and module scopes distinct."""
    path = root / "ab_bangumi_monitor.py"
    complete = (root / "backend/ab_monitor/playback").is_dir()
    if not path.is_file():
        return ["ab_bangumi_monitor.py: required playback facade file missing"] if complete else []
    try:
        tree = ast.parse(path.read_text())
    except SyntaxError as exc:
        return [f"ab_bangumi_monitor.py:{exc.lineno}: invalid facade syntax"]

    methods: dict[str, Facade] = {}
    exports: dict[str, Facade] = {}
    for facade in facades:
        for name in facade.expected:
            if name in methods or name in exports:
                raise ValueError(f"Conflicting legacy contracts for {name}")
            owner = methods if name in facade.methods else exports
            owner[name] = facade

    seen: set[str] = set()
    declarations: set[str] = set()
    violations = _outside_writes(tree, methods) if methods else []

    def inspect(node: ast.AST, *, in_monitor: bool) -> None:
        owners, other = (methods, exports) if in_monitor else (exports, methods)
        names = bound_names(node)
        if not in_monitor:
            declarations.update(names)
        for name in sorted(other.keys() & names):
            violations.append(f"ab_bangumi_monitor.py:{node.lineno}: {other[name].name} owner in wrong scope {name}")
        for name in sorted(owners.keys() & names):
            facade = owners[name]
            if name in seen or normalized(node) != facade.expected[name]:
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate {facade.name} owner {name}")
            seen.add(name)

    monitor_seen = False
    for node in module_execution_nodes(tree):
        if isinstance(node, ast.ClassDef) and node.name == "Monitor":
            if monitor_seen and methods:
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: duplicate Monitor class")
            monitor_seen = True
            for member in module_execution_nodes(ast.Module(body=node.body, type_ignores=[])):
                inspect(member, in_monitor=True)
        else:
            if methods and "Monitor" in bound_names(node):
                violations.append(f"ab_bangumi_monitor.py:{node.lineno}: Monitor binding replaced")
            inspect(node, in_monitor=False)

    # Small isolated modules can legitimately contain only one domain. A full
    # repository must still reject removal of both the imports and the wrappers.
    for facade in facades:
        if complete or facade.imports & declarations or facade.expected.keys() & seen:
            for name in sorted(facade.expected.keys() - seen):
                violations.append(f"ab_bangumi_monitor.py: missing {facade.name} facade {name}")
    return violations


def module_moves(package: Path) -> dict[str, str]:
    """Read declarative ownership rules without executing application code."""
    moves: dict[str, str] = {}
    for source in sorted(package.glob("*/boundary_manifest.py")):
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
                continue
            if (not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name)
                    or node.targets[0].id != "MODULE_MOVES" or not isinstance(node.value, ast.Dict)):
                raise ValueError(f"{source}: expected a literal MODULE_MOVES dictionary")
            for key, value in zip(node.value.keys, node.value.values, strict=True):
                old, new = ast.literal_eval(key), ast.literal_eval(value)
                if (not isinstance(old, str) or not isinstance(new, str) or old == new or old in moves
                        or not old.startswith(package.name + ".")
                        or not new.startswith(f"{package.name}.{source.parent.name}.")
                        or not all(part.isidentifier() for name in (old, new) for part in name.split("."))):
                    raise ValueError(f"{source}: invalid or duplicated module move")
                moves[old] = new
    return moves


def import_from_name(node: ast.ImportFrom, relative: str) -> str:
    """Resolve Python's relative levels using the file's package."""
    if not node.level:
        return node.module or ""
    package = ["ab_monitor", *relative.split("/")[:-1]]
    prefix = package[:max(0, len(package) - node.level + 1)]
    return ".".join([*prefix, *([node.module] if node.module else [])])


def imported_paths(node: ast.ImportFrom | ast.Import, relative: str) -> set[str]:
    if isinstance(node, ast.Import):
        return {alias.name for alias in node.names}
    module = import_from_name(node, relative)
    return {module, *(f"{module}.{alias.name}" for alias in node.names)}

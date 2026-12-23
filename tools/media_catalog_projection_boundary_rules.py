"""Keep catalog presentation in its new owner, with fixed service facades."""
from __future__ import annotations

import ast
from pathlib import Path


def media_catalog_projection_ownership_violations(root: Path) -> list[str]:
    relative = "backend/ab_monitor/services/media_library.py"
    path = root / relative
    if not path.is_file():
        return []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        return [f"{relative}:{exc.lineno}: invalid media catalog facade"]
    methods = {
        "_virtual_item": "self._catalog_projection()._virtual_item(item)",
        "_apply_franchise_decisions": "self._catalog_projection()._apply_franchise_decisions(groups)",
        "_merge_series_groups": "self._catalog_projection()._merge_series_groups(items)",
        "enrich_catalog": "self._catalog_projection().enrich_catalog(payload)",
        "enrich_cached": "self._catalog_projection().cached(payload, revision)",
        "enrich_cached_item": "self._catalog_projection().cached_item(payload, revision, identifier)",
    }
    moved_rules = {
        "normalize_title", "franchise_pair_key", "common_prefix_length", "_readable_franchise_title",
        "repair_dangling_year_paren", "legacy_series_digest", "franchise_folder_name",
    }
    violations = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in moved_rules:
            violations.append(f"{relative}:{node.lineno}: duplicate media catalog rule owner")
        if not isinstance(node, ast.ClassDef) or node.name != "MediaLibraryService":
            continue
        for method in node.body:
            if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)) and method.name in methods:
                expected = ast.parse(f"return {methods[method.name]}").body[0]
                if len(method.body) != 1 or ast.dump(method.body[0]) != ast.dump(expected):
                    violations.append(f"{relative}:{method.lineno}: duplicate media catalog projection owner")
    return violations

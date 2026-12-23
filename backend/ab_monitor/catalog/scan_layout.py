"""Choose a media root's automatic layout without moving its existing files."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path, PurePosixPath

AUTO_LAYOUT_RESELECT = "reselect"


def resolve_scan_layout(
    root: Path,
    videos: list[Path],
    configured: str,
    remembered: str,
    item_folder: Callable[[Path, Path, str], Path],
    indexed_owners: Callable[[], dict[PurePosixPath, PurePosixPath]],
    *,
    partial: bool,
) -> tuple[str, str]:
    if configured != "auto":
        return configured, remembered
    if remembered in {"library", "single"}:
        return remembered, remembered

    direct_count = sum(1 for path in videos if path.parent == root)
    proposal = "single" if direct_count and direct_count >= max(1, len(videos) // 2) else "library"
    evidence = {}
    for path in videos:
        single = item_folder(root, path, "single").relative_to(root)
        library = item_folder(root, path, "library").relative_to(root)
        if single != library:
            evidence[PurePosixPath(path.relative_to(root))] = (PurePosixPath(single), PurePosixPath(library))
    if not evidence:
        return proposal, remembered

    if remembered != AUTO_LAYOUT_RESELECT:
        # Preexisting indexes can tell us which rule already owns each file.
        owners = indexed_owners()
        single_votes = sum(owners.get(path) == single for path, (single, _) in evidence.items())
        library_votes = sum(owners.get(path) == library for path, (_, library) in evidence.items())
        if single_votes != library_votes:
            proposal = "single" if single_votes > library_votes else "library"

    # A temporarily inaccessible subtree cannot establish a new root layout.
    return proposal, remembered if partial else proposal

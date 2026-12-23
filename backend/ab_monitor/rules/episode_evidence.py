"""Resolve competing numbering evidence without changing filenames or paths."""
from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from .combined_video import combined_span
from .episodes import extract_rss_episode_span, is_technical_episode_candidate

_SE = re.compile(r"\bS(\d{1,2})E(\d{1,3})(?:v\d+)?\b(?!\.\d{1,2}\b)", re.I)
_LEADING = re.compile(r"^(\d{2,3})[ \t]+(?=[^\W\d_])")


def directory_numbers(names: list[str]) -> dict[str, float]:
    """Require a sequence, not one number at the start of a title.

    For repeated S/E tokens only one position may vary in the same template.
    A shared constant prefix is insufficient if two columns vary.
    """
    groups: dict[tuple[str, str], dict[str, tuple[int, ...]]] = defaultdict(dict)
    for name in names:
        path = Path(name)
        stem = path.stem.strip()
        markers = list(_SE.finditer(stem))
        # S00 is a special label, sometimes a fixed prefix on every file.
        # Keep distinct regular seasons apart even with a varying suffix.
        if len(markers) > 1 and len({int(m[1]) for m in markers} - {0}) <= 1:
            template = _SE.sub(lambda m: f"S{m[1]}E#", stem)
            groups[str(path.parent), template][name] = tuple(int(m[2]) for m in markers)
        elif not markers and (match := _LEADING.match(stem)) and not extract_rss_episode_span(stem):
            value = int(match[1])
            if not is_technical_episode_candidate(stem, 0, match.end(1), value):
                groups[str(path.parent), ""][name] = (value,)
    result = {}
    for group in groups.values():
        columns = [set(column) for column in zip(*group.values(), strict=True)]
        changing = [i for i, values in enumerate(columns) if len(values) > 1]
        if len(changing) != 1:
            continue
        index = changing[0]
        values = columns[index]
        if len(values) < 3 or min(values) <= 0 or max(values) - min(values) >= 2 * len(values):
            continue
        for name, numbers in group.items():
            result[name] = float(numbers[index])
    return result


def directory_number(relative: str, number: float | None, kind: str, numbers: dict[str, float]) -> float | None:
    """Use the same directory evidence on scan, refresh and subscription playback."""
    if kind == "tv" or (kind == "sp" and number is not None and re.search(r"\bS00E\d", Path(relative).name, re.I)):
        return numbers.get(relative, number)
    return number


def apply_directory_numbers(files: list[dict[str, Any]]) -> None:
    eligible = [row for row in files if row.get("kind") == "video" and not row.get("upload_episode_bound")
                and (row.get("episode_kind") == "tv" or (row.get("episode_kind") == "sp" and row.get("episode") is not None))]
    numbers = directory_numbers([row["relative"] for row in eligible])
    for row in eligible:
        if row.get("episode_kind") == "tv" and (span := combined_span(row.get("name") or "")):
            row["episode"] = float(span[0])
        elif row["relative"] in numbers:
            row["episode"] = directory_number(row["relative"], row.get("episode"), row["episode_kind"], numbers)

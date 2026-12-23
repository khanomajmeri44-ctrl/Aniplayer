"""File-only evidence. A release pack or a directory never creates playback slots."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_RANGE = re.compile(
    r"(?:[\[【(]\s*|第\s*|(?<!\w)(?:S\d{1,2})?EP?|^|(?<=\s)(?=\d{2,3}[-~～—–]))"
    r"(\d{1,3})\s*[-~～—–至到]\s*(?:EP?)?(\d{1,3})"
    r"(?:\s*(?:END|完)?\s*[\]】)]|\s*[话話集]|(?=\s*(?:$|\[|【))|(?=\.\D))", re.I,
)


def combined_span(name: str) -> tuple[int, int] | None:
    stem = Path(name).stem.strip()
    matches = list(_RANGE.finditer(stem))
    if len(matches) != 1:
        return None
    match = matches[0]
    start, end = map(int, match.groups())
    rest = stem[:match.start()] + " " + stem[match.end():]
    if re.search(r"(?i)(?<!\d)-\s*\d{1,3}(?=\s*(?:$|\[))|\b(?:S\d+)?EP?\d+|[\[【]\d{1,3}[\]】]|第\d+[集话話]|\b(?:SP|OVA|OAD)\d*\b", rest):
        return None
    if 1 <= start < end <= 999 and end - start <= 200 and end not in {480, 720}:
        return start, end
    return None


def combined_cards(statuses: list[dict[str, Any]], files: list[dict[str, Any]]) -> set[float]:
    """Collapse only covered placeholders. Keep independently playable singles."""
    spans: dict[float, set[int]] = {}
    singles = set()
    for f in files:
        start = f.get("episode")
        if (not isinstance(start, (int, float)) or start <= 0 or not f.get("completed") or f.get("kind") != "video"
                or f.get("episode_kind", "tv") != "tv"):
            continue
        span = None if f.get("upload_episode_bound") else combined_span(f.get("name") or "")
        if span:
            spans.setdefault(start, set()).add(span[1] - span[0])
        else:
            singles.add(start)
    covered: set[float] = set()
    if not spans:
        return covered
    for row in statuses:
        n = row["episode"]
        widths = spans.get(n)
        if not widths or len(widths) != 1 or n in singles or row.get("status") != "complete":
            continue
        width = next(iter(widths))
        row["episode_end"] = n + width
        row["title"] = f"第 {row.get('display_episode', n):g}–{row.get('display_episode', n)+width:g} 集"
        covered.update(n + i for i in range(width + 1))
    statuses[:] = [s for s in statuses if s["episode"] not in covered or s.get("status") not in {"missing", "upcoming", "unknown"}]
    return covered

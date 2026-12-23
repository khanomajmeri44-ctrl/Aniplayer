"""Exact Quark file selectors for retrieval and cancellation."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .quark_webdav_conditions import exact_netdisk_path


def file_selectors(value: object) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > 200:
        raise ValueError("文件清单不能为空，且最多允许 200 个文件")
    selections = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError("文件清单只接受文件名或完整网盘路径")
        path = item if item.startswith("/") else "/" + item
        if not exact_netdisk_path(path) or path.endswith("/") or (not item.startswith("/") and "/" in item):
            raise ValueError("文件清单包含无效路径，请使用原始文件名或完整路径")
        selections.append(item)
    return list(dict.fromkeys(selections))


def selected_videos(videos: list[dict[str, Any]], selectors: list[str]) -> list[dict[str, Any]]:
    matches: dict[str, list[int]] = defaultdict(list)
    for index, video in enumerate(videos):
        remote = str(video.get("remote") or "")
        if remote:
            matches[remote].append(index)
            matches[remote.rsplit("/", 1)[-1]].append(index)
    selected: set[int] = set()
    for selector in selectors:
        hits = matches[selector]
        if not hits:
            raise ValueError("指定的远端文件已不存在，请重新核对网盘清单")
        if len(hits) != 1:
            raise ValueError("选中的远端文件存在重名，请指定唯一文件路径")
        selected.add(hits[0])
    return [videos[index] for index in sorted(selected)]

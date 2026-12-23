"""确认刮削结果的展示上下文: 可读标题 + 落盘绝对路径。

生产实锤(2026-11-07): 「出包王女Darkness/Season 1」条目的确认卡/弹窗只显示
「Season 1」——扫描条目在季号/类型词目录下的 title 没有信息量, 管理员无法
分辨确认的是哪部作品; 弹窗也没有路径可核对。本模块是确认面(确认卡 job/
小寻 dispatch/工具清单/Web 弹窗/安卓 Sheet)共用的展示规则, 纯函数无 IO。
"""

from __future__ import annotations

import re
from typing import Any

from .folder_identity import clean_media_folder_title, directory_installment_identity

_KIND_LABELS = {"movie": "剧场版", "ova": "OVA", "sp": "特别篇", "recap": "总集篇", "reedit": "新编集"}
# 目录名清洗后只剩季号/类型词: 标题本身没有信息量, 需要系列上下文重建。
_BARE_MARKER_TITLE = re.compile(
    r"^(?:"
    r"第\s*[0-9一二三四五六七八九十两〇零]{1,3}\s*[季期集话話]"
    r"|(?:season|s)\s*0*\d{0,2}"
    r"|\d{1,2}(?:st|nd|rd|th)\s*season"
    r"|sp|specials?|特别篇|特別篇"
    r"|ova|oad"
    r"|剧场版|劇場版|电影|movie"
    r"|总集篇|總集篇|総集編|新编集|新編集|re-?edit"
    r")[\s0-9]*$",
    re.IGNORECASE,
)
_SEASON_LABEL_IN_TEXT = re.compile(
    r"第\s*[0-9一二三四五六七八九十两〇零]{1,3}\s*[季期]|\bseason\s*0*\d{1,2}\b", re.IGNORECASE,
)


def _season_number(value: Any) -> int:
    try:
        return max(1, int(value) if value is not None else 1)
    except (TypeError, ValueError):
        return 1


def _series_context(item: dict[str, Any]) -> str:
    """条目所在系列的目录上下文: 自下而上检查父目录段, 跳过季号/类型标记词。"""
    relative = str((item or {}).get("relative_path") or "").strip("/")
    if not relative or relative == "." or "/" not in relative:
        return ""
    segments = [segment for segment in relative.split("/")[:-1] if segment]
    for segment in reversed(segments):
        context = clean_media_folder_title(segment)
        if context and not (_BARE_MARKER_TITLE.fullmatch(context) or directory_installment_identity(segment)):
            return context
    return ""


def scrape_review_display_title(item: dict[str, Any]) -> str:
    """确认面展示标题: 季号/类型词目录用系列上下文重建, 其余保持原题。

    - 「出包王女Darkness/Season 1」→「出包王女Darkness 第1季」(tv 一律带季号,
      同系列多季确认卡才可分辨);
    - 「天降之物/剧场版」→「天降之物 剧场版」;
    - 系列上下文也缺失(顶层就叫「Season 1」)时退回原标题;
    - 正常标题行为与旧逻辑一致(仅 tv 且 season>1 补「第N季」, 已带季标注
      则不重复)。
    """
    item = item if isinstance(item, dict) else {}
    raw_title = str(item.get("title") or item.get("folder_name") or "")
    display = clean_media_folder_title(raw_title) or raw_title.strip()
    kind = str(item.get("installment_kind") or "tv")
    season = _season_number(item.get("season"))
    context = _series_context(item)
    folder = str(item.get("folder_name") or "")
    installment_folder = directory_installment_identity(folder)
    if (installment_folder and kind != "tv" and season > 1 and context and display == context):
        return f"{context} {_KIND_LABELS.get(kind, kind)} 第{season}季"
    if display and not (_BARE_MARKER_TITLE.fullmatch(display) or directory_installment_identity(raw_title)):
        if kind == "tv" and season > 1 and not _SEASON_LABEL_IN_TEXT.search(display):
            return f"{display} 第{season}季"
        return display
    if not context:
        return display or "待刮削作品"
    if kind == "tv":
        return f"{context} 第{season}季"
    label = _KIND_LABELS.get(kind, kind)
    return f"{context} {label} 第{season}季" if season > 1 else f"{context} {label}"


def scrape_review_media_path(item: dict[str, Any], root_host_path: Any) -> str:
    """条目完整落盘路径(媒体根 host_path + 条目相对路径), 供确认界面核对。"""
    host = str(root_host_path or "").strip().rstrip("/")
    relative = str((item or {}).get("relative_path") or "").strip("/")
    if not host:
        return relative
    if not relative or relative == ".":
        return host
    return f"{host}/{relative}"

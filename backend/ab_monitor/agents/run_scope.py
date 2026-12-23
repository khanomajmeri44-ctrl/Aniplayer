"""Execution-time run scope checks shared by the autonomous agent loop."""
from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from typing import Any

from ..rules.folder_identity import is_extra_release, parse_media_episode
from ..rules.installments import season_identity_from_title
from ..rules.resources import resource_episode
from .season_markers import season_numbers, without_season

# 运行范围是执行门禁, 不是提示词: 本地查询与后台单集补全在工具入口
# 按允许清单拒绝越界调用, 模型仍可在范围内自由选择工具与文件。
LOCAL_ONLY_TOOLS = frozenset({
    "load_skill",
    "update_plan",
    "render_ui",
    "search_local_library",
    "list_user_library",
    "get_watch_history",
    "browse_media_files",
    "list_download_issues",
    "system_overview",
    "list_active_downloads",
    "get_download_status",
    "get_download_files",
    "list_recent_jobs",
    "list_subscriptions",
    "list_scrape_reviews",
})
FOLLOWUP_READ_ONLY_TOOLS = frozenset({
    "update_plan",
    "render_ui",
    "search_local_library",
    "list_user_library",
    "get_watch_history",
    "browse_media_files",
    "list_download_issues",
    "system_overview",
    "list_active_downloads",
    "get_download_status",
    "get_download_files",
    "list_recent_jobs",
    "list_subscriptions",
    "list_scrape_reviews",
    "quark_netdisk_fetch_status",
    "pikpak_status",
})
BACKFILL_MUTATING_TOOLS = frozenset({
    "follow_anime",
    "control_job",
    "set_download_priority",
    "control_download",
    "delete_download",
    "quark_fetch_download",
    "quark_netdisk_file_action",
    "quark_netdisk_fetch_cancel",
    "quark_netdisk_backfill",
    "qb_skip_missing_files",
    "download_best_release",
    "start_subtitle_translation",
    "force_refresh_subject",
    "resolve_scrape_review",
    "update_my_preferences",
    "manage_user_memory",
    "manage_user_account",
    "update_system_settings",
    "manage_invite_codes",
    "scan_media_library",
    "refresh_status_snapshot",
})


def explicit_local_only_query(query: str) -> bool:
    """Explicit user wording that must constrain execution even if the model misses it."""
    text = re.sub(r"\s+", "", str(query or ""))
    if not text or "不要只看本地" in text:
        return False
    if any(marker in text for marker in (
        "只看本地", "只查本地", "仅看本地", "只要本地", "只搜本地", "只从本地",
    )):
        return True
    return any(marker in text for marker in (
        "不要联网", "别联网", "不联网", "不要上网", "别上网", "不要在线", "不用联网",
        "不要搜索网络", "不要出网", "离线查询", "不要联网查找",
    ))


def _identity_text(value: str) -> str:
    return "".join(
        char for char in str(value or "").lower()
        if char.isalnum() or "\u3040" <= char <= "\u9fff"
    )


def _backfill_identity(scope: Mapping[str, Any]) -> dict[str, Any]:
    title = str(scope.get("backfill_title") or "")
    label = str(scope.get("backfill_episode_label") or "")
    kind = "sp" if re.search(r"(?i)(?:^|[^a-z])(?:SP|OVA|OAD|SPECIAL)\s*0*\d", label) else "tv"
    markers = season_numbers(title, specials=kind == "sp")
    # Keep other installment hints from the provider.
    hint = season_identity_from_title(title)
    if hint:
        markers.add(int(hint["season"]))
    base_title = without_season(str((hint or {}).get("series_title") or title))
    try:
        episode = resource_episode(scope.get("backfill_episode"))
    except (TypeError, ValueError):
        episode = None
    return {
        "title": base_title,
        "title_norm": _identity_text(base_title),
        "season": next(iter(markers), 1) if len(markers) <= 1 else 0,
        "kind": kind,
        "episode": episode,
    }


def _contains_title(text: str, title: str) -> bool:
    title = str(title or "").strip()
    if not title:
        return True
    if any("\u4e00" <= char <= "\u9fff" for char in title):
        return _identity_text(title) in _identity_text(text)
    tokens = re.findall(r"[a-z0-9]+", title.lower())
    if not tokens:
        return True
    pattern = (
        r"(?<![a-z0-9])"
        + r"[\s._\-\[\]()【】]*".join(re.escape(token) for token in tokens)
        + r"(?![a-z0-9])"
    )
    return re.search(pattern, str(text or "").lower()) is not None


def _filename_pre_episode(filename: str) -> str:
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", str(filename or ""))
    parts = re.split(
        r"(?i)(?:\bS\d{1,2}(?:E\d{1,4})?\b|\bE(?:P)?\d{1,4}\b|"
        r"\bSeason\s*0*\d{1,2}\b|\bSP\s*0*\d{1,4}\b|第\s*\d+\s*[集话話季]|"
        r"[-_ .]\s*\d{1,4}(?:\.\d+)?\s*(?:v\d+)?$)",
        stem,
        maxsplit=1,
    )
    return parts[0] if parts else stem


def _backfill_file_error(
    filename: str, identity: Mapping[str, Any], folder: str, *, require_season: bool = True,
) -> str:
    if is_extra_release(filename) and identity.get("kind") != "sp":
        return "该文件是特典/附件，不是目标正片"
    number, _file_season, file_kind = parse_media_episode(filename)
    if number is None:
        return "无法识别文件集数"
    if file_kind != identity.get("kind"):
        return "文件类型与目标 TV/SP 不匹配"
    target_episode = identity.get("episode")
    if target_episode is not None and abs(float(number) - float(target_episode)) > 0.001:
        return f"文件集数与目标第 {float(target_episode):g} 集不匹配"
    target_season = int(identity["season"])
    if not target_season:
        return "目标作品的季度无效或存在冲突"
    folder_seasons = season_numbers(folder, specials=file_kind == "sp")
    file_seasons = season_numbers(filename, specials=file_kind == "sp")
    if folder_seasons - {target_season}:
        return "远端目录季度与目标季度不匹配"
    if file_seasons - {target_season}:
        return "文件季度与目标季度不匹配"
    if require_season and target_season > 1 and not (folder_seasons or file_seasons):
        return "无法确认远端文件属于目标季度"
    title = str(identity.get("title") or "")
    if title:
        pre_episode = _filename_pre_episode(filename)
        pre_episode = re.sub(r"[\[【(][^\]】)]*[\]】)]", " ", pre_episode).strip()
        pre_has_title = bool(re.search(r"[A-Za-z0-9\u4e00-\u9fff]", pre_episode))
        if pre_has_title and not _contains_title(pre_episode, title):
            return "文件名与目标作品名不匹配"
        if not _contains_title(folder, title) and not _contains_title(pre_episode, title):
            return "远端目录/文件名与目标作品名不匹配"
    return ""


def scope_denial(name: str, arguments: Mapping[str, Any], scope: Mapping[str, Any]) -> str:
    """Return a user-facing reason when a tool call exceeds the run's scope.

    This is the execution-side half of the run contract: prompts explain the
    scope, but a scripted or injected model call must still be rejected here.
    """
    if bool(scope.get("followup")):
        if name not in FOLLOWUP_READ_ONLY_TOOLS:
            return f"后台核对只允许只读工具，已拦截 {name}"
        return ""
    if bool(scope.get("local_only")) and name not in LOCAL_ONLY_TOOLS:
        return f"本轮限定只查本地，已拦截外部/写操作工具 {name}"
    if not bool(scope.get("backfill")):
        return ""
    if name in BACKFILL_MUTATING_TOOLS:
        return f"这是单集缺集补全任务，不允许调用 {name}"
    if name == "get_system_settings":
        return "这是单集缺集补全任务，不允许读取系统设置"
    if name.startswith("mcp__"):
        # MCP 是注册表外的第二工具来源(权限过滤+审查都在常规 run 注入层):
        # 管理员身份的补全 run 一律禁触, 兑现「补全只做这一集」的最小化边界。
        return f"这是单集缺集补全任务，不允许调用外部 MCP 工具 {name}"
    identity = _backfill_identity(scope)
    target_episode = identity.get("episode")
    target_bangumi = int(scope.get("backfill_bangumi_id") or 0)
    if name == "quark_netdisk_fetch":
        files = arguments.get("files")
        if not isinstance(files, list) or not files:
            return "单集补全必须显式指定 files，不允许整目录取回"
        if len(files) != 1 or not isinstance(files[0], str) or not files[0].strip():
            return "单集补全只允许指定一个文件名或远端文件路径"
        selector = files[0].strip()
        parent, _, filename = selector.rpartition("/")
        folder = parent or str(arguments.get("folder") or "")
        error = _backfill_file_error(filename, identity, folder, require_season=False)
        if error:
            return f"所选文件不可提交（{error}）：{filename}"
    elif name == "retry_download":
        try:
            arg_bangumi = int(arguments.get("bangumi_id") or 0)
        except (TypeError, ValueError):
            arg_bangumi = 0
        if target_bangumi and arg_bangumi not in {0, target_bangumi}:
            return "补集任务只能重试目标作品的这一集"
        if target_episode is not None:
            try:
                arg_episode = resource_episode(arguments.get("episode"))
            except (TypeError, ValueError):
                arg_episode = None
            if arg_episode is not None and abs(float(arg_episode) - float(target_episode)) > 0.001:
                return f"补集任务只能重试目标第 {target_episode:g} 集"
    return ""




def bind_backfill_fetch(
    arguments: dict[str, Any],
    scope: Mapping[str, Any],
    list_videos: Callable[[str], list[dict[str, Any]]],
) -> dict[str, Any]:
    """Bind a scoped fetch to one verified entry in the recursive drive inventory."""
    folder = str(arguments.get("folder") or "").strip()
    if not folder.startswith("/") or len(folder) > 400 or folder != " ".join(folder.split()):
        raise ValueError("网盘目录路径无效")
    identity = _backfill_identity(scope)
    if not identity["title"] or identity["episode"] is None:
        raise ValueError("缺少可核对的补集作品或集数")
    selector = arguments["files"][0].strip()
    path_selection = selector.startswith("/")
    paths = {
        str(row["remote_path"])
        for row in list_videos(folder)
        if row.get("remote_path")
        and str(row["remote_path"]).startswith(folder.rstrip("/") + "/")
        and (row["remote_path"] if path_selection else row.get("filename")) == selector
    }
    if len(paths) != 1:
        raise ValueError("所选文件不存在或存在重名，请从网盘清单指定唯一的 remote_path")
    remote = paths.pop()
    if len(remote) > 400 or any(part in {".", ".."} for part in remote.split("/")):
        raise ValueError("远端文件路径无效或超出取回任务长度限制")
    parent, _, filename = remote.rpartition("/")
    error = _backfill_file_error(filename, identity, parent)
    if error:
        raise ValueError(f"所选文件不可提交（{error}）：{filename}")
    return {**arguments, "folder": folder, "files": [remote]}

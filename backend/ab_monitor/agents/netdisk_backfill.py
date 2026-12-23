"""Deterministic Quark netdisk backfill intent and file planning.

This module owns the deterministic planning inside the AI-callable
`quark_netdisk_backfill` tool: locate the drive folder, compare local episode
identities, and submit only the missing/extra videos through the reviewed
Quark fetch tool.  Whether to call it is always an AI decision; the server
never routes an operation around the model.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ..rules.episodes import (
    extract_episode_number,
    extract_special_episode_number,
    is_collection_title,
)
from ..rules.folder_identity import is_extra_release


def _clean_text(value: Any, limit: int = 500) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _compact(value: Any) -> str:
    return re.sub(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", "", str(value or "").lower())


def _folder_name_key(name: Any) -> str:
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)|【[^】]*】|（[^）]*）", " ", str(name or ""))
    return _compact(text)


def _has_season_marker(value: str) -> bool:
    return bool(re.search(r"(?:第?[0-9一二三四五六七八九十]+季|[sS]\d+|season\d+)", value))


def _compatible_suffix(value: str, *, allow_season: bool) -> bool:
    if not value:
        return True
    if _has_season_marker(value) and not allow_season:
        return False
    return bool(
        re.fullmatch(
            r"(?:第?[0-9一二三四五六七八九十]+季|s\d+|season\d+|"
            r"(?:\d{3,4}p|4k|uhd|web|webdl|webrip|bd|bdrip|bluray|hevc|avc|x26[45]|"
            r"aac|flac|ma10p|10bit|简|繁|日|内封|外挂|合集|fin|complete|tv|sp|ova|movie)+)",
            value,
        )
    )


def choose_netdisk_folder(
    folders: list[dict[str, Any]], title: str
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Pick the drive folder for the named work; never guess a spin-off."""
    title_key = _compact(title)
    if not title_key:
        return None, folders[:6]
    allow_season = _has_season_marker(title)
    exact: list[dict[str, Any]] = []
    compatible: list[dict[str, Any]] = []
    partial: list[dict[str, Any]] = []
    for folder in folders:
        if not isinstance(folder, dict) or not folder.get("path"):
            continue
        name_key = _folder_name_key(folder.get("folder") or folder.get("path"))
        if name_key == title_key:
            exact.append(folder)
        elif name_key.startswith(title_key):
            if _compatible_suffix(name_key[len(title_key):], allow_season=allow_season):
                compatible.append(folder)
            else:
                partial.append(folder)
        elif title_key in name_key:
            partial.append(folder)
    if exact:
        return max(exact, key=lambda item: (int(item.get("videos") or 0), float(item.get("size_gb") or 0))), []
    if compatible:
        return max(compatible, key=lambda item: (int(item.get("videos") or 0), float(item.get("size_gb") or 0))), []
    candidates = partial[:6]
    return None, candidates


def choose_local_item(
    items: list[dict[str, Any]], title: str
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Find the local library item; ambiguity is returned, never guessed.

    Backfill is for missing episodes, so an exact title that is already complete
    must not shadow a single related installment that still has missing TV
    episodes (e.g. 天降之物 complete vs 天降之物f missing 12).
    """
    title_key = _compact(title)
    if not title_key:
        return None, []
    allow_season = _has_season_marker(title)
    exact: list[dict[str, Any]] = []
    compatible: list[dict[str, Any]] = []
    partial: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name_key = _compact(item.get("title") or item.get("raw_title"))
        if not name_key:
            continue
        if name_key == title_key:
            exact.append(item)
        elif name_key.startswith(title_key):
            if _compatible_suffix(name_key[len(title_key):], allow_season=allow_season):
                compatible.append(item)
            else:
                partial.append(item)
        elif title_key in name_key:
            partial.append(item)

    subject_present: dict[int, int] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        raw_subject = item.get("bangumi_tv")
        subject: dict[str, Any] = raw_subject if isinstance(raw_subject, dict) else {}
        subject_id = item.get("bangumi_subject_id") or subject.get("subject_id")
        if not subject_id:
            nested = subject.get("subject")
            subject_id = nested.get("id") if isinstance(nested, dict) else 0
        try:
            subject_key = int(subject_id or 0)
        except (TypeError, ValueError):
            subject_key = 0
        if subject_key:
            subject_present[subject_key] = max(
                subject_present.get(subject_key, 0), len(_status_sets(item)[0])
            )

    def missing_count(item: dict[str, Any]) -> int:
        try:
            present, _downloading, _upcoming, missing = _status_sets(item)
        except (TypeError, ValueError):
            return 0
        raw_subject = item.get("bangumi_tv")
        subject: dict[str, Any] = raw_subject if isinstance(raw_subject, dict) else {}
        subject_id = item.get("bangumi_subject_id") or subject.get("subject_id")
        if not subject_id:
            nested = subject.get("subject")
            subject_id = nested.get("id") if isinstance(nested, dict) else 0
        try:
            subject_key = int(subject_id or 0)
        except (TypeError, ValueError):
            subject_key = 0
        if subject_key and subject_present.get(subject_key, 0) > len(present):
            # Another folder for the same Bangumi subject already holds more
            # TV episodes; this is an extras-only duplicate, not a missing
            # season (production: 天降之物f main folder vs Sora no Otoshimono II).
            return 0
        return len(missing)

    exact_missing = [item for item in exact if missing_count(item) > 0]
    if exact_missing:
        return max(exact_missing, key=lambda item: (missing_count(item), len(item.get("episode_statuses") or []))), []
    related_missing = [item for item in [*compatible, *partial] if missing_count(item) > 0]
    if len(related_missing) == 1:
        return related_missing[0], []
    if len(related_missing) > 1:
        return None, related_missing[:6]
    if exact:
        return max(exact, key=lambda item: len(item.get("episode_statuses") or [])), []
    if compatible:
        return max(compatible, key=lambda item: len(item.get("episode_statuses") or [])), []
    return None, partial[:6]


def _fallback_episode_number(filename: str) -> float | None:
    """Parse simple drive names like 「Show - 01.mkv」 that the RSS parser skips."""
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", filename)
    patterns = (
        r"第\s*0*(\d{1,4}(?:\.\d+)?)\s*[集话話]",
        r"(?i)\bS\d{1,2}E0*(\d{1,4}(?:\.\d+)?)\b",
        r"(?i)(?:^|[^a-z])E(?:P)?0*(\d{1,4}(?:\.\d+)?)\b",
        r"[-_ .]\s*0*(\d{1,4}(?:\.\d+)?)\s*(?:v\d+)?(?:[\[\( ]|$)",
        r"[\[\(]0*(\d{1,4}(?:\.\d+)?)[\]\)]",
    )
    for pattern in patterns:
        match = re.search(pattern, stem)
        if not match:
            continue
        try:
            number = float(match.group(1))
        except (TypeError, ValueError):
            continue
        if 1900 <= number <= 2100:
            continue
        if 0 < number <= 10000:
            return number
    return None


def _version_rank(filename: str) -> int:
    """同一集多版本文件的择优权重: 版本标记(v2/v3...)优先, 其次「限制解除/
    无修版」完整版, 「TV放送版」等删减版最低. 数字大的 vN 版本更高."""
    text = str(filename or "").lower()
    rank = 0
    version_marks = re.findall(r"(?i)(?:^|[^a-z])v\s*([0-9]{1,2})(?![0-9])", text)
    if version_marks:
        rank += 100 + min(50, max(int(v) for v in version_marks) * 10)
    if "限制解除" in text or "无修" in text or "uncensored" in text:
        rank += 20
    if "tv放送" in text or "放送版" in text or "tv版" in text:
        rank -= 10
    return rank


def _identity(filename: str) -> tuple[str, float] | None:
    if not filename or is_collection_title(filename):
        return None
    special: int | float | None = extract_special_episode_number(filename)
    if special is None:
        match = re.search(r"(?i)(?:^|[^a-z])SP\s*0*(\d{1,4}(?:\.\d+)?)\b", filename)
        if match:
            try:
                special = float(match.group(1))
            except (TypeError, ValueError):
                special = None
    if special is not None:
        try:
            return ("sp", float(special))
        except (TypeError, ValueError):
            return None
    number = extract_episode_number(filename)
    if number is None:
        number = _fallback_episode_number(filename)
    if number is None:
        return None
    try:
        return ("tv", float(number))
    except (TypeError, ValueError):
        return None


def _identity_label(identity: tuple[str, float] | None, filename: str = "") -> str:
    if identity is None:
        return filename or "未知视频"
    kind, number = identity
    value = f"{number:g}"
    return f"SP{value}" if kind == "sp" else f"第{value}集"


def _status_sets(local_item: dict[str, Any]) -> tuple[set[tuple[str, float]], set[tuple[str, float]], set[tuple[str, float]], set[tuple[str, float]]]:
    present: set[tuple[str, float]] = set()
    downloading: set[tuple[str, float]] = set()
    upcoming: set[tuple[str, float]] = set()
    missing: set[tuple[str, float]] = set()
    for row in local_item.get("episode_statuses") or []:
        if not isinstance(row, dict) or row.get("episode") is None:
            continue
        try:
            identity = (str(row.get("episode_kind") or "tv"), float(str(row.get("episode"))))
        except (TypeError, ValueError):
            continue
        status = str(row.get("status") or "").lower()
        if status == "missing":
            missing.add(identity)
        elif status == "upcoming":
            upcoming.add(identity)
        elif status == "downloading":
            downloading.add(identity)
        elif status == "complete" or row.get("playable") or row.get("local_files"):
            present.add(identity)
    return present, downloading, upcoming, missing


def plan_backfill_files(
    local_item: dict[str, Any] | None,
    videos: list[dict[str, Any]],
) -> dict[str, Any]:
    """Select netdisk files that fill local gaps without duplicating episodes."""
    item = local_item or {}
    present, downloading, upcoming, missing = _status_sets(item)
    has_statuses = bool(present or downloading or upcoming or missing)
    raw_summary = item.get("summary")
    summary: dict[str, Any] = raw_summary if isinstance(raw_summary, dict) else {}
    single_feature = (
        str(item.get("installment_kind") or "tv") in {"movie", "ova", "sp", "recap"}
        or int(str(summary.get("expected_count") or 0)) == 1
    )
    selected: dict[tuple[str, Any], dict[str, Any]] = {}
    missing_found: set[tuple[str, float]] = set()
    extras: list[dict[str, Any]] = []
    main_features: list[dict[str, Any]] = []
    attachments = 0
    collections = 0
    unknown: list[dict[str, Any]] = []
    for video in videos:
        if not isinstance(video, dict):
            continue
        filename = video.get("filename")
        if not isinstance(filename, str) or not filename:
            continue
        if video.get("is_attachment"):
            attachments += 1
            continue
        if is_collection_title(filename):
            collections += 1
            continue
        extra_release = is_extra_release(filename)
        identity = _identity(filename)
        if extra_release and (identity is None or identity[0] != "sp"):
            # CM/Menu/PV/NC/OP/ED 属于附件; 即使文件名里带 01 也不能当作
            # 缺失正片提交。SP 仅在本地状态明确缺失时才会进入下面的分支。
            extras.append(video)
            continue
        if identity is None:
            if single_feature and not extra_release:
                main_features.append(video)
            elif not has_statuses and not extra_release:
                # Unscraped TV item: no expected list exists, so retain
                # main-looking videos as files instead of dropping them.
                selected[("file", filename)] = video
            else:
                unknown.append(video)
            continue
        if identity in present or identity in downloading or identity in upcoming:
            continue
        if identity in missing:
            current = selected.get(identity)
            if current is None or (_version_rank(video.get("filename") or ""), float(video.get("size_gb") or 0)) > (
                _version_rank(str(current.get("filename") or "")), float(current.get("size_gb") or 0)
            ):
                # 同一集多版本(同字幕组重发/v2/限制解除版 vs TV放送版)只取一个:
                # 版本标记优先于体积, 用户要求「v2 等高版本优先」。
                selected[identity] = video
            missing_found.add(identity)
            continue
        if not has_statuses and not is_extra_release(filename):
            # Unscraped item: no expected list exists; keep only main-looking
            # videos and never pull CM/Menu/PV/SP attachments blindly.
            selected[identity] = video
        else:
            # A known item with an episode identity that is not in its expected
            # set is an extra (SP/OVA/CM/...), not a missing episode.
            extras.append(video)
    if single_feature and main_features and not selected and not present:
        best = max(main_features, key=lambda video: float(video.get("size_gb") or 0))
        selected[("file", str(best.get("filename") or ""))] = best
        for video in main_features:
            if video is not best:
                unknown.append(video)
    else:
        unknown.extend(main_features)
    missing_unmatched = sorted(missing - missing_found, key=lambda item: (item[0], item[1]))
    ordered = sorted(
        selected.values(),
        key=lambda video: (
            _identity(video.get("filename") or "") or ("zz", 10**9),
            _clean_text(video.get("filename"), 400),
        ),
    )
    identities = [_identity(video.get("filename") or "") for video in ordered]
    selected_tv = sum(1 for identity in identities if identity is not None and identity[0] == "tv")
    selected_sp = sum(1 for identity in identities if identity is not None and identity[0] == "sp")
    return {
        "selected": ordered,
        "selected_labels": [_identity_label(_identity(v.get("filename") or ""), v.get("filename") or "") for v in ordered],
        "selected_tv": selected_tv,
        "selected_sp": selected_sp,
        "selected_unknown": max(0, len(ordered) - selected_tv - selected_sp),
        "present_count": len(present),
        "missing": sorted(missing, key=lambda item: (item[0], item[1])),
        "missing_labels": [_identity_label(identity) for identity in sorted(missing, key=lambda item: (item[0], item[1]))],
        "missing_unmatched": missing_unmatched,
        "missing_unmatched_labels": [_identity_label(identity) for identity in missing_unmatched],
        "extras": extras,
        "extra_labels": [_identity_label(_identity(v.get("filename") or ""), v.get("filename") or "") for v in extras],
        "extras_skipped": len(extras),
        "attachments_skipped": attachments,
        "collections_skipped": collections,
        "unknown_files": len(unknown),
    }


def _failure(
    answer: str,
    *,
    state: str = "failed",
    stage_details: dict[str, str] | None = None,
    tool_calls: dict[str, int] | None = None,
    operation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "ok": False,
        "state": state,
        "answer": answer,
        "job_state": "failed",
        "job_error": answer[:200],
        "job_message": answer[:300],
        "stage_details": stage_details or {},
        "tool_calls": tool_calls or {},
        "operation": {
            "kind": "quark_netdisk_backfill",
            "state": state,
            **(operation or {}),
        },
    }


def execute_quark_netdisk_backfill(
    title: str,
    *,
    catalog_items: list[dict[str, Any]],
    exec_tool: Callable[[str, dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """Search the drive, compare local episodes, and submit the missing files."""
    calls: dict[str, int] = {}
    stages: dict[str, str] = {
        "understand": f"识别为从夸克网盘补齐《{title}》。",
        "external": "本轮是网盘取回操作，跳过公网找番。",
    }

    def call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        calls[name] = calls.get(name, 0) + 1
        try:
            result = exec_tool(name, arguments)
        except InterruptedError:
            raise
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {_clean_text(exc, 240)}"}
        return result if isinstance(result, dict) else {"ok": False, "error": "工具返回格式异常"}

    local_item, local_candidates = choose_local_item(catalog_items, title)
    if local_item is None:
        if local_candidates:
            names = "、".join(f"「{_clean_text(item.get('title'), 80)}」" for item in local_candidates)
            stages["local"] = f"本地片库有多部疑似作品：{names}。"
            stages["propose"] = "等待你确认本地作品。"
            return _failure(
                f"本地片库里有多个可能作品：{names}。请说出准确的季/作品名后再补齐。",
                state="needs_input",
                stage_details=stages,
                tool_calls=calls,
                operation={"title": title},
            )
        stages["local"] = "本地片库没有该作品。"
        stages["propose"] = "未提交取回：无法判断缺集。"
        return _failure(
            f"本地片库没有《{title}》的条目，无法判断缺哪些集。"
            "如果要从网盘整包取回，请说「从我的网盘保存" + title + "」。",
            stage_details=stages,
            tool_calls=calls,
            operation={"title": title},
        )
    local_title = _clean_text(local_item.get("title") or title, 160)
    match_title = local_title or title
    subject = ((local_item.get("bangumi_tv") or {}).get("subject") or {})
    search_titles: list[str] = []
    for value in (
        match_title,
        local_item.get("raw_title"),
        local_item.get("original_title"),
        subject.get("name_cn"),
        subject.get("name"),
    ):
        text = _clean_text(value, 160)
        if text and text not in search_titles:
            search_titles.append(text)

    folder: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = []
    search_error = ""
    for search_title in search_titles:
        search = call("quark_netdisk_search", {"query": search_title})
        if not search.get("ok"):
            search_error = _clean_text(search.get("error"), 240)
            continue
        folders = [row for row in search.get("results") or [] if isinstance(row, dict) and row.get("path")]
        if not folders:
            continue
        chosen, ambiguous = choose_netdisk_folder(folders, search_title)
        if chosen is not None:
            folder = chosen
            break
        candidates.extend(ambiguous or folders)
    if folder is None:
        if candidates:
            # Deduplicate by path; the same folder can be returned by multiple queries.
            unique: dict[str, dict[str, Any]] = {}
            for row in candidates:
                unique[str(row.get("path") or row.get("folder") or "")] = row
            names = "、".join(
                f"「{_clean_text(item.get('folder') or item.get('path'), 80)}」"
                f"（{int(item.get('videos') or 0)} 个视频）"
                for item in list(unique.values())[:6]
            ) or "多个疑似目录"
            stages["cloud"] = f"网盘里找到多个疑似目录：{names}。"
            stages["propose"] = "等待你指定要补齐的目录。"
            return _failure(
                f"网盘里找到多个可能目录：{names}。请回复要补齐的目录名，"
                "或把对应目录整理成与作品同名后再试。",
                state="needs_input",
                stage_details=stages,
                tool_calls=calls,
                operation={"title": title, "folders": [item.get("folder") for item in list(unique.values())[:6] if item.get("folder")]},
            )
        stages["cloud"] = "网盘里没有匹配目录。"
        stages["propose"] = "未提交取回：找不到目录。"
        return _failure(
            f"你的夸克网盘里没有找到《{title}》的同名目录（已检查根目录和一层子目录）"
            + (f"：{search_error}" if search_error else "。")
            + "请先转存或把目录改成作品名后再试。",
            stage_details=stages,
            tool_calls=calls,
            operation={"title": title},
        )
    folder_name = _clean_text(folder.get("folder") or folder.get("path"), 160)
    stages["cloud"] = f"已定位网盘目录「{folder_name}」（{int(folder.get('videos') or 0)} 个视频）。"

    listing = call("quark_netdisk_list", {"folder": str(folder.get("path") or "")})
    if not listing.get("ok"):
        stages["propose"] = "未提交取回：网盘清单读取失败。"
        return _failure(
            f"找到目录「{folder_name}」，但读取视频清单失败：{_clean_text(listing.get('error'), 240) or '未知错误'}。",
            stage_details=stages,
            tool_calls=calls,
            operation={"title": title, "folder": folder_name},
        )
    videos = [row for row in listing.get("results") or [] if isinstance(row, dict)]
    if not videos:
        stages["propose"] = "网盘目录里没有视频文件。"
        return _failure(
            f"网盘目录「{folder_name}」里没有可用的视频文件。",
            stage_details=stages,
            tool_calls=calls,
            operation={"title": title, "folder": folder_name},
        )

    plan = plan_backfill_files(local_item, videos)
    stages["local"] = (
        f"本地《{local_title}》已有 {plan['present_count']} 个可播/已完成条目；"
        f"缺 {len(plan['missing'])} 个，网盘跳过 {plan['attachments_skipped']} 个附件、"
        f"{plan['extras_skipped']} 个特典/未知文件。"
    )
    present, downloading, upcoming, missing = _status_sets(local_item)
    selected_names = {
        str(video.get("filename") or "") for video in plan["selected"] if video.get("filename")
    }
    files: list[dict[str, Any]] = []
    for index, video in enumerate(videos):
        filename = video.get("filename")
        if not isinstance(filename, str) or not filename:
            continue
        identity = _identity(filename)
        if video.get("is_attachment"):
            state = "attachment"
        elif filename in selected_names:
            state = "missing"
        elif identity is not None and identity in present:
            state = "present"
        elif identity is not None and identity in downloading:
            state = "downloading"
        elif identity is not None and identity in upcoming:
            state = "upcoming"
        elif identity is None:
            state = "unknown"
        elif identity in missing:
            state = "missing"
        else:
            state = "extra"
        files.append(
            {
                "index": index,
                "filename": filename,
                "size_gb": round(float(video.get("size_gb") or 0), 2),
                "status": state,
                "kind": identity[0] if identity is not None else "file",
                "episode": identity[1] if identity is not None else None,
                "suggested": filename in selected_names,
            }
        )
    files.sort(
        key=lambda row: (
            0 if row.get("suggested") else 1,
            {"missing": 0, "unknown": 1, "present": 2, "downloading": 2, "upcoming": 2, "extra": 3, "attachment": 4}.get(
                str(row.get("status") or ""), 5
            ),
            int(row.get("index") or 0),
        )
    )
    stages["rank"] = (
        f"返回 {len(files)} 个网盘文件供选择；本地缺 {len(plan['missing'])} 个，"
        f"建议取回 {len(plan['selected'])} 个。"
    )
    stages["propose"] = "等待模型选择文件后调用 quark_netdisk_fetch。"
    suggested_filenames = [str(video.get("filename") or "") for video in plan["selected"] if video.get("filename")]
    if not plan["selected"] and not plan["missing"]:
        state = "no_action"
        answer = (
            f"《{local_title}》本地已经有 {plan['present_count']} 个可播/已完成条目，"
            f"网盘目录「{folder_name}」里没有需要补取的缺失正片"
            f"（跳过 {plan['attachments_skipped']} 个附件、{plan['extras_skipped']} 个特典、"
            f"{plan['unknown_files']} 个无法识别文件）。无需取回。"
        )
    elif not plan["selected"]:
        state = "needs_input"
        answer = (
            f"本地缺 {('、'.join(plan['missing_unmatched_labels']) or '若干条目')}，"
            f"但网盘目录「{folder_name}」里没有匹配文件（已检查 {len(videos)} 个视频，"
            f"跳过 {plan['attachments_skipped']} 个附件、{plan['extras_skipped']} 个特典/未知文件）。"
            "请确认目录或文件名后再试。"
        )
    else:
        state = "plan_ready"
        answer = (
            f"已定位网盘目录「{folder_name}」并读取 {len(videos)} 个视频。"
            f"本地《{local_title}》缺 {len(plan['missing'])} 个条目，建议取回 "
            f"{len(plan['selected'])} 个（TV {plan['selected_tv']} 集、SP {plan['selected_sp']} 个）。"
            "请从 files 中选择实际要取回的文件，再调用 quark_netdisk_fetch"
            f"（folder={folder.get('path') or ''}, title={folder_name}）。"
            + (f" 网盘仍未覆盖：{'、'.join(plan['missing_unmatched_labels'][:8])}。" if plan["missing_unmatched"] else "")
        )
    return {
        "ok": True,
        "state": state,
        "answer": answer,
        "job_state": "succeeded",
        "job_error": "",
        "job_message": answer[:300],
        "folder": str(folder.get("path") or ""),
        "folder_name": folder_name,
        "local_title": local_title,
        "files": files[:200],
        "total_files": len(files),
        "suggested_files": suggested_filenames[:200],
        "missing": plan["missing_labels"][:24],
        "missing_unmatched": plan["missing_unmatched_labels"][:24],
        "present_count": plan["present_count"],
        "extras_skipped": plan["extras_skipped"],
        "attachments_skipped": plan["attachments_skipped"],
        "unknown_files": plan["unknown_files"],
        "_result_budget": 24_000,
        "stage_details": stages,
        "tool_calls": calls,
        "operation": {
            "kind": "quark_netdisk_backfill",
            "state": state,
            "title": title,
            "local_title": local_title,
            "folder": folder_name,
            "folder_path": str(folder.get("path") or ""),
            "selected": len(plan["selected"]),
            "selected_tv": plan["selected_tv"],
            "selected_sp": plan["selected_sp"],
            "suggested_files": suggested_filenames[:12],
            "missing": plan["missing_labels"][:12],
            "extras_skipped": plan["extras_skipped"],
            "unknown_files": plan["unknown_files"],
        },
    }

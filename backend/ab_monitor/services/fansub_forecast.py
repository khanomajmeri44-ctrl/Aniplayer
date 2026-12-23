"""字幕组更新节奏建模: 从片库全量历史预测「下一集大概什么时候出」.

数据口径: catalog 投影为每一集都准备好了 qB 任务(含发布组名、added_on)与
官方放送日. 本模块只做纯函数计算 -- 输入样本列表与查询上下文, 输出预测卡片,
不触碰网络与存储, 方便单测与后续调参.

建模规则(用户要求「该番剧中的行为占比最高, 80% 以上」):
- 本番样本 >=3 时: 预测延迟 = 本番中位数 x 0.8 + 该字幕组全量中位数 x 0.2;
- 本番样本不足时: 退化为该字幕组全量中位数;
- 全组样本也不足 2 个时: 无预测(卡片只显示字幕组名与「暂无足够历史」).
"""

from __future__ import annotations

import re
import statistics
from datetime import datetime, timedelta
from typing import Any

_FANSUB_TAG = re.compile(r"^(?:\[\s*([^\[\]]{1,60}?)\s*\]|【\s*([^【】]{1,60}?)\s*】)")
# 版本/来源标签不是字幕组: B-Global 官方源、Baha/WEB-DL 等参数与版本词,
# 解析组名时跳过(一部任务可能带多个 tag, 取第一个非黑名单的)。
_NON_GROUP_TAGS = {
    "tv版", "tv", "完全无修版", "无修版", "有修版", "b-global", "baha", "at-x",
    "web-dl", "webrip", "bdrip", "1080p", "720p", "4k", "hevc", "h.264", "h265",
    "x264", "x265", "avc", "aac", "flac", "10bit", "mkv", "mp4",
    "chs", "cht", "gb", "big5", "简日", "繁日", "简体", "繁体", "简繁",
    "简日内嵌", "繁日内嵌", "内嵌", "外挂", "合集", "抢先版", "ova版", "剧场版",
}
# 离群延迟剔除: 负数(任务先于放送日, 合集补挂)与超过 21 天(补旧番/合集)都不代表
# 「字幕组按期更新」的节奏.
_MIN_DELAY_MINUTES = 5
_MAX_DELAY_MINUTES = 21 * 24 * 60
_MIN_ANIME_SAMPLES = 3
_MIN_GROUP_SAMPLES = 2
_ANIME_WEIGHT = 0.8


def extract_fansub_group(torrent_name: str) -> str:
    """从发布文件名开头解析字幕组标签, 如 [黒ネズミたち] 或 【喵萌奶茶屋】.

    版本/来源标签([TV版]/[B-Global] 等)不是组名, 跳过取下一个; 全是此类
    标签时返回空(B-Global 官方源无字幕组概念, 由调用方 fallback).
    """
    text = str(torrent_name or "").strip()
    while True:
        match = _FANSUB_TAG.match(text)
        if not match:
            return ""
        tag = (match.group(1) or match.group(2) or "").strip()
        # Compound release variants and seasonal prefixes are not publishers.
        parts = re.split(r"\s*[&＆+/、]\s*", tag.casefold())
        if tag and not all(
            part in _NON_GROUP_TAGS or re.fullmatch(r"(?:\d{4}年)?\d{1,2}月(?:新番)?", part)
            for part in parts
        ):
            return tag
        text = text[match.end():].lstrip()


def task_fansub_group(task: dict[str, Any]) -> str:
    """Use only evidence from this release, including its parent for bare file names."""
    return extract_fansub_group(task.get("name") or "") or extract_fansub_group(task.get("parent_name") or "")


def parse_airdate(value: object) -> datetime | None:
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        return None


def collect_delay_samples(
    episode_rows: list[dict[str, Any]],
) -> list[tuple[str, str, float]]:
    """从片库全量集状态收集 (字幕组, 番剧键, 延迟分钟) 样本.

    episode_rows 是投影产出的 items(含 episode_statuses). 每集取最早加入的
    qB 任务与该集官方放送日作差; 字幕组从任务名解析; 番剧键用 series_title.
    """
    samples: list[tuple[str, str, float]] = []
    for item in episode_rows:
        series_key = str(item.get("series_title") or item.get("title") or "").strip()
        if not series_key:
            continue
        for episode in item.get("episode_statuses") or []:
            if not isinstance(episode, dict):
                continue
            airdate = parse_airdate(episode.get("official_airdate"))
            if airdate is None:
                continue
            qbs = [row for row in episode.get("qb_tasks") or [] if isinstance(row, dict)]
            # 多源/追加源场景下同集可能有多个字幕组任务: 按字幕组各自取最早加入时间,
            # 避免把 A 组的时间戳错配给列表里排在前面的 B 组。
            earliest_by_group: dict[str, float] = {}
            for row in qbs:
                raw_added = row.get("added_on")
                if not raw_added:
                    continue
                try:
                    added_ts = float(raw_added)
                except (TypeError, ValueError):
                    continue
                if added_ts <= 0:
                    continue
                group = task_fansub_group(row)
                if not group:
                    continue
                prev = earliest_by_group.get(group)
                if prev is None or added_ts < prev:
                    earliest_by_group[group] = added_ts
            for group, added_ts in earliest_by_group.items():
                first_added = datetime.fromtimestamp(added_ts)
                delay_minutes = (first_added - airdate).total_seconds() / 60.0
                if _MIN_DELAY_MINUTES <= delay_minutes <= _MAX_DELAY_MINUTES:
                    samples.append((group, series_key, delay_minutes))
    return samples


def forecast_fansub_update(
    group: str,
    series_title: str,
    episode_airdate: object,
    samples: list[tuple[str, str, float]],
    *,
    now: datetime,
) -> dict[str, object] | None:
    """预测该字幕组对该集的更新时间; 样本不足返回 None."""
    group_name = str(group or "").strip()
    if not group_name:
        return None
    airdate = parse_airdate(episode_airdate)
    if airdate is None:
        return None
    group_delays = [delay for g, _, delay in samples if g == group_name]
    anime_delays = [delay for g, b, delay in samples if g == group_name and b == str(series_title or "").strip()]
    if len(group_delays) < _MIN_GROUP_SAMPLES:
        return None
    group_median = statistics.median(group_delays)
    if len(anime_delays) >= _MIN_ANIME_SAMPLES:
        anime_median = statistics.median(anime_delays)
        delay_minutes = _ANIME_WEIGHT * anime_median + (1 - _ANIME_WEIGHT) * group_median
        basis = "anime+group"
    else:
        delay_minutes = group_median
        basis = "group"
    forecast_at = airdate + timedelta(minutes=delay_minutes)
    return {
        "group": group_name,
        "forecast_at": forecast_at.strftime("%m-%d %H:%M"),
        "forecast_delay_hours": round(delay_minutes / 60.0, 1),
        "anime_samples": len(anime_delays),
        "group_samples": len(group_delays),
        "basis": basis,
        "stale": forecast_at < now,
    }


def fansub_distribution(
    statuses: list[dict[str, Any]],
    fallback_group: str,
) -> list[dict[str, Any]]:
    """按集聚合字幕组区间, 供详情页「订阅信息-当前字幕组」逐段展示.

    每集取其全部 qB 任务里的组名(去重保序, 含落盘与活动任务); 相邻且
    (组名组合, 状态桶)相同的集合并为一段. 未下载段用 fallback_group(历史
    任务最高频组, 退化到订阅组)作为预计来源.

    返回: [{start, end, groups, state}] state in
    downloaded / downloading / expected.
    """
    segments: list[dict[str, Any]] = []

    def bucket(status: str) -> str:
        if status in {"ok", "complete"}:
            return "downloaded"
        if status == "downloading":
            return "downloading"
        return "expected"

    for episode in statuses:
        if not isinstance(episode, dict):
            continue
        number = episode.get("display_episode")
        try:
            number = float(number if number is not None else episode.get("episode") or 0)
        except (TypeError, ValueError):
            continue
        if number <= 0:
            continue
        tasks = [row for row in episode.get("qb_tasks") or [] if isinstance(row, dict)]
        groups: list[str] = []
        for task in tasks:
            group = task_fansub_group(task)
            if group and group not in groups:
                groups.append(group)
        state = bucket(str(episode.get("status") or ""))
        if not groups:
            if state == "expected" and fallback_group:
                groups = [fallback_group]
            else:
                continue
        key = ("+".join(groups), state)
        if segments and segments[-1]["key"] == key and abs(number - float(segments[-1]["end"]) - 1.0) < 1e-6:
            segments[-1]["end"] = number
        else:
            segments.append({"start": number, "end": number, "groups": groups, "state": state, "key": key})
    for segment in segments:
        segment.pop("key")
    return segments

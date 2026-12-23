"""自动补全缺集调度器: 已更新但缺失的集自动补种。

适用边界(用户指定):
- 不补「放送中作品的最新一集」——最新集由正常追番/RSS 流程负责, 等下一集
  放出后它变成可补的历史缺集。
- 不补「完结未满 7 天的作品的最后一话」——给字幕组发布留出 7 天缓冲。
- 其余所有缺失集都必须进入补全流程; 不再因为系列里另有下载中任务、或系列
  尚无已落地集而整部跳过。

分流规则:
- 订阅 RSS 里有该集 -> 按「与前集相同字幕组」直接补种(AB 订阅源本身即
  字幕组专属 feed, 复用已审的 retry_download_from_source 通道)。
- 订阅 RSS 没有该集 -> 到 Mikan 该作品的其他字幕组 RSS 里找同一集, 优先
  当前字幕组, 命中后以「追加」方式提交下载(不删除既有任务/文件)。
- 订阅组没有任何单集、缺失 >= 3 集且整季已完结 -> 从 Mikan RSS 搜索选择
  覆盖缺集范围的 >= 1080p 整季包; 已落盘的集在 qB 里设为不下载
  (用户 2026-10-26 选定「允许自动整季包」)。
- 所有 Mikan 字幕组都找不到且配置了 AI -> 以后台隐藏会话发起一次小寻
  检索 run: 消息只写任务页, 不进入用户与「小寻」的聊天记录。小寻 0 结果
  时任务必须标为失败/待处理并等待重试, 不得显示「已完成」。
- 找不到且未配置 AI / AI 暂不可用 -> 挂详细等待卡, 引导用户到详情页
  换源或上传(该集被处理后下一轮自动把卡片标记完成)。

零删除语义: 只新增下载与任务卡, 不碰既有 qB 任务/媒体/订阅。
"""

from __future__ import annotations

import datetime as dt
import logging
import time
from collections.abc import Callable
from typing import Any

from ..downloads.backfill_guard import automatic_backfill, selected_source, unavailable
from ..jobs import InsertOp, JobActor, JobOp, UpdateOp
from ..rules.episodes import (
    extract_episode_number,
    extract_special_episode_number,
    is_collection_title,
    same_episode_number,
)
from ..rules.resources import resource_episode
from ..rules.sources import ab_filter_values, filter_matches_title, source_quality_score, torrent_hash_from_url
from ..rules.video_extras import video_extra
from .episode_batch import WholeSeasonBatchFiller, resolution_rank

LOG = logging.getLogger("uvicorn.error.backfill")

NAMESPACE = "episode_backfill"
NOTICE_JOB_TYPE = "backfill_notice"
SWEEP_SERIES_CAP = 3
EPISODES_PER_SERIES_CAP = 2
SERIES_ERROR_COOLDOWN_SECONDS = 6 * 3600
ATTEMPT_TTL_SECONDS = 7 * 24 * 3600
FINAL_EPISODE_GRACE_DAYS = 7
# 单集跨字幕组检索: Mikan 详情页可能列出几十个字幕组, 只扫前几个更新的,
# 并给整轮扫描设墙钟预算, 避免 worker 调度被外部站点拖住。
SINGLE_GROUP_SCAN_LIMIT = 8
SINGLE_GROUP_SCAN_BUDGET_SECONDS = 45.0
SINGLE_GROUP_MISS_CACHE_SECONDS = 10 * 60
MIN_SINGLE_RESOLUTION = 720
# 重试节奏: 订阅源可能随后才放出资源; 已提交的集若 qB 任务异常也会重新
# 变回 missing, 因此不能长期锁死。重复提交由 retry_download_from_source
# 按 qB hash 复用现有任务, 不会产生重复下载。
RETRY_DELAY_SECONDS = {
    "active": 900,
    "submitted": 6 * 3600,
    "agent": 6 * 3600,
    "notice": 3600,
    "error": 6 * 3600,
}
AGENT_RETRY_SECONDS = 6 * 3600
# 下载链在去 AB 化(e0c11ccf)后改用「订阅」措辞; 旧「AB」措辞保留匹配,
# 因为重启前持久化的重试错误串仍可能是旧文案。
NOT_AB_MARKERS = ("找不到对应 AB 番剧", "找不到对应订阅番剧")
NO_SOURCE_MARKERS = ("submitted source does not belong", "找不到可重新添加的种子来源")
NO_SAVE_PATH_MARKERS = ("找不到对应 AB 保存路径", "找不到对应订阅保存路径")


def episode_key(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value or "")
    return f"{number:g}"


def episode_label(value: Any, display: Any = None) -> str:
    for candidate in (display, value):
        text = str(candidate).strip() if candidate is not None else ""
        if not text:
            continue
        try:
            number = float(text)
        except (TypeError, ValueError):
            return text
        # display_episode 常被上游存成 "4.0"; 任务标题与 agent 查询应展示 4。
        return f"{number:g}"
    return episode_key(value)


def backfill_notice_key(bangumi_id: int, episode: str) -> str:
    """任务卡的业务键(同 id 后缀), 供幂等与自动完成匹配。"""
    return f"{int(bangumi_id)}-{episode}"


def _episode_sort_value(row: dict[str, Any]) -> float:
    try:
        return float(row.get("episode") or 0)
    except (TypeError, ValueError):
        return 0.0


def _is_tv_episode(row: dict[str, Any]) -> bool:
    """SP/特典与 TV 正片共用数字集号; 缺集补种目前只处理 TV 正片。"""
    return str(row.get("episode_kind") or "tv") == "tv"


def _parse_date(value: Any) -> dt.date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        return None


class EpisodeBackfillScheduler:
    """Worker 周期调用 run_once(); 状态摘要写 cache 供设置页展示。"""

    def __init__(
        self,
        runtime: Any,
        *,
        clock: Callable[[], float] = time.time,
        today_fn: Callable[[], dt.date] = dt.date.today,
        enqueue_agent: Callable[..., Any] | None = None,
    ) -> None:
        self.runtime = runtime
        self._clock = clock
        self._today = today_fn
        self._enqueue_agent = enqueue_agent
        self._batch = WholeSeasonBatchFiller(runtime, clock=clock)

    # ------------------------------------------------------------- helpers

    def _service_settings(self) -> dict[str, Any]:
        try:
            data = self.runtime.configuration.private_payload()
        except InterruptedError:
            raise
        except Exception:
            LOG.exception("episode backfill: cannot read service switches")
            return {"auto_refresh_download": False}
        services = data.get("services") if isinstance(data.get("services"), dict) else {}
        return services

    def enabled(self) -> bool:
        # 「自动刷新下载」(默认开)与「自动补全缺集」任一开启即运行同一调度。
        settings = self._service_settings()
        return bool(settings.get("auto_backfill_enabled") or settings.get("auto_refresh_download", True))

    def _cache_get(self, key: str, ttl: int) -> Any:
        try:
            return self.runtime.cache.get(NAMESPACE, key, ttl)
        except Exception:
            return None

    def _cache_set(self, key: str, value: Any) -> None:
        try:
            self.runtime.cache.set(NAMESPACE, key, value)
        except Exception:
            LOG.debug("backfill cache write failed key=%s", key, exc_info=True)

    # attempt state: {episode_key: {"at": ts, "outcome": str, "count": int}}
    def _attempt_record(self, bangumi_id: int) -> dict[str, Any]:
        marker = self._cache_get(f"attempted:{bangumi_id}", ATTEMPT_TTL_SECONDS)
        return dict(marker) if isinstance(marker, dict) else {}

    def _attempt_count(self, bangumi_id: int, key: str) -> int:
        entry = self._attempt_record(bangumi_id).get(key)
        if isinstance(entry, dict):
            try:
                return int(entry.get("count") or 0)
            except (TypeError, ValueError):
                return 0
        return 1 if entry else 0

    def _should_attempt(self, bangumi_id: int, key: str) -> bool:
        entry = self._attempt_record(bangumi_id).get(key)
        if entry is None:
            return True
        now = self._clock()
        if isinstance(entry, (int, float)):
            # 旧版本缓存只有时间戳(成功/无源混在一起)。按短冷却尽快复核:
            # 已成功的集由 retry_download_from_source 复用现有 qB 任务, 不会重复。
            return now - float(entry) >= RETRY_DELAY_SECONDS["notice"]
        outcome = str((entry or {}).get("outcome") or "notice")
        at = float((entry or {}).get("at") or 0)
        delay = RETRY_DELAY_SECONDS.get(outcome, RETRY_DELAY_SECONDS["notice"])
        return now - at >= delay

    def _mark_attempted(self, bangumi_id: int, key: str, outcome: str) -> int:
        marker = f"attempted:{bangumi_id}"
        tried = self._attempt_record(bangumi_id)
        try:
            count = int((tried.get(key) or {}).get("count") or 0) + 1
        except (AttributeError, TypeError, ValueError):
            count = 1
        if outcome == "active":
            count -= 1
        tried[key] = {"at": int(self._clock()), "outcome": outcome, "count": count}
        self._cache_set(marker, tried)
        return count

    def _admin_owner(self) -> dict[str, Any] | None:
        try:
            users = self.runtime.web_auth.list_users() or []
        except Exception:
            return None
        for user in users:
            if not isinstance(user, dict):
                continue
            if str(user.get("role") or "") == "admin" and user.get("enabled", True):
                return user
        return None

    # ---------------------------------------------------------- eligibility

    @staticmethod
    def _airing(item: dict[str, Any], episodes: list[dict[str, Any]]) -> bool:
        if any(str(row.get("status") or "") == "upcoming" and _is_tv_episode(row) for row in episodes):
            return True
        tv_raw = item.get("bangumi_tv")
        summary_raw = item.get("summary")
        tv = tv_raw if isinstance(tv_raw, dict) else {}
        summary = summary_raw if isinstance(summary_raw, dict) else {}
        try:
            expected = int(tv.get("expected_count") or summary.get("bangumi_expected_count") or 0)
            aired = int(tv.get("aired_count") or 0)
        except (TypeError, ValueError):
            return False
        return bool(expected and aired and aired < expected)

    @staticmethod
    def _aired_rows(episodes: list[dict[str, Any]], today: dt.date) -> list[dict[str, Any]]:
        rows = []
        for row in episodes:
            if row.get("episode") is None or not _is_tv_episode(row) or str(row.get("status") or "") == "upcoming":
                continue
            airdate = _parse_date(row.get("official_airdate"))
            if airdate is not None and airdate > today:
                continue
            rows.append(row)
        return rows

    @staticmethod
    def _failed_qb_task(row: dict[str, Any]) -> bool:
        """True when the episode's own qB task is stuck (file_open error / files gone)."""
        tasks = row.get("qb_tasks")
        return bool(isinstance(tasks, list) and tasks and all(
            isinstance(task, dict) and str(task.get("state") or "").strip().lower() in {"error", "missingfiles"}
            for task in tasks
        ))

    def _excluded_episodes(
        self, item: dict[str, Any], episodes: list[dict[str, Any]]
    ) -> dict[str, str]:
        """返回 episode_key -> 排除原因; 只排除用户明确指定的两类。"""
        today = self._today()
        aired_rows = self._aired_rows(episodes, today)
        excluded: dict[str, str] = {}
        if self._airing(item, episodes):
            latest = max(aired_rows, key=_episode_sort_value, default=None)
            # 暂缓只针对「正常追番流程还在跑」的最新一集; 任务已 error/missingFiles
            # 说明流程已停摆, 必须允许补种重建, 否则该集永远无人重试。
            if (
                latest is not None
                and str(latest.get("status") or "") == "missing"
                and not self._failed_qb_task(latest)
            ):
                excluded[episode_key(latest.get("episode"))] = "airing_latest"
            return excluded
        final = max(aired_rows, key=_episode_sort_value, default=None)
        if (
            final is not None
            and str(final.get("status") or "") == "missing"
            and not self._failed_qb_task(final)
        ):
            airdate = _parse_date(final.get("official_airdate"))
            if airdate is None:
                # 最后一话的放送日缺失时, 用已知分集的最晚放送日判断完结窗口。
                known_dates = [
                    _parse_date(row.get("official_airdate"))
                    for row in episodes
                    if row.get("official_airdate") and _is_tv_episode(row)
                ]
                airdate = max((value for value in known_dates if value is not None), default=None)
            if airdate is not None and 0 <= (today - airdate).days < FINAL_EPISODE_GRACE_DAYS:
                excluded[episode_key(final.get("episode"))] = "finished_within_7_days"
        return excluded

    def _series_rows(self, confirmed: set[str]) -> list[dict[str, Any]]:
        try:
            persisted, generated_at = self.runtime.repository.load_status()
        except InterruptedError:
            raise
        except Exception:
            LOG.exception("episode backfill: load_status failed")
            return []
        if not isinstance(persisted, dict) or persisted.get("items") is None:
            return []
        persisted_ids = {
            int(item.get("id") or 0)
            for item in persisted.get("items") or []
            if isinstance(item, dict) and int(item.get("id") or 0) > 0
        }
        catalog = persisted
        media_library = getattr(self.runtime, "media_library", None)
        if media_library is not None:
            try:
                media_revision_fn = getattr(self.runtime.repository, "media_revision", None)
                if callable(media_revision_fn) and callable(getattr(media_library, "enrich_cached", None)):
                    catalog = media_library.enrich_cached(persisted, (generated_at, media_revision_fn()))
                elif callable(getattr(media_library, "enrich_catalog", None)):
                    catalog = media_library.enrich_catalog(persisted)
            except Exception:
                LOG.debug("episode backfill: media enrichment failed, using persisted snapshot", exc_info=True)
                catalog = persisted
        rows = []
        for item in catalog.get("items") or []:
            if not isinstance(item, dict):
                continue
            bangumi_id = int(item.get("id") or 0)
            if bangumi_id not in persisted_ids:
                continue
            title = str(item.get("title") or "")
            episodes = [row for row in (item.get("episode_statuses") or []) if isinstance(row, dict)]
            if not bangumi_id or not episodes or (item.get("installment_kind") or "tv") != "tv":
                continue
            # A stale snapshot alone must not authorize an extra download.
            for index, entry in enumerate(episodes):
                tasks = entry.get("qb_tasks")
                if (entry.get("status") == "downloading" and _is_tv_episode(entry)
                        and isinstance(tasks, list) and tasks and all(
                            isinstance(t, dict) and t.get("hash") and unavailable(t, self._clock()) for t in tasks
                        )):
                    try:
                        blocked = self._batch.blocked_hashes()
                    except InterruptedError:
                        raise
                    except Exception:
                        continue
                    if all(str(t["hash"]).lower() in blocked for t in tasks):
                        episodes[index] = {**entry, "status": "missing"}
            confirmed.update(
                backfill_notice_key(bangumi_id, episode_key(e["episode"])) for e in episodes
                if e.get("episode") is not None and _is_tv_episode(e) and e.get("status") in {"complete", "downloading"}
                and not self._failed_qb_task(e)
            )
            missing = [
                row for row in episodes
                if str(row.get("status") or "") == "missing" and row.get("episode") is not None
                and _is_tv_episode(row)
            ]
            if not missing:
                continue
            missing.sort(key=_episode_sort_value)
            excluded = self._excluded_episodes(item, episodes)
            eligible = [
                row for row in missing
                if episode_key(row.get("episode")) not in excluded
            ]
            # 未放送的集即使被上游误标 missing 也不补。
            today = self._today()
            eligible = [
                row for row in eligible
                if (_parse_date(row.get("official_airdate")) or today) <= today
            ]
            tv_raw = item.get("bangumi_tv")
            summary_raw = item.get("summary")
            tv = tv_raw if isinstance(tv_raw, dict) else {}
            summary = summary_raw if isinstance(summary_raw, dict) else {}
            try:
                expected = int(tv.get("expected_count") or summary.get("bangumi_expected_count") or 0)
            except (TypeError, ValueError):
                expected = 0
            rows.append({
                "bangumi_id": bangumi_id,
                "title": title,
                "raw_title": str(item.get("raw_title") or ""),
                "season": int(item.get("season") or 1),
                "save_path": str(item.get("save_path") or ""),
                "group_name": str(item.get("group_name") or ""),
                "rss": item.get("rss"),
                "expected_count": expected,
                "airing": self._airing(item, episodes),
                "missing": missing,
                "eligible": eligible,
                "eligible_numbers": sorted({_episode_sort_value(row) for row in eligible}),
                # 已落盘的集在整季包里设为不下载, 避免重复占盘。只认 complete:
                # 若把「下载中」也跳过, 整季包任务被删后重建会把自身文件全设成
                # 不下载, 永远补不完。
                "skip_numbers": sorted({
                    _episode_sort_value(row)
                    for row in episodes
                    if str(row.get("status") or "") == "complete" and _is_tv_episode(row)
                }),
                "excluded": excluded,
            })
        rows.sort(key=lambda row: str(row["title"]))
        return rows

    # ---------------------------------------------------------------- sweep

    def run_once(self) -> dict[str, Any]:
        if not self.enabled():
            return {"status": "disabled"}
        self._batch.reset_sweep()
        confirmed: set[str] = set()
        rows = self._series_rows(confirmed)
        # 当前仍缺失的集全集(与尝试过/截断/冷却无关): 等待卡片只要该集还
        # 缺着就必须保活, 否则下一轮 _should_attempt 跳过会让存活卡片被误标
        # 「该集已有下载或文件」自动完成(与事实相反)。
        missing_keys = {
            backfill_notice_key(int(row["bangumi_id"]), episode_key(episode_row.get("episode")))
            for row in rows
            for episode_row in row["missing"]
        }
        excluded_keys = {
            backfill_notice_key(int(row["bangumi_id"]), key): reason
            for row in rows
            for key, reason in row["excluded"].items()
        }
        backfilled: list[dict[str, Any]] = []
        active = 0
        agent_runs = 0
        notices = 0
        errors = 0
        successes: dict[str, dict[str, Any]] = {}
        wanted: dict[str, dict[str, Any]] = {}
        resolved: dict[str, str] = {}
        cursor = int(self._cache_get("cursor", 30 * 24 * 3600) or 0)
        start = cursor % len(rows) if rows else 0
        ordered = rows[start:] + rows[:start]
        processed_series = 0
        attempted_any = False
        next_start = start
        for offset, row in enumerate(ordered):
            if processed_series >= SWEEP_SERIES_CAP:
                break
            bangumi_id = int(row["bangumi_id"])
            if not row["eligible"]:
                continue
            cooldown_key = f"cooldown:{bangumi_id}"
            if self._cache_get(cooldown_key, SERIES_ERROR_COOLDOWN_SECONDS):
                continue
            attempted_here = 0
            attempts = self._attempt_record(bangumi_id)

            def last_check(entry: dict[str, Any], records: dict[str, Any] = attempts) -> float:
                record = records.get(episode_key(entry.get("episode")))
                return float(record.get("at") or 0) if isinstance(record, dict) else 0

            # Expired active checks must not monopolize the per-series budget.
            for episode_row in sorted(row["eligible"], key=last_check):
                if attempted_here >= EPISODES_PER_SERIES_CAP:
                    break
                key = episode_key(episode_row.get("episode"))
                if not self._should_attempt(bangumi_id, key):
                    continue
                attempted_here += 1
                attempted_any = True
                try:
                    with automatic_backfill():
                        outcome, detail = self._handle_episode(row, episode_row)
                except InterruptedError:
                    raise
                except Exception:
                    LOG.exception("backfill lookup failed bangumi=%s episode=%s", bangumi_id, key)
                    outcome, detail = "error", self._error_detail(row, episode_row, "暂时无法核验来源或下载状态")
                label = str(detail.get("episode_label") or key)
                detail["attempts"] = self._mark_attempted(bangumi_id, key, outcome)
                if outcome == "active":
                    active += 1
                    resolved[backfill_notice_key(bangumi_id, key)] = "已有相应 qB 任务，等待下载和入库核验。"
                elif outcome == "submitted":
                    backfilled.append({"bangumi_id": bangumi_id, "episode": label})
                    successes[backfill_notice_key(bangumi_id, key)] = detail
                elif outcome == "agent":
                    agent_runs += 1
                    resolved[backfill_notice_key(bangumi_id, key)] = (
                        "已转交小寻在后台检索；进度只显示在任务列表，不会写入聊天记录。"
                    )
                elif outcome == "notice":
                    notices += 1
                    wanted[backfill_notice_key(bangumi_id, key)] = detail
                else:
                    errors += 1
                    wanted[backfill_notice_key(bangumi_id, key)] = detail
                    self._cache_set(cooldown_key, int(self._clock()))
                    break
            if attempted_here:
                processed_series += 1
                next_start = start + offset + 1
        if attempted_any and rows:
            self._cache_set("cursor", next_start % len(rows))
        resolved_cards = self._sync_cards(
            successes=successes,
            notices=wanted,
            resolved=resolved,
            missing_keys=missing_keys, confirmed=confirmed,
            excluded=excluded_keys,
        )
        summary = {
            "status": "ok" if not errors else "with_errors",
            "backfilled": len(backfilled),
            "agent_runs": agent_runs,
            "active": active,
            "notices": notices,
            "resolved_cards": resolved_cards,
            "errors": errors,
            "items": backfilled[:5],
        }
        self._cache_set("last", summary)
        return summary

    # ------------------------------------------------------------ dispatch

    def _base_detail(
        self, row: dict[str, Any], episode_row: dict[str, Any], reason: str, reason_text: str
    ) -> dict[str, Any]:
        key = episode_key(episode_row.get("episode"))
        label = episode_label(episode_row.get("episode"), episode_row.get("display_episode"))
        return {
            "bangumi_id": int(row["bangumi_id"]),
            "title": str(row["title"]),
            "group_name": str(row.get("group_name") or ""),
            "episode": key,
            "episode_label": label,
            "official_airdate": str(episode_row.get("official_airdate") or "") or None,
            "reason": reason,
            "reason_text": reason_text,
            "detected_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self._clock())),
            "stages": self._detect_stage(episode_row),
        }

    @staticmethod
    def _detect_stage(episode_row: dict[str, Any]) -> list[dict[str, Any]]:
        airdate = str(episode_row.get("official_airdate") or "").strip()
        detail = f"官方放送日 {airdate}" if airdate else "按当前集数状态检测到缺失"
        return [{"key": "detect", "label": "检测缺失", "status": "success", "detail": detail}]

    def _handle_episode(
        self, row: dict[str, Any], episode_row: dict[str, Any]
    ) -> tuple[str, dict[str, Any]]:
        """返回 (submitted|active|agent|notice|error, 任务卡详情)。"""
        bangumi_id = int(row["bangumi_id"])
        key = episode_key(episode_row.get("episode"))
        existing_batch = self._active_batch(row, key)
        if existing_batch is not None:
            return "active", self._batch_detail(row, episode_row, existing_batch, reused=True)
        retry = self.runtime.downloads.retry
        episode_value = episode_row.get("episode")
        try:
            probe = retry(bangumi_id, episode_value, dry_run=True)
            digest = str(probe.get("hash") or torrent_hash_from_url(probe.get("source")) or "").lower()
            if digest and digest in self._batch.blocked_hashes():
                raise ValueError("找不到可重新添加的种子来源")
        except InterruptedError:
            raise
        except ValueError as exc:
            message = str(exc)
            if any(marker in message for marker in NOT_AB_MARKERS):
                return self._agent_or_notice(row, episode_row, missing_on_mikan=True)
            if any(marker in message for marker in NO_SOURCE_MARKERS + NO_SAVE_PATH_MARKERS):
                batch = self._try_batch(row, key)
                if batch is not None:
                    reused = bool(batch.get("reused"))
                    return ("active" if reused else "submitted"), self._batch_detail(row, episode_row, batch, reused=reused)
                lookup = self._find_single_group_source(row, episode_row)
                if lookup.get("source"):
                    return self._submit_group_source(row, episode_row, lookup)
                return self._agent_or_notice(
                    row,
                    episode_row,
                    missing_on_mikan=False,
                    cross_group_checked=bool(lookup.get("supported")),
                    groups_checked=int(lookup.get("checked") or 0),
                )
            LOG.info("episode backfill probe failed bangumi=%s ep=%s: %s", bangumi_id, key, exc)
            return "error", self._error_detail(row, episode_row, message)
        except Exception as exc:
            LOG.info("episode backfill probe unavailable bangumi=%s ep=%s: %s", bangumi_id, key, exc)
            return "error", self._error_detail(row, episode_row, str(exc))
        try:
            submitted = retry(bangumi_id, episode_value, source_hash=digest) if digest else retry(bangumi_id, episode_value)
            if not submitted or submitted.get("ok") is False or submitted.get("finalize_warning"):
                return "error", self._error_detail(row, episode_row, "下载器未确认提交")
        except InterruptedError:
            raise
        except Exception as exc:
            LOG.warning("episode backfill submit failed bangumi=%s ep=%s: %s", bangumi_id, key, exc)
            return "error", self._error_detail(row, episode_row, str(exc))
        source_title = str((probe or {}).get("title") or (submitted or {}).get("title") or "").strip()
        source_type = str((probe or {}).get("source_type") or (submitted or {}).get("source_type") or "rss")
        detail = self._base_detail(
            row, episode_row, "submitted", "订阅字幕组 RSS 中已有该集，已自动提交下载"
        )
        detail["stages"].extend([
            {
                "key": "source",
                "label": "订阅源",
                "status": "success",
                "detail": source_title or f"订阅字幕组 RSS（{source_type}）",
            },
            {
                "key": "submit",
                "label": "提交下载",
                "status": "success",
                "detail": (submitted or {}).get("message") or "已提交到 qB，等待下载",
            },
        ])
        detail["source_title"] = source_title
        LOG.info("episode backfill submitted bangumi=%s ep=%s (subscribed fansub)", bangumi_id, key)
        return ("active" if submitted.get("reused_existing") else "submitted"), detail

    def _error_detail(
        self, row: dict[str, Any], episode_row: dict[str, Any], message: str
    ) -> dict[str, Any]:
        detail = self._base_detail(
            row, episode_row, "error", "本次自动补全没有完成，系统会在冷却后重试"
        )
        detail["stages"].append({
            "key": "probe",
            "label": "检查订阅源",
            "status": "failed",
            "detail": "订阅源或下载器暂时不可用，请稍后重试",
        })
        detail["stages"].append({
            "key": "retry",
            "label": "稍后重试",
            "status": "pending",
            "detail": "该系列已进入 6 小时错误冷却，冷却结束后自动继续",
        })
        return detail

    def _active_batch(self, row: dict[str, Any], key: str) -> dict[str, Any] | None:
        try:
            episode = float(key)
        except (TypeError, ValueError):
            return None
        return self._batch.active_batch(row, episode)

    def _try_batch(self, row: dict[str, Any], key: str) -> dict[str, Any] | None:
        try:
            if not float(key).is_integer():
                return None
            batch = self._batch.try_fill(row)
            if self._batch.pending_confirmation:
                raise RuntimeError("qB 未确认整季包任务")
        except InterruptedError:
            raise
        except Exception:
            LOG.exception("episode backfill batch fill failed bangumi=%s", row.get("bangumi_id"))
            raise
        if batch is not None and not batch.get("reused"):
            # 同一整季包覆盖的其余缺集不再逐集探测/提交, 避免重复下载与刷屏卡片。
            for number in batch.get("episodes") or []:
                covered_key = episode_key(number)
                if covered_key != key:
                    self._mark_attempted(int(row["bangumi_id"]), covered_key, "submitted")
        return batch

    def _mikan_scan_supported(self) -> bool:
        service = getattr(self.runtime, "download_service", None)
        rss = getattr(service, "rss", None) if service is not None else None
        return bool(
            service is not None
            and callable(getattr(service, "replacement_context", None))
            and callable(getattr(service, "replacement_download_payload", None))
            and callable(getattr(rss, "feed_items", None))
        )

    @staticmethod
    def _best_episode_item(
        items: list[dict[str, Any]], episode: int | float, filters: list[str]
    ) -> dict[str, Any] | None:
        best: dict[str, Any] | None = None
        best_score: float | None = None
        for item in items:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "")
            if not name or item.get("is_collection") or item.get("episode_kind") == "sp":
                continue
            if item.get("episode_start") is not None or item.get("episode_end") is not None:
                continue
            if is_collection_title(name) or video_extra(name) or extract_special_episode_number(name) is not None:
                continue
            if not (item.get("url") or item.get("magnet")):
                continue
            number = resource_episode(item.get("episode"))
            if number is None:
                number = resource_episode(extract_episode_number(name))
            if not same_episode_number(number, episode):
                continue
            if filters and any(filter_matches_title(name, value) for value in filters):
                continue
            rank = resolution_rank(name)
            if rank and rank < MIN_SINGLE_RESOLUTION:
                continue
            score = source_quality_score(item)
            if best_score is None or score > best_score:
                best = item
                best_score = score
        return best

    def _find_single_group_source(
        self, row: dict[str, Any], episode_row: dict[str, Any]
    ) -> dict[str, Any]:
        """Search the same episode across every Mikan subgroup, current feed first.

        生产事故(2026-10-31): 第 4 集在当前订阅字幕组 RSS 缺失, 但系统只查
        当前 feed; 缺集不足 3 集又不会走整季包, 直接交给没有单集提交工具的
        通用小寻, 于是六分钟后以 0 候选「完成」。这里补上确定性的跨组单集
        检索, 找到后走已审的 replacement 追加通道, 不删除任何既有任务。
        """
        unsupported = {"supported": False, "checked": 0, "source": None}
        if not self._mikan_scan_supported():
            return unsupported
        bangumi_id = int(row["bangumi_id"])
        key = episode_key(episode_row.get("episode"))
        episode = resource_episode(key)
        if episode is None:
            return unsupported
        cache_key = f"single_group:{bangumi_id}:{episode_key(episode)}"
        if self._cache_get(cache_key, SINGLE_GROUP_MISS_CACHE_SECONDS):
            return {"supported": True, "checked": 0, "source": None, "cached_miss": True}
        service = self.runtime.download_service
        try:
            ab, _mikan_id, current_group_id, detail = service.replacement_context(bangumi_id)
        except InterruptedError:
            raise
        except Exception as exc:
            LOG.info("episode backfill: mikan groups unavailable bangumi=%s type=%s", bangumi_id, type(exc).__name__)
            return {"supported": True, "checked": 0, "source": None}
        save_path = str(ab.get("save_path") or "").strip()
        if not save_path:
            return {"supported": True, "checked": 0, "source": None}
        groups = [
            dict(group)
            for group in detail.get("groups") or []
            if isinstance(group, dict) and str(group.get("rss_url") or "").strip()
        ]
        if not groups:
            return {"supported": True, "checked": 0, "source": None}
        current = int(current_group_id or 0)
        groups.sort(key=lambda group: 0 if int(group.get("id") or 0) == current else 1)
        filters = ab_filter_values(ab.get("filter"))
        deadline = time.monotonic() + SINGLE_GROUP_SCAN_BUDGET_SECONDS
        checked = 0
        successful = 0
        cursor_key = f"group-offset:{bangumi_id}:{key}"
        pinned = int(bool(current and int(groups[0].get("id") or 0) == current))
        others = groups[pinned:]
        offset = int(self._cache_get(cursor_key, ATTEMPT_TTL_SECONDS) or 0) % max(1, len(others))
        groups = groups[:pinned] + others[offset:] + others[:offset]
        blocked = self._batch.blocked_hashes()
        for group in groups[:SINGLE_GROUP_SCAN_LIMIT]:
            if time.monotonic() >= deadline:
                LOG.info("episode backfill: mikan group scan budget exhausted bangumi=%s", bangumi_id)
                break
            checked += 1
            try:
                items = service.rss.feed_items(str(group["rss_url"]), force_refresh=True, purpose="mikan") or []
            except InterruptedError:
                raise
            except Exception as exc:
                LOG.info(
                    "episode backfill: group feed unavailable bangumi=%s group=%s type=%s",
                    bangumi_id,
                    group.get("id"),
                    type(exc).__name__,
                )
                continue
            successful += 1
            candidates = [i for i in items if isinstance(i, dict)
                          and str(i.get("hash") or torrent_hash_from_url(i.get("url")) or "").lower() not in blocked]
            best = self._best_episode_item(candidates, episode, filters)
            if best is None:
                continue
            source = dict(best)
            source.update(
                {
                    "bangumi_id": bangumi_id,
                    "rss_link": str(group["rss_url"]),
                    "group_id": int(group.get("id") or 0),
                    "group_name": str(group.get("name") or ""),
                    "episode": episode,
                }
            )
            return {
                "supported": True,
                "checked": checked,
                "source": source,
                "group": group,
                "filters": filters,
                "current_group_id": current,
            }
        if others and checked < len(groups):
            self._cache_set(cursor_key, (offset + max(1, checked - pinned)) % len(others))
        if successful == len(groups):
            # 只有全部组都真实扫过才允许落「全站无源」负缓存; 预算/上限截断的
            # 半程扫描落 10 分钟负缓存会把中途漏掉的源错判为无源(2026-11-30 审查 B-2)。
            self._cache_set(cache_key, {"at": int(self._clock()), "found": False})
        return {"supported": successful == len(groups), "checked": successful, "source": None}

    def _submit_group_source(
        self,
        row: dict[str, Any],
        episode_row: dict[str, Any],
        lookup: dict[str, Any],
    ) -> tuple[str, dict[str, Any]]:
        group = dict(lookup["group"])
        source = dict(lookup["source"])
        bangumi_id = int(row["bangumi_id"])
        key = episode_key(episode_row.get("episode"))
        episode = resource_episode(key)
        service = self.runtime.download_service
        digest = str(source.get("hash") or torrent_hash_from_url(source.get("url")) or "").lower()
        try:
            payload = {
                "bangumi_id": bangumi_id,
                "subgroup_id": int(group.get("id") or 0),
                "episodes": [episode],
                # 跨组补源只接受 >=720p; 排除 480/360 单集置于首位, 避免被 16 条过滤上限截断。
                "filters": [
                    r"(?i)(480p?|360p?|854x480|640x480)",
                    *(lookup.get("filters") or []),
                ],
                "episode_kind": "tv",
                "append": True,
            }
            with selected_source(digest):
                response = service.replacement_download_payload(payload)
        except InterruptedError:
            raise
        except Exception as exc:
            LOG.warning(
                "episode backfill: cross-group submit failed bangumi=%s ep=%s type=%s",
                row.get("bangumi_id"),
                episode_row.get("episode"),
                type(exc).__name__,
            )
            return "error", self._error_detail(row, episode_row, str(exc))
        submitted_rows = [
            item for item in response.get("submitted") or [] if isinstance(item, dict)
        ]
        if not submitted_rows:
            return "error", self._error_detail(
                row, episode_row, "所选字幕组 RSS 中没有可提交的目标集资源"
            )
        submitted = submitted_rows[0]
        if (not same_episode_number(submitted.get("episode"), episode)
                or (digest and str(submitted.get("hash") or "").lower() != digest)
                or submitted.get("finalize_warning") or response.get("ok") is False):
            return "error", self._error_detail(row, episode_row, "无法确认目标集提交成功")
        response_group = response.get("group")
        group_info = response_group if isinstance(response_group, dict) else group
        group_name = str(group_info.get("name") or group.get("name") or "Mikan 字幕组")
        source_title = str(submitted.get("title") or source.get("name") or "该集资源")
        cross_group = int(group_info.get("id") or 0) != int(lookup.get("current_group_id") or 0)
        reason_text = (
            "订阅字幕组 RSS 没有该集，已从 Mikan 其他字幕组补源"
            if cross_group
            else "订阅字幕组 RSS 刷新后找到该集，已自动提交下载"
        )
        detail = self._base_detail(row, episode_row, "submitted", reason_text)
        submit_text = (
            "已有 qB 任务，直接继续下载"
            if submitted.get("already_in_qb")
            else str(response.get("message") or "已追加到 qB，等待下载（未删除任何旧任务）")
        )
        detail["stages"].extend([
            {
                "key": "source",
                "label": "Mikan 补源",
                "status": "success",
                "detail": f"{group_name} · {source_title}",
            },
            {"key": "submit", "label": "提交下载", "status": "success", "detail": submit_text},
        ])
        detail["source_title"] = source_title
        detail["source_group"] = group_name
        detail["source_group_id"] = int(group_info.get("id") or 0)
        detail["source_type"] = "mikan_group"
        detail["cross_group"] = cross_group
        LOG.info(
            "episode backfill: submitted from mikan group bangumi=%s ep=%s group=%s cross=%s",
            row.get("bangumi_id"),
            episode_row.get("episode"),
            group_info.get("id"),
            cross_group,
        )
        return ("active" if submitted.get("already_in_qb") else "submitted"), detail

    def _batch_detail(
        self,
        row: dict[str, Any],
        episode_row: dict[str, Any],
        batch: dict[str, Any],
        *,
        reused: bool,
    ) -> dict[str, Any]:
        start = batch.get("episode_start")
        end = batch.get("episode_end")
        resolution = int(batch.get("resolution") or 0)
        span = f"{start}-{end}"
        if resolution:
            span = f"{span}（{resolution}p）"
        reason_text = "订阅字幕组没有单集，已提交整季包" if not reused else "已有整季包任务，等待核验"
        detail = self._base_detail(row, episode_row, "submitted", reason_text)
        skipped = [int(value) for value in batch.get("skipped_episodes") or []]
        submit_text = "已有 qB 任务，直接继续下载" if reused else "已提交到 qB，等待下载"
        if skipped:
            submit_text += "；已落盘的集已设为不下载: " + "、".join(f"{value:g}" for value in skipped)
        detail["stages"].extend([
            {
                "key": "source",
                "label": "整季包",
                "status": "success",
                "detail": f"{batch.get('name') or '整季包'} · {span}",
            },
            {"key": "submit", "label": "提交下载", "status": "success", "detail": submit_text},
        ])
        detail["source_title"] = str(batch.get("name") or "")
        detail["batch"] = {
            "episode_start": start,
            "episode_end": end,
            "resolution": resolution,
            "skipped_episodes": skipped,
            "reused": reused,
        }
        return detail

    def _agent_or_notice(
        self,
        row: dict[str, Any],
        episode_row: dict[str, Any],
        *,
        missing_on_mikan: bool,
        cross_group_checked: bool = False,
        groups_checked: int = 0,
    ) -> tuple[str, dict[str, Any]]:
        reason = "missing_on_mikan" if missing_on_mikan else "no_source"
        if missing_on_mikan:
            reason_text = "Mikan 上找不到这部番的订阅源"
        elif cross_group_checked:
            reason_text = "当前订阅和 Mikan 其他字幕组都没有找到这一集（可能尚未发布）"
        else:
            reason_text = "当前订阅的字幕组 RSS 中还没有这一集（或已漏出）"
        detail = self._base_detail(row, episode_row, reason, reason_text)
        detail["groups_checked"] = groups_checked
        detail["stages"].append({
            "key": "source",
            "label": "订阅源",
            "status": "failed",
            "detail": reason_text,
        })
        agent_error = ""
        if self._enqueue_agent is not None and self._agent_available():
            owner = self._admin_owner()
            if owner is None:
                agent_error = "没有可用的管理员账号执行小寻检索"
            else:
                query = (
                    f"自动补全：片库 id={row['bangumi_id']}《{row['title']}》第 {detail['episode_label']} 集缺失，{reason_text}。"
                    "请只针对这一集检索可用资源（优先与之前集数相同的字幕组）；"
                    "不要下载整部作品，也不要调用 download_best_release。"
                    "若找到可验证的单集资源，返回资源候选与来源；若找不到，如实说明。"
                )
                key = str(detail["episode"])
                action_bucket = int(self._clock() // AGENT_RETRY_SECONDS)
                agent_detail = dict(detail)
                agent_detail["stages"] = [
                    *detail["stages"],
                    {
                        "key": "agent",
                        "label": "小寻检索",
                        "status": "running",
                        "detail": "小寻正在后台检索可用资源（不会出现在聊天记录中）",
                    },
                ]
                try:
                    self._enqueue_agent(
                        dict(owner),
                        query,
                        hidden=True,
                        action_key=f"backfill:{row['bangumi_id']}:{key}:{action_bucket}",
                        job_title=f"缺集自动补全：《{row['title']}》第 {detail['episode_label']} 集",
                        job_message="订阅源没有这一集，已交给小寻在后台检索；进度只显示在任务列表。",
                        job_extra={
                            "backfill": agent_detail,
                            "mikan_bangumi_id": int(row["bangumi_id"]),
                        },
                    )
                except Exception as exc:
                    LOG.info("episode backfill agent enqueue failed bangumi=%s: %s", row["bangumi_id"], exc)
                    agent_error = str(exc)[:200] or "小寻检索暂不可用"
                else:
                    LOG.info(
                        "episode backfill handed to hidden agent bangumi=%s ep=%s",
                        row["bangumi_id"],
                        detail["episode_label"],
                    )
                    return "agent", agent_detail
        detail["stages"].append({
            "key": "agent",
            "label": "小寻检索",
            "status": "failed" if agent_error else "skipped",
            "detail": agent_error or "未配置 AI 找番，无法自动检索其他来源",
        })
        detail["stages"].append({
            "key": "manual",
            "label": "等待处理",
            "status": "pending",
            "detail": "可到详情页更换字幕组或上传本地文件；处理后本任务自动完成",
        })
        return "notice", detail

    def _agent_available(self) -> bool:
        try:
            return bool(self.runtime.research.model().available())
        except Exception:
            return False

    # --------------------------------------------------------- task cards

    @staticmethod
    def _card_title(detail: dict[str, Any]) -> str:
        return f"缺集自动补全：《{detail['title']}》第 {detail['episode_label']} 集"

    def _notice_message(self, detail: dict[str, Any]) -> str:
        if detail.get("reason") == "error":
            return "本次补全未能确认提交，已保留现有任务和文件，约 6 小时后重试。"
        parts = [
            f"《{detail['title']}》第 {detail['episode_label']} 集仍未补齐：{detail['reason_text']}。"
        ]
        if detail.get("official_airdate"):
            parts.append(f"官方放送日 {detail['official_airdate']}。")
        parts.append(
            f"系统会继续自动检查（已尝试 {detail.get('attempts') or 1} 次，约 "
            f"{time.strftime('%H:%M', time.localtime(self._clock() + RETRY_DELAY_SECONDS['notice']))} 后再试）。"
        )
        parts.append("也可到详情页更换字幕组或上传；处理后本任务自动完成。")
        return "".join(parts)

    def _success_message(self, detail: dict[str, Any]) -> str:
        batch = detail.get("batch")
        if isinstance(batch, dict):
            span = f"{batch.get('episode_start')}-{batch.get('episode_end')}"
            resolution = f"（{batch['resolution']}p）" if batch.get("resolution") else ""
            skipped = batch.get("skipped_episodes") or []
            tail = "；已落盘的集没有重复下载" if skipped else ""
            return (
                f"已提交补全：《{detail['title']}》第 {detail['episode_label']} 集由整季包 "
                f"{span}{resolution} 覆盖，等待下载与入库核验{tail}。"
            )
        source = f"（{detail['source_title']}）" if detail.get("source_title") else ""
        if detail.get("source_type") == "mikan_group":
            group = str(detail.get("source_group") or "Mikan 字幕组")
            if detail.get("cross_group"):
                return (
                    f"已提交补全：《{detail['title']}》第 {detail['episode_label']} 集"
                    f"已从 {group} 的 Mikan RSS 追加下载{source}。"
                )
            return (
                f"已提交补全：《{detail['title']}》第 {detail['episode_label']} 集"
                f"订阅字幕组 RSS 刷新后找到该集，已追加下载{source}。"
            )
        return (
            f"已提交补全：《{detail['title']}》第 {detail['episode_label']} 集"
            f"已从订阅字幕组 RSS 提交下载{source}。"
        )

    def _card_fields(self, detail: dict[str, Any], *, message: str) -> dict[str, Any]:
        key = f"{int(detail['bangumi_id'])}-{detail['episode']}"
        return {
            "id": f"backfill-notice-{key}",
            "type": NOTICE_JOB_TYPE,
            "status": "waiting_input",
            "percent": 45,
            "title": self._card_title(detail),
            "message": message,
            "owner_id": "system",
            "owner_name": "系统",
            "system_task": True,
            "cancelable": False,
            "mikan_bangumi_id": int(detail["bangumi_id"]),
            "message_key": key,
            "backfill": detail,
        }

    def _sync_cards(
        self,
        *,
        successes: dict[str, dict[str, Any]],
        notices: dict[str, dict[str, Any]],
        resolved: dict[str, str],
        missing_keys: set[str],
        confirmed: set[str],
        excluded: dict[str, str],
    ) -> int:
        jobs = getattr(self.runtime, "jobs", None)
        coordination = getattr(jobs, "coordination", None) if jobs is not None else None
        if coordination is None and jobs is not None:
            # 生产 runtime.jobs 是 JobCapabilities; backfill_notice 由独立的
            # backfill 域协调器持有。旧的单体 coordination 仅测试/兼容路径。
            coordination = getattr(getattr(jobs, "backfill", None), "coordination", None)
        if coordination is None:
            return 0

        def plan(snapshot: Any) -> list[JobOp]:
            existing = {
                str(job.get("message_key") or ""): (job_id, job)
                for job_id, job in snapshot.items()
                if isinstance(job, dict) and job.get("type") == NOTICE_JOB_TYPE
            }
            ops: list[JobOp] = []
            for key, detail in notices.items():
                fields = self._card_fields(detail, message=self._notice_message(detail))
                current = existing.get(key)
                if current is None:
                    ops.append(InsertOp(fields))
                elif str(current[1].get("status") or "") == "waiting_input":
                    ops.append(UpdateOp(current[0], {
                        "title": fields["title"],
                        "message": fields["message"],
                        "backfill": detail,
                        "mikan_bangumi_id": fields["mikan_bangumi_id"],
                    }))
                else:
                    # 终态卡(曾被排除/曾自动完成)再次缺集时重新打开等待卡。
                    fields["id"] = current[0]
                    ops.append(InsertOp(fields))
            for key, detail in successes.items():
                fields = self._card_fields(detail, message=self._success_message(detail))
                current = existing.get(key)
                if current is None or str(current[1].get("status") or "") != "waiting_input":
                    # InsertOp 可覆盖终态卡; 先等待态插入再立刻转成功。
                    if current is not None:
                        fields["id"] = current[0]
                    ops.append(InsertOp(fields))
                    ops.append(UpdateOp(fields["id"], {
                        "status": "succeeded",
                        "percent": 100,
                        "message": fields["message"],
                        "backfill": detail,
                    }))
                else:
                    ops.append(UpdateOp(current[0], {
                        "status": "succeeded",
                        "percent": 100,
                        "message": fields["message"],
                        "backfill": detail,
                        "mikan_bangumi_id": fields["mikan_bangumi_id"],
                    }))
            for key, message in resolved.items():
                current = existing.get(key)
                if current is not None and str(current[1].get("status") or "") == "waiting_input":
                    ops.append(UpdateOp(current[0], {"status": "succeeded", "percent": 100, "message": message}))
            for key, (job_id, job) in existing.items():
                if str(job.get("status") or "") != "waiting_input":
                    continue
                if key in notices or key in successes or key in resolved:
                    continue
                if key in excluded:
                    message = (
                        "该集属于暂缓自动补全的范围："
                        + (
                            "放送中作品的最新一集由正常追番流程负责，下一集放出后会再检查。"
                            if excluded[key] == "airing_latest"
                            else "该番完结未满 7 天，给字幕组发布留出缓冲；之后仍缺失会自动补全。"
                        )
                    )
                    ops.append(UpdateOp(job_id, {"status": "succeeded", "percent": 100, "message": message}))
                    continue
                if key in missing_keys or key not in confirmed:
                    continue
                ops.append(UpdateOp(job_id, {
                    "status": "succeeded",
                    "percent": 100,
                    "message": "该集已有下载或文件，卡片自动完成；如仍缺集请到详情页手动处理。",
                }))
            return ops

        try:
            return int(coordination.reconcile(NOTICE_JOB_TYPE, JobActor.system(), plan))
        except Exception:
            LOG.exception("episode backfill notice reconcile failed")
            return 0

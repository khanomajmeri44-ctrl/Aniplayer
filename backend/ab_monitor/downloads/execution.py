"""Download submission, replacement source validation and retry lifecycle rules."""

from __future__ import annotations

import logging
import threading
import time
import urllib.parse
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from ..catalog.projection import magnet_from_torrent_row, qb_episode_number, torrent_row_hash
from ..rules.episodes import extract_episode_number, extract_special_episode_number, is_collection_title
from ..rules.media_catalog import MEDIA_ID_OFFSET
from ..rules.resources import matching_episode_source as matching_episode_source
from ..rules.resources import require_resource_episode as require_resource_episode
from ..rules.resources import resource_episode as resource_episode
from ..rules.resources import target_episode_list as target_episode_list
from ..rules.sources import (
    filter_matches_title,
    magnet_from_source,
    mikan_rss_ids,
    qb_media_is_processing_or_failed,
    source_quality_score,
    torrent_hash_from_url,
)
from ..rules.torrent_deletion import (
    has_unstable_paths,
    other_tasks_may_use_path,
    qb_media_path,
    qb_progress,
    same_torrent_in,
    sole_video_path,
)
from ..rules.torrent_metadata import (
    index_qb_tasks,
    inspect_magnet_source,
    lookup_qb_task,
    verify_magnet_source,
    verify_torrent_source,
)
from ..subscriptions.browse import validate_subgroup_id
from ..subscriptions.service import sanitize_filters
from .execution_ports import DownloadClock, DownloadQB, DownloadReadModel, DownloadRSS, Refresh
from .torrent_choices import (
    EpisodeTorrentFiles,
    confirm_torrent_choices,
    existing_task_file_token,
    inspect_episode_torrent,
    inspect_existing_episode_torrent,
    video_priority_rows,
)

_T = TypeVar("_T")
_PREVIEW_RSS_CACHE_TTL = 120.0
_PREVIEW_RSS_CACHE_MAX = 64
LOG = logging.getLogger("uvicorn.error.downloads")


def _qb_add_rejected(response: Any) -> bool:
    """qB returns HTTP 200 + "Fails." for rejected/duplicate /torrents/add."""
    return "fail" in str(response or "").strip().lower()


class SystemDownloadClock:
    def time(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()


def _item_subject_id(item: dict[str, Any]) -> int | None:
    bangumi_tv = item.get("bangumi_tv")
    if not isinstance(bangumi_tv, dict):
        return None
    subject = bangumi_tv.get("subject")
    if isinstance(subject, dict):
        try:
            return int(subject.get("id") or 0) or None
        except (TypeError, ValueError):
            return None
    try:
        return int(bangumi_tv.get("subject_id") or 0) or None
    except (TypeError, ValueError):
        return None


class DownloadExecutionService:
    def __init__(
        self,
        *,
        qb: Callable[[], DownloadQB],
        rss: Callable[[], DownloadRSS],
        read_model: DownloadReadModel,
        detail: Callable[..., dict[str, Any]],
        filters: Callable[[], list[str]],
        history_sources: Callable[[dict[str, Any]], list[dict[str, Any]]],
        record_history: Callable[[dict[str, Any], dict[str, Any], list[dict[str, Any]]], None],
        cached_status: Callable[[], dict[str, Any] | None],
        refresh: Refresh,
        downloader_path: Callable[[], str],
        clock: DownloadClock | None = None,
        execution: ExecutionControl | None = None,
        begin_commit: Callable[[], None] | None = None,
        status_item: Callable[[int], dict[str, Any] | None] | None = None,
        save_paths_match: Callable[[str, str], bool] | None = None,
        record_torrent: Callable[[dict[str, Any], dict[str, Any], int | float, str, str], None] | None = None,
    ) -> None:
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.clock = clock if clock is not None else SystemDownloadClock()
        self._qb, self._rss = qb, rss
        self.read_model = read_model
        self.detail, self.filters = detail, filters
        self.history_sources, self.record_history = history_sources, record_history
        self.cached_status, self.refresh, self.downloader_path = cached_status, refresh, downloader_path
        self._phase = begin_commit if begin_commit is not None else lambda: None
        # 媒体库虚拟条目(1e9+媒体 id)解析端口: 换源/追加源经它把虚拟 id 归到
        # 同一 Bangumi 条目的订阅 id(见 _subscription_id_for_virtual)。
        self.status_item = status_item
        self.save_paths_match = save_paths_match
        self._record_torrent = record_torrent
        self.qb = GuardedDownloadQB(self)
        self.rss = GuardedDownloadRSS(self)
        self._preview_rss_lock = threading.Lock()
        self._preview_rss_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

    def _observe(self, operation: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = operation()
        except Exception:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    def _mutate(self, operation: Callable[[], _T]) -> _T:
        self._observe(self._phase)
        # The phase marks irreversible work. Network I/O must stay outside a job-store commit lock.
        return self._observe(operation)

    def default_rss_filters(self) -> list[str]:
        return self._observe(self.filters)

    def default_downloader_path(self) -> str:
        return self._observe(self.downloader_path)

    def replacement_history_sources(self, ab: dict[str, Any]) -> list[dict[str, Any]]:
        return self._observe(lambda: self.history_sources(ab))

    def record_replacement_history(
        self, ab: dict[str, Any], group: dict[str, Any], submitted: list[dict[str, Any]]
    ) -> None:
        self._observe(lambda: self.record_history(ab, group, submitted))

    def record_submitted_torrent(
        self,
        ab: dict[str, Any],
        source: dict[str, Any],
        episode: int | float,
        info_hash: str | None,
        save_path: str,
    ) -> None:
        normalized = str(info_hash or "").lower().strip()
        if not normalized or self._record_torrent is None:
            return
        try:
            self._observe(lambda: self._record_torrent(ab, source, episode, normalized, save_path))  # type: ignore[misc]
        except InterruptedError:
            raise
        except Exception:
            LOG.warning(
                "failed to persist subscription_torrent ownership bangumi=%s ep=%s hash=%s",
                ab.get("id"),
                episode,
                normalized[:12],
                exc_info=True,
            )

    def start_background_refresh(self, *, force_refresh: bool = False) -> Any:
        return self._observe(lambda: self.refresh(force_refresh=force_refresh))

    def ab_bangumi_row(self, bangumi_id: int) -> dict[str, Any]:
        rows = self._observe(lambda: self.read_model.bangumi_by_id(int(bangumi_id)))
        if rows:
            return rows[0]
        # 媒体库虚拟条目(1e9+媒体 id)没有订阅行: 经快照里同一 Bangumi 条目的
        # 订阅侧条目解析出订阅 id, 让云端换源/追加源对媒体条目可用。
        resolved = self._subscription_id_for_virtual(int(bangumi_id))
        if resolved is not None:
            rows = self._observe(lambda: self.read_model.bangumi_by_id(resolved))
            if rows:
                return rows[0]
        if bangumi_id >= MEDIA_ID_OFFSET:
            raise ValueError(
                "找不到对应订阅番剧（该媒体条目未关联已订阅的 Bangumi 条目，暂无法云端换源）"
            )
        raise ValueError(f"找不到对应订阅番剧（id={bangumi_id}）")

    def _subscription_id_for_virtual(self, bangumi_id: int) -> int | None:
        if bangumi_id < MEDIA_ID_OFFSET:
            return None
        snapshot = self._observe(self.cached_status) or {}
        items = [it for it in (snapshot.get("items") or []) if isinstance(it, dict)]
        # 虚拟条目本体走 media 库解析(持久化快照里只有订阅侧条目)。
        virtual = None
        status_item = self.status_item
        if callable(status_item):
            virtual = self._observe(lambda: status_item(bangumi_id))
        if virtual is None:
            virtual = next((it for it in items if isinstance(it, dict) and int(it.get("id") or 0) == bangumi_id), None)
        if virtual is None:
            return None
        subject = _item_subject_id(virtual)
        if subject is None:
            return None
        for item in items:
            if int(item.get("id") or 0) >= MEDIA_ID_OFFSET:
                continue
            if _item_subject_id(item) == subject:
                return int(item.get("id") or 0)
        return None

    def _preview_feed_items(
        self, rss_url: str, *, use_cache: bool
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        now = self.clock.monotonic()
        if use_cache:
            with self._preview_rss_lock:
                cached = self._preview_rss_cache.get(rss_url)
                if cached is not None and now - cached[0] <= _PREVIEW_RSS_CACHE_TTL:
                    return ([dict(item) for item in cached[1]], {"stale": False, "error": None, "cached": True})
        items = self.rss.feed_items(rss_url, force_refresh=True, purpose="mikan")
        status_fn = getattr(self.rss, "last_feed_status", None)
        rss_status = status_fn(rss_url) if callable(status_fn) else None
        if not (isinstance(rss_status, dict) and rss_status.get("stale")):
            snapshot = [dict(item) for item in items]
            with self._preview_rss_lock:
                self._preview_rss_cache[rss_url] = (self.clock.monotonic(), snapshot)
                while len(self._preview_rss_cache) > _PREVIEW_RSS_CACHE_MAX:
                    self._preview_rss_cache.pop(next(iter(self._preview_rss_cache)))
        return (items, rss_status if isinstance(rss_status, dict) else None)

    def replacement_context(
        self, bangumi_id: int, *, force_refresh: bool = False
    ) -> tuple[dict[str, Any], int, int | None, dict[str, Any]]:
        ab = self.ab_bangumi_row(bangumi_id)
        mikan_id, current_subgroup_id = mikan_rss_ids(ab.get("rss_link"))
        if not mikan_id:
            raise ValueError("当前番剧 RSS 不是可识别的 Mikan 番剧 RSS")
        detail = self._observe(lambda: self.detail(mikan_id, force_refresh=force_refresh))
        return (ab, mikan_id, current_subgroup_id, detail)

    def replacement_options_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        bangumi_id = int(payload.get("bangumi_id") or 0)
        scope = payload.get("scope") or "single"
        episodes = target_episode_list(payload.get("episodes"), payload.get("episode"))
        force_refresh = bool(payload.get("force_refresh"))
        ab, mikan_id, current_subgroup_id, detail = self.replacement_context(
            bangumi_id, force_refresh=force_refresh
        )
        groups = []
        for group in detail.get("groups") or []:
            entry = dict(group)
            entry["current"] = current_subgroup_id is not None and int(group.get("id") or 0) == current_subgroup_id
            groups.append(entry)
        return {
            "ok": True,
            "bangumi_id": int(ab["id"]),
            "title": ab.get("official_title") or detail.get("title"),
            "raw_title": ab.get("title_raw"),
            "save_path": ab.get("save_path"),
            "scope": scope,
            "episodes": episodes,
            "mikan": {
                "id": mikan_id,
                "title": detail.get("title"),
                "cover": detail.get("cover"),
                "bangumi": detail.get("bangumi"),
            },
            "current_subgroup_id": current_subgroup_id,
            "groups": groups,
            "default_filters": self.default_rss_filters(),
            **({"stale_error": detail.get("stale_error")} if detail.get("stale_error") else {}),
        }

    def replacement_sources(
        self,
        ab: dict[str, Any],
        group: dict[str, Any],
        episodes: list[int | float],
        filters: list[str],
        total_episodes: int | None = None,
        episode_kind: str | None = None,
        use_preview_cache: bool = False,
    ) -> tuple[dict[int | float, dict[str, Any]], dict[str, Any]]:
        wanted = set(episodes)
        matched: dict[int | float, dict[str, Any]] = {}
        skipped_by_filter: list[dict[str, Any]] = []
        ignored: list[dict[str, Any]] = []
        items, rss_status = self._preview_feed_items(group["rss_url"], use_cache=use_preview_cache)
        inferred_single_release = None
        if int(total_episodes or 0) == 1 and wanted == {1}:
            eligible_unnumbered = []
            for item in items:
                name = item.get("name") or ""
                if resource_episode(item.get("episode")) is not None or item.get("is_collection"):
                    continue
                if any(filter_matches_title(name, text) for text in filters):
                    continue
                if item.get("url") or item.get("magnet"):
                    eligible_unnumbered.append(item)
            if len(eligible_unnumbered) == 1:
                inferred_single_release = eligible_unnumbered[0]
        from .backfill_guard import source_allowed

        for item in items:
            if not source_allowed(item):
                continue
            if episode_kind is not None and str(item.get("episode_kind") or "tv") != episode_kind:
                continue
            ep = resource_episode(item.get("episode"))
            inferred_episode = item is inferred_single_release
            if inferred_episode:
                ep = 1
            if ep not in wanted:
                continue
            name = item.get("name") or ""
            if item.get("is_collection"):
                ignored.append({"episode": ep, "name": name, "reason": "合集种子未绑定到单集"})
                continue
            hit = next((text for text in filters if filter_matches_title(name, text)), None)
            if hit:
                skipped_by_filter.append({"episode": ep, "name": name, "filter": hit})
                continue
            if not item.get("url") and (not item.get("magnet")):
                ignored.append({"episode": ep, "name": name, "reason": "没有可提交链接"})
                continue
            source = dict(item)
            if inferred_episode:
                source["episode"] = 1
                source["episode_label"] = "1"
                source["episode_inferred_from_single_release"] = True
            source["bangumi_id"] = int(ab["id"])
            source["rss_link"] = group["rss_url"]
            source["group_id"] = int(group["id"])
            source["group_name"] = group.get("name")
            existing = matched.get(ep)
            if existing is None or (
                str(existing.get("episode_kind") or "tv") == str(source.get("episode_kind") or "tv")
                and source_quality_score(source) > source_quality_score(existing)
            ):
                matched[ep] = source
        debug = {
            "rss_count": len(items),
            "single_release_inferred": bool(inferred_single_release),
            "skipped_by_filter": skipped_by_filter[:20],
            "ignored": ignored[:20],
            "rss_stale": bool(rss_status and rss_status.get("stale")),
            "rss_error": rss_status.get("error") if (rss_status and rss_status.get("stale")) else None,
            "rss_host": rss_status.get("host") if rss_status else None,
        }
        return (matched, debug)

    def qb_save_paths_match(self, actual: object, expected: str) -> bool:
        current, target = qb_media_path(actual), qb_media_path(expected)
        if current is None or target is None:
            return False
        match = self.save_paths_match
        return current == target or (match is not None and self._observe(lambda: match(str(current), str(target))))

    def _require_qb_task_path(self, item: dict[str, Any], save_path: str) -> None:
        if self.qb_save_paths_match(item.get("save_path"), save_path):
            return
        if qb_media_path(item.get("save_path")) is None:
            raise ValueError("qB 未报告可确认的保存目录，请先核对任务归属")
        raise ValueError("同一个种子已在另一个保存目录中，请先核对 qB 任务归属")

    def _qb_task_by_hash(self, info_hash: str) -> dict[str, Any] | None:
        return lookup_qb_task(index_qb_tasks(self.qb.torrents()), info_hash)

    def _qb_task_at_path(self, info_hash: str | None, save_path: str) -> dict[str, Any] | None:
        item = self._qb_task_by_hash(info_hash) if info_hash else None
        if item is not None and self.qb_save_paths_match(item.get("save_path"), save_path):
            return item
        return None

    def _fetch_verified_torrent(self, source_url: str, info_hash: str | None) -> tuple[bytes, str, str]:
        self.execution.checkpoint()
        data = self.rss.fetch_bytes(source_url, purpose=self.rss.registered_purpose(source_url))
        digest = verify_torrent_source(data, info_hash, torrent_hash_from_url(source_url)).qb_id
        name = Path(urllib.parse.urlparse(source_url).path).name or f"{digest}.torrent"
        return data, name, digest

    def _submit_verified_torrent(
        self, torrent: tuple[bytes, str, str], info_hash: str | None, save_path: str,
    ) -> dict[str, Any]:
        data, name, digest = torrent
        result: dict[str, Any] = {"submit_source_type": "torrent"}
        if digest != info_hash:
            result["hash"] = digest
        if _qb_add_rejected(self.qb.add_torrent_bytes(data, name, save_path)):
            if self._qb_task_at_path(digest, save_path) is None:
                raise ValueError("qB 拒绝了该种子任务（可能参数无效或保存路径不可用）")
            result.update(submit_source_type="existing", add_rejected_duplicate=True)
        return result

    def retry_or_submit_download(
        self, *, source_url: str | None, magnet: str | None, title: str | None,
        info_hash: str | None, save_path: str,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        replacement: tuple[bytes, str, str] | None = None

        def verify_replacement() -> None:
            nonlocal replacement
            if source_url:
                replacement = self._fetch_verified_torrent(source_url, info_hash)
            elif magnet:
                verify_magnet_source(magnet, info_hash)
            else:
                raise ValueError("找不到可重新添加的种子来源")

        existing = self.prepare_existing_qb_retry(info_hash, save_path, before_remove=verify_replacement)
        if existing.get("reused"):
            return existing, {}
        if replacement is not None:
            return existing, self._submit_verified_torrent(replacement, info_hash, save_path)
        return existing, self.add_download_source_to_qb(
            source_url=source_url, magnet=magnet, title=title, info_hash=info_hash, save_path=save_path,
        )

    def add_download_source_to_qb(
        self, *, source_url: str | None, magnet: str | None, title: str | None, info_hash: str | None, save_path: str
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if magnet:
            try:
                verified = inspect_magnet_source(magnet, info_hash, torrent_hash_from_url(source_url))
                actual_hash = verified.qb_id
                response = self.qb.add_url(verified.url, save_path)
                if _qb_add_rejected(response):
                    if self._qb_task_at_path(actual_hash, save_path) is not None:
                        if actual_hash != info_hash:
                            result["hash"] = actual_hash
                        result["submit_source_type"] = "existing"
                        result["add_rejected_duplicate"] = True
                        return result
                    if not source_url:
                        raise ValueError("qB 拒绝了该磁力任务（可能参数无效或保存路径不可用）")
                    result["magnet_submit_warning"] = "qB 拒绝了该磁力任务，改用种子文件重试"
                else:
                    if actual_hash != info_hash:
                        result["hash"] = actual_hash
                    result["submit_source_type"] = "magnet"
                    return result
            except InterruptedError:
                raise
            except Exception as exc:
                self.execution.checkpoint()
                if not source_url:
                    raise
                result["magnet_submit_warning"] = f"{type(exc).__name__}: {exc}"
        if source_url:
            result.update(self._submit_verified_torrent(
                self._fetch_verified_torrent(source_url, info_hash), info_hash, save_path,
            ))
            return result
        raise ValueError(f"no qB submit source for {title or info_hash or 'torrent'}")

    def wait_for_qb_hash(self, info_hash: str | None, timeout: float = 5.0) -> dict[str, Any] | None:
        if not info_hash:
            return None
        deadline = self.clock.time() + max(timeout, 0.1)
        while self.clock.time() < deadline:
            self.execution.checkpoint()
            item = self._qb_task_by_hash(info_hash)
            if item is not None:
                return item
            self.execution.wait(0.35)
        return None

    def confirm_qb_submission(
        self, info_hash: str, save_path: str, *, timeout: float = 5.0
    ) -> dict[str, Any] | None:
        item = self.wait_for_qb_hash(info_hash, timeout=timeout)
        if item is not None:
            self._require_qb_task_path(item, save_path)
        return item

    def finalize_qb_download(
        self, info_hash: str | None, save_path: str, *, force_start: bool = False, wait_timeout: float = 5.0
    ) -> dict[str, Any]:
        if not info_hash:
            return {}
        result: dict[str, Any] = {}
        item = self.confirm_qb_submission(info_hash, save_path, timeout=wait_timeout)
        if item is None:
            result["finalize_warning"] = "qB task was not visible before timeout"
            return result
        qb_id = str(item["hash"]).lower()
        if qb_id != info_hash:
            result["hash"] = qb_id
        try:
            self.qb.resume(qb_id)
            if force_start:
                self.qb.force_start(qb_id, True)
            self.qb.reannounce(qb_id)
        except InterruptedError:
            raise
        except Exception as exc:
            self.execution.checkpoint()
            result["resume_warning"] = f"{type(exc).__name__}: {exc}"
        return result

    def fallback_metadata_download_with_torrent(
        self, *, source_url: str | None, title: str | None, info_hash: str | None, save_path: str
    ) -> dict[str, Any]:
        if not source_url or not info_hash:
            return {}
        item = self.wait_for_qb_hash(info_hash, timeout=2.5)
        if item is not None:
            try:
                self._require_qb_task_path(item, save_path)
            except ValueError as exc:
                return {"metadata_fallback_warning": str(exc)}
        state = str((item or {}).get("state") or "")
        size = int((item or {}).get("total_size") or (item or {}).get("size") or 0)
        try:
            progress = float((item or {}).get("progress") or 0.0)
        except (TypeError, ValueError):
            progress = 0.0
        # 校验/整理中的任务不是「元数据卡死」: 再补一个 .torrent 任务只会
        # 重复添加, 并让换源请求多等一次 finalize。原样等待 qB 完成准备。
        if item is not None and (
            state.lower() in {"checkingresumedata", "checkingdl", "allocating", "moving", "queueddl"}
            or 0 < progress < 0.999
        ):
            return {}
        # qB WebAPI 状态串是小写 "metaDL"(见 projection ACTIVE_QB_STATES);
        # 大小写敏感比较恒 False, 元数据阶段卡死检测曾是死代码。
        if item is not None and "metadl" not in state.lower() and (size > 0):
            return {}
        result: dict[str, Any] = {}
        try:
            self.execution.checkpoint()
            torrent_bytes = self.rss.fetch_bytes(source_url, purpose=self.rss.registered_purpose(source_url))
            metadata = verify_torrent_source(torrent_bytes, info_hash, torrent_hash_from_url(source_url))
            actual_hash = metadata.qb_id
            torrent_name = Path(urllib.parse.urlparse(source_url).path).name or f"{actual_hash}.torrent"
            current = self._qb_task_by_hash(info_hash)
            if current is not None:
                self._require_qb_task_path(current, save_path)
            if actual_hash != info_hash:
                canonical = self._qb_task_by_hash(actual_hash)
                if canonical is not None:
                    self._require_qb_task_path(canonical, save_path)
                elif current is not None:
                    actual_hash = str(current["hash"]).lower()
            response = self.qb.add_torrent_bytes(torrent_bytes, torrent_name, save_path)
            if _qb_add_rejected(response) and self._qb_task_at_path(actual_hash, save_path) is None:
                raise ValueError("qB 拒绝了元数据补种的种子任务（可能参数无效或保存路径不可用）")
            result["metadata_fallback_source_type"] = "torrent"
            result["metadata_fallback_used"] = True
            result.update(self.finalize_qb_download(actual_hash, save_path, force_start=True))
            if actual_hash != info_hash and not result.get("finalize_warning"):
                result.setdefault("hash", actual_hash)
        except InterruptedError:
            raise
        except Exception as exc:
            self.execution.checkpoint()
            result["metadata_fallback_warning"] = f"{type(exc).__name__}: {exc}"
        return result

    def schedule_metadata_fallback(
        self, *, source_url: str | None, title: str | None, info_hash: str | None, save_path: str
    ) -> None:
        """Best-effort metadata fallback outside the user-facing submit request.

        No request/job context is copied: the caller's execution may be
        revoked as soon as the HTTP response (or job step) ends.
        """
        if not source_url or not info_hash:
            return

        def run() -> None:
            try:
                # 快速返回可能没等到 qB 列出新任务; 后台补一次 force_start,
                # 否则任务可能排在全局限速队列后面, 用户仍看不到开始下载。
                self.finalize_qb_download(info_hash, save_path, force_start=True)
                self.fallback_metadata_download_with_torrent(
                    source_url=source_url, title=title, info_hash=info_hash, save_path=save_path
                )
            except InterruptedError:
                return
            except Exception:
                LOG.warning(
                    "deferred metadata fallback failed hash=%s", info_hash, exc_info=True
                )

        threading.Thread(target=run, daemon=True, name="qb-metadata-fallback").start()

    def _check_initial_relocation_ownership(
        self, task: dict[str, Any], inventory: list[dict[str, Any]], expected: str,
    ) -> None:
        content = qb_media_path(task.get("content_path"))
        state = str(task.get("state") or "").lower()
        if content is None:
            if task.get("content_path") or state not in {"metadl", "forcedmetadl"} or task.get("downloaded") != 0:
                raise ValueError("qB 未报告可确认的媒体路径，已停止迁移")
        else:
            save = qb_media_path(task.get("save_path"))
            if save is None or save not in content.parents:
                raise ValueError("qB 媒体路径不在默认保存目录，已停止迁移")
            if other_tasks_may_use_path(content, task, inventory):
                raise ValueError("其他 qB 任务可能共用此文件，已停止迁移")

        aliases = index_qb_tasks([task])
        rows = self._observe(self.read_model.torrent_items)
        for row in rows:
            if torrent_row_hash(row) not in aliases:
                continue
            identifier = row.get("bangumi_id")
            if type(identifier) is not int:
                raise ValueError("现有种子登记没有可确认的订阅，已停止迁移")
            owners = self._observe(partial(self.read_model.bangumi_by_id, identifier))
            if len(owners) != 1 or not self.qb_save_paths_match(owners[0].get("save_path"), expected):
                raise ValueError("现有种子登记属于其他目录，已停止迁移")

    def _relocation_arrived(self, task: dict[str, Any], expected: str, *, had_content: bool) -> bool:
        state = str(task.get("state") or "").lower()
        if not state or has_unstable_paths(task) or not self.qb_save_paths_match(task.get("save_path"), expected):
            return False
        if state in {"error", "missingfiles", "unknown"}:
            raise ValueError("qB 迁移后的任务状态异常")
        actual_save = qb_media_path(task.get("save_path"))
        raw_content = task.get("content_path")
        if not raw_content:
            return not had_content
        content = qb_media_path(raw_content)
        return actual_save is not None and content is not None and content.is_relative_to(actual_save)

    def _wait_for_initial_relocation(
        self, task: dict[str, Any], source: str, expected: str,
    ) -> dict[str, Any]:
        torrent_id = str(task["hash"]).lower()
        deadline = self.clock.monotonic() + 5.0
        while self.clock.monotonic() < deadline:
            current = self._qb_task_by_hash(torrent_id)
            if current is None or any(current.get(key) != task.get(key) for key in ("hash", "added_on")):
                raise ValueError("qB 原任务已变化，已停止迁移后的操作")
            if self._relocation_arrived(current, expected, had_content=bool(task.get("content_path"))):
                return current
            reported = current.get("save_path")
            if reported and not (
                self.qb_save_paths_match(reported, source) or self.qb_save_paths_match(reported, expected)
            ):
                raise ValueError("qB 任务出现在其他保存目录，已停止迁移后的操作")
            self.execution.wait(0.35)
        raise RuntimeError("qB 尚未确认迁移完成，请刷新下载状态")

    def ensure_initial_downloads(
        self, sources: list[dict[str, Any]], save_path: str, dry_run: bool = False
    ) -> dict[str, Any]:
        if not save_path:
            raise ValueError("missing subscription save_path")
        unique_sources: dict[tuple[str, int | float], dict[str, Any]] = {}
        for source in sources:
            self.execution.checkpoint()
            self.execution.checkpoint()
            episode = resource_episode(source.get("episode"))
            if episode is None or episode <= 0:
                continue
            episode_kind = "sp" if source.get("episode_kind") == "sp" else "tv"
            key = (episode_kind, episode)
            current = unique_sources.get(key)
            if current is None or source_quality_score(source) > source_quality_score(current):
                unique_sources[key] = source
        ordered = [
            unique_sources[key] for key in sorted(unique_sources, key=lambda value: (value[0] == "sp", value[1]))
        ]
        result: dict[str, Any] = {
            "ok": True,
            "dry_run": dry_run,
            "save_path": save_path,
            "submitted": [],
            "errors": [],
            "deduped_source_count": max(len(sources) - len(ordered), 0),
        }
        self.execution.checkpoint()
        torrents: list[dict[str, Any]] = [] if dry_run else self.qb.torrents()
        observed_tasks = list(torrents)
        qb_by_hash = index_qb_tasks(observed_tasks)
        priority_hashes: list[str] = []
        relocated_tasks: dict[str, dict[str, Any]] = {}
        for source in ordered:
            self.execution.checkpoint()
            self.execution.checkpoint()
            info_hash = (source.get("hash") or torrent_hash_from_url(source.get("url")) or "").lower().strip() or None
            magnet = source.get("magnet") or magnet_from_source(source.get("name"), source.get("url"), info_hash)
            submit_source = source.get("url") or magnet
            entry: dict[str, Any] = {
                "episode": resource_episode(source.get("episode")),
                "episode_kind": "sp" if source.get("episode_kind") == "sp" else "tv",
                "hash": info_hash,
                "title": source.get("name"),
                "url": source.get("url"),
                "magnet": magnet,
                "group_id": source.get("group_id"),
                "group_name": source.get("group_name"),
            }
            if not submit_source:
                entry["error"] = "no submit source"
                result["errors"].append(entry)
                continue
            if dry_run:
                entry["dry_run"] = True
                result["submitted"].append(entry)
                continue
            episode_existing = [
                qb
                for qb in torrents
                if resource_episode(entry.get("episode")) is not None
                and qb_episode_number(qb) == resource_episode(entry.get("episode"))
                and (
                    (entry["episode_kind"] == "sp" and extract_special_episode_number(qb.get("name")) is not None)
                    or (entry["episode_kind"] == "tv" and extract_special_episode_number(qb.get("name")) is None)
                )
                and self.qb_save_paths_match(qb.get("save_path"), save_path)
            ]
            try:
                existing = lookup_qb_task(qb_by_hash, info_hash) if info_hash else None
            except ValueError as exc:
                entry["error"] = str(exc)
                result["errors"].append(entry)
                continue
            if episode_existing and (
                existing is None or not any(qb.get("hash") == existing.get("hash") for qb in episode_existing)
            ):
                best_existing = max(
                    episode_existing,
                    key=lambda qb: (
                        float(qb.get("progress") or 0),
                        source_quality_score({"name": qb.get("name") or ""}),
                        int(qb.get("size") or 0),
                    ),
                )
                best_hash = (best_existing.get("hash") or "").lower()
                entry["episode_already_in_qb"] = True
                entry["existing_hash"] = best_hash
                entry["existing_title"] = best_existing.get("name")
                entry["skipped_duplicate_episode"] = True
                if best_hash:
                    try:
                        self.qb.resume(best_hash)
                        self.qb.reannounce(best_hash)
                        priority_hashes.append(best_hash)
                        entry["resumed"] = True
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        self.execution.checkpoint()
                        entry["resume_warning"] = f"{type(exc).__name__}: {exc}"
                result["submitted"].append(entry)
                continue
            if existing:
                info_hash = str(existing["hash"]).lower()
                entry["hash"] = info_hash
                entry["already_in_qb"] = True
                entry["qb_state"] = existing.get("state")
                existing_save = str(existing.get("save_path") or "").rstrip("/")
                target_save = str(save_path or "").rstrip("/")
                if self.qb_save_paths_match(existing.get("save_path"), save_path):
                    try:
                        if info_hash:
                            self.qb.resume(info_hash)
                            self.qb.reannounce(info_hash)
                            priority_hashes.append(info_hash)
                            entry["resumed"] = True
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        self.execution.checkpoint()
                        entry["resume_warning"] = f"{type(exc).__name__}: {exc}"
                else:
                    self.execution.checkpoint()
                    root_save = self.default_downloader_path().rstrip("/")
                    root_path = qb_media_path(root_save)
                    target_path = qb_media_path(target_save)
                    if info_hash and existing_save == root_save and root_path and target_path and root_path in target_path.parents:
                        try:
                            inventory = self.qb.torrents()
                            before_move = lookup_qb_task(index_qb_tasks(inventory), info_hash)
                            if (
                                before_move is None or same_torrent_in(existing, [before_move]) is None
                                or not self.qb_save_paths_match(before_move.get("save_path"), root_save)
                            ):
                                raise ValueError("qB 任务或默认保存目录已变化，已停止迁移")
                            added_on = before_move.get("added_on")
                            if type(added_on) is not int or added_on <= 0 or has_unstable_paths(before_move):
                                raise ValueError("qB 任务身份或状态暂无法确认，已停止迁移")
                            self._check_initial_relocation_ownership(before_move, inventory, save_path)
                            entry["relocation_pending"] = True
                            self.qb.set_location(info_hash, save_path)
                            moved = self._wait_for_initial_relocation(before_move, root_save, save_path)
                            entry.pop("relocation_pending")
                            entry["relocated_from_root"] = True
                            entry["previous_save_path"] = existing_save
                            self.qb.resume(info_hash)
                            self.qb.reannounce(info_hash)
                            priority_hashes.append(info_hash)
                            relocated_tasks[info_hash] = moved
                        except InterruptedError:
                            raise
                        except Exception as exc:
                            self.execution.checkpoint()
                            if entry.get("relocated_from_root"):
                                entry["resume_warning"] = f"{type(exc).__name__}: {exc}"
                            else:
                                if not entry.get("relocation_pending"):
                                    entry["location_unchanged"] = True
                                entry["relocate_warning"] = f"{type(exc).__name__}: {exc}"
                    else:
                        entry["location_unchanged"] = True
                        entry["warning"] = "same hash already exists in qB at another save_path; left untouched"
                result["submitted"].append(entry)
                continue
            try:
                self.execution.checkpoint()
                entry.update(
                    self.add_download_source_to_qb(
                        source_url=source.get("url"),
                        magnet=magnet,
                        title=source.get("name"),
                        info_hash=info_hash,
                        save_path=save_path,
                    )
                )
                entry["already_in_qb"] = False
                info_hash = entry.get("hash")
                if info_hash:
                    self.execution.checkpoint()
                    qb_item = self.wait_for_qb_hash(info_hash, timeout=4.0)
                    if qb_item is not None:
                        self._require_qb_task_path(qb_item, save_path)
                        observed_tasks.append(qb_item)
                        qb_by_hash = index_qb_tasks(observed_tasks)
                        entry.update(self.finalize_qb_download(info_hash, save_path))
                        if not entry.get("finalize_warning"):
                            priority_hashes.append(entry.get("hash", info_hash))
                result["submitted"].append(entry)
            except InterruptedError:
                raise
            except Exception as exc:
                self.execution.checkpoint()
                entry["error"] = f"{type(exc).__name__}: {exc}"
                result["errors"].append(entry)
        for info_hash in reversed(priority_hashes):
            self.execution.checkpoint()
            self.execution.checkpoint()
            try:
                confirmed_move = relocated_tasks.get(info_hash)
                if confirmed_move is not None:
                    observed = self._qb_task_by_hash(info_hash)
                    if (
                        observed is None or same_torrent_in(confirmed_move, [observed]) is None
                        or not self._relocation_arrived(observed, save_path, had_content=bool(confirmed_move.get("content_path")))
                    ):
                        continue
                self.qb.top_priority(info_hash)
            except InterruptedError:
                raise
            except Exception:
                self.execution.checkpoint()
                pass
        pending_moves = sum(bool(entry.get("relocation_pending")) for entry in result["submitted"])
        if pending_moves:
            result["relocation_pending_count"] = pending_moves
        result["submitted_count"] = len(result["submitted"]) - pending_moves
        result["error_count"] = len(result["errors"])
        return result

    def _owned_subscription_hashes(self, bangumi_id: int) -> set[str]:
        try:
            rows = self._observe(self.read_model.torrent_items)
        except InterruptedError:
            raise
        except Exception:
            LOG.warning("could not verify subscription ownership for replacement cleanup id=%s", bangumi_id, exc_info=True)
            return set()
        owners: dict[str, set[int | None]] = {}
        for row in rows:
            info_hash = torrent_row_hash(row)
            if info_hash is None:
                continue
            try:
                value = row.get("bangumi_id")
                owner = int(value) if isinstance(value, (int, str)) and not isinstance(value, bool) else None
            except ValueError:
                owner = None
            owners.setdefault(info_hash, set()).add(owner)
        return {info_hash for info_hash, values in owners.items() if values == {bangumi_id}}

    def delete_superseded_episode_tasks(
        self, save_path: str, episode: int | float, keep_hash: str | None, *,
        episode_kind: str = "tv", prior_tasks: list[dict[str, Any]] | None = None,
        bangumi_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """换源后清理被替换的旧 qB 任务(含残留文件)。

        只删「订阅归属明确 + 精确保存目录 + 同集号 + 同 SP/TV 类型 + 单文件 + 未完成」的旧任务;
        合集/多文件任务绝不带 deleteFiles 删除——合集标题可能被 extract_episode_number
        读出末集号(如 01-12 -> 12), 旧逻辑会把整包已落盘文件一起清掉。
        """
        target_episode = resource_episode(episode)
        target_path = qb_media_path(save_path)
        keep = (keep_hash or "").lower()
        if target_path is None or target_episode is None or not keep or bangumi_id is None:
            return []
        owned_hashes = self._owned_subscription_hashes(bangumi_id)
        if not owned_hashes:
            return []
        target_kind = "sp" if str(episode_kind or "tv").lower() == "sp" else "tv"
        inventory = self.qb.torrents()
        replacement = next((task for task in inventory if str(task.get("hash") or "").lower() == keep), None)
        if (
            replacement is None
            or qb_media_path(replacement.get("save_path")) != target_path
            or qb_media_path(replacement.get("content_path")) is None
            or str(replacement.get("state") or "").lower() in {"error", "missingfiles", "unknown"}
            or has_unstable_paths(replacement)
        ):
            return []
        prior_by_hash = (
            {str(task.get("hash") or "").lower(): task for task in prior_tasks}
            if prior_tasks is not None else None
        )
        deleted: list[dict[str, Any]] = []
        for item in inventory:
            self.execution.checkpoint()
            if qb_media_path(item.get("save_path")) != target_path:
                continue
            info_hash = str(item.get("hash") or "").lower()
            if info_hash not in owned_hashes or info_hash == keep:
                continue
            if prior_by_hash is not None:
                prior = prior_by_hash.get(info_hash)
                if prior is None or same_torrent_in(item, [prior]) is None:
                    continue
            name = str(item.get("name") or "")
            if is_collection_title(name):
                continue
            special_ep = extract_special_episode_number(name)
            item_kind = "sp" if special_ep is not None else "tv"
            if item_kind != target_kind:
                continue
            item_ep = special_ep if target_kind == "sp" else extract_episode_number(name)
            if resource_episode(item_ep) != target_episode:
                continue
            progress = qb_progress(item)
            if progress is None or progress >= 0.999:
                continue
            if has_unstable_paths(item):
                continue
            try:
                content_path = sole_video_path(item, self.qb.torrent_files(info_hash))
                if content_path is None or other_tasks_may_use_path(content_path, item, inventory):
                    continue
                if info_hash not in self._owned_subscription_hashes(bangumi_id):
                    continue
                fresh_inventory = self.qb.torrents()
            except InterruptedError:
                raise
            except Exception:
                self.execution.checkpoint()
                continue
            current = same_torrent_in(item, fresh_inventory)
            current_replacement = same_torrent_in(replacement, fresh_inventory)
            if current is None or current_replacement is None or has_unstable_paths(current):
                continue
            if (
                has_unstable_paths(current_replacement)
                or str(current_replacement.get("state") or "").lower() in {"error", "missingfiles", "unknown"}
            ):
                continue
            current_progress = qb_progress(current)
            if current_progress is None or current_progress >= 0.999 or other_tasks_may_use_path(content_path, current, fresh_inventory):
                continue
            entry: dict[str, Any] = {"hash": info_hash, "name": item.get("name")}
            try:
                self.qb.delete(info_hash, delete_files=True)
            except InterruptedError:
                raise
            except Exception as exc:
                self.execution.checkpoint()
                entry["error"] = f"{type(exc).__name__}: {exc}"
            deleted.append(entry)
        return deleted

    def submit_replacement_source(
        self,
        source: dict[str, Any],
        save_path: str,
        dry_run: bool,
        *,
        delete_superseded: bool = True,
        fast_return: bool = False,
        file_choice: tuple[EpisodeTorrentFiles, str] | None = None,
    ) -> dict[str, Any]:
        info_hash = (source.get("hash") or "").lower().strip() or None
        magnet = source.get("magnet") or magnet_from_source(source.get("name"), source.get("url"), info_hash)
        submit_source = source.get("url") or magnet
        if not submit_source:
            raise ValueError(f"第 {source.get('episode')} 集没有可提交到 qB 的来源")
        result: dict[str, Any] = {
            "episode": resource_episode(source.get("episode")),
            "hash": info_hash,
            "title": source.get("name"),
            "url": source.get("url"),
            "magnet": magnet,
            "source_type": "replacement_rss",
            "group_id": source.get("group_id"),
            "group_name": source.get("group_name"),
            "save_path": save_path,
        }
        if source.get("episode_kind") == "sp":
            result["episode_kind"] = "sp"
        if dry_run:
            result["dry_run"] = True
            return result
        subject = source.get("bangumi_id")
        bangumi_id = subject if type(subject) is int and subject > 0 else None
        prior_tasks = self.qb.torrents() if delete_superseded and bangumi_id is not None else None
        existing_result: dict[str, Any] = {}
        submit_result: dict[str, Any] = {}
        if file_choice:
            result.update(self._submit_selected_torrent_file(str(source.get("url") or ""), *file_choice, save_path))
        else:
            existing_result, submit_result = self.retry_or_submit_download(
                source_url=source.get("url"), magnet=magnet, title=source.get("name"),
                info_hash=info_hash, save_path=save_path,
            )
        if existing_result.get("reused"):
            info_hash = existing_result.get("hash", info_hash)
            result["hash"] = info_hash
            result["already_in_qb"] = True
            if delete_superseded:
                deleted = self.delete_superseded_episode_tasks(
                    save_path, require_resource_episode(source.get("episode")), info_hash,
                    episode_kind=str(source.get("episode_kind") or "tv"), prior_tasks=prior_tasks,
                    bangumi_id=bangumi_id,
                )
                if deleted:
                    result["deleted_old_tasks"] = deleted
            return result
        result.update(submit_result)
        info_hash = result.get("hash")
        if info_hash and not file_choice:
            result.update(
                self.finalize_qb_download(
                    info_hash,
                    save_path,
                    force_start=True,
                    wait_timeout=1.0 if fast_return else 5.0,
                )
            )
            if fast_return:
                # 快速返回可能没等到任务列出/元数据就绪; 后台补 finalize
                # (force_start) 与必要的 .torrent 补种, 不阻塞用户请求。
                self.schedule_metadata_fallback(
                    source_url=source.get("url"),
                    title=source.get("name"),
                    info_hash=info_hash,
                    save_path=save_path,
                )
            elif result.get("submit_source_type") == "magnet":
                result.update(
                    self.fallback_metadata_download_with_torrent(
                        source_url=source.get("url"),
                        title=source.get("name"),
                        info_hash=info_hash,
                        save_path=save_path,
                    )
                )
        result.setdefault("already_in_qb", False)
        info_hash = result.get("hash")
        if delete_superseded:
            if info_hash:
                deleted = self.delete_superseded_episode_tasks(
                    save_path, require_resource_episode(source.get("episode")), info_hash,
                    episode_kind=str(source.get("episode_kind") or "tv"), prior_tasks=prior_tasks,
                    bangumi_id=bangumi_id,
                )
                if deleted:
                    result["deleted_old_tasks"] = deleted
            else:
                # 另一个提交者也可能同时添加同目录同集号的任务。
                # 缺少来源哈希时无法确认新任务归属。保留所有旧任务。
                result["deleted_old_tasks_skipped"] = "new task hash could not be confirmed"
        return result

    def _submit_selected_torrent_file(
        self, url: str, preview: EpisodeTorrentFiles, selected: str, save_path: str,
    ) -> dict[str, Any]:
        stopped_states = {"pauseddl", "stoppeddl", "pausedup", "stoppedup"}
        digest = preview.existing_task_hash or preview.token
        task = self._qb_task_by_hash(digest)
        reused = task is not None
        if task is None:
            if preview.existing_task_hash:
                raise ValueError("qB 中的种子任务已变化，请重新确认种子文件")
            data, name, actual_digest = self._fetch_verified_torrent(url, digest)
            if actual_digest != digest:
                raise ValueError("换源资源已更新，请重新确认种子文件")
            response = self.qb.add_stopped_torrent_bytes(data, name, save_path)
            task = self.confirm_qb_submission(digest, save_path)
            if task is None:
                message = "qB 拒绝了该种子" if _qb_add_rejected(response) else "qB 尚未返回种子文件列表，请重试"
                raise ValueError(message)
            reused = _qb_add_rejected(response)
            deadline = self.clock.monotonic() + 5
            state = str(task.get("state") or "").lower()
            while not reused and state == "checkingresumedata" and self.clock.monotonic() < deadline:
                self.execution.wait(0.25)
                task = self._qb_task_by_hash(digest)
                if task is None:
                    raise ValueError("qB 任务已变化，请重新检查")
                self._require_qb_task_path(task, save_path)
                state = str(task.get("state") or "").lower()
            if not reused and state not in stopped_states:
                raise ValueError("qB 未确认任务处于暂停状态，请检查下载器后重试")
        self._require_qb_task_path(task, save_path)
        qb_id = str(task["hash"]).lower()
        rows = self.qb.torrent_files(qb_id)
        if preview.existing_task_hash and existing_task_file_token(task, rows) != preview.token:
            raise ValueError("qB 文件列表已变化，请重新确认种子文件")
        chosen, others = video_priority_rows(preview, rows, selected)
        current = same_torrent_in(task, self.qb.torrents())
        if current is None:
            raise ValueError("qB 任务已变化，请重新检查")
        state = str(current.get("state") or "").lower()
        already_downloaded = False
        if reused:
            if qb_media_is_processing_or_failed(state):
                raise ValueError("qB 现有任务正在处理或出现异常，请确认任务状态后重试")
            already_downloaded = qb_progress(chosen) == 1
            if not chosen["priority"] or (not already_downloaded and any(row["priority"] for row in others)):
                raise ValueError("qB 现有任务的文件选择不同，已保留其下载设置")
        else:
            if state not in stopped_states:
                raise ValueError("qB 任务已离开暂停状态，请重新检查")
            if chosen["priority"] == 0:
                self.qb.set_file_priority(qb_id, chosen["index"], 1)
            for row in others:
                if row["priority"]:
                    self.qb.set_file_priority(qb_id, row["index"], 0)
            chosen, others = video_priority_rows(preview, self.qb.torrent_files(qb_id), selected)
            if not chosen["priority"] or any(row["priority"] for row in others):
                raise ValueError("qB 未确认视频文件优先级，已停止提交，请重试")
            current = same_torrent_in(task, self.qb.torrents())
            if current is None or str(current.get("state") or "").lower() not in stopped_states:
                raise ValueError("qB 任务已离开暂停状态，请重新检查")
        resume_existing = reused and not already_downloaded and state.endswith("dl")
        if state in stopped_states and (not reused or resume_existing):
            self.qb.resume(qb_id)
        return {"hash": qb_id, "already_in_qb": reused, "submit_source_type": "torrent",
                "selected_video_path": selected, "qb_selected_video_path": chosen["name"],
                "qb_excluded_video_paths": [row["name"] for row in others if not row["priority"]]}

    def _inspect_replacement_files(
        self, matched: dict[int | float, dict[str, Any]], save_path: str,
    ) -> dict[int | float, EpisodeTorrentFiles]:
        def inspect(episode: int | float) -> EpisodeTorrentFiles:
            source = matched[episode]
            preview = inspect_episode_torrent(
                source, lambda url: self.rss.fetch_bytes(url, purpose=self.rss.registered_purpose(url)),
            )
            if not preview.unavailable:
                return preview
            return self._inspect_existing_replacement_files(source, save_path) or preview

        episodes = sorted(matched)
        if len(episodes) <= 1:
            return {episode: inspect(episode) for episode in episodes}
        with ThreadPoolExecutor(max_workers=min(4, len(episodes))) as pool:
            pending = {episode: pool.submit(copy_context().run, inspect, episode) for episode in episodes}
            return {episode: future.result() for episode, future in pending.items()}

    def _inspect_existing_replacement_files(
        self, source: dict[str, Any], save_path: str,
    ) -> EpisodeTorrentFiles | None:
        url = str(source.get("url") or "")
        digest = str(source.get("hash") or "").strip().lower()
        url_hash = torrent_hash_from_url(url)
        magnet = url if url.lower().startswith("magnet:") else source.get("magnet")
        if magnet:
            digest = verify_magnet_source(magnet, digest, url_hash)
        elif digest and url_hash and digest != url_hash:
            raise ValueError("种子标识与登记来源不一致")
        else:
            digest = torrent_row_hash(source) or ""
        if not digest:
            return None
        try:
            task = self._qb_task_at_path(digest, save_path)
            if task is None:
                return None
            rows = self.qb.torrent_files(task["hash"])
            return inspect_existing_episode_torrent(source, task, rows)
        except InterruptedError:
            raise
        except (OSError, RuntimeError, ValueError):
            LOG.debug("existing qB file preview unavailable", exc_info=True)
            return None

    def replacement_download_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        bangumi_id = int(payload.get("bangumi_id") or 0)
        subgroup_id = validate_subgroup_id(payload.get("subgroup_id"))
        episodes = target_episode_list(payload.get("episodes"), payload.get("episode"))
        dry_run = bool(payload.get("dry_run"))
        # append=True 是「追加源」: 旧任务不动、旧文件不删, 只新增下载任务;
        # 默认换源会清理被替换集的旧任务与残留文件(用户确认的动作)。
        append = bool(payload.get("append"))
        # Web/Android 明确要求交互即时: qB 已接收任务就返回, 元数据补种转后台。
        fast_return = bool(payload.get("fast_return"))
        filters = sanitize_filters(payload.get("filters"), self.default_rss_filters())
        episode_kind = str(payload.get("episode_kind") or "").strip() or None
        ab, mikan_id, current_subgroup_id, detail = self.replacement_context(bangumi_id)
        group = next((g for g in detail.get("groups") or [] if int(g.get("id") or 0) == subgroup_id), None)
        if not group:
            raise ValueError("该番剧详情页没有这个字幕组 RSS")
        save_path = ab.get("save_path")
        if not save_path:
            raise ValueError("找不到对应订阅保存路径")
        matched, debug = self.replacement_sources(
            ab, group, episodes, filters, total_episodes=detail.get("total_episodes"),
            episode_kind=episode_kind,
            use_preview_cache=dry_run and not bool(payload.get("force_refresh")),
        )
        missing = [ep for ep in episodes if ep not in matched]
        inspect_files = dry_run and payload.get("inspect_files") is True
        confirm_files = not dry_run and "torrent_choices" in payload
        manifests = self._inspect_replacement_files(matched, save_path) if inspect_files or confirm_files else {}
        confirmed = confirm_torrent_choices(manifests, payload["torrent_choices"]) if confirm_files else {}
        digests = {ep: manifest.existing_task_hash or manifest.token for ep, manifest in manifests.items()}
        uses = Counter(digests.values())
        if any(path and uses[digests[ep]] > 1 for ep, path in confirmed.items()):
            raise ValueError("同一个种子匹配到了多集，请分开选择或改用单集来源")
        submitted = []
        try:
            for ep in sorted(matched):
                submitted.append(self.submit_replacement_source(
                    matched[ep], save_path, dry_run=dry_run, delete_superseded=not append,
                    fast_return=fast_return and not dry_run,
                    **({"file_choice": (manifests[ep], confirmed[ep])} if confirmed.get(ep) else {}),
                ))
        finally:
            if submitted and not dry_run:
                self.record_replacement_history(ab, group, submitted)
                for entry in submitted:
                    entry_hash = str(entry.get("hash") or "").lower().strip()
                    if entry_hash and entry.get("episode") is not None:
                        self.record_submitted_torrent(ab, entry, entry["episode"], entry_hash, save_path)
                self.start_background_refresh(force_refresh=True)
        if not submitted and (not dry_run):
            raise ValueError("选择的字幕组 RSS 中没有可提交的目标集资源")
        cleanup_results = [result for entry in submitted for result in entry.get("deleted_old_tasks", [])]
        cleanup_failures = sum("error" in result for result in cleanup_results)
        deleted_count = len(cleanup_results) - cleanup_failures
        message = (
            f"预览: 找到 {len(submitted)} 集，可补 {', '.join(str(x['episode']) for x in submitted) or '-'}"
            if dry_run
            else f"已追加 {len(submitted)} 集新下载任务（旧任务保持不变）"
            if append
            else f"已提交 {len(submitted)} 集补源到 qB"
            + (f"，已清理 {deleted_count} 个旧任务及残留文件" if deleted_count else "")
            + (f"，旧任务清理失败 {cleanup_failures} 个" if cleanup_failures else "")
        )
        return {
            "ok": True,
            "dry_run": dry_run,
            "mode": "append" if append else "replace",
            "bangumi_id": int(ab["id"]),
            "title": ab.get("official_title") or detail.get("title"),
            "mikan_id": mikan_id,
            "current_subgroup_id": current_subgroup_id,
            "group": {
                "id": int(group["id"]),
                "name": group.get("name"),
                "rss_url": group.get("rss_url"),
                "updated_text": group.get("updated_text"),
            },
            "filters": filters,
            "episodes": episodes,
            "submitted": submitted,
            "missing": missing,
            "debug": debug,
            **({"torrent_files": [manifest.preview() for manifest in manifests.values()]} if inspect_files else {}),
            "message": message,
        }

    def cached_retry_source(
        self, bangumi_id: int, episode: int | float, source_url: str | None, source_hash: str | None
    ) -> dict[str, Any] | None:
        episode = require_resource_episode(episode)
        normalized_url = (source_url or "").strip()
        normalized_hash = (source_hash or "").lower().strip()
        if not normalized_url and (not normalized_hash):
            return None
        payload = self._observe(self.cached_status)
        if not isinstance(payload, dict):
            return None
        for item in payload.get("items") or []:
            if int(item.get("id") or 0) != int(bangumi_id):
                continue
            for ep in item.get("episode_statuses") or []:
                if resource_episode(ep.get("episode")) != resource_episode(episode):
                    continue
                candidates: list[dict[str, Any]] = []
                if ep.get("retry_source_url") or ep.get("retry_source_hash"):
                    candidates.append(
                        {
                            "source_type": ep.get("retry_source_type") or "status_cache",
                            "name": ep.get("retry_source_name")
                            or f"{item.get('title') or item.get('raw_title') or 'Episode'} - {episode}",
                            "url": ep.get("retry_source_url"),
                            "hash": ep.get("retry_source_hash") or torrent_hash_from_url(ep.get("retry_source_url")),
                            "episode": episode,
                        }
                    )
                for link in ep.get("torrent_links") or []:
                    candidates.append(
                        {
                            "source_type": link.get("source_type") or "status_cache",
                            "name": link.get("name")
                            or link.get("title")
                            or f"{item.get('title') or 'Episode'} - {episode}",
                            "url": link.get("url"),
                            "hash": link.get("hash") or torrent_hash_from_url(link.get("url")),
                            "episode": episode,
                        }
                    )
                for candidate in candidates:
                    candidate_url = (candidate.get("url") or "").strip()
                    candidate_hash = (candidate.get("hash") or "").lower().strip()
                    if normalized_url and candidate_url == normalized_url:
                        candidate["bangumi_id"] = int(bangumi_id)
                        candidate["magnet"] = candidate.get("magnet") or magnet_from_source(
                            candidate.get("name"), candidate_url, candidate_hash
                        )
                        return candidate
                    if normalized_hash and candidate_hash == normalized_hash:
                        candidate["bangumi_id"] = int(bangumi_id)
                        candidate["magnet"] = candidate.get("magnet") or magnet_from_source(
                            candidate.get("name"), candidate_url, candidate_hash
                        )
                        return candidate
        return None

    def rss_source_context(
        self, bangumi_id: int, episode: int | float, source_url: str | None = None, source_hash: str | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        episode = require_resource_episode(episode)
        rows = self._observe(lambda: self.read_model.bangumi_by_id(int(bangumi_id)))
        if not rows:
            raise ValueError("找不到对应订阅番剧")
        ab = rows[0]
        normalized_url = (source_url or "").strip()
        normalized_hash = (source_hash or "").lower().strip()
        last_exc: BaseException | None = None
        history_sources = self.replacement_history_sources(ab)
        for force_refresh in (False, True):
            try:
                sources = self.rss.episode_sources(ab, force_refresh=force_refresh)
                sources.extend(history_sources)
            except InterruptedError:
                raise
            except Exception as exc:
                self.execution.checkpoint()
                last_exc = exc
                cached = self.cached_retry_source(bangumi_id, episode, normalized_url, normalized_hash)
                if cached:
                    return (cached, ab)
                continue
            matched = matching_episode_source(sources, episode, normalized_url, normalized_hash)
            if matched:
                return (matched, ab)
            cached = self.cached_retry_source(bangumi_id, episode, normalized_url, normalized_hash)
            if cached:
                return (cached, ab)
        if last_exc is not None:
            raise last_exc
        raise ValueError("submitted source does not belong to this bangumi RSS or replacement history")

    def torrent_context(self, torrent_id: int) -> tuple[dict[str, Any], dict[str, Any] | None]:
        rows = self._observe(lambda: self.read_model.torrent_by_id(torrent_id))
        if not rows:
            raise ValueError("找不到订阅 torrent 记录")
        row = rows[0]
        ab: dict[str, Any] | None = None
        if row.get("bangumi_id") is not None:
            rows = self._observe(lambda: self.read_model.bangumi_by_id(int(row["bangumi_id"])))
            if rows:
                ab = rows[0]
        if ab is None and row.get("rss_id") is not None:
            rss_rows = self._observe(lambda: self.read_model.rss_by_id(int(row["rss_id"])))
            rss_url = rss_rows[0].get("url") if rss_rows else None
            if rss_url:
                rows = self._observe(lambda: self.read_model.bangumi_by_rss(rss_url))
                if rows:
                    ab = rows[0]
        return (row, ab)

    def prepare_existing_qb_retry(
        self, info_hash: str | None, save_path: str, *, before_remove: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        if not info_hash:
            return {"found": False, "reused": False, "removed": False}
        existing = self._qb_task_by_hash(info_hash)
        if existing is None:
            return {"found": False, "reused": False, "removed": False}
        self._require_qb_task_path(existing, save_path)
        qb_id = str(existing["hash"]).lower()
        identity = {"hash": qb_id} if qb_id != info_hash else {}
        state = str(existing.get("state") or "").lower()
        from .backfill_guard import preserve_existing

        if preserve_existing(existing, time.time()):
            return {"found": True, "reused": True, "removed": False, "state": state, **identity}
        # qB 正在读取断点/校验/整理时 content_path 可能暂时为空, 但这不是
        # metadata 卡死。删除或改路径会让 qB 重新开始校验, 换源后表现为长时间
        # checkingResumeData 0%。这类任务原样复用, 不打断。
        preparing = state in {"checkingresumedata", "checkingdl", "allocating", "moving"}
        metadata_stuck = state.endswith("metadl") or (
            not existing.get("content_path") and not preparing and state != "queueddl"
        )
        # missingFiles = 文件已丢失(迁移残留/路径变化): set_location+resume 不会
        # 让 qB 重新下载, 任务会永远停在 missingFiles 0%(生产实政: 点「刷新下载」
        # 无效)。error 同理: libtorrent 打开文件失败(历史上为断链的 qB 别名软链)
        # 后 resume/reannounce 不会重开文件。两者都与 metadata 卡死同路径——删除
        # 任务(保留磁盘文件)后由调用方从订阅源重新添加, 重新落到当前 save_path。
        files_missing = "missingfiles" in state
        errored = state == "error"
        if preparing:
            return {
                "found": True,
                "reused": True,
                "removed": False,
                "checking": True,
                "state": existing.get("state"),
                **identity,
            }
        if not (metadata_stuck or files_missing or errored):
            self.qb.resume(qb_id)
            self.qb.force_start(qb_id, True)
            self.qb.reannounce(qb_id)
            return {"found": True, "reused": True, "removed": False, "state": existing.get("state"), **identity}
        # The two-argument standalone facade has no replacement source.
        if before_remove is None:
            raise ValueError("缺少经核对的替换来源，已保留原 qB 任务")
        before_remove()
        self.execution.checkpoint()
        current = self._qb_task_by_hash(info_hash)
        if (
            current is None
            or same_torrent_in(existing, [current]) is None
            or any(current.get(field) != existing.get(field) for field in ("state", "progress", "downloaded"))
        ):
            raise ValueError("qB 原任务已变化，请刷新下载状态后重试")
        self._require_qb_task_path(current, save_path)
        self.qb.delete(qb_id, delete_files=False)
        deadline = self.clock.monotonic() + 8
        while self.clock.monotonic() < deadline:
            if self._qb_task_by_hash(info_hash) is None:
                return {"found": True, "reused": False, "removed": True, "state": existing.get("state")}
            self.execution.wait(0.25)
        raise RuntimeError("qB metadata task did not disappear; retry was stopped without adding a duplicate")

    def retry_download(self, torrent_id: int, dry_run: bool = False) -> dict[str, Any]:
        row, ab = self.torrent_context(torrent_id)
        save_path = (ab or {}).get("save_path")
        if not save_path:
            raise ValueError("找不到对应订阅保存路径")
        magnet = magnet_from_torrent_row(row)
        source = row.get("url") or magnet
        if not source:
            raise ValueError("找不到可重新添加的种子来源")
        info_hash = torrent_row_hash(row)
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "torrent_id": torrent_id,
                "hash": info_hash,
                "title": row.get("name"),
                "save_path": save_path,
                "source": source,
                "source_type": "magnet" if magnet else "url",
                "message": "dry_run: 已验证来源和保存路径，未提交到 qB",
            }
        existing_result, submit_result = self.retry_or_submit_download(
            source_url=row.get("url"), magnet=magnet, title=row.get("name"),
            info_hash=info_hash, save_path=save_path,
        )
        if existing_result.get("reused"):
            info_hash = existing_result.get("hash", info_hash)
            self.start_background_refresh(force_refresh=False)
            return {
                "ok": True,
                "torrent_id": torrent_id,
                "hash": info_hash,
                "title": row.get("name"),
                "save_path": save_path,
                "source_type": "existing_qb",
                "removed_existing": False,
                "reused_existing": True,
                "message": "已有 qB 任务状态正常，已直接继续并重新汇报，没有删除或重建任务",
            }
        info_hash = submit_result.get("hash", info_hash)
        if info_hash:
            submit_result.update(self.finalize_qb_download(info_hash, save_path, force_start=True))
            info_hash = submit_result.get("hash", info_hash)
            if submit_result.get("submit_source_type") == "magnet":
                submit_result.update(
                    self.fallback_metadata_download_with_torrent(
                        source_url=row.get("url"), title=row.get("name"), info_hash=info_hash, save_path=save_path
                    )
                )
        self.start_background_refresh(force_refresh=False)
        return {
            "ok": True,
            "torrent_id": torrent_id,
            "hash": info_hash,
            "title": row.get("name"),
            "save_path": save_path,
            "source_type": submit_result.get("submit_source_type") or ("magnet" if magnet else "url"),
            **submit_result,
            "removed_existing": bool(existing_result.get("removed")),
            "reused_existing": False,
            "message": "已重新提交下载任务，qB 会按原保存路径开始下载",
        }

    def retry_download_from_source(
        self,
        bangumi_id: int,
        episode: int | float,
        source_url: str | None = None,
        source_hash: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        episode = require_resource_episode(episode)
        matched, ab = self.rss_source_context(bangumi_id, episode, source_url, source_hash)
        save_path = ab.get("save_path")
        if not save_path:
            raise ValueError("找不到对应订阅保存路径")
        info_hash = (matched.get("hash") or "").lower().strip() or None
        magnet = matched.get("magnet") or magnet_from_source(matched.get("name"), matched.get("url"), info_hash)
        source = matched.get("url") or magnet
        if not source:
            raise ValueError("找不到可重新添加的种子来源")
        source_type = matched.get("source_type") or "rss"
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "bangumi_id": bangumi_id,
                "episode": episode,
                "hash": info_hash,
                "title": matched.get("name"),
                "save_path": save_path,
                "source": source,
                "source_type": source_type,
                "message": "dry_run: 已验证 RSS 来源和保存路径，未提交到 qB",
            }
        existing_result, submit_result = self.retry_or_submit_download(
            source_url=matched.get("url"), magnet=magnet, title=matched.get("name"),
            info_hash=info_hash, save_path=save_path,
        )
        if existing_result.get("reused"):
            info_hash = existing_result.get("hash", info_hash)
            self.record_submitted_torrent(ab, matched, episode, info_hash, save_path)
            self.start_background_refresh(force_refresh=False)
            return {
                "ok": True,
                "bangumi_id": bangumi_id,
                "episode": episode,
                "hash": info_hash,
                "title": matched.get("name"),
                "save_path": save_path,
                "source_type": "existing_qb",
                "removed_existing": False,
                "reused_existing": True,
                "message": "已有 qB 任务状态正常，已直接继续并重新汇报，没有删除或重建任务",
            }
        info_hash = submit_result.get("hash", info_hash)
        if info_hash:
            submit_result.update(self.finalize_qb_download(info_hash, save_path, force_start=True))
            info_hash = submit_result.get("hash", info_hash)
            if submit_result.get("submit_source_type") == "magnet":
                submit_result.update(
                    self.fallback_metadata_download_with_torrent(
                        source_url=matched.get("url"),
                        title=matched.get("name"),
                        info_hash=info_hash,
                        save_path=save_path,
                    )
                )
        self.record_submitted_torrent(ab, matched, episode, info_hash, save_path)
        self.start_background_refresh(force_refresh=False)
        return {
            "ok": True,
            "bangumi_id": bangumi_id,
            "episode": episode,
            "hash": info_hash,
            "title": matched.get("name"),
            "save_path": save_path,
            "source_type": submit_result.get("submit_source_type") or source_type,
            **submit_result,
            "removed_existing": bool(existing_result.get("removed")),
            "reused_existing": False,
            "message": "已从 RSS 来源重新提交下载任务，qB 会按原保存路径开始下载",
        }

    def retry_download_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        dry_run = bool(payload.get("dry_run"))
        if payload.get("torrent_id") is not None:
            return self.retry_download(int(payload["torrent_id"]), dry_run=dry_run)
        return self.retry_download_from_source(
            bangumi_id=int(payload.get("bangumi_id") or 0),
            episode=require_resource_episode(payload.get("episode")),
            source_url=payload.get("source_url"),
            source_hash=payload.get("source_hash"),
            dry_run=dry_run,
        )


class GuardedDownloadQB:
    """Fixed qB operations with authority fences; no network under a storage lock."""

    def __init__(self, owner: DownloadExecutionService) -> None:
        self.owner = owner

    def torrents(self) -> list[dict[str, Any]]:
        return self.owner._observe(lambda: self.owner._qb().torrents())

    def torrent_files(self, torrent_hash: str) -> list[dict[str, Any]]:
        return self.owner._observe(lambda: self.owner._qb().torrent_files(torrent_hash))

    def add_url(self, url: str, save_path: str) -> Any:
        return self.owner._mutate(lambda: self.owner._qb().add_url(url, save_path))

    def add_torrent_bytes(self, content: bytes, filename: str, save_path: str) -> Any:
        return self.owner._mutate(lambda: self.owner._qb().add_torrent_bytes(content, filename, save_path))

    def add_stopped_torrent_bytes(self, content: bytes, filename: str, save_path: str) -> Any:
        return self.owner._mutate(lambda: self.owner._qb().add_torrent_bytes(content, filename, save_path, stopped=True))

    def set_file_priority(self, torrent_hash: str, file_index: int, priority: int) -> None:
        self.owner._mutate(lambda: self.owner._qb().set_file_priority(torrent_hash, file_index, priority))

    def set_location(self, torrent_hash: str, save_path: str) -> None:
        self.owner._mutate(lambda: self.owner._qb().set_location(torrent_hash, save_path))

    def resume(self, torrent_hash: str) -> None:
        self.owner._mutate(lambda: self.owner._qb().resume(torrent_hash))

    def force_start(self, torrent_hash: str, enabled: bool = True) -> None:
        self.owner._mutate(lambda: self.owner._qb().force_start(torrent_hash, enabled))

    def reannounce(self, torrent_hash: str) -> None:
        self.owner._mutate(lambda: self.owner._qb().reannounce(torrent_hash))

    def top_priority(self, torrent_hash: str) -> None:
        self.owner._mutate(lambda: self.owner._qb().top_priority(torrent_hash))

    def delete(self, torrent_hash: str, *, delete_files: bool = False) -> None:
        self.owner._mutate(lambda: self.owner._qb().delete(torrent_hash, delete_files=delete_files))


class GuardedDownloadRSS:
    def __init__(self, owner: DownloadExecutionService) -> None:
        self.owner = owner

    def registered_purpose(self, url: str) -> str | None:
        return self.owner._observe(lambda: self.owner._rss().registered_purpose(url))

    def fetch_bytes(self, url: str, *, purpose: str | None = None) -> bytes:
        return self.owner._observe(lambda: self.owner._rss().fetch_bytes(url, purpose=purpose))

    def feed_items(self, url: str, *, force_refresh: bool = False, purpose: str | None = None) -> list[dict[str, Any]]:
        return self.owner._observe(
            lambda: self.owner._rss().feed_items(url, force_refresh=force_refresh, purpose=purpose)
        )

    def episode_sources(self, ab: dict[str, Any], *, force_refresh: bool = False) -> list[dict[str, Any]]:
        return self.owner._observe(lambda: self.owner._rss().episode_sources(ab, force_refresh=force_refresh))

    def last_feed_status(self, url: str) -> dict[str, Any] | None:
        fn = getattr(self.owner._rss(), "last_feed_status", None)
        return fn(url) if callable(fn) else None

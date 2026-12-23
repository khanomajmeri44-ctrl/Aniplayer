"""整季包自动补种: 订阅字幕组没有单集时, 用 Mikan RSS 搜索补整季。

用户 2026-10-26 选定策略: 仅当订阅字幕组没有任何单集、缺失 >= 3 集且整季
已完结时, 自动选择覆盖缺集范围的 >= 1080p 整季包; 已落盘的集在 qB 里设为
不下载, 避免重复占盘。

零删除语义: 只新增 qB 任务与订阅 torrent 记录, 不删除任何既有任务/文件。
"""

from __future__ import annotations

import logging
import re
import time
import urllib.parse
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ..downloads.backfill_guard import unavailable
from ..rules.episodes import extract_episode_number, extract_special_episode_number, is_collection_title
from ..rules.installments import season_identity_from_title
from ..rules.sources import torrent_hash_from_url
from ..rules.torrent_deletion import qb_media_path
from ..rules.video_extras import video_extra
from ..subscriptions.engine import allocate_engine_ids

LOG = logging.getLogger("uvicorn.error.backfill.batch")

BATCH_MIN_MISSING = 3
MIN_RESOLUTION = 1080
SEARCH_TTL_SECONDS = 6 * 3600
MARKER_TTL_SECONDS = 7 * 24 * 3600
QB_FILE_WAIT_SECONDS = 6.0
QB_FILE_POLL_SECONDS = 0.4
VIDEO_SUFFIXES = {".mkv", ".mp4", ".avi", ".mov", ".m4v", ".ts", ".m2ts", ".webm"}
_SOURCE_KEYS = (
    "name", "url", "hash", "magnet", "pubdate", "episode_start", "episode_end", "resolution",
)


def compact_title(value: Any) -> str:
    return re.sub(r"[\W_]+", "", str(value or "").lower())


def resolution_rank(name: Any) -> int:
    """Lower bound of the release resolution advertised in the name; 0 = unknown."""
    text = str(name or "").lower()
    if re.search(r"(?:2160p|(?<![0-9a-z])4k(?![0-9a-z])|3840\s*[x×]\s*2160)", text):
        return 2160
    if re.search(r"(?:1080p|1920\s*[x×]\s*1080)", text):
        return 1080
    if re.search(r"(?:720p|1280\s*[x×]\s*720)", text):
        return 720
    if re.search(r"(?:480p|(?:854|640)\s*[x×]\s*480)", text):
        return 480
    return 0


def search_url(rss_link: Any, query: Any) -> str | None:
    parsed = urllib.parse.urlsplit(str(rss_link or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    text = str(query or "").strip()
    if not text:
        return None
    return urllib.parse.urlunsplit((
        parsed.scheme,
        parsed.netloc,
        "/RSS/Search",
        urllib.parse.urlencode({"searchstr": text}),
        "",
    ))


def title_forms(
    title: Any, raw_title: Any, season: int, save_path: Any
) -> tuple[set[str], set[str]]:
    """Return (base title forms, full title forms) for season-aware matching.

    Base forms drop the season marker (「第二季」/「S02」/尾部 「2」) so a
    release titled 「… 第二季」 still matches the Bangumi title 「… 2」.
    """
    texts = [str(title or "").strip(), str(raw_title or "").strip()]
    path_text = str(save_path or "").strip()
    if path_text:
        folder = Path(path_text)
        if re.fullmatch(r"Season\s+\d{1,2}", folder.name, re.IGNORECASE):
            texts.append(folder.parent.name)
    base: set[str] = set()
    full: set[str] = set()
    for text in texts:
        compact = compact_title(text)
        if not compact:
            continue
        full.add(compact)
        info = season_identity_from_title(text)
        if info and info.get("series_title"):
            base.add(compact_title(info["series_title"]))
            continue
        base.add(compact)
        if season > 1:
            stripped = re.sub(rf"\s*(?:第\s*)?0*{int(season)}\s*$", "", text).strip()
            if stripped and stripped != text:
                base.add(compact_title(stripped))
    return ({value for value in base if value}, {value for value in full if value})


def select_batch_source(
    items: list[dict[str, Any]],
    *,
    missing: list[int],
    expected_count: int,
    season: int,
    forms: tuple[set[str], set[str]],
) -> dict[str, Any] | None:
    """Pick a deterministic whole-season batch covering every missing episode."""
    episodes = sorted({int(number) for number in missing})
    if len(episodes) < BATCH_MIN_MISSING or expected_count <= 0 or episodes[-1] > expected_count:
        return None
    high = episodes[-1]
    # 「整季包」必须覆盖到本季最后一集: 已知总集数时结束集号必须等于总集数,
    # 否则 01-06 这样的半季包会被误当成整季(用户策略明确要整季)。
    limit = expected_count if expected_count >= high else high
    base_forms, full_forms = forms
    ranked: list[tuple[int, int, str, dict[str, Any], int]] = []
    for item in items:
        name = str(item.get("name") or "")
        url = str(item.get("url") or "")
        info_hash = str(item.get("hash") or torrent_hash_from_url(url) or "").lower().strip()
        start, end = item.get("episode_start"), item.get("episode_end")
        if not name or not url or not info_hash:
            continue
        if not isinstance(start, int) or not isinstance(end, int):
            continue
        if start != 1 or end < high or end != limit:
            continue
        rank = resolution_rank(name)
        if rank < MIN_RESOLUTION:
            continue
        compact = compact_title(name)
        season_info = season_identity_from_title(name)
        candidate_season = int(season_info["season"]) if season_info and season_info.get("season") else None
        if candidate_season is not None:
            # 明确的季号必须一致; 再用去掉季号的基础标题确认不是同名字幕组误命中。
            if candidate_season != season or not any(form in compact for form in base_forms):
                continue
        elif season > 1:
            # 第二季以后不带季号的包无法与第一季区分, 只接受标题里带季号的命中。
            if not any(form in compact for form in full_forms):
                continue
        elif not any(form in compact for form in base_forms):
            continue
        ranked.append((0 if rank == 1080 else 1, end - start + 1, name, item, rank))
    if not ranked:
        return None
    ranked.sort(key=lambda entry: entry[:3])
    chosen = dict(ranked[0][3])
    chosen["hash"] = str(chosen.get("hash") or torrent_hash_from_url(chosen.get("url")) or "").lower().strip()
    chosen["episode_start"] = int(chosen["episode_start"])
    chosen["episode_end"] = int(chosen["episode_end"])
    chosen["resolution"] = ranked[0][4]
    return chosen


class WholeSeasonBatchFiller:
    """Series-level fallback invoked only when the subscribed group has no singles."""

    def __init__(
        self,
        runtime: Any,
        *,
        clock: Callable[[], float] = time.time,
        wait: Callable[[float], None] = time.sleep,
    ) -> None:
        self.runtime = runtime
        self._clock = clock
        self._wait = wait
        self._torrent_list: list[dict[str, Any]] | None = None
        self.pending_confirmation = False
        self._file_cache: dict[str, list[dict[str, Any]]] = {}

    # ------------------------------------------------------------- plumbing

    def reset_sweep(self) -> None:
        self._torrent_list = None
        self._file_cache.clear()

    def _download_service(self) -> Any:
        return getattr(self.runtime, "download_service", None)

    def _subscription_store(self) -> Any:
        return getattr(self.runtime, "subscription_store", None)

    def _qb_ops(self) -> Any:
        return getattr(getattr(self.runtime, "downloads", None), "qb", None)

    def available(self) -> bool:
        service = self._download_service()
        return bool(
            service is not None
            and self._subscription_store() is not None
            and self._qb_ops() is not None
            and getattr(self.runtime, "cache", None) is not None
        )

    def _cache_get(self, key: str, ttl: int) -> Any:
        try:
            return self.runtime.cache.get("episode_backfill", key, ttl)
        except InterruptedError:
            raise
        except Exception:
            return None

    def _cache_set(self, key: str, value: Any) -> None:
        try:
            self.runtime.cache.set("episode_backfill", key, value)
        except InterruptedError:
            raise
        except Exception:
            LOG.debug("batch cache write failed key=%s", key, exc_info=True)

    def _torrents(self) -> list[dict[str, Any]]:
        if self._torrent_list is None:
            service = self._download_service()
            try:
                self._torrent_list = [row for row in (service.qb.torrents() if service else []) if isinstance(row, dict)]
            except InterruptedError:
                raise
            except Exception:
                LOG.warning("batch qB torrent list failed", exc_info=True)
                raise
        return self._torrent_list

    def _invalidate_torrents(self) -> None:
        self._torrent_list = None

    # ------------------------------------------------------------- marker

    def _marker(self, bangumi_id: int) -> dict[str, Any] | None:
        marker = self._cache_get(f"batch:{int(bangumi_id)}", MARKER_TTL_SECONDS)
        return dict(marker) if isinstance(marker, dict) else None

    @staticmethod
    def _covered(marker: dict[str, Any], episode: float) -> bool:
        try:
            return (float(episode).is_integer() and float(marker["episode_start"]) <= episode <= float(marker["episode_end"])
                    and episode not in (marker.get("skipped_episodes") or []))
        except (KeyError, TypeError, ValueError):
            return False

    def blocked_hashes(self) -> set[str]:
        if not self.available():
            return set()
        return {str(t.get("hash") or "").lower() for t in self._torrents() if unavailable(t, self._clock())}

    def _selected(self, info_hash: str, episode: float) -> bool:
        if info_hash not in self._file_cache:
            self._file_cache[info_hash] = self._qb_ops().torrent_files(info_hash) or []
        files = self._file_cache[info_hash]
        if not files:
            # Metadata may still be loading. Do not submit a second copy.
            return True
        return any(_tv_file(entry) == episode and entry.get("priority", 1) != 0 for entry in files)

    def active_batch(self, row: dict[str, Any], episode: float) -> dict[str, Any] | None:
        """Marker for a batch that still has a qB task, so retries never resubmit."""
        if not self.available():
            return None
        marker = self._marker(row["bangumi_id"])
        if not marker or not self._covered(marker, episode):
            return None
        info_hash = str(marker.get("hash") or "").lower()
        save_path = str(row.get("save_path") or marker.get("save_path") or "")
        if not info_hash or not save_path:
            return None
        service = self._download_service()
        for torrent in self._torrents():
            if (
                str(torrent.get("hash") or "").lower() == info_hash
                and service.qb_save_paths_match(torrent.get("save_path"), save_path)
            ):
                if unavailable(torrent, self._clock()) or not self._selected(info_hash, episode):
                    return None
                return marker
        return None

    # ------------------------------------------------------------- fill

    def try_fill(self, row: dict[str, Any]) -> dict[str, Any] | None:
        """Search and submit a whole-season batch; None when the policy does not apply."""
        self.pending_confirmation = False
        if not self.available() or row.get("airing") or row.get("excluded"):
            return None
        missing = _integer_episodes(row.get("eligible_numbers") or [])
        if len(missing) < BATCH_MIN_MISSING:
            return None
        service = self._download_service()
        bangumi_id = int(row["bangumi_id"])
        try:
            ab = service.ab_bangumi_row(bangumi_id)
        except InterruptedError:
            raise
        except Exception:
            LOG.info("batch fill: subscription row unavailable bangumi=%s", bangumi_id, exc_info=True)
            return None
        directory = qb_media_path(ab.get("save_path") or row.get("save_path"))
        if directory is None:
            return None
        save_path = str(directory)
        if not row.get("expected_count") or missing[-1] > int(row["expected_count"]):
            return None
        season = int(row.get("season") or 1)
        forms = title_forms(row.get("title"), row.get("raw_title"), season, save_path)
        blocked = self.blocked_hashes()
        # Check only candidate hashes. Do not resolve paths or list files for unrelated qB tasks.
        live = {str(task.get("hash") or "").lower(): task for task in self._torrents()}

        def choose(items: list[dict[str, Any]]) -> dict[str, Any] | None:
            allowed = []
            for item in items:
                digest = str(item.get("hash") or torrent_hash_from_url(item.get("url")) or "").lower().strip()
                if not digest or digest in blocked:
                    continue
                task = live.get(digest)
                if task is not None and (
                    not service.qb_save_paths_match(task.get("save_path"), save_path)
                    or not all(self._selected(digest, n) for n in missing)
                ):
                    continue
                allowed.append(item)
            return select_batch_source(
                allowed, missing=missing, expected_count=int(row["expected_count"]), season=season, forms=forms,
            )

        marker = self._marker(bangumi_id)
        source: dict[str, Any] | None = None
        if marker and self._covered(marker, float(missing[-1])) and marker.get("hash"):
            source = choose([marker])
        search_key = f"batch-search:{bangumi_id}"
        cached = self._cache_get(search_key, SEARCH_TTL_SECONDS)
        if source is None and isinstance(cached, dict) and isinstance(cached.get("source"), dict):
            source = choose([cached["source"]])
        if source is not None and self._has_singles(service, ab, missing):
            return None
        if source is None:
            if isinstance(cached, dict) and cached.get("found") is False and cached.get("reason") == "singles":
                # 字幕组仍有单集: 单集通道优先, 本轮不抢整季包。
                return None
            singles = self._has_singles(service, ab, missing)
            if singles:
                self._cache_set(search_key, {"found": False, "reason": "singles", "at": int(self._clock())})
                return None
            items = self._search_items(service, ab, row)
            if items is None:
                return None
            source = choose(items)
            if source is None:
                self._cache_set(search_key, {"found": False, "at": int(self._clock())})
                return None
            payload = {key: source.get(key) for key in _SOURCE_KEYS}
            self._cache_set(search_key, {"found": True, "at": int(self._clock()), "source": payload})
        return self._submit(service, row, source, missing, save_path)

    def _has_singles(self, service: Any, ab: dict[str, Any], missing: list[int]) -> bool:
        wanted = set(missing)
        try:
            sources = service.rss.episode_sources(ab, force_refresh=True) or []
        except InterruptedError:
            raise
        except Exception:
            LOG.info("batch fill: group feed unavailable bangumi=%s", ab.get("id"), exc_info=True)
            return True  # 无法确认无单集时宁可不动整季包
        for source in sources:
            if not isinstance(source, dict) or str(source.get("episode_kind") or "tv") == "sp":
                continue
            try:
                number = float(source.get("episode") or 0)
            except (TypeError, ValueError):
                continue
            digest = str(source.get("hash") or torrent_hash_from_url(source.get("url")) or "").lower()
            if number in wanted and digest not in self.blocked_hashes():
                return True
        return False

    def _search_items(self, service: Any, ab: dict[str, Any], row: dict[str, Any]) -> list[dict[str, Any]] | None:
        queries: list[str] = []
        for value in (row.get("title"), row.get("raw_title")):
            text = str(value or "").strip()
            if text and text not in queries:
                queries.append(text)
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        fetched = False
        for query in queries[:2]:
            url = search_url(ab.get("rss_link"), query)
            if not url:
                continue
            try:
                results = service.rss.feed_items(url, force_refresh=True, purpose="mikan") or []
            except InterruptedError:
                raise
            except Exception:
                LOG.info("batch fill: Mikan search failed bangumi=%s query=%s", ab.get("id"), query, exc_info=True)
                continue
            fetched = True
            for item in results:
                if not isinstance(item, dict):
                    continue
                info_hash = str(item.get("hash") or torrent_hash_from_url(item.get("url")) or "").lower()
                key = info_hash or str(item.get("url") or "")
                if not key or key in seen:
                    continue
                seen.add(key)
                items.append(item)
        return items if fetched else None

    def _submit(
        self,
        service: Any,
        row: dict[str, Any],
        source: dict[str, Any],
        missing: list[int],
        save_path: str,
    ) -> dict[str, Any] | None:
        info_hash = str(source.get("hash") or torrent_hash_from_url(source.get("url")) or "").lower().strip()
        if not info_hash:
            return None
        name = str(source.get("name") or "")
        try:
            prepared, submitted = service.retry_or_submit_download(
                source_url=source.get("url"), magnet=None, title=name, info_hash=info_hash, save_path=save_path,
            )
            reused = bool(prepared.get("reused"))
            info_hash = prepared.get("hash", info_hash)
            if not reused:
                info_hash = (submitted or {}).get("hash", info_hash)
                finalized = service.finalize_qb_download(info_hash, save_path, force_start=True)
                if finalized.get("finalize_warning"):
                    self.pending_confirmation = True
                    self._invalidate_torrents()
                    return None
                info_hash = finalized.get("hash", info_hash)
            self._invalidate_torrents()
            try:
                service.start_background_refresh(force_refresh=False)
            except InterruptedError:
                raise
            except Exception:
                LOG.debug("batch fill: background status refresh failed", exc_info=True)
            skipped = self._skip_downloaded_files(row, info_hash)
            recorded = self._record_torrent_rows(row, source, missing, save_path, info_hash)
        except InterruptedError:
            raise
        except Exception:
            self.pending_confirmation = True
            LOG.warning("batch fill: qB submit failed bangumi=%s hash=%s", row.get("bangumi_id"), info_hash, exc_info=True)
            self._invalidate_torrents()
            return None
        marker = {
            "bangumi_id": int(row["bangumi_id"]),
            "hash": info_hash,
            "name": name,
            "url": source.get("url"),
            "magnet": source.get("magnet"),
            "episode_start": int(source.get("episode_start") or 0),
            "episode_end": int(source.get("episode_end") or 0),
            "resolution": int(source.get("resolution") or 0),
            "save_path": save_path,
            "episodes": missing,
            "skipped_episodes": skipped,
            "recorded_episodes": recorded,
            "reused": reused,
            "at": int(self._clock()),
        }
        self._cache_set(f"batch:{int(row['bangumi_id'])}", marker)
        LOG.info(
            "batch fill submitted bangumi=%s hash=%s span=%s-%s skipped=%s recorded=%s",
            row.get("bangumi_id"), info_hash, marker["episode_start"], marker["episode_end"], skipped, recorded,
        )
        return marker

    def _skip_downloaded_files(self, row: dict[str, Any], info_hash: str) -> list[int]:
        """Set qB file priority 0 for episodes already landed on disk."""
        try:
            skip = set(_integer_episodes(row.get("skip_numbers") or []))
        except (TypeError, ValueError):
            skip = set()
        if not skip:
            return []
        files = self._torrent_files(info_hash)
        if not files:
            LOG.info("batch fill: qB file list unavailable hash=%s; priorities unchanged", info_hash)
            return []
        qb = self._qb_ops()
        skipped: list[int] = []
        for entry in files:
            number = _tv_file(entry)
            if number is None or number not in skip or entry.get("priority") == 0:
                continue
            try:
                index = int(entry["index"])
                qb.set_file_priority(info_hash, index, 0)
            except InterruptedError:
                raise
            except Exception:
                LOG.info("batch fill: file priority 0 failed hash=%s ep=%s", info_hash, number, exc_info=True)
                continue
            skipped.append(int(number))
        return sorted(set(skipped))

    def _torrent_files(self, info_hash: str) -> list[dict[str, Any]]:
        qb = self._qb_ops()
        attempts = max(1, int(QB_FILE_WAIT_SECONDS / QB_FILE_POLL_SECONDS))
        files: list[Any] = []
        for attempt in range(attempts):
            try:
                files = qb.torrent_files(info_hash) or []
            except InterruptedError:
                raise
            except Exception:
                LOG.debug("batch fill: torrent_files failed hash=%s", info_hash, exc_info=True)
                files = []
            if files:
                break
            if attempt < attempts - 1:
                self._wait(QB_FILE_POLL_SECONDS)
        return [entry for entry in files if isinstance(entry, dict)]

    def _record_torrent_rows(
        self,
        row: dict[str, Any],
        source: dict[str, Any],
        missing: list[int],
        save_path: str,
        info_hash: str,
    ) -> list[int]:
        """Persist one torrent row per covered episode for catalog status + dedupe."""
        store = self._subscription_store()
        bangumi_id = int(row["bangumi_id"])
        existing: set[str] = set()
        try:
            for item in store.torrent_items() or []:
                if int(item.get("bangumi_id") or 0) != bangumi_id:
                    continue
                if str(item.get("hash") or "").lower() != info_hash:
                    continue
                try:
                    existing.add(f"{float(item.get('episode')):g}")
                except (TypeError, ValueError):
                    continue
        except InterruptedError:
            raise
        except Exception:
            LOG.debug("batch fill: torrent row scan failed bangumi=%s", bangumi_id, exc_info=True)
        wanted = [episode for episode in missing if f"{episode:g}" not in existing]
        if not wanted:
            return []
        try:
            ids = allocate_engine_ids(self.runtime.repository, len(wanted))
        except InterruptedError:
            raise
        except Exception:
            LOG.warning("batch fill: id allocation failed bangumi=%s", bangumi_id, exc_info=True)
            return []
        rss_raw = row.get("rss")
        rss = rss_raw if isinstance(rss_raw, dict) else {}
        for episode, identifier in zip(wanted, ids, strict=False):
            store.upsert_torrent({
                "id": int(identifier),
                "bangumi_id": bangumi_id,
                "rss_id": rss.get("id"),
                "episode": float(episode),
                "episode_kind": "tv",
                "episode_label": f"{episode:g}",
                "hash": info_hash,
                "name": source.get("name"),
                "url": source.get("url"),
                "magnet": source.get("magnet"),
                "save_path": save_path,
                "pubdate": source.get("pubdate"),
                "added": True,
                "deleted": False,
                "engine": True,
                "created_at": int(self._clock()),
            })
        return wanted


def _tv_file(entry: dict[str, Any]) -> int | None:
    path = Path(str(entry.get("name") or ""))
    if (path.suffix.lower() not in VIDEO_SUFFIXES or video_extra(path.name)
            or extract_special_episode_number(path.stem) is not None or is_collection_title(path.stem)):
        return None
    number = extract_episode_number(path.stem)
    return int(number) if number is not None and float(number).is_integer() else None


def _integer_episodes(values: list[Any]) -> list[int]:
    numbers: set[int] = set()
    for value in values:
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 0 and number.is_integer():
            numbers.add(int(number))
    return sorted(numbers)

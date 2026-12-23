from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import math
import os
import re
import sys
import time
import unicodedata
import weakref
from functools import partial
from pathlib import Path
from typing import Any

import httpx

from ..capabilities.playback import DanmakuCapabilities
from ..capabilities.thread_timing import observed_thread
from ..danmaku_timing import measure, timed_stage, traced_request
from ..integrations.dandanplay import DandanplayClient, DandanplayConfig, DandanplayError
from ..outbound_proxy import AsyncPurposeClient
from ..repositories.state import StateRepository
from ..rules.folder_identity import HARDSUB_VIDEO_MARKER

HARD_TTL_SECONDS = 30 * 24 * 60 * 60
SOFT_TTL_SECONDS = 6 * 60 * 60
# PENDING_MATCH TTL: dandan 往往在播出后数小时才创建新集的弹幕库。
# 未命中(needs_selection/unmatched)若同样缓存 30 天, 会把"暂未匹配"锁死
# 一个月(生产实例: 转生史莱姆 S4 第 95 话即此形态), 因此未命中用短 TTL。
PENDING_MATCH_TTL_SECONDS = 12 * 60 * 60
MAX_COMMENTS = 50_000
LOG = logging.getLogger("uvicorn.error.danmaku")
_MATCH_VERSION = 3
_EXACT_TITLE_SCORE = 100
_EPISODE_SCORE = 45
_EXACT_EPISODE_SCORE = _EXACT_TITLE_SCORE + _EPISODE_SCORE
_EPISODE_PREFIX = re.compile(
    r"^\s*(?:第\s*(\d+(?:\.\d+)?)\s*[话話集回]|"
    r"(?:episode\s*|ep\.?\s*|e)?(\d+(?:\.\d+)?)(?=$|[\s:、·\-]|\.(?!\d)))",
    re.IGNORECASE,
)
_EXTRA_EPISODE_SUFFIX = re.compile(
    r"^[\s:·\[()\-]*(?:(?:OVA|OAD|SP|PV)(?![a-z])|(?:特别篇|特別篇|番外))",
    re.IGNORECASE,
)


def file_head_md5(path: Path) -> str:
    digest = hashlib.md5(usedforsecurity=False)
    with path.open("rb") as handle:
        digest.update(handle.read(16 * 1024 * 1024))
    return digest.hexdigest()


def video_fingerprint(path: Path) -> str:
    stat = path.stat()
    raw = f"{path.resolve()}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8", "surrogateescape")
    return hashlib.sha256(raw).hexdigest()


def legacy_media_path(path: Path, root: Path) -> Path:
    """Resolve the compatibility root in a worker, including NAS symlink I/O."""
    path = path.resolve()
    try:
        path.relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError("video is outside the media library") from exc
    return path


def normalize_title(value: Any) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", str(value or "")).casefold() if char.isalnum())


def parse_comment(value: dict[str, Any]) -> dict[str, Any] | None:
    parts = str(value.get("p") or "").split(",", 3)
    if len(parts) < 3:
        return None
    try:
        timestamp = float(parts[0])
        raw_mode = int(parts[1])
        raw_color = int(parts[2])
        cid = int(value.get("cid") or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(timestamp) or timestamp < 0 or raw_mode not in {1, 4, 5}:
        return None
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+", "", str(value.get("m") or "")).strip()
    if not text:
        return None
    if cid <= 0:
        fingerprint = hashlib.blake2b(
            f"{parts[0]}\0{parts[1]}\0{parts[2]}\0{text}".encode("utf-8", "surrogatepass"),
            digest_size=8,
        ).digest()
        cid = -(int.from_bytes(fingerprint, "big") or 1)
    mode = {1: "rtl", 4: "bottom", 5: "top"}[raw_mode]
    return {
        "cid": cid,
        "time": round(timestamp, 3),
        "mode": mode,
        "color": f"#{max(0, min(0xFFFFFF, raw_color)):06x}",
        "text": text[:500],
    }


def _valid_choice(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    key = value.get("episode_id")
    shift = value.get("shift", 0)
    return (
        type(key) is int and 0 < key <= 2**53 - 1
        and type(shift) in (int, float) and -3600 <= shift <= 3600
    )


def _cached_comments(entry: dict[str, Any] | None, episode_id: int) -> dict[str, Any] | None:
    """Apply the same validation before display, merging, and failure recovery."""
    value = (entry or {}).get("value")
    if not isinstance(value, dict):
        return None
    key = value.get("episode_id", episode_id)
    rows = value.get("comments")
    if type(key) is not int or key != episode_id or not isinstance(rows, list) or len(rows) > MAX_COMMENTS:
        return None
    for row in rows:
        if not isinstance(row, dict) or type(row.get("cid")) is not int or not row["cid"]:
            return None
        timestamp = row.get("time")
        if (
            isinstance(timestamp, bool) or not isinstance(timestamp, (int, float))
            or not 0 <= timestamp <= sys.float_info.max
        ):
            return None
        if not isinstance(row.get("text"), str) or not row["text"]:
            return None
    return value


def _current_match(value: object) -> bool:
    return (
        isinstance(value, dict) and value.get("match_version") == _MATCH_VERSION
        and (
            _valid_choice(value.get("selected")) if value.get("state") == "matched"
            else value.get("state") in ("needs_selection", "unmatched") and value.get("selected") is None
        )
    )


class DanmakuService:
    def __init__(self, repository: StateRepository, capabilities: DanmakuCapabilities, client: httpx.AsyncClient | AsyncPurposeClient):
        self.repository = repository
        self.capabilities = capabilities
        self.http_client = client
        self._locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
        self._locks_guard = asyncio.Lock()
        self._tasks: set[asyncio.Task[Any]] = set()
        self._background_refreshes: set[int] = set()
        self._background_matches: set[str] = set()

    def config(self) -> DandanplayConfig:
        settings = self.capabilities.configuration.private_payload().get("danmaku") or {}
        return DandanplayConfig.from_settings(settings)

    def client(self) -> DandanplayClient:
        return DandanplayClient(self.http_client, self.config())

    async def close(self) -> None:
        tasks = tuple(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
            self._tasks.difference_update(tasks)
            self._background_matches.clear()
            self._background_refreshes.clear()

    async def _lock(self, key: str) -> asyncio.Lock:
        async with self._locks_guard:
            return self._locks.setdefault(key, asyncio.Lock())

    def _spawn_background_match(
        self,
        fingerprint: str,
        bangumi_id: int,
        episode: float,
        video: dict[str, Any],
        path: Path,
        *,
        force: bool,
    ) -> None:
        # No await between testing membership and claiming this fingerprint.
        # Polls never take the network operation's lock or queue duplicate work.
        if fingerprint in self._background_matches:
            return

        async def run() -> None:
            try:
                await self._match(bangumi_id, episode, video, path, fingerprint, force=force)
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("background danmaku match failed bangumi=%s episode=%s", bangumi_id, episode)

        def finished(task: asyncio.Task[None]) -> None:
            # A coroutine cancelled before its first step never runs finally.
            self._background_matches.discard(fingerprint)
            self._tasks.discard(task)

        task = asyncio.create_task(run())
        self._background_matches.add(fingerprint)
        self._tasks.add(task)
        task.add_done_callback(finished)

    def _spawn_comment_refresh(self, episode_id: int, observed_updated_at: float, *, full: bool = False) -> None:
        if episode_id in self._background_refreshes:
            return
        self._background_refreshes.add(episode_id)
        task = asyncio.create_task(
            self._refresh_comments(episode_id, observed_updated_at=observed_updated_at, force_full=full)
        )
        self._tasks.add(task)
        def finished(done: asyncio.Task[Any]) -> None:
            self._tasks.discard(done)
            self._background_refreshes.discard(episode_id)
            if not done.cancelled():
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    done.exception()

        task.add_done_callback(finished)

    @timed_stage("video")
    async def _video(self, bangumi_id: int, episode: float, file_index: int,
                     episode_kind: str = "tv") -> tuple[dict[str, Any], Path, str]:
        if episode_kind not in {"tv", "sp"}:
            raise ValueError("无效的集别")
        with measure("video_selection") as observations:
            select = partial(self.capabilities.video, bangumi_id, episode, file_index)
            payload = await observed_thread(partial(select, episode_kind) if episode_kind == "sp" else select, observations)
        validator = self.capabilities.ensure_media_file_path
        with measure("path_validation") as observations:
            if validator is not None:
                path = await observed_thread(partial(validator, Path(payload["file"]["path"])), observations)
            else:
                # Compatibility for older capability callers restricted to one root.
                path = await observed_thread(partial(
                    legacy_media_path, Path(payload["file"]["path"]), self.capabilities.downloads_root()), observations)
        with measure("file_check") as observations:
            if not await observed_thread(path.is_file, observations):
                raise FileNotFoundError("video file not found")
        with measure("fingerprint") as observations:
            fingerprint = await observed_thread(partial(video_fingerprint, path), observations)
        # Preserve existing TV choices, but do not share caches or manual
        # overrides with a special even if a catalog maps both to one file.
        return {**payload, "episode_kind": episode_kind}, path, ("sp:" if episode_kind == "sp" else "") + fingerprint

    def _titles(self, bangumi_id: int, video: dict[str, Any] | None = None) -> list[str]:
        snapshot = (video or {}).get('item')
        # The runtime's selected video already owns the complete catalog item.
        # Legacy/partial capability payloads still obtain all aliases as before.
        if (isinstance(snapshot, dict) and snapshot.get('id') == bangumi_id
                and all(key in snapshot for key in ('title', 'raw_title', 'bangumi_tv'))):
            item = snapshot
        else:
            item = self.capabilities.catalog_item(bangumi_id) or {}
        subject = ((item.get("bangumi_tv") or {}).get("subject") or {})
        values = [item.get("title"), subject.get("name_cn"), subject.get("name"), item.get("raw_title")]
        titles: dict[str, str] = {}
        for value in values:
            key = normalize_title(value)
            if key:
                titles.setdefault(key, str(value).strip())
        return list(titles.values())

    @staticmethod
    def _candidate(row: dict[str, Any]) -> dict[str, Any] | None:
        raw_id = row.get("episodeId")
        if isinstance(raw_id, bool) or not isinstance(raw_id, (str, int)):
            return None
        if isinstance(raw_id, str) and not raw_id.isdecimal():
            return None
        try:
            episode_id = int(raw_id)
            shift = float(row.get("shift") or 0)
        except (TypeError, ValueError, OverflowError):
            return None
        if not 0 < episode_id <= 2**53 - 1 or not math.isfinite(shift):
            return None
        return {
            "episode_id": episode_id,
            "anime_title": str(row.get("animeTitle") or "")[:200],
            "episode_title": str(row.get("episodeTitle") or "")[:200],
            "shift": max(-3600.0, min(3600.0, shift)),
        }

    @staticmethod
    def _score(candidate: dict[str, Any], titles: list[str], episode: float) -> int:
        candidate_title = normalize_title(candidate.get("anime_title"))
        title_scores = []
        if not candidate_title:
            return 0
        for title in titles:
            normalized = normalize_title(title)
            if not normalized:
                continue
            title_scores.append(_EXACT_TITLE_SCORE if candidate_title == normalized
                                else 55 if normalized in candidate_title or candidate_title in normalized else 0)
        score = max(title_scores or [0])
        label = unicodedata.normalize("NFKC", str(candidate.get("episode_title") or ""))
        match = _EPISODE_PREFIX.match(label)
        if (match and not _EXTRA_EPISODE_SUFFIX.match(label[match.end():])
                and float(match[1] or match[2]) == episode):
            score += _EPISODE_SCORE
        return score

    @classmethod
    def exact_episode(cls, candidates: list[dict[str, Any]], titles: list[str], episode: float) -> dict[str, Any] | None:
        matches = {row["episode_id"]: row for row in candidates if cls._score(row, titles, episode) == _EXACT_EPISODE_SCORE}
        return next(iter(matches.values())) if len(matches) == 1 else None

    @classmethod
    def search_rows(cls, search: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            item for anime in search.get("animes") or [] if isinstance(anime, dict)
            for row in anime.get("episodes") or [] if isinstance(row, dict)
            if (item := cls._candidate({**row, "animeTitle": anime.get("animeTitle"), "shift": 0}))
        ]

    def _match_source(self, video: dict[str, Any], path: Path) -> Path:
        find_candidates = self.capabilities.video_candidates_for_item
        item, episode = video.get("item"), video.get("episode")
        if (not path.name.startswith(HARDSUB_VIDEO_MARKER) or find_candidates is None
                or not isinstance(item, dict) or not isinstance(episode, (int, float))):
            return path
        original_stem = path.stem.removeprefix(HARDSUB_VIDEO_MARKER)
        rows = find_candidates(item, episode, "sp") if video.get("episode_kind") == "sp" else find_candidates(item, episode)
        candidates = {Path(row["path"]) for row in rows}
        originals = [candidate for candidate in candidates
                     if candidate.parent == path.parent and candidate.stem == original_stem]
        if len(originals) == 1:
            validator = self.capabilities.ensure_media_file_path
            if validator is not None:
                return validator(originals[0])
            return legacy_media_path(originals[0], self.capabilities.downloads_root())
        return path

    async def _match_request(self, path: Path) -> dict[str, Any]:
        # Still-downloading releases may not have a probeable duration.
        with measure("duration") as observations:
            duration = int(await observed_thread(partial(self.capabilities.duration, path), observations) or 0)
        with measure("head_hash") as observations:
            head_hash = await observed_thread(partial(file_head_md5, path), observations)
        with measure("file_stat") as observations:
            file_size = (await observed_thread(path.stat, observations)).st_size
        return {
            "fileName": path.stem.removeprefix(HARDSUB_VIDEO_MARKER),
            "fileHash": head_hash,
            "fileSize": file_size,
            "videoDuration": duration,
            "matchMode": "hashAndFileName",
        }

    async def _search_candidates(
        self, titles: list[str], episode: float, filename: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        by_id = {item["episode_id"]: item for item in filename}
        error: DandanplayError | None = None
        searched = False
        for title in titles[:3]:
            try:
                search = await self.client().search_episodes(title, str(episode).removesuffix(".0"))
            except DandanplayError as exc:
                error = exc
                continue
            searched = True
            exact = False
            for item in self.search_rows(search):
                score = self._score(item, titles, episode)
                previous = by_id.get(item["episode_id"])
                if previous is not None:
                    item["shift"] = previous["shift"]
                    if score < self._score(previous, titles, episode):
                        continue
                by_id[item["episode_id"]] = item
                exact |= score == _EXACT_EPISODE_SCORE
            if exact:
                break
        if not searched and not filename and error is not None:
            raise error
        return list(by_id.values())

    @staticmethod
    def _resolution_candidates(match: dict[str, Any]) -> list[dict[str, Any]]:
        # Presentation stays at 20 rows; an existing filename choice must remain
        # resolvable when newly found title results occupy that visible list.
        return [
            row for rows in (match.get("candidates"), match.get("filename_candidates"))
            if isinstance(rows, list) for row in rows if _valid_choice(row)
        ]

    @timed_stage("match")
    async def _match(
        self,
        bangumi_id: int,
        episode: float,
        video: dict[str, Any],
        path: Path,
        fingerprint: str,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        lock = await self._lock(f"match:{fingerprint}")
        async with lock:
            return await self._match_locked(bangumi_id, episode, video, path, fingerprint, force=force)

    async def _season_aligned_candidates(
        self,
        titles: list[str],
        episode: float,
        video: dict[str, Any] | None,
    ) -> list[dict[str, Any]]:
        """季内集号对齐回退: 过滤式搜索零命中时(季内集号与番剧绝对集号错位,
        如 Hyakkano S03E35 对 dandanplay 第11话), 去掉集号过滤重搜, 用目录
        季内最小组号推导季内相对集号, 对齐 dandanplay 第N话行。仅当对齐行
        存在时返回该 anime 的全部行(对齐行首位), 否则空列表不改动行为。"""
        statuses = ((video or {}).get("item") or {}).get("episode_statuses") or []
        numbers: list[int] = []
        for row in statuses:
            if not isinstance(row, dict) or (row.get("episode_kind") or row.get("kind") or "tv") != "tv":
                continue
            raw = row.get("episode")
            if raw is None or isinstance(raw, bool):
                continue
            with contextlib.suppress(TypeError, ValueError, OverflowError):
                number = float(raw)
                if number >= 1 and number.is_integer():
                    numbers.append(int(number))
        if not numbers or not float(episode).is_integer():
            return []
        season_rel = float(episode) - min(numbers) + 1
        if season_rel < 1:
            return []
        for title in titles[:3]:
            try:
                search = await self.client().search_episodes(title, "")
            except DandanplayError:
                continue
            rows = self.search_rows(search)
            selected = self.exact_episode(rows, titles, season_rel)
            if selected:
                return [selected, *(row for row in rows if row["episode_id"] != selected["episode_id"]
                                    and row["anime_title"] == selected["anime_title"])]
        return []

    async def _match_locked(
        self,
        bangumi_id: int,
        episode: float,
        video: dict[str, Any],
        path: Path,
        fingerprint: str,
        *,
        force: bool = False,
    ) -> dict[str, Any]:
        cached = self.repository.get_cache_entry("dandan_match", fingerprint)
        now = time.time()
        old = (cached or {}).get("value")
        previous = old if isinstance(old, dict) else {}
        translated = path.name.startswith(HARDSUB_VIDEO_MARKER)
        current = _current_match(previous)
        if current and not force and float((cached or {}).get("expires_at") or 0) > now:
            return dict(previous)
        legacy = (
            not translated and "match_version" not in previous and previous.get("state") == "matched"
            and _valid_choice(previous.get("selected"))
        )
        stale = previous if current or legacy else {}
        source = path
        if translated:
            with measure("original_source") as observations, contextlib.suppress(OSError, ValueError):
                source = await observed_thread(partial(self._match_source, video, path), observations)
        try:
            request = await self._match_request(source)
        except OSError:
            if source == path:
                raise
            source = path
            request = await self._match_request(source)
        match_error: DandanplayError | None = None
        try:
            response = await self.client().match(request)
        except DandanplayError as exc:
            # 生产实证: 部分 AppId / 文件名会被 POST /api/v2/match 拒绝(例如
            # "参数不符合规则"), 而 GET /api/v2/search/episodes 仍可正常匹配。
            # 因此先降级走标题搜索, 仅当搜索同样不可用或无标题可用时再回退缓存/抛错。
            LOG.warning("dandanplay match failed (status=%s): %s; falling back to episode search", exc.status_code, str(exc)[:160])
            match_error = exc
            response = {}
        candidates = [
            item
            for row in (response.get("matches") or [])
            if isinstance(row, dict)
            if (item := self._candidate(row))
        ]
        unique_match = bool(response.get("isMatched")) and len(candidates) == 1 and (not translated or source != path)
        # A unique provider match already supplies title, episode and shift.
        # Only search/ranking needs a potentially expired catalog projection.
        with measure("catalog"):
            titles = [] if unique_match else await asyncio.to_thread(self._titles, bangumi_id, video)
        if match_error is not None and not titles:
            if not force and stale:
                return dict(stale)
            raise match_error
        exact = any(self._score(item, titles, episode) == _EXACT_EPISODE_SCORE for item in candidates)
        filename_candidates = candidates[:20]
        if not unique_match and not exact and titles:
            try:
                candidates = await self._search_candidates(titles, episode, candidates)
            except DandanplayError:
                if not force and stale:
                    return dict(stale)
                raise
        if match_error is not None and not candidates and not force and stale:
            return dict(stale)
        aligned_row: dict[str, Any] | None = None
        special = video.get("episode_kind") == "sp"
        if not special and not candidates and titles:
            # 过滤式搜索零命中: 季内集号与 dandanplay 絕對/話数错位时,
            # 用季内相对集号对齐(通用规则, 非特定标题匹配)。
            aligned = await self._season_aligned_candidates(titles, episode, video)
            if aligned:
                candidates = aligned
                aligned_row = aligned[0]
        candidates = list({int(item["episode_id"]): item for item in candidates}.values())
        selected: dict[str, Any] | None = None
        if unique_match:
            selected = candidates[0]
        elif candidates and not special:
            # A title + TV ordinal is not evidence for a special. Keep the
            # choices available for manual selection when file matching fails.
            ranked = sorted(((self._score(item, titles, episode), item) for item in candidates), key=lambda pair: pair[0], reverse=True)
            candidates = [item for _, item in ranked]
            selected = aligned_row or self.exact_episode(candidates, titles, episode)
        value = {
            "match_version": _MATCH_VERSION,
            "state": "matched" if selected else "needs_selection" if candidates else "unmatched",
            "selected": selected,
            "candidates": candidates[:20],
            "matched_at": now,
        }
        # Preserve saved manual choices when a better match replaces the list.
        visible_ids = {item["episode_id"] for item in candidates[:20]}
        previous_choices = {item["episode_id"]: item for item in self._resolution_candidates(previous)
                            if item.get("episode_id") not in visible_ids}
        previous_choices.update({item["episode_id"]: item for item in filename_candidates
                                 if item["episode_id"] not in visible_ids})
        if previous_choices:
            value["filename_candidates"] = list(previous_choices.values())[-40:]
        ttl = HARD_TTL_SECONDS if selected else PENDING_MATCH_TTL_SECONDS
        with measure("match_store"):
            self.repository.set_cache("dandan_match", fingerprint, value, expires_at=now + ttl)
        return value

    @timed_stage("comments_refresh")
    async def _refresh_comments(
        self,
        episode_id: int,
        *,
        force_full: bool = False,
        observed_updated_at: float = 0,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        key = str(int(episode_id))
        lock = await self._lock(f"comments:{key}")
        async with lock:
            current = self.repository.get_cache_entry("dandan_comments", key)
            cached = _cached_comments(current, episode_id)
            if (
                not force_refresh
                and cached is not None
                and current
                and float(current.get("expires_at") or 0) > time.time()
                and float(current.get("ts") or 0) > observed_updated_at
            ):
                return dict(cached)
            previous_ts = float((current or {}).get("ts") or 0)
            lease_owner = f"danmaku:{os.getpid()}:{time.time_ns()}"
            if not self.repository.acquire_lease(f"danmaku-comments:{key}", lease_owner, 45):
                # 200 * 0.25s = 50s covers the full 45s lease TTL held by a
                # competing refresher before its cache write becomes visible.
                with measure("lease_wait"):
                    for _attempt in range(200):
                        await asyncio.sleep(0.25)
                        refreshed = self.repository.get_cache_entry("dandan_comments", key)
                        if refreshed and float(refreshed.get("ts") or 0) > previous_ts:
                            replacement = _cached_comments(refreshed, episode_id)
                            if replacement is not None and float(refreshed.get("expires_at") or 0) > time.time():
                                return dict(replacement)
                    raise DandanplayError("Timed out waiting for the danmaku cache")
            try:
                # Full snapshots are authoritative, including removals. Only an
                # incremental response can be combined with previous rows.
                existing = [] if force_full or cached is None else cached["comments"]
                from_id = max((row["cid"] for row in existing if row["cid"] > 0), default=0)
                payload = await self.client().comments(episode_id, from_id=from_id)
                with measure("comments_merge"):
                    rows = payload.get("comments")
                    if not isinstance(rows, list):
                        raise DandanplayError("Invalid danmaku response")
                    parsed = [
                        item
                        for row in rows[: MAX_COMMENTS * 2]
                        if isinstance(row, dict)
                        if (item := parse_comment(row))
                    ]
                    merged = {item["cid"]: item for item in existing}
                    for item in parsed:
                        merged[int(item["cid"])] = item
                    comments = sorted(
                        merged.values(),
                        key=lambda item: (float(item.get("time") or 0), int(item.get("cid") or 0)),
                    )[:MAX_COMMENTS]
                now = time.time()
                value = {
                    "episode_id": episode_id,
                    "comments": comments,
                    "count": len(comments),
                    "fetched_at": now,
                }
                with measure("comments_store"):
                    self.repository.set_cache("dandan_comments", key, value, expires_at=now + HARD_TTL_SECONDS)
                return value
            finally:
                self.repository.release_lease(f"danmaku-comments:{key}", lease_owner)

    def _display_snapshot(
        self, episode_id: int, entry: dict[str, Any] | None, *, rechecking_match: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Show existing rows during revalidation without extending either cache's lifetime."""
        if not entry:
            return None
        value = _cached_comments(entry, episode_id)
        if value is None:
            return None
        now = time.time()
        expired = float(entry.get("expires_at") or 0) <= now
        if (expired or rechecking_match) and not value["comments"]:
            return None
        updated_at = float(entry.get("ts") or 0)
        age = max(0.0, now - updated_at)
        refresh = expired or age >= SOFT_TTL_SECONDS
        if refresh:
            self._spawn_comment_refresh(episode_id, updated_at, full=expired)
        return dict(value), {
            "hit": True, "age_seconds": int(age), "stale": refresh or rechecking_match,
            "refreshing": refresh or rechecking_match, "expires_at": entry.get("expires_at"),
        }

    @timed_stage("comments")
    async def _comments(
        self, episode_id: int, *, force: bool = False, playback: bool = False,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        entry = self.repository.get_cache_entry("dandan_comments", str(int(episode_id)))
        now = time.time()
        valid = bool(entry and float(entry.get("expires_at") or 0) > now)
        if not force and (valid or playback):
            snapshot = self._display_snapshot(episode_id, entry)
            if snapshot is not None:
                return snapshot
        observed_updated_at = float((entry or {}).get("ts") or 0)
        try:
            value = await self._refresh_comments(
                episode_id,
                force_full=force or not valid,
                observed_updated_at=observed_updated_at,
                force_refresh=force,
            )
        except DandanplayError as exc:
            stale_value = _cached_comments(entry, episode_id)
            if not force and stale_value is not None:
                return dict(stale_value), {
                    "hit": True,
                    "age_seconds": int(max(0.0, now - float((entry or {}).get("ts") or 0))),
                    "stale": True,
                    "refreshing": False,
                    "expires_at": (entry or {}).get("expires_at"),
                    "error": str(exc),
                }
            raise
        return value, {"hit": False, "age_seconds": 0, "stale": False, "expires_at": now + HARD_TTL_SECONDS}

    def _selected(
        self, user_id: str, fingerprint: str, match: dict[str, Any], *, require_current: bool = False,
    ) -> dict[str, Any] | None:
        with measure("preferences"):
            preferences = self.repository.get_preferences(user_id)
        raw_overrides = preferences.get("danmaku_matches")
        overrides: dict[str, Any] = raw_overrides if isinstance(raw_overrides, dict) else {}
        if require_current and not _current_match(match):
            return None
        if fingerprint in overrides:
            # Never silently replace a viewer's unresolved manual destination.
            override_id = overrides[fingerprint]
            if not isinstance(override_id, (int, str)) or isinstance(override_id, bool):
                return None
            return next((item for item in self._resolution_candidates(match)
                         if str(item["episode_id"]) == str(override_id)), None)
        selected = match.get("selected")
        return selected if isinstance(selected, dict) and _valid_choice(selected) else None

    async def send_episode_id(
        self, user_id: str, bangumi_id: int, episode: float, file_index: int, episode_kind: str,
    ) -> int | None:
        """Use the viewer's exact media selection. Sending never needs comment downloads."""
        if not self.config().configured:
            return None
        video, path, fingerprint = await self._video(bangumi_id, episode, file_index, episode_kind)
        await self._match(bangumi_id, episode, video, path, fingerprint)
        # _match may return an expired fallback on provider failure. Only a
        # confirmed, still-live match can establish a posting destination.
        entry = self.repository.get_cache_entry("dandan_match", fingerprint)
        if not entry or float(entry.get("expires_at") or 0) <= time.time() or not _current_match(entry["value"]):
            return None
        selected = self._selected(user_id, fingerprint, entry["value"], require_current=True)
        if not selected:
            return None
        return int(selected["episode_id"])

    @traced_request
    async def get(
        self,
        user_id: str,
        bangumi_id: int,
        episode: float,
        file_index: int,
        *,
        force: bool = False,
        background: bool = False,
        episode_kind: str = "tv",
    ) -> dict[str, Any]:
        config = self.config()
        if not config.configured:
            return {"ok": True, "state": "disabled", "comments": [], "count": 0, "message": "弹幕服务尚未配置"}
        video, path, fingerprint = await self._video(bangumi_id, episode, file_index, episode_kind)
        match = None
        if not force:
            cached = self.repository.get_cache_entry("dandan_match", fingerprint)
            current = (cached or {}).get("value")
            if isinstance(current, dict) and _current_match(current):
                if float((cached or {}).get("expires_at") or 0) > time.time():
                    match = current
                else:
                    # An unresolved manual override must never fall through to
                    # another user's automatic target on this display path.
                    previous = self._selected(user_id, fingerprint, current, require_current=True)
                    if previous and int(previous.get("episode_id") or 0) > 0:
                        prior_id = int(previous["episode_id"])
                        entry = self.repository.get_cache_entry("dandan_comments", str(prior_id))
                        snapshot = self._display_snapshot(prior_id, entry, rechecking_match=True)
                        if snapshot is not None:
                            self._spawn_background_match(fingerprint, bangumi_id, episode, video, path, force=False)
                            return self._ready(previous, *snapshot)
            if match is None and background:
                self._spawn_background_match(fingerprint, bangumi_id, episode, video, path, force=False)
                return {
                    "ok": True,
                    "state": "matching",
                    "comments": [],
                    "count": 0,
                    "message": "正在后台匹配弹幕库，稍候自动显示…",
                }
        if match is None:
            match = await self._match(bangumi_id, episode, video, path, fingerprint, force=force)
        selected = self._selected(user_id, fingerprint, match)
        if not selected:
            state = "needs_selection" if match.get("state") == "matched" else match.get("state") or "unmatched"
            return {"ok": True, "state": state, "comments": [], "count": 0, "candidates": self._resolution_candidates(match)[:20]}
        comments, cache = await self._comments(int(selected["episode_id"]), force=force, playback=True)
        return self._ready(selected, comments, cache)

    @staticmethod
    def _ready(selected: dict[str, Any], comments: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
        shift = float(selected.get("shift") or 0)
        with measure("shift"):
            shifted = [{**item, "time": round(max(0.0, float(item.get("time") or 0) + shift), 3)} for item in comments.get("comments") or []]
        return {
            "ok": True,
            "state": "ready",
            "episode_id": int(selected["episode_id"]),
            "match": {key: selected.get(key) for key in ("anime_title", "episode_title", "shift")},
            "comments": shifted,
            "count": len(shifted),
            "cache": cache,
        }

    async def choose_match(self, user_id: str, bangumi_id: int, episode: float, file_index: int, episode_id: int,
                           *, episode_kind: str = "tv") -> dict[str, Any]:
        _video, _path, fingerprint = await self._video(bangumi_id, episode, file_index, episode_kind)
        entry = self.repository.get_cache_entry("dandan_match", fingerprint)
        candidates = self._resolution_candidates((entry or {}).get("value") or {})
        if not any(int(item.get("episode_id") or 0) == episode_id for item in candidates):
            raise ValueError("episode_id is not a candidate for this video")
        with measure("preferences"):
            preferences = self.repository.get_preferences(user_id)
        raw_overrides = preferences.get("danmaku_matches")
        overrides: dict[str, Any] = dict(raw_overrides) if isinstance(raw_overrides, dict) else {}
        overrides[fingerprint] = int(episode_id)
        if len(overrides) > 500:
            overrides = dict(list(overrides.items())[-500:])
        self.repository.patch_preferences(user_id, {"danmaku_matches": overrides})
        return await self.get(user_id, bangumi_id, episode, file_index, episode_kind=episode_kind)

    async def test(self) -> dict[str, Any]:
        payload, _generated_at = self.repository.load_status()
        for item in (payload or {}).get("items") or []:
            for episode in item.get("episode_statuses") or []:
                files = episode.get("video_files") or []
                if files:
                    started = time.perf_counter()
                    result = await self.get(
                        "__settings_test__",
                        int(item.get("id") or 0),
                        float(episode.get("episode") or 0),
                        int(files[0].get("index") or 0),
                        force=True,
                    )
                    return {"ok": result.get("state") == "ready", "state": result.get("state"), "count": result.get("count", 0), "elapsed_ms": int((time.perf_counter() - started) * 1000)}
        raise DandanplayError("No playable video is available for testing")

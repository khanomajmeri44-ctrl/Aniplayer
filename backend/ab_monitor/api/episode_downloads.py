"""Episode download progress routes (live qB status + catalog snapshot)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import PurePosixPath
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from ..capabilities.web import WebRuntime
from ..downloads.episode_status import assemble_status, live_episode_tasks, merge_tasks, task_progress
from ..persistence.clock import now_iso
from ..rules.folder_identity import is_extra_release, is_hardsub_staging
from ..rules.media_formats import VIDEO_EXTENSIONS, video_extension
from ..rules.sources import qb_media_is_processing_or_failed
from ..rules.torrent_deletion import qb_media_path

LOG = logging.getLogger("ab_monitor.episode_downloads")


def _catalog_payload(rt: WebRuntime) -> dict[str, Any]:
    persisted, generated_at = rt.repository.load_status()
    if isinstance(persisted, dict) and persisted.get("items") is not None:
        revision = (generated_at, rt.repository.media_revision())
        return (
            rt.media_library.enrich_cached(persisted, revision)
            if rt.media_library is not None and revision
            else rt.media_library.enrich_catalog(persisted)
            if rt.media_library is not None
            else persisted
        )
    return rt.web_catalog.source.snapshot(refresh_now=False, force_refresh=False)


def _live_progress(
    rt: WebRuntime,
    episode_row: dict[str, Any],
    item: dict[str, Any],
    episode: float,
    torrents_at_destination: list[dict[str, Any]],
    live_by_hash: dict[str, dict[str, Any]],
    file_rows: dict[str, dict[int, dict[str, Any]]],
) -> dict[str, Any]:
    cached_tasks = [
        dict(row)
        for row in episode_row.get("qb_tasks") or []
        if isinstance(row, dict) and row.get("hash")
    ]
    primary_hash = str(episode_row.get("primary_qb_hash") or "").lower()
    if primary_hash and not any(str(row.get("hash") or "").lower() == primary_hash for row in cached_tasks):
        cached_tasks.append({"hash": primary_hash})

    kind = str(episode_row.get("episode_kind") or "tv")
    destination = item.get("save_path")
    associated = live_episode_tasks(
        torrents_at_destination, destination, episode, episode_kind=kind,
        save_path_matches=lambda _task, _target: True,
    )

    def inventory(live: dict[str, Any]) -> dict[int, dict[str, Any]]:
        digest = str(live.get("hash") or "").lower()
        if digest not in file_rows:
            try:
                files = rt.download_status.files(digest)
                children = rt.download_status.entries(live, files)
                # File priority controls skip/keep; the API's priority is
                # the torrent queue position. qB does not expose per-file speed.
                # Only one selected unfinished file can own the torrent's speed.
                pending = [row for row in files if row.get("priority") != 0 and task_progress(row) < 1]
                file_rows[digest] = {
                    row["file_index"]: {
                        **row, "_file_priority": row.get("priority"), "priority": live.get("priority"),
                        "dlspeed": live.get("dlspeed") if len(pending) == 1 and pending[0].get("index") == row["file_index"] else 0,
                        "_shared_speed": len(pending) > 1 and task_progress(row) < 1,
                    }
                    for row in children if type(row.get("file_index")) is int
                }
            except Exception:
                LOG.debug("episode download file lookup failed hash=%s", digest, exc_info=True)
                file_rows[digest] = {}
        return file_rows[digest]

    tasks: list[dict[str, Any]] = []
    matched_hash = False
    cached_hashes = {str(row["hash"]).lower() for row in cached_tasks}
    unindexed = [row for row in associated if str(row.get("hash") or "").lower() not in cached_hashes]
    for cached in (*cached_tasks, *unindexed):
        info_hash = str(cached.get("hash") or "").lower()
        live = live_by_hash.get(info_hash)
        if not live:
            tasks.append(cached)
            continue

        file_index = cached.get("file_index")
        children = inventory(live)
        if file_index is None:
            # Before catalog refresh, an episode can be bound only to the
            # torrent. Its selected video may finish while extras still download.
            videos = [
                row for row in children.values()
                if video_extension(PurePosixPath(row["name"])) in VIDEO_EXTENSIONS
                and not is_extra_release(row["name"], allow_numbered_specials=kind == "sp")
                and not is_hardsub_staging(row["name"])
            ]
            matched_files = live_episode_tasks(
                videos, destination, episode, episode_kind=kind,
                save_path_matches=lambda _task, _target: True,
            )
            if matched_files:
                tasks.extend(row for row in matched_files if row["_file_priority"] != 0)
            else:
                tasks.append({**cached, **live})
            matched_hash = True
            continue

        child = children.get(int(file_index))
        if child is not None:
            if child["_file_priority"] != 0:
                tasks.append(child)
            matched_hash = True
        elif qb_media_is_processing_or_failed(live.get("state")):
            # Retain the last per-file byte count when only the parent is known.
            tasks.append({**cached, "state": live["state"], "dlspeed": 0})
            matched_hash = True
        else:
            tasks.append(cached)

    return {"tasks": merge_tasks(tasks), "has_live": matched_hash}


def _subscription_item_hashes(item: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Return (explicit_hashes, rss_hashes) known for one catalog item."""
    explicit: set[str] = set()
    rss_only: set[str] = set()
    for kind in ("tv", "sp"):
        for row in _episode_rows(item, kind):
            if not isinstance(row, dict):
                continue
            primary = str(row.get("primary_qb_hash") or "").lower().strip()
            if primary:
                explicit.add(primary)
            for task in row.get("qb_tasks") or []:
                if isinstance(task, dict):
                    digest = str(task.get("hash") or "").lower().strip()
                    if digest:
                        explicit.add(digest)
            retry_hash = str(row.get("retry_source_hash") or "").lower().strip()
            if retry_hash:
                rss_only.add(retry_hash)
            for link in row.get("torrent_links") or []:
                if isinstance(link, dict):
                    digest = str(link.get("hash") or "").lower().strip()
                    if digest:
                        rss_only.add(digest)
    torrents_meta = item.get("torrents")
    if isinstance(torrents_meta, dict):
        for row in torrents_meta.get("rows") or []:
            if not isinstance(row, dict):
                continue
            for value in (row.get("hash"), row.get("qb_hash"), (row.get("qb") or {}).get("hash") if isinstance(row.get("qb"), dict) else None):
                digest = str(value or "").lower().strip()
                if digest:
                    explicit.add(digest)
    return explicit, rss_only


def _allowed_destination_hashes(
    rt: WebRuntime,
    payload: dict[str, Any],
    bangumi_id: int,
    item: dict[str, Any],
) -> set[str] | None:
    """When multiple subscriptions share one save_path, return hashes owned by ``item``.

    Returns ``None`` when ``item`` is the sole subscription using its save_path.
    """
    destination = item.get("save_path")
    if qb_media_path(destination) is None:
        return None
    siblings = [
        other for other in payload.get("items") or []
        if isinstance(other, dict)
        and int(other.get("id") or 0) not in {0, bangumi_id}
        and other.get("media_item_id") is None
        and qb_media_path(other.get("save_path")) is not None
        and rt.download_status.save_path_matches(other.get("save_path"), destination)
    ]
    if not siblings:
        return None
    own_explicit, own_rss = _subscription_item_hashes(item)
    sibling_explicit: set[str] = set()
    sibling_rss: set[str] = set()
    for sibling in siblings:
        exp, rss = _subscription_item_hashes(sibling)
        sibling_explicit.update(exp)
        sibling_rss.update(rss)
    return (own_explicit - sibling_explicit) | (own_rss - sibling_explicit - sibling_rss)


def _torrents_for_item(
    rt: WebRuntime,
    payload: dict[str, Any],
    bangumi_id: int,
    item: dict[str, Any],
    torrents: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    destination = item.get("save_path")
    if qb_media_path(destination) is None:
        return []
    at_destination = [
        row for row in torrents if rt.download_status.save_path_matches(row.get("save_path"), destination)
    ]
    allowed_hashes = _allowed_destination_hashes(rt, payload, bangumi_id, item)
    if allowed_hashes is None:
        return at_destination
    return [row for row in at_destination if str(row.get("hash") or "").lower() in allowed_hashes]


def _download_rows(
    rt: WebRuntime,
    payload: dict[str, Any],
    bangumi_id: int,
    item: dict[str, Any],
    episodes: list[tuple[str, float, dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    try:
        torrents = [row for row in rt.download_status.torrents() if isinstance(row, dict)]
    except Exception:
        LOG.debug("episode download live qB read failed", exc_info=True)
        torrents = []
    by_hash = {str(row["hash"]).lower(): row for row in torrents if row.get("hash")}
    at_destination = _torrents_for_item(rt, payload, bangumi_id, item, torrents)
    file_rows: dict[str, dict[int, dict[str, Any]]] = {}
    now = now_iso()
    result: dict[str, dict[str, Any]] = {}
    for kind, episode, row in episodes:
        live = _live_progress(rt, {**row, "episode_kind": kind}, item, episode, at_destination, by_hash, file_rows)
        # A replacement can arrive before the catalog drops its predecessor.
        # Keep snapshot fallback and prioritize behavior separate from live display.
        tasks = live["tasks"]
        if live["has_live"]:
            tasks = [task for task in tasks if str(task.get("hash") or "").lower() in by_hash]
        result[f"{kind}:{episode:g}"] = {
            "ok": True, "bangumi_id": bangumi_id, "episode": episode, "updated_at": now,
            **assemble_status(row, tasks, rt.download_status.aggregate, has_live=live["has_live"]),
        }
    return result


def _catalog_item_from_payload(payload: dict[str, Any], bangumi_id: int) -> dict[str, Any]:
    return next(
        (row for row in payload.get("items") or [] if isinstance(row, dict) and int(row.get("id") or 0) == bangumi_id),
        {},
    )


def _episode_rows(item: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    return item.get("special_episode_statuses" if kind == "sp" else "episode_statuses") or []


def _incomplete_episode_hashes(tasks: list[dict[str, Any]], episode_row: dict[str, Any]) -> list[str]:
    """Return incomplete torrent hashes for one episode from live + snapshot tasks."""
    target_hashes: list[str] = []
    completed_hashes: set[str] = set()
    for task in tasks:
        if not isinstance(task, dict):
            continue
        hash_value = str(task.get("hash") or "").lower().strip()
        if not hash_value:
            continue
        if task_progress(task) >= 0.999 and not qb_media_is_processing_or_failed(task.get("state")):
            completed_hashes.add(hash_value)
            continue
        if hash_value not in target_hashes:
            target_hashes.append(hash_value)
    primary = str(episode_row.get("primary_qb_hash") or "").lower().strip()
    if primary and primary not in target_hashes and primary not in completed_hashes:
        target_hashes.append(primary)
    return target_hashes


def build_episode_downloads_router(
    runtime: Callable[..., WebRuntime],
    monitor_view: Callable[..., Any],
    prioritize_view: Callable[..., Any] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v1/library")

    @router.get("/{bangumi_id}/episodes/{episode}/download")
    async def episode_download_status(
        bangumi_id: int,
        episode: float,
        kind: Literal["tv", "sp"] = "tv",
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(monitor_view),
    ) -> dict[str, Any]:
        if bangumi_id <= 0 or not 0 <= episode <= 100_000:
            raise HTTPException(status_code=422, detail="invalid episode")

        payload = await asyncio.to_thread(_catalog_payload, rt)
        item = _catalog_item_from_payload(payload, bangumi_id)
        episode_row = next(
            (
                row
                for row in _episode_rows(item, kind)
                if row.get("episode") == episode == 0 or rt.download_status.same_episode(row.get("episode"), episode)
            ),
            None,
        )
        if not episode_row:
            raise HTTPException(status_code=404, detail="episode not found")

        rows = await asyncio.to_thread(_download_rows, rt, payload, bangumi_id, item, [(kind, episode, episode_row)])
        return rows[f"{kind}:{episode:g}"]

    @router.get("/{bangumi_id}/episode-downloads")
    async def page_episode_downloads(
        bangumi_id: int,
        selected: list[str] = Query(default=[]),
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(monitor_view),
    ) -> dict[str, Any]:
        payload = await asyncio.to_thread(_catalog_payload, rt)
        item = _catalog_item_from_payload(payload, bangumi_id)
        if not item:
            raise HTTPException(status_code=404, detail="番剧不存在")
        wanted = set(selected)
        rows = []
        for kind in ("tv", "sp"):
            for row in _episode_rows(item, kind):
                if row.get("episode") is None:
                    continue
                episode = float(row["episode"])
                if (f"{kind}:{episode:g}" in wanted or row.get("status") == "downloading"
                        or (row.get("status") == "complete" and row.get("playable") is False)):
                    rows.append((kind, episode, row))
        statuses = await asyncio.to_thread(_download_rows, rt, payload, bangumi_id, item, rows) if rows else {}
        return {"ok": True, "episodes": statuses}

    @router.post("/{bangumi_id}/episodes/{episode}/prioritize")
    async def prioritize_episode(
        bangumi_id: int,
        episode: float,
        kind: Literal["tv", "sp"] = "tv",
        rt: WebRuntime = Depends(runtime),
        _user: dict[str, Any] = Depends(prioritize_view or monitor_view),
    ) -> dict[str, Any]:
        """把该集的 qB 任务排到下载队列最前(独立权限 download.priority)。

        只允许操作归属于这一集的未完成任务(快照绑定 + 同目录下已验证归属的
        实时任务), 防止用任意 hash 操纵无关任务或共享目录里的其他季任务。
        """
        if bangumi_id <= 0 or not 0 <= episode <= 100_000:
            raise HTTPException(status_code=422, detail="invalid episode")
        payload = await asyncio.to_thread(_catalog_payload, rt)
        item = _catalog_item_from_payload(payload, bangumi_id)
        episode_row = next(
            (
                row
                for row in _episode_rows(item, kind)
                if row.get("episode") == episode == 0 or rt.download_status.same_episode(row.get("episode"), episode)
            ),
            None,
        )
        if not episode_row:
            raise HTTPException(status_code=404, detail="episode not found")
        try:
            torrents = [row for row in await asyncio.to_thread(rt.download_status.torrents) if isinstance(row, dict)]
        except Exception:
            torrents = []
        live_by_hash = {str(row["hash"]).lower(): row for row in torrents if row.get("hash")}
        at_destination = _torrents_for_item(rt, payload, bangumi_id, item, torrents)
        live = await asyncio.to_thread(
            _live_progress,
            rt,
            {**episode_row, "episode_kind": kind},
            item,
            episode,
            at_destination,
            live_by_hash,
            {},
        )
        target_hashes = _incomplete_episode_hashes(live["tasks"], episode_row)
        if not target_hashes:
            raise HTTPException(status_code=409, detail="这一集没有进行中的下载任务")
        prioritized: list[str] = []
        resumed: list[str] = []
        completed_live = 0
        for hash_value in target_hashes:
            row = live_by_hash.get(hash_value)
            if row is None:
                continue
            if task_progress(row) >= 0.999 and not qb_media_is_processing_or_failed(row.get("state")):
                completed_live += 1
                continue
            await asyncio.to_thread(rt.downloads.qb.top_priority, hash_value)
            prioritized.append(hash_value)
            if str(row.get("state") or "") in {"pausedDL", "stoppedDL", "error"}:
                await asyncio.to_thread(rt.downloads.qb.resume, hash_value)
                resumed.append(hash_value)
        if not prioritized:
            if completed_live:
                raise HTTPException(status_code=409, detail="这一集没有进行中的下载任务")
            raise HTTPException(status_code=409, detail="qB 中找不到这些任务，可能已被清理")
        LOG.info("episode prioritize bangumi=%s episode=%s kind=%s hashes=%s resumed=%s", bangumi_id, episode, kind, prioritized, resumed)
        return {"ok": True, "bangumi_id": bangumi_id, "episode": episode, "prioritized": prioritized, "resumed": resumed}

    return router

"""Expired, usable comments must not put network retries on the playback path."""
from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from ab_monitor.integrations.dandanplay import DandanplayError
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.danmaku import _MATCH_VERSION, HARD_TTL_SECONDS, DanmakuService, video_fingerprint
from test_danmaku import FakeMonitor, danmaku_ports


def library(tmp_path: Path, *, stale_match=True, stale_comments=True, episode_kind="tv", version=_MATCH_VERSION):
    root = tmp_path / "episode.mkv"
    root.write_bytes(b"test clip")
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    monitor = FakeMonitor(tmp_path, root)
    ports = replace(danmaku_ports(monitor), video=lambda series, ep, file, kind="tv": monitor.video_payload(series, ep, file))
    fingerprint = ("sp:" if episode_kind == "sp" else "") + video_fingerprint(root)
    now = time.time()
    a, b = {"episode_id": 31, "shift": 1.5}, {"episode_id": 89, "shift": -1}
    repo.set_cache("dandan_match", fingerprint, {
        "match_version": version, "state": "matched", "selected": a, "candidates": [a], "filename_candidates": [b],
    }, expires_at=now + (-20 if stale_match else 3600))
    for item in (a, b):
        key = item["episode_id"]
        repo.set_cache("dandan_comments", str(key), {
            "episode_id": key, "comments": [{"text": f"local {key}", "time": 2, "cid": 4}],
        }, expires_at=now + (-10 if stale_comments else 3600), ts=now - (HARD_TTL_SECONDS + 10 if stale_comments else 300))
    return repo, ports, fingerprint


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize(("stale_match", "stale_comments"), [(True, False), (False, True), (True, True)])
def test_show_while_revalidating_without_waiting_or_duplicate_downloads(
    tmp_path, monkeypatch, background, stale_match, stale_comments,
):
    repo, ports, _ = library(tmp_path, stale_match=stale_match, stale_comments=stale_comments)

    async def run():
        blocker = asyncio.Event()
        hits = []

        async def matching(*args, **kwargs):
            hits.append("match")
            await blocker.wait()

        async def comments(episode_id, *, force_full, **kwargs):
            assert force_full and episode_id == 31
            hits.append("comments")
            await blocker.wait()

        async with httpx.AsyncClient() as client:
            service = DanmakuService(repo, ports, client)
            if stale_match:
                monkeypatch.setattr(service, "_match", matching)
            monkeypatch.setattr(service, "_refresh_comments", comments)
            try:
                queries = asyncio.gather(*(service.get("owner", 10, 4, 0, background=background) for _ in range(6)))
                results = await asyncio.wait_for(queries, 1.5)
                await asyncio.sleep(0)
                for result in results:
                    assert result["state"] == "ready" and result["count"] == 1
                    assert result["cache"]["hit"] and result["cache"]["stale"] and result["cache"]["refreshing"]
                    assert result["comments"][0] == {"time": 3.5, "text": "local 31", "cid": 4}
                assert sorted(hits) == ["comments"] * int(stale_comments) + ["match"] * int(stale_match)
            finally:
                await service.close()
            assert not service._tasks and not service._background_matches and not service._background_refreshes

    asyncio.run(run())


@pytest.mark.parametrize("kind", ["tv", "sp"])
def test_reuse_is_bound_to_current_file_kind_and_viewer(tmp_path, monkeypatch, kind):
    repo, ports, fingerprint = library(tmp_path, episode_kind=kind)
    repo.patch_preferences("viewer", {"danmaku_matches": {fingerprint: 89}})

    async def run():
        waiting = asyncio.Event()
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repo, ports, client)
            monkeypatch.setattr(service, "_match", lambda *a, **kw: waiting.wait())
            monkeypatch.setattr(service, "_refresh_comments", lambda *a, **kw: waiting.wait())
            try:
                for who, expected_id, position in [("viewer", 89, 1), ("guest", 31, 3.5)]:
                    result = await service.get(who, 10, 4, 0, episode_kind=kind, background=True)
                    assert result["episode_id"] == expected_id
                    assert result["comments"][0]["time"] == position
                changed = "sp" if kind == "tv" else "tv"
                assert (await service.get("viewer", 10, 4, 0, episode_kind=changed, background=True))["state"] == "matching"
                (tmp_path / "episode.mkv").write_bytes(b"different source")
                assert (await service.get("viewer", 10, 4, 0, episode_kind=kind, background=True))["state"] == "matching"
            finally:
                await service.close()

    asyncio.run(run())


@pytest.mark.parametrize("invalid", ["format", "empty", "different", "override", "invalid-row"])
def test_invalid_or_ambiguous_snapshot_still_requires_matching(tmp_path, monkeypatch, invalid):
    repo, ports, fingerprint = library(tmp_path, version=-1 if invalid == "format" else _MATCH_VERSION)
    if invalid == "override":
        repo.patch_preferences("viewer", {"danmaku_matches": {fingerprint: 456}})
    if invalid in {"empty", "different", "invalid-row"}:
        repo.set_cache("dandan_comments", "31", {
            "episode_id": 11 if invalid == "different" else 31,
            "comments": [] if invalid == "empty" else ["not a row"] if invalid == "invalid-row" else [{"text": "wrong"}],
        }, expires_at=time.time() - 10)

    async def run():
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repo, ports, client)
            monkeypatch.setattr(service, "_match", lambda *a, **kw: asyncio.sleep(0))
            try:
                result = await service.get("viewer", 10, 4, 0, background=True)
                assert result["state"] == "matching" and not result["comments"]
            finally:
                await service.close()

    asyncio.run(run())


def test_offline_replay_does_not_extend_expiry_authorize_send_or_hide_force_error(tmp_path, monkeypatch):
    repo, ports, fingerprint = library(tmp_path)
    prior = repo.get_cache_entry("dandan_match", fingerprint)
    comments = repo.get_cache_entry("dandan_comments", "31")

    async def failed(*args, **kwargs):
        raise DandanplayError("No upstream")

    async def run():
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repo, ports, client)
            monkeypatch.setattr(service, "_refresh_comments", failed)
            monkeypatch.setattr(service, "_match_request", lambda *a, **kw: asyncio.sleep(0, result={}))
            monkeypatch.setattr(service, "_titles", lambda *a: [])
            monkeypatch.setattr("ab_monitor.integrations.dandanplay.DandanplayClient.match", failed)
            try:
                assert (await service.get("viewer", 10, 4, 0))["state"] == "ready"
                await asyncio.gather(*service._tasks, return_exceptions=True)
                assert await service.send_episode_id("viewer", 10, 4, 0, "tv") is None
                with pytest.raises(DandanplayError):
                    await service.get("viewer", 10, 4, 0, force=True)
                assert repo.get_cache_entry("dandan_match", fingerprint) == prior
                assert repo.get_cache_entry("dandan_comments", "31") == comments
            finally:
                await service.close()

    asyncio.run(run())


@pytest.mark.parametrize("bad", ["time", "cid", "identity", "selection", "text", "rows", "shift"])
def test_malformed_snapshots_are_neither_shown_nor_merged(tmp_path, monkeypatch, bad):
    repo, ports, key = library(tmp_path, stale_match=False)
    value = repo.get_cache_entry("dandan_comments", "31")["value"]
    match = repo.get_cache_entry("dandan_match", key)["value"]
    if bad == "identity":
        value["episode_id"] = 200
    elif bad == "rows":
        value["comments"] = "bad"
    elif bad in ("selection", "shift"):
        match["selected"]["episode_id" if bad == "selection" else "shift"] = "nan"
        repo.set_cache("dandan_match", key, match, expires_at=time.time() + 1800)
    else:
        value["comments"][0][bad] = {"time": "nan", "cid": "broken", "text": ["bad"]}[bad]
    repo.set_cache("dandan_comments", "31", value, expires_at=time.time() - 10)

    async def run():
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repo, ports, client)
            monkeypatch.setattr(service, "_match_request", lambda *a: asyncio.sleep(0, result={}))
            monkeypatch.setattr(service, "_titles", lambda *a: [])

            async def down(*args, **kwargs):
                raise DandanplayError("offline")

            monkeypatch.setattr("ab_monitor.integrations.dandanplay.DandanplayClient.comments", down)
            monkeypatch.setattr("ab_monitor.integrations.dandanplay.DandanplayClient.match", down)
            try:
                with pytest.raises(DandanplayError):
                    await service.get("visitor", 10, 4, 0)
                if bad not in ("selection", "shift"):
                    with pytest.raises(DandanplayError):
                        await service._comments(31)
                    monkeypatch.setattr("ab_monitor.integrations.dandanplay.DandanplayClient.comments", fresh_rows)
                    repaired = await service.get("visitor", 10, 4, 0)
                    assert [item["text"] for item in repaired["comments"]] == ["now 31"]
                    assert repaired["comments"][0]["time"] == 4.5
            finally:
                await service.close()

    asyncio.run(run())


async def fresh_rows(client, episode_id, *, from_id):
    assert from_id == 0
    return {"comments": [{"p": "3,1,0", "m": f"now {episode_id}", "cid": 7}]}


@pytest.mark.parametrize("force", [True, False])
@pytest.mark.parametrize("target", [31, 72])
def test_full_refresh_replaces_rows_and_rebinds_on_match_change(tmp_path, monkeypatch, force, target):
    repo, ports, key = library(tmp_path)
    repo.patch_preferences("manual", {"danmaku_matches": {key: 89}})

    async def rematch(*args, **kwargs):
        return {"isMatched": True, "matches": [{"episodeId": target, "shift": 0.25}]}

    async def run():
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repo, ports, client)
            monkeypatch.setattr(service, "_match_request", lambda *a: asyncio.sleep(0, result={}))
            monkeypatch.setattr("ab_monitor.integrations.dandanplay.DandanplayClient.match", rematch)
            monkeypatch.setattr("ab_monitor.integrations.dandanplay.DandanplayClient.comments", fresh_rows)
            try:
                first = await service.get("viewer", 10, 4, 0, force=force)
                if not force:
                    assert first["comments"][0]["text"] == "local 31"
                    await asyncio.gather(*service._tasks)
                    result = await service.get("viewer", 10, 4, 0)
                else:
                    result = first
                assert result["episode_id"] == target
                assert not result["cache"]["stale"]
                assert [(row["text"], row["time"]) for row in result["comments"]] == [(f"now {target}", 3.25)]
                assert await service.send_episode_id("viewer", 10, 4, 0, "tv") == target
                assert await service.send_episode_id("manual", 10, 4, 0, "tv") == 89
            finally:
                await service.close()

    asyncio.run(run())


def test_worker_allows_one_revalidation_period_and_expires_other_namespaces_on_time(tmp_path):
    from types import SimpleNamespace

    from ab_monitor.services.danmaku import SOFT_TTL_SECONDS
    from ab_monitor.worker import Worker

    repo, _, key = library(tmp_path)
    worker = SimpleNamespace(runtime=SimpleNamespace(repository=repo), last_cache_cleanup=0, owner="test")
    for ns in ("dandan_match", "dandan_comments", "agent_download_evidence_v1", "scan_probe_failure"):
        repo.set_cache(ns, "old", {}, expires_at=time.time() - SOFT_TTL_SECONDS - 10)
        repo.set_cache(ns, "recent", {}, expires_at=time.time() - 10)
    Worker.cleanup_cache(worker)
    assert repo.get_cache_entry("dandan_match", key)
    assert repo.get_cache_entry("dandan_comments", "31")
    for ns in ("dandan_match", "dandan_comments", "agent_download_evidence_v1", "scan_probe_failure"):
        assert repo.get_cache_entry(ns, "old") is None
        assert bool(repo.get_cache_entry(ns, "recent")) == ns.startswith("dandan_")


@pytest.mark.parametrize("choice", [0, "invalid", 567, True, {"broken": 1}])
def test_unknown_choice_never_reuses_other_viewers_destination(tmp_path, choice):
    repo, ports, key = library(tmp_path, stale_match=False, stale_comments=False)
    repo.patch_preferences("viewer", {"danmaku_matches": {key: choice}})

    async def run():
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repo, ports, client)
            try:
                result = await service.get("viewer", 10, 4, 0)
                assert result["state"] == "needs_selection" and not result["comments"]
                assert await service.send_episode_id("viewer", 10, 4, 0, "tv") is None
                assert (await service.get("guest", 10, 4, 0))["episode_id"] == 31
                assert await service.send_episode_id("guest", 10, 4, 0, "tv") == 31
            finally:
                await service.close()

    asyncio.run(run())


def test_background_refresh_cancel_releases_lease_and_does_not_write(tmp_path, monkeypatch):
    repo, ports, _ = library(tmp_path, stale_match=False)
    prior = repo.get_cache_entry("dandan_comments", "31")

    async def run():
        started = asyncio.Event()

        async def blocked(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr("ab_monitor.integrations.dandanplay.DandanplayClient.comments", blocked)
        async with httpx.AsyncClient() as client:
            service = DanmakuService(repo, ports, client)
            try:
                assert (await service.get("viewer", 10, 4, 0))["cache"]["refreshing"]
                await asyncio.wait_for(started.wait(), 2)
                assert not repo.acquire_lease("danmaku-comments:31", "another", 30)
            finally:
                await service.close()
            assert not service._tasks and not service._background_refreshes
            assert repo.acquire_lease("danmaku-comments:31", "another", 30)
            assert repo.get_cache_entry("dandan_comments", "31") == prior

    asyncio.run(run())

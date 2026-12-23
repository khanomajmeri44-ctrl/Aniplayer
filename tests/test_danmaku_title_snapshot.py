"""Reuse the selected item's full aliases without a second catalog projection."""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import replace

import httpx
import pytest
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.danmaku import DanmakuService, file_head_md5, video_fingerprint
from runtime_test_support import graph_for, publish_catalog_snapshot
from test_danmaku import FakeMonitor, danmaku_ports
from test_metadata_callers import config_for


def full_item(identifier=7):
    return {'id': identifier, 'title': '中文番剧', 'raw_title': 'Original Title',
            'bangumi_tv': {'subject': {'name_cn': '中文番剧', 'name': '独立した日本語タイトル'}}}


def provider(request):
    if request.url.path == '/api/v2/match':
        return httpx.Response(200, json={'isMatched': False, 'matches': [
            {'episodeId': 1234, 'animeTitle': '独立した日本語タイトル', 'episodeTitle': 'Episode 2', 'shift': 1.25}]})
    if request.url.path == '/api/v2/comment/1234':
        return httpx.Response(200, json={'comments': [{'cid': 1, 'p': '2,1,16777215,u', 'm': 'correct comment'}]})
    raise AssertionError(f'Unexpected provider request: {request.url.path}')


def test_complete_selected_item_preserves_alias_match_shift_without_catalog_refresh(tmp_path):
    path = tmp_path / '2.mkv'
    path.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    monitor = FakeMonitor(tmp_path, path)
    monitor.video_payload = lambda *_: {'file': {'path': path}, 'item': full_item()}
    def forbidden(_identifier):
        raise AssertionError('Selected item already contains the complete title snapshot')
    monitor.status_item_by_id = forbidden

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            try:
                result = await service.get('viewer', 7, 2, 0)
                assert result['state'] == 'ready' and result['episode_id'] == 1234
                assert result['comments'][0]['text'] == 'correct comment'
                assert result['comments'][0]['time'] == 3.25
            finally:
                await service.close()
    asyncio.run(run())


@pytest.mark.parametrize('snapshot', [None, {'id': 7, 'title': '中文番剧'}, full_item(8)])
def test_missing_partial_or_other_item_snapshot_keeps_catalog_fallback(tmp_path, snapshot):
    path = tmp_path / '2.mkv'
    path.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    monitor = FakeMonitor(tmp_path, path)
    monitor.video_payload = lambda *_: {'file': {'path': path}, 'item': snapshot}
    calls = []
    def catalog(identifier):
        calls.append(identifier)
        return full_item()
    monitor.status_item_by_id = catalog

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            try:
                first = await service.get('viewer', 7, 2, 0)
                second = await service.get('viewer', 7, 2, 0)
                assert first['episode_id'] == second['episode_id'] == 1234
                assert first['comments'] == second['comments']
                assert calls == [7]
            finally:
                await service.close()
    asyncio.run(run())


def test_actual_runtime_selection_provides_reusable_full_catalog_snapshot(tmp_path):
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    source = tmp_path / '2.mkv'
    source.write_bytes(b'video')
    graph_for(runtime).settings.downloads_host = tmp_path
    item = {**full_item(), 'local': {'paths': [str(tmp_path)], 'files': [
        {'kind': 'video', 'completed': True, 'episode': 2, 'relative': source.name}]},
        'episode_statuses': [{'episode': 2, 'status': 'complete'}]}
    publish_catalog_snapshot(runtime, {'items': [item]})
    graph_for(runtime).app_settings.update_from_payload(
        {'danmaku': {'enabled': True, 'app_id': 'test-app', 'app_secret_2': 'good', 'version': '1.0'}})
    def forbidden(_identifier):
        raise AssertionError('Runtime selected item must avoid a second projection')
    ports = replace(runtime.danmaku, catalog_item=forbidden, duration=lambda _: 1440.0)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            service = DanmakuService(runtime.repository, ports, client)
            try:
                result = await service.get('viewer', 7, 2, 0)
                assert result['state'] == 'ready' and result['episode_id'] == 1234
                assert result['comments'][0]['time'] == 3.25
            finally:
                await service.close()
    try:
        asyncio.run(run())
    finally:
        runtime.close()


def test_runtime_hardsub_matches_original_and_rechecks_old_wrong_cache(tmp_path):
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    original = tmp_path / "[VCB-Studio] Sora no Otoshimono [09][Hi10p_1080p][x264_flac].mkv"
    translated = original.with_name(f"[aniplayer硬翻]{original.name}")
    original.write_bytes(b"original media bytes")
    translated.write_bytes(b"re-encoded media bytes")
    graph_for(runtime).settings.downloads_host = tmp_path
    item = {"id": 1000000289, "title": "天降之物", "raw_title": "Sora no Otoshimono",
            "bangumi_tv": {"subject": {"name_cn": "天降之物", "name": "そらのおとしもの"}},
            "local": {"paths": [str(tmp_path)], "files": [
                {"kind": "video", "completed": True, "episode": 9, "relative": path.name}
                for path in (original, translated)
            ]},
            "episode_statuses": [{"episode": 9, "status": "complete"}]}
    publish_catalog_snapshot(runtime, {"items": [item]})
    graph_for(runtime).app_settings.update_from_payload(
        {"danmaku": {"enabled": True, "app_id": "test-app", "app_secret_2": "good", "version": "1.0"}})
    wrong = {"episode_id": 101, "anime_title": "天降之物 桃源乡计划", "episode_title": "第1话 OVA", "shift": 0}
    runtime.repository.set_cache("dandan_match", video_fingerprint(translated), {
        "state": "matched", "selected": wrong, "candidates": [wrong],
    }, expires_at=time.time() + 86400)
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == "/api/v2/match":
            body = json.loads(request.content)
            assert body["fileName"] == original.stem
            assert body["fileHash"] == file_head_md5(original)
            assert body["fileSize"] == original.stat().st_size
            return httpx.Response(200, json={"isMatched": True, "matches": [
                {"episodeId": 909, "animeTitle": "天降之物", "episodeTitle": "第9话", "shift": 1.25},
            ]})
        assert request.url.path == "/api/v2/comment/909"
        return httpx.Response(200, json={"comments": [{"cid": 4, "p": "8,1,255,u", "m": "episode 9"}]})

    async def run():
        def duration(path):
            assert path == original
            return 1440.0

        ports = replace(runtime.danmaku, duration=duration)
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            service = DanmakuService(runtime.repository, ports, client)
            first = await service.get("viewer", 1000000289, 9, 0)
            second = await service.get("viewer", 1000000289, 9, 0)
            assert first["episode_id"] == second["episode_id"] == 909
            assert second["comments"][0]["time"] == 9.25
            assert calls == ["/api/v2/match", "/api/v2/comment/909"]
            await service.close()

    try:
        asyncio.run(run())
    finally:
        runtime.close()

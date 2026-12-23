from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.danmaku import DanmakuService
from test_danmaku import FakeMonitor, danmaku_ports


def provider(request: httpx.Request) -> httpx.Response:
    if request.url.path == '/api/v2/match':
        return httpx.Response(200, json={'isMatched': True, 'matches': [
            {'episodeId': 1234, 'animeTitle': 'Private title', 'episodeTitle': '1', 'shift': 0},
        ]})
    return httpx.Response(200, json={'comments': [{'cid': 1, 'p': '1,1,16777215,u', 'm': 'Private comment'}]})


@pytest.mark.parametrize('operation', ['is_file', 'stat', 'resolve'])
def test_slow_nas_checks_allow_other_requests_to_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str) -> None:
    video = tmp_path / 'video.mkv'
    video.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    monitor = FakeMonitor(tmp_path, video)
    started, heartbeat = threading.Event(), threading.Event()
    observed: list[bool] = []
    original = getattr(Path, operation)

    def slow_check(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path == video:
            started.set()
            observed.append(heartbeat.wait(0.5))
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, operation, slow_check)

    async def run() -> Any:
        async def other_request() -> None:
            assert await asyncio.to_thread(started.wait, 2)
            heartbeat.set()

        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            service = DanmakuService(repository, danmaku_ports(monitor), client)
            work = service._match_locked(1, 1, {'file': {}}, video, 'key') if operation == 'stat' else service._video(1, 1, 0)
            result, _ = await asyncio.gather(work, other_request())
            return result

    result = asyncio.run(run())
    assert observed and all(observed), 'NAS operation blocked the event loop until its timeout'
    assert result['state'] == 'matched' if operation == 'stat' else result[1] == video


def test_cold_and_warm_requests_log_stages_without_private_payload(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    video = tmp_path / 'Private filename.mkv'
    video.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    caplog.set_level(logging.INFO, logger='uvicorn.error.danmaku_timing')

    async def run() -> tuple[dict[str, Any], dict[str, Any]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            service = DanmakuService(repository, danmaku_ports(FakeMonitor(tmp_path, video)), client)
            return await service.get('private-user', 1, 1, 0), await service.get('private-user', 1, 1, 0)

    cold, warm = asyncio.run(run())
    assert cold['comments'] == warm['comments']
    assert cold['cache']['hit'] is False and warm['cache']['hit'] is True
    logs = [record.getMessage() for record in caplog.records if record.name == 'uvicorn.error.danmaku_timing']
    assert len(logs) == 2
    summaries = [json.loads(message) for message in logs]
    assert 'provider_api' in {stage['stage'] for stage in summaries[0]['stages']}
    assert 'provider_api' not in {stage['stage'] for stage in summaries[1]['stages']}
    assert summaries[0]['request_id'] != summaries[1]['request_id']
    assert all(summary['outcome'] == 'ok' for summary in summaries)
    for private in ('Private filename', 'Private title', 'Private comment', 'private-user', 'test-app', 'good', str(tmp_path)):
        assert private not in '\n'.join(logs)


def summaries(caplog: pytest.LogCaptureFixture) -> list[dict[str, Any]]:
    return [json.loads(record.getMessage()) for record in caplog.records
            if record.name == 'uvicorn.error.danmaku_timing']


def test_thread_observations_are_bounded_and_do_not_change_after_foreground_exit(caplog):
    from ab_monitor.danmaku_timing import danmaku_trace, measure
    caplog.set_level(logging.INFO, logger='uvicorn.error.danmaku_timing')
    with danmaku_trace():
        with measure('head_hash') as metrics:
            metrics.update(queue_ms=12.34567, work_ms=2.12345, private='do-not-log')
        metrics['work_ms'] = 123
        with measure('duration') as invalid:
            invalid.update(queue_ms=float('nan'), work_ms=10**1000)
        with measure('file_stat') as invalid:
            invalid.update(queue_ms=True, work_ms=-1)
    summary, = summaries(caplog)
    first, *rest = summary['stages']
    assert first['queue_ms'] == 12.346 and first['work_ms'] == 2.123
    assert all('queue_ms' not in stage and 'work_ms' not in stage for stage in rest)
    assert 'do-not-log' not in caplog.text


def test_retry_and_cdn_are_distinguishable_without_headers(caplog: pytest.LogCaptureFixture) -> None:
    from ab_monitor.danmaku_timing import danmaku_trace
    from ab_monitor.integrations.dandanplay import DandanplayClient, DandanplayConfig
    attempts = 0
    signatures: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        if request.url.host == 'cas2.dandanplay.net':
            assert 'X-Signature' not in request.headers
            return provider(request)
        signatures.append(request.headers['X-Signature'])
        attempts += 1
        return httpx.Response(503) if attempts == 1 else httpx.Response(307, headers={
            'Location': 'https://cas2.dandanplay.net/private-comments',
        })

    caplog.set_level(logging.INFO, logger='uvicorn.error.danmaku_timing')

    async def run() -> dict[str, Any]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with danmaku_trace('a' * 24, trusted=True):
                return await DandanplayClient(client, DandanplayConfig(True, 'private-app', ('private-secret',), '', '1')).comments(1234)

    assert asyncio.run(run())['comments'][0]['cid'] == 1
    summary, = summaries(caplog)
    assert summary['request_id'] == 'a' * 24
    assert [stage['status_code'] for stage in summary['stages'] if stage['stage'] == 'provider_api'] == [503, 307]
    cdn, = [stage for stage in summary['stages'] if stage['stage'] == 'provider_cdn']
    assert cdn['status_code'] == 200 and cdn['response_bytes'] > 0
    assert any(stage['stage'] == 'retry_wait' for stage in summary['stages'])
    for private in (*signatures, 'private-secret', 'private-app', 'private-comments', 'Private comment'):
        assert private not in caplog.text


@pytest.mark.parametrize('failure', ['error', 'cancelled'])
def test_failed_requests_preserve_exception_release_lease_and_reset_context(tmp_path: Path, caplog: pytest.LogCaptureFixture, failure: str) -> None:
    from ab_monitor.danmaku_timing import danmaku_trace
    from ab_monitor.integrations.dandanplay import DandanplayError
    video = tmp_path / 'video.mkv'
    video.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    caplog.set_level(logging.INFO, logger='uvicorn.error.danmaku_timing')
    error = asyncio.CancelledError('private-exception') if failure == 'cancelled' else DandanplayError('private-exception')

    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/api/v2/match':
            return provider(request)
        raise error

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(FakeMonitor(tmp_path, video)), client)
            with pytest.raises(type(error)) as raised:
                await service.get('user', 1, 1, 0)
            assert raised.value is error
            assert repository.acquire_lease('danmaku-comments:1234', 'other', 45)
            repository.release_lease('danmaku-comments:1234', 'other')
            with danmaku_trace('b' * 24, trusted=True):
                pass

    asyncio.run(run())
    failed, reset = summaries(caplog)
    assert failed['outcome'] == failure
    assert reset['request_id'] == 'b' * 24 and reset['outcome'] == 'ok'
    assert 'private-exception' not in caplog.text


def test_concurrent_service_requests_keep_traces_separate_and_fill_once(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from ab_monitor.danmaku_timing import danmaku_trace
    video = tmp_path / 'video.mkv'
    video.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    calls: list[str] = []
    caplog.set_level(logging.INFO, logger='uvicorn.error.danmaku_timing')

    async def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        await asyncio.sleep(0)
        return provider(request)

    async def run() -> list[dict[str, Any]]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            service = DanmakuService(repository, danmaku_ports(FakeMonitor(tmp_path, video)), client)
            async def get(identity: str) -> dict[str, Any]:
                with danmaku_trace(identity, trusted=True):
                    return await service.get('user', 1, 1, 0)
            return await asyncio.gather(get('a' * 24), get('b' * 24))

    first, second = asyncio.run(run())
    assert first['comments'] == second['comments']
    assert calls.count('/api/v2/match') == 1 and calls.count('/api/v2/comment/1234') == 1
    assert {summary['request_id'] for summary in summaries(caplog)} == {'a' * 24, 'b' * 24}


def test_timing_limits_ignores_private_fields_and_closed_background_context(caplog: pytest.LogCaptureFixture) -> None:
    from ab_monitor.danmaku_timing import MAX_STAGES, danmaku_trace, measure
    caplog.set_level(logging.INFO, logger='uvicorn.error.danmaku_timing')

    async def run() -> None:
        released = asyncio.Event()
        async def background() -> None:
            await released.wait()
            with measure('comments_store'):
                pass
        with danmaku_trace('private-client-request-id'):
            task = asyncio.create_task(background())
            for _ in range(MAX_STAGES + 3):
                with measure('provider_api') as metrics:
                    metrics['status_code'] = 200
                    metrics['response_bytes'] = 10
                    metrics['private-token'] = 123
        released.set()
        await task

    asyncio.run(run())
    summary, = summaries(caplog)
    assert len(summary['stages']) == MAX_STAGES and summary['dropped_stages'] == 3
    assert summary['request_id'] != 'private-client-request-id'
    assert 'private-token' not in caplog.text and 'private-client-request-id' not in caplog.text
    assert 'comments_store' not in {stage['stage'] for stage in summary['stages']}


@pytest.mark.parametrize('client_id', [None, 'req-phase-1', '4a1f5abc-12f4-4444-9999-123abc444444', 'f' * 24])
def test_real_route_correlates_server_id_and_preserves_permissions(tmp_path: Path, caplog: pytest.LogCaptureFixture, client_id: str | None) -> None:
    from ab_monitor.config import AppConfig
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    root = Path(__file__).resolve().parents[1]
    config = AppConfig(app_releases_dir=tmp_path / 'releases', root_dir=tmp_path,
                       legacy_module=root / 'ab_bangumi_monitor.py', state_db=tmp_path / 'state.db',
                       frontend_dist=root / 'frontend-dist', upload_dir=tmp_path / 'uploads',
                       host='127.0.0.1', port=0, worker_poll_seconds=0.25, worker_concurrency=2, public_https=False)
    video = tmp_path / 'video.mkv'
    video.write_bytes(b'video')
    caplog.set_level(logging.INFO, logger='uvicorn.error.danmaku_timing')
    with TestClient(create_app(config), base_url='http://testserver') as client:
        route = '/api/v1/danmaku?bangumi_id=1&episode=1&file=0'
        assert client.get(route).status_code == 401
        assert summaries(caplog) == []
        assert client.post('/api/auth/setup', json={'username': 'owner', 'password': 'correct-password'}).status_code == 200
        client.app.state.danmaku.capabilities = danmaku_ports(FakeMonitor(tmp_path, video))
        client.app.state.danmaku.http_client = httpx.AsyncClient(transport=httpx.MockTransport(provider))
        response = client.get(route, headers={'X-Request-ID': client_id} if client_id else {})
        assert response.status_code == 200 and response.json()['state'] == 'ready'
        summary, = summaries(caplog)
        response_id = response.headers['X-Request-ID']
        assert summary['request_id_hash'] == hashlib.sha256(response_id.encode()).hexdigest()
        if client_id:
            assert response_id == client_id
            assert summary['request_id'] != client_id
            assert client_id not in json.dumps(summary)
        else:
            assert summary['request_id'] == response_id
        # The temporary transport is ours; the runtime owns its normal client.
        client.portal.call(client.app.state.danmaku.http_client.aclose)


@pytest.mark.parametrize('kind', ['missing', 'outside', 'symlink'])
def test_offloaded_legacy_path_checks_keep_missing_and_escape_rejection(tmp_path: Path, kind: str) -> None:
    root = tmp_path / 'library'
    root.mkdir()
    outside = tmp_path / 'outside.mkv'
    outside.write_bytes(b'video')
    video = root / 'video.mkv'
    if kind == 'outside':
        video = outside
    elif kind == 'symlink':
        video.symlink_to(outside)
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()

    async def run() -> None:
        def forbidden_provider(_request: httpx.Request) -> httpx.Response:
            pytest.fail('rejected paths must never reach the provider')
        async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden_provider)) as client:
            service = DanmakuService(repository, danmaku_ports(FakeMonitor(root, video)), client)
            with pytest.raises(FileNotFoundError if kind == 'missing' else ValueError):
                await service.get('user', 1, 1, 0)

    asyncio.run(run())


def test_registered_secondary_root_still_uses_authoritative_validator(tmp_path: Path) -> None:
    from dataclasses import replace

    from ab_monitor.rules.paths import ensure_under_directory
    primary = tmp_path / 'primary'
    primary.mkdir()
    secondary = tmp_path / 'secondary'
    secondary.mkdir()
    video = secondary / 'video.mkv'
    video.write_bytes(b'video')
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()

    async def run() -> dict[str, Any]:
        capabilities = replace(danmaku_ports(FakeMonitor(primary, video)), ensure_media_file_path=lambda path: ensure_under_directory(secondary, path, 'outside secondary'))
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            return await DanmakuService(repository, capabilities, client).get('user', 1, 1, 0)

    assert asyncio.run(run())['state'] == 'ready'

"""Fencing and lifecycle regressions found by independent image-domain review."""
from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.integrations.legacy import LegacyRuntime
from runtime_test_support import graph_for, install_catalog_transport
from test_images_domain import _CHECK, ServiceKit, _cancel_check


def test_awakened_waiter_checks_its_own_execution(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    joined = threading.Event()
    release = threading.Event()
    outcome = []
    owner = threading.Thread(target=lambda: kit.service._single_flight('race', lambda: (joined.set(), release.wait(5), True)[-1]))
    owner.start()
    assert joined.wait(5)
    flight = kit.service._flights['race']
    original = flight.event.wait
    def wake(timeout: float | None = None) -> bool:
        release.set()
        assert original(5)
        _CHECK.set(_cancel_check)
        return True
    flight.event.wait = wake
    try:
        with pytest.raises(InterruptedError):
            outcome.append(kit.service._single_flight('race', lambda: False))
    finally:
        _CHECK.set(None)
        release.set()
        owner.join(5)
    assert outcome == []


def _shutdown_fixture(calls):
    from ab_monitor.api.compatibility_server import CompatibilityServer
    from ab_monitor.playback.transcode_clients import TranscodePlaybackService
    from ab_monitor.runtime.lifecycle import RuntimeLifecycle

    supervisor = SimpleNamespace(begin_shutdown=lambda: calls.append('begin'), shutdown=lambda: calls.append('shutdown'))
    lifecycle = SimpleNamespace(begin_shutdown=lambda: calls.append('lifecycle-begin'), close=lambda: calls.append('lifecycle-close'))
    playback = TranscodePlaybackService(lifecycle)
    playback.attach_supervisor(supervisor)
    server = CompatibilityServer(SimpleNamespace())
    server.server = SimpleNamespace(stop_requests=lambda: calls.append('stop-requests'),
        shutdown=lambda: calls.append('server-shutdown'), server_close=lambda: calls.append('server-close'),
        wait_requests=lambda: calls.append('requests-closed'))
    runtime = SimpleNamespace(subscription_browse=SimpleNamespace(close=lambda: calls.append('browse-close')),
        catalog_snapshot=SimpleNamespace(close=lambda: calls.append('catalog-close')), transport=server)
    runtime.lifecycle = RuntimeLifecycle(playback, server.close,
        lambda: runtime.subscription_browse.close(), lambda: runtime.catalog_snapshot.close())
    runtime._close = runtime.lifecycle.close
    return runtime


def test_runtime_close_performs_full_transcode_shutdown() -> None:
    calls = []
    runtime = _shutdown_fixture(calls)
    LegacyRuntime.close(runtime)
    assert calls == ['lifecycle-begin', 'begin', 'stop-requests', 'server-shutdown', 'server-close',
                     'requests-closed', 'browse-close', 'catalog-close', 'lifecycle-begin', 'begin',
                     'shutdown', 'lifecycle-close']
    assert runtime.lifecycle._closed and runtime.transport.server is None
    before = calls[:]
    LegacyRuntime.close(runtime)
    assert calls == before


@pytest.mark.parametrize('failed', ['browse', 'server'])
def test_runtime_close_reclaims_other_owners_when_one_resource_close_fails(failed):
    calls = []
    runtime = _shutdown_fixture(calls)

    def fail():
        calls.append('failed-' + failed)
        raise OSError('controlled resource close failure')

    if failed == 'browse':
        runtime.subscription_browse.close = fail
    else:
        runtime.transport.server.shutdown = fail
    with pytest.raises(OSError, match='controlled resource close failure'):
        LegacyRuntime.close(runtime)
    assert 'catalog-close' in calls and 'server-close' in calls
    assert 'shutdown' in calls and 'lifecycle-close' in calls
    assert runtime.lifecycle._closed and runtime.transport.server is None


def test_actual_worker_stop_after_read_prevents_cover_write(tmp_path: Path) -> None:
    from dataclasses import replace

    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.worker import Worker
    from test_images_domain import ScriptedResponse, _runtime_config
    runtime = build_runtime(_runtime_config(tmp_path), compatibility=False)
    worker = Worker.__new__(Worker)
    worker.owner = 'image-review'
    worker.last_prefetch = 0
    worker.stop_event = threading.Event()
    url = 'https://mikanani.me/images/cover/stop.webp'
    class Repo:
        def acquire_lease(self, *args: object) -> bool:
            return True
        def load_status(self) -> tuple[dict, int]:
            return {'items': [{'cover_remote': url}]}, 0
    class Response(ScriptedResponse):
        def read(self, size: int = -1) -> bytes:
            worker.stop_event.set()
            return super().read(size)
    class Opener:
        def open(self, *args: object, **kwargs: object) -> Response:
            return Response(b'late-after-stop', {'Content-Type': 'image/png'})
    install_catalog_transport(runtime, Opener())
    worker.runtime = SimpleNamespace(repository=Repo(), maintenance=replace(runtime.maintenance, prefetch_calendar=lambda: None))
    try:
        worker.prefetch()
        assert worker.stop_event.is_set()
        assert not graph_for(runtime).clients.covers.image_cache_path(url).exists()
    finally:
        runtime.close()


@pytest.mark.parametrize('invalidation', ['reclaim', 'cancel'])
def test_real_job_generation_blocks_late_image_cache_commit(tmp_path: Path, invalidation: str) -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.images.ports import ContextImageExecution
    from test_images_domain import FEATURE_URL
    from test_job_execution_safety import ACTOR, create_job, make_jobs
    kit = ServiceKit(tmp_path / 'images')
    kit.service.execution = ContextImageExecution()
    jobs = make_jobs(tmp_path)
    identifier = create_job(jobs)
    claimed = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claimed.token)
    def fetch(url: str, **kwargs: object) -> tuple[str, str, bytes]:
        if invalidation == 'reclaim':
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).token != claimed.token
        else:
            jobs.job_action({'job_id':identifier,'action':'cancel'}, ACTOR)
        return url, 'image/png', b'late-old-generation'
    kit.service.public_fetcher = fetch
    with pytest.raises(InterruptedError), external_execution(context.checkpoint, context.commit):
        kit.service.feature_image(FEATURE_URL, 'mikan')
    data, kind = kit.service.feature_cache_paths('mikan', FEATURE_URL)
    assert not data.exists() and not kind.exists()


def test_active_cover_waiter_gets_false_when_owner_cancels(tmp_path: Path) -> None:
    from test_images_domain import TRUSTED
    kit = ServiceKit(tmp_path)
    kit.hold_transport.set()
    transport = kit.transport([(b'owner-body',{'Content-Type':'image/png'})])
    waiter_joined = threading.Event()
    cancel_owner = threading.Event()
    results = {}
    def owner() -> None:
        binding = _CHECK.set(lambda: _cancel_check() if cancel_owner.is_set() else None)
        try:
            results['owner'] = kit.service.prefetch_cover(TRUSTED)
        except InterruptedError:
            results['owner'] = 'canceled'
        finally:
            _CHECK.reset(binding)
    owner_thread = threading.Thread(target=owner)
    owner_thread.start()
    assert transport.in_flight.wait(5)
    flight = kit.service._flights['cover:'+kit.service.image_cache_path(TRUSTED).name]
    original = flight.event.wait
    def wait(timeout: float | None = None) -> bool:
        waiter_joined.set()
        return original(timeout)
    flight.event.wait = wait
    waiter = threading.Thread(target=lambda: results.update(waiter=kit.service.prefetch_cover(TRUSTED)))
    waiter.start()
    assert waiter_joined.wait(5)
    cancel_owner.set()
    kit.release_transport.set()
    owner_thread.join(5)
    waiter.join(5)
    assert results == {'owner':'canceled','waiter':False}
    assert results['waiter'] is False


@pytest.mark.parametrize('route', ['cover', 'feature'])
def test_delayed_miss_rechecks_cache_after_becoming_owner(tmp_path: Path, route: str) -> None:
    from test_images_domain import FEATURE_URL, TRUSTED
    kit = ServiceKit(tmp_path)
    kit.transport([(b'first',{'Content-Type':'image/png'}),(b'redundant',{'Content-Type':'image/png'})])
    kit.fetch_script = [(FEATURE_URL,'image/png',b'first'),(FEATURE_URL,'image/png',b'redundant')]
    missed = threading.Event()
    resume = threading.Event()
    original = kit.service._single_flight
    def pause(key: str, work: object) -> object:
        if threading.current_thread().name == 'delayed-miss':
            missed.set()
            assert resume.wait(5)
        return original(key, work)
    kit.service._single_flight = pause
    results = []
    def call() -> object:
        return kit.service.prefetch_cover(TRUSTED) if route == 'cover' else kit.service.feature_image(FEATURE_URL,'mikan')
    delayed = threading.Thread(name='delayed-miss',target=lambda: results.append(call()))
    delayed.start()
    assert missed.wait(5)
    first = call()
    resume.set()
    delayed.join(5)
    assert not delayed.is_alive() and results == [first]
    assert len(kit.requests if route=='cover' else kit.fetch_calls) == 1

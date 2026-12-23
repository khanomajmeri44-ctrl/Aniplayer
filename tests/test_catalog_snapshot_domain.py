from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest
from runtime_test_support import graph_for


def make_service(store, **overrides):
    from ab_monitor.catalog.snapshot import CatalogSnapshotService

    values = dict(store=store, interval=lambda: 60, settings_payload=lambda: {},
                  builder=lambda force: {'items': []}, process_queue=lambda limit: {}, waiting_queue=lambda: [],
                  notify=lambda payload: None, version='0.1.1')
    values.update(overrides)
    return CatalogSnapshotService(**values)


def test_snapshot_rules_match_real_untouched_owner() -> None:
    from catalog_snapshot_parity_scenarios import scenarios

    class FixtureClock:
        def time(self): return 200.0
        def iso(self): return '2026-10-06T00:00:00+00:00'
    def factory(core, store, callbacks):
        service = make_service(store, settings_payload=callbacks['settings'], builder=callbacks['build'],
                               process_queue=callbacks['process'], waiting_queue=callbacks['queue'],
                               notify=callbacks['notify'], clock=FixtureClock())
        service.start_background_refresh = callbacks['start']
        return service
    expected = json.loads((Path(__file__).parent / 'fixtures/catalog_snapshot_parity_transcript.json').read_text())
    assert scenarios(None, factory) == expected


def test_older_persisted_snapshot_cannot_lower_current_timestamp() -> None:
    from catalog_snapshot_parity_scenarios import SnapshotStore

    store = SnapshotStore()
    service = make_service(store)
    service.latest_status = {'items': [{'id': 19}]}
    service.latest_status_ts = 200.0
    store.payload, store.timestamp = {'items': [{'id': 20}]}, 100.0
    assert not service.try_adopt_persisted_status()
    assert service.latest_status == {'items': [{'id': 19}]}
    assert service.latest_status_ts == 200.0
    assert store.writes == []


def test_adoption_cannot_overwrite_a_newer_in_memory_refresh() -> None:
    from catalog_snapshot_parity_scenarios import SnapshotStore

    store = SnapshotStore()
    service = make_service(store)
    service.latest_status, service.latest_status_ts = {'items': [{'id': 19}]}, 100.0
    read_started, release = threading.Event(), threading.Event()
    def load():
        read_started.set()
        assert release.wait(5)
        return {'items': [{'id': 20}]}, 150.0
    store.load = load
    result = []
    thread = threading.Thread(target=lambda: result.append(service.try_adopt_persisted_status()))
    thread.start()
    assert read_started.wait(5)
    with service.status_lock:
        service.latest_status, service.latest_status_ts = {'items': [{'id': 30}]}, 200.0
    release.set()
    thread.join(5)
    assert not thread.is_alive() and result == [False]
    assert service.latest_status == {'items': [{'id': 30}]} and service.latest_status_ts == 200.0


def test_background_refresh_is_single_flight_and_failure_retains_old_snapshot() -> None:
    from catalog_snapshot_parity_scenarios import SnapshotStore

    started, release = threading.Event(), threading.Event()
    def build(force):
        started.set()
        assert release.wait(5)
        raise OSError('fixture provider unavailable')
    store = SnapshotStore()
    service = make_service(store, builder=build)
    service.latest_status, service.latest_status_ts = {'items': [{'id': 19}]}, 200.0
    assert service.start_background_refresh(True)
    assert started.wait(5)
    assert not service.start_background_refresh(True)
    release.set()
    service.close(5)
    assert service.latest_status == {'items': [{'id': 19}]} and service.latest_status_ts == 200.0
    assert service.last_refresh_error == 'OSError: fixture provider unavailable'
    assert not service.refreshing and store.writes == []


def test_forced_refresh_while_rebuilding_is_queued_for_the_next_round() -> None:
    from catalog_snapshot_parity_scenarios import SnapshotStore

    entered, release = threading.Event(), threading.Event()
    builds: list[bool] = []

    def build(force):
        builds.append(force)
        if len(builds) == 1:
            entered.set()
            assert release.wait(5)
        return {'items': []}

    service = make_service(SnapshotStore(), builder=build)
    try:
        assert service.request_background_refresh(True)
        assert entered.wait(5)
        # 用户动作发生在重建期间: 不能直接丢弃, 必须排队等本轮结束后再建一次。
        assert not service.request_background_refresh(True)
        release.set()
        deadline = time.monotonic() + 5
        while len(builds) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert builds == [True, True]
    finally:
        release.set()
        service.close(5)


def test_media_enrichment_and_virtual_lookup_belong_to_snapshot_service() -> None:
    import time

    from catalog_snapshot_parity_scenarios import SnapshotStore

    class Media:
        def enrich_catalog(self, payload):
            return {**payload, 'fallback': True}
        def enrich_cached(self, payload, revision):
            return {**payload, 'items': [*payload['items'], {'id': -1, 'title': 'virtual'}], 'revision': list(revision)}
        def lookup_virtual_item(self, identifier, *, video_visibility=None):
            return {'id': identifier, 'title': 'direct virtual'}
    store = SnapshotStore()
    service = make_service(store, media=lambda: Media(), media_revision=lambda: ('fixture-revision',))
    service.latest_status, service.latest_status_ts = {'items': [{'id': 19}]}, time.time()
    result = service.status_snapshot()
    assert result['revision'][1] == ('fixture-revision',)
    assert service.status_item_by_id(-1)['title'] == 'virtual'
    assert service.status_item_by_id(-2)['title'] == 'direct virtual'
    assert service.latest_status == {'items': [{'id': 19}]}
    def fail_revision(): raise OSError('fixture revision unavailable')
    service.media_revision = fail_revision
    assert service.status_snapshot()['fallback'] is True


def test_enriched_cached_snapshot_projects_without_starting_refresh() -> None:
    from catalog_snapshot_parity_scenarios import SnapshotStore

    class Media:
        def enrich_cached(self, payload, revision):
            return {**payload, 'virtual': True, 'revision': list(revision)}
    store = SnapshotStore()
    service = make_service(store, media=lambda: Media(), media_revision=lambda: 'fixture')
    service.latest_status, service.latest_status_ts = {'items': [{'id': 19}]}, 1.0
    def forbidden(*_args, **_kwargs):
        raise AssertionError('background scheduling must not start a refresh')
    service.start_background_refresh = forbidden
    result = service.enriched_cached_snapshot()
    assert result['virtual'] is True and result['items'] == [{'id': 19}]
    assert result['revision'] == [1.0, 'fixture']
    assert service.refreshing is False and store.writes == []
    assert service.latest_status == {'items': [{'id': 19}]}
    service.latest_status = None
    store.payload, store.timestamp = {'items': [{'id': 20}]}, 2.0
    assert service.enriched_cached_snapshot()['items'] == [{'id': 20}]
    from ab_monitor.capabilities.external import external_execution
    from catalog_snapshot_parity_scenarios import SnapshotStore

    store, notifications = SnapshotStore(), []
    cancelled = False
    def check():
        if cancelled:
            raise InterruptedError('fixture cancelled build')
    def build(force):
        nonlocal cancelled
        cancelled = True
        return {'items': [{'id': 30}]}
    service = make_service(store, builder=build, notify=notifications.append)
    service.latest_status = {'items': [{'id': 19}]}
    with external_execution(check):
        service._refresh_worker(False)
        cancelled = False
    assert store.writes == [] and notifications == []
    assert service.latest_status == {'items': [{'id': 19}]}


def test_enrichment_revision_keeps_the_timestamp_of_the_returned_snapshot() -> None:
    from catalog_snapshot_parity_scenarios import SnapshotStore

    class Clock:
        def time(self): return 124.0
        def iso(self): return 'fixture-clock'
    class Media:
        def enrich_cached(self, payload, revision): return {**payload, 'revision': list(revision)}
    service = make_service(SnapshotStore(), clock=Clock())
    service.latest_status, service.latest_status_ts = {'items': [{'id': 19}]}, 123.0
    def media():
        with service.status_lock:
            service.latest_status, service.latest_status_ts = {'items': [{'id': 20}]}, 999.0
        return Media()
    service.media = media
    result = service.status_snapshot()
    assert result['items'] == [{'id': 19}]
    assert result['revision'][0] == 123.0


def test_historical_file_formats_and_sqlite_rows_are_read_without_rewriting(tmp_path: Path) -> None:
    import os

    from ab_monitor.catalog.storage import FileSnapshotStore, SqliteSnapshotStore
    from ab_monitor.repositories.state import StateRepository
    from sqlalchemy import event

    path = tmp_path / 'status-cache.json'
    file_store = FileSnapshotStore(lambda: path)
    assert file_store.load() == (None, None)
    path.write_text('{invalid')
    assert file_store.load() == (None, None) and path.read_text() == '{invalid'
    payload = {'items': [{'id': 19}], 'unknown-extension': True}
    path.write_text(json.dumps(payload))
    os.utime(path, (100.0, 100.0))
    assert file_store.load() == (payload, 100.0)
    file_store.save(payload, 150.0)
    persisted_bytes = path.read_bytes()
    assert json.loads(persisted_bytes) == {'payload': payload, 'ts': 150.0}
    for _ in range(100):
        assert file_store.load() == (payload, 150.0)
    assert path.read_bytes() == persisted_bytes

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    try:
        sqlite_store = SqliteSnapshotStore(repository)
        sqlite_store.save(payload, 150.0)
        writes = []
        @event.listens_for(repository.engine, 'before_cursor_execute')
        def observe_sql(connection, cursor, statement, parameters, context, many):
            if statement.lstrip().split()[0].upper() in {'INSERT', 'UPDATE', 'DELETE', 'REPLACE'}:
                writes.append(statement)
        for _ in range(100):
            assert sqlite_store.load() == (payload, 150.0)
        assert writes == [] and repository.load_status() == (payload, 150.0)
    finally:
        repository.engine.dispose()


def test_snapshot_service_imports_and_runs_without_loading_old_core(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys, time
from pathlib import Path
import time
from ab_monitor.catalog.snapshot import CatalogSnapshotService
from ab_monitor.catalog.storage import SqliteSnapshotStore
from ab_monitor.repositories.state import StateRepository
repository = StateRepository(Path(sys.argv[1]) / 'state.db')
repository.initialize()
repository.save_status({'items': [{'id': 19, 'title': 'fixture'}]}, time.time())
service = CatalogSnapshotService(SqliteSnapshotStore(repository), lambda: 60, lambda: {}, lambda force: {},
                                lambda limit: {}, lambda: [], lambda payload: None, 'fixture-version')
assert service.status_snapshot()['items'][0]['id'] == 19
assert service.status_item_by_id(19)['title'] == 'fixture'
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
assert Path(inspect.getfile(type(service))).resolve().is_relative_to(Path(sys.argv[2]).resolve())
service.close()
repository.engine.dispose()
'''
    result = subprocess.run([sys.executable, '-c', script, str(tmp_path), str(root / 'backend/ab_monitor/catalog')],
                            env={**os.environ, 'PYTHONPATH': str(root / 'backend')}, capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_actual_runtime_web_research_refresh_and_virtual_lookup_use_new_owner(tmp_path: Path, monkeypatch) -> None:
    import time

    from ab_monitor.integrations.legacy import build_runtime
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-ab.json'))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        service = graph_for(runtime).catalog_snapshot
        runtime.repository.save_status({'items': [{'id': 19, 'title': 'fixture'}]}, time.time())
        assert service.try_adopt_persisted_status()
        assert runtime.web_catalog.source.snapshot(False, False)['items'][0]['id'] == 19
        assert runtime.research.catalog.snapshot(False, False)['items'][0]['id'] == 19
        service.process_queue = lambda limit: {'checked': 1}
        service.builder = lambda force: {'items': [{'id': 20, 'title': 'new fixture'}]}
        service.media = lambda: None
        runtime.maintenance.refresh.begin()
        runtime.maintenance.refresh.run()
        assert runtime.repository.load_status()[0]['items'][0]['id'] == 20
        assert runtime.maintenance.refresh.error() is None
    finally:
        runtime.close()


@pytest.mark.parametrize('loss', ['deadline', 'stop', 'lease'])
def test_worker_cannot_publish_after_refresh_execution_is_lost(tmp_path: Path, loss: str) -> None:
    from types import SimpleNamespace

    from ab_monitor.catalog.storage import SqliteRefreshCoordinator, SqliteSnapshotStore
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.worker import Worker

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    repository.save_status({'items': [{'id': 19}]}, 100.0)
    entered, release = threading.Event(), threading.Event()
    worker = Worker.__new__(Worker)
    worker.owner = 'snapshot-worker'
    worker.stop_event = threading.Event()
    worker._refresh_thread = None
    worker.last_refresh = 0.0
    worker.REFRESH_DEADLINE_SECONDS = 0.03 if loss == 'deadline' else 5.0
    notifications = []

    def build(force):
        entered.set()
        assert release.wait(5)
        return {'items': [{'id': 20}]}

    service = make_service(SqliteSnapshotStore(repository), builder=build,
                           coordinator=SqliteRefreshCoordinator(repository),
                           notify=lambda payload: notifications.append(payload))
    refresh = SimpleNamespace(interval_seconds=lambda: 10, begin=service.begin,
                              run=lambda: service._refresh_worker(False), error=lambda: service.last_refresh_error)
    worker.runtime = SimpleNamespace(repository=repository, maintenance=SimpleNamespace(refresh=refresh))
    caller = threading.Thread(target=worker.refresh_status)
    try:
        caller.start()
        assert entered.wait(5)
        caller.join(1)
        assert not caller.is_alive()
        if loss == 'deadline':
            time.sleep(0.04)
            worker.refresh_status()
        elif loss == 'stop':
            worker.stop_event.set()
        elif loss == 'lease':
            assert repository.acquire_lease('status-refresh', service._refresh_lease.owner, 0)
            assert repository.acquire_lease('status-refresh', 'successor', 60)
        release.set()
        caller.join(5)
        worker._refresh_thread.join(5)
        assert not caller.is_alive() and not worker._refresh_thread.is_alive()
        assert repository.load_status() == ({'items': [{'id': 19}]}, 100.0)
        assert service.latest_status == {'items': [{'id': 19}]}
        assert notifications == []
    finally:
        release.set()
        caller.join(5)
        service.close()
        repository.engine.dispose()


def test_status_publication_and_lease_takeover_are_serialized(tmp_path: Path) -> None:
    from ab_monitor.repositories.state import StateRepository

    first = StateRepository(tmp_path / 'state.db')
    first.initialize()
    second = StateRepository(tmp_path / 'state.db')
    assert first.acquire_lease('status-refresh', 'first', 60)
    entered, release, attempting, completed = (threading.Event() for _ in range(4))
    outcomes = []

    def publish():
        entered.set()
        assert release.wait(5)
        first.save_status({'items': [{'id': 19}]}, 100.0)

    def commit():
        outcomes.append(first.commit_status_refresh('first', publish))

    def takeover():
        attempting.set()
        second.release_lease('status-refresh', 'first')
        outcomes.append(second.acquire_lease('status-refresh', 'second', 60))
        completed.set()

    publisher = threading.Thread(target=commit)
    successor = threading.Thread(target=takeover)
    try:
        publisher.start()
        assert entered.wait(5)
        successor.start()
        assert attempting.wait(5)
        assert not completed.wait(0.05)
        release.set()
        publisher.join(5)
        successor.join(5)
        assert not publisher.is_alive() and not successor.is_alive()
        assert outcomes == [True, True]
        assert first.load_status() == ({'items': [{'id': 19}]}, 100.0)
        assert not first.commit_status_refresh('first', lambda: first.save_status({'items': []}, 200.0))
        assert first.load_status() == ({'items': [{'id': 19}]}, 100.0)
    finally:
        release.set()
        publisher.join(5)
        if successor.ident is not None:
            successor.join(5)
        first.engine.dispose()
        second.engine.dispose()


def test_runtime_shutdown_blocks_late_background_publication() -> None:
    from catalog_snapshot_parity_scenarios import SnapshotStore

    store = SnapshotStore()
    entered, release = threading.Event(), threading.Event()
    notifications = []
    def build(force):
        entered.set()
        assert release.wait(5)
        return {'items': [{'id': 20}]}
    service = make_service(store, builder=build, notify=notifications.append)
    service.latest_status, service.latest_status_ts = {'items': [{'id': 19}]}, 100.0
    try:
        assert service.start_background_refresh()
        assert entered.wait(5)
        service.close(0)
        release.set()
        service._refresh_thread.join(5)
        assert not service._refresh_thread.is_alive()
        assert store.writes == [] and notifications == []
        assert service.latest_status == {'items': [{'id': 19}]}
        assert not service.refreshing
    finally:
        release.set()
        service.close(5)


def test_reclaimed_job_cannot_publish_catalog_snapshot(tmp_path: Path) -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.catalog.storage import SqliteSnapshotStore
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionLost
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    repository.save_status({'items': [{'id': 19}]}, 100.0)
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / 'jobs.lock'))
    identifier = jobs.submit(JobSubmission('subscribe', 'fixture', JobActor('owner'))).job['id']
    claim = jobs.claim(identifier)
    context = jobs.execution_context(identifier, claim.token)
    notifications = []
    service = make_service(SqliteSnapshotStore(repository), builder=lambda force: {'items': [{'id': 20}]},
                           notify=notifications.append)
    def reclaim_at_commit(callback):
        jobs.recover_after_restart(requeue=True)
        assert jobs.claim(identifier).ok
        return context.commit(callback)
    try:
        with pytest.raises(ExecutionLost), external_execution(context.checkpoint, reclaim_at_commit):
            service._refresh_worker(False)
        assert repository.load_status() == ({'items': [{'id': 19}]}, 100.0)
        assert service.latest_status == {'items': [{'id': 19}]} and notifications == []
        assert 'ExecutionLost' in service.last_refresh_error
    finally:
        service.close()
        repository.engine.dispose()


@pytest.mark.parametrize('separate_runtime', [False, True])
def test_web_and_worker_share_a_single_refresh_round(tmp_path: Path, monkeypatch, separate_runtime: bool) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.worker import Worker
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-ab.json'))
    web = build_runtime(config_for(tmp_path), compatibility=False)
    worker_runtime = build_runtime(config_for(tmp_path), compatibility=False) if separate_runtime else web
    entered, release = threading.Event(), threading.Event()
    builds, queue_calls = [], []
    def build(force):
        builds.append(threading.current_thread().name)
        entered.set()
        assert release.wait(5)
        return {'items': [{'id': 20}]}
    for runtime in [web, worker_runtime]:
        runtime.catalog_snapshot.builder = build
        runtime.catalog_snapshot.process_queue = lambda limit: queue_calls.append(limit) or {}
        runtime.catalog_snapshot.notify = lambda payload: None
    worker = Worker.__new__(Worker)
    worker.runtime, worker.owner = worker_runtime, 'snapshot-worker'
    worker.stop_event = threading.Event()
    worker._refresh_thread, worker.last_refresh = None, 0.0
    worker.REFRESH_DEADLINE_SECONDS = 0.03
    try:
        assert web.catalog_snapshot.start_background_refresh()
        assert entered.wait(5)
        worker.refresh_status()
        assert builds == ['catalog-refresh']
        assert queue_calls == [2]
        assert worker.last_refresh == 0.0
        release.set()
        web.catalog_snapshot._refresh_thread.join(5)
        assert worker_runtime.repository.load_status()[0]['items'][0]['id'] == 20
        # Ownership is released when that round finishes, allowing a successor.
        assert worker_runtime.catalog_snapshot.begin() is True
    finally:
        release.set()
        web.close()
        if separate_runtime:
            worker_runtime.close()


def test_refresh_lease_is_shared_with_an_independent_process(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    from ab_monitor.catalog.storage import SqliteRefreshCoordinator, SqliteSnapshotStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    service = make_service(SqliteSnapshotStore(repository), coordinator=SqliteRefreshCoordinator(repository))
    assert service.begin()
    root = Path(__file__).resolve().parents[1]
    script = """
import sys
from pathlib import Path
import time
from ab_monitor.catalog.snapshot import CatalogSnapshotService
from ab_monitor.catalog.storage import SqliteSnapshotStore, SqliteRefreshCoordinator
from ab_monitor.repositories.state import StateRepository
repository = StateRepository(Path(sys.argv[1]))
service = CatalogSnapshotService(SqliteSnapshotStore(repository), lambda: 60, lambda: {},
                                lambda force: {'items': [{'id': 20}]}, lambda limit: {}, lambda: [],
                                lambda payload: None, 'fixture', coordinator=SqliteRefreshCoordinator(repository))
assert not service.begin()
assert not service.start_background_refresh()
print('blocked', flush=True)
assert sys.stdin.readline().strip() == 'continue'
assert service.begin()
service._refresh_worker(False)
assert service.last_refresh_error is None
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
service.close()
repository.engine.dispose()
print('published', flush=True)
"""
    process = subprocess.Popen([sys.executable, '-c', script, str(repository.path)], stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               env={**os.environ, 'PYTHONPATH': str(root / 'backend')})
    try:
        assert process.stdout.readline().strip() == 'blocked'
        service.close()
        output, error = process.communicate('continue\n', timeout=10)
        assert process.returncode == 0, error
        assert output.strip() == 'published'
        assert repository.load_status()[0]['items'][0]['id'] == 20
    finally:
        service.close()
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
        repository.engine.dispose()


def test_failed_thread_start_releases_its_refresh_lease(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.catalog.storage import SqliteRefreshCoordinator, SqliteSnapshotStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    service = make_service(SqliteSnapshotStore(repository), coordinator=SqliteRefreshCoordinator(repository))
    def fail_start(thread):
        raise RuntimeError('fixture thread launch failed')
    monkeypatch.setattr(threading.Thread, 'start', fail_start)
    try:
        with pytest.raises(RuntimeError, match='fixture thread launch failed'):
            service.start_background_refresh()
        assert not service.refreshing
        assert not repository.lease_active('status-refresh')
        assert service.begin() is True
    finally:
        service.close()
        repository.engine.dispose()


def test_release_failure_cannot_leave_the_local_refresh_permanently_busy(tmp_path: Path) -> None:
    from ab_monitor.catalog.storage import SqliteRefreshCoordinator, SqliteSnapshotStore
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    service = make_service(SqliteSnapshotStore(repository), coordinator=SqliteRefreshCoordinator(repository))
    assert service.begin()
    lease = service._refresh_lease
    release = lease.close
    def failed_release():
        raise OSError('fixture database release failed')
    lease.close = failed_release
    try:
        service._refresh_worker(False)
        assert not service.refreshing and service._refresh_lease is None
        assert 'fixture database release failed' in service.last_refresh_error
        # SQL release failed: preserve that row until explicit recovery/expiry.
        assert repository.lease_active('status-refresh')
        release()
        assert service.begin() is True
    finally:
        release()
        service.close()
        repository.engine.dispose()


def test_worker_thread_launch_failure_releases_only_its_reserved_round(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from ab_monitor.worker import Worker
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-ab.json'))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    worker = Worker.__new__(Worker)
    worker.runtime, worker.owner = runtime, 'snapshot-worker'
    worker.stop_event = threading.Event()
    worker._refresh_thread, worker.last_refresh = None, 0.0
    def fail_start(thread):
        raise RuntimeError('fixture worker launch failed')
    monkeypatch.setattr(threading.Thread, 'start', fail_start)
    try:
        with pytest.raises(RuntimeError, match='fixture worker launch failed'):
            worker.refresh_status()
        assert worker._refresh_thread is None
        assert not runtime.catalog_snapshot.refreshing
        assert not runtime.repository.lease_active('status-refresh')
        assert runtime.catalog_snapshot.begin() is True
    finally:
        runtime.close()

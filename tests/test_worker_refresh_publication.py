"""Real SQLite publication boundary, separate from best-effort notification."""
from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import pytest
from ab_monitor.catalog.snapshot import CatalogSnapshotService
from ab_monitor.catalog.storage import SqliteRefreshCoordinator, SqliteSnapshotStore
from ab_monitor.repositories.state import StateRepository
from ab_monitor.worker_scheduling import RefreshController


def setup(tmp_path, notify, *, clock=time.monotonic, store_factory=SqliteSnapshotStore):
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    repository.save_status({'items': [{'id': 'old'}]}, 100)
    service = CatalogSnapshotService(
        store_factory(repository), lambda: 60, lambda: {}, lambda force: {'items': [{'id': 'new'}]},
        lambda limit: {}, lambda: [], notify, 'test', coordinator=SqliteRefreshCoordinator(repository),
    )
    refresh = SimpleNamespace(interval_seconds=lambda: 10, begin=service.begin,
                              run=lambda: service._refresh_worker(False), error=lambda: service.last_refresh_error,
                              abandon=service.abandon)
    control = RefreshController(refresh, repository, threading.Event(), deadline_seconds=.05, monotonic=clock)
    return repository, service, control


def wait_for(predicate):
    deadline = time.monotonic() + 2
    while not predicate() and time.monotonic() < deadline:
        time.sleep(.005)
    assert predicate()


@pytest.mark.parametrize('stop_after_publication', [False, True])
def test_notification_block_cannot_reclassify_accepted_publication(tmp_path, stop_after_publication):
    entered, release = threading.Event(), threading.Event()
    def notify(payload):
        entered.set()
        assert release.wait(3)
    repository, service, control = setup(tmp_path, notify)
    try:
        control.tick()
        assert entered.wait(2)
        time.sleep(.06)
        control.tick()
        state = json.loads(repository.get_meta('refresh_state'))
        assert state['ok'] and not state['timed_out']
        assert repository.load_status()[0]['items'] == [{'id': 'new'}]
        assert service.latest_status['items'] == [{'id': 'new'}]
        assert control.alive() and service.refreshing
        assert not service.begin()
        assert SqliteRefreshCoordinator(repository).claim(60) is None
        if stop_after_publication:
            control.stop()
        release.set()
        wait_for(lambda: not control.alive())
        control.tick()
        assert json.loads(repository.get_meta('refresh_state')) == state
        assert not service.refreshing
    finally:
        release.set()
        control.stop()
        control.join(2)
        repository.engine.dispose()


def test_clock_crossing_immediately_after_store_commit_is_accepted(tmp_path):
    value = [100.]
    class AdvancingStore(SqliteSnapshotStore):
        def save(self, payload, timestamp):
            super().save(payload, timestamp)
            value[0] += 1
    repository, service, control = setup(tmp_path, lambda payload: None,
                                         clock=lambda: value[0], store_factory=AdvancingStore)
    try:
        control.tick()
        wait_for(lambda: not control.alive())
        control.tick()
        state = json.loads(repository.get_meta('refresh_state'))
        assert state['ok'] and not state['timed_out']
        assert repository.load_status()[0]['items'] == [{'id': 'new'}]
        assert service.latest_status['items'] == [{'id': 'new'}]
    finally:
        control.stop()
        control.join(2)
        repository.engine.dispose()


@pytest.mark.parametrize('loss', ['stop', 'lease'])
def test_post_publication_notification_cannot_write_after_loss(tmp_path, loss):
    entered, release = threading.Event(), threading.Event()
    def notify(payload):
        entered.set()
        assert release.wait(3)
        repository.set_meta('notification-late', 'forbidden')
    repository, service, control = setup(tmp_path, notify)
    try:
        control.tick()
        assert entered.wait(2)
        if loss == 'stop':
            control.stop()
        else:
            repository.release_lease('status-refresh', service._refresh_lease.owner)
            assert repository.acquire_lease('status-refresh', 'successor', 60)
        release.set()
        wait_for(lambda: not control.alive())
        control.tick()
        assert json.loads(repository.get_meta('refresh_state'))['ok']
        assert repository.get_meta('notification-late') == ''
        assert repository.load_status()[0]['items'] == [{'id': 'new'}]
        if loss == 'lease':
            assert repository.status_refresh_owned('successor')
    finally:
        release.set()
        control.stop()
        control.join(2)
        repository.engine.dispose()


def test_tick_at_durable_commit_boundary_does_not_preempt_acknowledgment(tmp_path):
    value = [100.]
    committed, release = threading.Event(), threading.Event()
    class BoundaryStore(SqliteSnapshotStore):
        def save(self, payload, timestamp):
            super().save(payload, timestamp)
            value[0] += 1
            committed.set()
            assert release.wait(3)
    repository, service, control = setup(tmp_path, lambda payload: None,
                                         clock=lambda: value[0], store_factory=BoundaryStore)
    try:
        control.tick()
        assert committed.wait(2)
        started = time.monotonic()
        control.tick()
        assert time.monotonic() - started < .25
        assert repository.get_meta('refresh_state') == ''
        release.set()
        wait_for(lambda: not control.alive())
        control.tick()
        state = json.loads(repository.get_meta('refresh_state'))
        assert state['ok'] and not state['timed_out']
        assert service.latest_status['items'] == [{'id': 'new'}]
    finally:
        release.set()
        control.stop()
        control.join(2)
        repository.engine.dispose()

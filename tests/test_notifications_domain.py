from __future__ import annotations

import json
from pathlib import Path

import pytest
from runtime_test_support import graph_for


def test_follow_feed_matches_real_untouched_rules() -> None:
    from ab_monitor.notifications import assembly, rules
    from notifications_parity_scenarios import scenarios

    expected = json.loads((Path(__file__).parent / 'fixtures/notifications_parity_transcript.json').read_text())
    class FixtureClock:
        def iso(self): return '2026-10-06T00:00:00+00:00'
        def time(self): return 1791244800.0
    def factory(module, cache, users, forwarder, lookup):
        return assembly.services(cache, users, forwarder, lookup, clock=FixtureClock())
    assert scenarios(rules, factory) == expected


def test_modern_notifications_use_identity_port_without_monitor_auth(tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.integrations.legacy import build_runtime
    from test_modern_architecture import config_for

    monkeypatch.setenv('AB_MONITOR_AB_CONFIG', str(tmp_path / 'missing-ab.json'))
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        user = runtime.web_auth.create_first_user('fixture-owner', 'fixture-password')
        service = graph_for(runtime).notification_service
        forwarded = []
        service.forwarder = lambda owner, entry: forwarded.append((owner, entry))
        graph_for(runtime).follow_service.record_user_mikan_follow(user, 2968, 'Fixture')
        item = {'id': 19, 'title': 'Fixture', 'rss_link': 'https://mikanani.me/RSS/Bangumi?bangumiId=2968'}
        service.sweep_episode_release_notifications({'items': [{**item, 'episode_statuses': [{'episode': 1, 'status': 'complete'}]}]})
        service.sweep_episode_release_notifications({'items': [{**item, 'episode_statuses': [{'episode': 1, 'status': 'complete'}, {'episode': 2, 'status': 'complete'}]}]})
        feed = runtime.notifications.list(user)
        assert feed['unread_count'] == 1 and feed['items'][0]['episodes'] == [2.0]
        assert forwarded[0][0] == user['id']
        assert 'auth' not in vars(graph_for(runtime))
    finally:
        runtime.close()


def test_notification_services_import_and_run_without_old_core(tmp_path: Path) -> None:
    import os
    import subprocess
    import sys

    root = Path(__file__).resolve().parents[1]
    script = '''
import inspect, sys
from pathlib import Path
from ab_monitor.notifications.assembly import services
from ab_monitor.notifications.rules import user_follow_identity_keys
from notifications_parity_scenarios import MemoryCache
store = MemoryCache()
follows, notifications = services(store, lambda: [], lambda *args: None, lambda item: None)
for i in range(100):
    assert notifications.notifications_payload({'id': 'fixture'})['unread_count'] == 0
    assert follows.annotate_user_follows({'items': []}, {'id': 'fixture'})['user_follow']['count'] == 0
assert store.writes == []
assert user_follow_identity_keys({'id': 19}) == ['ab:19']
assert 'ab_bangumi_monitor' not in sys.modules and 'ab_monitor_legacy_core' not in sys.modules
assert Path(inspect.getfile(type(notifications))).resolve().is_relative_to(Path(sys.argv[1]).resolve())
'''
    result = subprocess.run([sys.executable, '-c', script, str(root / 'backend/ab_monitor/notifications')],
                            env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / 'backend'), str(root / 'tests')])),
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr


def test_two_services_do_not_forward_the_same_persisted_entry_twice(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.notifications.assembly import services
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    forwarded = []
    def forward(owner, entry):
        forwarded.append((owner, entry['id']))
    first = services(SqliteCacheAdapter(repository), lambda: [], forward, lambda item: None)[1]
    second = services(SqliteCacheAdapter(repository), lambda: [], forward, lambda item: None)[1]
    item = {'id': 19, 'title': 'Fixture'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(service._append_episode_release_entries, ['fixture-owner'], item, [2]) for service in [first, second]]
        for result in results:
            result.result(timeout=10)
    assert len(first.notifications_payload({'id': 'fixture-owner'})['items']) == 1
    assert len(forwarded) == 1


def test_cancelled_follow_mutation_has_no_write() -> None:
    import pytest
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.notifications.assembly import services
    from notifications_parity_scenarios import MemoryCache

    store = MemoryCache()
    follows, _ = services(store, lambda: [], None, lambda item: None)
    armed = False
    def cancel():
        if armed:
            raise InterruptedError('fixture cancellation')
    with external_execution(cancel):
        armed = True
        try:
            with pytest.raises(InterruptedError, match='fixture cancellation'):
                follows.record_user_mikan_follow('fixture-owner', 2968)
        finally:
            armed = False
    assert store.writes == []


@pytest.mark.parametrize('operation', ['follow', 'remove', 'remove_if_job', 'mark', 'append', 'sweep'])
def test_execution_authority_rejection_blocks_all_mutations(operation: str) -> None:
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.notifications.assembly import services
    from notifications_parity_scenarios import MemoryCache

    store = MemoryCache()
    follows, notifications = services(store, lambda: [{'id': 'fixture-owner'}], None, lambda item: None)
    follows.record_user_mikan_follow('fixture-owner', 2968)
    store.writes.clear()

    def reject_write(callback):
        raise InterruptedError('fixture lease lost at commit')

    actions = {
        'follow': lambda: follows.record_user_mikan_follow('fixture-owner', 2968),
        'remove': lambda: follows._remove_user_follow_keys('fixture-owner', ['mikan:2968']),
        'remove_if_job': lambda: follows.remove_user_mikan_follow_if_job('fixture-owner', 2968, 'fixture-job'),
        'mark': lambda: notifications.mark_notifications_read({'mark_all': True}, {'id': 'fixture-owner'}),
        'append': lambda: notifications._append_episode_release_entries(['fixture-owner'], {'id': 19}, [2]),
        'sweep': lambda: notifications.sweep_episode_release_notifications({'items': [{
            'id': 19, 'rss_link': 'https://mikanani.me/RSS/Bangumi?bangumiId=2968',
            'episode_statuses': [{'episode': 1, 'status': 'complete'}],
        }]}),
    }
    with external_execution(lambda: None, reject_write), pytest.raises(InterruptedError, match='lease lost at commit'):
        actions[operation]()
    assert store.writes == []


def test_execution_contexts_do_not_leak_between_threads() -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.notifications.assembly import services
    from notifications_parity_scenarios import MemoryCache

    store = MemoryCache()
    follows, _ = services(store, lambda: [], None, lambda item: None)
    barrier = Barrier(2)

    def cancelled():
        armed = False
        def checkpoint():
            if armed:
                raise InterruptedError('fixture cancellation')
        with external_execution(checkpoint):
            barrier.wait(timeout=5)
            armed = True
            try:
                with pytest.raises(InterruptedError):
                    follows.record_user_mikan_follow('cancelled-owner', 2968)
            finally:
                armed = False

    def active():
        barrier.wait(timeout=5)
        follows.record_user_mikan_follow('active-owner', 2968)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(cancelled), pool.submit(active)]
        for future in futures:
            future.result(timeout=10)
    assert follows._user_follow_keys('cancelled-owner') == set()
    assert follows._user_follow_keys('active-owner') == {'mikan:2968'}


@pytest.mark.parametrize('operation', ['follow-update', 'notification-append', 'notify-seen-set'])
def test_reclaimed_sqlite_job_rejects_late_domain_writes(tmp_path: Path, operation: str) -> None:
    from dataclasses import replace

    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.integrations.legacy import SqliteCacheAdapter
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.jobs.execution import ExecutionLost
    from ab_monitor.notifications.assembly import services
    from ab_monitor.repositories.state import StateRepository

    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    try:
        jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / 'jobs.lock'))
        identifier = jobs.submit(JobSubmission('subscribe', 'fixture', JobActor('owner'), payload={'dry_run': True})).job['id']
        claim = jobs.claim(identifier)
        context = jobs.execution_context(identifier, claim.token)
        follows, notifications = services(SqliteCacheAdapter(repository), lambda: [{'id': 'owner'}], None, lambda item: None)
        if operation == 'notify-seen-set':
            follows.record_user_mikan_follow('owner', 2968)
        keys = {'user_follows': 'owner', 'notify_feed': 'owner', 'notify_seen': '19'}
        before = {namespace: repository.get_cache_entry(namespace, key) for namespace, key in keys.items()}

        def reclaim_before_commit(callback):
            jobs.recover_after_restart(requeue=True)
            assert jobs.claim(identifier).ok
            return context.commit(callback)

        stale = replace(context, _commit=reclaim_before_commit)
        actions = {
            'follow-update': lambda: follows.record_user_mikan_follow('owner', 2968),
            'notification-append': lambda: notifications._append_episode_release_entries(['owner'], {'id': 19}, [2]),
            'notify-seen-set': lambda: notifications.sweep_episode_release_notifications({'items': [{
                'id': 19, 'rss_link': 'https://mikanani.me/RSS/Bangumi?bangumiId=2968',
                'episode_statuses': [{'episode': 1, 'status': 'complete'}],
            }]}),
        }
        with pytest.raises(ExecutionLost), external_execution(stale.checkpoint, stale.commit):
            actions[operation]()
        assert {namespace: repository.get_cache_entry(namespace, key) for namespace, key in keys.items()} == before
    finally:
        repository.engine.dispose()

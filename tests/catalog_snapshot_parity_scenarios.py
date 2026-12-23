"""Read-only and controlled refresh observations from the actual old owner."""
from __future__ import annotations

import copy
import threading
from types import SimpleNamespace

METHODS = ['_empty_status', '_refresh_worker', 'try_adopt_persisted_status', 'status_snapshot', 'status_item_by_id']


class SnapshotStore:
    def __init__(self):
        self.payload = None
        self.timestamp = 0.0
        self.writes = []
        self.read_failure = False
        self.write_failure = False

    def load(self):
        if self.read_failure:
            raise OSError('fixture snapshot read failed')
        return copy.deepcopy(self.payload), self.timestamp

    def save(self, payload, timestamp):
        if self.write_failure:
            raise OSError('fixture snapshot write failed')
        self.payload, self.timestamp = copy.deepcopy(payload), timestamp
        self.writes.append([copy.deepcopy(payload), timestamp])


def legacy_factory(core, store, callbacks):
    class Harness:
        pass
    for name in METHODS:
        setattr(Harness, name, getattr(core.Monitor, name))
    instance = Harness()
    instance.settings = SimpleNamespace(refresh_interval_seconds=60)
    instance.status_lock = threading.RLock()
    instance.latest_status = None
    instance.latest_status_ts = 0.0
    instance.refreshing = False
    instance.refresh_started_at = None
    instance.last_refresh_error = None
    instance._settings_payload = callbacks['settings']
    instance.public_smart_follow_queue = callbacks['queue']
    instance.process_smart_follow_queue = callbacks['process']
    instance.build = callbacks['build']
    instance.sweep_episode_release_notifications = callbacks['notify']
    instance.start_background_refresh = callbacks['start']
    def load():
        value, timestamp = store.load()
        instance.latest_status_ts = timestamp
        return value
    instance._load_status_cache = load
    instance._save_status_cache = store.save
    core.time = SimpleNamespace(time=lambda: 200.0)
    core.now_iso = lambda: '2026-10-06T00:00:00+00:00'
    return instance


def scenarios(core, factory):
    values = {}
    store = SnapshotStore()
    starts, calls = [], []
    notify_fails = False
    build_fails = False
    queue_fails = False
    def build(force_refresh=False):
        calls.append(['build', force_refresh])
        if build_fails:
            raise ValueError('fixture build failed')
        return {'items': [{'id': 19, 'title': 'fixture'}], 'fixture-extension': True}
    def process(limit):
        calls.append(['process', limit])
        if queue_fails:
            raise RuntimeError('fixture queue failed')
        return {'checked': 1}
    def notify(payload):
        calls.append(['notify', copy.deepcopy(payload)])
        if notify_fails:
            raise OSError('fixture notify failed')
    callbacks = {'settings': lambda: {'fixture-setting': True}, 'queue': lambda: [{'fixture-waiting': True}],
                 'build': build, 'process': process, 'notify': notify,
                 'start': lambda force_refresh=False: starts.append(force_refresh)}
    service = factory(core, store, callbacks)
    def observe(name, callback):
        try:
            values[name] = {'value': copy.deepcopy(callback())}
        except Exception as exc:
            values[name] = {'error': type(exc).__name__, 'message': str(exc)}
    def state():
        return {'latest': copy.deepcopy(service.latest_status), 'timestamp': service.latest_status_ts,
                'refreshing': service.refreshing, 'error': service.last_refresh_error,
                'writes': copy.deepcopy(store.writes), 'calls': copy.deepcopy(calls)}
    observe('empty-snapshot', lambda: service.status_snapshot())
    observe('empty-starts-refresh', lambda: starts)
    starts.clear()
    service.latest_status = {'items': [{'id': 19, 'title': 'fixture', 'nested': {'preserve': True}}]}
    service.latest_status_ts = 190.0
    observe('fresh-read', lambda: service.status_snapshot())
    before = len(store.writes)
    for _ in range(100):
        payload = service.status_snapshot()
        payload['items'][0]['nested']['preserve'] = False
    observe('hundred-fresh-reads-zero-write', lambda: len(store.writes) - before)
    observe('read-is-copy', lambda: service.latest_status)
    observe('fresh-no-start', lambda: starts)
    observe('lookup-int-string-id', lambda: service.status_item_by_id('19'))
    observe('lookup-missing', lambda: service.status_item_by_id(20))
    service.latest_status_ts = 100.0
    store.payload = {'items': [{'id': 20, 'title': 'new persisted'}]}
    store.timestamp = 195.0
    observe('adopt-newer-store', lambda: service.status_snapshot())
    observe('adopt-without-refresh', lambda: starts)
    observe('adopt-no-store-write', lambda: store.writes)
    observe('same-store-not-adopted', lambda: service.try_adopt_persisted_status())
    store.timestamp = 0.0
    store.payload = None
    observe('missing-store-not-adopted', lambda: service.try_adopt_persisted_status())
    observe('missing-store-keeps-timestamp', lambda: service.latest_status_ts)
    store.read_failure = True
    observe('read-failure-retains-snapshot', lambda: service.try_adopt_persisted_status())
    store.read_failure = False
    observe('explicit-refresh-now', lambda: service.status_snapshot(refresh_now=True))
    observe('explicit-force-refresh', lambda: service.status_snapshot(force_refresh=True))
    observe('explicit-start-flags', lambda: starts)
    calls.clear()
    service.refreshing = True
    service._refresh_worker(True)
    observe('refresh-success-persist-before-notify', state)
    calls.clear()
    notify_fails = True
    service._refresh_worker(False)
    observe('notification-failure-does-not-fail-refresh', state)
    notify_fails = False
    calls.clear()
    store.write_failure = True
    service._refresh_worker(False)
    observe('store-failure-retains-previous-snapshot', state)
    store.write_failure = False
    calls.clear()
    build_fails = True
    service._refresh_worker(False)
    observe('build-failure-retains-previous-snapshot', state)
    build_fails = False
    calls.clear()
    queue_fails = True
    service._refresh_worker(False)
    observe('queue-failure-does-not-run-build', state)
    queue_fails = False
    return values

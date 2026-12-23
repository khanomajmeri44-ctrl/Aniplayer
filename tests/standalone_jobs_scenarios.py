"""Observe actual standalone task outputs and full persistence with controlled inputs."""
import copy
import threading
from pathlib import Path

from legacy_test_support import load_legacy_module

root = Path(__file__).resolve().parents[1]
core = load_legacy_module(root / 'ab_bangumi_monitor.py')
NOW = '2026-10-07T10:00:00'
USER = {'id': 'owner', 'username': 'Owner', 'role': 'user'}
ADMIN = {'id': 'admin', 'username': 'Admin', 'role': 'admin'}

class Cache:

    def __init__(self, rows):
        self.rows = copy.deepcopy(rows)
        self.writes = []

    def get_any(self, n, k):
        assert (n, k) == ('background_jobs', 'items')
        return copy.deepcopy(self.rows)

    def set(self, n, k, rows):
        assert (n, k) == ('background_jobs', 'items')
        self.rows = copy.deepcopy(rows)
        self.writes.append(copy.deepcopy(rows))

def row(status='queued', owner='owner', **extra):
    return dict(id='fixture-job', type='subscribe', status=status, title='fixture', percent=4, owner_id=owner, owner_name='Owner', created_at=NOW, updated_at=NOW, payload={'keep': 'extension'}, unknown_extension={'retained': True}, **extra)

def observe(name, rows, operation):
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.cache = Cache(rows)
    monitor.job_lock = threading.RLock()
    monitor._build_background_job_service()
    monitor._jobs_cleanup_scheduled = False
    trace = []
    monitor.record_user_mikan_follow = lambda *args, **kwargs: trace.append({'follow': list(args), 'options': kwargs})
    try:
        result = {'returned': operation(monitor)}
    except Exception as e:
        result = {'raised': type(e).__name__, 'message': str(e)}
    assert not monitor._jobs_cleanup_scheduled, 'capture unexpectedly scheduled cleanup'
    return dict(name=name, initial=copy.deepcopy(rows), outcome=result, persisted=monitor.cache.rows, writes=monitor.cache.writes, follow=trace)

def _capture():
    cases = []
    for user in [USER, ADMIN]:
        rows = {'own': dict(row(), id='own'), 'other': dict(row(owner='other'), id='other'), 'system': dict(row(owner='system', system_task=True), id='system')}
        cases.append(observe('query-' + user['role'], rows, lambda m, u=user: m.jobs_payload(u)))
    for status in ['queued', 'running', 'waiting_input', 'canceling', 'canceled', 'succeeded', 'failed']:
        for action in ['cancel', 'delete']:
            cases.append(observe(action + '-' + status, {'fixture-job': row(status)}, lambda m, a=action: m.job_action_payload({'job_id': 'fixture-job', 'action': a}, USER)))
    for user in [USER, ADMIN]:
        cases.append(observe('system-delete-' + user['role'], {'fixture-job': row('failed', 'system', system_task=True)}, lambda m, u=user: m.job_action_payload({'job_id': 'fixture-job', 'action': 'delete'}, u)))
    cases.append(observe('uncancelable', {'fixture-job': row('running', cancelable=False)}, lambda m: m.job_action_payload({'job_id': 'fixture-job', 'action': 'cancel'}, USER)))
    for payload in [{}, {'job_id': 'fixture-job', 'action': 'invalid'}, {'job_id': 'missing', 'action': 'delete'}]:
        cases.append(observe('invalid-' + str(payload), {'fixture-job': row()}, lambda m, p=payload: m.job_action_payload(p, USER)))
    rows = {status: dict(row(status), id=status) for status in ['queued', 'running', 'waiting_input', 'canceling', 'canceled', 'succeeded', 'failed']}
    cases.append(observe('standalone-restart-policy', rows, lambda m: m.mark_stale_background_jobs()))
    for dry in [False, True]:
        payload = {'mikan_bangumi_id': 7, 'display_title': 'Fixture', 'client_action_key': 'fixture-action', 'dry_run': dry, 'extension': {'keep': True}}
        cases.append(observe('submit-' + str(dry), {}, lambda m, p=payload: m.enqueue_subscribe_job(p, USER, start_thread=False)))
        existing = row()
        existing.update(mikan_bangumi_id=7, action_key='fixture-action')
        cases.append(observe('dedupe-' + str(dry), {'fixture-job': existing}, lambda m, p=payload: m.enqueue_subscribe_job(p, USER, start_thread=False)))
    for hashes in [[], ['invalid'], ['a' * 40, 'A' * 40, 'b' * 40]]:
        cases.append(observe('upload-' + str(hashes), {}, lambda m, h=hashes: m.enqueue_upload_finalize_job(h, USER, 'Fixture', save_path='/downloads/fixture', reannounce=True)))
    cases.append(observe('public-extension', {'fixture-job': row(result={'message': 'complete', 'waiting': True}, error='fixture error', system_task=False)}, lambda m: m._public_job(m.cache.rows['fixture-job'])))
    return cases

def capture():
    from unittest.mock import patch
    with patch.object(core, 'now_iso', lambda: NOW), patch.object(core.secrets, 'token_urlsafe', lambda length: 'fixture-new-job'), patch.object(core.time, 'time', lambda: core.parse_iso_timestamp(NOW)):
        return _capture()


def _capture_extra():
    cases = []
    payload = {'mikan_bangumi_id': 7, 'display_title': 'Fixture'}
    cases.append(observe('submit-empty-idempotency-key', {}, lambda m: m.enqueue_subscribe_job(payload, USER, start_thread=False)))
    for stamp in [NOW, '2026-10-05T10:00:00']:
        cases.append(observe('query-canceling-' + stamp, {'fixture-job': dict(row('canceling'), updated_at=stamp)}, lambda m: m.jobs_payload(USER)))
    rows = {'fixture-job': dict(row('failed'), updated_at='2026-10-05T10:00:00')}
    cases.append(observe('startup-expired-terminal', rows, lambda m: m.mark_stale_background_jobs()))
    cases.append(observe('startup-no-change', {'fixture-job': row('waiting_input')}, lambda m: m.mark_stale_background_jobs()))
    cases.append(observe('public-private-path', {'fixture-job': row(error='failed /downloads/private/file.mkv', message='server /downloads/private/file.mkv')}, lambda m: m.jobs_payload(USER)))
    return cases

def capture_extra():
    from unittest.mock import patch
    with patch.object(core, "now_iso", lambda: NOW), patch.object(core.secrets, "token_urlsafe", lambda length: "fixture-new-job"), patch.object(core.time, "time", lambda: core.parse_iso_timestamp(NOW)):
        return _capture_extra()

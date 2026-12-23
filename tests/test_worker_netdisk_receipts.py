import io
import json
import threading
from urllib.request import Request

import pytest
from ab_monitor.capabilities.external import ContextExternalExecution, external_execution
from ab_monitor.persistence.execution import completed_operation_receipts
from ab_monitor.runtime.netdisk import GuardedNetdiskTransport

URL = 'https://api-drive.mypikpak.com/drive/v1/files'
HASH = 'a' * 40


def request(url=URL, method='POST', magnet=None):
    return Request(url, data=json.dumps({'url': {'url': magnet or f'magnet:?xt=urn:btih:{HASH}&dn=synthetic-secret'},
                                        'upload_type': 'UPLOAD_TYPE_URL'}).encode(),
                   method=method, headers={'Authorization': 'Bearer synthetic-secret'})


class Response(io.BytesIO):
    status = 200
    def __init__(self, raw, on_read=lambda: None):
        super().__init__(raw)
        self.on_read = on_read
        self.read_sizes = []
    def read(self, size=-1):
        self.read_sizes.append(size)
        self.on_read()
        return super().read(size)


@pytest.mark.parametrize('stage', ['open', 'read'])
def test_accepted_post_receipt_survives_stop_and_normal_businesswrite_does_not(stage):
    stopped, events, calls, writes = threading.Event(), [], [], []
    response = Response(b'{"task":{"id":"accepted-task"},"access_token":"synthetic-secret"}',
                        on_read=stopped.set if stage == 'read' else lambda: None)
    def check():
        if stopped.is_set():
            raise InterruptedError('execution lost')
    def open_response(req, timeout):
        calls.append(req.full_url)
        if stage == 'open':
            stopped.set()
        return response
    transport = GuardedNetdiskTransport(open_response, ContextExternalExecution())
    with (completed_operation_receipts(lambda *args: events.append(args)),
          pytest.raises(InterruptedError), external_execution(check)):
        with transport.open(request(), 3) as stream:
            stream.read()
        writes.append('late-businesswrite')
    assert events == [('pikpak', '/drive/v1/files', 'accepted-task')]
    assert response.closed
    assert calls == [URL] and writes == []
    assert 'synthetic-secret' not in str(events)


def test_successful_post_records_receipt_and_preserves_caller_body():
    events = []
    raw = b'{"task":{"id":"accepted-task"},"name":"synthetic-private-name"}'
    response = Response(raw)
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with completed_operation_receipts(lambda *args: events.append(args)), transport.open(request(), 3) as stream:
        assert stream.read(5) + stream.read() == raw
    assert events == [('pikpak', '/drive/v1/files', 'accepted-task')]
    assert response.closed


def test_missing_id_falls_back_to_hash_without_recording_magnet_name_or_token():
    events = []
    response = Response(b'{}')
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with completed_operation_receipts(lambda *args: events.append(args)), transport.open(request(), 3) as stream:
        assert stream.read() == b'{}'
    assert events == [('pikpak', '/drive/v1/files', HASH)]


@pytest.mark.parametrize('raw', [b'{"task":{"id":"http://secret@internal/token"}}', b'not-json', b'x' * (2 * 1024 * 1024 + 30)])
def test_untrusted_or_oversized_body_never_enters_receipt_and_capture_is_bounded(raw):
    events = []
    response = Response(raw)
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with completed_operation_receipts(lambda *args: events.append(args)), transport.open(request(), 3) as stream:
        stream.read()
    assert events == [('pikpak', '/drive/v1/files', HASH)]
    assert all(0 < size <= 2 * 1024 * 1024 + 1 for size in response.read_sizes)
    assert response.closed


@pytest.mark.parametrize('method,url,status', [('GET', URL, 200), ('POST', 'https://evil.example/drive/v1/files', 200),
                                             ('POST', URL, 500), ('POST', URL + '/delete', 200)])
def test_other_operations_keep_lazy_guarded_streaming_and_have_no_receipt(method, url, status):
    events = []
    response = Response(b'{}')
    response.status = status
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with completed_operation_receipts(lambda *args: events.append(args)):
        stream = transport.open(request(url=url, method=method), 3)
        assert response.read_sizes == []
        with stream:
            assert stream.read(1) == b'{'
    assert events == [] and response.closed


def test_outside_receipt_context_late_post_is_closed_without_reading():
    stopped = threading.Event()
    response = Response(b'{"task":{"id":"accepted-task"}}')
    def open_response(*_):
        stopped.set()
        return response
    def check():
        if stopped.is_set():
            raise InterruptedError('stopped')
    transport = GuardedNetdiskTransport(open_response, ContextExternalExecution())
    with pytest.raises(InterruptedError), external_execution(check):
        transport.open(request(), 3)
    assert response.closed and response.read_sizes == []


def test_already_stopped_context_never_opens_another_request():
    calls = []
    transport = GuardedNetdiskTransport(lambda *_: calls.append('opened'), ContextExternalExecution())
    def check():
        raise InterruptedError('stopped')
    with completed_operation_receipts(lambda *_: None), pytest.raises(InterruptedError), external_execution(check):
        transport.open(request(), 3)
    assert calls == []


@pytest.mark.parametrize('phase', ['open', 'read'])
@pytest.mark.parametrize('lost', ['stop', 'lease'])
def test_real_maintenance_lane_keeps_only_accepted_receipt_after_ownership_loss(tmp_path, phase, lost):
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.worker_scheduling import MaintenanceLane, PeriodicSpec
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    entered, release, stop = threading.Event(), threading.Event(), threading.Event()
    calls = []
    def wait_response():
        entered.set()
        assert release.wait(2)
    response = Response(b'{"task":{"id":"accepted-task"},"web_content_link":"https://secret@internal/private"}',
                        on_read=wait_response if phase == 'read' else lambda: None)
    def open_response(req, timeout):
        calls.append(req.full_url)
        if phase == 'open':
            wait_response()
        return response
    transport = GuardedNetdiskTransport(open_response, ContextExternalExecution())
    def operation():
        with transport.open(request(), 3) as stream:
            stream.read()
        repository.set_meta('late-business-write', 'must-not-save')
    lane = MaintenanceLane(repository, 'receipt-test', stop,
                           (PeriodicSpec('pikpak', operation), PeriodicSpec('next', lambda: calls.append('next'))))
    try:
        assert lane.tick()
        assert entered.wait(1)
        if lost == 'stop':
            stop.set()
        else:
            assert repository.acquire_lease(lane.lease_key, lane.lease_owner, 0)
            assert repository.acquire_lease(lane.lease_key, 'successor', 120)
        release.set()
        lane.join(2)
        assert not lane.alive()
        assert calls == [URL]
        assert repository.get_meta('late-business-write') == ''
        events = [row for row in repository.audit_events() if row['action'] == 'worker.external.accepted']
        assert len(events) == 1
        assert {key: events[0]['details'][key] for key in ['provider', 'operation', 'identity']} == {
            'provider': 'pikpak', 'operation': '/drive/v1/files', 'identity': 'accepted-task'}
        assert 'secret' not in str(events) and 'internal' not in str(events)
        assert response.closed
        if lost == 'lease':
            assert repository.lease_owned(lane.lease_key, 'successor')
    finally:
        release.set()
        lane.stop()
        lane.join(2)
        repository.engine.dispose()


def test_success_http_error_payload_is_not_a_claim_of_accepted_task():
    events = []
    response = Response(b'{"error":"rejected","error_description":"synthetic-secret"}')
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with completed_operation_receipts(lambda *args: events.append(args)), transport.open(request(), 3) as stream:
        assert b'rejected' in stream.read()
    assert events == [] and response.closed


def test_read_failure_preserves_correlation_receipt_and_original_stop():
    stopped, events = threading.Event(), []
    class FailedResponse(Response):
        def read(self, size=-1):
            stopped.set()
            raise OSError('synthetic-network-error')
    response = FailedResponse(b'')
    def check():
        if stopped.is_set():
            raise InterruptedError('original-stop')
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with (completed_operation_receipts(lambda *args: events.append(args)),
          pytest.raises(InterruptedError, match='original-stop'), external_execution(check)):
        transport.open(request(), 3)
    assert events == [('pikpak', '/drive/v1/files', HASH)]
    assert response.closed


def test_receipt_callback_error_does_not_replace_stop_when_response_read_fails():
    stopped = threading.Event()
    class FailedResponse(Response):
        def read(self, size=-1):
            stopped.set()
            raise OSError('read-failed')
    response = FailedResponse(b'')
    def check():
        if stopped.is_set():
            raise InterruptedError('original-stop')
    def unavailable_receipt(*_):
        raise RuntimeError('audit-unavailable')
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with (completed_operation_receipts(unavailable_receipt),
          pytest.raises(InterruptedError, match='original-stop'), external_execution(check)):
        transport.open(request(), 3)
    assert response.closed


def test_deeply_nested_untrusted_json_cannot_replace_stop_or_enter_receipt():
    stopped, events = threading.Event(), []
    raw = b'[' * 10000 + b'0' + b']' * 10000
    response = Response(raw, stopped.set)
    def check():
        if stopped.is_set():
            raise InterruptedError('original-stop')
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with (completed_operation_receipts(lambda *args: events.append(args)),
          pytest.raises(InterruptedError, match='original-stop'), external_execution(check)):
        transport.open(request(), 3)
    assert events == [('pikpak', '/drive/v1/files', HASH)]
    assert response.closed

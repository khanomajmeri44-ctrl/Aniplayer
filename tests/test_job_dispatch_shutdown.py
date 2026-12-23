import contextlib
import threading
import time
from types import SimpleNamespace

import pytest
from ab_monitor.jobs import JobActor, JobSubmission
from ab_monitor.services.job_dispatch import JobHandlerRegistry, ThreadedJobDispatcher
from job_domain_test_support import build_job_service
from test_job_dispatch import FakeRepository


def registry(handler):
    value = JobHandlerRegistry()
    value.register('quark_fetch', handler)
    return value


def job(identifier='one'):
    return {'id': identifier, 'type': 'quark_fetch'}


@pytest.mark.parametrize('external_stop', [False, True])
def test_stop_revokes_claim_while_network_is_blocked_and_closes_admission(external_stop):
    jobs = build_job_service()
    identifier = jobs.submit(JobSubmission(job_type='quark_fetch', title='test', actor=JobActor('owner', 'Owner'))).job['id']
    started, release, worker_stop = threading.Event(), threading.Event(), threading.Event()
    tokens, writes, outcomes = [], [], []
    def handler(identifier, _job):
        claim = jobs.claim(identifier)
        assert claim.ok
        tokens.append(claim.token)
        context = jobs.execution_context(identifier, claim.token)
        started.set()
        assert release.wait(3)
        with contextlib.suppress(InterruptedError):
            context.commit(lambda: writes.append('late-network-publication'))
        outcomes.append(jobs.complete(identifier, token=claim.token).ok)
    dispatcher = ThreadedJobDispatcher(None, 'worker', worker_stop=worker_stop, keepalive_seconds=60)
    handlers = registry(handler)
    try:
        assert dispatcher.dispatch(handlers, jobs.get(identifier))
        assert started.wait(2)
        if external_stop:
            worker_stop.set()
        else:
            dispatcher.stop()
        deadline = time.monotonic() + .5
        while jobs.execution_state(identifier, tokens[0]) == 'active' and time.monotonic() < deadline:
            time.sleep(.005)
        assert jobs.execution_state(identifier, tokens[0]) == 'lost'
        assert not jobs.progress(identifier, token=tokens[0], percent=80).ok
        assert not dispatcher.dispatch(handlers, job('another'))
    finally:
        release.set()
        dispatcher.join_idle(2)
    assert writes == [] and outcomes == [False]
    assert dispatcher.inflight() == ()


def test_thread_start_failure_releases_lease_and_cleans_admission(monkeypatch):
    repository = FakeRepository()
    dispatcher = ThreadedJobDispatcher(repository, 'worker')
    def cannot_start(_thread):
        raise RuntimeError('synthetic startup failure')
    monkeypatch.setattr(threading.Thread, 'start', cannot_start)
    assert not dispatcher.dispatch(registry(lambda *_: pytest.fail('must not run')), job())
    assert dispatcher.inflight() == ()
    assert repository.released == [('job-run:one', 'worker:job:one')]


def test_keeper_start_failure_cleans_inflight_without_running_handler(monkeypatch):
    repository = FakeRepository()
    dispatcher = ThreadedJobDispatcher(repository, 'worker')
    actual_start = threading.Thread.start
    def fail_keeper(thread):
        if thread.name.startswith('job-lease-'):
            raise RuntimeError('synthetic keeper failure')
        actual_start(thread)
    monkeypatch.setattr(threading.Thread, 'start', fail_keeper)
    calls = []
    assert dispatcher.dispatch(registry(lambda *_: calls.append('handler')), job())
    dispatcher.join_idle(2)
    assert calls == [] and dispatcher.inflight() == ()
    assert repository.released == [('job-run:one', 'worker:job:one')]


def test_join_idle_uses_one_shared_total_deadline():
    waits = []
    def join(*, timeout):
        waits.append(timeout)
        time.sleep(timeout)
    dispatcher = ThreadedJobDispatcher(None, 'worker')
    dispatcher._threads = {str(i): SimpleNamespace(is_alive=lambda: True, join=join) for i in range(3)}
    start = time.monotonic()
    dispatcher.join_idle(.06)
    assert time.monotonic() - start < .12
    assert sum(waits) < .08


def test_expired_owned_lease_is_not_reacquired_and_claim_is_revoked():
    jobs = build_job_service()
    identifier = jobs.submit(JobSubmission(job_type='quark_fetch', title='test', actor=JobActor('owner', 'Owner'))).job['id']
    entered, release, owned = threading.Event(), threading.Event(), threading.Event()
    owned.set()
    tokens = []
    class Repository(FakeRepository):
        def lease_owned(self, *_):
            return owned.is_set()
    repository = Repository()
    def handler(identifier, _job):
        tokens.append(jobs.claim(identifier).token)
        entered.set()
        release.wait(3)
    dispatcher = ThreadedJobDispatcher(repository, 'worker', keepalive_seconds=.02)
    try:
        assert dispatcher.dispatch(registry(handler), jobs.get(identifier))
        assert entered.wait(2)
        owned.clear()
        deadline = time.monotonic() + .4
        while jobs.execution_state(identifier, tokens[0]) == 'active' and time.monotonic() < deadline:
            time.sleep(.005)
        assert jobs.execution_state(identifier, tokens[0]) == 'lost'
        assert len(repository.acquired) == 1
    finally:
        release.set()
        dispatcher.join_idle(2)


def test_stop_does_not_wait_for_claim_store_lock_and_late_write_is_rejected():
    from job_domain_test_support import job_store_for
    jobs = build_job_service()
    identifier = jobs.submit(JobSubmission(job_type='quark_fetch', title='test', actor=JobActor('owner', 'Owner'))).job['id']
    entered, release_handler, locked, release_lock = (threading.Event() for _ in range(4))
    outcomes = []
    def handler(identifier, _job):
        claim = jobs.claim(identifier)
        assert claim.ok
        entered.set()
        release_handler.wait(3)
        outcomes.append(jobs.complete(identifier, token=claim.token).ok)
    def hold_store():
        with job_store_for(jobs).lock:
            locked.set()
            release_lock.wait(1)
    dispatcher = ThreadedJobDispatcher(None, 'worker', keepalive_seconds=60)
    locker = threading.Thread(target=hold_store)
    try:
        assert dispatcher.dispatch(registry(handler), jobs.get(identifier))
        assert entered.wait(2)
        locker.start()
        assert locked.wait(2)
        before = time.monotonic()
        dispatcher.stop()
        assert time.monotonic() - before < .25
    finally:
        release_lock.set()
        release_handler.set()
        locker.join(2)
        dispatcher.join_idle(2)
    assert outcomes == [False]


def test_stop_does_not_wait_for_lease_acquisition_and_pending_admission_is_abandoned():
    entered, release = threading.Event(), threading.Event()
    class Repository(FakeRepository):
        def acquire_lease(self, *args):
            entered.set()
            release.wait(1)
            return super().acquire_lease(*args)
    repository = Repository()
    dispatcher = ThreadedJobDispatcher(repository, 'worker')
    results, calls = [], []
    submitting = threading.Thread(target=lambda: results.append(dispatcher.dispatch(registry(lambda *_: calls.append('handler')), job())))
    try:
        submitting.start()
        assert entered.wait(2)
        before = time.monotonic()
        dispatcher.stop()
        assert time.monotonic() - before < .25
    finally:
        release.set()
        submitting.join(2)
        dispatcher.join_idle(2)
    assert results == [False] and calls == []
    assert dispatcher.inflight() == ()
    assert repository.released == [('job-run:one', 'worker:job:one')]

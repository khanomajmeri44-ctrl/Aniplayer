"""Real factory regressions found by the final whole-branch review."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path
from urllib.request import Request

import pytest
from ab_monitor.jobs.contracts import JobActor, JobSubmission
from ab_monitor.runtime.factory import build_runtime
from runtime_test_support import graph_for, jobs_for
from test_runtime_factory_domain import _config

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("operation", ["cache", "push-register", "push-unregister", "push-config",
                                       "follow-delete", "job-submit", "job-cancel", "media-root"])
def test_held_write_capabilities_reject_closed_runtime(tmp_path, operation):
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    actor = JobActor("fixture-owner")
    submission = JobSubmission("subscribe", "fixture", actor)
    job = runtime.jobs.web.submission.submit(submission).job
    runtime.cache.set("user_follows", actor.user_id, {"preserved": True})
    runtime.web_push.register(actor.user_id, "xiaomi", "fixture-registration")
    before_settings = runtime.repository.load_settings()
    before_jobs = runtime.repository.get_cache_entry("background_jobs", "items")
    before_follows = runtime.repository.get_cache_entry("user_follows", actor.user_id)
    before_push = runtime.web_push.registration(actor.user_id)
    runtime.close()
    operations = {
        "cache": lambda: runtime.cache.set("closed-fixture", "late", {"late": True}),
        "push-register": lambda: runtime.web_push.register(actor.user_id, "xiaomi", "late-registration"),
        "push-unregister": lambda: runtime.web_push.unregister(actor.user_id),
        "push-config": lambda: runtime.web_push.save_config({"xiaomi": {"app_secret": "fixture-secret"}}),
        "follow-delete": lambda: runtime.web_catalog.remove_personal_follow_state(actor.user_id),
        "job-submit": lambda: runtime.jobs.web.submission.submit(submission),
        "job-cancel": lambda: runtime.jobs.web.control.job_action({"job_id": job["id"], "action": "cancel"}, actor),
        "media-root": lambda: runtime.media_catalog.roots.apply("/fixture/late-media", "/downloads", sync_external=False),
    }
    with pytest.raises(InterruptedError, match="runtime is closing"):
        operations[operation]()
    assert runtime.repository.get_cache_entry("closed-fixture", "late") is None
    assert runtime.repository.load_settings() == before_settings
    assert runtime.repository.get_cache_entry("background_jobs", "items") == before_jobs
    assert runtime.repository.get_cache_entry("user_follows", actor.user_id) == before_follows
    assert runtime.web_push.registration(actor.user_id) == before_push


def test_held_netdisk_transport_does_not_open_after_close(tmp_path, monkeypatch):
    from ab_monitor.runtime import factory

    calls = []

    class Transport:
        def open(self, *args, **kwargs):
            calls.append("network")
            raise AssertionError("closed runtime started network")

    monkeypatch.setattr(factory, "build_purpose_opener", lambda *a, **k: Transport())
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    runtime.close()
    with pytest.raises(InterruptedError, match="runtime is closing"):
        runtime.pikpak.open_response(Request("https://fixture.invalid/media"), 3)
    assert calls == []


def test_held_job_context_cannot_run_business_callback_after_close(tmp_path):
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    jobs = jobs_for(runtime)
    job = jobs.submit(JobSubmission("subscribe", "fixture", JobActor("fixture-owner"))).job
    claim = jobs.claim(job["id"], "subscribe")
    context = jobs.execution_context(job["id"], claim.token)
    callbacks = []
    runtime.close()
    with pytest.raises(InterruptedError, match="runtime is closing"):
        context.commit(lambda: callbacks.append("late-business-write"))
    assert callbacks == []


@pytest.mark.parametrize("phase", ["late-open", "held-read"])
@pytest.mark.parametrize("stop", ["close", "cancel", "reclaim"])
def test_netdisk_late_response_is_closed_without_reading(tmp_path, monkeypatch, phase, stop):
    from ab_monitor.capabilities.external import external_execution
    from ab_monitor.runtime import factory

    runtime = build_runtime(_config(tmp_path), compatibility=False)
    jobs = jobs_for(runtime)
    actor = JobActor("fixture-owner")
    job = jobs.submit(JobSubmission("pikpak_retrieve", "fixture", actor)).job
    claim = jobs.claim(job["id"], "pikpak_retrieve")
    context = jobs.execution_context(job["id"], claim.token)
    entered, release = threading.Event(), threading.Event()
    reads, values, errors = [], [], []

    class Response:
        closed = False

        def read(self, size=-1):
            reads.append(size)
            return b"controlled media bytes"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.closed = True

    response = Response()

    class Transport:
        def open(self, *args, **kwargs):
            if phase == "late-open":
                entered.set()
                assert release.wait(5)
            return response

    monkeypatch.setattr(factory, "build_purpose_opener", lambda *a, **k: Transport())

    def transfer():
        try:
            with external_execution(context.checkpoint, context.commit), runtime.pikpak.open_response(Request("https://fixture.invalid/media"), 3) as stream:
                if phase == "held-read":
                    entered.set()
                    assert release.wait(5)
                values.append(stream.read(4))
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=transfer)
    worker.start()
    try:
        assert entered.wait(5)
        if stop == "close":
            runtime.close()
        elif stop == "cancel":
            jobs.job_action({"job_id": job["id"], "action": "cancel"}, actor)
        else:
            assert jobs.invalidate_execution(job["id"], claim.token)
    finally:
        release.set()
        worker.join(5)
        runtime.close()
    assert not worker.is_alive()
    assert reads == [] and values == []
    assert response.closed
    assert len(errors) == 1 and isinstance(errors[0], InterruptedError)


def test_shutdown_drains_accepted_nested_write_and_rejects_new_admissions(tmp_path):
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    execution = graph_for(runtime).execution
    entered, closing, release, closed = (threading.Event() for _ in range(4))
    errors = []

    def write():
        try:
            def accepted():
                entered.set()
                assert release.wait(5)
                runtime.cache.set("drain-fixture", "accepted", {"complete": True})
            execution.commit(accepted)
        except BaseException as error:
            errors.append(error)

    def close():
        closing.set()
        try:
            runtime.close()
        except BaseException as error:
            errors.append(error)
        finally:
            closed.set()

    writer, closer = threading.Thread(target=write), threading.Thread(target=close)
    writer.start()
    try:
        assert entered.wait(3)
        closer.start()
        assert closing.wait(3)
        assert not closed.wait(0.1)
    finally:
        release.set()
        writer.join(5)
        closer.join(5)
    assert not writer.is_alive() and not closer.is_alive()
    assert errors == []
    assert closed.is_set()
    assert runtime.cache.get_any("drain-fixture", "accepted") == {"complete": True}
    with pytest.raises(InterruptedError, match="runtime is closing"):
        runtime.cache.set("drain-fixture", "new", {"late": True})


def test_late_thumbnail_result_is_not_published_or_retried(tmp_path):
    runtime = build_runtime(_config(tmp_path), compatibility=False)
    source = tmp_path / "controlled.mkv"
    source.write_bytes(b"preserve controlled source")
    source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    entered, release = threading.Event(), threading.Event()
    calls, results, errors = [], [], []

    class Storage:
        def resolve_path(self, path):
            return path.resolve()

        def probe_readable(self, path):
            return None

        def stat_path(self, path):
            return path.stat()

        def run_thumbnail(self, command, path, *, temporary, timeout):
            calls.append(command)
            entered.set()
            assert release.wait(5)
            temporary.write_bytes(b"controlled thumbnail")
            return subprocess.CompletedProcess(command, 0)

    runtime.thumbnails.video = lambda *args: {"file": {"path": str(source)}}
    runtime.thumbnails.trusted_path = lambda path: path == source
    runtime.thumbnails.storage = lambda: Storage()

    def render():
        try:
            results.append(runtime.thumbnails.render(1, 1))
        except BaseException as error:
            errors.append(error)

    worker = threading.Thread(target=render)
    worker.start()
    try:
        assert entered.wait(5)
        runtime.close()
    finally:
        release.set()
        worker.join(5)
        runtime.close()
    assert not worker.is_alive()
    assert results == []
    assert len(errors) == 1 and isinstance(errors[0], InterruptedError)
    assert len(calls) == 1
    assert not list((tmp_path / "static" / "episode-thumbnails").glob("*.jpg"))
    assert hashlib.sha256(source.read_bytes()).hexdigest() == source_hash


@pytest.mark.parametrize("competing_operation", ["cache", "compatibility-submit"])
def test_job_completion_and_runtime_mutation_do_not_invert_locks(tmp_path, competing_operation):
    # A separate process makes a RED deadlock bounded without leaking a desktop
    # thread. The scheduling events surround real task and runtime operations.
    program = r'''
import faulthandler, os, sys, threading
from pathlib import Path
from runtime_test_support import capture_runtime_assembly, graph_for, identity_for, jobs_for
from test_runtime_factory_domain import _config
from ab_monitor.capabilities.external import external_execution
from ab_monitor.jobs.contracts import JobActor, JobSubmission
from ab_monitor.runtime.compatibility import bind_compatibility
from ab_monitor.runtime.factory import build_runtime
with capture_runtime_assembly():
    rt = build_runtime(_config(Path(sys.argv[1])), compatibility=False)
    graph, jobs = graph_for(rt), jobs_for(rt)
    actor = JobActor('fixture-owner')
    records = [jobs.submit(JobSubmission('subscribe', 'fixture', actor)).job for _ in range(2)]
    claims = [jobs.claim(row['id'], 'subscribe') for row in records]
    contexts = [jobs.execution_context(row['id'], claim.token) for row, claim in zip(records, claims)]
    ready, entered, competing = threading.Event(), threading.Event(), threading.Event()
    errors = []
    compatibility = bind_compatibility(graph, rt.web_auth, identity_for(rt), rt.jobs.web)
    original_submit = jobs.submit
    def announce_submit(*args, **kwargs):
        competing.set()
        return original_submit(*args, **kwargs)
    if sys.argv[2] == 'compatibility-submit':
        jobs.submit = announce_submit
    def completion():
        try:
            assert ready.wait(3)
            def follow():
                entered.set()
                assert competing.wait(3)
                graph.follow_service.record_user_mikan_follow(actor.user_id, 7, 'fixture', overwrite=True)
            contexts[0].commit(follow)
        except BaseException as error:
            errors.append(error)
    def mutation():
        try:
            if sys.argv[2] == 'cache':
                checks = [0]
                def check():
                    checks[0] += 1
                    if checks[0] == 2:
                        competing.set()
                    contexts[1].checkpoint()
                with external_execution(check, contexts[1].commit):
                    ready.set()
                    assert entered.wait(3)
                    graph.execution.commit(lambda: rt.cache.set('concurrency-fixture', 'key', {'ok': True}))
            else:
                ready.set()
                assert entered.wait(3)
                compatibility.jobs.submit_subscription({'mikan_bangumi_id': 8}, {'id': actor.user_id, 'username': 'fixture'})
        except BaseException as error:
            errors.append(error)
    threads = [threading.Thread(target=completion, daemon=True), threading.Thread(target=mutation, daemon=True)]
    for thread in threads: thread.start()
    for thread in threads: thread.join(4)
    if any(thread.is_alive() for thread in threads):
        faulthandler.dump_traceback()
        os._exit(2)
    assert errors == [], errors
    assert graph.cache.get_any('user_follows', actor.user_id)['items']
    rt.close()
'''
    result = subprocess.run([sys.executable, "-c", program, str(tmp_path), competing_operation], cwd=ROOT,
                            env=dict(os.environ, PYTHONPATH=os.pathsep.join([str(ROOT / "backend"), str(ROOT / "tests")])),
                            capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr

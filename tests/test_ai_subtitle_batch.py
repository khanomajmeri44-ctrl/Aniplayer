import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.aisubs.batch import BATCH_JOB_TYPE, run_batch, submit_batch
from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
from ab_monitor.jobs.ports import build_domain_job_capabilities
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.job_dispatch import ThreadedJobDispatcher
from ab_monitor.worker import Worker
from job_domain_test_support import register_job_store


class FakeSubtitleService:
    def __init__(self, runtime, capabilities, *, fail_episode=None):
        self._runtime = runtime
        self._capabilities = capabilities
        self._config_payload = SimpleNamespace(enabled=True, usable=True)
        self._sleep = lambda _seconds: None
        self.fail_episode = fail_episode
        self.submissions = []

    def _config(self):
        return self._config_payload

    def _jobs(self):
        return self._capabilities

    def _project(self, job, actor):
        return self._capabilities.queries.public_projection(job, actor=actor)

    def submit_payload(self, actor, body, *, enforce_user_limit=True):
        self.submissions.append((actor, dict(body), enforce_user_limit))
        result = self._capabilities.submission.submit(JobSubmission(
            "ai_subtitle", f"AI 字幕 · 第{body['episode']:g}集", actor, payload=dict(body),
        ))
        claim = self._capabilities.execution.claim(result.job["id"], "ai_subtitle")
        assert claim.ok and claim.token
        if body.get("episode") == self.fail_episode:
            self._capabilities.execution.fail(result.job["id"], token=claim.token, error="合成失败")
        else:
            self._capabilities.execution.complete(result.job["id"], token=claim.token, result={"message": "完成"})
        return {"ok": True, "job": self._project(result.job, actor)}


def fixture(tmp_path: Path, *, fail_episode=None):
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    store = SqliteJobStore(repository, tmp_path / "jobs.lock")
    jobs = register_job_store(BackgroundJobService(store), store)
    capabilities = build_domain_job_capabilities(jobs, frozenset({"ai_subtitle", BATCH_JOB_TYPE}))
    item = {
        "title": "测试作品",
        "episode_statuses": [
            {"episode": 1, "playable": True},
            {"episode": 2, "playable": False},
            {"episode": 3, "playable": True},
        ],
    }
    sources = SimpleNamespace(
        status_item_by_id=lambda _bangumi_id: item,
        status_snapshot=lambda **_kwargs: None,
        video_candidates_for_item=lambda _item, episode, _kind: [{}] if episode in {1, 3} else [],
    )
    runtime = SimpleNamespace(playback_sources=sources, repository=repository, jobs=jobs.capabilities())
    return FakeSubtitleService(runtime, capabilities, fail_episode=fail_episode), capabilities


def test_batch_plans_only_playable_episodes_and_runs_serially(tmp_path: Path) -> None:
    service, capabilities = fixture(tmp_path)
    actor = JobActor("u1")
    callback = {"owner_id": "u1", "thread_id": "t1", "run_id": "r1"}
    submitted = submit_batch(service, actor, {"bangumi_id": 1000000001}, agent_callback=callback)
    job_id = submitted["job"]["id"]
    parent = capabilities.queries.get(job_id)
    assert parent["type"] == BATCH_JOB_TYPE
    assert parent["payload"]["agent_followup"] == callback
    assert [entry["episode"] for entry in parent["payload"]["episodes"]] == [1.0, 3.0]
    run_batch(service, job_id)
    parent = capabilities.queries.get(job_id)
    assert parent["status"] == "succeeded"
    assert parent["aisubs_batch"]["succeeded_episodes"] == 2
    assert [body["episode"] for _actor, body, _limit in service.submissions] == [1.0, 3.0]
    assert all(limit is False for _actor, _body, limit in service.submissions)


def test_batch_partial_failure_is_explicit_and_other_episodes_continue(tmp_path: Path) -> None:
    service, capabilities = fixture(tmp_path, fail_episode=3)
    submitted = submit_batch(service, JobActor("u1"), {"bangumi_id": 1000000001})
    job_id = submitted["job"]["id"]
    run_batch(service, job_id)
    parent = capabilities.queries.get(job_id)
    assert parent["status"] == "failed"
    assert parent["aisubs_batch"]["succeeded_episodes"] == 1
    assert parent["aisubs_batch"]["failed_episodes"] == 1
    assert [row["status"] for row in parent["aisubs_batch"]["episodes"]] == ["succeeded", "failed"]


def test_batch_rejects_when_no_playable_episodes(tmp_path: Path) -> None:
    service, _capabilities = fixture(tmp_path)
    service._runtime.playback_sources.video_candidates_for_item = lambda _item, _episode, _kind: []
    from ab_monitor.aisubs.service import SubmissionRejected

    try:
        submit_batch(service, JobActor("u1"), {"bangumi_id": 1000000001})
    except SubmissionRejected as error:
        assert error.code == "no_episodes"
    else:
        raise AssertionError("expected SubmissionRejected")


@pytest.mark.parametrize("concurrency", [2, 1, 3])
def test_worker_drains_serial_batches_without_starving_children(tmp_path, concurrency):
    from ab_monitor.jobs import JobExecutionRegistry, default_execution_specs

    service, caps = fixture(tmp_path)
    episodes = list(range(1, 13)) if concurrency == 2 else [1, 3]
    sources = service._runtime.playback_sources
    sources.status_item_by_id = lambda _: {
        "title": "整季调度测试",
        "episode_statuses": [{"episode": ep, "playable": True} for ep in episodes],
    }
    sources.video_candidates_for_item = lambda *_: [{}]
    service._sleep = lambda _: time.sleep(0.02)
    completed = []
    started = []
    waiting = threading.Event()

    def enqueue(actor, body, *, enforce_user_limit):
        assert not enforce_user_limit
        job = caps.submission.submit(JobSubmission("ai_subtitle", "episode", actor, payload=dict(body))).job
        waiting.set()
        return {"job": job}

    def parent(job_id, _job):
        started.append(job_id)
        run_batch(service, job_id)

    def child(job_id, job):
        claim = caps.execution.claim(job_id, "ai_subtitle")
        assert claim.ok
        completed.append((job["payload"]["bangumi_id"], job["payload"]["episode"]))
        caps.execution.complete(job_id, token=claim.token, result={"message": "完成"})

    # Only the worker can start a queued child. Inline test doubles hide slot starvation.
    service.submit_payload = enqueue
    handlers = {BATCH_JOB_TYPE: parent, "ai_subtitle": child}
    worker = Worker.__new__(Worker)
    worker.config = SimpleNamespace(worker_concurrency=concurrency)
    worker.runtime = service._runtime
    worker.owner = "subtitle-test"
    worker.stop_event = threading.Event()
    worker.media_scan_thread = None
    worker.execution_specs = JobExecutionRegistry()
    for spec in default_execution_specs(handlers, available=handlers.__contains__):
        worker.execution_specs.register(spec)
    worker.job_handlers = worker.execution_specs.handler_registry()
    worker.job_dispatcher = ThreadedJobDispatcher(worker.runtime.repository, worker.owner, worker_stop=worker.stop_event)
    actor = JobActor("user")
    first = submit_batch(service, actor, {"bangumi_id": 101})["job"]["id"]
    try:
        worker.process_jobs()
        assert waiting.wait(2)
        second = submit_batch(service, actor, {"bangumi_id": 202})["job"]["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            worker.process_jobs()
            if caps.queries.get(second)["status"] == "succeeded":
                break
            time.sleep(0.01)
        assert completed == [(show, ep) for show in (101, 202) for ep in episodes]
        assert started == [first, second]
        for job_id in started:
            assert caps.queries.get(job_id)["status"] == "succeeded"
    finally:
        worker.stop_event.set()
        worker.job_dispatcher.stop()
        worker.job_dispatcher.join_idle(2)
    assert not worker.job_dispatcher.inflight()

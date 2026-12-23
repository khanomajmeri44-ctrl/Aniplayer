"""Netdisk completion handoff through worker callbacks and persistent SQLite state."""
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
from ab_monitor.jobs import JobActor, JobSubmission, SqliteJobStore
from ab_monitor.jobs.contracts import MEDIA_SCAN_RECEIPTS
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.fetch_scan_recovery import retry_fetch_scans
from ab_monitor.worker import Worker
from job_domain_test_support import read_job_rows
from sqlalchemy.exc import IntegrityError
from test_media_scan_execution import fixture

SCAN_INTENTS = "media_fetch_scan_pending"


def test_fetch_enqueue_failure_leaves_durable_scan_intent(tmp_path, monkeypatch):
    service, jobs, first, root = fixture(tmp_path)
    service.run_scan_job(first)
    job_id = jobs.submit(JobSubmission("quark_netdisk_fetch", "取回", JobActor.system())).job["id"]

    def finish(_job_id):
        claim = jobs.claim(job_id, expected_type="quark_netdisk_fetch")
        assert claim.ok and jobs.complete(job_id, token=claim.token).ok

    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(
        media_library=service, repository=service.repository.state, jobs=jobs.capabilities(),
    )
    worker.quark = SimpleNamespace(run_netdisk_fetch_job=finish)
    monkeypatch.setattr(worker, "_enqueue_agent_fetch_followup", lambda *_args: None)

    def failed_enqueue(*_args, **_kwargs):
        raise OSError("temporary queue failure")

    with monkeypatch.context() as patch:
        patch.setattr(service, "enqueue_scan", failed_enqueue)
        worker._handle_quark_netdisk_fetch_job(job_id, {})
    assert service.repository.state.get_cache_entry(SCAN_INTENTS, job_id) is not None

    restarted = Worker.__new__(Worker)
    reopened = StateRepository(tmp_path / "state.db")
    restarted.runtime = SimpleNamespace(media_library=service, repository=reopened, jobs=jobs.capabilities())
    restarted.last_fetch_scan_retry = -60.0
    restarted.retry_media_fetch_scans()
    assert reopened.get_cache_entry(SCAN_INTENTS, job_id) is not None
    [queued] = [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]
    assert queued["root_ids"] == [root]
    restarted.last_fetch_scan_retry = -60.0
    restarted.retry_media_fetch_scans()
    assert [row["id"] for row in read_job_rows(jobs).values() if row["status"] == "queued"] == [queued["id"]]
    service.run_scan_job(queued["id"])
    restarted.last_fetch_scan_retry = -60.0
    restarted.retry_media_fetch_scans()
    assert reopened.get_cache_entry(SCAN_INTENTS, job_id) is None


def test_followup_waits_for_queued_scan_even_when_root_is_online(tmp_path):
    service, jobs, queued_scan, _root = fixture(tmp_path)
    job_id = jobs.submit(JobSubmission("quark_netdisk_fetch", "取回", JobActor.system(), payload={
        "agent_followup": {"owner_id": "owner", "thread_id": "thread"},
    })).job["id"]
    claim = jobs.claim(job_id, expected_type="quark_netdisk_fetch")
    assert jobs.complete(job_id, token=claim.token).ok
    called = []
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=service.repository.state)
    worker.quark = SimpleNamespace(jobs=SimpleNamespace(queries=SimpleNamespace(get=jobs.get)))
    worker.agent = SimpleNamespace(enqueue_followup=lambda *args, **kw: called.append(args) or {"ok": True, "job": "new"})

    assert not worker._enqueue_agent_fetch_followup(job_id, None)
    assert called == []
    assert len([row for row in read_job_rows(jobs).values() if row["status"] == "queued"]) == 1

    service.run_scan_job(queued_scan)
    service.enqueue_scan([_root], full=False, owner=None, system_task=True, rescrape_only=True)
    assert worker._enqueue_agent_fetch_followup(job_id, None)
    assert len(called) == 1


def test_cancelled_fetch_still_queues_scan_for_files_already_published(tmp_path):
    service, jobs, scan, root = fixture(tmp_path)
    service.run_scan_job(scan)
    actor = JobActor("submitter")
    job_id = jobs.submit(JobSubmission("pikpak_retrieve", "取回", actor)).job["id"]
    repository = service.repository.state

    def fetch(_job_id):
        assert repository.get_cache_entry(SCAN_INTENTS, job_id) is not None
        claim = jobs.claim(job_id, expected_type="pikpak_retrieve")
        library_dir = service.capabilities.roots.host_path() / "测试作品 第二季"
        (library_dir / "EP03.mp4").write_bytes(b"verified finished file")
        jobs.job_action({"job_id": job_id, "action": "cancel"}, actor)
        assert jobs.finish_canceled(job_id, token=claim.token).ok

    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=repository, jobs=jobs.capabilities())
    worker.pikpak = SimpleNamespace(run_retrieve_job=fetch)
    worker._handle_pikpak_retrieve_job(job_id, {})
    [queued] = [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]
    assert queued["root_ids"] == [root] and jobs.get(job_id)["status"] == "canceled"
    service.run_scan_job(queued["id"])
    [item] = service.repository.list_items()
    assert [row["episode"] for row in service.repository.files_for_item(item["id"])] == [1.0, 2.0, 3.0]


def test_recovery_waits_until_provider_job_is_terminal(tmp_path):
    service, jobs, _scan, _root = fixture(tmp_path)
    job_id = jobs.submit(JobSubmission("quark_fetch", "取回", JobActor.system())).job["id"]
    claim = jobs.claim(job_id, expected_type="quark_fetch")
    repository = service.repository.state
    repository.set_cache(SCAN_INTENTS, job_id, True)
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=repository, jobs=jobs.capabilities())
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    assert repository.get_cache_entry(SCAN_INTENTS, job_id) is not None
    assert jobs.fail(job_id, token=claim.token, error="interrupted").ok
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    assert repository.get_cache_entry(SCAN_INTENTS, job_id) is not None


def test_restart_recovers_a_fetch_that_exited_after_marking_success(tmp_path):
    service, jobs, initial_scan, _root = fixture(tmp_path)
    service.run_scan_job(initial_scan)
    job_id = jobs.submit(JobSubmission("quark_fetch", "取回", JobActor.system())).job["id"]
    destination = service.capabilities.roots.host_path() / "测试作品 第二季" / "EP03.mp4"
    process = subprocess.run(
        [sys.executable, "-c", """
import os
import sys
from pathlib import Path

from ab_monitor.jobs import BackgroundJobService, SqliteJobStore
from ab_monitor.repositories.state import StateRepository
from ab_monitor.services.fetch_scan_recovery import run_fetch_for_scan

root = Path(sys.argv[1])
destination = Path(sys.argv[2])
job_id = sys.argv[3]
repository = StateRepository(root / "state.db")
jobs = BackgroundJobService(SqliteJobStore(repository, root / "jobs.lock"))

def provider_run(identifier):
    claim = jobs.claim(identifier, expected_type="quark_fetch")
    assert claim.ok
    destination.write_bytes(b"verified video")
    assert jobs.complete(identifier, token=claim.token).ok
    os._exit(91)

run_fetch_for_scan(repository, job_id, provider_run, jobs.get, None)
""", str(tmp_path), str(destination), job_id],
        timeout=15, capture_output=True, text=True,
    )
    assert process.returncode == 91, process.stderr
    assert jobs.get(job_id)["status"] == "succeeded" and destination.is_file()

    repository = StateRepository(tmp_path / "state.db")
    assert repository.get_cache_entry(SCAN_INTENTS, job_id) is not None
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=repository, jobs=jobs.capabilities())
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    assert repository.get_cache_entry(SCAN_INTENTS, job_id) is not None
    [queued] = [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]
    service.run_scan_job(queued["id"])
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    assert repository.get_cache_entry(SCAN_INTENTS, job_id) is None
    [item] = service.repository.list_items()
    assert [row["episode"] for row in service.repository.files_for_item(item["id"])] == [1.0, 2.0, 3.0]


def test_fetch_scan_retries_only_unsuccessful_roots_after_restart(tmp_path):
    service, jobs, initial, offline = fixture(tmp_path)
    service.run_scan_job(initial)
    offline_path = service.capabilities.roots.host_path()
    offline_path.rename(tmp_path / "disconnected")
    online_path = tmp_path / "online"
    online_path.mkdir()
    (online_path / "EP03.mp4").write_bytes(b"fetched media")
    online = service.repository.create_root({"name": "Online", "host_path": str(online_path)})["id"]
    repository = service.repository.state
    job = jobs.submit(JobSubmission("quark_fetch", "Fetch", JobActor.system())).job
    claim = jobs.claim(job["id"], expected_type="quark_fetch")
    assert jobs.complete(job["id"], token=claim.token).ok
    repository.set_cache(SCAN_INTENTS, job["id"], True)

    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=repository, jobs=jobs.capabilities())
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    [queued] = [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]
    assert set(queued["root_ids"]) == {offline, online}
    service.run_scan_job(queued["id"])
    assert jobs.get(queued["id"])["status"] == "failed"
    assert jobs.job_action({"job_id": queued["id"], "action": "delete"}, JobActor.system())["deleted"]

    (tmp_path / "disconnected").rename(offline_path)
    restarted = Worker.__new__(Worker)
    reopened = StateRepository(tmp_path / "state.db")
    restarted.runtime = SimpleNamespace(media_library=service, repository=reopened, jobs=jobs.capabilities())
    restarted.last_fetch_scan_retry = -60.0
    restarted.retry_media_fetch_scans()
    [retry] = [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]
    assert retry["root_ids"] == [offline]
    assert reopened.get_cache_entry(SCAN_INTENTS, job["id"]) is not None
    service.run_scan_job(retry["id"])
    restarted.last_fetch_scan_retry = -60.0
    restarted.retry_media_fetch_scans()
    assert jobs.get(retry["id"])["status"] == "succeeded"
    assert reopened.get_cache_entry(SCAN_INTENTS, job["id"]) is None
    assert not [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]


def test_fetch_tracks_multiple_coalesced_scans_and_respects_cancellation(tmp_path):
    service, jobs, first, root = fixture(tmp_path)
    other_path = tmp_path / "other"
    other_path.mkdir()
    other_root = service.repository.create_root({"name": "Other", "host_path": str(other_path)})["id"]
    other = service.enqueue_scan([other_root], full=False, owner=None, system_task=True)["id"]
    repo = service.repository.state
    repo.set_cache(SCAN_INTENTS, "finished-fetch", True)

    retry_fetch_scans(repo, jobs.get, service)
    intent = repo.get_cache_entry(SCAN_INTENTS, "finished-fetch")
    assert intent["value"]["roots"] == {str(root): first, str(other_root): other}
    retry_fetch_scans(repo, jobs.get, service)
    assert {row["id"] for row in read_job_rows(jobs).values() if row["status"] == "queued"} == {first, other}

    jobs.job_action({"job_id": other, "action": "cancel"}, JobActor.system())
    assert jobs.get(other)["status"] == "canceled"
    service.run_scan_job(first)
    retry_fetch_scans(repo, jobs.get, service)
    assert repo.get_cache_entry(SCAN_INTENTS, "finished-fetch") is None
    assert jobs.get(other)["status"] == "canceled"
    assert not [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]


def test_old_scan_receipt_cannot_overwrite_new_fetch_intent(tmp_path, monkeypatch):
    service, jobs, _, _ = fixture(tmp_path)
    repo = service.repository.state
    concurrent = StateRepository(tmp_path / "state.db")
    repo.set_cache(SCAN_INTENTS, "fetch", {"revision": "old"})
    enqueue_scan = service.enqueue_scan

    def enqueue_then_restart(*args, **kwargs):
        receipt = enqueue_scan(*args, **kwargs)
        concurrent.set_cache(SCAN_INTENTS, "fetch", {"revision": "new"})
        return receipt

    monkeypatch.setattr(service, "enqueue_scan", enqueue_then_restart)
    retry_fetch_scans(repo, jobs.get, service)
    assert repo.get_cache_entry(SCAN_INTENTS, "fetch")["value"] == {"revision": "new"}


def test_fetch_scans_verified_output_roots_and_followup_ignores_unrelated_scan(tmp_path):
    service, jobs, initial, root = fixture(tmp_path)
    service.run_scan_job(initial)
    home = service.capabilities.roots.host_path()
    other_path = tmp_path / "unrelated"
    other_path.mkdir()
    other_root = service.repository.create_root({"name": "Unrelated", "host_path": str(other_path)})["id"]
    unrelated = service.enqueue_scan([other_root], full=False, owner=None, system_task=True)["id"]
    job = jobs.submit(JobSubmission("quark_netdisk_fetch", "Fetch", JobActor.system(), payload={
        "agent_followup": {"owner_id": "owner", "thread_id": "thread"},
    })).job
    repo = service.repository.state

    def finish(job_id):
        claim = jobs.claim(job_id, expected_type="quark_netdisk_fetch")
        assert jobs.complete(job_id, token=claim.token, result={"output_dirs": [str(home / "测试作品 第二季")]}).ok

    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=repo, jobs=jobs.capabilities())
    worker.quark = SimpleNamespace(jobs=SimpleNamespace(queries=SimpleNamespace(get=jobs.get)))
    worker.agent = SimpleNamespace(enqueue_followup=lambda *_args, **_kwargs: {"ok": True, "job": "verification"})
    worker._run_fetch_for_scan(job["id"], finish)
    intent = repo.get_cache_entry(SCAN_INTENTS, job["id"])["value"]["roots"]
    assert set(intent) == {str(root)}
    assert jobs.get(intent[str(root)])["root_ids"] == [root]
    assert not worker._enqueue_agent_fetch_followup(job["id"], None)

    service.run_scan_job(intent[str(root)])
    assert jobs.get(intent[str(root)])["result"]["roots"][0]["targeted"]
    retry_fetch_scans(repo, jobs.get, service)
    assert jobs.get(unrelated)["status"] == "queued"
    assert worker._enqueue_agent_fetch_followup(job["id"], None)


@pytest.mark.parametrize("outcome", ["succeeded", "canceled"])
@pytest.mark.parametrize("removed_by", ["delete", "retention"])
def test_removed_scan_history_preserves_outcome_for_fetch_recovery(tmp_path, outcome, removed_by):
    service, jobs, initial, _ = fixture(tmp_path)
    service.run_scan_job(initial)
    repo = service.repository.state
    repo.set_cache(SCAN_INTENTS, "finished-fetch", True)
    retry_fetch_scans(repo, jobs.get, service)
    [scan] = [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]
    actor = JobActor.system()
    if outcome == "succeeded":
        service.run_scan_job(scan["id"])
    else:
        assert jobs.job_action({"job_id": scan["id"], "action": "cancel"}, actor)["ok"]
    assert jobs.get(scan["id"])["status"] == outcome
    if removed_by == "delete":
        assert jobs.job_action({"job_id": scan["id"], "action": "delete"}, actor)["deleted"]
    else:
        store = SqliteJobStore(repo, tmp_path / "jobs.lock")
        store.apply(lambda rows: rows[scan["id"]].update(completed_at="2000-01-01T00:00:00+00:00"))
        jobs.submit(JobSubmission("quark_fetch", "Later fetch", actor))
    assert jobs.get(scan["id"]) is None

    reopened = StateRepository(tmp_path / "state.db")
    receipt = reopened.get_cache_entry(MEDIA_SCAN_RECEIPTS, scan["id"])
    assert receipt is not None
    expired = time.time() - 1
    reopened.set_cache(MEDIA_SCAN_RECEIPTS, scan["id"], receipt["value"], expires_at=expired)
    reopened.set_cache(MEDIA_SCAN_RECEIPTS, "unreferenced", {"status": "canceled"}, expires_at=expired)
    retry_fetch_scans(reopened, jobs.get, service)
    assert reopened.get_cache_entry(SCAN_INTENTS, "finished-fetch") is None
    assert not [row for row in read_job_rows(jobs).values() if row["type"] == "media_scan" and row["status"] == "queued"]
    assert reopened.get_cache_entry(MEDIA_SCAN_RECEIPTS, scan["id"]) is not None
    assert reopened.get_cache_entry(MEDIA_SCAN_RECEIPTS, "unreferenced") is None
    retry_fetch_scans(reopened, jobs.get, service)
    assert reopened.get_cache_entry(MEDIA_SCAN_RECEIPTS, scan["id"]) is None


def test_missing_scan_and_receipt_leave_root_pending_for_recovery(tmp_path):
    service, jobs, initial, root = fixture(tmp_path)
    service.run_scan_job(initial)
    repository = service.repository.state
    repository.set_cache(SCAN_INTENTS, "finished-fetch", {"revision": "old", "roots": {str(root): "missing"}})
    retry_fetch_scans(repository, jobs.get, service)
    [scan] = [row for row in read_job_rows(jobs).values() if row["status"] == "queued"]
    assert scan["root_ids"] == [root]
    assert repository.get_cache_entry(SCAN_INTENTS, "finished-fetch")["value"]["roots"] == {str(root): scan["id"]}


def test_scan_status_and_receipt_roll_back_together_if_receipt_write_fails(tmp_path):
    service, jobs, initial, root = fixture(tmp_path)
    service.run_scan_job(initial)
    repository = service.repository.state
    scan = service.enqueue_scan([root], full=False, owner=None, system_task=True)
    with repository.engine.begin() as connection:
        connection.exec_driver_sql("""
            CREATE TRIGGER reject_scan_receipt BEFORE INSERT ON cache_entries
            WHEN NEW.namespace = 'media_scan_receipts'
            BEGIN SELECT RAISE(ABORT, 'test receipt failure'); END;
        """)
    actor = JobActor.system()
    with pytest.raises(IntegrityError, match="test receipt failure"):
        jobs.job_action({"job_id": scan["id"], "action": "cancel"}, actor)
    assert jobs.get(scan["id"])["status"] == "queued"
    assert repository.get_cache_entry(MEDIA_SCAN_RECEIPTS, scan["id"]) is None

    with repository.engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER reject_scan_receipt")
    assert jobs.job_action({"job_id": scan["id"], "action": "cancel"}, actor)["ok"]
    assert repository.get_cache_entry(MEDIA_SCAN_RECEIPTS, scan["id"])["value"] == {"status": "canceled"}

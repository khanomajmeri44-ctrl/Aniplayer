"""Scan coalescing verified through the real SQLite-backed submission and claim ports."""
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

from ab_monitor.jobs import JobActor, JobSubmission
from ab_monitor.worker import Worker
from job_domain_test_support import read_job_rows
from test_media_scan_execution import ACTOR, fixture


def test_autoscan_requests_reuse_a_scan_that_has_not_started(tmp_path):
    service, _jobs, queued, root = fixture(tmp_path)

    result = service.enqueue_scan([root], full=False, owner=None, system_task=True, queue_after_active=True)

    assert result["id"] == queued


def test_concurrent_events_only_queue_one_scan_behind_a_running_scan(tmp_path):
    service, jobs, first, root = fixture(tmp_path)
    claim = jobs.claim(first, expected_type="media_scan")
    assert claim.ok

    def enqueue(_event):
        return service.enqueue_scan([root], full=False, owner=None, system_task=True, queue_after_active=True)["id"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(enqueue, range(16)))

    assert len(set(results)) == 1
    [followup] = set(results)
    assert followup != first and jobs.get(followup)["root_ids"] == [root]
    assert jobs.complete(first, token=claim.token).ok
    assert jobs.claim(followup, expected_type="media_scan").ok
    assert enqueue("arrived-after-followup-started") not in {first, followup}


def test_mixed_root_event_only_adds_missing_queued_coverage(tmp_path):
    service, jobs, first, root = fixture(tmp_path)
    next_root_path = tmp_path / "second"
    next_root_path.mkdir()
    other = service.repository.create_root({"name": "Second", "host_path": str(next_root_path)})["id"]
    assert jobs.claim(first, expected_type="media_scan").ok
    existing = service.enqueue_scan([root], full=False, owner=None, system_task=True, queue_after_active=True)

    result = service.enqueue_scan([root, other], full=False, owner=None, system_task=True, queue_after_active=True)

    assert jobs.get(result["id"])["root_ids"] == [other]
    reused = service.enqueue_scan([other], full=False, owner=None, system_task=True)
    assert reused["id"] == result["id"]
    assert result["id"] != existing["id"]


def test_incremental_full_and_rescrape_only_require_the_right_work(tmp_path):
    service, jobs, incremental, root = fixture(tmp_path)
    assert jobs.claim(incremental, expected_type="media_scan").ok

    rescrape = service.enqueue_scan([root], full=False, owner=None, system_task=True, rescrape_only=True)
    assert rescrape["id"] != incremental
    full = service.enqueue_scan([root], full=True, owner=None, system_task=True)
    assert full["id"] not in {incremental, rescrape["id"]}
    assert jobs.get(full["id"])["full"] is True
    queued = service.enqueue_scan([root], full=False, owner=None, system_task=True, queue_after_active=True)
    assert queued["id"] == full["id"]
    same_rescrape = service.enqueue_scan([root], full=False, owner=None, system_task=True, rescrape_only=True)
    assert same_rescrape["id"] == rescrape["id"]


def test_rescrape_alone_is_not_coverage_for_new_files(tmp_path):
    service, jobs, first, root = fixture(tmp_path)
    claim = jobs.claim(first, expected_type="media_scan")
    assert claim.ok
    assert jobs.complete(first, token=claim.token).ok
    rescrape = service.enqueue_scan([root], full=False, owner=None, system_task=True, rescrape_only=True)

    scan = service.enqueue_scan([root], full=False, owner=None, system_task=True)

    assert scan["id"] != rescrape["id"]
    assert jobs.get(scan["id"])["rescrape_only"] is False


def test_canceled_scan_cannot_consume_a_later_scan_request(tmp_path):
    service, jobs, first, root = fixture(tmp_path)
    assert jobs.claim(first, expected_type="media_scan").ok
    jobs.job_action({"job_id": first, "action": "cancel"}, ACTOR)
    assert jobs.get(first)["status"] == "canceling"

    next_scan = service.enqueue_scan([root], full=False, owner=None, system_task=True)

    assert next_scan["id"] != first
    assert jobs.get(next_scan["id"])["root_ids"] == [root]


def test_worker_events_ensure_file_arriving_after_discovery_is_scanned(tmp_path):
    service, jobs, first, root = fixture(tmp_path)
    entered_probe, release_probe = threading.Event(), threading.Event()

    def probe(_path):
        entered_probe.set()
        assert release_probe.wait(5)
        return {"duration": 10}

    service.capabilities.video_metadata = probe
    worker = Worker.__new__(Worker)
    worker.stop_event = threading.Event()
    worker.runtime = SimpleNamespace(media_library=service, jobs=jobs.capabilities(), repository=service.repository.state)
    fetch = jobs.submit(JobSubmission("quark_fetch", "Fetch", JobActor.system())).job
    directory = service.capabilities.roots.host_path() / "测试作品 第二季"

    def finish(fetch_id):
        claim = jobs.claim(fetch_id, expected_type="quark_fetch")
        assert jobs.complete(fetch_id, token=claim.token).ok

    with ThreadPoolExecutor(max_workers=1) as pool:
        running = pool.submit(service.run_scan_job, first)
        try:
            assert entered_probe.wait(5)
            (directory / "EP03.mp4").write_bytes(b"third-episode")
            worker._run_fetch_for_scan(fetch["id"], finish)
            worker._enqueue_watcher_scan([root])
            [queued] = [row for row in read_job_rows(jobs).values() if row.get("status") == "queued"]
        finally:
            release_probe.set()
        running.result(timeout=5)

    [item] = service.repository.list_items()
    assert [file["episode"] for file in service.repository.files_for_item(item["id"])] == [1.0, 2.0]
    service.run_scan_job(queued["id"])
    assert [file["episode"] for file in service.repository.files_for_item(item["id"])] == [1.0, 2.0, 3.0]


def test_worker_partial_video_completion_runs_existing_incremental_scan(tmp_path):
    from ab_monitor.services.qb_scan_bridge import CompletionScanTracker

    service, jobs, first, root = fixture(tmp_path)
    service.run_scan_job(first)
    directory = service.capabilities.roots.host_path() / "测试作品 第二季"
    (directory / "EP03.mp4").write_bytes(b"completed video")
    rows = [{
        "hash": "e" * 40, "added_on": 1, "state": "downloading", "progress": 0.5,
        "save_path": "/downloads", "content_path": "/downloads/测试作品 第二季",
    }]
    files = [
        {"name": "测试作品 第二季/EP03.mp4", "size": 15, "priority": 1, "progress": 1},
        {"name": "测试作品 第二季/extras.zip", "size": 100, "priority": 1, "progress": 0.25},
    ]
    refreshes = []
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service)
    worker.stop_event = threading.Event()
    worker.refresh_controller = SimpleNamespace(request_soon=lambda: refreshes.append(True))
    worker.qb_completion_scans = CompletionScanTracker(
        lambda: rows, worker._watchable_roots, worker._enqueue_watcher_scan, list_files=lambda _hash: files,
    )
    worker.schedule_qb_completion_scans()
    [queued] = [row for row in read_job_rows(jobs).values() if row.get("status") == "queued"]
    assert queued["root_ids"] == [root] and queued["full"] is False
    assert refreshes == [True]
    service.run_scan_job(queued["id"])
    [item] = service.repository.list_items()
    assert [row["episode"] for row in service.repository.files_for_item(item["id"])] == [1.0, 2.0, 3.0]
    assert rows[0]["state"] == "downloading"

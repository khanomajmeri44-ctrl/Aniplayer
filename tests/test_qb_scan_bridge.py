"""qB↔扫描桥: 写入根映射与完成即扫跟踪器。

背景: 补集潮让 qB 长期保有几十个 0% forcedDL/queuedDL, 监听器把每个
「安定的停顿窗」误判成落盘完成(生产 2026-10-18: 每 3-8 分钟一次扫描)。
本模块给监听器提供写入中根集合(抑制用), 并在新任务完成时主动触发扫描。
"""

from __future__ import annotations

import threading
from types import SimpleNamespace

from ab_monitor.services.qb_scan_bridge import (
    CompletionScanTracker,
    active_writer_roots,
)

ROOTS = [
    {"id": 1, "host_path": "/mnt/nas/bangumi", "downloader_path": "/downloads"},
    {"id": 2, "host_path": "/mnt/nas/movies", "downloader_path": "/data/movies"},
]


def torrent(state: str, save_path: str, info_hash: str = "a" * 40) -> dict:
    return {"state": state, "save_path": save_path, "hash": info_hash}


class FakeClock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now


def test_active_writer_roots_maps_prefixes_and_ignores_nonwriters():
    torrents = [
        torrent("forcedDL", "/downloads/来玩游戏吧/Season 1"),
        torrent("queuedDL", "/downloads/约会大作战/Season 5"),
        torrent("metaDL", "/downloads"),
        torrent("stalledDL", "/data/movies/X"),
        torrent("pausedUP", "/downloads/已完成"),  # 完成态不写
        torrent("pausedDL", "/downloads/暂停中"),  # 休眠不写(否则该根手动放文件也被静默)
        torrent("downloading", "/somewhere/else"),  # 不属于任何根
    ]
    writers = active_writer_roots(torrents, ROOTS)
    assert writers == {1, 2}
    assert active_writer_roots([torrent("uploading", "/downloads/x")], ROOTS) == set()
    assert active_writer_roots([], ROOTS) == set()


def test_scan_bridge_keeps_nested_and_space_suffixed_roots_distinct():
    roots = [
        {"id": 1, "downloader_path": "/downloads/Show"},
        {"id": 2, "downloader_path": "/downloads/Show "},
    ]
    rows = [torrent("downloading", "/downloads/Show /Season 1")]
    assert active_writer_roots(rows, roots) == {2}
    assert active_writer_roots([torrent("downloading", "/downloads/Show ")], roots) == {2}

    enqueued: list[list[int]] = []
    clock = FakeClock()
    tracker = CompletionScanTracker(lambda: rows, lambda: roots, enqueued.append, clock=clock)
    assert tracker.run_once()["status"] == "seeded"
    rows[0] = torrent("uploading", "/downloads/Show ")
    clock.now += 120
    assert tracker.run_once()["enqueued_roots"] == [2]
    assert enqueued == [[2]]


def test_completion_tracker_seeds_first_run_without_enqueue():
    enqueued: list[list[int]] = []
    tracker = CompletionScanTracker(
        lambda: [torrent("pausedUP", "/downloads/a", "h1"), torrent("forcedDL", "/downloads/b", "h2")],
        lambda: ROOTS,
        lambda ids: enqueued.append(list(ids)),
        clock=FakeClock(),
    )
    result = tracker.run_once()
    assert result["status"] == "seeded" and enqueued == [], "首轮只播种快照"


def test_completion_tracker_recovers_completions_after_the_last_root_scan_on_restart():
    clock, enqueued = FakeClock(), []
    roots = [dict(ROOTS[0], last_scan_at=100.5), dict(ROOTS[1], last_scan_at=220)]
    rows = [
        {**torrent("uploading", "/downloads/Already indexed", "old"), "completion_on": 98},
        {**torrent("stoppedUP", "/downloads/Finished while offline", "new"), "completion_on": 100},
        {**torrent("pausedUP", "/downloads/Also finished", "newer"), "completion_on": 103},
        {**torrent("moving", "/data/movies/Moving", "moving"), "completion_on": 230},
        {**torrent("uploading", "/data/movies/Already indexed", "done"), "completion_on": 100},
        {**torrent("pausedUP", "/data/movies/Unknown time", "unknown"), "completion_on": -1},
        {**torrent("uploading", "/downloads-backup/Outside", "other"), "completion_on": 230},
    ]
    tracker = CompletionScanTracker(lambda: rows, lambda: roots, enqueued.append, clock=clock)
    result = tracker.run_once()
    assert result["enqueued_roots"] == [1]
    assert result["newly"] == 2
    clock.now += 60
    assert tracker.run_once()["enqueued_roots"] == []
    assert enqueued == [[1]]


def test_completion_tracker_retries_failed_startup_scan_without_losing_completion():
    import pytest

    clock, calls = FakeClock(), []
    rows = [{**torrent("stoppedUP", "/downloads/A"), "completion_on": 150}]

    def enqueue(ids):
        calls.append(ids)
        if len(calls) == 1:
            raise OSError("temporary write failure")

    tracker = CompletionScanTracker(lambda: rows, lambda: ROOTS, enqueue, clock=clock)
    with pytest.raises(OSError):
        tracker.run_once()
    clock.now += 60
    assert tracker.run_once()["enqueued_roots"] == [1]
    assert calls == [[1], [1]]


def test_completion_tracker_enqueues_newly_completed_roots():
    enqueued: list[list[int]] = []
    rows = [torrent("forcedDL", "/downloads/a", "h1")]
    clock = FakeClock()
    tracker = CompletionScanTracker(lambda: rows, lambda: ROOTS, lambda ids: enqueued.append(list(ids)), clock=clock)
    assert tracker.run_once()["status"] == "seeded"
    rows[0] = torrent("pausedUP", "/downloads/a", "h1")
    clock.now += 120  # 离开 60s 节流
    result = tracker.run_once()
    assert result["newly"] == 1 and result["enqueued_roots"] == [1]
    assert enqueued == [[1]]
    # 不再新增: 无重复入队
    clock.now += 120
    again = tracker.run_once()
    assert again["newly"] == 0 and again["enqueued_roots"] == []
    assert enqueued == [[1]]


def test_worker_recovers_qb_scan_after_mount_returns_without_another_download_event(tmp_path, monkeypatch):
    from ab_monitor.worker import Worker
    from test_metadata_callers import config_for

    media = tmp_path / "library"
    media.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    rows = [torrent("downloading", "/downloads/Show", "h1")]
    monkeypatch.setattr(Worker, "_qb_torrents", lambda _worker: rows)
    config = config_for(tmp_path / "runtime")
    config.ensure_directories()
    worker = Worker(config)
    try:
        library = worker.runtime.media_library
        assert library is not None
        [root] = library.repository.list_roots(enabled_only=True)
        root_id = root["id"]
        clock = FakeClock()
        worker.qb_completion_scans._clock = clock
        worker.schedule_qb_completion_scans()

        show = media / "Show"
        show.mkdir()
        (show / "EP01.mp4").write_bytes(b"complete media")
        media.rename(tmp_path / "disconnected")
        rows[0] = torrent("uploading", "/downloads/Show", "h1")
        clock.now += 120
        worker.schedule_qb_completion_scans()
        [first] = library.jobs.queries.find(lambda _job: True, statuses=frozenset({"queued"}))
        assert first["root_ids"] == [root_id]
        library.run_scan_job(first["id"])
        assert library.jobs.queries.get(first["id"])["status"] == "failed"

        (tmp_path / "disconnected").rename(media)
        worker.runtime.close()
        worker = Worker(config)
        library = worker.runtime.media_library
        assert library is not None
        worker.last_fetch_scan_retry = -60.0
        worker.retry_media_fetch_scans()
        [retry] = library.jobs.queries.find(lambda _job: True, statuses=frozenset({"queued"}))
        assert retry["root_ids"] == [root_id] and retry["id"] != first["id"]
        library.run_scan_job(retry["id"])
        assert library.jobs.queries.get(retry["id"])["status"] == "succeeded"
        [item] = [item for item in library.repository.list_items() if item["relative_path"] == "Show"]
        assert [row["filename"] for row in library.repository.files_for_item(item["id"])] == ["EP01.mp4"]
        worker.last_fetch_scan_retry = -60.0
        worker.retry_media_fetch_scans()
        assert not library.jobs.queries.find(lambda _job: True, statuses=frozenset({"queued"}))
    finally:
        worker.runtime.close()


def test_new_qb_completion_requests_another_scan_after_the_current_scan_started(tmp_path):
    from ab_monitor.worker import Worker
    from test_media_scan_execution import fixture

    service, jobs, first, root = fixture(tmp_path)
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=service, repository=service.repository.state, jobs=jobs.capabilities())
    worker.stop_event = threading.Event()
    worker._enqueue_qb_completion_scan([root])
    claim = jobs.claim(first, expected_type="media_scan")
    assert claim.ok
    worker._enqueue_qb_completion_scan([root])
    [next_scan] = service.jobs.queries.find(lambda _job: True, statuses=frozenset({"queued"}))
    assert next_scan["root_ids"] == [root] and next_scan["id"] != first
    assert jobs.complete(first, token=claim.token, result={"roots": [{"root_id": root}]}).ok
    worker.last_fetch_scan_retry = -60.0
    worker.retry_media_fetch_scans()
    assert [row["id"] for row in service.jobs.queries.find(lambda _job: True, statuses=frozenset({"queued"}))] == [next_scan["id"]]


def test_completion_tracker_recompleted_after_removal_triggers_again():
    enqueued: list[list[int]] = []
    rows = [torrent("pausedUP", "/downloads/a", "h1")]
    clock = FakeClock()
    tracker = CompletionScanTracker(lambda: rows, lambda: ROOTS, lambda ids: enqueued.append(list(ids)), clock=clock)
    tracker.run_once()
    rows[0] = torrent("pausedUP", "/downloads/a", "h1")
    clock.now += 120
    tracker.run_once()
    rows.clear()  # 用户删除任务
    clock.now += 120
    tracker.run_once()
    rows.append(torrent("stalledUP", "/downloads/a", "h1"))  # 重新完成
    clock.now += 120
    result = tracker.run_once()
    assert result["newly"] == 1 and enqueued == [[1]], "删除后重新完成再次触发"


def test_completion_tracker_notices_moves_between_polls_and_readded_torrent():
    clock, enqueued = FakeClock(start=0), []
    rows = [{**torrent("uploading", "/downloads/A"), "added_on": 100}]
    tracker = CompletionScanTracker(lambda: rows, lambda: ROOTS, enqueued.append, clock=clock)
    assert tracker.run_once()["status"] == "seeded"

    # The entire qB moving state fell between polls.
    rows[0]["save_path"] = "/data/movies/A"
    clock.now += 60
    assert tracker.run_once()["enqueued_roots"] == [1, 2]

    # Both the hash and path can be unchanged after an unseen remove/readd.
    rows[0]["added_on"] = 200
    clock.now += 60
    assert tracker.run_once()["enqueued_roots"] == [2]

    rows[0]["state"] = "stalledUP"
    rows[0]["save_path"] += "/"
    clock.now += 60
    assert tracker.run_once()["newly"] == 0
    assert enqueued == [[1, 2], [2]]


def test_completion_tracker_qb_failure_and_throttle():
    enqueued: list[list[int]] = []
    clock = FakeClock()

    def broken():
        raise RuntimeError("qb down")

    tracker = CompletionScanTracker(broken, lambda: ROOTS, lambda ids: enqueued.append(list(ids)), clock=clock)
    assert tracker.run_once()["status"] == "qb_unavailable"
    assert tracker.run_once()["status"] == "throttled", "失败同样受节流保护"
    assert enqueued == []


def test_completion_tracker_retries_failed_enqueue_and_then_acknowledges():
    calls = []
    clock = FakeClock()
    rows = [torrent("downloading", "/downloads/a")]

    def enqueue(ids):
        calls.append(ids)
        if len(calls) == 1:
            raise OSError("temporary write failure")

    tracker = CompletionScanTracker(lambda: rows, lambda: ROOTS, enqueue, clock=clock, min_interval_seconds=15)
    tracker.run_once()
    rows[0] = torrent("uploading", "/downloads/a")
    clock.now += 15
    import pytest

    with pytest.raises(OSError):
        tracker.run_once()
    clock.now += 15
    assert tracker.run_once()["newly"] == 1
    assert calls == [[1], [1]]
    clock.now += 15
    assert tracker.run_once()["newly"] == 0


def test_completion_tracker_retries_when_roots_are_temporarily_unavailable():
    clock, enqueued = FakeClock(start=0), []
    rows = [torrent("downloading", "/downloads/a")]
    unavailable = True

    def list_roots():
        if unavailable:
            raise OSError("temporary root inventory failure")
        return ROOTS

    tracker = CompletionScanTracker(lambda: rows, list_roots, enqueued.append, clock=clock, min_interval_seconds=15)
    assert tracker.run_once()["status"] == "seeded"
    rows[0] = torrent("uploading", "/downloads/a")
    clock.now += 15
    assert tracker.run_once()["status"] == "roots_unavailable"
    unavailable = False
    clock.now += 15
    assert tracker.run_once()["enqueued_roots"] == [1]
    assert enqueued == [[1]]


def test_worker_wires_active_writers_without_using_maintenance_for_completion() -> None:
    from ab_monitor.worker import Worker

    qb_rows = [torrent("forcedDL", "/downloads/a", "h1")]
    queue = SimpleNamespace(capabilities=SimpleNamespace(qb=SimpleNamespace(torrents=lambda: qb_rows)))
    worker = Worker.__new__(Worker)
    worker.runtime = SimpleNamespace(media_library=None, refresh_proxy=lambda: None)
    worker.episode_queue = queue
    assert Worker._qb_active_writer_roots(worker) == set(), "media_library 为 None 时无根可映射"
    worker.runtime = SimpleNamespace(
        refresh_proxy=lambda: None,
        media_library=SimpleNamespace(
            repository=SimpleNamespace(list_roots=lambda enabled_only=True: [dict(ROOTS[0])]),
        ),
    )
    assert Worker._qb_active_writer_roots(worker) == {1}
    qb_rows.clear()
    Worker._qb_active_writer_roots(worker)  # qB 拉取异常路径: list 返回空, 不抛错
    assert Worker._qb_active_writer_roots(worker) == set()
    specs = Worker._build_periodic_specs(worker)
    assert all(spec.name != "qb_completion_scan" for spec in specs)


def test_selected_video_triggers_scan_while_other_torrent_files_download():
    clock = FakeClock()
    scans: list[list[int]] = []
    rows = [{
        **torrent("downloading", "/downloads/Show"), "added_on": 50, "progress": 0.5,
        "content_path": "/downloads/Show/Release",
    }]
    files = [
        {"name": "Release/EP09 TV.mkv", "size": 733, "priority": 0, "progress": 1},
        {"name": "Release/EP09 Uncut.mkv", "size": 671, "priority": 1, "progress": 0.9, "is_seed": False},
        {"name": "Release/bonus.zip", "size": 1000, "priority": 1, "progress": 0.2},
    ]
    tracker = CompletionScanTracker(
        lambda: rows, lambda: ROOTS, scans.append, clock=clock, min_interval_seconds=15,
        list_files=lambda _digest: files,
    )
    assert tracker.run_once()["enqueued_roots"] == []
    files[1]["progress"] = 1
    clock.now += 15
    assert tracker.run_once()["enqueued_roots"] == [1]
    clock.now += 15
    assert tracker.run_once()["newly"] == 0
    assert scans == [[1]]


def test_video_completion_uses_exact_nested_roots_and_revalidates_after_processing():
    clock, scans, calls = FakeClock(), [], []
    base = {
        **torrent("stoppedDL", "/downloads"), "added_on": 50, "progress": 0.5,
        "content_path": "/downloads",
    }
    rows = [base]
    roots = [
        {"id": 1, "downloader_path": "/downloads/Show"},
        {"id": 2, "downloader_path": "/downloads/Show "},
    ]
    files = [{"name": "Show /EP01.mp4", "size": 12, "priority": 1, "progress": 1, "is_seed": True}]

    def list_files(digest):
        calls.append(digest)
        return files

    tracker = CompletionScanTracker(lambda: rows, lambda: roots, scans.append, clock=clock, list_files=list_files)
    assert tracker.run_once()["enqueued_roots"] == [2]
    rows[0]["state"] = "checkingUP"
    clock.now += 60
    assert tracker.run_once()["newly"] == 0
    assert len(calls) == 1
    rows[0]["state"] = "stoppedDL"
    clock.now += 60
    files.append({"name": "../outside.mp4", "size": 100, "priority": 1, "progress": 1})
    assert tracker.run_once()["newly"] == 0
    files.pop()
    files[0]["progress"] = 0.99999
    clock.now += 60
    assert tracker.run_once()["newly"] == 0
    files[0]["progress"] = 1
    clock.now += 60
    assert tracker.run_once()["enqueued_roots"] == [2]
    assert scans == [[2], [2]]


def test_video_completion_rotates_manifest_requests_without_losing_a_failed_enqueue():
    import pytest

    clock, scans, queries = FakeClock(), [], []
    rows = [
        {**torrent("stalledDL", f"/downloads/Show {number}", f"{number:040x}"),
         "added_on": 1, "progress": 0.7, "content_path": f"/downloads/Show {number}/Release"}
        for number in range(9)
    ]

    def list_files(digest):
        queries.append(digest)
        return [{"name": "Release/EP01.mkv", "size": 100, "priority": 1, "progress": 1}]

    def enqueue(ids):
        scans.append(ids)
        if len(scans) == 1:
            raise OSError("temporary queue failure")

    tracker = CompletionScanTracker(lambda: rows, lambda: ROOTS, enqueue, clock=clock, list_files=list_files)
    with pytest.raises(OSError):
        tracker.run_once()
    assert queries == [row["hash"] for row in rows[:8]]
    clock.now += 60
    assert tracker.run_once()["newly"] == 8
    assert queries[8] == rows[-1]["hash"]
    clock.now += 60
    assert tracker.run_once()["newly"] == 1
    clock.now += 60
    assert tracker.run_once()["newly"] == 0
    assert scans == [[1], [1], [1]]

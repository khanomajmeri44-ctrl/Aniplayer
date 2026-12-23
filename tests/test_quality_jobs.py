"""Persistent analysis jobs obey actual job claims, cooldowns and ownership."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
from ab_monitor.jobs.execution import ExecutionScope, dispatch_scope
from ab_monitor.media_storage import MediaStorageBusy
from ab_monitor.persistence.cache import SqliteCacheAdapter
from ab_monitor.playback.quality_analysis import AnalysisRequest, QualityAnalysisService
from ab_monitor.playback.quality_jobs import (
    QualityAnalysisJobs,
    QualityTarget,
    safe_error_summary,
    scheduled_targets,
)
from ab_monitor.playback.quality_process import QualityProcessRunner
from ab_monitor.playback.quality_recipes import EncoderSettings
from ab_monitor.repositories.state import StateRepository

from tests.test_quality_analysis import ControlledMeasurement
from tests.test_quality_recipes import identity, recipe


@pytest.fixture
def kit(tmp_path):
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    path = tmp_path / "source.mkv"
    path.write_bytes(b"source identity fixture")
    runner = QualityProcessRunner()
    meter = ControlledMeasurement(runner)
    active = threading.Event()
    analyzer = QualityAnalysisService(cache=SqliteCacheAdapter(repository), measurement=meter, runner=runner,
                                      directory=tmp_path / "analysis", settings=EncoderSettings,
                                      reference=lambda source: recipe(source).reference, playback_active=active.is_set)
    prepared = []
    def prepare(target, execution):
        execution.checkpoint()
        prepared.append(target)
        return AnalysisRequest(path, identity(path), recipe(identity(path)).encodings)
    domain = QualityAnalysisJobs(jobs=jobs.domain_ports(frozenset({"quality_analysis"})),
                                 analyzer=analyzer, prepare=prepare)
    yield jobs, domain, meter, active, prepared, path
    domain.close()
    repository.engine.dispose()


def test_enqueue_is_deduplicated_and_payload_has_only_validated_media_ids(kit):
    jobs, domain, _, _, _, _ = kit
    target = QualityTarget(4056, 2.0, 0)
    first = domain.enqueue(target)
    assert domain.enqueue(target)["id"] == first["id"]
    row = jobs.get(first["id"])
    assert row["payload"] == {"bangumi_id": 4056, "episode": 2.0, "file_index": 0}
    assert row["owner_id"] == "system" and row["system_task"]


def test_real_job_claim_completion_and_repeated_execution_do_not_remeasure(kit):
    jobs, domain, meter, _, prepared, _ = kit
    queued = domain.enqueue(QualityTarget(4056, 2.0, 0))
    domain.run_job(queued["id"])
    assert jobs.get(queued["id"])["status"] == "succeeded"
    assert meter.calls == 1 and len(prepared) == 1
    domain.run_job(queued["id"])
    assert meter.calls == 1
    assert "payload" not in jobs.public_projection(jobs.get(queued["id"]))
    assert "source" not in jobs.public_projection(jobs.get(queued["id"]))


def test_foreground_playback_yields_claim_and_registry_cooldown(kit):
    jobs, domain, meter, active, _, _ = kit
    queued = domain.enqueue(QualityTarget(4056, 2.0, 0))
    active.set()
    domain.run_job(queued["id"])
    row = jobs.get(queued["id"])
    assert row["status"] == "queued" and row["retry_not_before"] > time.time()
    assert not domain.admissible(row) and meter.calls == 0


@pytest.mark.parametrize('context_bound', [False, True])
def test_foreground_start_during_prepare_reaps_native_process_and_defers(kit, tmp_path, context_bound):
    import os
    import sys

    from ab_monitor.capabilities.external import ContextExternalExecution

    jobs, domain, meter, active, _, path = kit
    runner = domain.analyzer.runner
    started = tmp_path / "native-started"
    def prepare(target, execution):
        runner.run([sys.executable, '-c',
                    'import os,sys,time;open(sys.argv[1],"w").write(str(os.getpid()));time.sleep(10)',
                    str(started)], cwd=tmp_path,
                   execution=ContextExternalExecution() if context_bound else execution, timeout=15)
        return AnalysisRequest(path, identity(path), recipe(identity(path)).encodings)
    domain.prepare = prepare
    queued = domain.enqueue(QualityTarget(4056, 2.0))
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(domain.run_job, queued['id'])
        try:
            deadline = time.monotonic() + 2
            while not started.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert started.exists(), 'real preparation child did not start'
            active.set()
            future.result(1.5)
            assert jobs.get(queued['id'])['status'] == 'queued'
            assert meter.calls == 0
            with pytest.raises(ProcessLookupError):
                os.kill(int(started.read_text()), 0)
        finally:
            runner.close(time.monotonic() + 2)
            future.result(3)


def test_actual_lease_revocation_prevents_recipe_and_success_write(kit):
    jobs, domain, meter, _, _, path = kit
    meter.block = True
    queued = domain.enqueue(QualityTarget(4056, 2.0, 0))
    scope = ExecutionScope(queued["id"])
    def run():
        with dispatch_scope(scope):
            domain.run_job(queued["id"])
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(run)
        assert meter.started.wait(2)
        scope.revoke()
        future.result(3)
    row = jobs.get(queued["id"])
    assert row["status"] != "succeeded" and row["execution_lost"]
    request = AnalysisRequest(path, identity(path), recipe(identity(path)).encodings)
    assert domain.analyzer.read(request) is None


def test_cancellation_is_acknowledged_in_actual_owned_job(kit):
    jobs, domain, meter, _, _, _ = kit
    meter.block = True
    queued = domain.enqueue(QualityTarget(4056, 2.0, 0))
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(domain.run_job, queued["id"])
        assert meter.started.wait(2)
        assert jobs.job_action({"job_id": queued["id"], "action": "cancel"}, JobActor("admin", is_admin=True))["ok"]
        future.result(3)
    assert jobs.get(queued["id"])["status"] == "canceled"


def snapshot(*items):
    return {"items": list(items)}


def item(bangumi_id, *files, local=True):
    value = {"id": bangumi_id}
    if local:
        value["local"] = {"files": list(files)}
    return value


def video(episode, *, completed=True, kind="video", mtime_ns=1):
    return {"kind": kind, "completed": completed, "episode": episode, "mtime_ns": mtime_ns}


def test_scheduler_targets_are_bounded_catalogue_ids_with_real_decimals():
    targets = scheduled_targets(snapshot(
        item(4056, video(2), video(2), video(3, completed=False), video(None),
             {"kind": "subtitle", "completed": True, "episode": 2}),
        item(1_000_000_007, video(11.5, mtime_ns=5)),
        item(0, video(1)),
        item(-3, video(1)),
        item(77, local=False),
        "not-an-item",
    ))
    assert targets == (QualityTarget(1_000_000_007, 11.5), QualityTarget(4056, 2.0))


def test_scheduler_enqueues_off_click_jobs_without_paths_and_rotates_cursor(kit):
    jobs, domain, _, _, prepared, path = kit
    domain.resolve = lambda target: path
    feed = snapshot(item(4056, video(2), video(11.5)))
    first = domain.schedule(feed, check_limit=1, enqueue_limit=1)
    assert first == {"checked": 1, "measured": 0, "cooling": 0, "enqueued": 1}
    second = domain.schedule(feed, check_limit=1, enqueue_limit=1)
    assert second == {"checked": 1, "measured": 0, "cooling": 0, "enqueued": 1}
    rows = sorted(jobs.find(lambda row: row.get("type") == "quality_analysis"),
                  key=lambda row: row["id"])
    assert len(rows) == 2
    payloads = [row["payload"] for row in rows]
    assert {tuple(sorted(payloads[0]))} == {("bangumi_id", "episode", "file_index")}
    assert {payload["episode"] for payload in payloads} == {2.0, 11.5}
    assert all("path" not in payload and "relative" not in payload for payload in payloads)
    assert prepared == [], "scheduling must never probe or measure during the control loop"


def test_scheduler_stops_when_measurement_capability_is_unavailable(kit):
    _jobs, domain, _, _, _, path = kit
    domain.resolve = lambda target: path
    domain.analyzer.require_verified_runtime = True
    domain.analyzer.settings = lambda: replace(EncoderSettings(), runtime_build="f" * 64)
    domain.measurement_available = lambda: False
    result = domain.schedule(snapshot(item(4056, video(2))))
    assert result["status"] == "encoder-unverified" and result["enqueued"] == 0


def test_scheduler_stops_when_pending_jobs_reach_the_backlog_limit(kit):
    """生产事故(2026-10-24): 每次测量约 2h、全局单槽, 调度每 5 分钟灌 2 个, 队列
    恒定积压 46+ 并让用户任务排队 2h 后僵尸过期。达到「1 跑 + 1 等」上限后必须停。"""
    jobs, domain, _, _, _, path = kit
    domain.resolve = lambda target: path
    feed = snapshot(item(4056, video(2), video(3), video(4), video(5)))
    assert domain.schedule(feed, check_limit=1, enqueue_limit=1)["enqueued"] == 1
    assert domain.schedule(feed, check_limit=1, enqueue_limit=1)["enqueued"] == 1
    assert domain.schedule(feed, check_limit=4, enqueue_limit=4) == {
        "checked": 0, "measured": 0, "cooling": 0, "enqueued": 0, "status": "backlog",
    }
    pending = jobs.find(lambda row: row.get("type") == "quality_analysis",
                        statuses=frozenset({"queued", "running"}))
    assert len(pending) == 2


def test_scheduler_skips_measured_unverified_and_cooling_targets(kit):
    jobs, domain, _, _, _, path = kit
    domain.resolve = lambda target: path
    feed = snapshot(item(4056, video(2)))
    domain.read_recipe = lambda target: object()
    assert domain.schedule(feed) == {"checked": 1, "measured": 1, "cooling": 0, "enqueued": 0}

    domain.read_recipe = lambda target: None
    domain.analyzer.require_verified_runtime = True
    assert domain.schedule(feed)["status"] == "encoder-unverified"
    domain.analyzer.require_verified_runtime = False

    domain.prepare = lambda target, execution: (_ for _ in ()).throw(RuntimeError("measurement failed"))
    queued = domain.enqueue(QualityTarget(4056, 2.0))
    domain.run_job(queued["id"])
    assert jobs.get(queued["id"])["status"] == "failed"
    result = domain.schedule(feed, check_limit=4, enqueue_limit=4)
    assert result["cooling"] == 1 and result["enqueued"] == 0


def test_recipe_read_on_playback_path_degrades_instead_of_breaking_metadata(kit):
    _, domain, _, _, _, path = kit
    def busy(_path):
        raise MediaStorageBusy("storage busy")
    domain.analyzer.read_path = busy
    assert domain.read_source_recipe(path) is None
    def lost(_path):
        raise InterruptedError("lease lost")
    domain.analyzer.read_path = lost
    with pytest.raises(InterruptedError, match="lease"):
        domain.read_source_recipe(path)


def test_foreign_type_and_untrusted_path_payload_are_not_executed(kit):
    jobs, domain, meter, _, prepared, _ = kit
    foreign = jobs.submit(JobSubmission("quark_fetch", "foreign", JobActor.system())).job
    domain.run_job(foreign["id"])
    assert jobs.get(foreign["id"])["status"] == "queued"
    bad = jobs.submit(JobSubmission("quality_analysis", "bad", JobActor.system(),
                                    payload={"path": "/etc/passwd"})).job
    domain.run_job(bad["id"])
    assert jobs.get(bad["id"])["status"] == "failed"
    assert meter.calls == 0 and prepared == []
    with pytest.raises(ValueError):
        QualityTarget(True, 2, 0)
    with pytest.raises(ValueError):
        QualityTarget(4056, float("nan"), 0)


def test_safe_error_summary_strips_media_paths_and_keeps_identity():
    """失败摘要可进任务页(普通用户可见): 绝对路径必须脱敏, 类名保留。"""
    class Fake(IOError):
        pass
    error = Fake("ffprobe failed for /vol4/media/番剧 S01/file.mkv: exit 1")
    summary = safe_error_summary(error)
    assert summary.startswith("Fake: ffprobe failed for")
    assert "/vol4/media" not in summary and "<路径>" in summary
    bare = safe_error_summary(ValueError("quality measurement process timed out"))
    assert bare.startswith("ValueError: quality measurement process timed out")
    assert safe_error_summary(RuntimeError()) == "RuntimeError"


def test_rotation_separates_sources_and_episode_kinds_without_trusting_raw_file_order():
    import dataclasses

    def row(name, **attrs):
        return {**video(8), "relative": name, **attrs}

    series = item(21, row("one.mkv"), row("one.mkv"), row("two.mp4"), row("one.mkv", scan_path_index=1),
                  row("special.mp4", episode_kind="sp"), row("incomplete", completed=False),
                  row("truncated", media_info={"truncated": True}), row("unsupported", episode_kind="pv"))
    series["numbering"] = {"episode_aliases": {"8.0": 3.5}}
    targets = scheduled_targets(snapshot(series))
    assert len(targets) == 4
    assert {(t.episode_kind, t.episode, t.file_index) for t in targets} == {
        ("tv", 3.5, 0), ("tv", 3.5, 1), ("tv", 3.5, 2), ("sp", 3.5, 0),
    }
    assert all("mkv" not in str(dataclasses.asdict(t)) for t in targets)
    series["local"]["files"].reverse()
    assert scheduled_targets(snapshot(series)) == targets


@pytest.mark.parametrize("bad", ["pv", "all", "TV", None, [], True, 1])
def test_quality_targets_reject_ambiguous_kinds(bad):
    with pytest.raises(ValueError):
        QualityTarget(21, 8, episode_kind=bad)


@pytest.mark.parametrize("bad", ["", "f" * 63, "z" * 64, "../local", 123, {}])
def test_quality_targets_reject_invalid_file_versions(bad):
    with pytest.raises(ValueError):
        QualityTarget(21, 8, source_version=bad)


def test_failure_and_dedupe_follow_physical_version_across_file_reordering(kit):
    jobs, domain, _, _, _, _ = kit
    old = QualityTarget(21, 8, source_version="a" * 64)
    shifted = replace(old, file_index=2)
    new = replace(old, source_version="b" * 64)
    special = replace(old, episode_kind="sp")
    job = domain.enqueue(old)
    assert domain.enqueue(shifted)["id"] == job["id"]
    assert domain.enqueue(special)["id"] != job["id"]
    domain.prepare = lambda *_: (_ for _ in ()).throw(ValueError("unreadable source"))
    domain.run_job(job["id"])
    assert jobs.get(job["id"])["status"] == "failed"
    assert domain._failure_cooling(shifted, time.time())
    assert not domain._failure_cooling(new, time.time())
    assert not domain._failure_cooling(special, time.time())


def test_safe_summary_removes_the_whole_path_including_spaces_unicode_and_windows():
    for path in ["/mnt/media/秘密 文件/子目录/a.mkv", r"C:\private folder\秘密 文件\a.mkv", r"\\nas\秘密 文件\a.mkv"]:
        summary = safe_error_summary(OSError(f"probe failed for {path}"))
        assert summary.startswith("OSError: probe failed for")
        assert "<路径>" in summary
        for part in ("秘密", "a.mkv", "mnt", "private folder", "nas"):
            assert part not in summary


@pytest.mark.parametrize("changes", [
    {"source_version": None}, {"episode_kind": "other"}, {"source_version": "a" * 62},
    {"path": "/private/location"}, {"episode_kind": []}, {"file_index": True},
])
def test_queue_reload_rejects_extended_payloads_with_invalid_selectors(changes):
    payload = QualityTarget(7, 3).payload()
    with pytest.raises(ValueError):
        QualityTarget.from_payload({**payload, **changes})
    assert not QualityTarget(7, 3).matches({**payload, **changes})


def test_malformed_snapshot_rows_do_not_break_the_rotation():
    bad = item(3, video(2))
    bad["numbering"] = {"episode_aliases": {"2": {"invalid": "number"}}}
    assert scheduled_targets(snapshot(
        bad, item(15, video(10 ** 400), video(float("inf")), video(-1)), item(True, video(1)),
        {"id": 4, "local": {"files": 1}}, item(9, video(0), video(1.25)),
    )) == (QualityTarget(9, 0), QualityTarget(9, 1.25))


def test_schedule_duplicate_does_not_spend_the_admission_budget_twice(kit):
    jobs, domain, _, _, _, path = kit
    domain.resolve = lambda target: path
    domain.enqueue(QualityTarget(601, 1))
    feed = snapshot(item(601, video(1), video(2)))
    assert domain.schedule(feed, enqueue_limit=1)["enqueued"] == 1
    assert {row["payload"]["episode"] for row in jobs.find(lambda r: r["type"] == "quality_analysis")} == {1, 2}


def test_periodic_submission_rechecks_device_and_queue_and_preserves_skipped_cursor(kit):
    jobs, domain, _, active, _, path = kit
    domain.resolve = lambda target: path
    feed = snapshot(item(611, video(1), video(2)))
    assert domain.periodic_ready()
    domain.read_recipe = lambda target: active.set()
    report = domain.schedule(feed, idle_only=True)
    assert report["status"] == "playback" and report["enqueued"] == 0
    assert not domain.periodic_ready()
    active.clear()
    domain.read_recipe = lambda target: None
    assert domain.schedule(feed, idle_only=True)["enqueued"] == 1
    assert jobs.find(lambda row: row["type"] == "quality_analysis")[0]["payload"]["episode"] == 1
    assert not domain.periodic_ready()
    assert domain.schedule(feed, idle_only=True)["status"] == "backlog"


def test_two_periodic_schedulers_can_never_claim_two_different_targets(kit):
    jobs, domain, _, _, _, path = kit
    domain.resolve = lambda target: path
    other = jobs.submit(JobSubmission("quark_fetch", "other", JobActor.system())).job
    barrier = threading.Barrier(2)
    def read(target):
        barrier.wait(timeout=10)
        return None
    domain.read_recipe = read
    assert domain.periodic_ready()
    def schedule(series):
        return domain.schedule(snapshot(item(series, video(1))), idle_only=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(schedule, [102, 103]))
    assert sorted(result["enqueued"] for result in results) == [0, 1]
    assert len(jobs.find(lambda row: row["type"] == "quality_analysis")) == 1
    assert jobs.get(other["id"])["status"] == "queued"


def test_periodic_admission_stops_when_queue_cannot_be_read(kit, monkeypatch):
    _, domain, _, _, _, _ = kit
    def unreadable(*args, **kwargs):
        raise OSError("busy")
    monkeypatch.setattr(type(domain.jobs.queries), "find", unreadable)
    assert not domain.periodic_ready()

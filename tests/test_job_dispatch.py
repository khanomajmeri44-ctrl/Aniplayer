from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

from ab_monitor.services.job_dispatch import JobHandlerRegistry, ThreadedJobDispatcher
from ab_monitor.worker import Worker
from job_domain_test_support import build_job_service, legacy_job_update, read_job_rows


class FakeRepository:
    def __init__(self, *, grant: bool = True) -> None:
        self.grant = grant
        self.acquired: list[tuple[str, str, float]] = []
        self.released: list[tuple[str, str]] = []

    def acquire_lease(self, key: str, owner: str, seconds: float) -> bool:
        if not self.grant:
            return False
        self.acquired.append((key, owner, seconds))
        return True

    def release_lease(self, key: str, owner: str) -> None:
        self.released.append((key, owner))


def registry_for(handler: Any) -> JobHandlerRegistry:
    registry = JobHandlerRegistry()
    registry.register("agent_search", handler)
    return registry


def wait_until_idle(dispatcher: ThreadedJobDispatcher, timeout: float = 5.0) -> None:
    dispatcher.join_idle(timeout=timeout)
    assert dispatcher.inflight() == ()


def job(job_id: str = "job-1") -> dict[str, Any]:
    return {"id": job_id, "type": "agent_search", "status": "queued"}


def test_dispatch_runs_handler_off_thread_and_releases_lease() -> None:
    repository = FakeRepository()
    dispatcher = ThreadedJobDispatcher(repository, "worker-1")
    done = threading.Event()
    seen: dict[str, Any] = {}

    def handler(job_id: str, payload: dict[str, Any]) -> None:
        seen["id"] = job_id
        seen["type"] = payload.get("type")
        seen["thread"] = threading.current_thread() is not threading.main_thread()
        done.set()

    assert dispatcher.dispatch(registry_for(handler), job()) is True
    assert done.wait(5) is True
    wait_until_idle(dispatcher)

    assert seen == {"id": "job-1", "type": "agent_search", "thread": True}
    assert repository.acquired and repository.acquired[0][0] == "job-run:job-1"
    assert ("job-run:job-1", "worker-1:job:job-1") in repository.released


def test_dispatch_never_runs_one_job_twice_while_inflight() -> None:
    repository = FakeRepository()
    dispatcher = ThreadedJobDispatcher(repository, "worker-1")
    release = threading.Event()

    def handler(_job_id: str, _payload: dict[str, Any]) -> None:
        release.wait(5)

    registry = registry_for(handler)
    assert dispatcher.dispatch(registry, job()) is True
    # Duplicate in-process dispatch must preserve the first executor lease.
    assert dispatcher.dispatch(registry, job()) is False

    release.set()
    wait_until_idle(dispatcher)
    assert len(repository.released) == 1


def test_dispatch_lease_loser_does_not_start_the_handler() -> None:
    repository = FakeRepository(grant=False)
    dispatcher = ThreadedJobDispatcher(repository, "worker-1")
    calls: list[str] = []

    assert dispatcher.dispatch(registry_for(lambda job_id, _job: calls.append(job_id)), job()) is False
    dispatcher.join_idle(timeout=1)
    assert calls == []
    assert repository.released == []


def test_dispatch_unknown_type_returns_false_without_lease() -> None:
    repository = FakeRepository()
    dispatcher = ThreadedJobDispatcher(repository, "worker-1")

    assert dispatcher.dispatch(JobHandlerRegistry(), job()) is False
    assert repository.acquired == []
    assert dispatcher.inflight() == ()


def test_dispatch_handler_failure_is_contained_and_state_cleaned() -> None:
    repository = FakeRepository()
    dispatcher = ThreadedJobDispatcher(repository, "worker-1")

    def handler(_job_id: str, _payload: dict[str, Any]) -> None:
        raise RuntimeError("boom")

    assert dispatcher.dispatch(registry_for(handler), job()) is True
    wait_until_idle(dispatcher)
    assert ("job-run:job-1", "worker-1:job:job-1") in repository.released


def _full_execution_registry() -> Any:
    from ab_monitor.jobs import JobExecutionRegistry, default_execution_specs

    handlers = {job_type: (lambda job_id, job: None) for job_type in (
        "subscribe", "upload_finalize", "agent_search", "agent_download",
        "quark_fetch", "quark_netdisk_fetch", "pikpak_retrieve", "pikpak_cleanup", "media_scan", "acoustic_scan", "series_review",
        "ai_subtitle", "ai_subtitle_batch", "hardsub",
    )}
    registry = JobExecutionRegistry()
    for spec in default_execution_specs(handlers):
        registry.register(spec)
    return registry


def test_worker_routes_long_job_types_through_the_threaded_dispatcher() -> None:
    # 派发策略由执行注册表统一声明: 小时级长任务(网盘/LLM)一律 threaded,
    # 绝不占用 worker 循环; media_scan 自管线程保持 self_threaded。
    # quark_netdisk_fetch 自本批起修正为 threaded(此前 inline 占住循环)。
    registry = _full_execution_registry()
    expected_threaded = frozenset(
        {"subscribe", "upload_finalize", "agent_search", "agent_download",
         "quark_fetch", "quark_netdisk_fetch", "series_review", "pikpak_retrieve", "pikpak_cleanup",
         "ai_subtitle", "ai_subtitle_batch", "hardsub"}
    )
    assert registry.types_by_mode("threaded") == expected_threaded
    # acoustic_scan 与 media_scan 同为自管线程单槽(声学扫描内部自带礼让节奏)。
    assert registry.types_by_mode("self_threaded") == frozenset({"media_scan", "acoustic_scan"})
    assert registry.types_by_mode("inline") == frozenset()
    assert registry.interactive_types() == frozenset({"agent_search", "subscribe"})
    assert registry.concurrency_groups() == {"media_scan": ("media_scan",), "acoustic_scan": ("acoustic_scan",)}
    assert not (registry.types_by_mode("threaded") & registry.types_by_mode("self_threaded"))


def test_every_registered_job_type_has_execution_policy() -> None:
    """G6: 100% 注册任务类型都有执行策略与处理器, 无漏网名单。"""
    registry = _full_execution_registry()
    handler_types = set(registry.handler_registry().types)
    assert set(registry.types) == handler_types
    for job_type in registry.types:
        spec = registry.require(job_type)
        assert spec.mode in {"threaded", "inline", "self_threaded"}
        assert spec.priority_class in {"interactive", "batch", "coordinator"}
        assert callable(spec.handler)


def test_quark_netdisk_fetch_executes_off_the_worker_loop() -> None:
    """网盘长任务不得 inline 占住 worker 循环(心跳停更=判死)。"""
    spec = _full_execution_registry().require("quark_netdisk_fetch")
    assert spec.mode == "threaded"


def test_boundary_checker_rejects_new_legacy_job_references(tmp_path: Any) -> None:
    """G1: 新增越界调用必须使检查失败; 合法门面文件不受影响。"""
    import subprocess
    import sys as sys_module
    from pathlib import Path as PathType

    checker = PathType(__file__).resolve().parents[1] / "tools" / "check_job_domain_boundaries.py"
    if not checker.exists():
        import pytest as pytest_module

        pytest_module.skip("boundary checker not packaged in this tree (add to runner ARCHIVE_FILES)")
    root = tmp_path / "repo"
    backend = root / "backend" / "ab_monitor"
    (backend / "services").mkdir(parents=True)
    (backend / "jobs").mkdir(parents=True)
    backend_root_init = backend / "__init__.py"
    backend_root_init.write_text("", encoding="utf-8")
    (backend / "services" / "__init__.py").write_text("", encoding="utf-8")
    (backend / "jobs" / "__init__.py").write_text("", encoding="utf-8")

    def run() -> tuple[int, str]:
        proc = subprocess.run(
            [sys_module.executable, str(checker), "--root", str(root)],
            capture_output=True,
            text=True,
            timeout=120,
        )
        return proc.returncode, proc.stdout + proc.stderr

    # 干净树: 通过。
    (backend / "services" / "clean.py").write_text("value = monitor.status_snapshot()\n", encoding="utf-8")
    code, out = run()
    assert code == 0, out

    # 局部别名 + 私有方法 + 动态访问: 全部被拦。
    sneaky = (
        "m = runtime.monitor\n"
        "m._set_background_job('job', status='failed')\n"
        "getattr(m, 'jobs_payload')({})\n"
        "with m.job_lock:\n    pass\n"
    )
    (backend / "services" / "sneaky.py").write_text(sneaky, encoding="utf-8")
    code, out = run()
    assert code == 1, out
    for name in ("_set_background_job", "jobs_payload", "job_lock"):
        assert name in out

    # 门面可读任务服务, 执行适配器仅调用领域能力。
    (backend / "services" / "sneaky.py").unlink()
    (backend / "jobs" / "legacy_bridge.py").write_text(
        "def f(self, job_id):\n    return self.background_jobs.snapshot()\n", encoding="utf-8"
    )
    (backend / "jobs" / "legacy_execution.py").write_text(
        "def g(monitor, job_id):\n    return monitor.subscribe_mikan_payload(payload)\n", encoding="utf-8"
    )
    code, out = run()
    assert code == 0, out


def test_worker_dispatches_async_jobs_via_dispatcher_and_others_directly() -> None:
    direct: list[str] = []
    threaded: list[str] = []
    handlers = JobHandlerRegistry()
    handlers.register("media_scan", lambda job_id, _job: direct.append(job_id))
    handlers.register("agent_search", lambda job_id, _job: threaded.append(job_id))

    worker = Worker.__new__(Worker)
    worker.config = SimpleNamespace(worker_concurrency=4)
    worker.stop_event = threading.Event()
    worker.media_scan_thread = None
    worker.execution_specs = _full_execution_registry()
    worker.job_handlers = handlers
    worker.job_dispatcher = ThreadedJobDispatcher(None, "test-worker")
    worker.runtime = SimpleNamespace(
        repository=SimpleNamespace(acquire_lease=lambda _key, _owner, _seconds: True),
        jobs=build_job_service(seed={
            "scan": {"id": "scan", "type": "media_scan", "status": "queued"},
            "agent": {"id": "agent", "type": "agent_search", "status": "queued"},
        }).capabilities(),
    )
    worker.owner = "test-worker"

    worker.process_jobs()
    worker.job_dispatcher.join_idle(timeout=5)

    assert direct == ["scan"]
    assert threaded == ["agent"]


def _queue_worker(
    jobs: dict[str, dict[str, Any]],
    concurrency: int,
    dispatcher: ThreadedJobDispatcher | None = None,
) -> tuple[Worker, list[str], list[str]]:
    """Build a bare Worker over a real job service.

    处理器派发时把任务状态翻离 queued(模拟真实 handler 的完成写), 与生产一致。
    返回 (worker, 派发顺序[主线程记录, 确定性], handler 完成集合); 任务状态
    经 worker.jobs 读取(真实服务)。
    """
    service = build_job_service(seed=jobs)
    dispatched: list[str] = []
    order: list[str] = []

    class RecordingDispatcher(ThreadedJobDispatcher):
        def dispatch(self, registry: JobHandlerRegistry, job: dict[str, Any]) -> bool:
            order.append(str(job.get("id") or ""))
            return super().dispatch(registry, job)

    def handle(job_id: str, _job: dict[str, Any]) -> None:
        dispatched.append(job_id)
        legacy_job_update(service, job_id, {"status": "succeeded", "percent": 100})

    handlers = JobHandlerRegistry()
    handlers.register("agent_search", handle)
    handlers.register("agent_download", handle)
    handlers.register("media_scan", lambda job_id, _job: dispatched.append(job_id))
    worker = Worker.__new__(Worker)
    worker.config = SimpleNamespace(worker_concurrency=concurrency)
    worker.stop_event = threading.Event()
    worker.media_scan_thread = None
    worker.execution_specs = _full_execution_registry()
    worker.job_handlers = handlers
    worker.job_dispatcher = dispatcher or RecordingDispatcher(None, "test-worker")
    worker.runtime = SimpleNamespace(
        repository=SimpleNamespace(acquire_lease=lambda _key, _owner, _seconds: True),
        jobs=service.capabilities(),
    )
    worker.owner = "test-worker"
    return worker, order, dispatched


def test_interactive_agent_search_jumps_ahead_of_stale_batch_jobs() -> None:
    # 生产事故(2026-09-29): agent 对话在 10 个成小时的批量任务后面排队 528s。
    # 交互类型必须插队: 并发窗口的第一槽永远先给 agent_search。
    import time as time_module
    from datetime import datetime

    now = time_module.time()

    def iso(age_seconds: float) -> str:
        return datetime.fromtimestamp(now - age_seconds).astimezone().isoformat(timespec="seconds")

    jobs = {
        "old-1": {"id": "old-1", "type": "agent_download", "status": "queued", "queued_at": iso(3600)},
        "old-2": {"id": "old-2", "type": "agent_download", "status": "queued", "queued_at": iso(1800)},
        "chat": {"id": "chat", "type": "agent_search", "status": "queued", "queued_at": iso(10)},
    }
    worker, order, _done = _queue_worker(jobs, concurrency=2)
    worker.process_jobs()
    worker.job_dispatcher.join_idle(timeout=5)

    assert order[0] == "chat"


def test_user_subscribe_jumps_ahead_of_stale_system_batch_jobs() -> None:
    # 生产事故(2026-10-24): 后台画质分析每个约 2h、全局单槽, 调度每 5 分钟灌 2 个,
    # 用户「追番」排在 47 个系统任务后面 15 分钟未开始, 最终会 2h 僵尸过期。
    import time as time_module
    from datetime import datetime

    now = time_module.time()

    def iso(age_seconds: float) -> str:
        return datetime.fromtimestamp(now - age_seconds).astimezone().isoformat(timespec="seconds")

    jobs = {
        "old-1": {"id": "old-1", "type": "agent_download", "status": "queued", "queued_at": iso(3600)},
        "old-2": {"id": "old-2", "type": "agent_download", "status": "queued", "queued_at": iso(1800)},
        "follow": {"id": "follow", "type": "subscribe", "status": "queued", "queued_at": iso(5)},
    }
    worker, order, _done = _queue_worker(jobs, concurrency=2)
    from ab_monitor.services.job_dispatch import JobHandlerRegistry
    handlers = JobHandlerRegistry()
    handlers.register("subscribe", lambda job_id, _job: None)
    handlers.register("agent_download", lambda job_id, _job: None)
    worker.job_handlers = handlers
    worker.process_jobs()
    worker.job_dispatcher.join_idle(timeout=5)

    assert order[0] == "follow"


def test_user_batch_job_jumps_ahead_of_system_batch_backlog() -> None:
    # 交互类型之外的用户任务(如上传落盘)同样先于系统后台任务。
    import time as time_module
    from datetime import datetime

    now = time_module.time()

    def iso(age_seconds: float) -> str:
        return datetime.fromtimestamp(now - age_seconds).astimezone().isoformat(timespec="seconds")

    jobs = {
        "sys-1": {"id": "sys-1", "type": "pikpak_retrieve", "status": "queued",
                  "queued_at": iso(3600), "system_task": True},
        "sys-2": {"id": "sys-2", "type": "pikpak_retrieve", "status": "queued",
                  "queued_at": iso(1800), "system_task": True},
        "upload": {"id": "upload", "type": "upload_finalize", "status": "queued", "queued_at": iso(5)},
    }
    worker, order, _done = _queue_worker(jobs, concurrency=2)
    from ab_monitor.services.job_dispatch import JobHandlerRegistry
    handlers = JobHandlerRegistry()
    handlers.register("upload_finalize", lambda job_id, _job: None)
    handlers.register("pikpak_retrieve", lambda job_id, _job: None)
    worker.job_handlers = handlers
    worker.process_jobs()
    worker.job_dispatcher.join_idle(timeout=5)

    assert order[0] == "upload"


def test_inflight_queued_jobs_count_toward_the_concurrency_cap() -> None:
    # 已派发线程的在跑任务计入并发上限: 配置 2 时, 1 个在跑 + 队列里 2 个
    # 候选, 本轮最多只能再派 1 个(总在跑 ≤ 2), 绝不能到 3。
    import time as time_module
    from datetime import datetime

    now = time_module.time()

    def iso(age_seconds: float) -> str:
        return datetime.fromtimestamp(now - age_seconds).astimezone().isoformat(timespec="seconds")

    # zombie=刚派发还未翻转状态的在跑任务(queued_at 必须年轻, 否则会被
    # 2 小时僵尸清理路径提前收走, 与本测试语义无关)。
    gate = threading.Event()
    jobs = {
        "zombie": {"id": "zombie", "type": "agent_download", "status": "queued", "queued_at": iso(15)},
        "next-1": {"id": "next-1", "type": "agent_download", "status": "queued", "queued_at": iso(60)},
        "next-2": {"id": "next-2", "type": "agent_download", "status": "queued", "queued_at": iso(30)},
    }
    dispatcher = ThreadedJobDispatcher(None, "test-worker")
    with dispatcher._lock:
        dispatcher._inflight.add("zombie")
    worker, _order, dispatched = _queue_worker(jobs, concurrency=2, dispatcher=dispatcher)
    worker.process_jobs()
    dispatcher.join_idle(timeout=1)

    assert "zombie" not in dispatched
    # 批量槽(1 个)已被在跑任务占满: 即便总并发还有空位, 本轮也不派批量
    # ——预留槽给交互类防饿死, 是分类限额的设计取舍。
    assert dispatched == []
    # 在跑任务让出后, 批量槽释放: 每轮补位 1 个, 逐轮消化队列。
    with dispatcher._lock:
        dispatcher._inflight.discard("zombie")
    worker.process_jobs()
    dispatcher.join_idle(timeout=5)
    assert dispatched == ["next-1"]
    worker.process_jobs()
    dispatcher.join_idle(timeout=1)
    gate.set()
    worker.process_jobs()
    dispatcher.join_idle(timeout=5)
    # 门放开后队列逐步消化; 人造的 zombie 任务重新入队也属合法补位。
    assert set(dispatched) >= {"next-1", "next-2"}


def _gated_queue_worker(
    jobs: dict[str, dict[str, Any]],
    concurrency: int,
    gate: threading.Event,
    dispatcher: ThreadedJobDispatcher | None = None,
) -> Worker:
    """长任务版裸 Worker: handler 派发后阻塞在 gate 上(任务不结束、状态
    不翻转), 精确模拟网盘取回/慢 LLM 的真实形态。"""

    def handle(job_id: str, _job: dict[str, Any]) -> None:
        gate.wait(30)

    handlers = JobHandlerRegistry()
    handlers.register("agent_search", handle)
    handlers.register("agent_download", handle)
    worker = Worker.__new__(Worker)
    worker.config = SimpleNamespace(worker_concurrency=concurrency)
    worker.stop_event = threading.Event()
    worker.media_scan_thread = None
    worker.execution_specs = _full_execution_registry()
    worker.job_handlers = handlers
    worker.job_dispatcher = dispatcher or ThreadedJobDispatcher(None, "test-worker")
    worker.runtime = SimpleNamespace(
        repository=SimpleNamespace(acquire_lease=lambda _key, _owner, _seconds: True),
        jobs=build_job_service(seed=jobs).capabilities(),
    )
    worker.owner = "test-worker"
    return worker


def test_long_tasks_never_exceed_total_concurrency_across_rounds() -> None:
    """回归(生产上限语义缺陷): 配置 3(批量上限 2), 第一轮 2 个长任务不
    结束, 第二轮队列还有货时旧实现会再派 2 个(总在跑 4>3)。新语义:
    总在跑 ≤ 配置, 跨轮不涨。"""
    import time as time_module
    from datetime import datetime

    now = time_module.time()

    def iso(age_seconds: float) -> str:
        return datetime.fromtimestamp(now - age_seconds).astimezone().isoformat(timespec="seconds")

    gate = threading.Event()
    jobs = {
        f"long-{index}": {"id": f"long-{index}", "type": "agent_download", "status": "queued", "queued_at": iso(600 - index)}
        for index in range(4)
    }
    worker = _gated_queue_worker(jobs, concurrency=3, gate=gate)
    dispatcher = worker.job_dispatcher

    worker.process_jobs()
    time.sleep(0.3)
    assert sorted(dispatcher.inflight()) == ["long-0", "long-1"]

    # 第二轮: 长任务仍未结束, 队列还有 2 个候选——不得再派。
    worker.process_jobs()
    time.sleep(0.2)
    assert sorted(dispatcher.inflight()) == ["long-0", "long-1"]

    # 长任务结束后, 下一轮补位至批量上限, 仍不超总限。
    gate.set()
    for _ in range(30):
        if not dispatcher.inflight():
            break
        time.sleep(0.1)
    gate.clear()  # 新补位的 handler 重新阻塞, 便于断言稳态。
    worker.process_jobs()
    time.sleep(0.3)
    assert len(dispatcher.inflight()) == 2
    gate.set()
    dispatcher.join_idle(timeout=5)


def test_backfill_retry_for_an_old_card_reaches_worker_once() -> None:
    from datetime import datetime

    from ab_monitor.agents.job_card_reuse import backfill_job_card_dedupe
    from ab_monitor.jobs import JobActor, JobSubmission

    old = datetime.fromtimestamp(time.time() - 6 * 3600).astimezone().isoformat()
    extra = {"backfill": {"bangumi_id": 12, "episode": "3"}}
    jobs = {"episode": {
        "id": "episode", "type": "agent_search", "status": "failed", "owner_id": "test",
        "created_at": old, "updated_at": old, "completed_at": old, "message_key": "jobs.zombie.message",
        "error": "expired", "error_key": "jobs.zombie.error", **extra,
    }}
    worker, order, dispatched = _queue_worker(jobs, concurrency=2)
    execution = worker.runtime.jobs.agent.execution

    def consume(job_id: str, _row: dict[str, Any]) -> None:
        claim = execution.claim(job_id, expected_type="agent_search")
        assert claim.ok
        assert execution.complete(job_id, token=claim.token).ok
        dispatched.append(job_id)

    worker.job_handlers = registry_for(consume)
    dedupe = backfill_job_card_dedupe(
        owner_id="test", extra=extra, title="retry", message="queued", payload={"run_id": "next"}, action_key="next",
    )
    result = worker.runtime.jobs.agent.submission.submit(
        JobSubmission("agent_search", "retry", JobActor("test")), dedupe=dedupe,
    )
    assert result.reused and result.job["id"] == "episode"
    for _ in range(2):
        worker.process_jobs()
        worker.job_dispatcher.join_idle(timeout=5)
    assert order == dispatched == ["episode"]
    assert worker.jobs.get("episode")["status"] == "succeeded"


def test_expiry_cannot_kill_a_new_attempt_after_queue_snapshot(monkeypatch) -> None:
    from ab_monitor.jobs.ports import WorkerJobMaintenance

    fresh = {"id": "retry", "status": "queued", "type": "agent_download", "queued_at": time.time()}
    worker, order, dispatched = _queue_worker({"retry": fresh}, concurrency=2)
    stale = dict(fresh, queued_at=time.time() - 86400)
    with monkeypatch.context() as patch:
        patch.setattr(WorkerJobMaintenance, "queued_jobs", lambda _self: [stale])
        worker.process_jobs()
    assert not order and worker.jobs.get("retry") == fresh
    worker.process_jobs()
    worker.job_dispatcher.join_idle(timeout=5)
    assert order == dispatched == ["retry"]


def test_never_dispatched_queued_jobs_expire_as_zombies() -> None:
    # 排队远超时限且不在执行的批量任务按过期失败处理(只改状态, 不碰数据),
    # 当轮仍须派发正常任务, 不能让过期队头挡住它。
    import time as time_module
    from datetime import datetime

    stale = time_module.time() - 3 * 60 * 60
    stale_iso = datetime.fromtimestamp(stale).astimezone().isoformat(timespec="seconds")
    jobs = {
        "zombie-1": {"id": "zombie-1", "type": "agent_download", "status": "queued", "queued_at": stale},
        "zombie-2": {"id": "zombie-2", "type": "agent_download", "status": "queued", "queued_at": stale_iso},
        "fresh": {"id": "fresh", "type": "agent_download", "status": "queued", "queued_at": time_module.time()},
    }
    worker, order, dispatched = _queue_worker(jobs, concurrency=2)

    worker.process_jobs()

    assert order == ["fresh"]  # 主线程派发记录, 不依赖 handler 线程的启动时序。
    worker.job_dispatcher.join_idle(timeout=5)
    assert dispatched == ["fresh"]
    assert worker.jobs.get("zombie-1")["status"] == "failed"
    assert worker.jobs.get("zombie-2")["status"] == "failed"
    assert worker.jobs.get("fresh")["status"] == "succeeded"
    worker.process_jobs()
    worker.job_dispatcher.join_idle(timeout=5)
    # 下一轮不能重复派发完成任务。
    assert order == ["fresh"] and dispatched == ["fresh"]


def test_wall_of_follow_check_jobs_drains_across_ticks_and_chat_jumps_first() -> None:
    # 生产事故(2026-09-29 任务页): 主循环被设置重载风暴卡住期间, 8 张
    # 「Agent 下载」跟进检查卡全部停在「等待中」数小时。回归契约: 对话
    # 插队第一槽, 其余批量卡按 FIFO 在后续 tick 内全部派发完毕, 队列不残留。
    import time as time_module
    from datetime import datetime

    now = time_module.time()

    def iso(age_seconds: float) -> str:
        return datetime.fromtimestamp(now - age_seconds).astimezone().isoformat(timespec="seconds")

    jobs: dict[str, dict[str, Any]] = {
        "chat": {"id": "chat", "type": "agent_search", "status": "queued", "queued_at": iso(5)},
    }
    for index in range(8):
        jobs[f"follow-{index}"] = {
            "id": f"follow-{index}",
            "type": "agent_download",
            "status": "queued",
            "queued_at": iso(600 - index),
        }
    worker, order, _done = _queue_worker(jobs, concurrency=2)

    for _tick in range(10):
        worker.process_jobs()
        worker.job_dispatcher.join_idle(timeout=5)

    assert order[0] == "chat"
    assert set(order) == {"chat", *(f"follow-{index}" for index in range(8))}


def test_interactive_and_batch_classes_are_separately_capped() -> None:
    """交互与批量各自最多占 N-1 槽: 配置 2 时双方都不能同时跑满 2 槽,
    谁也无法把对方完全饿死(交互对话不再排在成小时的批量后面)。"""
    import time as time_module
    from datetime import datetime

    now = time_module.time()

    def iso(age_seconds: float) -> str:
        return datetime.fromtimestamp(now - age_seconds).astimezone().isoformat(timespec="seconds")

    gate = threading.Event()
    jobs = {
        "batch-1": {"id": "batch-1", "type": "agent_download", "status": "queued", "queued_at": iso(600)},
        "batch-2": {"id": "batch-2", "type": "agent_download", "status": "queued", "queued_at": iso(500)},
        "chat-1": {"id": "chat-1", "type": "agent_search", "status": "queued", "queued_at": iso(10)},
        "chat-2": {"id": "chat-2", "type": "agent_search", "status": "queued", "queued_at": iso(9)},
    }
    worker = _gated_queue_worker(jobs, concurrency=2, gate=gate)
    dispatcher = worker.job_dispatcher

    worker.process_jobs()
    time_module.sleep(0.2)
    inflight = set(dispatcher.inflight())
    assert len(inflight) == 2
    types = {name.split("-")[0] for name in inflight}
    assert types == {"batch", "chat"}

    # 第二轮: 两类都满额, 不再派发。
    worker.process_jobs()
    time_module.sleep(0.2)
    assert set(dispatcher.inflight()) == inflight

    gate.set()
    dispatcher.join_idle(timeout=5)


def test_interactive_class_cannot_fill_all_slots_at_higher_concurrency() -> None:
    """配置 4: 交互最多 3 槽(N-1), 剩余槽位留给批量; 一类满额时另一类
    照常派发(continue 而非 break)。"""
    import time as time_module
    from datetime import datetime

    now = time_module.time()

    def iso(age_seconds: float) -> str:
        return datetime.fromtimestamp(now - age_seconds).astimezone().isoformat(timespec="seconds")

    gate = threading.Event()
    jobs = {
        f"chat-{index}": {"id": f"chat-{index}", "type": "agent_search", "status": "queued", "queued_at": iso(100 - index)}
        for index in range(5)
    }
    jobs["batch-1"] = {"id": "batch-1", "type": "agent_download", "status": "queued", "queued_at": iso(50)}
    worker = _gated_queue_worker(jobs, concurrency=4, gate=gate)
    dispatcher = worker.job_dispatcher

    worker.process_jobs()
    time_module.sleep(0.3)
    inflight = set(dispatcher.inflight())
    chats = sum(1 for name in inflight if name.startswith("chat"))
    batches = sum(1 for name in inflight if name.startswith("batch"))
    assert len(inflight) == 4
    assert chats == 3  # 交互 ≤ N-1
    assert batches == 1  # 交互满额后批量用剩余槽位

    gate.set()
    dispatcher.join_idle(timeout=5)


def test_media_scan_waiting_behind_running_scan_is_not_expired() -> None:
    """生产实锤: 扫描 ~2h/轮, 期间定时扫描排队 2h 即被僵尸清理误标失败。
    回归契约: 扫描线程存活时, 排队的 media_scan 不按僵尸过期。"""
    import time as time_module
    from datetime import datetime

    now = time_module.time()
    stale_iso = datetime.fromtimestamp(now - 3 * 60 * 60).astimezone().isoformat(timespec="seconds")
    jobs = {
        "scan-waiting": {"id": "scan-waiting", "type": "media_scan", "status": "queued", "queued_at": stale_iso},
    }
    worker, _order, dispatched = _queue_worker(jobs, concurrency=2)
    # 模拟一个长扫描正在运行
    scan_gate = threading.Event()
    worker.media_scan_thread = threading.Thread(target=scan_gate.wait, daemon=True)
    worker.media_scan_thread.start()
    try:
        worker.process_jobs()
        assert worker.jobs.get("scan-waiting")["status"] == "queued", "扫描运行中排队任务不得被判僵尸"
    finally:
        scan_gate.set()
        worker.media_scan_thread.join(timeout=2)
    # 扫描线程结束后, 正常派发
    worker.process_jobs()
    worker.job_dispatcher.join_idle(timeout=5)
    assert "scan-waiting" in dispatched


def test_enqueue_scan_dedupes_per_root_across_varying_due_sets() -> None:
    """生产实锤: 多根到期时刻不同 → due 集合变化绕过精确集合去重, 排队
    任务反复堆积。回归契约: 根 1 已有活动扫描时, 请求 [1,2] 只入队根 2。"""
    from ab_monitor.services.media_library import MediaLibraryService

    class FakeRepository:
        def get_root(self, root_id: int):
            return {"id": root_id, "enabled": True}

    jobs_service = build_job_service(seed={
        "media-aaa": {
            "id": "media-aaa", "type": "media_scan", "status": "queued",
            "dedupe_key": "media-scan:1:0", "title": "增量扫描媒体目录",
        },
    })

    class FakeRuntime:
        monitor = object()
        jobs = jobs_service.capabilities()

    service = object.__new__(MediaLibraryService)
    service.runtime = FakeRuntime()
    service.repository = FakeRepository()
    service._jobs = None

    result = service.enqueue_scan([1, 2], full=False, owner=None, system_task=True)
    # 根 1 已有活动扫描: 新 job 只含根 2, dedupe key 不再是旧集合键。
    # (root_ids/dedupe_key 属内部字段, 公开投影不含, 从存储原始记录断言。)
    created = jobs_service.get(result["id"])
    assert created is not None and created["root_ids"] == [2]
    assert created["dedupe_key"] == "media-scan:2:0"
    # 再请求 [1,2]: 两个根都有活动扫描 → 返回其中一个现有任务, 不新建。
    again = service.enqueue_scan([1, 2], full=False, owner=None, system_task=True)
    assert again["id"] in {result["id"], "media-aaa"}
    assert len(read_job_rows(jobs_service)) == 2


def test_g6_dispatch_stress_honors_caps_across_concurrency_levels() -> None:
    """G6: 并发 1/2/4 下100个阻塞任务持续100轮调度——共享派发池不超过配置
    上限, 任务不丢失, 处理器全部执行; 交互任务始终插队第一槽。"""
    import time as time_module
    from datetime import datetime

    for concurrency in (1, 2, 4):
        gate = threading.Event()
        handled: list[str] = []
        lock = threading.Lock()
        now = time_module.time()

        def iso_age(age_seconds: float, *, _now: float = now) -> str:
            return datetime.fromtimestamp(_now - age_seconds).astimezone().isoformat(timespec="seconds")

        jobs: dict[str, dict[str, Any]] = {
            "chat-first": {"id": "chat-first", "type": "agent_search", "status": "queued", "queued_at": iso_age(1)},
            **{
                f"bulk-{index}": {"id": f"bulk-{index}", "type": "agent_download", "status": "queued", "queued_at": iso_age(500 - index)}
                for index in range(100)
            },
        }
        service = build_job_service(seed=jobs)

        def blocked_handler(
            job_id: str,
            _job: dict[str, Any],
            *,
            _service: Any = service,
            _gate: Any = gate,
            _lock: Any = lock,
            _handled: Any = handled,
        ) -> None:
            claim = _service.claim(job_id)
            assert claim.ok  # 与生产一致: 领取翻转
            _gate.wait(30)
            _service.complete(job_id, token=claim.token)
            with _lock:
                _handled.append(job_id)

        handlers = JobHandlerRegistry()
        handlers.register("agent_download", blocked_handler)
        handlers.register("agent_search", blocked_handler)
        worker = Worker.__new__(Worker)
        worker.config = SimpleNamespace(worker_concurrency=concurrency)
        worker.stop_event = threading.Event()
        worker.media_scan_thread = None
        worker.execution_specs = _full_execution_registry()
        worker.job_handlers = handlers
        worker.job_dispatcher = ThreadedJobDispatcher(None, "stress-worker")
        worker.runtime = SimpleNamespace(
            repository=SimpleNamespace(acquire_lease=lambda _key, _owner, _seconds: True),
            jobs=service.capabilities(),
        )
        worker.owner = "stress-worker"

        peak = 0
        try:
            # Keep the same tasks genuinely blocked across 100 worker ticks.
            # Stopping at the first full pool would miss later over-dispatch.
            for _round in range(100):
                worker.process_jobs()
                inflight = len(worker.job_dispatcher.inflight())
                peak = max(peak, inflight)
                assert inflight <= concurrency, (concurrency, _round, inflight)
                time_module.sleep(0.005)
            assert peak == concurrency, (concurrency, peak)
            assert not handled
            assert "chat-first" in worker.job_dispatcher.inflight()
        finally:
            gate.set()

        # Drain all 100 batch jobs and the interactive job after release.
        for _round in range(300):
            if len(handled) >= 101:
                break
            worker.process_jobs()
            worker.job_dispatcher.join_idle(timeout=10)
            time_module.sleep(0.005)
        assert len(handled) == 101, (concurrency, len(handled))


def test_busy_independent_scan_never_starves_ready_download(tmp_path) -> None:
    from ab_monitor.jobs import BackgroundJobService, JobActor, JobSubmission, SqliteJobStore
    from ab_monitor.repositories.state import StateRepository
    repository = StateRepository(tmp_path / 'state.db')
    repository.initialize()
    jobs = BackgroundJobService(SqliteJobStore(repository, tmp_path / 'jobs.lock'))
    scan = jobs.submit(JobSubmission('media_scan', 'wait', JobActor('owner'))).job
    ready = jobs.submit(JobSubmission('agent_download', 'ready', JobActor('owner'))).job
    worker = Worker.__new__(Worker)
    worker.config = SimpleNamespace(worker_concurrency=2)
    worker.owner = 'synthetic'
    worker.stop_event = threading.Event()
    worker.media_scan_thread = SimpleNamespace(is_alive=lambda: True)
    worker.runtime = SimpleNamespace(jobs=jobs.capabilities(), repository=FakeRepository())
    worker.job_dispatcher = ThreadedJobDispatcher(None, 'synthetic')
    worker.execution_specs = _full_execution_registry()
    worker.job_handlers = worker.execution_specs.handler_registry()
    seen = []
    def download(identifier, row):
        seen.append(identifier)
        claim = jobs.claim(identifier, 'agent_download')
        if claim.ok:
            jobs.complete(identifier, token=claim.token)
    worker.job_handlers._handlers['media_scan'] = worker._handle_media_scan_job
    worker.job_handlers._handlers['agent_download'] = download
    try:
        for _ in range(100):
            worker.process_jobs()
        worker.job_dispatcher.join_idle(2)
        assert seen == [ready['id']]
        assert jobs.get(scan['id'])['status'] == 'queued'
        assert jobs.get(ready['id'])['status'] == 'succeeded'
    finally:
        repository.engine.dispose()


def test_waiting_coordinators_share_one_slot_outside_the_execution_pool() -> None:
    from datetime import datetime, timedelta

    now = datetime.now().astimezone()
    gate = threading.Event()
    jobs = {
        key: {"id": key, "type": kind, "status": "queued",
              "queued_at": (now - timedelta(seconds=age)).isoformat()}
        for key, kind, age in [
            ("season1", "ai_subtitle_batch", 8001),
            ("season2", "ai_subtitle_batch", 8000),
            ("chat", "agent_search", 3),
            ("download", "agent_download", 2),
            ("another", "agent_download", 1),
        ]
    }
    worker = _gated_queue_worker(jobs, concurrency=2, gate=gate)
    worker.job_handlers.register("ai_subtitle_batch", lambda *_: gate.wait(10))
    worker.last_queue_backlog_log = 0
    try:
        for _ in range(3):
            worker.process_jobs()
            assert set(worker.job_dispatcher.inflight()) == {"season1", "chat", "download"}
            assert worker.jobs.get("season2")["status"] == "queued"
    finally:
        gate.set()
        worker.job_dispatcher.join_idle(2)
    assert not worker.job_dispatcher.inflight()

"""Acceptance suite for the independent Bangumi metadata domain.

覆盖验收项:
- C 行为兼容: 以迁移前捕获的 tests/fixtures/metadata_parity_transcript.json
  为基线, 新服务在请求序列(方法/路径/请求体/请求头/超时)、返回值、错误分类
  与缓存落盘上逐字节复现。
- A 独立性: 独立子进程导入并运行新服务, 断言旧核心模块从未被加载。
- D 缓存与并发: 命中不发请求、过期先回旧值、同键并发单飞、失败退避、
  强制刷新语义、历史缓存直读与命名空间隔离。
- E 执行控制: 取消贯穿请求/响应读取/重试等待/后台刷新与缓存写入, 且执行
  上下文按调用隔离, 不在并发调用方之间串用。
"""
from __future__ import annotations

import json
import os
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.metadata import BangumiMetadataService
from ab_monitor.repositories.state import StateRepository
from metadata_parity_scenarios import (
    API_BASE,
    CACHE_TTL_SECONDS,
    RETRIES,
    RETRY_DELAY_SECONDS,
    ScriptedOpener,
    scenarios,
)

ROOT = Path(__file__).resolve().parents[1]
TRANSCRIPT = ROOT / "tests" / "fixtures" / "metadata_parity_transcript.json"
FETCH_DISABLED = {"episodes_fetch_disabled"}


class MemoryCache:
    """JsonCache 形状兼容的内存缓存: 同样的 ts/TTL/未来时间容忍语义。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.data: dict[str, dict[str, Any]] = {}

    def get(self, section: str, key: str, ttl: int) -> Any | None:
        entry = self.data.get(section, {}).get(key)
        if not isinstance(entry, dict):
            return None
        age = time.time() - float(entry.get("ts", 0))
        if age < -300 or age > ttl:
            return None
        return entry.get("value")

    def get_any(self, section: str, key: str) -> Any | None:
        entry = self.data.get(section, {}).get(key)
        if not isinstance(entry, dict):
            return None
        return entry.get("value")

    def set(self, section: str, key: str, value: Any) -> None:
        with self.lock:
            self.data.setdefault(section, {})[key] = {"ts": time.time(), "value": value}


class FakeClock:
    def __init__(self) -> None:
        self._now = 1000.0

    def time(self) -> float:
        return self._now

    def monotonic(self) -> float:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += seconds


class FakeExecution:
    """可编程执行控制: cancelled 置位后所有 checkpoint 抛 InterruptedError。"""

    def __init__(self) -> None:
        self.cancelled = False
        self.checkpoints = 0
        self.waits: list[float] = []
        self._wait_gate = threading.Event()
        self._wait_gate.set()

    def checkpoint(self) -> None:
        self.checkpoints += 1
        if self.cancelled:
            raise InterruptedError("cancelled")

    def commit(self, callback: Callable[[], None]) -> None:
        self.checkpoint()
        callback()

    def wait(self, seconds: float) -> None:
        self.waits.append(seconds)
        self._wait_gate.wait(5)
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.01, remaining))


@dataclass
class StaticConfiguration:
    api_base: str = API_BASE
    retries: int = RETRIES
    retry_delay_seconds: float = RETRY_DELAY_SECONDS
    cache_ttl_seconds: int = CACHE_TTL_SECONDS
    fetch_episode_detail: bool = True


class KitNetwork:
    """把 ScriptedOpener 暴露成服务网络端口; 校验 purpose 路由不变。"""

    def __init__(self) -> None:
        self.opener: ScriptedOpener | None = None

    @property
    def timeout_seconds(self) -> float:
        return 12.0

    def open(self, request: Any, *, purpose: str, timeout: float) -> Any:
        assert purpose == "bangumi", f"unexpected proxy purpose: {purpose}"
        assert self.opener is not None, "no scripted opener installed"
        return self.opener.open(request, timeout=timeout)


class ServiceKit:
    """新服务的场景装配: 与旧侧 ScenarioKit 提供同名能力。"""

    def __init__(self, *, fetch_episode_detail: bool = True, retries: int = RETRIES, clock: FakeClock | None = None) -> None:
        self.cache = MemoryCache()
        self.calls: list[dict[str, Any]] = []
        self.execution = FakeExecution()
        self.clock = clock if clock is not None else FakeClock()
        self.network = KitNetwork()
        self.service = BangumiMetadataService(
            cache=self.cache,
            configuration=StaticConfiguration(fetch_episode_detail=fetch_episode_detail, retries=retries),
            network=self.network,
            execution=self.execution,
            clock=self.clock,
        )

    def script(self, steps: list[bytes | BaseException], gate: threading.Event | None = None) -> None:
        self.network.opener = ScriptedOpener(steps, self.calls, gate)

    def swr_inflight(self, tag: str) -> bool:
        return tag in self.service._swr_inflight


def wait_until(predicate: Any, timeout_s: float = 5.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_forced_episode_read_returns_cache_when_external_fetch_is_disabled() -> None:
    from metadata_parity_scenarios import backdate

    kit = ServiceKit(fetch_episode_detail=False)
    kit.cache.set("episodes", "31", [{"ep": 1, "cached": True}])
    backdate(kit.cache, "episodes", "31", 10 * 24 * 3600)

    assert kit.service.episodes(31, force_refresh=True) == [{"ep": 1, "cached": True}]
    assert kit.calls == []


def test_empty_episode_response_does_not_overwrite_a_known_cache() -> None:
    kit = ServiceKit()
    kit.cache.set("episodes", "19", [{"ep": 1, "known": True}])
    kit.script([b'[]'])

    assert kit.service.episodes(19, force_refresh=True) == [{"ep": 1, "known": True}]
    assert kit.cache.get("episodes", "19", CACHE_TTL_SECONDS) == [{"ep": 1, "known": True}]


# --------------------------------------------------------------------- parity


def test_new_service_reproduces_locked_parity_transcript() -> None:
    transcript = json.loads(TRANSCRIPT.read_text("utf-8"))
    assert set(transcript) == {name for name, _ in scenarios()}
    failures: list[str] = []
    for name, driver in scenarios():
        kit = ServiceKit(fetch_episode_detail=name not in FETCH_DISABLED)
        outcome = driver(kit.service, kit)
        actual = {"requests": kit.calls, "outcome": outcome}
        if actual != transcript[name]:
            failures.append(f"--- {name} ---\nexpected: {json.dumps(transcript[name], ensure_ascii=False, sort_keys=True)}\n"
                            f"actual:   {json.dumps(actual, ensure_ascii=False, sort_keys=True)}")
    assert not failures, "metadata behavior drifted from the locked baseline:\n" + "\n".join(failures)


def test_parity_transcript_locks_retry_and_error_policy() -> None:
    """错误分类断言(与清单互补, 用错误实例直接表达): 404 不重试, 5xx/429/超时重试。"""
    assert not BangumiMetadataService.is_retryable(urllib.error.HTTPError("u", 404, "x", {}, None))
    assert not BangumiMetadataService.is_retryable(ValueError("parse"))
    for exc in (
        urllib.error.HTTPError("u", 429, "x", {}, None),
        urllib.error.HTTPError("u", 500, "x", {}, None),
        urllib.error.URLError("down"),
        TimeoutError("slow"),
        ConnectionError("reset"),
        ssl.SSLError("tls"),
    ):
        assert BangumiMetadataService.is_retryable(exc), type(exc)


def test_tag_result_shape_error_does_not_fall_back_to_stale_candidates() -> None:
    kit = ServiceKit()
    key = '{"from": null, "keyword": "query", "tags": ["tag"], "to": null}'
    kit.cache.set("search_by_tag", key, {"data": [{"id": 99}]})
    kit.cache.data["search_by_tag"][key]["ts"] = time.time() - 30 * 24 * 3600
    kit.script([b'{"data": 7}'])
    # The legacy catch only surrounded transport. Invalid provider data must
    # not become a successful response containing stale search candidates.
    with pytest.raises(TypeError):
        kit.service.search_subjects_by_tag("query", ["tag"])
    assert len(kit.calls) == 1
    assert kit.cache.get_any("search_by_tag", key) == {"data": [{"id": 99}]}


# ---------------------------------------------------------------- independence


def test_metadata_domain_imports_and_runs_without_legacy_core(tmp_path: Path) -> None:
    script = """
import sys
from pathlib import Path

from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.metadata import BangumiMetadataService
from ab_monitor.repositories.state import StateRepository

repository = StateRepository(Path(sys.argv[1]) / "state.db")
repository.initialize()
cache = SqliteCacheAdapter(repository)


class Network:
    @property
    def timeout_seconds(self):
        return 12.0

    def open(self, request, *, purpose, timeout):
        assert purpose == "bangumi"
        return Response()


class Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self, size=-1):
        return b'{"id": 19, "name": "hui"}'


class Configuration:
    api_base = "https://api.bgm.tv"
    retries = 1
    retry_delay_seconds = 0.01
    cache_ttl_seconds = 21600
    fetch_episode_detail = True


class Execution:
    def checkpoint(self):
        pass

    def wait(self, seconds):
        pass

    def commit(self, callback):
        callback()


service = BangumiMetadataService(cache=cache, configuration=Configuration(), network=Network(), execution=Execution())
assert service.subject(19) == {"id": 19, "name": "hui"}
assert service.search_subject("   ") is None
assert service.search_subjects_by_tag("x", []) is None
entry = repository.get_cache_entry("subjects", "19")
assert entry and entry.get("value") == {"id": 19, "name": "hui"}
assert cache.get("subjects", "19", 60) == {"id": 19, "name": "hui"}
assert "ab_bangumi_monitor" not in sys.modules
assert "ab_monitor_legacy_core" not in sys.modules
print("INDEPENDENT_OK")
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        cwd=str(tmp_path),
        env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    assert "INDEPENDENT_OK" in result.stdout


# ------------------------------------------------------------ cache behaviour


def test_cache_hit_serves_without_network() -> None:
    kit = ServiceKit()
    kit.script([b'{"data": [{"id": 1}]}'])
    first = kit.service.search_subject("hit")
    second = kit.service.search_subject("hit")
    assert first == second == {"data": [{"id": 1}]}
    assert len(kit.calls) == 1


def test_force_refresh_bypasses_read_but_still_writes() -> None:
    kit = ServiceKit()
    kit.script([b'{"id": 9, "v": 1}', b'{"id": 9, "v": 2}'])
    assert kit.service.subject(9) == {"id": 9, "v": 1}
    assert kit.service.subject(9, force_refresh=True) == {"id": 9, "v": 2}
    assert len(kit.calls) == 2
    assert kit.cache.get_any("subjects", "9") == {"id": 9, "v": 2}


def test_expired_subject_concurrent_callers_single_flight_refresh() -> None:
    kit = ServiceKit()
    kit.cache.set("subjects", "5", {"id": 5, "name": "old"})
    kit.cache.data["subjects"]["5"]["ts"] = time.time() - 30 * 24 * 3600
    gate = threading.Event()
    kit.script([b'{"id": 5, "name": "new"}'], gate=gate)

    results: list[Any] = []

    def reader() -> None:
        results.append(kit.service.subject(5))

    threads = [threading.Thread(target=reader) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [{"id": 5, "name": "old"}] * 5
    assert len(kit.calls) == 0, "stale read must not block on network"
    gate.set()
    assert wait_until(lambda: not kit.swr_inflight("subjects:5"))
    assert wait_until(lambda: kit.cache.get("subjects", "5", 60) == {"id": 5, "name": "new"})
    assert len(kit.calls) == 1, "concurrent stale readers must trigger exactly one refresh"


def test_swr_failure_backoff_window_via_clock() -> None:
    clock = FakeClock()
    kit = ServiceKit(retries=1, clock=clock)
    kit.cache.set("subjects", "6", {"id": 6, "name": "old"})
    kit.cache.data["subjects"]["6"]["ts"] = time.time() - 30 * 24 * 3600
    kit.script([TimeoutError("slow"), TimeoutError("slow")])
    assert kit.service.subject(6) == {"id": 6, "name": "old"}
    assert wait_until(lambda: not kit.swr_inflight("subjects:6"))
    assert kit.service._swr_failed_at.get("subjects:6") is not None
    assert len(kit.calls) == 1

    kit.cache.data["subjects"]["6"]["ts"] = time.time() - 30 * 24 * 3600
    clock.advance(59.0)
    assert kit.service.subject(6) == {"id": 6, "name": "old"}
    assert len(kit.calls) == 1, "inside the 60s failure backoff no new refresh"

    kit.cache.data["subjects"]["6"]["ts"] = time.time() - 30 * 24 * 3600
    clock.advance(2.0)
    assert kit.service.subject(6) == {"id": 6, "name": "old"}
    assert wait_until(lambda: len(kit.calls) == 2)


def test_first_swr_refresh_is_allowed_at_clock_origin() -> None:
    clock = FakeClock()
    clock.advance(-1000.0)
    kit = ServiceKit(clock=clock)
    kit.cache.set("subjects", "6", {"id": 6, "name": "old"})
    kit.cache.data["subjects"]["6"]["ts"] = time.time() - 30 * 24 * 3600
    kit.script([b'{"id": 6, "name": "new"}'])
    assert kit.service.subject(6) == {"id": 6, "name": "old"}
    assert wait_until(lambda: kit.cache.get("subjects", "6", 60) == {"id": 6, "name": "new"})
    assert len(kit.calls) == 1


def test_cancelled_swr_exits_without_unhandled_thread_error(monkeypatch: pytest.MonkeyPatch) -> None:
    kit = ServiceKit()
    kit.cache.set("subjects", "8", {"id": 8, "name": "old"})
    kit.cache.data["subjects"]["8"]["ts"] = time.time() - 30 * 24 * 3600
    gate = threading.Event()
    entered = threading.Event()
    errors: list[BaseException] = []
    monkeypatch.setattr(threading, "excepthook", lambda args: errors.append(args.exc_value))

    class CancelResponse:
        def __enter__(self) -> CancelResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            pass

        def read(self, size: int = -1) -> bytes:
            entered.set()
            assert gate.wait(5)
            return b'{"id": 8, "name": "new"}'

    class Network:
        timeout_seconds = 1.0

        def open(self, request: Any, *, purpose: str, timeout: float) -> CancelResponse:
            return CancelResponse()

    kit.service.network = Network()
    assert kit.service.subject(8) == {"id": 8, "name": "old"}
    assert entered.wait(5)
    workers = [thread for thread in threading.enumerate() if thread.name == "bgm-swr-subjects:8"]
    assert len(workers) == 1
    kit.execution.cancelled = True
    gate.set()
    workers[0].join(5)
    assert not workers[0].is_alive()
    assert errors == []
    assert kit.cache.get_any("subjects", "8") == {"id": 8, "name": "old"}
    assert "subjects:8" not in kit.service._swr_failed_at


def test_history_cache_rows_read_across_migration_and_namespaces_isolated(tmp_path: Path) -> None:
    from ab_monitor.integrations.legacy import SqliteCacheAdapter

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.set_cache("subjects", "7", {"id": 7, "name": "history"})
    repository.set_cache("mikan_calendar", "home", {"keep": True})
    cache = SqliteCacheAdapter(repository)
    kit = ServiceKit()
    kit.service.cache = cache  # type: ignore[assignment]
    assert kit.service.subject(7) == {"id": 7, "name": "history"}
    assert kit.calls == [], "fresh history row must be a cache hit"
    assert repository.get_cache_entry("mikan_calendar", "home") is not None
    assert repository.get_cache_entry("mikan_calendar", "home",)["value"] == {"keep": True}


# ------------------------------------------------------------ execution scope


def test_cancellation_during_response_read_stops_retry_and_cache_write() -> None:
    kit = ServiceKit(retries=3)

    class GatedResponse:
        def __init__(self, gate: threading.Event) -> None:
            self.gate = gate

        def __enter__(self) -> GatedResponse:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def read(self, size: int = -1) -> bytes:
            self.gate.wait(5)
            return b'{"data": []}'

    read_gate = threading.Event()
    network_calls: list[int] = []

    class GatedNetwork(KitNetwork):
        def open(self, request: Any, *, purpose: str, timeout: float) -> Any:
            network_calls.append(1)
            return GatedResponse(read_gate)

    kit.network = GatedNetwork()
    kit.service.network = kit.network
    outcome: list[Any] = []

    def reader() -> None:
        try:
            outcome.append(kit.service.search_subject("cancel-read"))
        except BaseException as exc:
            outcome.append(exc)

    thread = threading.Thread(target=reader)
    thread.start()
    assert wait_until(lambda: bool(network_calls))
    kit.execution.cancelled = True
    read_gate.set()
    thread.join()
    assert isinstance(outcome[0], InterruptedError)
    assert len(network_calls) == 1, "cancelled read must not retry"
    assert kit.cache.get_any("search", "cancel-read") is None, "cancelled fetch must not write cache"


def test_cancellation_during_retry_wait_stops_next_attempt() -> None:
    kit = ServiceKit(retries=3)

    class CancelDuringRetryWait(FakeExecution):
        def wait(self, seconds: float) -> None:
            self.cancelled = True
            super().wait(seconds)

    kit.execution = CancelDuringRetryWait()
    kit.service.execution = kit.execution
    kit.script([urllib.error.URLError("down")] * 3)
    with pytest.raises(InterruptedError):
        kit.service.search_subject("cancel-wait")
    assert len(kit.calls) == 1, "cancellation inside retry wait must prevent attempt 2"
    assert kit.execution.waits and kit.execution.waits[0] == pytest.approx(RETRY_DELAY_SECONDS)
    assert kit.cache.get_any("search", "cancel-wait") is None


def test_cancelled_swr_refresh_writes_nothing_and_records_no_backoff() -> None:
    kit = ServiceKit(retries=2)
    kit.cache.set("subjects", "8", {"id": 8, "name": "old"})
    kit.cache.data["subjects"]["8"]["ts"] = time.time() - 30 * 24 * 3600

    class CancelThenFail(ScriptedOpener):
        def open(self, request: Any, timeout: float = 0.0) -> Any:
            kit.execution.cancelled = True
            return super().open(request, timeout)

    kit.network.opener = CancelThenFail([TimeoutError("slow")], kit.calls)
    # 旧实现同样把取消原样抛给守护线程(threading excepthook 打印), 测试里收掉噪音。
    default_hook = threading.excepthook
    threading.excepthook = lambda args: None
    try:
        assert kit.service.subject(8) == {"id": 8, "name": "old"}
        assert wait_until(lambda: not kit.swr_inflight("subjects:8"))
    finally:
        threading.excepthook = default_hook
    assert kit.cache.get_any("subjects", "8") == {"id": 8, "name": "old"}, "cancelled refresh must not overwrite cache"
    assert kit.service._swr_failed_at.get("subjects:8") is None, "cancellation is not a failure"


def test_execution_context_is_per_call_not_sticky() -> None:
    """不同调用方的执行上下文互不串扰: contextvar 端口按调用解析。"""
    from contextvars import ContextVar

    active: ContextVar[Any] = ContextVar("active_check", default=None)

    class ContextExecution:
        def checkpoint(self) -> None:
            check = active.get()
            if check is not None:
                check()

        def wait(self, seconds: float) -> None:
            self.checkpoint()

        def commit(self, callback: Callable[[], None]) -> None:
            self.checkpoint()
            callback()

    kit = ServiceKit()
    kit.service.execution = ContextExecution()  # type: ignore[assignment]
    kit.script([b'{"data": [{"id": 1}]}', b'{"data": [{"id": 2}]}'])

    def deny() -> None:
        raise InterruptedError("caller A cancelled")

    token = active.set(deny)
    with pytest.raises(InterruptedError):
        kit.service.search_subject("a")
    active.reset(token)

    assert kit.service.search_subject("b") == {"data": [{"id": 1}]}

    cancelled_rows: list[int] = []
    served_rows: list[int] = []

    def run_caller(name: str, deny_call: bool) -> None:
        def check() -> None:
            if deny_call:
                cancelled_rows.append(name)
                raise InterruptedError("cancelled")

        token_inner = active.set(check)
        try:
            kit.service.search_subject(f"caller-{name}")
            served_rows.append(name)
        except InterruptedError:
            pass
        finally:
            active.reset(token_inner)

    thread_a = threading.Thread(target=run_caller, args=("A", True))
    thread_b = threading.Thread(target=run_caller, args=("B", False))
    thread_a.start()
    thread_b.start()
    thread_a.join()
    thread_b.join()
    assert cancelled_rows == ["A"]
    assert served_rows == ["B"]


def test_wait_records_incremental_backoff_delays() -> None:
    kit = ServiceKit(retries=3)
    error = urllib.error.URLError("down")
    kit.script([error, error, error])
    with pytest.raises(urllib.error.URLError):
        kit.service.search_subject("backoff")
    assert kit.execution.waits == pytest.approx([RETRY_DELAY_SECONDS, RETRY_DELAY_SECONDS * 2])

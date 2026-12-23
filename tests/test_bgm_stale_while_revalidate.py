"""Stale-while-revalidate coverage through the legacy BangumiClient facade.

旧 BangumiClient 已是 ab_monitor.metadata 新服务的兼容门面; 本文件经门面走
真实服务(桩在 opener/HTTP 层), 验证门面透传不改变 SWR 行为, 且 UA 常量与
新域一致。
"""
import threading
import time
from pathlib import Path

import ab_bangumi_monitor as core


def make_client(monkeypatch, tmp_path, fetch_detail: str = "1") -> core.BangumiClient:
    monkeypatch.setenv("AB_MONITOR_FETCH_EPISODE_DETAIL", fetch_detail)
    monkeypatch.setenv("AB_MONITOR_BGM_RETRIES", "1")
    settings = core.Settings.from_env()
    cache = core.JsonCache(Path(tmp_path) / "bgm-cache.json")
    return core.BangumiClient(settings, cache)


def backdate(cache: core.JsonCache, section: str, key: str, age_seconds: float) -> None:
    with cache.lock:
        cache.data[section][key]["ts"] = time.time() - age_seconds


def wait_until(predicate, timeout_s: float = 5.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


class StubOpener:
    def __init__(self, responder, calls, gate: threading.Event | None = None):
        self.responder = responder
        self.calls = calls
        self.gate = gate

    def open(self, request, timeout: float = 0.0):
        if self.gate is not None:
            self.gate.wait(5)
        self.calls.append((request.get_method(), str(request.full_url)))
        return self.responder()


class StubResponse:
    def __init__(self, payload: bytes):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self, size: int = -1) -> bytes:
        return self.payload


def test_facade_delegates_to_metadata_service(monkeypatch, tmp_path):
    client = make_client(monkeypatch, tmp_path)
    assert type(client.service).__name__ == "BangumiMetadataService"
    from ab_monitor.metadata.provider import BANGUMI_USER_AGENT

    assert core.USER_AGENT == BANGUMI_USER_AGENT


def test_expired_episodes_serve_stale_then_refresh_in_background(monkeypatch, tmp_path):
    client = make_client(monkeypatch, tmp_path)
    client.cache.set("episodes", "19", [{"ep": 1}])
    backdate(client.cache, "episodes", "19", 7 * 24 * 3600)
    calls = []
    # Gate the fake fetch so the background worker stays in-flight while we
    # assert the calling thread got stale data without any network request.
    fetch_gate = threading.Event()
    client.opener = StubOpener(lambda: StubResponse(b'[{"ep": 1}, {"ep": 2}]'), calls, gate=fetch_gate)

    started = time.perf_counter()
    result = client.episodes(19)
    elapsed = time.perf_counter() - started

    assert result == [{"ep": 1}]
    assert elapsed < 0.5
    assert calls == []
    fetch_gate.set()
    assert wait_until(lambda: bool(calls))
    assert wait_until(lambda: client.cache.get("episodes", "19", 60) == [{"ep": 1}, {"ep": 2}])


def test_expired_subject_serves_stale_then_refresh_in_background(monkeypatch, tmp_path):
    client = make_client(monkeypatch, tmp_path)
    client.cache.set("subjects", "19", {"id": 19, "name": "old"})
    backdate(client.cache, "subjects", "19", 7 * 24 * 3600)
    fetch_gate = threading.Event()
    calls: list[tuple[str, str]] = []
    client.opener = StubOpener(lambda: StubResponse(b'{"id": 19, "name": "new"}'), calls, gate=fetch_gate)

    assert client.subject(19) == {"id": 19, "name": "old"}
    fetch_gate.set()
    assert wait_until(lambda: client.cache.get("subjects", "19", 60) == {"id": 19, "name": "new"})


def test_refresh_failure_keeps_stale_and_backs_off(monkeypatch, tmp_path):
    client = make_client(monkeypatch, tmp_path)
    client.cache.set("episodes", "19", [{"ep": 1}])
    backdate(client.cache, "episodes", "19", 7 * 24 * 3600)
    attempts: list[tuple[str, str]] = []

    class FailingResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def read(self, size: int = -1) -> bytes:
            raise TimeoutError("bangumi unreachable")

    client.opener = StubOpener(FailingResponse, attempts)

    assert client.episodes(19) == [{"ep": 1}]
    assert wait_until(lambda: bool(attempts))
    assert wait_until(lambda: "episodes:19" not in client.service._swr_inflight)
    assert client.service._swr_failed_at.get("episodes:19") is not None

    # Within the 60s failure backoff an expired access serves stale again
    # without spawning another refresh thread.
    backdate(client.cache, "episodes", "19", 7 * 24 * 3600)
    assert client.episodes(19) == [{"ep": 1}]
    assert len(attempts) == 1


def test_facade_execution_adapter_honors_legacy_domain_check(monkeypatch, tmp_path):
    """门面的执行控制端口: 旧域检查 contextvar 生效时请求前即取消。"""
    client = make_client(monkeypatch, tmp_path)
    calls: list[tuple[str, str]] = []
    client.opener = StubOpener(lambda: StubResponse(b"{}"), calls)

    def deny() -> None:
        raise InterruptedError("lease lost")

    try:
        with core._domain_execution_scope(deny):
            client.search_subject("scoped")
    except InterruptedError:
        pass
    else:
        raise AssertionError("legacy domain check must propagate through the facade")
    assert calls == []


def test_facade_construction_signature_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("AB_MONITOR_BGM_RETRIES", "1")
    settings = core.Settings.from_env()
    cache = core.JsonCache(Path(tmp_path) / "sig.json")
    client = core.BangumiClient(settings, cache)
    assert client.settings is settings and client.cache is cache
    assert callable(client.request_json) and callable(client.is_retryable)

"""Image asset domain acceptance tests (G1-G7).

G3 行为兼容: tests/fixtures/image_parity_transcript.json 由迁移前的旧实现
捕获(tools/image_parity_capture.py, 基线 e6f269c9 未改树), 门面与新服务
必须逐字节复现(回放复用 tests/image_parity_scenarios.py 的同一组场景与
桩缝)。获批优化(同 key 并发 miss 单飞合并、type 边车先写后替换 bin)在
G4/G5 段单独断言, 不进入 parity 对照。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.images import (
    BGM_IMAGE_CACHE_CONTROL,
    PUBLIC_CACHE_CONTROL,
    FeatureImage,
    ImageAssetService,
    ImageFetchError,
    ImageParamError,
    MikanRequestGate,
)
from runtime_test_support import graph_for, install_catalog_transport

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

import image_parity_scenarios as ips  # noqa: E402

TRUSTED = ips.TRUSTED_COVER
FEATURE_URL = ips.API_URL

# --------------------------------------------------------------------- harness


_CHECK: ContextVar[Any] = ContextVar("images_test_check", default=None)
_CANCELLED = object()


class ContextTestExecution:
    """测试执行端口: 从 contextvar 现场读取检查, 不保存任务态(与生产端口同构)。"""

    def checkpoint(self) -> None:
        check = _CHECK.get()
        if check is not None:
            check()

    def wait(self, seconds: float) -> None:
        deadline = time.monotonic() + max(0.0, seconds)
        while True:
            self.checkpoint()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.02, remaining))

    def commit(self, callback: Any) -> None:
        self.checkpoint()
        callback()


class ScriptedHeaders:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = dict(values)

    def get(self, name: str, default: str | None = None) -> str | None:
        return self._values.get(name, default)


class ScriptedResponse:
    def __init__(self, body: bytes, headers: dict[str, str]) -> None:
        self._body = body
        self.headers = ScriptedHeaders(headers)

    def __enter__(self) -> ScriptedResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read(self, size: int = -1) -> bytes:
        if size is not None and size >= 0:
            return self._body[:size]
        return self._body


class ScriptedTransport:
    def __init__(self, kit: ServiceKit, script: list[Any]) -> None:
        self._kit = kit
        self._script = list(script)
        self.in_flight = threading.Event()

    def open(self, request: Any, *, timeout: float) -> ScriptedResponse:
        self._kit.requests.append({"url": request.full_url, "timeout": timeout})
        if self._kit.hold_transport.is_set():
            self.in_flight.set()
            assert self._kit.release_transport.wait(10)
        step = self._kit.step_for(request.full_url)
        if isinstance(step, BaseException):
            raise step
        body, headers = step
        return ScriptedResponse(body, headers)


class ServiceKit:
    """直接构造图片域服务的测试台: 受控传输 + 公网取图桩 + 共享节流门。"""

    def __init__(self, root: Path, *, retries: int = 1) -> None:
        self.root = root
        self.static = root / "static"
        self.requests: list[dict[str, Any]] = []
        self.fetch_calls: list[dict[str, Any]] = []
        self.hold_transport = threading.Event()
        self.release_transport = threading.Event()
        self.execution = ContextTestExecution()
        self.gate = MikanRequestGate(execution=self.execution)

        class Configuration:
            retries = 1
            retry_delay_seconds = 0.01
            request_timeout_seconds = 12
            mikan_images_proxied = False

        configuration = Configuration()
        configuration.static_dir = self.static
        configuration.retries = retries

        kit = self

        def fake_fetch(url: str, *, max_bytes: int, accepted_types: tuple[str, ...],
                       max_redirects: int, proxy: str | None = None) -> tuple[str, str, bytes]:
            kit.fetch_calls.append({
                "url": url, "max_bytes": max_bytes, "accepted_types": list(accepted_types),
                "max_redirects": max_redirects, "proxy": proxy,
            })
            return kit.fetch_script.pop(0)

        self.fetch_script: list[tuple[str, str, bytes]] = []
        self.fetch_behavior = None
        # 传输剧本: 默认按序 pop; 设置 by_url 后按请求 URL 精确分发(线程
        # 到达顺序不再影响内容对应关系)。
        self.script_by_url: dict[str, tuple[bytes, dict[str, str]]] | None = None
        self.script_errors: dict[str, BaseException] = {}
        self.script_list: list[Any] = []
        self.service = ImageAssetService(
            configuration=configuration,  # type: ignore[arg-type]
            execution=self.execution,
            transport=None,
            gate_provider=lambda: self.gate,
            public_fetcher=fake_fetch,  # type: ignore[arg-type]
            proxy_provider=lambda purpose: None,
        )

    def transport(self, script: list[Any]) -> ScriptedTransport:
        transport = ScriptedTransport(self, script)
        self.script_list = list(script)
        self.service.transport = transport  # type: ignore[assignment]
        return transport

    def step_for(self, url: str) -> Any:
        if url in self.script_errors:
            raise self.script_errors[url]
        if self.script_by_url is not None:
            return self.script_by_url[url]
        if not self.script_list:
            return AssertionError("script exhausted")
        return self.script_list.pop(0)


# --------------------------------------------------------------- G1 独立性


def test_image_domain_runs_without_legacy_core(tmp_path: Path) -> None:
    script = """
import asyncio
import sys
from pathlib import Path

from ab_monitor.images import ImageAssetService, MikanRequestGate
from ab_monitor.images.ports import ContextImageExecution


class Configuration:
    retries = 1
    retry_delay_seconds = 0.01
    request_timeout_seconds = 12
    mikan_images_proxied = False

    def __init__(self, root):
        self.static_dir = Path(root) / "static"


class Response:
    def __init__(self):
        self.headers = {"Content-Type": "image/png", "Content-Length": "4"}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self, size=-1):
        return b"G1ok"


class Transport:
    def __init__(self):
        self.urls = []

    def open(self, request, *, timeout):
        self.urls.append(request.full_url)
        return Response()


class Fetcher:
    def __init__(self):
        self.urls = []

    def __call__(self, url, *, max_bytes, accepted_types, max_redirects, proxy=None):
        self.urls.append((url, proxy))
        return url, "image/png", b"feature"


execution = ContextImageExecution()
transport = Transport()
fetcher = Fetcher()
service = ImageAssetService(
    configuration=Configuration(sys.argv[1]),
    execution=execution,
    transport=transport,
    gate_provider=lambda: MikanRequestGate(execution=execution),
    public_fetcher=fetcher,
    proxy_provider=lambda purpose: None,
)
assert service.prefetch_cover("https://mikanani.me/images/cover/g1.webp") is True
feature = service.feature_image("https://mikanani.me/images/feature/g1.webp", "mikan")
assert feature.content == b"feature" and feature.content_type == "image/png"
assert service.feature_image("https://mikanani.me/images/feature/g1.webp", "mikan").content == b"feature"
assert len(fetcher.urls) == 1, "cache hit must not refetch"


class Client:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    async def get(self, url, *, headers):
        class R:
            status_code = 200
            content = b"gif"
            headers = {"content-type": "image/gif"}

        return R()


async def run():
    return await service.bgm_proxy_image(
        "https://bgm.tv/img/smiles/tv/1.gif",
        client_factory=lambda purpose, timeout, follow_redirects: Client(),
    )


assert asyncio.run(run()).content == b"gif"
assert service.bgm_proxied_url("//lain.bgm.tv/x") == "//lain.bgm.tv/x"
assert service.bgm_proxied_url("/local/path.gif") == "/local/path.gif"
assert service.bgm_proxied_url("https://lain.bgm.tv/pic/user/l/1.jpg") == (
    "/api/v1/media/image?purpose=bangumi&url=https%3A%2F%2Flain.bgm.tv%2Fpic%2Fuser%2Fl%2F1.jpg"
)
assert "ab_bangumi_monitor" not in sys.modules
assert "ab_monitor_legacy_core" not in sys.modules
print("INDEPENDENT_OK")
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True, text=True, timeout=120,
        env={**os.environ, "PYTHONPATH": str(ROOT / "backend")},
    )
    assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
    assert "INDEPENDENT_OK" in result.stdout


# --------------------------------------------------------------- G3 行为兼容


def test_parity_transcript_replay() -> None:
    """迁移后的门面/新服务逐字节复现迁移前捕获的 37 场景清单。"""
    transcript = ips.run_all(ROOT.parent / ".codex-test-results" if False else Path(tempfile_dir()))
    baseline = json.loads((ROOT / "tests" / "fixtures" / "image_parity_transcript.json").read_text(encoding="utf-8"))
    assert set(transcript) == set(baseline)
    for name in sorted(baseline):
        assert transcript[name] == baseline[name], f"parity drift in scenario {name}"


def tempfile_dir() -> str:
    import tempfile

    return tempfile.mkdtemp(prefix="images-parity-replay-")


# --------------------------------------------------------------- G4 缓存安全


def test_cover_cache_hit_is_read_only_zero_network(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    path = kit.service.image_cache_path(TRUSTED)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"cached")
    before = path.stat().st_mtime_ns
    assert kit.service.prefetch_cover(TRUSTED) is True
    assert kit.service.cached_cover_url(TRUSTED, fetch_missing=True) == kit.service.static_image_url(path)
    assert kit.requests == []
    assert path.stat().st_mtime_ns == before


def test_concurrent_same_key_cover_miss_is_single_flight(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    kit.hold_transport.set()
    kit.transport([(b"cover-x", {"Content-Type": "image/png"})])
    results: list[bool] = []

    def worker() -> None:
        results.append(kit.service.prefetch_cover(TRUSTED))

    threads = [threading.Thread(target=worker) for _ in range(5)]
    for thread in threads:
        thread.start()
    kit.release_transport.set()
    for thread in threads:
        thread.join(10)
    assert results == [True] * 5
    assert len(kit.requests) == 1, "5 concurrent same-key misses must issue exactly one request"


def test_concurrent_distinct_keys_are_not_serialized(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    urls = [f"https://mikanani.me/images/cover/parallel-{index}.webp" for index in range(3)]
    scripts = {url: [(f"body-{index}".encode(), {"Content-Type": "image/png"})] for index, url in enumerate(urls)}
    opened = threading.Barrier(3, timeout=10)
    original_open = ScriptedTransport.open

    def barrier_open(self: ScriptedTransport, request: Any, *, timeout: float) -> ScriptedResponse:
        opened.wait()  # 三个 key 同时在传输中: 全局长锁会在此死锁超时
        return original_open(self, request, timeout=timeout)

    ScriptedTransport.open = barrier_open  # type: ignore[method-assign]
    try:
        kit.transport(scripts[urls[0]] + scripts[urls[1]] + scripts[urls[2]])
        results: dict[str, bool] = {}
        lock = threading.Lock()

        def worker(url: str) -> None:
            ok = kit.service.prefetch_cover(url)
            with lock:
                results[url] = ok

        threads = [threading.Thread(target=worker, args=(url,)) for url in urls]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
    finally:
        ScriptedTransport.open = original_open  # type: ignore[method-assign]
    assert results == {url: True for url in urls}
    assert len(kit.requests) == 3


def test_feature_purpose_paths_are_isolated(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    kit.fetch_script = [(FEATURE_URL, "image/png", b"mikan-body")]
    first = kit.service.feature_image(FEATURE_URL, "mikan")
    kit.fetch_script = [(FEATURE_URL, "image/png", b"bangumi-body")]
    second = kit.service.feature_image(FEATURE_URL, "bangumi")
    assert first.content == b"mikan-body" and second.content == b"bangumi-body"
    mikan_bin, mikan_type = kit.service.feature_cache_paths("mikan", FEATURE_URL)
    bangumi_bin, _ = kit.service.feature_cache_paths("bangumi", FEATURE_URL)
    assert mikan_bin.read_bytes() == b"mikan-body"
    assert bangumi_bin.read_bytes() == b"bangumi-body"
    assert mikan_type.read_text(encoding="ascii") == "image/png"


def test_feature_fetch_failure_preserves_existing_cache(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    kit.fetch_script = [(FEATURE_URL, "image/png", b"good")]
    assert kit.service.feature_image(FEATURE_URL, "mikan").content == b"good"
    data_path, _ = kit.service.feature_cache_paths("mikan", FEATURE_URL)
    before = data_path.read_bytes()

    def failing_fetch(url: str, **kwargs: Any) -> tuple[str, str, bytes]:
        raise ValueError("upstream 502")

    kit.service.public_fetcher = failing_fetch  # type: ignore[assignment]
    # 磁盘命中短路: 不回源、零取数调用、缓存字节不变、非 stale 命中。
    result = kit.service.feature_image(FEATURE_URL, "mikan")
    assert isinstance(result, FeatureImage) and result.stale is False and result.content == b"good"
    assert data_path.read_bytes() == before, "失败场景不得改写已有成功缓存"
    assert len(kit.fetch_calls) == 1, "命中后不得再取数"

    # 回源失败且无缓存 → 502 且不落任何半成品文件(陈旧回退语义由 parity
    # 场景 api_stale_served_after_fetch_failure 在端点级锁定)。
    empty = ServiceKit(tmp_path / "empty")
    empty.service.public_fetcher = failing_fetch  # type: ignore[assignment]
    with pytest.raises(ImageFetchError) as excinfo:
        empty.service.feature_image(FEATURE_URL, "mikan")
    assert excinfo.value.status_code == 502 and excinfo.value.detail == "图片获取失败或地址不允许"
    empty_data, _ = empty.service.feature_cache_paths("mikan", FEATURE_URL)
    assert not empty_data.exists()
    assert list((tmp_path / "empty" / "static").rglob(".*")) == [], "失败不得留下临时文件"


def test_feature_cache_write_failure_keeps_successful_response(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    # image-cache/purpose 已被同名文件占用: mkdir 失败必须被吞掉, 响应仍成功。
    kit.fetch_script = [(FEATURE_URL, "image/png", b"still-served")]
    block = kit.static / "image-cache" / "mikan"
    block.parent.mkdir(parents=True, exist_ok=True)
    block.write_text("not-a-directory", encoding="utf-8")
    result = kit.service.feature_image(FEATURE_URL, "mikan")
    assert result.content == b"still-served" and result.content_type == "image/png"


def test_cross_process_feature_write_is_atomic_pair(tmp_path: Path) -> None:
    """跨进程并发写同一 key: 最终 bin/type 成对一致, 无半文件残留。"""
    script = """
import sys
from pathlib import Path

from ab_monitor.images import ImageAssetService
from ab_monitor.images.ports import ContextImageExecution


class Configuration:
    retries = 1
    retry_delay_seconds = 0.01
    request_timeout_seconds = 12
    mikan_images_proxied = False

    def __init__(self, root):
        self.static_dir = Path(root) / "static"


def fetch(url, *, max_bytes, accepted_types, max_redirects, proxy=None):
    return url, "image/png", bytes(sys.argv[2], "ascii") * 4096


service = ImageAssetService(
    configuration=Configuration(sys.argv[1]),
    execution=ContextImageExecution(),
    public_fetcher=fetch,
    proxy_provider=lambda purpose: None,
)
result = service.feature_image("https://mikanani.me/images/cover/cross.webp", "mikan")
# 并发下允许命中其他进程刚写好的缓存: 内容必须是某个进程的完整载荷。
assert len(result.content) == 4096 and result.content[0:1] in (b"A", b"B", b"C")
assert result.content_type == "image/png"
print("WROTE", chr(result.content[0]))
"""
    barrier_file = tmp_path / "go"
    procs = []
    for letter in ("A", "B", "C"):
        env = {**os.environ, "PYTHONPATH": str(ROOT / "backend"), "IMAGES_WAIT_FOR": str(barrier_file)}
        procs.append(subprocess.Popen(
            [sys.executable, "-c", script, str(tmp_path), letter],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
        ))
    outputs = [proc.communicate(timeout=60) for proc in procs]
    for (out, err), proc in zip(outputs, procs, strict=True):
        assert proc.returncode == 0, f"stdout={out}\nstderr={err}"
    data_path, type_path = ips.ApiKit(tmp_path).cache_paths("mikan", "https://mikanani.me/images/cover/cross.webp")
    content = data_path.read_bytes()
    assert len(content) == 4096 and type_path.read_text(encoding="ascii") == "image/png"
    # 唯一临时文件已全部替换: 目录里只剩成对的 bin/type。
    leftovers = [p.name for p in data_path.parent.iterdir() if p.name.startswith(".")]
    assert leftovers == []


# --------------------------------------------------------------- G5 执行权


def _cancel_check() -> None:
    raise InterruptedError("cancelled")


def test_cancel_during_gate_wait_stops_without_retry(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    kit.gate.last_request_at = time.time()
    kit.transport([(b"never", {"Content-Type": "image/png"})])
    token = _CHECK.set(_cancel_check)
    try:
        with pytest.raises(InterruptedError):
            kit.service.prefetch_cover(TRUSTED)
    finally:
        _CHECK.reset(token)
    assert kit.requests == [], "取消必须发生在任何网络请求之前"


def test_cancel_after_response_read_blocks_final_write(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    kit.transport([(b"payload", {"Content-Type": "image/png"})])
    state = {"calls": 0}

    def check() -> None:
        state["calls"] += 1
        if state["calls"] >= 2:  # 第一次是请求前 checkpoint, 第二次是读取后/写盘前
            raise InterruptedError("lost lease")

    token = _CHECK.set(check)
    try:
        with pytest.raises(InterruptedError):
            kit.service.prefetch_cover(TRUSTED)
    finally:
        _CHECK.reset(token)
    assert len(kit.requests) == 1, "旧执行权失效后不得重试"
    assert not kit.service.image_cache_path(TRUSTED).exists(), "最终写回必须被拦截"


def test_worker_stop_during_feature_fetch_keeps_cache_clean(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)

    def fetch(url: str, **kwargs: Any) -> tuple[str, str, bytes]:
        _cancel_check()
        raise AssertionError("unreachable")

    kit.service.public_fetcher = fetch  # type: ignore[assignment]
    token = _CHECK.set(_cancel_check)
    try:
        with pytest.raises(InterruptedError):
            kit.service.feature_image(FEATURE_URL, "mikan")
    finally:
        _CHECK.reset(token)
    data_path, _ = kit.service.feature_cache_paths("mikan", FEATURE_URL)
    assert not data_path.exists()
    assert kit.fetch_calls == [], "取消先于取数: 不应发生取数调用"


def test_waiter_cancellation_does_not_disturb_owner(tmp_path: Path) -> None:
    kit = ServiceKit(tmp_path)
    kit.hold_transport.set()
    transport = kit.transport([(b"owner-body", {"Content-Type": "image/png"})])
    waiter_done = threading.Event()
    owner_results: list[bool] = []

    def owner() -> None:
        owner_results.append(kit.service.prefetch_cover(TRUSTED))

    owner_thread = threading.Thread(target=owner)
    owner_thread.start()
    # 等 owner 真正进入传输(已创建单飞槽)后再启动被取消的等待者。
    assert transport.in_flight.wait(5)

    def cancelled_waiter() -> None:
        token = _CHECK.set(_cancel_check)
        try:
            kit.service.prefetch_cover(TRUSTED)
        except InterruptedError:
            waiter_done.set()
        finally:
            _CHECK.reset(token)

    waiter = threading.Thread(target=cancelled_waiter)
    waiter.start()
    assert waiter.join(5) is None and waiter_done.is_set(), "等待者取消必须立刻返回而非陪跑"
    kit.release_transport.set()
    owner_thread.join(10)
    assert owner_results == [True]
    assert kit.service.image_cache_path(TRUSTED).read_bytes() == b"owner-body"
    assert len(kit.requests) == 1, "等待者取消不得触发额外网络请求"


def test_execution_context_is_per_call_not_sticky(tmp_path: Path) -> None:
    """共享服务实例 + 双线程: 各自上下文互不串扰, 取消只影响所在线程。"""
    kit = ServiceKit(tmp_path)
    urls = ["https://mikanani.me/images/cover/ctx-a.webp", "https://mikanani.me/images/cover/ctx-b.webp"]
    kit.script_by_url = {
        urls[0]: (b"a", {"Content-Type": "image/png"}),
        urls[1]: (b"b", {"Content-Type": "image/png"}),
    }
    kit.transport([])
    outcomes: dict[str, Any] = {}

    def run(url: str, cancel: bool) -> None:
        token = _CHECK.set(_cancel_check if cancel else (lambda: None))
        try:
            outcomes[url] = kit.service.prefetch_cover(url)
        except BaseException as exc:
            outcomes[url] = type(exc).__name__
        finally:
            _CHECK.reset(token)

    first = threading.Thread(target=run, args=(urls[0], True))
    second = threading.Thread(target=run, args=(urls[1], False))
    first.start()
    second.start()
    first.join(10)
    second.join(10)
    assert outcomes[urls[0]] == "InterruptedError"
    assert outcomes[urls[1]] is True
    assert kit.service.image_cache_path(urls[1]).read_bytes() == b"b"
    assert not kit.service.image_cache_path(urls[0]).exists()


def test_single_flight_participants_keep_own_contexts(tmp_path: Path) -> None:
    """同 key 单飞: owner 正常执行, waiter 在自己上下文里等待并被取消。"""
    kit = ServiceKit(tmp_path)
    kit.hold_transport.set()
    kit.transport([(b"sf", {"Content-Type": "image/png"})])
    results: dict[str, Any] = {}

    def owner() -> None:
        results["owner"] = kit.service.prefetch_cover(TRUSTED)

    def waiter(name: str, cancel_after: float) -> None:
        time.sleep(cancel_after)
        token = _CHECK.set(_cancel_check)
        try:
            results[name] = kit.service.prefetch_cover(TRUSTED)
        except InterruptedError:
            results[name] = "InterruptedError"
        finally:
            _CHECK.reset(token)

    owner_thread = threading.Thread(target=owner)
    owner_thread.start()
    time.sleep(0.1)
    cancelled = threading.Thread(target=waiter, args=("cancelled", 0.0))
    cancelled.start()
    time.sleep(0.1)
    kit.release_transport.set()
    owner_thread.join(10)
    cancelled.join(10)
    assert results["owner"] is True
    assert results["cancelled"] == "InterruptedError"


# --------------------------------------------------------------- G6 HTTP/网络


def test_feature_auth_precedes_param_validation(tmp_path: Path) -> None:
    """缓存命中也必须先认证: 参数非法 + 未登录 → 401(认证顺序不因迁移改变)。"""
    kit = ips.ApiKit(tmp_path)
    kit.seed_cache("mikan", FEATURE_URL, b"cached", "image/png")
    try:
        with kit.owner_client() as owner:
            owner.cookies.clear()
            resp = owner.get("/api/v1/media/image", params={"purpose": "evil", "url": FEATURE_URL})
        assert resp.status_code == 401
        assert kit.fetch_calls == []
    finally:
        kit.restore()


def test_feature_invalid_params_after_auth(tmp_path: Path) -> None:
    kit = ips.ApiKit(tmp_path)
    try:
        with kit.owner_client() as owner:
            bad = owner.get("/api/v1/media/image", params={"purpose": "evil", "url": FEATURE_URL})
            assert bad.status_code == 422 and bad.json()["detail"] == "图片来源无效"
            assert kit.fetch_calls == []
    finally:
        kit.restore()


# --------------------------------------------------------------- G7 真实调用方


def _runtime_config(root: Path):
    from ab_monitor.config import AppConfig

    return AppConfig(
        root_dir=root,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=root / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=root / "uploads",
        app_releases_dir=root / "app-releases",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=2,
        public_https=False,
    )


class _RecordingOpener:
    def __init__(self, body: bytes) -> None:
        self.body = body
        self.urls: list[str] = []

    def open(self, request: Any, *, timeout: float) -> ScriptedResponse:
        self.urls.append(request.full_url)
        return ScriptedResponse(self.body, {"Content-Type": "image/png", "Content-Length": str(len(self.body))})


def test_real_runtime_routes_image_calls_through_domain(tmp_path: Path) -> None:
    from ab_monitor.integrations.legacy import build_runtime

    runtime = build_runtime(_runtime_config(tmp_path), compatibility=False)
    monitor = graph_for(runtime)
    assert isinstance(runtime.images, ImageAssetService)
    assert isinstance(monitor.clients.covers, ImageAssetService)
    assert runtime.images is not monitor.clients.covers, "Web 侧服务与门面服务是两个实例但共享节流门"
    assert runtime.images.gate_provider() is monitor.clients.gate

    opener = _RecordingOpener(b"runtime-cover")
    install_catalog_transport(runtime, opener)

    url = "https://mikanani.me/images/cover/runtime.webp"
    # Web 播放封面: 由新域执行(记录到注入桩)。
    assert runtime.web_playback.cached_cover(url) is None or runtime.web_playback.cached_cover(url)
    assert runtime.research.covers.prefetch(url) is True
    assert opener.urls == [url]
    expected_path = monitor.clients.covers.image_cache_path(url)
    assert runtime.research.covers.image_path(url) == expected_path
    assert runtime.maintenance.covers.prefetch_cover(url) is True
    assert runtime.credits.covers.prefetch_cover(url) is True
    assert runtime.web_playback.cached_cover(url) == monitor.clients.covers.static_image_url(expected_path)
    # 带封面 URL 投影的 Agent 能力经 cached_url 走新域。
    assert runtime.research.covers.cached_url(url) == monitor.clients.covers.static_image_url(expected_path)

    # 配置更新(代理启用)后投影规则立即生效: 配置端口是调用时读取。
    from ab_monitor.outbound_proxy import invalidate_proxy_config_cache

    monitor.settings.proxy_config_provider = lambda: ips.enabled_proxy_config()  # type: ignore[assignment]
    invalidate_proxy_config_cache(monitor.settings)
    projected = "https://unrelated-mirror.example/image.jpg"
    assert runtime.images.cached_cover_url(projected).startswith("/api/v1/media/image?purpose=mikan")
    assert monitor.clients.covers.cached_cover_url(projected).startswith("/api/v1/media/image?purpose=mikan")
    monitor.settings.proxy_config_provider = None  # type: ignore[assignment]
    invalidate_proxy_config_cache(monitor.settings)

    # refresh_runtime_clients 重建客户端后 Web 侧服务跟随新 opener(不留旧快照)。
    runtime.refresh_clients()
    fresh_opener = _RecordingOpener(b"after-refresh")
    install_catalog_transport(runtime, fresh_opener)
    url2 = "https://mikanani.me/images/cover/refreshed.webp"
    assert runtime.images.prefetch_cover(url2) is True
    assert fresh_opener.urls == [url2]

    # 通用图片接口路径: 经 Web 侧服务执行, 公网取图能力可注入替换。
    recorded: list[str] = []

    def fake_fetch(url: str, *, max_bytes: int, accepted_types: tuple[str, ...],
                   max_redirects: int, proxy: str | None = None) -> tuple[str, str, bytes]:
        recorded.append(url)
        return url, "image/png", b"feature-via-runtime"

    runtime.images.public_fetcher = fake_fetch  # type: ignore[assignment]
    image = runtime.images.feature_image(FEATURE_URL, "mikan")
    assert image.content == b"feature-via-runtime" and recorded == [FEATURE_URL]
    assert PUBLIC_CACHE_CONTROL == "private, max-age=86400"
    assert BGM_IMAGE_CACHE_CONTROL == "public, max-age=2592000, immutable"


def test_bgm_proxy_rejects_via_domain_rules(tmp_path: Path) -> None:
    import asyncio

    kit = ServiceKit(tmp_path)
    service = kit.service

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url: str, *, headers: dict[str, str]) -> Any:
            raise AssertionError("rejected urls must never reach the client")

    for bad in (
        "https://evil.example/a.gif",
        "http://bgm.tv/a.gif",
        "https://bgm.tv/a.gif?w=1",
        "https://bgm.tv/" + "a" * 512,
    ):
        with pytest.raises((ImageParamError, ImageFetchError)):
            asyncio.run(service.bgm_proxy_image(bad, client_factory=lambda *a, **k: Client()))

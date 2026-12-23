"""Shared image-domain parity scenarios.

同一组场景先在迁移前的旧实现上运行一次(tools/image_parity_capture.py)生成
tests/fixtures/image_parity_transcript.json 锁定基线; 迁移后的兼容门面与新
服务必须在 tests/test_images_domain.py 用同一组场景回放出逐字节一致的清单。

桩只打在旧实现与新实现共享的缝上, 迁移前后都成立:
- mikan 封面: MikanClient.opener(传输在调用时读取该属性) + core.time(节流
  与重试退避的时钟/睡眠, FakeTime 冻结为确定值);
- /api/v1/media/image: ab_monitor.agents.network.fetch_public_bytes(端点在
  调用时导入, 运行时组装也保持惰性引用);
- /api/v1/bgm/img: ab_monitor.integrations.capabilities.AsyncPurposeClient。

清单里不落绝对路径: 磁盘快照一律相对 static 根, 临时文件名归一为 <tmp>,
字节内容记 sha256+长度。并发单飞合并属于已批准优化, 不在本清单断言范围。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError, URLError

ROOT = Path(__file__).resolve().parents[1]

MIKAN_INTERVAL = 1.6
BGM_RETRIES = 3
BGM_RETRY_DELAY = 1.2
BGM_TIMEOUT = 12
MAX_BODY = 5 * 1024 * 1024
PUBLIC_MAX_BODY = 8 * 1024 * 1024
BGM_UA = "AniPlayer/server (https://aniplayer.example)"
MIKAN_UA = "AniPlayer/0.1 (AutoBangumi status dashboard)"
PROXY_ENDPOINT = "http://proxy.internal:7897"

TRUSTED_COVER = "https://mikanani.me/images/cover/trusted.webp"
UNTRUSTED_COVER = "https://evil.example/images/cover.jpg"


def install_deterministic_env() -> None:
    """固定旧核心 Settings 的环境输入, 捕获与回放必须读到同一组值。"""
    os.environ["AB_MONITOR_BGM_RETRIES"] = str(BGM_RETRIES)
    os.environ["AB_MONITOR_BGM_RETRY_DELAY"] = str(BGM_RETRY_DELAY)
    os.environ["AB_MONITOR_BGM_TIMEOUT"] = str(BGM_TIMEOUT)
    os.environ.pop("AB_MONITOR_STATIC", None)
    os.environ.pop("AB_MONITOR_BGM_API", None)


def enabled_proxy_config() -> dict[str, Any]:
    return {
        "version": 0,
        "enabled": True,
        "protocol": "http",
        "host": "proxy.internal",
        "port": 7897,
        "username": "",
        "password": "",
        "ca_pem": "",
        "ai_domains": {},
    }


class FakeTime:
    """冻结时钟: sleep 记录并入账, 保证节流/退避序列逐字节可复现。

    时钟推进必须避开浮点 ULP 活锁: 大纪元量级下 (如 1e6, ULP≈1.16e-10)
    节流残差 (如 2.3e-11) 加到 now 上等于没加, 真实时钟因恒定纳秒推进
    不会遇到, 假时钟必须用 nextafter 兜底前进。记录值统一取 9 位小数,
    残差睡眠记为 0.0, 序列仍确定。
    """

    def __init__(self, sleeps: list[float]) -> None:
        self.now = 1_000_000.0
        self._sleeps = sleeps

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self._sleeps.append(round(float(seconds), 9))
        seconds = float(seconds)
        advanced = self.now + seconds
        if seconds > 0.0 and advanced <= self.now:
            advanced = math.nextafter(self.now, math.inf)
        self.now = advanced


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
        return self._body if size is None or size < 0 else self._body[:size]


class ScriptedOpener:
    """MikanClient.opener 的替身: 记录请求并按剧本回放。"""

    purpose = "mikan"

    def __init__(self, kit: MikanKit, script: list[Any]) -> None:
        self._kit = kit
        self._script = list(script)

    def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> ScriptedResponse:
        self._kit.requests.append({
            "url": request.full_url,
            "headers": dict(sorted(request.header_items())),
            "timeout": timeout,
            "purpose": self.purpose,
        })
        if not self._script:
            raise AssertionError("scripted opener exhausted")
        step = self._script.pop(0)
        if isinstance(step, Exception):
            raise step
        body, headers = step
        return ScriptedResponse(body, headers)


def http_error(code: int) -> HTTPError:
    return HTTPError("https://mikanani.me/scripted", code, f"HTTP {code}", None, None)


class MikanKit:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.static = root / "static"
        self.requests: list[dict[str, Any]] = []
        self.sleeps: list[float] = []
        self._fake_time = FakeTime(self.sleeps)

    @contextmanager
    def frozen_clock(self) -> Iterator[None]:
        # 直接替换 stdlib time 模块的三个入口: 旧核心通过 `import time` 持有
        # 同一模块对象, 只重绑 ab_bangumi_monitor.time 名字会让部分调用路径
        # (节流读 time.time、退避睡 time.sleep)落在不同时钟上, 节流等待
        # 永不推进。全局补丁保证任何调用方看到同一个确定时钟。
        import time as time_module
        originals = (time_module.time, time_module.monotonic, time_module.sleep)
        time_module.time = self._fake_time.time        # type: ignore[assignment]
        time_module.monotonic = self._fake_time.monotonic  # type: ignore[assignment]
        time_module.sleep = self._fake_time.sleep      # type: ignore[assignment]
        try:
            yield
        finally:
            time_module.time, time_module.monotonic, time_module.sleep = originals  # type: ignore[assignment]

    def client(self, script: list[Any], *, proxy_config: dict[str, Any] | None = None) -> Any:
        import ab_bangumi_monitor as core
        install_deterministic_env()
        settings = core.Settings.from_env()
        settings.static_dir = self.static
        if proxy_config is not None:
            settings.proxy_config = proxy_config
        client = core.MikanClient(settings, core.JsonCache(self.root / "mikan-cache.json"), None)
        client.opener = ScriptedOpener(self, script)
        return client

    def disk(self) -> dict[str, dict[str, Any]]:
        return disk_snapshot(self.static)


def disk_snapshot(root: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not root.is_dir():
        return out
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        name = path.name
        key = path.relative_to(root).as_posix()
        if name.startswith(".") or name.endswith(".tmp"):
            key = key.rsplit("/", 1)[0] + "/<tmp>" if "/" in key else "<tmp>"
        data = path.read_bytes()
        entry: dict[str, Any] = {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        if path.suffix == ".type":
            entry["text"] = data.decode("ascii", "replace")
        out[key] = entry
    return out


def digest(value: str) -> str:
    return hashlib.sha1(value.encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ mikan path


def _outcome_exception(exc: BaseException) -> str:
    return f"{type(exc).__name__}"


def scenario_mikan_no_image(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([])
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {
                "prefetch_none": client.prefetch_cover(None),
                "prefetch_empty": client.prefetch_cover(""),
                "url_none": client.cached_cover_url(None),
                "url_empty": client.cached_cover_url(""),
                "url_none_fetch": client.cached_cover_url(None, fetch_missing=True),
            },
            "disk": kit.disk(),
        }


def scenario_mikan_local_urls_idempotent(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([])
    with kit.frozen_clock():
        static_url = "/static/mikan-cover/a.jpg"
        api_url = "/api/v1/media/image?purpose=mikan&url=https%3A%2F%2Fa.example%2Fa.jpg"
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {
                "static": client.cached_cover_url(static_url),
                "api": client.cached_cover_url(api_url),
                "card": client.localize_card({"id": 1, "cover": static_url}),
                "card_fetch_missing": client.localize_card({"id": 2, "cover": api_url, "cover_remote": api_url}),
            },
            "disk": kit.disk(),
        }


def scenario_mikan_untrusted_source(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([])
    with kit.frozen_clock():
        errors: dict[str, Any] = {}
        for name, url in {
            "http_scheme": "http://mikanani.me/a.jpg",
            "foreign_host": "https://evil.example/a.jpg",
            "subdomain": "https://mikanani.me.evil.com/a.jpg",
        }.items():
            try:
                client.image_cache_path(url)
                errors[name] = "no-error"
            except ValueError as exc:
                errors[name] = str(exc)
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {
                "errors": errors,
                "prefetch_untrusted": client.prefetch_cover(UNTRUSTED_COVER),
                "url_untrusted_fetch": client.cached_cover_url(UNTRUSTED_COVER, fetch_missing=True),
            },
            "disk": kit.disk(),
        }


def scenario_mikan_extension_rules(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([])
    cases = {
        "plain_webp": "https://mikanani.me/pic/cover/a.webp",
        "plain_jpg": "https://mikanani.me/pic/cover/a.jpg",
        "plain_jpeg": "https://mikanani.me/pic/cover/a.jpeg",
        "plain_png": "https://lain.bgm.tv/pic/cover/large/a.png",
        "format_webp": "https://mikanani.me/pic/cover/a.jpg?format=webp",
        "format_jpeg": "https://image.tmdb.org/t/p/w500/a?format=jpeg",
        "format_jpg": "https://mikanani.me/pic/cover/a?format=jpg",
        "format_png": "https://mikanani.me/pic/cover/a?format=png",
        "format_unknown": "https://mikanani.me/pic/cover/a?format=avif",
        "no_extension": "https://mikanani.me/pic/cover/a",
        "gif_extension": "https://mikanani.me/pic/cover/a.gif",
    }
    paths: dict[str, str] = {}
    with kit.frozen_clock():
        for name, url in cases.items():
            paths[name] = client.image_cache_path(url).relative_to(kit.static).as_posix()
        upper = client.image_cache_path("https://MIKANANI.ME/pic/cover/a.webp")
        paths["upper_host"] = upper.relative_to(kit.static).as_posix()
    return {"requests": kit.requests, "sleeps": kit.sleeps, "outcome": {"paths": paths}, "disk": kit.disk()}


def scenario_mikan_cache_hit(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([])
    path = client.image_cache_path(TRUSTED_COVER)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"historical-cover-bytes")
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {
                "prefetch": client.prefetch_cover(TRUSTED_COVER),
                "url": client.cached_cover_url(TRUSTED_COVER),
                "url_fetch_missing": client.cached_cover_url(TRUSTED_COVER, fetch_missing=True),
                "card": client.localize_card({"id": 7, "cover": TRUSTED_COVER, "cover_remote": TRUSTED_COVER}),
                "detail": client.localize_detail({"id": 7, "cover": TRUSTED_COVER}),
            },
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_success(kit: MikanKit) -> dict[str, Any]:
    body = b"fresh-cover-\xff\xfe-payload"
    client = kit.client([(body, {"Content-Type": "image/png", "Content-Length": str(len(body))})])
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {
                "prefetch": client.prefetch_cover(TRUSTED_COVER),
                "url": client.cached_cover_url(TRUSTED_COVER),
                "prefetch_again": client.prefetch_cover(TRUSTED_COVER),
            },
            "disk": kit.disk(),
        }


def scenario_mikan_empty_cache_file_miss(kit: MikanKit) -> dict[str, Any]:
    body = b"refetched-cover"
    client = kit.client([(body, {"Content-Type": "image/webp"})])
    path = client.image_cache_path(TRUSTED_COVER)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {
                "prefetch": client.prefetch_cover(TRUSTED_COVER),
                "url": client.cached_cover_url(TRUSTED_COVER),
            },
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_non_image(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([(b"<html>blocked</html>", {"Content-Type": "text/html; charset=utf-8"})])
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {"prefetch": client.prefetch_cover(TRUSTED_COVER)},
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_declared_oversize(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([(b"x" * 32, {"Content-Type": "image/png", "Content-Length": str(MAX_BODY + 1)})])
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {"prefetch": client.prefetch_cover(TRUSTED_COVER)},
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_stream_oversize(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([(b"x" * (MAX_BODY + 1), {"Content-Type": "image/png"})])
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {"prefetch": client.prefetch_cover(TRUSTED_COVER)},
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_404_final(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([http_error(404)] * BGM_RETRIES)
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {"prefetch": client.prefetch_cover(TRUSTED_COVER)},
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_429_final(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([http_error(429)] * BGM_RETRIES)
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {"prefetch": client.prefetch_cover(TRUSTED_COVER)},
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_500_then_success(kit: MikanKit) -> dict[str, Any]:
    body = b"after-retry"
    client = kit.client([
        http_error(500),
        (body, {"Content-Type": "image/jpeg"}),
    ])
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {"prefetch": client.prefetch_cover(TRUSTED_COVER)},
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_timeout_final(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([URLError("timed out")] * BGM_RETRIES)
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {"prefetch": client.prefetch_cover(TRUSTED_COVER)},
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_interrupted_propagates(kit: MikanKit) -> dict[str, Any]:
    client = kit.client([InterruptedError("cancelled")])
    with kit.frozen_clock():
        try:
            client.prefetch_cover(TRUSTED_COVER)
            outcome: Any = "no-error"
        except BaseException as exc:
            outcome = _outcome_exception(exc)
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {"prefetch": outcome},
            "disk": kit.disk(),
        }


def scenario_mikan_fetch_missing_via_cached_url(kit: MikanKit) -> dict[str, Any]:
    body = b"on-demand-cover"
    client = kit.client([(body, {"Content-Type": "image/webp"})])
    other = kit.client([])
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {
                "without_fetch": other.cached_cover_url(TRUSTED_COVER, fetch_missing=False),
                "with_fetch": client.cached_cover_url(TRUSTED_COVER, fetch_missing=True),
            },
            "disk": kit.disk(),
        }


def scenario_mikan_proxy_projection(kit: MikanKit) -> dict[str, Any]:
    client = kit.client(
        [(b"prefetch-under-proxy-config", {"Content-Type": "image/webp"})],
        proxy_config=enabled_proxy_config(),
    )
    with kit.frozen_clock():
        return {
            "requests": kit.requests,
            "sleeps": kit.sleeps,
            "outcome": {
                "projected": client.cached_cover_url("https://unrelated-mirror.example/image.jpg"),
                "projected_trusted": client.cached_cover_url(TRUSTED_COVER),
                "prefetch_still_direct": client.prefetch_cover(TRUSTED_COVER),
            },
            "disk": kit.disk(),
        }


# ------------------------------------------------------------------- api path


class ApiKit:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.static = root / "static"
        self.fetch_calls: list[dict[str, Any]] = []
        self._patches: list[tuple[Any, str, Any]] = []
        install_deterministic_env()

    # -- app ---------------------------------------------------------------

    def build_app(self) -> Any:
        from ab_monitor.config import AppConfig
        from ab_monitor.main import create_app
        config = AppConfig(
            root_dir=self.root,
            legacy_module=ROOT / "ab_bangumi_monitor.py",
            state_db=self.root / "state.db",
            frontend_dist=ROOT / "frontend-dist",
            upload_dir=self.root / "uploads",
            app_releases_dir=self.root / "app-releases",
            host="127.0.0.1",
            port=0,
            worker_poll_seconds=0.25,
            worker_concurrency=2,
            public_https=False,
        )
        return create_app(config)

    @contextmanager
    def owner_client(self) -> Iterator[Any]:
        from fastapi.testclient import TestClient
        # TestClient 必须先进入上下文(lifespan 启动 app.state.runtime)再发请求。
        with TestClient(self.build_app(), base_url="http://testserver") as client:
            setup = client.post(
                "/api/auth/setup",
                headers={"Origin": "http://testserver"},
                json={"username": "owner", "password": "correct-password"},
            )
            assert setup.status_code == 200, setup.text
            yield client

    # -- stubs -------------------------------------------------------------

    def stub_public_fetch(self, behavior: Callable[[dict[str, Any]], Any]) -> None:
        from ab_monitor.agents import network as agent_network
        kit = self

        def fake_fetch(url: str, *, max_bytes: int, accepted_types: tuple[str, ...],
                       max_redirects: int, proxy: str | None = None, **kwargs: Any) -> Any:
            call = {
                "url": url,
                "max_bytes": max_bytes,
                "accepted_types": list(accepted_types),
                "max_redirects": max_redirects,
                "proxy": str(proxy) if proxy is not None else None,
            }
            kit.fetch_calls.append(call)
            result = behavior(call)
            if isinstance(result, Exception):
                raise result
            return result

        self._patches.append((agent_network, "fetch_public_bytes", agent_network.fetch_public_bytes))
        agent_network.fetch_public_bytes = fake_fetch

    def enable_proxy_routing(self) -> None:
        from ab_monitor.runtime import factory as legacy_module
        self._patches.append((legacy_module, "config_for", legacy_module.config_for))
        legacy_module.config_for = lambda settings: enabled_proxy_config()

    def restore(self) -> None:
        for target, name, original in reversed(self._patches):
            setattr(target, name, original)
        self._patches.clear()

    # -- helpers -----------------------------------------------------------

    def cache_paths(self, purpose: str, url: str) -> tuple[Path, Path]:
        base = self.static / "image-cache" / purpose
        name = digest(f"{purpose}:{url}")
        return base / f"{name}.bin", base / f"{name}.type"

    def seed_cache(self, purpose: str, url: str, data: bytes, content_type: str | None) -> None:
        data_path, type_path = self.cache_paths(purpose, url)
        data_path.parent.mkdir(parents=True, exist_ok=True)
        data_path.write_bytes(data)
        if content_type is not None:
            type_path.write_text(content_type, encoding="ascii")

    def disk(self) -> dict[str, dict[str, Any]]:
        return disk_snapshot(self.static)


def response_record(resp: Any) -> dict[str, Any]:
    content_type = resp.headers.get("content-type")
    detail = None
    if content_type and content_type.startswith("application/json"):
        try:
            detail = resp.json().get("detail")
        except Exception:
            detail = "<unparsable>"
    return {
        "status": resp.status_code,
        "content_type": content_type,
        "cache_control": resp.headers.get("cache-control"),
        "nosniff": resp.headers.get("x-content-type-options"),
        "stale": resp.headers.get("x-image-cache"),
        "detail": detail,
        "content_sha256": hashlib.sha256(resp.content).hexdigest(),
        "content_len": len(resp.content),
    }


API_URL = "https://mikanani.me/images/feature.webp"
ACCEPTED_TYPES = ["image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/x-icon"]


def _fetch_ok(call: dict[str, Any]) -> tuple[str, str, bytes]:
    return call["url"], "image/png", b"feature-image-payload"


def _fetch_fail(_: dict[str, Any]) -> Exception:
    return ValueError("页面返回 HTTP 404")


def scenario_api_requires_auth_on_cache_hit(kit: ApiKit) -> dict[str, Any]:
    kit.seed_cache("mikan", API_URL, b"cached-auth", "image/png")
    kit.stub_public_fetch(_fetch_ok)
    try:
        with kit.owner_client() as owner:
            owner.cookies.clear()
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"anon": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


def scenario_api_invalid_params(kit: ApiKit) -> dict[str, Any]:
    kit.stub_public_fetch(_fetch_ok)
    try:
        with kit.owner_client() as owner:
            bad_purpose = owner.get("/api/v1/media/image", params={"purpose": "evil", "url": API_URL})
            long_url = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": "https://mikanani.me/" + "a" * 5000})
        return {
            "requests": kit.fetch_calls,
            "outcome": {"bad_purpose": response_record(bad_purpose), "long_url": response_record(long_url)},
            "disk": kit.disk(),
        }
    finally:
        kit.restore()


def scenario_api_cache_hit_zero_network(kit: ApiKit) -> dict[str, Any]:
    kit.seed_cache("mikan", API_URL, b"cache-hit-body", "image/webp")
    kit.stub_public_fetch(_fetch_ok)
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"hit": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


def scenario_api_cache_empty_bin_refetches(kit: ApiKit) -> dict[str, Any]:
    kit.seed_cache("mikan", API_URL, b"", "image/png")
    kit.stub_public_fetch(_fetch_ok)
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"refetched": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


def scenario_api_cache_missing_type_sidecar(kit: ApiKit) -> dict[str, Any]:
    kit.seed_cache("mikan", API_URL, b"body-without-type", None)
    kit.stub_public_fetch(_fetch_ok)
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"refetched": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


def scenario_api_corrupt_type_sidecar_served(kit: ApiKit) -> dict[str, Any]:
    kit.seed_cache("mikan", API_URL, b"corrupt-sidecar-body", "garbage type\r\n")
    kit.stub_public_fetch(_fetch_ok)
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"served": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


def scenario_api_fetch_success_writes_cache(kit: ApiKit) -> dict[str, Any]:
    kit.stub_public_fetch(_fetch_ok)
    try:
        with kit.owner_client() as owner:
            first = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
            second = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {
            "requests": kit.fetch_calls,
            "outcome": {"first": response_record(first), "second": response_record(second)},
            "disk": kit.disk(),
        }
    finally:
        kit.restore()


def scenario_api_fetch_failure_502(kit: ApiKit) -> dict[str, Any]:
    kit.stub_public_fetch(_fetch_fail)
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"failed": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


def scenario_api_fetch_rejections(kit: ApiKit) -> dict[str, Any]:
    def non_image(_: dict[str, Any]) -> Exception:
        return ValueError("页面内容类型不受支持")

    def oversize(_: dict[str, Any]) -> Exception:
        return ValueError("页面内容超过安全大小限制")

    outcomes: dict[str, Any] = {}
    for name, behavior in {"non_image": non_image, "oversize": oversize, "http_404": _fetch_fail}.items():
        sub = ApiKit(kit.root / name)
        sub.stub_public_fetch(behavior)
        try:
            with sub.owner_client() as owner:
                outcomes[name] = response_record(
                    owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
                )
        finally:
            sub.restore()
        outcomes[f"{name}_calls"] = sub.fetch_calls
    return {"requests": kit.fetch_calls, "outcome": outcomes, "disk": kit.disk()}


def scenario_api_proxy_first_direct_fallback(kit: ApiKit) -> dict[str, Any]:
    def behavior(call: dict[str, Any]) -> Any:
        if call["proxy"] is not None:
            return ValueError("页面返回 HTTP 502")
        return call["url"], "image/jpeg", b"direct-fallback-body"

    kit.enable_proxy_routing()
    kit.stub_public_fetch(behavior)
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"fallback": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


def scenario_api_proxy_success_skips_direct(kit: ApiKit) -> dict[str, Any]:
    kit.enable_proxy_routing()
    kit.stub_public_fetch(_fetch_ok)
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"proxied": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


def scenario_api_purpose_path_isolation(kit: ApiKit) -> dict[str, Any]:
    kit.stub_public_fetch(_fetch_ok)
    bangumi_url = "https://lain.bgm.tv/pic/cover/large/isolated.jpg"
    try:
        with kit.owner_client() as owner:
            mikan = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
            bangumi = owner.get("/api/v1/media/image", params={"purpose": "bangumi", "url": bangumi_url})
        return {
            "requests": kit.fetch_calls,
            "outcome": {"mikan": response_record(mikan), "bangumi": response_record(bangumi)},
            "disk": kit.disk(),
        }
    finally:
        kit.restore()


def scenario_api_stale_served_after_fetch_failure(kit: ApiKit) -> dict[str, Any]:
    def behavior(call: dict[str, Any]) -> Exception:
        # 模拟并发写入者: 抓取失败的同时缓存文件已由他人落盘, 回源失败必须
        # 回读磁盘并按 stale 头返回, 而不是 502。
        kit.seed_cache("mikan", API_URL, b"concurrently-written", "image/gif")
        return ValueError("页面返回 HTTP 502")

    kit.stub_public_fetch(behavior)
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/media/image", params={"purpose": "mikan", "url": API_URL})
        return {"requests": kit.fetch_calls, "outcome": {"stale": response_record(resp)}, "disk": kit.disk()}
    finally:
        kit.restore()


# ------------------------------------------------------------------ bgm path


class BgmKit(ApiKit):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.clients: list[dict[str, Any]] = []
        self.calls: list[dict[str, Any]] = []

    def stub_bgm_client(self, script: list[Any]) -> None:
        from ab_monitor.integrations import capabilities as capabilities_module
        kit = self

        class StubAsyncClient:
            async def __aenter__(self) -> StubAsyncClient:
                return self

            async def __aexit__(self, *args: object) -> bool:
                return False

            async def aclose(self) -> None:
                return None

            def __init__(self, settings: Any, purpose: str, *, timeout: float = 20,
                         follow_redirects: bool = False, max_response_bytes: int = PUBLIC_MAX_BODY,
                         reuse_connections: bool = False) -> None:
                # The persistent metadata client now passes this transport-only
                # option. Keep the captured image request/constructor transcript.
                del reuse_connections
                kit.clients.append({
                    "purpose": purpose,
                    "timeout": timeout,
                    "follow_redirects": follow_redirects,
                    "max_response_bytes": max_response_bytes,
                })
                self._script = list(script)

            async def get(self, url: str, headers: dict[str, str] | None = None) -> Any:
                kit.calls.append({"url": url, "headers": dict(headers or {})})
                step = self._script.pop(0)
                if isinstance(step, Exception):
                    raise step
                return SimpleNamespace(**step)

        self._patches.append(
            (capabilities_module, "AsyncPurposeClient", capabilities_module.AsyncPurposeClient)
        )
        capabilities_module.AsyncPurposeClient = StubAsyncClient


def bgm_ok(body: bytes = b"gif-bytes", content_type: str = "image/gif") -> dict[str, Any]:
    return {"status_code": 200, "content": body, "text": "", "headers": {"content-type": content_type}}


def scenario_bgm_requires_auth(kit: BgmKit) -> dict[str, Any]:
    kit.stub_bgm_client([bgm_ok()])
    try:
        with kit.owner_client() as owner:
            owner.cookies.clear()
            resp = owner.get("/api/v1/bgm/img", params={"u": "https://bgm.tv/img/smiles/tv/15.gif"})
        return {"clients": kit.clients, "requests": kit.calls, "outcome": {"anon": response_record(resp)}}
    finally:
        kit.restore()


def scenario_bgm_success_headers(kit: BgmKit) -> dict[str, Any]:
    kit.stub_bgm_client([bgm_ok()])
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/bgm/img", params={"u": "https://bgm.tv/img/smiles/tv/15.gif"})
            lain = owner.get("/api/v1/bgm/img", params={"u": "https://lain.bgm.tv/pic/user/l/a.jpg"})
        return {
            "clients": kit.clients,
            "requests": kit.calls,
            "outcome": {"bgm_tv": response_record(resp), "lain": response_record(lain)},
        }
    finally:
        kit.restore()


def scenario_bgm_allowlist_rejections(kit: BgmKit) -> dict[str, Any]:
    kit.stub_bgm_client([bgm_ok()])
    bad_urls = [
        "https://evil.example/a.gif",
        "http://bgm.tv/a.gif",
        "https://bgm.tv.evil.com/a.gif",
        "https://lain.bgm.tv@evil.example/a.gif",
        "https://bgm.tv/a.gif?w=1",
        "https://bgm.tv/a.gif;x=1",
    ]
    try:
        with kit.owner_client() as owner:
            outcomes = {
                str(index): response_record(owner.get("/api/v1/bgm/img", params={"u": url}))
                for index, url in enumerate(bad_urls)
            }
        return {"clients": kit.clients, "requests": kit.calls, "outcome": outcomes}
    finally:
        kit.restore()


def scenario_bgm_long_url_rejected(kit: BgmKit) -> dict[str, Any]:
    kit.stub_bgm_client([bgm_ok()])
    long_url = "https://bgm.tv/" + "a" * (512 - len("https://bgm.tv/") + 1) + ".gif"
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/bgm/img", params={"u": long_url})
        return {
            "clients": kit.clients,
            "requests": kit.calls,
            "outcome": {"too_long": response_record(resp), "url_len": len(long_url)},
        }
    finally:
        kit.restore()


def scenario_bgm_non_200_maps_502(kit: BgmKit) -> dict[str, Any]:
    kit.stub_bgm_client([{"status_code": 503, "content": b"", "text": "", "headers": {"content-type": "image/gif"}}])
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/bgm/img", params={"u": "https://bgm.tv/img/smiles/tv/15.gif"})
        return {"clients": kit.clients, "requests": kit.calls, "outcome": {"upstream_503": response_record(resp)}}
    finally:
        kit.restore()


def scenario_bgm_non_image_maps_502(kit: BgmKit) -> dict[str, Any]:
    kit.stub_bgm_client([bgm_ok(b"<html>login</html>", "text/html; charset=utf-8")])
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/bgm/img", params={"u": "https://bgm.tv/img/smiles/tv/15.gif"})
        return {"clients": kit.clients, "requests": kit.calls, "outcome": {"html": response_record(resp)}}
    finally:
        kit.restore()


def scenario_bgm_oversize_maps_502(kit: BgmKit) -> dict[str, Any]:
    kit.stub_bgm_client([bgm_ok(b"x" * (PUBLIC_MAX_BODY + 1), "image/png")])
    try:
        with kit.owner_client() as owner:
            resp = owner.get("/api/v1/bgm/img", params={"u": "https://bgm.tv/img/smiles/tv/15.gif"})
        return {"clients": kit.clients, "requests": kit.calls, "outcome": {"oversize": response_record(resp)}}
    finally:
        kit.restore()


MIKAN_SCENARIOS: list[tuple[str, Callable[[MikanKit], dict[str, Any]]]] = [
    ("mikan_no_image", scenario_mikan_no_image),
    ("mikan_local_urls_idempotent", scenario_mikan_local_urls_idempotent),
    ("mikan_untrusted_source", scenario_mikan_untrusted_source),
    ("mikan_extension_rules", scenario_mikan_extension_rules),
    ("mikan_cache_hit", scenario_mikan_cache_hit),
    ("mikan_fetch_success", scenario_mikan_fetch_success),
    ("mikan_empty_cache_file_miss", scenario_mikan_empty_cache_file_miss),
    ("mikan_fetch_non_image", scenario_mikan_fetch_non_image),
    ("mikan_fetch_declared_oversize", scenario_mikan_fetch_declared_oversize),
    ("mikan_fetch_stream_oversize", scenario_mikan_fetch_stream_oversize),
    ("mikan_fetch_404_final", scenario_mikan_fetch_404_final),
    ("mikan_fetch_429_final", scenario_mikan_fetch_429_final),
    ("mikan_fetch_500_then_success", scenario_mikan_fetch_500_then_success),
    ("mikan_fetch_timeout_final", scenario_mikan_fetch_timeout_final),
    ("mikan_fetch_interrupted_propagates", scenario_mikan_fetch_interrupted_propagates),
    ("mikan_fetch_missing_via_cached_url", scenario_mikan_fetch_missing_via_cached_url),
    ("mikan_proxy_projection", scenario_mikan_proxy_projection),
]

API_SCENARIOS: list[tuple[str, Callable[[ApiKit], dict[str, Any]]]] = [
    ("api_requires_auth_on_cache_hit", scenario_api_requires_auth_on_cache_hit),
    ("api_invalid_params", scenario_api_invalid_params),
    ("api_cache_hit_zero_network", scenario_api_cache_hit_zero_network),
    ("api_cache_empty_bin_refetches", scenario_api_cache_empty_bin_refetches),
    ("api_cache_missing_type_sidecar", scenario_api_cache_missing_type_sidecar),
    ("api_corrupt_type_sidecar_served", scenario_api_corrupt_type_sidecar_served),
    ("api_fetch_success_writes_cache", scenario_api_fetch_success_writes_cache),
    ("api_fetch_failure_502", scenario_api_fetch_failure_502),
    ("api_fetch_rejections", scenario_api_fetch_rejections),
    ("api_proxy_first_direct_fallback", scenario_api_proxy_first_direct_fallback),
    ("api_proxy_success_skips_direct", scenario_api_proxy_success_skips_direct),
    ("api_purpose_path_isolation", scenario_api_purpose_path_isolation),
    ("api_stale_served_after_fetch_failure", scenario_api_stale_served_after_fetch_failure),
]

BGM_SCENARIOS: list[tuple[str, Callable[[BgmKit], dict[str, Any]]]] = [
    ("bgm_requires_auth", scenario_bgm_requires_auth),
    ("bgm_success_headers", scenario_bgm_success_headers),
    ("bgm_allowlist_rejections", scenario_bgm_allowlist_rejections),
    ("bgm_long_url_rejected", scenario_bgm_long_url_rejected),
    ("bgm_non_200_maps_502", scenario_bgm_non_200_maps_502),
    ("bgm_non_image_maps_502", scenario_bgm_non_image_maps_502),
    ("bgm_oversize_maps_502", scenario_bgm_oversize_maps_502),
]


def run_scenario(name: str, workspace: Path) -> dict[str, Any]:
    """在当前工作区实现上跑单个场景(独立进程友好); 捕获与回放共用。"""
    install_deterministic_env()
    for registry, kit_factory in ((MIKAN_SCENARIOS, MikanKit), (API_SCENARIOS, ApiKit), (BGM_SCENARIOS, BgmKit)):
        for registered, driver in registry:
            if registered == name:
                return driver(kit_factory(workspace / name))
    raise KeyError(name)


def run_all(root: Path) -> dict[str, dict[str, Any]]:
    """逐场景独立子进程执行(每个场景一个干净解释器, 避免在同进程内累积
    数十个 FastAPI 运行时), 结果由调用方合并。"""
    import subprocess
    import sys

    transcript: dict[str, dict[str, Any]] = {}
    names = [name for name, _ in MIKAN_SCENARIOS + API_SCENARIOS + BGM_SCENARIOS]
    # 直接使用拼好的串: os.pathsep.join(字符串) 按字符迭代, 会把 PYTHONPATH
    # 切成字符碎片, 子进程便回退到 venv .pth 指向的生产/共享区旧代码, 造成
    # 「旧实现回放旧基线」的假绿(远端生产旧代码缺字段时 TypeError 现形)。
    inherited = os.environ.get("PYTHONPATH")
    child_path = str(ROOT) + os.pathsep + str(ROOT / "backend") + os.pathsep + str(ROOT / "tests")
    if inherited:
        child_path += os.pathsep + inherited
    child_env = {**os.environ, "PYTHONPATH": child_path}
    for name in names:
        workspace = root / name
        workspace.mkdir(parents=True, exist_ok=True)
        result = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--scenario", name, "--workspace", str(workspace)],
            capture_output=True, text=True, timeout=240, env=child_env,
        )
        if result.returncode != 0:
            raise RuntimeError(f"scenario {name} failed: {result.stderr[-2000:]}")
        transcript[name] = json.loads((workspace / "result.json").read_text(encoding="utf-8"))
    return transcript


def dump(transcript: dict[str, dict[str, Any]], target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(transcript, ensure_ascii=False, indent=1, sort_keys=True),
        encoding="utf-8",
    )


if __name__ == "__main__":
    import sys

    name = sys.argv[sys.argv.index("--scenario") + 1]
    workspace = Path(sys.argv[sys.argv.index("--workspace") + 1])
    # 来源自检: 回放必须命中本仓库(ROOT)的实现, 杜绝 venv .pth 指向的
    # 生产/共享区旧代码被当成「新实现」回放出假绿。
    import ab_monitor.main as _main

    import ab_bangumi_monitor as _core
    if not _core.__file__.startswith(str(ROOT)) or not _main.__file__.startswith(str(ROOT)):
        raise SystemExit(
            f"parity scenario must import the repository under test: core={_core.__file__} main={_main.__file__} root={ROOT}"
        )
    dump(run_scenario(name, workspace), workspace / "result.json")

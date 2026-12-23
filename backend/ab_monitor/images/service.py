"""Independent image asset service.

三条既有图片路径的全部规则归本服务所有:
1. 旧 mikan 封面缓存(static/mikan-cover/<sha1(url)><ext>): 可信 HTTPS 精确
   域名、format query/路径扩展名推导、5 MiB、重试/节流语义、bool/URL 投影;
2. 通用图片接口缓存(static/image-cache/<purpose>/<sha1(purpose:url)>.bin 与
   .type 边车): purpose 集合、URL 长度、8 MiB、类型集合、最多 5 次重定向、
   代理优先失败直连回退、私有 86400 缓存头;
3. bgm.tv 图片代理: 主机白名单、无 params/query、512 长度、不跟重定向、
   10 秒、image/*、8 MiB、既有 UA/Referer 与 public immutable 缓存头。

行为基线: tests/fixtures/image_parity_transcript.json 由迁移前的旧实现捕获
(tools/image_parity_capture.py), 本实现必须逐字节复现。同进程同 key 并发
miss 单飞合并与跨进程唯一临时文件+可恢复事务落盘(读取/替换互斥, 中断回滚旧内容与类型)是
本阶段获批的优化, 不改变任何可观察的请求/落盘/头语义。

当前通用图片磁盘缓存没有按 mtime 的每日过期; HTTP max-age 不等于磁盘 TTL,
本服务不得新增每日回源或淘汰。
"""
from __future__ import annotations

import contextlib
import hashlib
import threading
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, TypeVar, cast

from ..persistence.files import unique_temp_path as unique_temp_path
from .cache import pair_lock, recover_pair, store_pair
from .gate import MikanRequestGate
from .ports import (
    BgmImageClientFactory,
    ContextImageExecution,
    ImageConfiguration,
    ImageExecution,
    MikanImageTransport,
    PublicImageFetcher,
)
from .variants import SIZES, web_thumbnail

TRUSTED_COVER_HOSTS = frozenset({"mikanani.me", "lain.bgm.tv", "image.tmdb.org"})
COVER_PATH_EXTENSIONS = frozenset({".webp", ".jpg", ".jpeg", ".png"})
COVER_FORMAT_QUERY_EXTENSIONS = {"webp": ".webp", "jpg": ".jpg", "jpeg": ".jpg", "png": ".png"}
COVER_MAX_BYTES = 5 * 1024 * 1024
COVER_USER_AGENT = "AniPlayer/0.1 (AutoBangumi status dashboard)"
COVER_ACCEPT = "image/avif,image/webp,image/png,image/jpeg,image/*,*/*;q=0.8"

PUBLIC_PURPOSES = frozenset({"mikan", "bangumi", "tmdb", "metadata"})
PUBLIC_MAX_URL_LENGTH = 4096
PUBLIC_MAX_BYTES = 8 * 1024 * 1024
PUBLIC_ACCEPTED_TYPES = ("image/png", "image/jpeg", "image/gif", "image/webp", "image/avif", "image/x-icon")
PUBLIC_MAX_REDIRECTS = 5
PUBLIC_CACHE_CONTROL = "private, max-age=86400"
PUBLIC_NOSNIFF = "nosniff"

BGM_IMAGE_HOSTS = frozenset({"bgm.tv", "lain.bgm.tv"})
BGM_IMAGE_MAX_URL_LENGTH = 512
BGM_IMAGE_TIMEOUT_SECONDS = 10.0
BGM_IMAGE_MAX_BYTES = 8 * 1024 * 1024
BGM_IMAGE_USER_AGENT = "AniPlayer/server (https://aniplayer.example)"
BGM_IMAGE_REFERER = "https://bgm.tv/"
BGM_IMAGE_CACHE_CONTROL = "public, max-age=2592000, immutable"


class ImageParamError(ValueError):
    """参数级拒绝: HTTP 层按 status_code/detail 映射 4xx。"""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class ImageFetchError(RuntimeError):
    """回源失败: HTTP 层按 status_code/detail 映射 502。"""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class FeatureImage:
    content: bytes
    content_type: str
    stale: bool = False


@dataclass(frozen=True, slots=True)
class BgmImage:
    content: bytes
    content_type: str


def cache_ext_for(url: str) -> str:
    """扩展名推导: format query 优先, 其次路径后缀, 兜底 .webp。"""
    parsed = urllib.parse.urlparse(url)
    query = urllib.parse.parse_qs(parsed.query)
    fmt = (query.get("format") or [""])[0].lower()
    if fmt in COVER_FORMAT_QUERY_EXTENSIONS:
        return COVER_FORMAT_QUERY_EXTENSIONS[fmt]
    suffix = Path(parsed.path).suffix.lower()
    if suffix in COVER_PATH_EXTENSIONS:
        return suffix
    return ".webp"


_T = TypeVar("_T")


class _Flight:
    """同 key 并发 miss 的单飞槽: owner 独占获取, waiter 只等结果值。"""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.result: Any = None


class ImageAssetService:
    """图片 URL 投影、可信封面路径、远端获取与磁盘缓存的唯一规则所有者。"""

    def __init__(
        self,
        *,
        configuration: ImageConfiguration,
        execution: ImageExecution | None = None,
        transport: MikanImageTransport | None = None,
        gate_provider: Callable[[], MikanRequestGate] | None = None,
        public_fetcher: PublicImageFetcher | None = None,
        proxy_provider: Callable[[str], str | None] | None = None,
        bgm_client_factory: BgmImageClientFactory | None = None,
    ) -> None:
        self.configuration = configuration
        self.execution: ImageExecution = execution if execution is not None else ContextImageExecution()
        self.transport = transport
        # 共享节流门经 provider 动态解析: refresh_runtime_clients 重建 Mikan
        # 客户端后, Web 侧服务实例自动跟随新门, 不会留下第二个限流器。
        self.gate_provider = gate_provider
        self.public_fetcher = public_fetcher
        self.proxy_provider = proxy_provider
        self.bgm_client_factory = bgm_client_factory
        self._flights_lock = threading.Lock()
        self._flights: dict[str, _Flight] = {}

    # ------------------------------------------------------------ mikan covers

    def image_cache_path(self, url: str) -> Path:
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.netloc.lower() not in TRUSTED_COVER_HOSTS:
            raise ValueError("只缓存可信图片域名")
        digest = hashlib.sha1(url.encode("utf-8")).hexdigest()
        return self.configuration.static_dir / "mikan-cover" / f"{digest}{cache_ext_for(url)}"

    def static_image_url(self, path: Path) -> str:
        static_dir = self.configuration.static_dir
        rel = path.resolve().relative_to(static_dir.resolve()).as_posix()
        return "/static/" + urllib.parse.quote(rel, safe="/")

    def cached_cover_url(self, url: str | None, fetch_missing: bool = False) -> str | None:
        if not url:
            return None
        if url.startswith(("/static/", "/api/v1/media/image?")):
            return url
        if self.configuration.mikan_images_proxied:
            return "/api/v1/media/image?" + urllib.parse.urlencode({"purpose": "mikan", "url": url})
        try:
            path = self.image_cache_path(url)
        except ValueError:
            return url
        if path.is_file() and path.stat().st_size > 0:
            return self.static_image_url(path)
        if fetch_missing and self.prefetch_cover(url):
            return self.static_image_url(path)
        return url

    def prefetch_cover(self, url: str | None) -> bool:
        if not url:
            return False
        try:
            path = self.image_cache_path(url)
        except ValueError:
            return False
        if path.is_file() and path.stat().st_size > 0:
            return True
        path.parent.mkdir(parents=True, exist_ok=True)
        return bool(self._single_flight(f"cover:{path.name}", lambda: (path.is_file() and path.stat().st_size > 0) or self._fetch_cover(url, path)))

    def _fetch_cover(self, url: str, path: Path) -> bool:
        attempts = max(self.configuration.retries, 1)
        for attempt in range(attempts):
            assert self.gate_provider is not None and self.transport is not None
            self.gate_provider().acquire()
            request = urllib.request.Request(
                url,
                headers={
                    "User-Agent": COVER_USER_AGENT,
                    "Accept": COVER_ACCEPT,
                },
            )
            tmp = unique_temp_path(path, suffix=path.suffix + ".tmp")
            try:
                self.execution.checkpoint()
                with self.transport.open(request, timeout=self.configuration.request_timeout_seconds) as response:
                    ctype = (response.headers.get("Content-Type") or "").lower()
                    length = int(response.headers.get("Content-Length") or "0")
                    if length > COVER_MAX_BYTES:
                        return False
                    raw = response.read(COVER_MAX_BYTES + 1)
                    if len(raw) > COVER_MAX_BYTES:
                        return False
                    if ctype and not ctype.startswith("image/"):
                        return False
                self.execution.checkpoint()
                self.execution.commit(partial(self._store_cover, tmp, raw, path))
                return True
            except InterruptedError:
                tmp.unlink(missing_ok=True)
                raise
            except Exception:
                with contextlib.suppress(FileNotFoundError):
                    tmp.unlink()
                if attempt >= attempts - 1:
                    return False
                self.execution.wait(self.configuration.retry_delay_seconds * (attempt + 1))
        return False

    def _store_cover(self, tmp: Path, raw: bytes, path: Path) -> None:
        tmp.write_bytes(raw)
        self.execution.checkpoint()
        tmp.replace(path)

    # -------------------------------------------------------- generic feature

    def feature_cache_paths(self, purpose: str, url: str) -> tuple[Path, Path]:
        digest = hashlib.sha1(f"{purpose}:{url}".encode()).hexdigest()
        base = self.configuration.static_dir / "image-cache" / purpose
        return base / f"{digest}.bin", base / f"{digest}.type"

    def feature_image(self, url: str, purpose: str, *, size: int | None = None) -> FeatureImage:
        """认证之后的通用图片取数: 磁盘命中零网络, 失败回读陈旧缓存。

        调用方(HTTP 层)只做认证/参数接收/错误与 Response 映射; 本方法拥有 purpose
        集合、长度限制、代理顺序、类型/大小限制、缓存读写与陈旧回退规则。
        回源成功即以取到的内容响应, 写盘失败不改变成功语义。
        """
        if purpose not in PUBLIC_PURPOSES or len(url) > PUBLIC_MAX_URL_LENGTH:
            raise ImageParamError(422, "图片来源无效")
        if size is not None:
            if isinstance(size, bool) or not isinstance(size, int) or size not in SIZES:
                raise ImageParamError(422, "图片尺寸无效")
            original = self.feature_image(url, purpose)
            return self._feature_variant(original, purpose, size)
        data_path, type_path = self.feature_cache_paths(purpose, url)
        # 磁盘缓存命中: 不再逐次回源(源站经代理链路, 抖动即全端封面 502)。
        cached = self._read_feature_cache(data_path, type_path)
        if cached is not None:
            return cached
        result = self._single_flight(
            f"feature:{purpose}:{data_path.name}",
            lambda: self._read_feature_cache(data_path, type_path) or self._fetch_feature(url, purpose, data_path, type_path),
        )
        if result is not None:
            return result
        # 回源失败: 重读磁盘陈旧缓存(可能已被并发进程写盘)并标记 stale。
        stale = self._read_feature_cache(data_path, type_path, stale=True)
        if stale is not None:
            return stale
        raise ImageFetchError(502, "图片获取失败或地址不允许")

    def _feature_variant(self, original: FeatureImage, purpose: str, size: int) -> FeatureImage:
        # Content identity prevents a replaced source from reviving a derivative
        # from older bytes. Separate files never overwrite the original cache.
        digest = hashlib.sha256(original.content).hexdigest()
        base = self.configuration.static_dir / 'image-cache' / purpose / 'variants-v1'
        data, kind = base / f'{digest}-{size}.bin', base / f'{digest}-{size}.type'

        def render() -> FeatureImage:
            cached = self._read_feature_cache(data, kind, stale=original.stale)
            if cached is not None:
                return cached
            content = web_thumbnail(original.content, size, self.execution.checkpoint)
            if content is None:
                return original
            self.execution.checkpoint()
            self.execution.commit(partial(self._store_feature, content, 'image/webp', data, kind))
            return FeatureImage(content, 'image/webp', stale=original.stale)

        result = self._single_flight(f'variant:{purpose}:{digest}:{size}', render)
        # A cancelled owner publishes no result. Independent waiters must keep
        # their own execution rights and a usable original, rather than a 500.
        self.execution.checkpoint()
        return result if isinstance(result, FeatureImage) else original

    def _read_feature_cache(self, data_path: Path, type_path: Path, stale: bool = False) -> FeatureImage | None:
        try:
            if not data_path.is_file() or data_path.stat().st_size == 0:
                return None
            with pair_lock(data_path.parent, self.execution):
                recover_pair(data_path, type_path)
                content_type = type_path.read_text(encoding="ascii").strip() or "image/jpeg"
                return FeatureImage(
                    content=data_path.read_bytes(),
                    content_type=content_type,
                    stale=stale,
                )
        except InterruptedError:
            raise
        except Exception:
            return None

    def _fetch_feature(self, url: str, purpose: str, data_path: Path, type_path: Path) -> FeatureImage | None:
        assert self.public_fetcher is not None and self.proxy_provider is not None
        # 拉取链路: purpose 代理失败时回退直连(仍钉扎 IP, VULN-001 语义不变)。
        for proxy in (self.proxy_provider(purpose), None):
            try:
                self.execution.checkpoint()
                _url, content_type, content = self.public_fetcher(
                    url,
                    max_bytes=PUBLIC_MAX_BYTES,
                    accepted_types=PUBLIC_ACCEPTED_TYPES,
                    max_redirects=PUBLIC_MAX_REDIRECTS,
                    proxy=proxy,
                )
            except InterruptedError:
                raise
            except (ValueError, OSError):
                continue
            self.execution.checkpoint()
            # 写缓存失败不影响本次成功响应; 取消/旧执行权在 commit 处拦截。
            self.execution.commit(partial(self._store_feature, content, content_type, data_path, type_path))
            return FeatureImage(content=content, content_type=content_type)
        return None

    def _store_feature(self, content: bytes, content_type: str, data_path: Path, type_path: Path) -> None:
        try:
            store_pair(data_path, type_path, content, content_type, self.execution)
        except InterruptedError:
            raise
        except Exception:
            # 与既有语义一致: 落盘失败保持成功响应, 不抛出。
            pass

    # ------------------------------------------------------------ bgm proxy

    async def bgm_proxy_image(self, url: str, *, client_factory: BgmImageClientFactory) -> BgmImage:
        """bgm.tv/lain.bgm.tv 图片代理取数: 白名单/长度/类型/大小规则在此。

        不落磁盘缓存; 缓存头由 HTTP 层按 BGM_IMAGE_CACHE_CONTROL 映射。
        """
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in BGM_IMAGE_HOSTS or parsed.params or parsed.query:
            raise ImageParamError(400, "仅支持 bgm.tv 图片地址")
        if len(url) > BGM_IMAGE_MAX_URL_LENGTH:
            raise ImageParamError(400, "图片地址过长")
        async with client_factory("bangumi", timeout=BGM_IMAGE_TIMEOUT_SECONDS, follow_redirects=False) as client:
            response = await client.get(url, headers={"User-Agent": BGM_IMAGE_USER_AGENT, "Referer": BGM_IMAGE_REFERER})
        if response.status_code != 200:
            raise ImageFetchError(502, f"bgm.tv 图片返回 HTTP {response.status_code}")
        content_type = response.headers.get("content-type", "").split(";")[0].strip()
        if not content_type.startswith("image/") or len(response.content) > BGM_IMAGE_MAX_BYTES:
            raise ImageFetchError(502, "bgm.tv 返回的不是可用图片")
        return BgmImage(content=response.content, content_type=content_type)

    def bgm_proxied_url(self, url: str | None) -> str | None:
        """bgm 图床地址投影为服务端代取路径(客户端常无法直连 bgm 图床)。"""
        if not url:
            return None
        if url.startswith("/"):
            return url
        return "/api/v1/media/image?" + urllib.parse.urlencode({"purpose": "bangumi", "url": url})

    # -------------------------------------------------------------- single flight

    def _single_flight(self, key: str, owner_work: Callable[[], _T]) -> _T:
        """同进程同 key 合并为一次获取; 不同 key 各自独立, 互不串行。

        owner 在自身调用上下文里执行网络与写盘; waiter 只可取消地等待, 之后
        复用 owner 的结果值(纯数据, 不携带 owner 的执行上下文, 也不重复
        请求)。owner 失败/取消时 waiter 走各自的陈旧回退/错误路径, 已有
        成功缓存不受影响。
        """
        with self._flights_lock:
            flight = self._flights.get(key)
            if flight is None:
                flight = _Flight()
                self._flights[key] = flight
                owner = True
            else:
                owner = False
        if not owner:
            self.execution.checkpoint()
            while not flight.event.wait(0.05):
                self.execution.checkpoint()
            self.execution.checkpoint()
            return cast("_T", flight.result)
        try:
            flight.result = owner_work()
            return cast("_T", flight.result)
        finally:
            with self._flights_lock:
                self._flights.pop(key, None)
            flight.event.set()

"""Ports the image asset domain depends on.

领域对外部世界的全部依赖都在本文件: 配置读取、受限传输、公网取图、bgm
代理客户端、时钟与执行控制。本包(及其全部子模块)不得导入旧 Monitor 核心
或整体 Runtime 对象; 旧核心与现代组装只能经边界适配器把能力注入进来。

配置/传输端口必须在调用时动态读取(适配器持有 getter 而非快照), 保持
refresh_runtime_clients 重建客户端即生效的语义。执行控制必须从当前调用
上下文读取, 共享服务实例不得保存某个请求或任务的执行上下文。
"""
from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from ..capabilities.external import ContextExternalExecution

__all__ = [
    "BgmImageClient",
    "BgmImageClientFactory",
    "Clock",
    "ContextImageExecution",
    "ImageConfiguration",
    "ImageExecution",
    "MikanImageTransport",
    "PublicImageFetcher",
    "SystemClock",
]


class ImageConfiguration(Protocol):
    """Read-side settings for all three image paths."""

    @property
    def static_dir(self) -> Path: ...

    @property
    def retries(self) -> int: ...

    @property
    def retry_delay_seconds(self) -> float: ...

    @property
    def request_timeout_seconds(self) -> float: ...

    @property
    def mikan_images_proxied(self) -> bool:
        """封面 URL 是否必须投影为 /api/v1/media/image 代理路径。"""


class MikanImageTransport(Protocol):
    """可信封面抓取的受限传输(purpose opener 的调用时视图)。"""

    def open(self, request: Any, *, timeout: float) -> Any: ...


class PublicImageFetcher(Protocol):
    """公网资源抓取: 逐跳校验重定向目标并施加大小/类型限制(VULN-001 语义)。"""

    def __call__(
        self,
        value: str,
        *,
        max_bytes: int,
        accepted_types: tuple[str, ...],
        max_redirects: int,
        proxy: str | None = None,
    ) -> tuple[str, str, bytes]: ...


class BgmImageClientFactory(Protocol):
    """bgm 图片代理的异步客户端工厂(经 web 网络能力注入)。"""

    def __call__(self, purpose: str, *, timeout: float, follow_redirects: bool) -> Any: ...


class BgmImageClient(Protocol):
    async def get(self, url: str, *, headers: dict[str, str]) -> Any: ...


class ImageExecution(Protocol):
    """Cooperative cancellation shared with job/lease lifecycle.

    checkpoint 在每次网络等待前后、响应读取后与缓存写入前被调用; wait 承担
    节流/重试等待, 期间持续检查取消; commit 把短写 fenced 在当前执行权下。
    实现必须基于调用方上下文(contextvar), 共享服务实例不得缓存执行上下文。
    """

    def checkpoint(self) -> None: ...

    def wait(self, seconds: float) -> None: ...

    def commit(self, callback: Callable[[], None]) -> None: ...


ContextImageExecution = ContextExternalExecution

class Clock(Protocol):
    def time(self) -> float: ...

    def monotonic(self) -> float: ...


class SystemClock:
    def time(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

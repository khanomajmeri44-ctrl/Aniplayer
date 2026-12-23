"""Ports the Bangumi metadata domain depends on.

领域对外部世界的全部依赖都在本文件: 缓存读写、配置读取、网络、时钟与执行
控制。本包(及其全部子模块)不得导入旧 Monitor 核心或整体 Runtime 对象;
旧核心只能经边界处的适配器把能力注入进来。
"""
from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from ..capabilities.cache import MetadataCache
from ..capabilities.metadata import MetadataNetwork

__all__ = [
    "BangumiConfiguration",
    "Clock",
    "MetadataCache",
    "MetadataExecution",
    "MetadataNetwork",
    "SystemClock",
]


class BangumiConfiguration(Protocol):
    """Read-side settings for provider requests and cache TTLs.

    供适配器在调用时动态读取(而非构造期快照), 保持旧核心
    refresh_runtime_clients 重建客户端即生效的语义。
    """

    @property
    def api_base(self) -> str: ...

    @property
    def retries(self) -> int: ...

    @property
    def retry_delay_seconds(self) -> float: ...

    @property
    def cache_ttl_seconds(self) -> int: ...

    @property
    def fetch_episode_detail(self) -> bool: ...


class MetadataExecution(Protocol):
    """Cooperative cancellation shared with job/lease lifecycle.

    checkpoint 在每次请求前、响应读取后与缓存写入前被调用; wait 承担重试
    退避等待, 期间持续检查取消。实现必须基于调用方上下文(contextvar),
    共享服务实例不得缓存或串用某个请求的执行上下文。
    """

    def checkpoint(self) -> None: ...

    def wait(self, seconds: float) -> None: ...

    def commit(self, callback: Callable[[], None]) -> None:
        """Fence a short cache write against cancellation and lost ownership."""
        ...


class Clock(Protocol):
    def time(self) -> float: ...

    def monotonic(self) -> float: ...


class SystemClock:
    def time(self) -> float:
        return time.time()

    def monotonic(self) -> float:
        return time.monotonic()

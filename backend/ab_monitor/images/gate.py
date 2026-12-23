"""Shared Mikan request gate.

Mikan 的 HTML 请求(搜索/日历/详情)与图片请求历史上共用同一把锁、同一个
last_request_at 与 1.6 秒最小间隔。抽出本窄门后, 旧核心的 HTML 路径与新
图片服务共用同一实例, 总请求速率不翻倍; 不得另建第二个 limiter。

priority=True 是交互请求的优先通道(直接占用下一个槽), 背景预取经
execution.wait 可取消地等待, 等待期间持续检查取消。
"""
from __future__ import annotations

import threading

from .ports import Clock, ImageExecution, SystemClock

MIKAN_MIN_REQUEST_INTERVAL = 1.6


class MikanRequestGate:
    def __init__(
        self,
        *,
        execution: ImageExecution,
        clock: Clock | None = None,
        interval: float = MIKAN_MIN_REQUEST_INTERVAL,
    ) -> None:
        self.lock = threading.Lock()
        self.last_request_at = 0.0
        self.execution = execution
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.interval = interval

    def acquire(self, priority: bool = False) -> None:
        while True:
            with self.lock:
                now = self.clock.time()
                wait = self.interval - (now - self.last_request_at)
                if priority or wait <= 0:
                    self.last_request_at = now
                    return
            # Background prefetches wait without blocking interactive requests.
            self.execution.wait(wait)

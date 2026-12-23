"""bgm.tv 网页代理(集列表/评论页)的进程内 HTML 缓存。

历史实现是 main.py 内联 dict: 过期条目只有被再次访问才会清除, 长期运行
进程内存无上界(每个评论页数百 KB, 乘以浏览过的集数)。本模块统一拥有
TTL 读写与容量上限: 写入时先清过期, 仍超限再按到期时间逐出最旧条目。
"""

from __future__ import annotations

import threading
import time

MAX_ENTRIES = 300
DEFAULT_TTL_SECONDS = 5 * 3600


class BgmPageCache:
    def __init__(self, *, max_entries: int = MAX_ENTRIES, ttl_seconds: float = DEFAULT_TTL_SECONDS) -> None:
        self._entries: dict[str, tuple[float, str]] = {}
        self._lock = threading.Lock()
        self._max_entries = max_entries
        self._ttl_seconds = ttl_seconds

    def get(self, key: str) -> str | None:
        with self._lock:
            hit = self._entries.get(key)
            if hit is None:
                return None
            expires_at, value = hit
            if expires_at <= time.time():
                self._entries.pop(key, None)
                return None
            return value

    def put(self, key: str, value: str, ttl_seconds: float | None = None) -> None:
        expires_at = time.time() + float(self._ttl_seconds if ttl_seconds is None else ttl_seconds)
        with self._lock:
            self._entries[key] = (expires_at, value)
            if len(self._entries) > self._max_entries:
                self._evict_locked()

    def drop_episode(self, ep_id: int) -> None:
        """发表/删除吐槽后失效该集的共享缓存与各会话登录视角缓存。"""
        prefix = f"ep-mine:{ep_id}:"
        with self._lock:
            for cached_key in [k for k in self._entries if k == f"ep:{ep_id}" or k.startswith(prefix)]:
                self._entries.pop(cached_key, None)

    def _evict_locked(self) -> None:
        now = time.time()
        for stale_key in [k for k, (expires_at, _value) in self._entries.items() if expires_at <= now]:
            self._entries.pop(stale_key, None)
        while len(self._entries) > self._max_entries:
            oldest = min(self._entries, key=lambda key: self._entries[key][0])
            self._entries.pop(oldest, None)

"""BgmPageCache: bgm.tv 页面代理缓存的 TTL 与容量上界回归。

历史实现是 main.py 内联 dict, 过期条目只有被再次访问才清除——长期运行
进程内存无上界(每个评论页数百 KB)。这里锁死: 读取判过期、写入清扫、
超限按到期时间逐出。"""
from __future__ import annotations

from ab_monitor.services import bgm_page_cache
from ab_monitor.services.bgm_page_cache import BgmPageCache


def test_expired_entries_are_dropped_on_read_and_write(monkeypatch) -> None:
    now = 1_000.0
    monkeypatch.setattr(bgm_page_cache.time, "time", lambda: now)
    cache = BgmPageCache()
    cache.put("ep:1", "a", ttl_seconds=10)
    assert cache.get("ep:1") == "a"
    now += 11
    assert cache.get("ep:1") is None
    cache.put("ep:1", "b")
    now += 6 * 3600 + 1
    assert cache.get("ep:1") is None


def test_capacity_bound_evicts_oldest_expiry_first(monkeypatch) -> None:
    now = 1_000.0
    monkeypatch.setattr(bgm_page_cache.time, "time", lambda: now)
    cache = BgmPageCache(max_entries=3)
    cache.put("ep:1", "a", ttl_seconds=100)
    now += 1
    cache.put("ep:2", "b", ttl_seconds=100)
    now += 1
    cache.put("ep:3", "c", ttl_seconds=100)
    assert len(cache._entries) == 3
    now += 1
    cache.put("ep:4", "d", ttl_seconds=100)
    assert len(cache._entries) == 3
    assert cache.get("ep:1") is None, "最早写入的条目应被逐出"
    assert cache.get("ep:4") == "d"

    now += 1
    cache.put("ep:5", "e", ttl_seconds=100)
    assert len(cache._entries) == 3


def test_drop_episode_clears_shared_and_per_session_keys() -> None:
    cache = BgmPageCache()
    cache.put("ep:7", "shared")
    cache.put("ep-mine:7:abcd", "mine")
    cache.put("ep-mine:8:abcd", "other")
    cache.drop_episode(7)
    assert cache.get("ep:7") is None
    assert cache.get("ep-mine:7:abcd") is None
    assert cache.get("ep-mine:8:abcd") == "other"

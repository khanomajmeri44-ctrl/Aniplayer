"""追番新集提醒: 签名比对 / 首见不提醒 / 去重 / 已读标记。"""
import threading

from ab_monitor.integrations.legacy import SqliteCacheAdapter
from ab_monitor.repositories.state import StateRepository

import ab_bangumi_monitor as core


class FakeAuth:
    def list_users(self):
        return [{"id": "u1", "username": "alice"}, {"id": "u2", "username": "bob"}]


def make_monitor(tmp_path) -> core.Monitor:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    monitor = core.Monitor.__new__(core.Monitor)
    monitor.job_lock = threading.RLock()
    monitor.notify_sweep_lock = threading.Lock()
    monitor.state_repository = repo
    monitor.cache = SqliteCacheAdapter(repo)
    monitor.auth = FakeAuth()
    monitor._build_notification_services()
    return monitor


def item(item_id: int, episodes: list[float], mikan_id: int = 2968, title: str = "测试番") -> dict:
    return {
        "id": item_id,
        "title": title,
        "rss_link": f"https://mikanani.me/RSS/Bangumi?bangumiId={mikan_id}",
        "cover_remote": "https://example.test/cover.jpg",
        "episode_statuses": [
            {"episode": n, "status": "complete", "type": 0} for n in episodes
        ] + [{"episode": 99, "status": "missing", "type": 0}],
    }


def feed_ids(monitor: core.Monitor, user_id: str) -> list[str]:
    store = monitor.cache.get_any("notify_feed", user_id) or {}
    return [row.get("id") for row in (store.get("items") or []) if isinstance(row, dict)]


def test_signature_keeps_only_complete_sorted():
    # signature 方法不依赖实例状态, 直接走未初始化实例
    monitor = core.Monitor.__new__(core.Monitor)
    numbers, signature = monitor.episode_release_signature([
        {"episode": 3, "status": "complete"},
        {"episode": 1, "status": "complete"},
        {"episode": 2, "status": "downloading"},
        {"episode": "x", "status": "complete"},
    ])
    assert numbers == [1.0, 3.0]
    assert signature == "1,3"


def test_first_sweep_records_seen_without_notifying(tmp_path):
    monitor = make_monitor(tmp_path)
    monitor._set_user_follow_keys("u1", ["mikan:2968"], {"source": "subscribe"})
    payload = {"items": [item(19, [1.0, 2.0])]}

    monitor.sweep_episode_release_notifications(payload)

    assert feed_ids(monitor, "u1") == []
    seen = monitor.cache.get_any("notify_seen", "19")
    assert seen["signature"] == "1,2"


def test_new_episode_notifies_followers_only_once(tmp_path):
    monitor = make_monitor(tmp_path)
    monitor._set_user_follow_keys("u1", ["mikan:2968"], {"source": "subscribe"})
    monitor._set_user_follow_keys("u2", ["mikan:9999"], {"source": "subscribe"})
    monitor.sweep_episode_release_notifications({"items": [item(19, [1.0])]})

    monitor.sweep_episode_release_notifications({"items": [item(19, [1.0, 2.0])]})

    ids = feed_ids(monitor, "u1")
    assert len(ids) == 1
    store = monitor.cache.get_any("notify_feed", "u1")
    entry = store["items"][0]
    assert entry["bangumi_id"] == 19
    assert entry["episodes"] == [2.0]
    assert entry["read"] is False
    assert entry["title"] == "测试番"
    assert entry["cover"] == "https://example.test/cover.jpg"
    assert feed_ids(monitor, "u2") == []

    # 同签名重复扫描不产生重复条目
    monitor.sweep_episode_release_notifications({"items": [item(19, [1.0, 2.0])]})
    assert feed_ids(monitor, "u1") == ids


def test_payload_and_mark_read(tmp_path):
    monitor = make_monitor(tmp_path)
    monitor._set_user_follow_keys("u1", ["mikan:2968"], {"source": "subscribe"})
    monitor.sweep_episode_release_notifications({"items": [item(19, [1.0])]})
    monitor.sweep_episode_release_notifications({"items": [item(19, [1.0, 2.0])]})
    monitor.sweep_episode_release_notifications({"items": [item(19, [1.0, 2.0, 3.0])]})

    payload = monitor.notifications_payload({"id": "u1"})
    assert payload["ok"] is True
    assert payload["unread_count"] == 2
    assert len(payload["items"]) == 2

    marked = monitor.mark_notifications_read(
        {"ids": [payload["items"][0]["id"]], "mark_all": False}, {"id": "u1"},
    )
    assert marked["unread_count"] == 1

    marked = monitor.mark_notifications_read({"ids": [], "mark_all": True}, {"id": "u1"})
    assert marked["unread_count"] == 0

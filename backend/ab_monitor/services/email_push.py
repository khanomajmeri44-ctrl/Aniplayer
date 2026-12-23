"""追番新集邮件提醒: 用户绑定邮箱并开启推送后, 新集 feed 落库即发邮件。

与厂商推送(vendor_push)共用同一个转发钩子; 发送失败静默计数, 不影响
feed 落库与其他通道。去重: cache 命名空间 `email_push_sent`, 键=
`user_id:entry_id`, TTL 与 feed 一致(30 天)——同一新集条目只发一封。
"""

from __future__ import annotations

from typing import Any

SENT_CACHE_NS = "email_push_sent"
SENT_TTL_SECONDS = 30 * 24 * 60 * 60


def user_email_push_enabled(auth: Any, user_id: str) -> tuple[bool, str]:
    """(是否开启推送, 绑定的邮箱)。未绑定/未开启 → (False, "")。"""
    record = auth.user_by_id(str(user_id)) or {}
    email = str(record.get("email") or "")
    enabled = bool(record.get("email_push_enabled"))
    return (enabled and bool(email)), email


def already_sent(store: Any, user_id: str, entry_id: str) -> bool:
    # store 是 SqliteCacheAdapter: get(section, key, ttl) 按 ts+TTL 判过期,
    # 条目本体由全局缓存清理回收。不能用 get_entry(不过期) 或 repository 的
    # set_cache(adapter 上不存在, 曾致每次发送后 AttributeError 被吞、去重失效)。
    return store.get(SENT_CACHE_NS, f"{user_id}:{entry_id}", SENT_TTL_SECONDS) is not None


def mark_sent(store: Any, user_id: str, entry_id: str, now: float) -> None:
    store.set(SENT_CACHE_NS, f"{user_id}:{entry_id}", {"sent_at": now})


def describe_entry(entry: dict[str, Any]) -> tuple[str, str]:
    """(标题, 剧集描述) 与厂商推送的文案语义一致。"""
    title = str(entry.get("title") or "追番更新")
    episodes = entry.get("episodes") or []
    if episodes:
        nums = "、".join(f"{float(e):g}" for e in episodes)
        return title, f"第 {nums} 集已更新"
    return title, "有新的剧集更新"


def forward_feed_email(
    auth: Any,
    settings_store: Any,
    store: Any,
    entries: list[dict[str, Any]],
    user_id: str,
    send_email: Any,
    email_config_from: Any,
    now: float | None = None,
) -> dict[str, Any]:
    """feed 新条目 → 已绑定且开启推送的用户邮箱。失败静默计数。

    send_email / email_config_from 由调用方注入(emailer 模块函数), 便于
    测试替换; SMTP 未配置视为跳过。
    """
    import time as time_module

    now = float(now if now is not None else time_module.time())
    enabled, email = user_email_push_enabled(auth, user_id)
    if not enabled or not email:
        return {"attempted": 0, "delivered": 0, "skipped": "email-push-disabled"}
    services = settings_store.private_payload().get("services") or {}
    config = email_config_from(services)
    if not config.configured:
        return {"attempted": 0, "delivered": 0, "skipped": "smtp-not-configured"}
    delivered = 0
    attempted = 0
    failures = 0
    for entry in entries:
        entry_id = str(entry.get("id") or "")
        if entry_id and already_sent(store, user_id, entry_id):
            continue
        from .email_templates import episode_update_email_rich

        subject, body, html_body = episode_update_email_rich(entry, seed=entry_id)
        attempted += 1
        try:
            send_email(config, email, subject, body, html_body)
            if entry_id:
                mark_sent(store, user_id, entry_id, now)
            delivered += 1
        except Exception:
            failures += 1
            continue
    return {"attempted": attempted, "delivered": delivered, "failures": failures, "skipped": None}

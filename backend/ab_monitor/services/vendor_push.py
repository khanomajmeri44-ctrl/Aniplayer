"""厂商推送服务端转发(Mi Push / OPPO HeyTap Push / vivo Push)。

追番新集 feed 出现未读条目时, 把通知转发到该用户注册过的厂商推送通道, 
设备端由系统级厂商推送服务投递——app 无需在后台常驻, 锁屏/被冻结也能收到。

网络约束(重要): 厂商推送 API 是国内域名, **必须直连**——本模块用独立
opener(ProxyHandler({}) 显式置空), 与出站 purpose 代理完全隔离; 
代理故障不得牵连推送通道。

密钥来自 app_settings 的 `push` 段(管理设置页配置, 脱敏下发): 
    push.xiaomi.app_secret
    push.oppo.app_key / push.oppo.app_master_secret
    push.vivo.app_id / push.vivo.app_key / push.vivo.app_secret
任何一家未配置则跳过该通道(不影响其他通道)。

设备 regId 注册存储: cache 命名空间 `push_registrations`, 键=用户 id, 
值={"provider": "xiaomi|oppo|vivo", "reg_id": ..., "updated_at": ...}——
每用户单通道(设备以最后注册为准)。
"""
from __future__ import annotations

import hashlib
import json
import time
import urllib.parse
import urllib.request
from typing import Any

from ..configuration.push import merge_push_config

PUSH_SETTINGS_KEY = "push"
REGISTRATIONS_CACHE_NS = "push_registrations"
REQUEST_TIMEOUT_SECONDS = 10


def _direct_opener() -> urllib.request.OpenerDirector:
    # 厂商通道直连: 显式空 ProxyHandler, 与出站 purpose 代理隔离。
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _post_form(url: str, fields: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
    data = urllib.parse.urlencode(fields).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    with _direct_opener().open(request, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
        value = json.loads(resp.read().decode("utf-8", "replace"))
        if not isinstance(value, dict):
            raise ValueError("厂商推送响应必须为 JSON 对象")
        return value


def _post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
    data = json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, method="POST")
    request.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        request.add_header(key, value)
    with _direct_opener().open(request, timeout=REQUEST_TIMEOUT_SECONDS) as resp:
        value = json.loads(resp.read().decode("utf-8", "replace"))
        if not isinstance(value, dict):
            raise ValueError("厂商推送响应必须为 JSON 对象")
        return value


def push_config(settings_store: Any) -> dict[str, Any]:
    value = getattr(settings_store, "data", {}).get(PUSH_SETTINGS_KEY)
    return value if isinstance(value, dict) else {}


def provider_configured(config: dict[str, Any], provider: str) -> bool:
    section = config.get(provider)
    if not isinstance(section, dict):
        return False
    required = {
        "xiaomi": ["app_secret"],
        "oppo": ["app_key", "app_master_secret"],
        "vivo": ["app_id", "app_key", "app_secret"],
    }.get(provider, [])
    return all(str(section.get(field) or "").strip() for field in required)


def any_provider_configured(config: dict[str, Any]) -> bool:
    """服务端厂商推送通道是否至少配好一家(供客户端判定"厂商推送可用")。"""
    return any(provider_configured(config, provider) for provider in ("xiaomi", "oppo", "vivo"))


def redacted_push_config(config: dict[str, Any]) -> dict[str, Any]:
    """设置页展示: 已配置字段回显 true, 未配置回显 false, 不回明文。"""
    result: dict[str, Any] = {}
    for provider, fields in {
        "xiaomi": ["app_secret"],
        "oppo": ["app_key", "app_master_secret"],
        "vivo": ["app_id", "app_key", "app_secret"],
    }.items():
        raw_section = config.get(provider)
        section = raw_section if isinstance(raw_section, dict) else {}
        result[provider] = {field: bool(str(section.get(field) or "").strip()) for field in fields}
    return result




def save_push_config(settings_store: Any, patch: dict[str, Any]) -> dict[str, Any]:
    """合并保存 push 配置; 空串/缺省=保留旧值, 显式 None 清除。"""
    data = getattr(settings_store, "data", {})
    current = merge_push_config(data.get(PUSH_SETTINGS_KEY), patch)
    data[PUSH_SETTINGS_KEY] = current
    settings_store.save()
    return current


def registrations_for(store: Any, user_id: str) -> dict[str, Any] | None:
    value = store.get_any(REGISTRATIONS_CACHE_NS, user_id)
    return value if isinstance(value, dict) else None


def register_registration(store: Any, user_id: str, provider: str, reg_id: str) -> dict[str, Any]:
    record = {
        "provider": provider,
        "reg_id": reg_id,
        "updated_at": time.time(),
    }
    store.set(REGISTRATIONS_CACHE_NS, user_id, record)
    return record


def unregister_registration(store: Any, user_id: str) -> None:
    store.delete(REGISTRATIONS_CACHE_NS, user_id)


def _mi_push(config: dict[str, Any], reg_id: str, title: str, description: str, bangumi_id: int) -> dict[str, Any]:
    section = config["xiaomi"]
    # restricted 包名=应用包名; notify_type 声音+振动; extra 打开详情页由客户端处理。
    return _post_form(
        "https://api.xmpush.xiaomi.com/v3/message/regid",
        {
            "registration_id": reg_id,
            "restricted_package_name": "app.aniplayer",
            "title": title,
            "description": description,
            "notify_type": 3,
            # 厂商端按 notify_id 做同位通知覆盖/合并: 必须跨进程重启稳定。
            # 内建 hash() 受 PYTHONHASHSEED 随机化, 重启后同一番剧的旧通知
            # 不再被新通知替换——改用稳定摘要。
            "notify_id": int(hashlib.sha1(f"{bangumi_id}-{title}".encode()).hexdigest()[:8], 16) % 2_000_000,
            "extra.bangumi_id": str(bangumi_id),
        },
        headers={"Authorization": f"key={section['app_secret']}"},
    )


def _oppo_token(config: dict[str, Any]) -> str:
    section = config["oppo"]
    response = _post_form(
        "https://api.push.oppomobile.com/server/v1/auth",
        {"app_key": section["app_key"], "master_secret": hashlib.sha256(section["app_master_secret"].encode()).hexdigest()},
    )
    token = (response.get("data") or {}).get("auth_token") if isinstance(response.get("data"), dict) else None
    if not token:
        raise RuntimeError(f"oppo push auth failed: {response}")
    return str(token)


def _oppo_push(config: dict[str, Any], reg_id: str, title: str, description: str, bangumi_id: int) -> dict[str, Any]:
    token = _oppo_token(config)
    message = {
        "target_type": 2,  # 单推 registration_id
        "registration_id": reg_id,
        "notification": {
            "app_message_id": f"aniplayer-{int(time.time())}",
            "title": title,
            "sub_title": "",
            "content": description,
            "click_action_type": 4,  # 打开应用内页
            "click_action_activity": "app.aniplayer/.MainActivity",
            "off_line": True,
            "off_line_ttl": 86_400,
        },
    }
    return _post_form(
        "https://api.push.oppomobile.com/server/v1/message/notification/unicast",
        {"message": json.dumps(message, ensure_ascii=False)},
        headers={"auth_token": token},
    )


def _vivo_sign(app_secret: str, timestamp: str) -> str:
    raw = f"{app_secret}{timestamp}"
    return hashlib.md5(raw.encode()).hexdigest()


def _vivo_push(config: dict[str, Any], reg_id: str, title: str, description: str, bangumi_id: int) -> dict[str, Any]:
    section = config["vivo"]
    timestamp = str(int(time.time() * 1000))
    payload = {
        "appId": int(section["app_id"]),
        "alias": [str(bangumi_id)],
        "regIds": [reg_id],
        "notification": {
            "title": title,
            "content": description,
            "skipType": 2,  # 打开应用首页
            "pushMode": 0,  # 生产
        },
    }
    return _post_json(
        "https://api-push.vivo.com.cn/message/send",
        payload,
        headers={
            "appKey": section["app_key"],
            "timestamp": timestamp,
            "sign": _vivo_sign(section["app_secret"], timestamp),
        },
    )


def forward_to_provider(
    config: dict[str, Any],
    provider: str,
    reg_id: str,
    title: str,
    description: str,
    bangumi_id: int,
) -> dict[str, Any]:
    """按通道转发一条通知; 返回厂商响应。未配置/未知通道抛 ValueError。"""
    if not provider_configured(config, provider):
        raise ValueError(f"push provider not configured: {provider}")
    if provider == "xiaomi":
        return _mi_push(config, reg_id, title, description, bangumi_id)
    if provider == "oppo":
        return _oppo_push(config, reg_id, title, description, bangumi_id)
    if provider == "vivo":
        return _vivo_push(config, reg_id, title, description, bangumi_id)
    raise ValueError(f"unknown push provider: {provider}")


def forward_feed_entries(
    settings_store: Any,
    store: Any,
    entries: list[dict[str, Any]],
    user_id: str,
) -> dict[str, Any]:
    """feed 新条目 → 用户注册的厂商通道。逐条转发; 失败静默计数不抛出。

    返回 {"attempted": n, "delivered": n, "skipped": 原因}。
    """
    config = push_config(settings_store)
    record = registrations_for(store, user_id)
    if not record:
        return {"attempted": 0, "delivered": 0, "skipped": "no-registration"}
    provider = str(record.get("provider") or "")
    reg_id = str(record.get("reg_id") or "")
    if not provider_configured(config, provider) or not reg_id:
        return {"attempted": 0, "delivered": 0, "skipped": "provider-not-configured"}
    delivered = 0
    attempted = 0
    for entry in entries:
        title = str(entry.get("title") or "追番更新")
        episodes = entry.get("episodes") or []
        if episodes:
            nums = "、".join(f"{e:g}" for e in episodes)
            description = f"第 {nums} 集已更新"
        else:
            description = "有新的剧集更新"
        attempted += 1
        try:
            forward_to_provider(config, provider, reg_id, title, description, int(entry.get("bangumi_id") or 0))
            delivered += 1
        except Exception:
            continue
    return {"attempted": attempted, "delivered": delivered, "skipped": None}

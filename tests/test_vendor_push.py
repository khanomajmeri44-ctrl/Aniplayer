"""厂商推送服务端转发: 密钥配置/直连请求形态/签名/注册存储/失败隔离。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from ab_monitor.services import vendor_push as vp


class FakeSettingsStore:
    def __init__(self, data):
        self.data = data
        self.saved = 0

    def save(self):
        self.saved += 1


class FakeCache:
    def __init__(self):
        self.rows = {}

    def set(self, ns, key, value):
        self.rows[(ns, key)] = value

    def get_any(self, ns, key):
        return self.rows.get((ns, key))

    def delete(self, ns, key):
        self.rows.pop((ns, key), None)


def sample_config():
    return {
        "xiaomi": {"app_secret": "mi-secret"},
        "oppo": {"app_key": "oppo-key", "app_master_secret": "oppo-master"},
        "vivo": {"app_id": "12345", "app_key": "vivo-key", "app_secret": "vivo-secret"},
    }


class MockVendorHandler(BaseHTTPRequestHandler):
    """按路径应答三厂商 API; 记录请求供断言。"""

    requests: list = []  # noqa: RUF012

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode()
        MockVendorHandler.requests.append({"path": self.path, "headers": dict(self.headers), "body": body})
        if self.path == "/server/v1/auth":
            payload, status = json.dumps({"code": 0, "data": {"auth_token": "oppo-token"}}), 200
        elif self.path.startswith("/v3/message/regid"):
            payload, status = json.dumps({"code": 0, "messageId": "mi-1"}), 200
        elif self.path.startswith("/server/v1/message"):
            payload, status = json.dumps({"code": 0}), 200
        elif self.path.startswith("/message/send"):
            payload, status = json.dumps({"result": 0, "desc": "请求成功", "taskId": "vivo-1"}), 200
        else:
            payload, status = json.dumps({"error": "unknown"}), 404
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload.encode())


def test_provider_configured_and_redaction():
    assert vp.provider_configured(sample_config(), "xiaomi")
    assert vp.provider_configured(sample_config(), "oppo")
    assert vp.provider_configured(sample_config(), "vivo")
    assert not vp.provider_configured({}, "xiaomi")
    partial = {"oppo": {"app_key": "k"}}
    assert not vp.provider_configured(partial, "oppo")
    redacted = vp.redacted_push_config(sample_config())
    assert redacted == {
        "xiaomi": {"app_secret": True},
        "oppo": {"app_key": True, "app_master_secret": True},
        "vivo": {"app_id": True, "app_key": True, "app_secret": True},
    }
    assert "mi-secret" not in json.dumps(redacted)


def test_save_config_merges_and_keeps_blank_as_keep():
    store = FakeSettingsStore({})
    vp.save_push_config(store, {"xiaomi": {"app_secret": "abc"}})
    assert store.data["push"]["xiaomi"]["app_secret"] == "abc"
    vp.save_push_config(store, {"xiaomi": {"app_secret": ""}})
    assert store.data["push"]["xiaomi"]["app_secret"] == "abc"
    vp.save_push_config(store, {"xiaomi": {"app_secret": None}})
    assert "app_secret" not in store.data["push"]["xiaomi"]
    assert store.saved == 3


def test_registration_roundtrip():
    store = FakeCache()
    assert vp.registrations_for(store, "u1") is None
    vp.register_registration(store, "u1", "xiaomi", "reg-1")
    record = vp.registrations_for(store, "u1")
    assert record["provider"] == "xiaomi" and record["reg_id"] == "reg-1"
    vp.unregister_registration(store, "u1")
    assert vp.registrations_for(store, "u1") is None


def test_push_config_survives_settings_refresh(tmp_path):
    """push 段必须在设置读(refresh/merge 白名单)往返中存活——曾因不在
    merge 白名单被任何一次设置读抹掉。"""
    from types import SimpleNamespace

    from ab_monitor.repositories.state import StateRepository
    from legacy_test_support import sqlite_settings_store

    import ab_bangumi_monitor as core

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    module = SimpleNamespace(_modern_original_settings_store=core.AppSettingsStore)
    store = sqlite_settings_store(module, repo, tmp_path / "settings.json")
    vp.save_push_config(store, {"vivo": {"app_id": "12345", "app_key": "k", "app_secret": "s"}})
    # 另一个 store 实例 = 另一次启动/进程: 走完整的 load+merge 路径
    other = sqlite_settings_store(module, repo, tmp_path / "settings.json")
    config = vp.push_config(other)
    assert config["vivo"]["app_id"] == "12345"
    assert vp.any_provider_configured(config) is True


def run_with_mock_server(case):
    server = HTTPServer(("127.0.0.1", 0), MockVendorHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        MockVendorHandler.requests = []
        # 把三家域名替换为本地 mock: monkeypatch 直连 opener 的 open 不可行(独立函数),
        # 这里直接 patch 模块级 _post_form/_post_json 的 URL 前缀不可行 —— 采用
        # 修改 hosts 不可行; 改为在 forward 里注入 base? 最简单: 模块级变量。
        case()
    finally:
        server.shutdown()
        server.server_close()


def test_forward_to_provider_mi_oppo_vivo(monkeypatch):
    """三厂商转发走独立直连 POST, 形态(签名/头/字段)各自正确。"""
    calls = []

    def fake_form(url, fields, headers=None):
        calls.append(("form", url, dict(fields), dict(headers or {})))
        if url.endswith("/server/v1/auth"):
            return {"code": 0, "data": {"auth_token": "oppo-token"}}
        return {"code": 0}

    def fake_json(url, payload, headers=None):
        calls.append(("json", url, dict(payload), dict(headers or {})))
        return {"result": 0}

    monkeypatch.setattr(vp, "_post_form", fake_form)
    monkeypatch.setattr(vp, "_post_json", fake_json)
    config = sample_config()

    assert vp.forward_to_provider(config, "xiaomi", "reg-mi", "标题", "第 5 集已更新", 19) == {"code": 0}
    _, url, fields, headers = calls[-1]
    assert url == "https://api.xmpush.xiaomi.com/v3/message/regid"
    assert fields["registration_id"] == "reg-mi"
    assert fields["title"] == "标题"
    assert headers["Authorization"] == "key=mi-secret"

    vp.forward_to_provider(config, "oppo", "reg-oppo", "标题", "第 5 集已更新", 19)
    auth_call, push_call = calls[-2], calls[-1]
    assert auth_call[1] == "https://api.push.oppomobile.com/server/v1/auth"
    import hashlib

    assert auth_call[2]["master_secret"] == hashlib.sha256(b"oppo-master").hexdigest()
    assert push_call[3]["auth_token"] == "oppo-token"
    message = json.loads(push_call[2]["message"])
    assert message["registration_id"] == "reg-oppo"
    assert message["notification"]["title"] == "标题"

    vp.forward_to_provider(config, "vivo", "reg-vivo", "标题", "第 5 集已更新", 19)
    _, url, payload, headers = calls[-1]
    assert url == "https://api-push.vivo.com.cn/message/send"
    assert headers["appKey"] == "vivo-key"
    assert headers["sign"] == vp._vivo_sign("vivo-secret", headers["timestamp"])
    assert payload["regIds"] == ["reg-vivo"]


def test_forward_unconfigured_raises(monkeypatch):
    monkeypatch.setattr(vp, "_post_form", lambda *a, **k: {})
    try:
        vp.forward_to_provider({}, "xiaomi", "reg", "t", "d", 1)
        raise AssertionError("expected ValueError")
    except ValueError as exc:
        assert "not configured" in str(exc)


def test_forward_feed_entries_skips_and_counts(monkeypatch):
    store = FakeCache()
    settings = FakeSettingsStore({"push": sample_config()})
    # 未注册: 跳过
    assert vp.forward_feed_entries(settings, store, [{"title": "t"}], "u1") == {
        "attempted": 0, "delivered": 0, "skipped": "no-registration",
    }
    vp.register_registration(store, "u1", "xiaomi", "reg-1")
    # 已配置: 逐条转发计数
    delivered = []
    monkeypatch.setattr(
        vp, "forward_to_provider",
        lambda config, provider, reg_id, title, desc, bid: delivered.append((provider, reg_id, title, desc, bid)),
    )
    entries = [
        {"title": "番剧A", "episodes": [5.0, 6.0], "bangumi_id": 19},
        {"title": "番剧A", "episodes": [7.0], "bangumi_id": 19},
    ]
    result = vp.forward_feed_entries(settings, store, entries, "u1")
    assert result == {"attempted": 2, "delivered": 2, "skipped": None}
    assert delivered[0] == ("xiaomi", "reg-1", "番剧A", "第 5、6 集已更新", 19)
    # 未配置该通道: 跳过
    settings.data["push"] = {}
    result = vp.forward_feed_entries(settings, store, entries[:1], "u1")
    assert result["skipped"] == "provider-not-configured"


def test_forward_failure_is_isolated(monkeypatch):
    store = FakeCache()
    settings = FakeSettingsStore({"push": sample_config()})
    vp.register_registration(store, "u1", "xiaomi", "reg-1")
    attempts = []

    def flaky(config, provider, reg_id, title, desc, bid):
        attempts.append(bid)
        if bid == 19:
            raise RuntimeError("vendor down")

    monkeypatch.setattr(vp, "forward_to_provider", flaky)
    entries = [
        {"title": "A", "episodes": [1.0], "bangumi_id": 19},
        {"title": "B", "episodes": [2.0], "bangumi_id": 20},
    ]
    result = vp.forward_feed_entries(settings, store, entries, "u1")
    assert result["attempted"] == 2 and result["delivered"] == 1
    assert attempts == [19, 20]

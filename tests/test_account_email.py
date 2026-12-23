"""邮箱绑定功能: 服务端 SMTP 配置 + 验证码发送/校验 + 绑定/解绑。"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]

CODE_BODY_RE = re.compile(r"\b(\d{6})\b")


def config_for(root: Path) -> AppConfig:
    return AppConfig(
        root_dir=root,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=root / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=root / "uploads",
        app_releases_dir=root / "app-releases",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=1,
        public_https=False,
    )


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    sent: list[tuple[str, str, str]] = []

    def fake_send(config, to_address, subject, body, html_body=None):
        sent.append((to_address, subject, body, html_body))

    from ab_monitor.api import account_email

    monkeypatch.setattr(account_email, "send_email", fake_send)
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        _ = client.app.state.runtime  # force runtime build
        client.email_sink = sent  # type: ignore[attr-defined]
        setup = client.post(
            "/api/auth/setup",
            headers={"Origin": "http://testserver"},
            json={"username": "owner", "password": "correct-password"},
        )
        assert setup.status_code == 200, setup.text
        yield client


def _configure_smtp(client: TestClient) -> None:
    saved = client.post(
        "/api/settings",
        headers={"Origin": "http://testserver"},
        json={"services": {
            "email_smtp_host": "smtp.example.com",
            "email_smtp_port": 465,
            "email_smtp_username": "no-reply@example.com",
            "email_smtp_password": "smtp-secret",
            "email_smtp_security": "ssl",
            "email_from_name": "AniPlayer",
        }},
    )
    assert saved.status_code == 200, saved.text


def _request_code(client: TestClient, email: str) -> str:
    response = client.post(
        "/api/v1/account/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": email},
    )
    assert response.status_code == 200, response.text
    match = CODE_BODY_RE.search(client.email_sink[-1][2])
    assert match, client.email_sink[-1][2]
    return match.group(1)


def test_email_binding_happy_path(client: TestClient) -> None:
    _configure_smtp(client)
    code = _request_code(client, "User@Example.com ")
    verified = client.post(
        "/api/v1/account/email/verify",
        headers={"Origin": "http://testserver"},
        json={"email": "user@example.com", "code": code},
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["email"] == "user@example.com"

    bound = client.get("/api/v1/account/email")
    assert bound.json() == {"ok": True, "email": "user@example.com", "push_enabled": False}
    state = client.get("/api/auth/state").json()
    assert state["email"] == "user@example.com"
    # 管理员用户列表只见掩码
    users = client.get("/api/users").json()
    emails = [row.get("email") for row in users.get("users") or []]
    assert emails == ["u***@example.com"]


def test_email_code_rejects_wrong_code_and_counts_attempts(client: TestClient) -> None:
    _configure_smtp(client)
    assert client.post(
        "/api/v1/account/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": "me@example.com"},
    ).status_code == 200
    bad = None
    for _attempt in range(5):
        bad = client.post(
            "/api/v1/account/email/verify",
            headers={"Origin": "http://testserver"},
            json={"email": "me@example.com", "code": "000000"},
        )
        assert bad.status_code == 400
        assert "验证码不正确" in bad.json()["detail"]
    # 5 次错误后验证码作废: 第 6 次直接拒绝
    exhausted = client.post(
        "/api/v1/account/email/verify",
        headers={"Origin": "http://testserver"},
        json={"email": "me@example.com", "code": "000000"},
    )
    assert "尝试次数过多" in exhausted.json()["detail"]
    # 次数耗尽后验证码作废: 需重新获取
    retry = client.post(
        "/api/v1/account/email/verify",
        headers={"Origin": "http://testserver"},
        json={"email": "me@example.com", "code": "000000"},
    )
    assert "请先获取验证码" in retry.json()["detail"]


def test_email_code_send_cooldown(client: TestClient) -> None:
    _configure_smtp(client)
    first = client.post(
        "/api/v1/account/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": "me@example.com"},
    )
    assert first.status_code == 200
    second = client.post(
        "/api/v1/account/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": "me@example.com"},
    )
    assert second.status_code == 429
    assert "发送太频繁" in second.json()["detail"]


def test_email_bind_rejects_email_taken_by_other_user(client: TestClient) -> None:
    _configure_smtp(client)
    created = client.post(
        "/api/users",
        headers={"Origin": "http://testserver"},
        json={"username": "second", "password": "another-pass-123", "permissions": ["monitor.view"], "daily_traffic_limit_gb": 0},
    )
    assert created.status_code == 200, created.text
    code = _request_code(client, "shared@example.com")
    verified = client.post(
        "/api/v1/account/email/verify",
        headers={"Origin": "http://testserver"},
        json={"email": "shared@example.com", "code": code},
    )
    assert verified.status_code == 200

    # 第二个用户请求同一邮箱: 发送阶段即拒绝
    admin_id = client.get("/api/auth/state").json()["user"]["id"]
    client.post(
        "/api/auth/logout",
        headers={"Origin": "http://testserver"},
    )
    login = client.post(
        "/api/auth/login",
        headers={"Origin": "http://testserver"},
        json={"username": "second", "password": "another-pass-123"},
    )
    assert login.status_code == 200
    taken = client.post(
        "/api/v1/account/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": "shared@example.com"},
    )
    assert taken.status_code == 400
    assert "已被其他账户绑定" in taken.json()["detail"]
    _ = admin_id


def test_email_unbind_clears_binding(client: TestClient) -> None:
    _configure_smtp(client)
    code = _request_code(client, "bye@example.com")
    assert client.post(
        "/api/v1/account/email/verify",
        headers={"Origin": "http://testserver"},
        json={"email": "bye@example.com", "code": code},
    ).status_code == 200
    removed = client.request(
        "DELETE",
        "/api/v1/account/email",
        headers={"Origin": "http://testserver"},
    )
    assert removed.status_code == 200
    assert client.get("/api/v1/account/email").json()["email"] == ""


def test_email_code_requires_smtp_configured(client: TestClient) -> None:
    response = client.post(
        "/api/v1/account/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": "me@example.com"},
    )
    assert response.status_code == 400
    assert "尚未配置发件邮箱" in response.json()["detail"]


def test_email_smtp_password_stays_private(client: TestClient) -> None:
    _configure_smtp(client)
    public = client.get("/api/settings").json()
    dumped = __import__("json").dumps(public)
    assert "smtp-secret" not in dumped
    services = public.get("services") or {}
    assert services.get("email_smtp_password_set") is True
    assert "email_smtp_password" not in services
    # 留空提交不清空已存密码
    keep = client.post(
        "/api/settings",
        headers={"Origin": "http://testserver"},
        json={"services": {"email_smtp_host": "smtp2.example.com"}},
    )
    assert keep.status_code == 200
    still = client.get("/api/settings").json()["services"]
    assert still.get("email_smtp_password_set") is True
    assert still.get("email_smtp_host") == "smtp2.example.com"


def test_email_code_login_flow(client: TestClient) -> None:
    """绑定邮箱后走验证码登录: 未认证发码(错误邮箱明确拒绝)→IMAP 式提码
    (此处从 sink 提取)→提交即获得会话 Cookie 并返回登录态。"""
    _configure_smtp(client)
    code = _request_code(client, "login-me@example.com")
    assert client.post(
        "/api/v1/account/email/verify",
        headers={"Origin": "http://testserver"},
        json={"email": "login-me@example.com", "code": code},
    ).status_code == 200

    # 登出, 用邮箱验证码重新登录
    client.post("/api/auth/logout", headers={"Origin": "http://testserver"})

    unknown = client.post(
        "/api/v1/auth/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": "nobody@example.com"},
    )
    assert unknown.status_code == 400
    assert "未绑定任何账户" in unknown.json()["detail"]

    sent = client.post(
        "/api/v1/auth/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": "login-me@example.com"},
    )
    assert sent.status_code == 200, sent.text
    match = CODE_BODY_RE.search(client.email_sink[-1][2])
    login_code = match.group(1)

    wrong = client.post(
        "/api/v1/auth/email/login",
        headers={"Origin": "http://testserver"},
        json={"email": "login-me@example.com", "code": "000000"},
    )
    assert wrong.status_code == 400
    assert "验证码不正确" in wrong.json()["detail"]

    # 重新拿一个新码(错误的尝试计数只针对旧码), 正确登录
    client.post(
        "/api/v1/auth/email/code",
        headers={"Origin": "http://testserver"},
        json={"email": "login-me@example.com"},
    )
    # 60 秒冷却会拦住: 直接用缓存里最后一次发码明文不可得, 改用最初正确码登录
    # —— 旧码在 login 流程中未被消费(上面失败的是 000000, attempts+1), 原码仍有效
    login = client.post(
        "/api/v1/auth/email/login",
        headers={"Origin": "http://testserver"},
        json={"email": "login-me@example.com", "code": login_code},
    )
    assert login.status_code == 200, login.text
    payload = login.json()
    assert payload["authenticated"] is True
    assert payload["email"] == "login-me@example.com"
    assert "ab_monitor_session" in login.headers.get("set-cookie", "")
    me = client.get("/api/auth/state")
    assert me.json()["authenticated"] is True
    assert me.json()["email"] == "login-me@example.com"




def test_email_push_forward_sends_once_and_dedupes(tmp_path) -> None:
    """绑定+开启推送的用户: 新集 feed 条目发一封提醒邮件; 同条目幂等去重;
    未开启推送/未绑定/SMTP 未配置均跳过。去重存储用真实 SqliteCacheAdapter,
    锁死 adapter API 契约(曾因误用 repository 的 set_cache 每次发送后抛
    AttributeError 被吞、去重层整体失效)。"""
    from ab_monitor.persistence.cache import SqliteCacheAdapter
    from ab_monitor.repositories.state import StateRepository
    from ab_monitor.services import email_push
    from ab_monitor.services.emailer import email_config_from

    class FakeAuth:
        def __init__(self, users: dict[str, dict]) -> None:
            self._users = users

        def user_by_id(self, user_id: str):
            return self._users.get(str(user_id))

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    store = SqliteCacheAdapter(repository)

    class FakeSettings:
        def private_payload(self):
            return {"services": {"email_smtp_host": "smtp.example.com", "email_smtp_port": 465,
                                 "email_smtp_username": "no-reply@example.com", "email_smtp_password": "pw",
                                 "email_smtp_security": "ssl"}}

    class NoSmtpSettings(FakeSettings):
        def private_payload(self):
            return {"services": {}}

    sent: list[tuple[str, str, str]] = []

    def fake_send(config, to_address, subject, body, html_body=None):
        sent.append((to_address, subject, body, html_body))

    entry = {"id": "rel-53-abc", "bangumi_id": 53, "title": "某番剧", "episodes": [2.0, 3.0]}
    enabled_user = {"id": "u1", "email": "fan@example.com", "email_push_enabled": True}
    settings = FakeSettings()

    # 未开启推送: 跳过
    result = email_push.forward_feed_email(
        FakeAuth({"u1": {"id": "u1", "email": "fan@example.com"}}), settings, store,
        [entry], "u1", fake_send, email_config_from,
    )
    assert result["skipped"] == "email-push-disabled"

    # SMTP 未配置: 跳过
    result = email_push.forward_feed_email(
        FakeAuth({"u1": enabled_user}), NoSmtpSettings(), store,
        [entry], "u1", fake_send, email_config_from,
    )
    assert result["skipped"] == "smtp-not-configured"

    # 开启推送: 发送, 文案含标题与集数, 并落去重标记(TTL 内有效)
    result = email_push.forward_feed_email(
        FakeAuth({"u1": enabled_user}), settings, store, [entry], "u1", fake_send, email_config_from,
    )
    assert result == {"attempted": 1, "delivered": 1, "failures": 0, "skipped": None}
    assert sent[-1][0] == "fan@example.com"
    assert "某番剧" in sent[-1][1]
    assert "第 2、3 集已更新" in sent[-1][2]
    assert sent[-1][3] and "第 2 集" in sent[-1][3] and "第 3 集" in sent[-1][3], "HTML 正文必须包含逐集列表"
    assert store.get(email_push.SENT_CACHE_NS, "u1:rel-53-abc", email_push.SENT_TTL_SECONDS) is not None

    # 同条目再次转发: 去重不重发
    result = email_push.forward_feed_email(
        FakeAuth({"u1": enabled_user}), settings, store, [entry], "u1", fake_send, email_config_from,
    )
    assert result["attempted"] == 0 and result["delivered"] == 0
    assert len(sent) == 1


def test_email_push_toggle_requires_bound_email(client: TestClient) -> None:
    # 未绑定邮箱: 开推送被拒
    refused = client.post(
        "/api/v1/account/email/push",
        headers={"Origin": "http://testserver"},
        json={"enabled": True},
    )
    assert refused.status_code == 400
    assert "请先绑定邮箱" in refused.json()["detail"]

    _configure_smtp(client)
    code = _request_code(client, "push@example.com")
    assert client.post(
        "/api/v1/account/email/verify",
        headers={"Origin": "http://testserver"},
        json={"email": "push@example.com", "code": code},
    ).status_code == 200

    enabled = client.post(
        "/api/v1/account/email/push",
        headers={"Origin": "http://testserver"},
        json={"enabled": True},
    )
    assert enabled.status_code == 200
    state = client.get("/api/v1/account/email").json()
    assert state == {"ok": True, "email": "push@example.com", "push_enabled": True}
    # auth/state 用户视图也带开关
    assert client.get("/api/auth/state").json()["user"]["email_push_enabled"] is True

    disabled = client.post(
        "/api/v1/account/email/push",
        headers={"Origin": "http://testserver"},
        json={"enabled": False},
    )
    assert disabled.status_code == 200
    assert client.get("/api/v1/account/email").json()["push_enabled"] is False


def test_email_binding_survives_auth_roundtrip_and_restart(tmp_path: Path) -> None:
    """回归(生产实锤): save_auth/load_auth 走固定列的 users 表, 旧表没有
    email 列——绑定在任意一次 save_auth(改权限/重启)后静默丢失。
    契约: 绑定与推送开关经完整 auth 持久化往返 + 新实例重建后仍在。"""
    from ab_monitor.repositories.state import StateRepository

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    auth_value = {
        "version": 1,
        "session_secret": "s" * 64,
        "users": [
            {
                "id": "u1", "username": "owner", "role": "admin", "enabled": True,
                "permissions": ["monitor.view"], "password_hash": "x",
                "created_at": "2026-09-30T00:00:00+08:00",
                "email": "keeper@example.com", "email_push_enabled": True,
            },
        ],
    }
    repo.save_auth(auth_value)
    loaded = repo.load_auth()
    user = loaded["users"][0]
    assert user["email"] == "keeper@example.com"
    assert user["email_push_enabled"] is True
    # 不带 email 的旧结构 save(如另一进程持陈旧内存)不得清掉列值之外的字段——
    # 但核心契约是: 新结构往返保留。旧进程覆盖属于数据陈旧问题, 由部署重启
    # 顺序保证(web/worker 同时重启)。
    repo.save_auth({"version": 1, "session_secret": "s" * 64, "users": [{
        "id": "u1", "username": "owner", "role": "admin", "enabled": True,
        "permissions": ["monitor.view"], "password_hash": "x",
    }]})
    reloaded = repo.load_auth()["users"][0]
    assert reloaded["email"] == ""  # 陈旧覆盖如实反映(无 email 输入)
    # 迁移: 旧库(无 email 列)升级后列存在
    old_db = tmp_path / "old.db"
    import sqlite3
    conn = sqlite3.connect(old_db)
    conn.execute("CREATE TABLE users (id VARCHAR(64) PRIMARY KEY, username VARCHAR(64), role VARCHAR(24), enabled BOOLEAN, permissions_json TEXT, password_hash TEXT, created_at VARCHAR(64), updated_at VARCHAR(64), session_epoch INTEGER NOT NULL DEFAULT 0)")
    conn.commit()
    conn.close()
    repo2 = StateRepository(old_db)
    repo2.initialize()
    columns = {row[1] for row in sqlite3.connect(old_db).execute("PRAGMA table_info(users)")}
    assert "email" in columns and "email_push_enabled" in columns


def test_verification_code_email_rich_keeps_code_prominent_and_escaped() -> None:
    """验证码图文版: 代码在纯文本与 HTML 中都独立醒目(大字距展示);
    opening 文案来自小寻语气池; minutes 与安全提示进 HTML。"""
    from ab_monitor.services.email_templates import verification_code_email_rich

    subject, plain, html = verification_code_email_rich("824117", 10, seed="fan@test")
    assert subject == "小寻的验证码"
    assert "824117" in plain
    assert 'letter-spacing:12px' in html and ">824117</span>" in html
    assert "10 分钟内有效" in html and "留意账户安全" in html
    # 代码是安全内容: 不得被 HTML 转义改变形态
    assert "&lt;" not in html.split("824117")[0].rsplit("border-radius:14px", 1)[-1]


def test_episode_update_email_rich_layout_and_fallback() -> None:
    """图文版追番提醒: HTML 含封面/篇章/逐集名称, 纯文本兜底信息一致;
    无封面/无单集名称时降级占位与集号, 不产生空节点。"""
    from ab_monitor.services.email_templates import episode_update_email_rich

    entry = {
        "id": "rel-1", "title": "葬送的芙莉莲", "episodes": [28.0, 29.0],
        "cover": "https://lain.bgm.tv/pic/cover/l/28/29.jpg",
        "installment_label": "第 1 季", "created_at": "2026-10-11T15:20:00+08:00",
        "episode_details": [{"episode": 28.0, "title": "黄金乡的公主"}, {"episode": 29.0, "title": "新的旅程"}],
    }
    subject, plain, html = episode_update_email_rich(entry, seed="rel-1")
    assert subject == "小寻提醒：《葬送的芙莉莲》第 28、29 集更新"
    assert 'src="https://lain.bgm.tv/pic/cover/l/28/29.jpg"' in html
    assert "第 1 季" in html and "共更新 2 集" in html
    assert "黄金乡的公主" in html and "新的旅程" in html
    assert "第 28 集 · 黄金乡的公主" in plain and "第 29 集 · 新的旅程" in plain
    assert "关闭邮件提醒" in html
    # 转义: 标题带 HTML 特殊字符不得注入
    evil = {**entry, "title": "<b>注入</b>"}
    _, _, evil_html = episode_update_email_rich(evil, seed="x")
    assert "<b>注入</b>" not in evil_html and "&lt;b&gt;注入&lt;/b&gt;" in evil_html

    # 降级: 无封面(非 https) → 占位块; 无单集名称 → 仅集号
    bare = {"id": "rel-2", "title": "某番", "episodes": [5], "cover": "http://insecure/x.jpg"}
    _, plain_bare, html_bare = episode_update_email_rich(bare, seed="y")
    assert "第 5 集" in plain_bare
    assert "lain.bgm.tv" not in html_bare and "📺" in html_bare
    assert '<td style="padding:7px 0 7px 10px;font-size:14px;color:#1f2430;">第 5 集</td>' in html_bare, "无名称时单集行只显示集号"


def test_send_email_builds_multipart_alternative_when_html_present(tmp_path) -> None:
    """send_email 带 html_body: multipart/alternative(纯文本+HTML 两个部分);
    无 html_body: 保持纯文本, 不影响验证码邮件。"""
    import email

    from ab_monitor.services.emailer import EmailConfig, send_email

    config = EmailConfig(host="smtp.test", port=465, username="u", password="p",
                         security="ssl", from_address="no-reply@test", from_name="小寻")
    captured = {}
    import ab_monitor.services.emailer as emailer_module

    def fake_send_once(cfg, to, message):
        captured["message"] = message

    original = emailer_module._smtp_send_once
    emailer_module._smtp_send_once = fake_send_once
    try:
        send_email(config, "fan@test", "主题", "纯文本", "<p>HTML</p>")
        message = email.message_from_string(captured["message"].as_string())
        assert message.is_multipart()
        parts = [part.get_content_type() for part in message.walk()]
        assert "text/plain" in parts and "text/html" in parts
        send_email(config, "fan@test", "验证码主题", "123456")
        single = email.message_from_string(captured["message"].as_string())
        assert not single.is_multipart() and single.get_content_type() == "text/plain"
    finally:
        emailer_module._smtp_send_once = original


@pytest.mark.parametrize(
    ("path", "bucket", "limit", "fields"),
    [
        ("/api/v1/auth/email/code", "email-code", 10, {}),
        ("/api/v1/auth/email/login", "email-login", 20, {"code": "123456"}),
        ("/api/v1/register/email-code", "register-code", 10, {"invite_code": "DEMO"}),
        ("/api/v1/register", "register", 20, {
            "invite_code": "DEMO", "code": "123456", "username": "fixture-user", "password": "fixture-only",
        }),
    ],
)
def test_email_requests_stop_before_side_effects_when_denied(client, monkeypatch, path, bucket, limit, fields):
    from ab_monitor.services.rate_limit import SlidingWindowLimiter

    original = SlidingWindowLimiter.check
    observed = []

    def deny(self, key, count, window, now=None):
        if key.partition(":")[0] == bucket:
            observed.append((key, count, window))
            return False, 97
        return original(self, key, count, window, now)

    def unexpected(*args, **kwargs):
        pytest.fail("denied request accessed account or invitation data")

    rt = client.app.state.runtime
    monkeypatch.setattr(SlidingWindowLimiter, "check", deny)
    for owner, name in ((rt.repository, "consume_invite"), (rt.repository, "probe_invite"),
                        (rt.repository, "get_cache_entry"), (rt.web_auth, "user_by_email")):
        monkeypatch.setattr(type(owner), name, unexpected)
    response = client.post(path, json={"email": "member@example.com", **fields},
                           headers={"Origin": "http://testserver"})
    assert response.status_code == 429
    assert response.headers["Retry-After"] == "97"
    assert observed == [(f"{bucket}:testclient", limit, 3600)]
    assert client.email_sink == []

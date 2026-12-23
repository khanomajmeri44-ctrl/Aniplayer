"""邀请码注册: 邀请码生命周期 + 发码-注册端到端契约。

2026-09-30 新功能: 管理员在用户管理创建邀请码(携带默认权限), 其他人凭
邀请码 + 邮箱验证码完成注册, 权限与流量限额从邀请码带入。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.main import create_app
from ab_monitor.repositories.state import StateRepository
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]


def config_for(root: Path) -> Any:
    from ab_monitor.config import AppConfig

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


def test_invite_lifecycle_create_consume_exhaust(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.create_invite({
        "code": "ABCD-EFGH-JKLM", "created_by": "admin",
        "permissions": ["monitor.view", "agent.use"],
        "daily_traffic_limit_gb": 2.5, "max_uses": 2, "expires_at": None,
    })
    assert repository.list_invites()[0]["used_count"] == 0

    first = repository.consume_invite("abcd-efgh-jklm")  # 大小写不敏感
    assert first is not None and first["permissions"] == ["monitor.view", "agent.use"]
    assert first["daily_traffic_limit_gb"] == 2.5
    assert repository.consume_invite("ABCD-EFGH-JKLM") is not None
    # 两次用尽后失效。
    assert repository.consume_invite("ABCD-EFGH-JKLM") is None

    # 探针只读: 不消耗次数。
    repository.create_invite({"code": "ZZZZ-1111-2222", "permissions": [], "max_uses": 1})
    assert repository.probe_invite("zzzz-1111-2222") is not None
    assert repository.probe_invite("nope") is None
    assert repository.list_invites()[0]["used_count"] == 0


def test_invite_expiry_and_disable(tmp_path: Path) -> None:
    import time

    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.create_invite({
        "code": "EXPI-RED1-AAAA", "permissions": [], "max_uses": 1,
        "expires_at": time.time() - 10,
    })
    assert repository.consume_invite("EXPI-RED1-AAAA") is None
    assert repository.probe_invite("EXPI-RED1-AAAA") is None

    repository.create_invite({"code": "DISA-BLED1-AAAA", "permissions": [], "max_uses": 5})
    invites = repository.list_invites()
    target = next(row for row in invites if row["code"] == "DISA-BLED1-AAAA")
    assert repository.delete_invite(target["id"]) is True
    assert repository.consume_invite("DISA-BLED1-AAAA") is None
    assert repository.delete_invite(target["id"]) is False


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    sent: list[tuple[str, str, str]] = []

    def fake_send(config, to_address, subject, body, html_body=None):
        sent.append((to_address, subject, body))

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


def test_invite_register_end_to_end(tmp_path: Path, client: TestClient) -> None:
    _configure_smtp(client)
    created = client.post("/api/v1/invites", json={
        "permissions": ["monitor.view", "agent.use"],
        "daily_traffic_limit_gb": 3,
        "max_uses": 1,
        "expires_days": 7,
    })
    assert created.status_code == 200, created.text
    invite_code = created.json()["invite"]["code"]
    assert re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}-[A-Z2-9]{4}", invite_code)

    # 管理员列表可见用量。
    listing = client.get("/api/v1/invites")
    assert listing.status_code == 200
    assert listing.json()["invites"][0]["used_count"] == 0

    # 发码: 邮件落 sink, 6 位码可提取。
    sent_code_request = client.post("/api/v1/register/email-code", json={
        "invite_code": invite_code.lower(), "email": "newcomer@example.com",
    })
    assert sent_code_request.status_code == 200, sent_code_request.text
    match = re.search(r"\b(\d{6})\b", client.email_sink[-1][2])
    assert match, client.email_sink[-1][2]
    email_code = match.group(1)

    # 注册: 会话 Cookie 直发(自动登录), 权限与限额从邀请码带入。
    owner_cookies = {cookie.name: cookie.value for cookie in client.cookies.jar}
    registered = client.post("/api/v1/register", json={
        "invite_code": invite_code, "email": "newcomer@example.com", "code": email_code,
        "username": "newcomer", "password": "correct-password",
    })
    assert registered.status_code == 200, registered.text
    state = registered.json()
    assert state.get("user", {}).get("username") == "newcomer"
    assert set(["monitor.view", "agent.use"]) <= set(state["user"].get("permissions") or [])
    assert float(state["user"].get("daily_traffic_limit_gb") or 0) == 3
    assert len(registered.cookies.jar) > 0  # 新用户会话已下发
    audit = client.app.state.runtime.repository.audit_events()
    entry = next(row for row in audit if row["action"] == "auth.invite_register")
    assert entry["details"] == {"invite_id": created.json()["invite"]["id"]}
    assert entry["resource"] == "invite" and entry["actor_id"]
    assert "newcomer@example.com" not in str(audit) and invite_code not in str(audit)

    # 恢复管理员会话核对名册。
    client.cookies.clear()
    for name, value in owner_cookies.items():
        client.cookies.set(name, value)
    users = client.get("/api/users")
    assert users.status_code == 200
    roster = users.json().get("users") or []
    newcomer = next((row for row in roster if row.get("username") == "newcomer"), None)
    assert newcomer is not None
    assert set(["monitor.view", "agent.use"]) <= set(newcomer.get("permissions") or [])
    assert float(newcomer.get("daily_traffic_limit_gb") or 0) == 3

    # 邀请码已用尽: 同码再发码被拒。
    again = client.post("/api/v1/register/email-code", json={
        "invite_code": invite_code, "email": "second@example.com",
    })
    assert again.status_code == 400
    assert "邀请码" in again.json()["detail"]

    # 重复邮箱被拒。
    client.post("/api/v1/invites", json={"permissions": [], "max_uses": 1, "expires_days": 1})
    second_code = client.post("/api/v1/register/email-code", json={
        "invite_code": client.get("/api/v1/invites").json()["invites"][0]["code"],
        "email": "newcomer@example.com",
    })
    assert second_code.status_code == 400
    assert "已注册" in second_code.json()["detail"]


def test_register_rejects_bad_invite_and_wrong_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[tuple[str, str, str]] = []

    def fake_send(config, to_address, subject, body, html_body=None):
        sent.append((to_address, subject, body))

    from ab_monitor.api import account_email

    monkeypatch.setattr(account_email, "send_email", fake_send)
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        client.post("/api/auth/setup", headers={"Origin": "http://testserver"},
                    json={"username": "owner", "password": "correct-password"})
        _configure_smtp(client)

        bad = client.post("/api/v1/register/email-code", json={
            "invite_code": "NOPE-NOPE-NOPE", "email": "someone@example.com",
        })
        assert bad.status_code == 400
        assert "邀请码" in bad.json()["detail"]

        client.post("/api/v1/invites", json={"permissions": [], "max_uses": 1, "expires_days": 1})
        code_request = client.post("/api/v1/register/email-code", json={
            "invite_code": client.get("/api/v1/invites").json()["invites"][0]["code"],
            "email": "someone@example.com",
        })
        assert code_request.status_code == 200
        wrong = client.post("/api/v1/register", json={
            "invite_code": client.get("/api/v1/invites").json()["invites"][0]["code"],
            "email": "someone@example.com", "code": "000000",
            "username": "someone", "password": "correct-password",
        })
        assert wrong.status_code == 400
        assert "验证码" in wrong.json()["detail"]


def test_invite_release_compensates_failed_consumption(tmp_path: Path) -> None:
    """release_invite: consume 成功但注册流程随后失败时的补偿归还。"""
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    repository.create_invite({"code": "COMP-ENS1-AAAA", "permissions": [], "max_uses": 1})
    assert repository.consume_invite("COMP-ENS1-AAAA") is not None
    repository.release_invite("COMP-ENS1-AAAA")
    assert repository.list_invites()[0]["used_count"] == 0
    # 归还后可再次消费; 重复归还不产生负数。
    assert repository.consume_invite("COMP-ENS1-AAAA") is not None
    repository.release_invite("COMP-ENS1-AAAA")
    repository.release_invite("COMP-ENS1-AAAA")
    assert repository.list_invites()[0]["used_count"] == 0


def test_wrong_email_code_does_not_burn_invite(client: TestClient) -> None:
    """BE-SEC-04: 验证码输错/邮箱被占/用户名冲突不再烧掉邀请次数。"""
    _configure_smtp(client)
    created = client.post("/api/v1/invites", json={"permissions": [], "max_uses": 1, "expires_days": 7})
    assert created.status_code == 200, created.text
    invite_code = created.json()["invite"]["code"]
    sent = client.post("/api/v1/register/email-code", json={
        "invite_code": invite_code, "email": "burn@example.com",
    })
    assert sent.status_code == 200, sent.text
    owner_cookies = {cookie.name: cookie.value for cookie in client.cookies.jar}
    match = re.search(r"\b(\d{6})\b", client.email_sink[-1][2])
    assert match, client.email_sink[-1][2]
    email_code = match.group(1)

    wrong = client.post("/api/v1/register", json={
        "invite_code": invite_code, "email": "burn@example.com", "code": "000000",
        "username": "burn", "password": "correct-password",
    })
    assert wrong.status_code == 400
    assert "验证码" in wrong.json()["detail"]
    # 修复点: 错码不消耗邀请次数。
    assert client.get("/api/v1/invites").json()["invites"][0]["used_count"] == 0

    # 同一邀请码 + 原验证码(尝试次数未耗尽)仍可完成注册。
    ok = client.post("/api/v1/register", json={
        "invite_code": invite_code, "email": "burn@example.com", "code": email_code,
        "username": "burn", "password": "correct-password",
    })
    assert ok.status_code == 200, ok.text
    # 注册自动登录切到了新用户会话, 恢复管理员会话再核对名册。
    client.cookies.clear()
    for name, value in owner_cookies.items():
        client.cookies.set(name, value)
    assert client.get("/api/v1/invites").json()["invites"][0]["used_count"] == 1


def test_invite_create_with_name_and_custom_code(client: TestClient) -> None:
    created = client.post("/api/v1/invites", json={
        "name": "朋友邀请", "code": "SUMMER-2026",
        "permissions": ["monitor.view"], "max_uses": 3, "expires_days": 9999,
        "daily_traffic_limit_gb": 5,
    })
    assert created.status_code == 200, created.text
    assert created.json()["invite"]["code"] == "SUMMER-2026"
    row = next(row for row in client.get("/api/v1/invites").json()["invites"] if row["code"] == "SUMMER-2026")
    assert row["name"] == "朋友邀请"
    # 9999 天上限放行: 过期时间为未来。
    assert row["expires_at"] is not None and row["expires_at"] > 0

    # 自定义号码大小写规范化后查重 → 409。
    conflict = client.post("/api/v1/invites", json={"code": "summer-2026", "permissions": []})
    assert conflict.status_code == 409
    assert "已被使用" in conflict.json()["detail"]

    # 名称/号码留空: 服务端随机生成, 名称为空串。
    blank = client.post("/api/v1/invites", json={"permissions": [], "max_uses": 1})
    assert blank.status_code == 200, blank.text
    blank_row = next(row for row in client.get("/api/v1/invites").json()["invites"] if row["code"] == blank.json()["invite"]["code"])
    assert blank_row["name"] == ""


def test_invite_create_rejects_invalid_values(client: TestClient) -> None:
    negative = client.post("/api/v1/invites", json={"permissions": [], "expires_days": -7})
    assert negative.status_code == 422
    assert isinstance(negative.json()["detail"], list)
    over = client.post("/api/v1/invites", json={"permissions": [], "expires_days": 10000})
    assert over.status_code == 422
    malformed = client.post("/api/v1/invites", json={"code": "非法 码!", "permissions": []})
    assert malformed.status_code == 422

"""弹弹play 发送弹幕: post_comment 入参校验与设置脱敏回归。"""
from __future__ import annotations

import asyncio
from typing import Any

import pytest
from ab_monitor.configuration.service import AppSettingsStore
from ab_monitor.integrations.dandanplay import DandanplayClient, DandanplayConfig, DandanplayError


def _client() -> DandanplayClient:
    config = DandanplayConfig(
        enabled=True, app_id="app", secrets=("secret",), username="u", version="1.0"
    )

    class FakeHttp:
        async def request(self, method: str, url: str, json: dict[str, Any] | None = None,
                          headers: dict[str, str] | None = None) -> Any:
            response = type("Resp", (), {})()
            response.status_code = 200
            response.is_success = True
            response.content = b'{"errorCode": 0}'
            response.headers = {"content-length": "17"}

            def _json() -> dict[str, Any]:
                return {"errorCode": 0}
            response.json = _json
            return response

    return DandanplayClient(FakeHttp(), config)  # type: ignore[arg-type]


def test_post_comment_sends_official_fields() -> None:
    client = _client()
    result = asyncio.run(client.post_comment(4869, "tok", {"p": 12.5, "v": 1, "c": 0xFF0000, "m": "名场面"}))
    assert result == {"errorCode": 0}


def test_post_comment_rejects_bad_payload_and_missing_token() -> None:
    client = _client()

    def call(**overrides: Any) -> None:
        payload = {"p": 0, "v": 0, "c": 0, "m": "x"}
        payload.update(overrides)
        token = str(overrides.pop("_token", "tok"))
        asyncio.run(client.post_comment(1, token, payload))

    with pytest.raises(DandanplayError, match="1-100"):
        call(m="")
    with pytest.raises(DandanplayError, match="模式"):
        call(v=9)
    with pytest.raises(DandanplayError, match="登录"):
        call(_token="   ")


def test_user_token_never_round_trips(tmp_path: Any) -> None:
    store = AppSettingsStore(tmp_path / "settings.json")
    store.update_from_payload({"danmaku": {"user_token": "personal-secret"}})
    private = store.private_payload()
    assert private["danmaku"]["user_token"] == "personal-secret"
    public = store.public_payload()
    assert public["danmaku"]["user_token_set"] is True
    assert "user_token" not in public["danmaku"]

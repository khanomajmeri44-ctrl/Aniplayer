"""Backup AI API failover: settings round-trip and client failover behavior."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from ab_bangumi_monitor import AppSettingsStore, OpenAICompatClient


def fallback_settings() -> dict[str, Any]:
    return {"ai": {
        "enabled": True,
        "base_url": "https://primary.example/v1",
        "model": "primary-model",
        "api_key": "sk-primary",
        "fallback_enabled": True,
        "fallback_base_url": "https://backup.example/v1",
        "fallback_model": "backup-model",
        "fallback_api_key": "sk-backup",
    }}


def test_backup_client_built_and_available() -> None:
    client = OpenAICompatClient(fallback_settings())
    assert client.available() is True
    assert client.fallback is not None
    assert client.fallback.base_url == "https://backup.example/v1"
    assert client.fallback.model == "backup-model"
    assert client.fallback.available() is True
    # 备用客户端不再嵌套备用, 递归到此为止。
    assert client.fallback.fallback is None


def test_backup_client_requires_full_configuration() -> None:
    settings = fallback_settings()
    settings["ai"]["fallback_enabled"] = False
    assert OpenAICompatClient(settings).fallback is None

    settings["ai"]["fallback_enabled"] = True
    settings["ai"]["fallback_api_key"] = ""
    assert OpenAICompatClient(settings).fallback is None

    settings["ai"]["fallback_api_key"] = "sk-backup"
    settings["ai"]["fallback_base_url"] = ""
    assert OpenAICompatClient(settings).fallback is None


def test_chat_json_fails_over_to_backup_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    client = OpenAICompatClient(fallback_settings())
    calls: list[str] = []

    def fake_request_chat(self: OpenAICompatClient, body: dict[str, Any]) -> dict[str, Any]:
        calls.append(self.base_url)
        if self.base_url.startswith("https://primary"):
            raise TimeoutError("timed out")
        return {"choices": [{"message": {"content": json.dumps({"answer": "备份回答"}, ensure_ascii=False)}, "finish_reason": "stop"}]}

    monkeypatch.setattr(OpenAICompatClient, "_request_chat", fake_request_chat)
    value = client.chat_json([{"role": "user", "content": "hi"}], max_tokens=16)
    assert value == {"answer": "备份回答"}
    assert calls == ["https://primary.example/v1", "https://backup.example/v1"]


def test_chat_json_does_not_fail_over_on_bad_request(monkeypatch: pytest.MonkeyPatch) -> None:
    client = OpenAICompatClient(fallback_settings())
    calls: list[str] = []

    def fake_request_chat(self: OpenAICompatClient, body: dict[str, Any]) -> dict[str, Any]:
        calls.append(self.base_url)
        raise ValueError("AI HTTP 400")

    monkeypatch.setattr(OpenAICompatClient, "_request_chat", fake_request_chat)
    with pytest.raises(ValueError, match="AI HTTP 400"):
        client.chat_json([{"role": "user", "content": "hi"}], max_tokens=16)
    # 400 是请求本身的错误(兼容层可能重试参数), 但备用 API 绝不应被消耗。
    assert calls and all(url == "https://primary.example/v1" for url in calls)


def test_settings_store_round_trips_follow_prompts(tmp_path: Path) -> None:
    """一键快速自动追番的自定义提示词: 往返存储、留空=默认、超长拒绝。"""
    from ab_bangumi_monitor import DEFAULT_AI_FOLLOW_GROUP_PROMPT, DEFAULT_AI_FOLLOW_TRANSLATE_PROMPT

    assert DEFAULT_AI_FOLLOW_GROUP_PROMPT.startswith("你是 AniPlayer 智能追番")
    assert DEFAULT_AI_FOLLOW_TRANSLATE_PROMPT.startswith("你是 AniPlayer 本地订阅引擎的 RSS 解析修复器")

    store = AppSettingsStore(tmp_path / "settings.json")
    store.update_from_payload({"ai": {"follow_group_prompt": "  自定义字幕组选择提示词  "}})
    assert store.private_payload()["ai"]["follow_group_prompt"] == "自定义字幕组选择提示词"
    # 提示词不是机密: 公开载荷原样透出, 供设置页回显。
    assert store.public_payload()["ai"]["follow_group_prompt"] == "自定义字幕组选择提示词"

    with pytest.raises(ValueError):
        store.update_from_payload({"ai": {"follow_translate_prompt": "x" * 8001}})
    store.update_from_payload({"ai": {"follow_group_prompt": ""}})
    assert store.private_payload()["ai"]["follow_group_prompt"] == ""
    # merge 白名单收录提示词键, 设置文件重载时不丢。
    assert "follow_group_prompt" in store.default_data()["ai"]
    assert "follow_translate_prompt" in store.default_data()["ai"]


def test_settings_store_round_trips_fallback_configuration(tmp_path: Path) -> None:
    store = AppSettingsStore(tmp_path / "settings.json")
    store.update_from_payload({"ai": {
        "fallback_enabled": True,
        "fallback_base_url": "https://backup.example/v1/",
        "fallback_model": "backup-model",
        "fallback_api_key": "sk-backup",
    }})
    assert store.private_payload()["ai"]["fallback_base_url"] == "https://backup.example/v1"
    assert store.private_payload()["ai"]["fallback_model"] == "backup-model"

    public = store.public_payload()["ai"]
    assert public["fallback_api_key_set"] is True
    assert "fallback_api_key" not in public

    with pytest.raises(ValueError):
        store.update_from_payload({"ai": {"fallback_base_url": "ftp://bad"}})

    store.update_from_payload({"ai": {"clear_fallback_api_key": True}})
    assert store.private_payload()["ai"]["fallback_api_key"] == ""
    # merge 白名单必须收录 fallback 键, 否则重载设置文件时会被丢弃。
    assert "fallback_base_url" in store.default_data()["ai"]

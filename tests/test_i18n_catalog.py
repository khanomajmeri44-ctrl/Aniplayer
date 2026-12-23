"""i18n 目录契约(B1):四语键位对齐、占位符一致、协议 JSON 键归属。

前端对应约束:tsc Record<MessageKey,string> 静态保证 + i18n/index.test.ts
运行时键位对齐测试。本文件是后端侧的同一契约。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from ab_monitor.i18n import (
    DEFAULT_LOCALE,
    LOCALES,
    locale_from_accept_language,
    normalize_locale,
    resolve_locale,
    t,
)
from ab_monitor.i18n.catalog import MESSAGES, PARAM_SPECS

PLACEHOLDER = re.compile(r"\{(\w+)\}")
PROTOCOL_PATH = Path(__file__).resolve().parents[1] / "docs" / "contracts" / "i18n-protocol.json"


def test_catalog_locales_complete() -> None:
    assert set(LOCALES) == set(MESSAGES), "每个支持语言都必须有目录"
    for locale in LOCALES:
        assert MESSAGES[locale], f"{locale} 目录为空"


def test_catalog_key_parity() -> None:
    source = set(MESSAGES[DEFAULT_LOCALE])
    for locale in LOCALES:
        assert set(MESSAGES[locale]) == source, f"{locale} 键位与源目录不一致"


def test_catalog_placeholder_parity() -> None:
    for key, template in MESSAGES[DEFAULT_LOCALE].items():
        expected = sorted(PLACEHOLDER.findall(str(template)))
        for locale in LOCALES:
            actual = sorted(PLACEHOLDER.findall(str(MESSAGES[locale][key])))
            assert actual == expected, f"{locale}:{key} 占位符与源目录不一致"


def test_param_specs_declared_for_placeholders() -> None:
    for key, template in MESSAGES[DEFAULT_LOCALE].items():
        placeholders = set(PLACEHOLDER.findall(str(template)))
        declared = PARAM_SPECS.get(key, set())
        if placeholders:
            assert declared == placeholders, f"{key} 声明参数表 {declared} 与占位符 {placeholders} 不一致"
        else:
            assert key not in PARAM_SPECS, f"{key} 无占位符却声明了参数表"


def test_t_renders_params_and_falls_back() -> None:
    assert t("jobs.subscribe.title", "zh-Hans", title="葬送") == "追番：葬送"
    assert t("jobs.subscribe.title", "en", title="Frieren") == "Follow: Frieren"
    assert t("jobs.canceled", "ja") == "タスクをキャンセルしました。"
    # 缺键回退源目录,再缺回退键名。
    assert t("jobs.canceled", "zh-Hant") == "任務已取消。"
    assert t("not.a.key") == "not.a.key"


def test_resolve_locale_priority_and_variants() -> None:
    assert resolve_locale(x_ui_locale="ja") == "ja"
    assert resolve_locale(x_ui_locale="klingon") == DEFAULT_LOCALE  # 仅 4 精确值
    assert resolve_locale(x_ui_locale=None, ui_locale="en") == "en"
    # Accept-Language:q 值优先 + 地区变体归并。
    assert resolve_locale(accept_language="zh-TW,zh;q=0.8,en;q=0.9") == "zh-Hant"
    assert resolve_locale(accept_language="en-US,en;q=0.9,zh-CN;q=0.8") == "en"
    assert resolve_locale(accept_language="fr-FR,de;q=0.5") == DEFAULT_LOCALE
    assert locale_from_accept_language("zh;q=0.9,ja;q=1.0") == "ja"
    assert normalize_locale("zh-Hans") == "zh-Hans"
    assert normalize_locale("zh") is None


def test_protocol_contract_keys_exist() -> None:
    """docs/contracts/i18n-protocol.json 声明的键必须同时存在于后端目录
    (前端契约测试检查前端目录一侧)。"""
    if not PROTOCOL_PATH.exists():
        pytest.skip("i18n-protocol.json 尚未生成（前端契约批）")
    protocol = json.loads(PROTOCOL_PATH.read_text(encoding="utf-8"))
    for code in protocol.get("error_codes", []):
        assert code in MESSAGES[DEFAULT_LOCALE], f"协议错误码 {code} 不在后端目录"
    for key in protocol.get("job_message_keys", []):
        assert key in MESSAGES[DEFAULT_LOCALE], f"协议任务键 {key} 不在后端目录"

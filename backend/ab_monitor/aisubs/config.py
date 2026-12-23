"""aisubs 设置解析: `aisubs.*` 命名空间 -> 不可变配置对象。

键的默认值与校验归 configuration/service.py 所有; 本模块只负责把已保存的
payload 收敛成强类型配置, 供 ASR/流水线读取。API Key 永不出现在任何公开
视图(public_payload 已脱敏为 `api_key_set`)。
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from ..rules.asr_providers import (
    ASR_PROVIDER_DEFAULTS,
    DEFAULT_ASR_PROVIDER,
    MAX_ASR_MODELS,
    asr_provider_values,
    sanitize_asr_model_entries,
)
from ..rules.fonts import (
    DEFAULT_FONT_FAMILY,
    resolve_font_family,
    sanitize_font_family,
    sanitize_fonts,
)


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _clamp_float(value: Any, default: float, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number:  # NaN
        return default
    return max(low, min(high, number))


@dataclass(frozen=True, slots=True)
class AiSubsConfig:
    enabled: bool = False
    provider: str = DEFAULT_ASR_PROVIDER
    base_url: str = ASR_PROVIDER_DEFAULTS[DEFAULT_ASR_PROVIDER].base_url
    model: str = ASR_PROVIDER_DEFAULTS[DEFAULT_ASR_PROVIDER].model
    api_key: str = ""
    # 默认优化日语番剧, 但架构不写死: 任意 BCP-47 短码或 "auto"。
    language: str = "ja"
    # 单次上传的音频分段(秒)与相邻段重叠(秒); 重叠区在合并时按词级时间戳去重。
    segment_seconds: int = 600
    overlap_seconds: float = 1.5
    # 同一用户并行生成中的任务上限。
    per_user_active_limit: int = 2
    # 全局同时执行的 AI 字幕任务上限(独立于 worker 总并发)。
    max_concurrent: int = 1
    # 单次 ASR HTTP 请求超时与有限重试次数。
    request_timeout: float = 420.0
    max_retries: int = 3
    # 小寻分批翻译的每批字幕条数。
    translate_batch_size: int = 28
    # 生成双语 ASS 使用的字体: font_family 是所有语言的默认字体,
    # fonts 按语言覆盖(中文译文行固定取 zh, 原文行取实际音轨语言)。
    font_family: str = DEFAULT_FONT_FAMILY
    fonts: Mapping[str, str] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        return bool(self.api_key and self.model and self.base_url)

    def font_for(self, language: Any) -> str:
        return resolve_font_family(self.fonts, language, self.font_family)


def configured(config: AiSubsConfig) -> bool:
    return bool(config.enabled and config.usable)


def resolve_config(payload: Mapping[str, Any] | None) -> AiSubsConfig:
    values = payload if isinstance(payload, Mapping) else {}
    provider, base_url, model = asr_provider_values({}, values)
    language = str(values.get("language") or "ja").strip().lower()[:12] or "ja"
    return AiSubsConfig(
        enabled=bool(values.get("enabled")),
        provider=provider,
        base_url=base_url,
        model=model,
        api_key=str(values.get("api_key") or ""),
        language=language,
        segment_seconds=_clamp_int(values.get("segment_seconds"), 600, 60, 1800),
        overlap_seconds=_clamp_float(values.get("overlap_seconds"), 1.5, 0.5, 5.0),
        per_user_active_limit=_clamp_int(values.get("per_user_active_limit"), 2, 1, 20),
        max_concurrent=_clamp_int(values.get("max_concurrent"), 1, 1, 4),
        request_timeout=_clamp_float(values.get("request_timeout"), 420.0, 30.0, 1800.0),
        max_retries=_clamp_int(values.get("max_retries"), 3, 0, 6),
        translate_batch_size=_clamp_int(values.get("translate_batch_size"), 28, 8, 60),
        font_family=sanitize_font_family(values.get("font_family"), DEFAULT_FONT_FAMILY),
        fonts=sanitize_fonts(values.get("fonts")),
    )


class AsrModelCard(NamedTuple):
    """一张语音识别模型卡片: 清单条目的 id/启用位 + 解析后的强类型配置。"""

    id: str
    enabled: bool
    config: AiSubsConfig


def resolve_config_cards(payload: Mapping[str, Any] | None) -> list[AsrModelCard]:
    """逐卡解析 aisubs.providers(不按启用过滤、不去重); 清单缺失时为顶层单模型。

    供「测试连接」逐模型验证: 每张卡片(含未启用)都要能独立拿到自己的配置。
    """
    values = payload if isinstance(payload, Mapping) else {}
    entries = values.get("providers")
    if isinstance(entries, list) and entries:
        try:
            sanitized = sanitize_asr_model_entries(entries, entries)
        except ValueError:
            # 存储侧异常数据不应拖垮任务执行: 静默回退顶层单模型配置。
            sanitized = []
        cards: list[AsrModelCard] = []
        for entry in sanitized:
            sub_values = dict(values)
            sub_values["provider"] = entry["provider"]
            sub_values["base_url"] = entry["base_url"]
            sub_values["model"] = entry["model"]
            sub_values["api_key"] = entry["api_key"]
            cards.append(AsrModelCard(str(entry["id"]), bool(entry.get("enabled")), resolve_config(sub_values)))
        if cards:
            return cards
    return [AsrModelCard("", True, resolve_config(values))]


def resolve_config_chain(payload: Mapping[str, Any] | None) -> list[AiSubsConfig]:
    """解析有序多模型识别链(主模型在前)。

    - aisubs.providers 有序清单存在且含可用条目时, 按「启用」过滤依次展开;
      每条与顶层共享语言/分段/并发等设置, 仅 provider/base_url/model/api_key
      各自独立; (provider, base_url, model) 完全相同的重复条目只保留首个。
    - 清单缺失/为空/全部不可用时, 回退顶层单模型旧配置(历史设置无需迁移)。
    """
    chain: list[AiSubsConfig] = []
    seen: set[tuple[str, str, str]] = set()
    for card in resolve_config_cards(payload):
        if not card.enabled:
            continue
        identity = (card.config.provider, card.config.base_url, card.config.model)
        if not card.config.usable or identity in seen:
            continue
        seen.add(identity)
        chain.append(card.config)
        if len(chain) >= MAX_ASR_MODELS:
            break
    return chain or [resolve_config(payload if isinstance(payload, Mapping) else {})]

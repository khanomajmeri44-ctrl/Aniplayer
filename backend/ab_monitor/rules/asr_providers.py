"""Default endpoints and models for the AI subtitle transcription providers.

AI 自动字幕语音识别的平台注册表(声明式数据层):
- ASR_PROVIDER_DEFAULTS: 各平台默认 Base URL 与推荐模型;
- ASR_PROVIDER_LABELS: 设置界面展示用中文名;
- sanitize_asr_model_entries: aisubs.providers 有序多模型清单的清洗器
  (configuration 写路径与 aisubs/config 读路径共用, 保证两侧同构);
- asr_provider_values: 顶层 provider/base_url/model 三元组的解析与联动。

默认值联动是通用规则: 切换 provider 后, 若 base_url/model 为空或仍等于
「另一家平台的默认值」(切平台没换值), 自动落到当前平台的默认值; 显式
自定义值永远保留。原 elevenlabs/openrouter 特判是本规则的二元特例。
"""
from __future__ import annotations

import re
import secrets
import urllib.parse
from collections.abc import Mapping
from typing import NamedTuple


class AsrProviderDefaults(NamedTuple):
    base_url: str
    model: str


DEFAULT_ASR_PROVIDER = "openrouter"
ASR_PROVIDER_DEFAULTS = {
    "openrouter": AsrProviderDefaults("https://openrouter.ai/api/v1", "microsoft/mai-transcribe-2"),
    "elevenlabs": AsrProviderDefaults("https://api.elevenlabs.io/v1", "scribe_v3"),
    # 2026-12-13 试诊批次新增: 各平台文件转写契约均经短样本实测或官方文档核验。
    "deepgram": AsrProviderDefaults("https://api.deepgram.com/v1", "nova-3"),
    "speechmatics": AsrProviderDefaults("https://eu1.asr.api.speechmatics.com/v2", "enhanced"),
    "assemblyai": AsrProviderDefaults("https://api.assemblyai.com/v2", "assemblyai-stt-3-7"),
    "groq": AsrProviderDefaults("https://api.groq.com/openai/v1", "whisper-large-v3"),
    "vercel": AsrProviderDefaults("https://ai-gateway.vercel.sh/v4/ai", "microsoft/mai-transcribe-2.5"),
}

ASR_PROVIDER_LABELS = {
    "openrouter": "OpenRouter（聚合平台，默认）",
    "elevenlabs": "ElevenLabs Scribe（直连，支持说话人分离）",
    "deepgram": "Deepgram Nova-3（直连，支持说话人分离）",
    "speechmatics": "Speechmatics 批量转写（直连，支持说话人分离）",
    "assemblyai": "AssemblyAI STT 3.7（直连，支持说话人分离）",
    "groq": "Groq Whisper Large v3（OpenAI 兼容，无说话人分离）",
    "vercel": "Vercel AI Gateway（MAI/Fish/Gemini/Voxtral，无说话人分离）",
}

# speechmatics 的「模型」槽实际是 operating_point(standard/enhanced)。
SPEECHMATICS_OPERATING_POINTS = ("standard", "enhanced")

# aisubs.providers 有序清单上限(1 主 + 5 备, 与小寻 AI 提供商一致)。
MAX_ASR_MODELS = 6


def asr_provider_values(current: Mapping[str, object], patch: Mapping[str, object]) -> tuple[str, str, str]:
    previous = str(current.get("provider") or DEFAULT_ASR_PROVIDER).strip().lower()
    provider = str(patch.get("provider", previous) or DEFAULT_ASR_PROVIDER).strip().lower()
    if provider not in ASR_PROVIDER_DEFAULTS:
        provider = DEFAULT_ASR_PROVIDER
    defaults = ASR_PROVIDER_DEFAULTS[provider]
    previous_defaults = ASR_PROVIDER_DEFAULTS.get(previous, defaults)
    base_url = str(patch.get("base_url", current.get("base_url")) or "").strip().rstrip("/")
    model = str(patch.get("model", current.get("model")) or "").strip()
    other_bases = {spec.base_url for key, spec in ASR_PROVIDER_DEFAULTS.items() if key != provider}
    other_models = {spec.model for key, spec in ASR_PROVIDER_DEFAULTS.items() if key != provider}
    if not base_url or (
        provider != previous and "base_url" not in patch and base_url == previous_defaults.base_url
    ) or base_url in other_bases:
        base_url = defaults.base_url
    if not model or (
        provider != previous and "model" not in patch and model == previous_defaults.model
    ) or model in other_models:
        model = defaults.model
    return provider, base_url, model


def validate_asr_base_url(value: object) -> str:
    url = str(value or ASR_PROVIDER_DEFAULTS[DEFAULT_ASR_PROVIDER].base_url).strip().rstrip("/")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("语音识别 Base URL 必须是 http(s) 地址")
    if parsed.username or parsed.password or len(url) > 240:
        raise ValueError("语音识别 Base URL 无效")
    return url


def sanitize_asr_model_entries(raw: object, existing: object, *, default_provider: str = DEFAULT_ASR_PROVIDER) -> list[dict[str, object]]:
    """清洗 aisubs.providers 有序多模型清单(写路径与读路径共用)。

    - 每条含 id/provider/base_url/model/enabled, api_key 缺省沿用同 id
      已存密钥, 显式空串清除; 上限 MAX_ASR_MODELS 条(1 主 + 5 备)。
    - 空 list 合法(表示退回顶层单模型旧配置), 由调用方决定语义。
    """
    raw_items = raw if isinstance(raw, list) else []
    if len(raw_items) > MAX_ASR_MODELS:
        raise ValueError(f"At most {MAX_ASR_MODELS} ASR models (1 primary + {MAX_ASR_MODELS - 1} fallbacks)")
    known_ids = {
        str(entry.get("id") or ""): entry
        for entry in (existing if isinstance(existing, list) else [])
        if isinstance(entry, dict)
    }
    supported = " / ".join(ASR_PROVIDER_DEFAULTS)
    cleaned: list[dict[str, object]] = []
    for entry in raw_items:
        if not isinstance(entry, dict):
            continue
        pid = re.sub(r"[^a-zA-Z0-9_-]+", "", str(entry.get("id") or ""))[:64] or secrets.token_hex(4)
        provider = str(entry.get("provider") or default_provider).strip().lower()
        if provider not in ASR_PROVIDER_DEFAULTS:
            raise ValueError(f"语音识别 provider 目前支持 {supported}")
        base_url = validate_asr_base_url(entry.get("base_url") or ASR_PROVIDER_DEFAULTS[provider].base_url)
        model = re.sub(r"[\x00-\x1f\s]+", "", str(entry.get("model") or ""))[:120] \
            or ASR_PROVIDER_DEFAULTS[provider].model
        item: dict[str, object] = {
            "id": pid, "provider": provider, "base_url": base_url,
            "model": model, "enabled": bool(entry.get("enabled", True)),
        }
        if "api_key" in entry:
            api_key = str(entry.get("api_key") or "").strip()
            if len(api_key) > 4096:
                raise ValueError("语音识别 API Key 过长")
            item["api_key"] = api_key
        else:
            item["api_key"] = str(known_ids.get(pid, {}).get("api_key") or "")
        cleaned.append(item)
    return cleaned

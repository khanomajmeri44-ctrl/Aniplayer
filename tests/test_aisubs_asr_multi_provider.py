"""多平台 ASR 适配器与 aisubs.providers 多模型链回归(2026-12-13 试诊批次)。

覆盖:
- 各平台适配器的请求构造与响应解析(deepgram/assemblyai/speechmatics/vercel/
  openai 兼容族), 契约与 2026-12-13 短样本实测/官方文档一致;
- 作业型平台轮询流(创建→运行→完成→拉取, 预算超时);
- resolve_config_chain(顺序/去重/停用/回退顶层旧配置);
- sanitize_asr_model_entries(密钥按 id 继承/显式清除/上限/非法平台);
- asr_provider_values 通用默认值联动(多平台泛化, 含 legacy 记录修复);
- 设置存储 providers 补丁(0 号镜像/脱敏/顶层 key 写穿);
- 执行链多模型递补(主模型 401 → 自动切换下一启用模型, 任务成功);
- 测试连接端点取草稿清单中第一个启用的模型。
"""
from __future__ import annotations

import json
import threading
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.aisubs import service as service_module
from ab_monitor.aisubs.asr import TranscriptionClient, TranscriptionError
from ab_monitor.aisubs.asr_providers import adapter_for
from ab_monitor.aisubs.config import resolve_config_chain
from ab_monitor.configuration.service import AppSettingsStore
from ab_monitor.rules.asr_providers import (
    ASR_PROVIDER_DEFAULTS,
    MAX_ASR_MODELS,
    asr_provider_values,
    sanitize_asr_model_entries,
)

from tests.test_ai_subtitle_domain import ACTOR, _make_pipeline


class _Response:
    def __init__(self, payload: bytes, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    def read(self) -> bytes:
        return self._payload

    def close(self) -> None:
        return None

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def _http_error(status: int, payload: bytes) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://stt.example", status, "error", {}, _Response(payload))


class _RoutingOpener:
    """按 URL 子串路由预设响应; 同一标记的响应按调用顺序依次消费。"""

    def __init__(self, routes: dict[str, list[bytes] | BaseException]) -> None:
        self.routes = routes
        self.calls: list[tuple[str, bytes]] = []
        # (url, 小写请求头): 各模型并行时调用顺序不定, 密钥等断言按 URL 认请求。
        self.request_headers: list[tuple[str, dict[str, str]]] = []
        self.lock = threading.Lock()
        self._counts: dict[str, int] = {}

    def open(self, request: Any, timeout: float = 0) -> _Response:
        url = str(getattr(request, "full_url", request))
        body = request.data if isinstance(request.data, (bytes, bytearray)) else b""
        with self.lock:
            self.calls.append((url, bytes(body)))
            self.request_headers.append(
                (url, {str(name).lower(): str(value) for name, value in request.header_items()}))
        for marker, scripted in self.routes.items():
            if marker in url:
                if isinstance(scripted, BaseException):
                    raise scripted
                with self.lock:
                    index = self._counts.get(marker, 0)
                    self._counts[marker] = index + 1
                # 剧本用尽后循环最后一条(轮询型接口的"永远 running"语义)。
                return _Response(scripted[min(index, len(scripted) - 1)])
        raise AssertionError(f"unexpected ASR request url: {url}")


# ------------------------------------------------------------- 适配器单元


def test_deepgram_build_and_parse_live_contract() -> None:
    adapter = adapter_for("deepgram")
    request = adapter.build(base_url="https://api.deepgram.com/v1", api_key="DK", model="nova-3",
                            language="ja", prompt="", filename="a.flac", diarize=True, data=b"xx")
    assert request.url == ("https://api.deepgram.com/v1/listen"
                           "?model=nova-3&language=ja&smart_format=true&diarize=true")
    assert request.headers["Authorization"] == "Token DK" and request.content_type == "audio/flac"
    document = {
        "metadata": {"duration": 7.82, "language": "ja"},
        "results": {"channels": [{"alternatives": [{"transcript": "こんにちは。テスト", "words": [
            {"word": "こんにちは", "punctuated_word": "こんにちは。", "start": 0.16, "end": 1.04,
             "confidence": 0.91, "speaker": 0},
            {"word": "テスト", "start": 1.2, "end": 1.8, "speaker": 1},
        ]}]}]},
    }
    result = adapter.parse(document, offset=100.0)
    assert result.words[0].text == "こんにちは。"  # punctuated_word 优先, 供拼接评分
    assert result.words[0].speaker == "0" and result.words[0].start == pytest.approx(100.16)
    assert result.words[1].speaker == "1"
    assert result.usage_seconds == pytest.approx(7.82) and result.language == "ja"


def test_assemblyai_job_flow_and_millisecond_parse() -> None:
    adapter = adapter_for("assemblyai")
    assert adapter.job_based
    create = adapter.build(base_url="https://api.assemblyai.com/v2", api_key="AK",
                           model="assemblyai-stt-3-7", language="ja", prompt="",
                           filename="", diarize=True, data=b"audio")
    assert create.url == "https://api.assemblyai.com/v2/upload"
    assert create.headers["authorization"] == "AK"
    assert adapter.job_id({"id": "t-1"}) == "t-1"
    assert adapter.job_state({"status": "queued"}) == "running"
    assert adapter.job_state({"status": "processing"}) == "running"
    assert adapter.job_state({"status": "completed"}) == "done"
    assert adapter.job_state({"status": "error"}) == "failed"
    assert adapter.job_error({"error": "boom"}) == "boom"
    assert adapter.job_result_request(base_url="https://api.assemblyai.com/v2", api_key="AK",
                                      job_id="t-1").url.endswith("/transcript/t-1")
    document = {
        "status": "completed", "text": "こんにちは", "audio_duration": 8, "language_code": "ja",
        "words": [{"text": "こ", "start": 0, "end": 220, "speaker": "A"},
                  {"text": "ん", "start": 220, "end": 400, "speaker": "A"}],
        "utterances": [{"speaker": "A", "start": 0, "end": 400, "text": "こんにちは"}],
    }
    result = adapter.parse(document, offset=10.0)
    assert result.words[0].start == pytest.approx(10.0)  # 毫秒 -> 秒
    assert result.words[1].end == pytest.approx(10.4)
    assert result.segments and result.segments[0].text == "こんにちは"
    assert result.usage_seconds == 8


def test_speechmatics_job_flow_and_alternatives_parse() -> None:
    adapter = adapter_for("speechmatics")
    assert adapter.job_based
    create = adapter.build(base_url="https://eu1.asr.api.speechmatics.com/v2", api_key="SK",
                           model="enhanced", language="ja", prompt="", filename="",
                           diarize=True, data=b"audio")
    assert create.url.endswith("/v2/jobs")
    config_field = create.body.split(b'name="config"')[1]
    assert b'"language": "ja"' in config_field
    assert b'"diarization": "speaker"' in config_field
    assert b'"operating_point": "enhanced"' in config_field
    assert adapter.job_id({"id": "6yvhjzcrni"}) == "6yvhjzcrni"
    assert adapter.job_state({"job": {"status": "running"}}) == "running"
    assert adapter.job_state({"job": {"status": "done"}}) == "done"
    assert adapter.job_state({"job": {"status": "rejected"}}) == "failed"
    document = {"results": [
        {"type": "word", "start_time": 0.01, "end_time": 0.97,
         "alternatives": [{"content": "こんにちは", "confidence": 1.0, "speaker": "S1"}]},
        {"type": "punctuation", "start_time": 0.97, "end_time": 0.97,
         "alternatives": [{"content": "。"}]},
        {"type": "word", "start_time": 1.2, "end_time": 1.8,
         "alternatives": [{"content": "テスト", "speaker": "S2"}]},
    ]}
    result = adapter.parse(document, offset=50.0)
    assert result.words[0].text == "こんにちは。"  # 标点挂到前词
    assert result.words[0].speaker == "S1"
    assert result.words[1].speaker == "S2" and result.words[1].start == pytest.approx(51.2)


def test_vercel_gateway_request_headers_and_unified_parse() -> None:
    adapter = adapter_for("vercel")
    request = adapter.build(base_url="https://ai-gateway.vercel.sh/v4/ai", api_key="VK",
                            model="microsoft/mai-transcribe-2.5", language="ja", prompt="",
                            filename="", diarize=True, data=b"abc")
    assert request.url == "https://ai-gateway.vercel.sh/v4/ai/transcription-model"
    assert request.headers["ai-gateway-protocol-version"] == "0.0.1"
    assert request.headers["ai-transcription-model-specification-version"] == "4"
    assert request.headers["ai-model-id"] == "microsoft/mai-transcribe-2.5"
    payload = json.loads(request.body)
    assert payload["mediaType"] == "audio/flac" and payload["audio"]
    # MAI(经 Azure)显式打开词级时间戳/说话人; 其余网关模型不透传未知选项。
    assert payload["providerOptions"]["azure"]["timestamps"] == "word"
    assert payload["providerOptions"]["azure"]["diarization"] == {"enabled": True}
    other = json.loads(adapter.build(base_url="https://ai-gateway.vercel.sh/v4/ai", api_key="VK",
                                     model="fish-audio/transcribe-2-pro", language="ja", prompt="",
                                     filename="", diarize=True, data=b"abc").body)
    assert "providerOptions" not in other
    result = adapter.parse({"text": "こんにちは", "language": "ja", "durationInSeconds": 7.8,
                            "segments": [{"text": "こんにちは", "startSecond": 0.0, "endSecond": 1.0}],
                            "words": None}, offset=0.0)
    assert result.segments[0].start == 0.0 and result.usage_seconds == pytest.approx(7.8)
    # providerMetadata(Azure phrases)兜底提取词级时间戳。
    fallback = adapter.parse({"text": "話", "words": None,
                              "providerMetadata": {"azure": {"phrases": [
                                  {"text": "話", "start": 0.5, "end": 0.9, "speaker": 1}]}}},
                             offset=10.0)
    assert fallback.words[0].start == pytest.approx(10.5) and fallback.words[0].speaker == "1"


def test_unknown_provider_falls_back_to_openai_compatible_path() -> None:
    assert adapter_for("mystery").key == "openrouter"
    assert adapter_for("groq").build is adapter_for("openrouter").build


def test_openai_parse_usage_zero_stays_unbilled_but_missing_usage_uses_duration() -> None:
    adapter = adapter_for("openrouter")
    billed = adapter.parse({"text": "", "duration": 60, "usage": {"seconds": 0.0}}, offset=0.0)
    assert billed.usage_seconds == 0.0  # 显式 0 = 平台明确未计费, 空段须重试
    unbilled_field_missing = adapter.parse({"text": "", "duration": 60}, offset=0.0)
    assert unbilled_field_missing.usage_seconds == pytest.approx(60.0)


def test_job_flow_polls_until_done_and_raises_timeout() -> None:
    routes = {
        "/v2/jobs": [json.dumps({"id": "job-1"}).encode(),
                     json.dumps({"job": {"status": "running"}}).encode(),
                     json.dumps({"job": {"status": "done"}}).encode(),
                     json.dumps({"results": [{"type": "word", "start_time": 0.0, "end_time": 0.5,
                                              "alternatives": [{"content": "はい"}]}]}).encode()],
    }
    opener = _RoutingOpener(routes)
    config = resolve_config_chain({"enabled": True, "provider": "speechmatics",
                                   "base_url": "https://eu1.asr.api.speechmatics.com/v2",
                                   "model": "enhanced", "api_key": "SK", "request_timeout": 30})[0]
    # 时钟按 0.5s 步进: 轮询休眠循环可退出, 且 120s 预算内不会误超时。
    clock = {"now": 0.0}

    def _steady_clock() -> float:
        clock["now"] += 0.5
        return clock["now"]

    client = TranscriptionClient(config, opener=opener, sleep=lambda _s: None,
                                 monotonic=_steady_clock)
    result = client.transcribe(b"audio", language="ja", filename="a.flac")
    assert result.words[0].text == "はい"
    assert sum(1 for url, _body in opener.calls if url.endswith("/v2/jobs") and "transcript" not in url) == 1

    never_done = _RoutingOpener({"/v2/jobs": [json.dumps({"id": "job-2"}).encode()]})
    stuck = resolve_config_chain({"enabled": True, "provider": "speechmatics",
                                  "base_url": "https://eu1.asr.api.speechmatics.com/v2",
                                  "model": "enhanced", "api_key": "SK", "request_timeout": 30})[0]
    clock = {"now": 0.0}

    def _fast_clock() -> float:
        clock["now"] += 10.0
        return clock["now"]

    client2 = TranscriptionClient(stuck, opener=never_done, sleep=lambda _s: None,
                                  monotonic=_fast_clock)
    with pytest.raises(TranscriptionError) as exc:
        client2.transcribe(b"audio", language="ja", filename="a.flac")
    assert exc.value.kind == "timeout"


# ------------------------------------------------------------- 配置链/清洗器


def test_resolve_config_chain_orders_dedupes_and_falls_back() -> None:
    chain = resolve_config_chain({"enabled": True, "api_key": "k1", "providers": [
        {"id": "a", "provider": "elevenlabs", "base_url": "https://api.elevenlabs.io/v1",
         "model": "scribe_v3", "enabled": True, "api_key": "k1"},
        {"id": "b", "provider": "deepgram", "base_url": "https://api.deepgram.com/v1",
         "model": "nova-3", "enabled": True, "api_key": "k2"},
        {"id": "c", "provider": "groq", "base_url": "https://api.groq.com/openai/v1",
         "model": "whisper-large-v3", "enabled": False, "api_key": ""},
        {"id": "d", "provider": "deepgram", "base_url": "https://api.deepgram.com/v1",
         "model": "nova-3", "enabled": True, "api_key": "k2"},
    ]})
    assert [(c.provider, c.model) for c in chain] == [
        ("elevenlabs", "scribe_v3"), ("deepgram", "nova-3")]  # 停用剔除 + 完全同键去重
    assert chain[0].api_key == "k1" and chain[1].api_key == "k2"
    # 清单缺失/为空 -> 顶层单模型旧配置
    single = resolve_config_chain({"enabled": True, "provider": "deepgram",
                                   "base_url": "https://api.deepgram.com/v1", "model": "nova-3",
                                   "api_key": "k"})
    assert len(single) == 1 and single[0].provider == "deepgram"
    empty = resolve_config_chain({"enabled": True, "api_key": "k", "providers": []})
    assert len(empty) == 1


def test_sanitize_entries_inherits_and_clears_keys_by_id() -> None:
    existing = [{"id": "a", "provider": "elevenlabs", "base_url": "https://api.elevenlabs.io/v1",
                 "model": "scribe_v3", "enabled": True, "api_key": "stored-a"}]
    cleaned = sanitize_asr_model_entries([
        {"id": "a", "provider": "elevenlabs", "base_url": "https://api.elevenlabs.io/v1",
         "model": "scribe_v3", "enabled": True},  # 缺 api_key -> 沿用同 id
        {"id": "b", "provider": "deepgram", "base_url": "https://api.deepgram.com/v1",
         "model": "nova-3", "enabled": True, "api_key": "new-b"},
        {"id": "c", "provider": "groq", "base_url": "https://api.groq.com/openai/v1",
         "model": "whisper-large-v3", "enabled": True, "api_key": ""},
    ], existing)
    assert cleaned[0]["api_key"] == "stored-a"
    assert cleaned[1]["api_key"] == "new-b"
    assert cleaned[2]["api_key"] == ""  # 显式空串清除
    with pytest.raises(ValueError):
        sanitize_asr_model_entries([{"id": "x", "provider": "nope"}] * 1, [])
    too_many = [{"id": str(i), "provider": "openrouter"} for i in range(MAX_ASR_MODELS + 1)]
    with pytest.raises(ValueError):
        sanitize_asr_model_entries(too_many, [])


def test_provider_values_generalized_default_snap() -> None:
    assert set(ASR_PROVIDER_DEFAULTS) == {"openrouter", "elevenlabs", "deepgram",
                                          "speechmatics", "assemblyai", "groq", "vercel"}
    # 切平台未换值 -> 联动到新平台默认值(多平台泛化, 原 elevenlabs/openrouter 特判的推广)
    provider, base_url, model = asr_provider_values(
        {"provider": "openrouter", "base_url": "https://openrouter.ai/api/v1",
         "model": "microsoft/mai-transcribe-2"}, {"provider": "deepgram"})
    assert (provider, base_url, model) == ("deepgram", "https://api.deepgram.com/v1", "nova-3")
    # legacy 记录(存量 elevenlabs 配 openrouter 默认值)在 merge 路径下修复
    assert asr_provider_values(
        {"provider": "elevenlabs", "base_url": "https://openrouter.ai/api/v1",
         "model": "microsoft/mai-transcribe-2"},
        {"provider": "elevenlabs", "base_url": "https://openrouter.ai/api/v1",
         "model": "microsoft/mai-transcribe-2"}) == (
        "elevenlabs", "https://api.elevenlabs.io/v1", "scribe_v3")
    # 显式自定义值保留
    assert asr_provider_values(
        {"provider": "openrouter", "base_url": "https://asr.example/v1", "model": "custom-model"},
        {"provider": "elevenlabs"}) == ("elevenlabs", "https://asr.example/v1", "custom-model")


# ------------------------------------------------------------- 设置存储


def test_settings_store_providers_roundtrip_and_masking(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = AppSettingsStore(path)
    saved = store.update_from_payload({"aisubs": {"providers": [
        {"id": "main", "provider": "elevenlabs", "base_url": "https://api.elevenlabs.io/v1",
         "model": "scribe_v3", "enabled": True, "api_key": "key-main"},
        {"id": "alt", "provider": "deepgram", "base_url": "https://api.deepgram.com/v1",
         "model": "nova-3", "enabled": True},
    ]}})["aisubs"]
    # 0 号镜像到顶层旧字段(public 视图, 密钥已脱敏)
    assert (saved["provider"], saved["base_url"], saved["model"]) == (
        "elevenlabs", "https://api.elevenlabs.io/v1", "scribe_v3")
    assert saved["api_key_set"] is True
    # 缺 api_key 的条目落库时继承同 id 已存密钥(首次为空)
    private = AppSettingsStore(path).private_payload()["aisubs"]
    assert private["providers"][0]["api_key"] == "key-main"
    assert private["providers"][1]["api_key"] == ""
    # 公开视图: 每条只回 api_key_set, 明文不外泄
    public = AppSettingsStore(path).public_payload()["aisubs"]
    assert [entry["api_key_set"] for entry in public["providers"]] == [True, False]
    assert all("api_key" not in entry for entry in public["providers"])
    # 第二次补丁不带 api_key: 按 id 继承; alt 条目补上密钥后 0 号镜像不受影响
    store = AppSettingsStore(path)
    store.update_from_payload({"aisubs": {"providers": [
        {"id": "main", "provider": "elevenlabs", "base_url": "https://api.elevenlabs.io/v1",
         "model": "scribe_v3", "enabled": True},
        {"id": "alt", "provider": "deepgram", "base_url": "https://api.deepgram.com/v1",
         "model": "nova-3", "enabled": True, "api_key": "key-alt"},
    ]}})
    private = store.private_payload()["aisubs"]
    assert private["providers"][0]["api_key"] == "key-main"
    assert private["providers"][1]["api_key"] == "key-alt"


def test_settings_store_top_level_key_writes_through_to_head(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = AppSettingsStore(path)
    store.update_from_payload({"aisubs": {"providers": [
        {"id": "main", "provider": "elevenlabs", "base_url": "https://api.elevenlabs.io/v1",
         "model": "scribe_v3", "enabled": True, "api_key": "old"},
    ]}})
    store.update_from_payload({"aisubs": {"aisubs_api_key": "fresh"}})
    private = store.private_payload()["aisubs"]
    assert private["api_key"] == "fresh" and private["providers"][0]["api_key"] == "fresh"
    store.update_from_payload({"aisubs": {"clear_aisubs_api_key": True}})
    private = store.private_payload()["aisubs"]
    assert private["api_key"] == "" and private["providers"][0]["api_key"] == ""


def test_settings_store_migrates_legacy_top_level_key_into_first_card(tmp_path: Path) -> None:
    """存量「顶层单模型+已存密钥」首次保存卡片清单: 密钥归入第一张卡, 不丢失。"""
    path = tmp_path / "settings.json"
    store = AppSettingsStore(path)
    store.update_from_payload({"aisubs": {"provider": "elevenlabs", "api_key": "legacy-key"}})
    store.update_from_payload({"aisubs": {"providers": [
        {"id": "card-a", "provider": "elevenlabs", "base_url": "https://api.elevenlabs.io/v1",
         "model": "scribe_v3", "enabled": True},
        {"id": "card-b", "provider": "deepgram", "base_url": "https://api.deepgram.com/v1",
         "model": "nova-3", "enabled": True},
    ]}})
    private = store.private_payload()["aisubs"]
    assert private["providers"][0]["api_key"] == "legacy-key"
    assert private["providers"][1]["api_key"] == ""
    assert private["api_key"] == "legacy-key"  # 0 号镜像保持一致
    # 第二次保存不再迁移: 清单已存在时按 id 继承, 顶层密钥不扩散到新卡。
    store.update_from_payload({"aisubs": {"providers": [
        {"id": "card-a", "provider": "elevenlabs", "base_url": "https://api.elevenlabs.io/v1",
         "model": "scribe_v3", "enabled": True},
        {"id": "card-b", "provider": "deepgram", "base_url": "https://api.deepgram.com/v1",
         "model": "nova-3", "enabled": True},
        {"id": "card-c", "provider": "groq", "base_url": "https://api.groq.com/openai/v1",
         "model": "whisper-large-v3", "enabled": True},
    ]}})
    private = store.private_payload()["aisubs"]
    assert private["providers"][0]["api_key"] == "legacy-key"
    assert private["providers"][2]["api_key"] == ""


def test_settings_store_empty_providers_keeps_legacy_shape(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = AppSettingsStore(path)
    saved = store.update_from_payload({"aisubs": {"providers": []}})["aisubs"]
    assert saved["providers"] == []
    assert saved["provider"] == "openrouter"  # 顶层旧配置不受空清单影响
    # 未携带 providers 键的旧客户端补丁路径不受影响
    saved = store.update_from_payload({"aisubs": {"provider": "deepgram"}})["aisubs"]
    assert (saved["provider"], saved["base_url"], saved["model"]) == (
        "deepgram", "https://api.deepgram.com/v1", "nova-3")


# ------------------------------------------------------------- 执行链递补


def _aisubs_providers_payload() -> dict[str, Any]:
    return {"providers": [
        {"id": "main", "provider": "openrouter", "base_url": "https://primary.example/v1",
         "model": "primary-stt", "enabled": True, "api_key": "key-main"},
        {"id": "alt", "provider": "deepgram", "base_url": "https://fallback.example/v1",
         "model": "nova-3", "enabled": True, "api_key": "key-alt"},
    ]}


def _deepgram_success_body() -> bytes:
    return json.dumps({
        "metadata": {"duration": 120.0, "language": "ja"},
        "results": {"channels": [{"alternatives": [{"transcript": "こんにちは 世界", "words": [
            {"word": "こんにちは", "punctuated_word": "こんにちは。", "start": 1.0, "end": 1.4, "speaker": 0},
            {"word": "世界", "start": 2.0, "end": 2.5, "speaker": 0},
        ]}]}]},
    }).encode()


def test_model_fallback_switches_to_next_enabled_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _RoutingOpener({
        "primary.example": _http_error(401, json.dumps({"error": {"message": "bad key"}}).encode()),
        "fallback.example": [_deepgram_success_body()],
    })
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=120.0, opener=opener, aisubs_extra=_aisubs_providers_payload())
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    # 主模型 1 次(401 不重试) + 备用模型 1 次
    assert len(opener.calls) == 2
    assert opener.calls[0][0].startswith("https://primary.example")
    assert opener.calls[1][0].startswith("https://fallback.example")
    # 递补记录进入任务状态, 进度卡可见
    fallbacks = job["aisubs"].get("asr_fallbacks")
    assert fallbacks and fallbacks[0]["from"].startswith("openrouter:") \
        and fallbacks[0]["to"].startswith("deepgram:") and fallbacks[0]["kind"] == "auth"


def test_model_chain_exhaustion_fails_job_with_last_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _RoutingOpener({
        "primary.example": _http_error(401, b'{"error":{"message":"bad key"}}'),
        "fallback.example": _http_error(401, b'{"err_msg":"deepgram key rejected"}'),
    })
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=120.0, opener=opener, aisubs_extra=_aisubs_providers_payload())
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "failed"
    assert len(opener.calls) == 2
    assert "key" in str(job.get("error") or "").lower() or "401" in str(job.get("error") or "")


# ------------------------------------------------------------- 测试连接端点


def _openai_silence_body() -> bytes:
    return json.dumps({"text": "", "duration": 1, "usage": {"seconds": 1, "cost": 0.0}}).encode()


def _deepgram_test_body() -> bytes:
    return json.dumps({"metadata": {"duration": 1.0, "language": "ja"},
                       "results": {"channels": [{"alternatives": [{"transcript": "", "words": []}]}]}}).encode()


def _auth_for(opener: _RoutingOpener, marker: str, *, last: bool = False) -> str:
    """命中 marker 的请求所带 Authorization(默认取首次)。"""
    matched = [headers for url, headers in opener.request_headers if marker in url]
    assert matched, f"no request hit {marker}"
    return (matched[-1] if last else matched[0]).get("authorization", "")


def _two_card_draft() -> dict[str, Any]:
    return {"enabled": True, "language": "ja", "providers": [
        {"id": "main", "provider": "openrouter", "base_url": "https://primary.example/v1",
         "model": "primary-stt", "enabled": True, "api_key": "key-main"},
        {"id": "alt", "provider": "deepgram", "base_url": "https://fallback.example/v1",
         "model": "nova-3", "enabled": True, "api_key": "key-alt"},
    ]}


def test_test_connection_tests_every_card_including_disabled(tmp_path: Path) -> None:
    """清单里每张卡片(含未启用)都各自测试, 结果按卡片顺序逐卡回报。"""
    opener = _RoutingOpener({
        "primary.example": [_openai_silence_body()],
        "fallback.example": [_deepgram_test_body()],
    })
    service, *_rest = _make_pipeline(tmp_path, duration=120.0, opener=opener)
    draft = _two_card_draft()
    draft["providers"][0]["enabled"] = False
    outcome = service.test_connection(draft)
    assert outcome["ok"] is True, outcome
    assert outcome["ok_count"] == 2 and outcome["total"] == 2
    assert "2 个模型全部可用" in outcome["message"]
    assert [(item["id"], item["model"], item["ok"], item["enabled"]) for item in outcome["results"]] == [
        ("main", "primary-stt", True, False), ("alt", "nova-3", True, True)]
    assert len(opener.calls) == 2
    # 各卡片用自己的密钥与各自平台的鉴权形态。
    assert _auth_for(opener, "primary.example") == "Bearer key-main"
    assert _auth_for(opener, "fallback.example") == "Token key-alt"
    # 顶层兼容字段仍取 0 号主模型; 用量为各模型之和。
    assert (outcome["model"], outcome["base_url"]) == ("primary-stt", "https://primary.example/v1")
    assert outcome["usage_seconds"] == pytest.approx(2.0)


def test_test_connection_reports_each_model_and_partial_failure(tmp_path: Path) -> None:
    """主模型失败不掩盖备用模型的结果: 逐卡如实回报, 顶层 ok=False 并带首个失败原因。"""
    opener = _RoutingOpener({
        "primary.example": _http_error(401, json.dumps({"error": {"message": "bad key"}}).encode()),
        "fallback.example": [_deepgram_test_body()],
    })
    service, *_rest = _make_pipeline(tmp_path, duration=120.0, opener=opener)
    outcome = service.test_connection(_two_card_draft())
    assert outcome["ok"] is False
    assert outcome["ok_count"] == 1 and outcome["total"] == 2
    assert "1/2 个模型可用" in outcome["message"]
    failed, passed = outcome["results"]
    assert failed["ok"] is False and failed["kind"] == "auth" and "API Key" in failed["message"]
    assert passed["ok"] is True and "kind" not in passed
    assert outcome["kind"] == "auth"
    assert outcome["model"] == "primary-stt"


def test_test_connection_all_failed_reports_every_model(tmp_path: Path) -> None:
    opener = _RoutingOpener({
        "primary.example": _http_error(401, b'{"error":{"message":"bad key"}}'),
        "fallback.example": _http_error(402, b'{"err_code":"insufficient_credits"}'),
    })
    service, *_rest = _make_pipeline(tmp_path, duration=120.0, opener=opener)
    outcome = service.test_connection(_two_card_draft())
    assert outcome["ok"] is False and outcome["ok_count"] == 0
    assert "2 个模型均不可用" in outcome["message"]
    assert [item["ok"] for item in outcome["results"]] == [False, False]
    assert outcome["results"][1]["kind"]  # 每个失败都带自己的原因分类


def test_test_connection_runs_models_concurrently(tmp_path: Path) -> None:
    """单个模型迟迟不返回不能拖住其余模型: 主模型请求阻塞到备用模型请求到达才放行。"""

    class _GatedOpener:
        def __init__(self) -> None:
            self.release = threading.Event()
            self.urls: list[str] = []

        def open(self, request: Any, timeout: float = 0) -> _Response:
            url = str(request.full_url)
            self.urls.append(url)
            if "primary.example" in url:
                assert self.release.wait(5.0), "fallback model was not requested while primary was in flight"
                return _Response(_openai_silence_body())
            self.release.set()
            return _Response(_deepgram_test_body())

    opener = _GatedOpener()
    service, *_rest = _make_pipeline(tmp_path, duration=120.0, opener=opener)
    outcome = service.test_connection(_two_card_draft())
    assert outcome["ok"] is True, outcome
    assert sorted(opener.urls) == ["https://fallback.example/v1/listen?model=nova-3&language=ja"
                                   "&smart_format=true&diarize=true",
                                   "https://primary.example/v1/audio/transcriptions"]


def test_test_connection_reports_unconfigured_card_without_blocking_others(tmp_path: Path) -> None:
    """没有可用密钥的卡片如实标「未配置」, 不发请求, 也不影响其余模型的测试。

    存量配置已是多模型清单: 备用卡留空且清单里没有它的已存密钥, 无从继承。
    (首卡留空会继承存量顶层密钥——密钥框「留空=不修改」——见下面的继承用例。)
    """
    opener = _RoutingOpener({"primary.example": [_openai_silence_body()]})
    service, *_rest = _make_pipeline(tmp_path, duration=120.0, opener=opener)
    draft = _two_card_draft()
    draft["providers"][1].update(api_key="", enabled=False)
    outcome = service.test_connection(draft)
    assert outcome["ok"] is False and outcome["ok_count"] == 1
    passed, unconfigured = outcome["results"]
    assert passed["ok"] is True
    assert unconfigured["ok"] is False and unconfigured["kind"] == "config"
    assert unconfigured["message"] == "请先填写 Base URL、模型与 API Key"
    assert [url for url, _body in opener.calls] == ["https://primary.example/v1/audio/transcriptions"]


def test_test_connection_isolates_unexpected_crash(tmp_path: Path) -> None:
    """单个模型的意外异常只回报该卡片, 原始异常文本不外泄, 其余模型照常出结果。"""
    opener = _RoutingOpener({
        "primary.example": RuntimeError("token=secret-internal-detail"),
        "fallback.example": [_deepgram_test_body()],
    })
    service, *_rest = _make_pipeline(tmp_path, duration=120.0, opener=opener)
    outcome = service.test_connection(_two_card_draft())
    crashed, passed = outcome["results"]
    assert crashed["ok"] is False and crashed["kind"] == "server"
    assert "内部错误" in crashed["message"] and "secret-internal-detail" not in crashed["message"]
    assert passed["ok"] is True
    assert outcome["ok"] is False and outcome["ok_count"] == 1


def test_test_connection_supports_job_based_platform(tmp_path: Path) -> None:
    """作业型平台(提交→轮询→取结果)同样走通逐模型测试。"""
    opener = _RoutingOpener({
        "/jobs/job-9/transcript": [json.dumps({
            "results": [{"type": "word", "start_time": 0.0, "end_time": 0.2,
                         "alternatives": [{"content": "はい"}]}],
            "metadata": {"duration": 1.0}}).encode()],
        "/jobs/job-9": [json.dumps({"job": {"status": "done"}}).encode()],
        "/v2/jobs": [json.dumps({"id": "job-9"}).encode()],
    })
    service, *_rest = _make_pipeline(tmp_path, duration=120.0, opener=opener)
    outcome = service.test_connection({"enabled": True, "providers": [
        {"id": "sm", "provider": "speechmatics", "base_url": "https://sm.example/v2",
         "model": "enhanced", "enabled": True, "api_key": "sm-key"}]})
    assert outcome["ok"] is True, outcome
    assert outcome["results"][0]["usage_seconds"] == pytest.approx(1.0)
    assert [url for url, _body in opener.calls] == [
        "https://sm.example/v2/jobs", "https://sm.example/v2/jobs/job-9",
        "https://sm.example/v2/jobs/job-9/transcript?format=json-v2"]


def test_test_connection_single_model_keeps_legacy_response_shape(tmp_path: Path) -> None:
    """存量顶层单模型(无清单): 响应与改造前一致, 仅多出逐卡明细。"""
    service, *_rest = _make_pipeline(tmp_path, duration=120.0)
    outcome = service.test_connection()
    assert outcome["ok"] is True
    assert outcome["message"].startswith("语音识别连接成功（test-stt，") and outcome["message"].endswith(" ms）")
    assert (outcome["base_url"], outcome["model"]) == ("https://stt.example", "test-stt")
    assert outcome["total"] == 1 and outcome["ok_count"] == 1
    only = outcome["results"][0]
    assert (only["ok"], only["id"], only["enabled"]) == (True, "", True)
    assert str(only["elapsed_ms"]) in outcome["message"]

    failing_dir = tmp_path / "failing"
    failing_dir.mkdir()
    service, *_rest = _make_pipeline(
        failing_dir, duration=120.0, opener=_RoutingOpener({"stt.example": _http_error(401, b'{"error":{"message":"x"}}')}))
    outcome = service.test_connection()
    assert outcome["ok"] is False and outcome["kind"] == "auth"
    assert outcome["message"] == outcome["results"][0]["message"] and "API Key" in outcome["message"]

    blank_dir = tmp_path / "blank"
    blank_dir.mkdir()
    service, *_rest = _make_pipeline(blank_dir, duration=120.0, opener=_RoutingOpener({}), aisubs_extra={"api_key": ""})
    outcome = service.test_connection()
    assert outcome == {"ok": False, "message": "请先填写 Base URL、模型与 API Key",
                       "results": [{"id": "", "enabled": True, "provider": "openrouter",
                                    "base_url": "https://stt.example", "model": "test-stt", "ok": False,
                                    "kind": "config", "message": "请先填写 Base URL、模型与 API Key"}]}


def test_test_connection_inherits_stored_keys_and_legacy_top_level(tmp_path: Path) -> None:
    """卡片密钥留空=沿用同 id 已存密钥; 存量顶层密钥在首次迁移草稿中归入首卡。"""
    opener = _RoutingOpener({
        "primary.example": [_openai_silence_body()],
        "fallback.example": [_deepgram_test_body()],
    })
    service, *_rest = _make_pipeline(tmp_path, duration=120.0, opener=opener)

    class _Config:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._payload = payload

        def private_payload(self) -> dict[str, Any]:
            return self._payload

    stored = {"enabled": True, "api_key": "legacy-key", "provider": "openrouter",
              "base_url": "https://primary.example/v1", "model": "primary-stt",
              "providers": [
                  {"id": "main", "provider": "openrouter", "base_url": "https://primary.example/v1",
                   "model": "primary-stt", "enabled": True, "api_key": "legacy-key"},
                  {"id": "alt", "provider": "deepgram", "base_url": "https://fallback.example/v1",
                   "model": "nova-3", "enabled": True, "api_key": "stored-alt"},
              ]}
    service._runtime.configuration = _Config({"aisubs": stored})
    draft = _two_card_draft()
    for entry in draft["providers"]:
        entry.pop("api_key")  # 留空 -> 沿用同 id 已存密钥
    outcome = service.test_connection(draft)
    assert outcome["ok"] is True and outcome["ok_count"] == 2, outcome
    assert _auth_for(opener, "primary.example") == "Bearer legacy-key"
    assert _auth_for(opener, "fallback.example") == "Token stored-alt"

    stored_legacy = {"enabled": True, "api_key": "legacy-top", "provider": "openrouter",
                     "base_url": "https://primary.example/v1", "model": "primary-stt"}
    service._runtime.configuration = _Config({"aisubs": stored_legacy})
    outcome = service.test_connection({"enabled": True, "providers": [
        {"id": "card-a", "provider": "openrouter", "base_url": "https://primary.example/v1",
         "model": "primary-stt", "enabled": True}]})
    assert outcome["ok"] is True, outcome
    assert _auth_for(opener, "primary.example", last=True) == "Bearer legacy-top"

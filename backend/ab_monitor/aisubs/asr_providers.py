"""语音识别平台适配器: 各平台文件转写的请求构造与响应解析。

本模块是纯数据/纯函数层(不发起网络请求), 由 asr.TranscriptionClient 统一
执行 HTTP 与重试。每个适配器描述:
- build: 一次「提交」请求(URL/请求体/鉴权头);
- parse: 提交响应或作业结果响应 -> AsrChunkResult;
- job 平台(speechmatics/assemblyai)额外描述轮询与结果拉取请求。

契约来源(2026-12-13 试诊批次, 均经 15s 日语短样本实测或官方文档核验):
- openrouter/groq: OpenAI 兼容 multipart + verbose_json; Groq 前置 Cloudflare,
  必须携带自定义 User-Agent(裸 UA 403/1010)。
- elevenlabs: 直连 multipart, xi-api-key, 词级 speaker_id(见生产既有实现)。
- deepgram: POST /listen?model&language&smart_format&diarize, 原始音频体,
  Token 鉴权; 词在 results.channels[0].alternatives[0].words(word/start/end/
  confidence/speaker), speaker 为整数; metadata.duration 为真实时长。
- assemblyai: POST /upload -> POST /transcript(speech_models/language_code/
  speaker_labels) -> 轮询 GET /transcript/{id}; words 时间戳为毫秒,
  utterances 带句子级 speaker, audio_duration 为真实时长。
- speechmatics: POST /v2/jobs(multipart: data_file + config JSON) ->
  轮询 GET /v2/jobs/{id}(job.status: created/running -> done/rejected/
  deleted) -> GET /v2/jobs/{id}/transcript?format=json-v2; 词在 results[]
  (type=word, start_time/end_time 秒, content/speaker 在 alternatives[0])。
- vercel: POST {base}/transcription-model, JSON 体 {audio: base64, mediaType,
  providerOptions?}; 模型走 ai-model-id 头, 网关协议版本走
  ai-gateway-protocol-version: 0.0.1 头; 响应统一结构
  {text, segments[{text,startSecond,endSecond}], words?, language,
  durationInSeconds}; MAI 系列(经 Azure)词级时间戳/说话人在
  providerMetadata.azure.phrases, 需 providerOptions.azure 打开。

统一约定:
- 只返回纯文本(无任何时间戳) -> no_timestamps 明确报错, 绝不伪造时间轴;
- 无计费字段的平台 usage_seconds 用真实音频时长合成(空结果=已计费真实
  静音的续传语义依赖 usage>0), cost_usd=0;
- 星号遮罩统一还原为 ○○(unmask_asr_token)。
"""
from __future__ import annotations

import base64
import json
import re
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple


class TranscriptionError(RuntimeError):
    """kind: auth/quota/rate_limit/timeout/network/server/too_large/bad_response/no_timestamps."""

    def __init__(self, message: str, *, kind: str = "server", status: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind
        self.status = status

    @property
    def retryable(self) -> bool:
        return self.kind in {"rate_limit", "timeout", "network", "server"}


RETRYABLE_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504})


@dataclass(slots=True)
class WordTiming:
    start: float
    end: float
    text: str
    # 说话人标签(provider diarization 提供, 如 "A"/"0"/"S1"); 未知为空串。
    # 空串与其他任何 speaker 兼容(视为同流, 不拆分/不去重)。
    speaker: str = ""


@dataclass(slots=True)
class SegmentTiming:
    start: float
    end: float
    text: str


@dataclass(slots=True)
class AsrChunkResult:
    """一次分段上传的转录结果; 时间已是相对完整视频的绝对秒。"""

    offset: float
    duration: float
    language: str
    text: str
    words: list[WordTiming] = field(default_factory=list)
    segments: list[SegmentTiming] = field(default_factory=list)
    usage_seconds: float = 0.0
    cost_usd: float = 0.0
    # 请求时计划的音频长度。provider 的 duration 可能缺失或只表示识别内容,
    # 合并/覆盖判断必须使用这个可靠值。
    planned_duration: float = 0.0

    @property
    def empty(self) -> bool:
        return not self.words and not self.segments and not self.text.strip()


@dataclass(frozen=True, slots=True)
class AsrRequest:
    """一次待执行的平台 HTTP 请求(由 TranscriptionClient 执行)。"""

    url: str
    body: bytes = b""
    content_type: str = ""
    headers: Mapping[str, str] = field(default_factory=dict)
    method: str = "POST"


class ProviderAdapter(NamedTuple):
    key: str
    build: Callable[..., AsrRequest]
    parse: Callable[..., AsrChunkResult]
    job_based: bool = False
    job_id: Callable[[Mapping[str, Any]], str] | None = None
    job_status_request: Callable[..., AsrRequest] | None = None
    job_state: Callable[[Mapping[str, Any]], str] | None = None
    job_error: Callable[[Mapping[str, Any]], str] | None = None
    job_result_request: Callable[..., AsrRequest] | None = None


def kind_for_status(status: int) -> str:
    if status in (401, 403):
        return "auth"
    if status == 402:
        return "quota"
    if status == 429:
        return "rate_limit"
    if status == 413:
        return "too_large"
    if status in RETRYABLE_STATUS:
        return "server"
    return "bad_response"


def friendly_http_error(status: int, message: str) -> str:
    hint = f"：{message[:180]}" if message else ""
    if status in (401, 403):
        return f"语音识别 API Key 无效或无权限（HTTP {status}）{hint}"
    if status == 402:
        return f"语音识别账户余额不足（HTTP 402）{hint}"
    if status == 429:
        return f"语音识别请求被限流（HTTP 429），稍后将自动重试{hint}"
    if status == 413:
        return f"音频分段超过服务端大小限制（HTTP 413）{hint}"
    return f"语音识别服务错误（HTTP {status}）{hint}"


def error_message(payload: bytes) -> str:
    try:
        document = json.loads(payload.decode("utf-8", "replace"))
    except (UnicodeError, ValueError):
        return ""
    if isinstance(document, dict):
        error = document.get("error")
        if isinstance(error, dict):
            return str(error.get("message") or "").strip()
        message = document.get("message")
        if isinstance(message, str):
            return message.strip()
    return ""


def is_repeated_char_text(text: str, *, min_length: int = 4, ratio: float = 0.8) -> bool:
    """判定文本是否为单字符重复(ASR 对叫声/歌声/BGM 的逐字转写)。

    去掉标点与省略号后, 长度达到 min_length 且单一字符占比达到 ratio 即判定。
    这类内容的时间戳是真实的, 不应被判为 provider 压缩时间轴。
    """
    stripped = re.sub(r"[、，,。．？！?!…\s・~〜-]", "", str(text or ""))
    if len(stripped) < min_length:
        return False
    top = max(stripped.count(ch) for ch in set(stripped))
    return top / len(stripped) >= ratio


def unmask_asr_token(token: str) -> str:
    """还原转录模型对敏感词的星号遮罩。

    转录模型会把疑似敏感词输出成 `**`/`***` 遮罩, 原样进字幕会成为可见的
    星号瑕疵; 按日文字幕惯例替换为 ○○(通用规则, 任意长度星号串, 非特定词匹配)。
    """
    return re.sub(r"\*{2,}", "○○", token)


def _finite_float(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number in (float("inf"), float("-inf")):
        return None
    return number


def _no_timestamps_error() -> TranscriptionError:
    return TranscriptionError(
        "语音识别服务未返回时间戳，无法生成同步字幕（请更换支持时间戳的模型）",
        kind="no_timestamps")


# --------------------------------------------------------------------- bodies


def _multipart_body(data: bytes, *, file_field: str, filename: str,
                    fields: list[tuple[str, str]]) -> tuple[bytes, str]:
    boundary = f"----abmonitor{uuid.uuid4().hex}"
    parts: list[bytes] = []
    for name, value in fields:
        parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode())
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; filename=\"{filename}\"\r\n"
        "Content-Type: application/octet-stream\r\n\r\n".encode())
    parts.append(data)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def _openai_transcription_fields(*, model: str, language: str, prompt: str) -> list[tuple[str, str]]:
    fields = [
        ("model", model),
        ("response_format", "verbose_json"),
        # OpenAI 风格: 数组形态的 granularity 开关; 提供商不认识时会忽略。
        ("timestamp_granularities[]", "segment"),
        ("timestamp_granularities[]", "word"),
    ]
    if language and language != "auto":
        fields.append(("language", language))
    if prompt:
        fields.append(("prompt", prompt[:900]))
    return fields


def _language_arg(language: str) -> str:
    return language if language and language != "auto" else ""


# ------------------------------------------------------------------- parsers


def _parse_result(document: Mapping[str, Any], *, offset: float) -> AsrChunkResult:
    """OpenAI 兼容 verbose_json(openrouter/groq)。"""
    text = str(document.get("text") or "").strip()
    words = _parse_words(document.get("words"), offset=offset)
    segments = _parse_segments(document.get("segments"), offset=offset)
    # 只返回纯文本时无法可靠对齐 -> 明确报错, 不生成假同步字幕;
    # 整段无对白(静音/BGM)则是合法的空结果, 走正常空清单。
    if not words and not segments and text:
        raise _no_timestamps_error()
    raw_usage = document.get("usage")
    usage = raw_usage if isinstance(raw_usage, dict) else {}
    duration = _finite_float(document.get("duration")) or 0.0
    # usage 字段缺失的兼容平台(groq 免费档等): usage_seconds 用整段音频时长
    # 合成, 保住"空结果但已计费=真实静音, 可复用"的续传语义; usage.seconds
    # 显式为 0 表示平台明确「本次未计费/无内容」, 不得用时长伪造(空段重试
    # 依赖 usage==0 判定未计费, 2026-12-13 域测试实证)。
    usage_seconds = duration if raw_usage is None else (_finite_float(usage.get("seconds")) or 0.0)
    return AsrChunkResult(
        offset=offset,
        duration=duration,
        language=str(document.get("language") or "").strip(),
        text=text,
        words=words,
        segments=segments,
        usage_seconds=usage_seconds,
        cost_usd=_finite_float(usage.get("cost")) or 0.0,
    )


def _parse_elevenlabs_result(document: Mapping[str, Any], *, offset: float) -> AsrChunkResult:
    text = str(document.get("text") or "").strip()
    words: list[WordTiming] = []
    raw_words = document.get("words")
    if isinstance(raw_words, list):
        for item in raw_words:
            if not isinstance(item, dict):
                continue
            # spacing 是词间空白占位, audio_event 是 [音乐]/[掌声] 等事件;
            # 两者都不进入时间轴(事件语境交给翻译 LLM 按台词内容判断)。
            if str(item.get("type") or "word") != "word":
                continue
            start = _finite_float(item.get("start"))
            end = _finite_float(item.get("end"))
            token = unmask_asr_token(str(item.get("text") or "").strip())
            if start is None or not token:
                continue
            if end is None or end < start:
                end = start + 0.08
            raw_speaker = item.get("speaker_id")
            words.append(WordTiming(start=round(max(0.0, start + offset), 3),
                                    end=round(max(0.0, end + offset), 3), text=token,
                                    speaker="" if raw_speaker is None else str(raw_speaker).strip()))
    if not words and text:
        raise _no_timestamps_error()
    duration = _finite_float(document.get("audio_duration_secs")) or 0.0
    # ElevenLabs 无 usage 计费字段: usage_seconds 用整段音频时长合成,
    # 保住"空结果但已计费=真实静音, 可复用"的续传语义(cost 无来源置 0)。
    return AsrChunkResult(
        offset=offset,
        duration=duration,
        language=str(document.get("language_code") or "").strip(),
        text=text,
        words=words,
        usage_seconds=duration,
        cost_usd=0.0,
    )


def _parse_words(raw: Any, *, offset: float) -> list[WordTiming]:
    words: list[WordTiming] = []
    if not isinstance(raw, list):
        return words
    for item in raw:
        if not isinstance(item, dict):
            continue
        start = _finite_float(item.get("start"))
        end = _finite_float(item.get("end"))
        token = unmask_asr_token(str(item.get("word") or item.get("text") or "").strip())
        if start is None or not token:
            continue
        if end is None or end < start:
            end = start + 0.08
        # provider 提供 diarization 时词级可能带 speaker(OpenRouter 文档:
        # 仅当服务方提供时出现; 0 是合法标签, 必须区分 None 与 0)。
        raw_speaker = item.get("speaker")
        words.append(WordTiming(start=round(max(0.0, start + offset), 3),
                                end=round(max(0.0, end + offset), 3), text=token,
                                speaker="" if raw_speaker is None else str(raw_speaker).strip()))
    return words


def _parse_segments(raw: Any, *, offset: float) -> list[SegmentTiming]:
    segments: list[SegmentTiming] = []
    if not isinstance(raw, list):
        return segments
    for item in raw:
        if not isinstance(item, dict):
            continue
        start = _finite_float(item.get("start"))
        end = _finite_float(item.get("end"))
        text = str(item.get("text") or "").strip()
        if start is None or not text:
            continue
        if end is None or end < start:
            end = start + 1.0
        segments.append(SegmentTiming(start=round(max(0.0, start + offset), 3),
                                      end=round(max(0.0, end + offset), 3), text=text))
    return segments


# ------------------------------------------------------------- OpenAI 兼容族


def _build_openai(*, base_url: str, api_key: str, model: str, language: str, prompt: str,
                  filename: str, diarize: bool, data: bytes, **_: Any) -> AsrRequest:
    body, content_type = _multipart_body(
        data, file_field="file", filename=filename,
        fields=_openai_transcription_fields(model=model, language=language, prompt=prompt))
    return AsrRequest(
        url=f"{base_url}/audio/transcriptions", body=body, content_type=content_type,
        headers={"Authorization": f"Bearer {api_key}"})


def _build_elevenlabs(*, base_url: str, api_key: str, model: str, language: str, prompt: str,
                      filename: str, diarize: bool, data: bytes, **_: Any) -> AsrRequest:
    fields = [
        ("model_id", model),
        ("timestamps_granularity", "word"),
        # 说话人分离: 词级 speaker_id 是多人重叠台词分排的数据来源(孤立歌曲补捞时可关闭)。
        ("diarize", "true" if diarize else "false"),
        # 必须显式关闭音频事件标注: 默认 true 时 ElevenLabs Scribe 会把整段 90s 的动画 ED/OP
        # 折叠成单个 `[オープニング音楽]`/`[音楽]` 事件并吞掉全部歌词(生产第 9 话 36a7d9af 实锤)。
        ("tag_audio_events", "false"),
    ]
    language_code = _language_arg(language)
    if language_code:
        fields.append(("language_code", language_code))
    body, content_type = _multipart_body(data, file_field="file", filename=filename, fields=fields)
    return AsrRequest(
        url=f"{base_url}/speech-to-text", body=body, content_type=content_type,
        headers={"xi-api-key": api_key})


# ------------------------------------------------------------------- Deepgram


def _build_deepgram(*, base_url: str, api_key: str, model: str, language: str,
                    filename: str, diarize: bool, data: bytes, **_: Any) -> AsrRequest:
    language_code = _language_arg(language) or "auto"
    query = f"model={model}&language={language_code}&smart_format=true&diarize={'true' if diarize else 'false'}"
    return AsrRequest(
        url=f"{base_url}/listen?{query}", body=data, content_type="audio/flac",
        headers={"Authorization": f"Token {api_key}"})


def _parse_deepgram(document: Mapping[str, Any], *, offset: float) -> AsrChunkResult:
    text = ""
    words: list[WordTiming] = []
    _metadata_raw = document.get("metadata")
    metadata = _metadata_raw if isinstance(_metadata_raw, dict) else {}
    channels = document.get("results", {}).get("channels") if isinstance(document.get("results"), dict) else None
    if isinstance(channels, list) and channels:
        alternatives = channels[0].get("alternatives") if isinstance(channels[0], dict) else None
        if isinstance(alternatives, list) and alternatives and isinstance(alternatives[0], dict):
            text = str(alternatives[0].get("transcript") or "").strip()
            for item in alternatives[0].get("words") or []:
                if not isinstance(item, dict):
                    continue
                start = _finite_float(item.get("start"))
                end = _finite_float(item.get("end"))
                # punctuated_word 带标点(smart_format 开启时存在), 帮助跨段拼接评分;
                # 裸 word 是无标点原形。
                token = unmask_asr_token(str(item.get("punctuated_word") or item.get("word") or "").strip())
                if start is None or not token:
                    continue
                if end is None or end < start:
                    end = start + 0.08
                raw_speaker = item.get("speaker")
                words.append(WordTiming(start=round(max(0.0, start + offset), 3),
                                        end=round(max(0.0, end + offset), 3), text=token,
                                        speaker="" if raw_speaker is None else str(raw_speaker).strip()))
    if not words and text:
        raise _no_timestamps_error()
    duration = _finite_float(metadata.get("duration")) or 0.0
    return AsrChunkResult(offset=offset, duration=duration,
                          language=str(metadata.get("language") or "").strip(), text=text,
                          words=words, usage_seconds=duration, cost_usd=0.0)


# ------------------------------------------------------------------- Vercel


def _build_vercel(*, base_url: str, api_key: str, model: str, language: str,
                  diarize: bool, data: bytes, **_: Any) -> AsrRequest:
    payload: dict[str, Any] = {"audio": base64.b64encode(data).decode("ascii"),
                           "mediaType": "audio/flac"}
    # MAI 系列(经 Azure)需要显式打开词级时间戳; 其余网关模型不透传未知
    # providerOptions(Microsoft 族会对不支持选项直接 400)。
    if model.startswith("microsoft/"):
        options: dict[str, Any] = {"timestamps": "word"}
        if diarize:
            options["diarization"] = {"enabled": True}
        payload["providerOptions"] = {"azure": options}
    return AsrRequest(
        url=f"{base_url}/transcription-model", body=json.dumps(payload).encode("utf-8"),
        content_type="application/json",
        headers={
            "Authorization": f"Bearer {api_key}",
            "ai-gateway-protocol-version": "0.0.1",
            "ai-transcription-model-specification-version": "4",
            "ai-model-id": model,
        })


def _parse_unified_timings(raw: Any, *, offset: float) -> list[WordTiming]:
    words: list[WordTiming] = []
    if not isinstance(raw, list):
        return words
    for item in raw:
        if not isinstance(item, dict):
            continue
        start = _finite_float(item.get("startSecond"))
        end = _finite_float(item.get("endSecond"))
        token = unmask_asr_token(str(item.get("text") or "").strip())
        if start is None or not token:
            continue
        if end is None or end < start:
            end = start + 0.08
        words.append(WordTiming(start=round(max(0.0, start + offset), 3),
                                end=round(max(0.0, end + offset), 3), text=token))
    return words


def _vercel_provider_words(document: Mapping[str, Any], *, offset: float) -> list[WordTiming]:
    """从 providerMetadata 兜底提取词级时间戳(Azure phrases 等)。"""
    metadata = document.get("providerMetadata")
    if not isinstance(metadata, dict):
        return []
    words: list[WordTiming] = []
    for entry in metadata.values():
        phrases = entry.get("phrases") if isinstance(entry, dict) else None
        if not isinstance(phrases, list):
            continue
        for item in phrases:
            if not isinstance(item, dict):
                continue
            start = _finite_float(item.get("startSecond") if item.get("startSecond") is not None else item.get("start"))
            end = _finite_float(item.get("endSecond") if item.get("endSecond") is not None else item.get("end"))
            token = unmask_asr_token(str(item.get("text") or item.get("content") or "").strip())
            if start is None or not token:
                continue
            if end is None or end < start:
                end = start + 0.08
            raw_speaker = item.get("speaker") if item.get("speaker") is not None else item.get("speaker_id")
            words.append(WordTiming(start=round(max(0.0, start + offset), 3),
                                    end=round(max(0.0, end + offset), 3), text=token,
                                    speaker="" if raw_speaker is None else str(raw_speaker).strip()))
        if words:
            break
    return words


def _parse_vercel(document: Mapping[str, Any], *, offset: float) -> AsrChunkResult:
    text = str(document.get("text") or "").strip()
    words = _parse_unified_timings(document.get("words"), offset=offset) or _vercel_provider_words(document, offset=offset)
    segments: list[SegmentTiming] = []
    raw_segments = document.get("segments")
    if isinstance(raw_segments, list):
        for item in raw_segments:
            if not isinstance(item, dict):
                continue
            start = _finite_float(item.get("startSecond"))
            end = _finite_float(item.get("endSecond"))
            seg_text = str(item.get("text") or "").strip()
            if start is None or not seg_text:
                continue
            if end is None or end < start:
                end = start + 1.0
            segments.append(SegmentTiming(start=round(max(0.0, start + offset), 3),
                                          end=round(max(0.0, end + offset), 3), text=seg_text))
    if not words and not segments and text:
        raise _no_timestamps_error()
    duration = _finite_float(document.get("durationInSeconds")) or 0.0
    return AsrChunkResult(offset=offset, duration=duration,
                          language=str(document.get("language") or "").strip(), text=text,
                          words=words, segments=segments,
                          usage_seconds=duration, cost_usd=0.0)


# -------------------------------------------------------------- Speechmatics


def _build_speechmatics(*, base_url: str, api_key: str, model: str, language: str,
                        diarize: bool, data: bytes, **_: Any) -> AsrRequest:
    config: dict[str, Any] = {
        "type": "transcription",
        "transcription_config": {
            "language": _language_arg(language) or "auto",
            "diarization": "speaker" if diarize else "none",
            # 模型槽即 operating_point(standard/enhanced), enhanced 精度更高。
            "operating_point": model if model in ("standard", "enhanced") else "enhanced",
        },
    }
    body, content_type = _multipart_body(
        data, file_field="data_file", filename="audio.flac",
        fields=[("config", json.dumps(config, ensure_ascii=False))])
    return AsrRequest(url=f"{base_url}/jobs", body=body, content_type=content_type,
                      headers={"Authorization": f"Bearer {api_key}"})


def _speechmatics_job_id(document: Mapping[str, Any]) -> str:
    _job_raw = document.get("job")
    job = _job_raw if isinstance(_job_raw, dict) else {}
    job_id = str(document.get("id") or job.get("id") or "").strip()
    if not job_id:
        raise TranscriptionError("语音识别作业创建失败：响应缺少作业 ID", kind="bad_response")
    return job_id


def _speechmatics_status_request(*, base_url: str, api_key: str, job_id: str) -> AsrRequest:
    return AsrRequest(url=f"{base_url}/jobs/{job_id}", method="GET",
                      headers={"Authorization": f"Bearer {api_key}"})


def _speechmatics_job_state(document: Mapping[str, Any]) -> str:
    _job_raw = document.get("job")
    job = _job_raw if isinstance(_job_raw, dict) else {}
    status = str(job.get("status") or "").strip()
    if status in {"done"}:
        return "done"
    if status in {"rejected", "deleted", "expired"}:
        return "failed"
    return "running"


def _speechmatics_job_error(document: Mapping[str, Any]) -> str:
    _job_raw = document.get("job")
    job = _job_raw if isinstance(_job_raw, dict) else {}
    return str(job.get("status") or "语音识别作业失败")


def _speechmatics_result_request(*, base_url: str, api_key: str, job_id: str) -> AsrRequest:
    return AsrRequest(url=f"{base_url}/jobs/{job_id}/transcript?format=json-v2", method="GET",
                      headers={"Authorization": f"Bearer {api_key}"})


def _parse_speechmatics(document: Mapping[str, Any], *, offset: float) -> AsrChunkResult:
    results = document.get("results")
    words: list[WordTiming] = []
    text_parts: list[str] = []
    last_word: WordTiming | None = None
    if isinstance(results, list):
        for item in results:
            if not isinstance(item, dict):
                continue
            item_type = str(item.get("type") or "")
            alternatives = item.get("alternatives")
            alt = alternatives[0] if isinstance(alternatives, list) and alternatives and isinstance(alternatives[0], dict) else {}
            if item_type == "word":
                start = _finite_float(item.get("start_time"))
                end = _finite_float(item.get("end_time"))
                token = unmask_asr_token(str(alt.get("content") or "").strip())
                if start is None or not token:
                    continue
                if end is None or end < start:
                    end = start + 0.08
                raw_speaker = alt.get("speaker")
                last_word = WordTiming(start=round(max(0.0, start + offset), 3),
                                       end=round(max(0.0, end + offset), 3), text=token,
                                       speaker="" if raw_speaker is None else str(raw_speaker).strip())
                words.append(last_word)
                text_parts.append(token)
            elif item_type == "punctuation" and last_word is not None:
                # 标点词条本身无独立时值: 挂到前一个词上, 供跨段拼接的停顿评分使用。
                mark = str(alt.get("content") or "").strip()
                if mark:
                    last_word.text = last_word.text + mark
                    text_parts.append(mark)
    text = "".join(text_parts).strip()
    if not words and text:
        raise _no_timestamps_error()
    _metadata_raw = document.get("metadata")
    metadata = _metadata_raw if isinstance(_metadata_raw, dict) else {}
    _language_info_raw = metadata.get("language_info")
    language_info = _language_info_raw if isinstance(_language_info_raw, dict) else {}
    duration = _finite_float(metadata.get("duration")) or 0.0
    return AsrChunkResult(offset=offset, duration=duration,
                          language=str(language_info.get("detected_language") or "").strip(),
                          text=text, words=words,
                          usage_seconds=duration, cost_usd=0.0)


# --------------------------------------------------------------- AssemblyAI


def _build_assemblyai(*, base_url: str, api_key: str, model: str, language: str,
                      diarize: bool, data: bytes, **_: Any) -> AsrRequest:
    return AsrRequest(url=f"{base_url}/upload", body=data,
                      content_type="application/octet-stream",
                      headers={"authorization": api_key})


def _assemblyai_job_id(document: Mapping[str, Any]) -> str:
    job_id = str(document.get("id") or "").strip()
    if not job_id:
        raise TranscriptionError("语音识别转写任务创建失败：响应缺少任务 ID", kind="bad_response")
    return job_id


def _assemblyai_status_request(*, base_url: str, api_key: str, job_id: str) -> AsrRequest:
    return AsrRequest(url=f"{base_url}/transcript/{job_id}", method="GET",
                      headers={"authorization": api_key})


def _assemblyai_job_state(document: Mapping[str, Any]) -> str:
    status = str(document.get("status") or "").strip()
    if status in {"completed"}:
        return "done"
    if status in {"error"}:
        return "failed"
    return "running"


def _assemblyai_job_error(document: Mapping[str, Any]) -> str:
    return str(document.get("error") or "语音识别转写任务失败")


def _parse_assemblyai(document: Mapping[str, Any], *, offset: float) -> AsrChunkResult:
    text = str(document.get("text") or "").strip()
    words: list[WordTiming] = []
    segments: list[SegmentTiming] = []
    for item in document.get("words") or []:
        if not isinstance(item, dict):
            continue
        # AssemblyAI 词级时间戳是毫秒整数。
        start_ms = _finite_float(item.get("start"))
        end_ms = _finite_float(item.get("end"))
        token = unmask_asr_token(str(item.get("text") or "").strip())
        if start_ms is None or not token:
            continue
        start = max(0.0, start_ms / 1000.0)
        end = max(start + 0.08, (end_ms if end_ms is not None else start_ms) / 1000.0)
        raw_speaker = item.get("speaker")
        words.append(WordTiming(start=round(start + offset, 3), end=round(end + offset, 3),
                                text=token,
                                speaker="" if raw_speaker is None else str(raw_speaker).strip()))
    for item in document.get("utterances") or []:
        if not isinstance(item, dict):
            continue
        start_ms = _finite_float(item.get("start"))
        end_ms = _finite_float(item.get("end"))
        utterance = str(item.get("text") or "").strip()
        if start_ms is None or not utterance:
            continue
        end = max(start_ms / 1000.0 + 1.0, (end_ms if end_ms is not None else start_ms) / 1000.0)
        segments.append(SegmentTiming(start=round(start_ms / 1000.0 + offset, 3),
                                      end=round(end + offset, 3), text=utterance))
    if not words and not segments and text:
        raise _no_timestamps_error()
    duration = _finite_float(document.get("audio_duration")) or 0.0
    return AsrChunkResult(offset=offset, duration=duration,
                          language=str(document.get("language_code") or "").strip(), text=text,
                          words=words, segments=segments,
                          usage_seconds=duration, cost_usd=0.0)


# ----------------------------------------------------------------- registry


_ADAPTERS: dict[str, ProviderAdapter] = {
    "openrouter": ProviderAdapter("openrouter", _build_openai, _parse_result),
    "groq": ProviderAdapter("groq", _build_openai, _parse_result),
    "elevenlabs": ProviderAdapter("elevenlabs", _build_elevenlabs, _parse_elevenlabs_result),
    "deepgram": ProviderAdapter("deepgram", _build_deepgram, _parse_deepgram),
    "vercel": ProviderAdapter("vercel", _build_vercel, _parse_vercel),
    "speechmatics": ProviderAdapter(
        "speechmatics", _build_speechmatics, _parse_speechmatics,
        job_based=True, job_id=_speechmatics_job_id,
        job_status_request=_speechmatics_status_request,
        job_state=_speechmatics_job_state, job_error=_speechmatics_job_error,
        job_result_request=_speechmatics_result_request),
    "assemblyai": ProviderAdapter(
        "assemblyai", _build_assemblyai, _parse_assemblyai,
        job_based=True, job_id=_assemblyai_job_id,
        job_status_request=_assemblyai_status_request,
        job_state=_assemblyai_job_state, job_error=_assemblyai_job_error,
        job_result_request=_assemblyai_status_request),
}


def adapter_for(provider: str) -> ProviderAdapter:
    """按 provider 键取适配器; 未知键回退 OpenAI 兼容路径(自定义网关)。"""
    return _ADAPTERS.get(str(provider or "").strip().lower(), _ADAPTERS["openrouter"])

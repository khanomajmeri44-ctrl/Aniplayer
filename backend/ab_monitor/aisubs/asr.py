"""语音识别客户端: 平台适配器的执行器(HTTP/重试/分段合并)。

请求构造与响应解析归 asr_providers.py(纯函数层); 本模块负责:
- 统一 HTTP 执行(opener 注入/状态码错误映射/JSON 解码)与有限重试;
- 作业型平台(speechmatics/assemblyai)的轮询循环(checkpoint 可取消);
- 分段重叠区的词级合并(merge_chunk_results, 多平台通用)。

实测(2026-10-18, openrouter mai-transcribe-2)响应结构:
{"text", "language", "duration", "usage": {"seconds", "cost"},
 "segments": [{"id", "start", "end", "text"}],
 "words": [{"word", "start", "end"}]}
- 无 no_speech_prob 等置信度字段 -> 静音过滤交给 timeline 的词级密度处理。
- 纯文本(无 words/segments)时直接报错, 绝不伪造时间轴。
其余平台契约见 asr_providers.py 模块头(2026-12-13 试诊批次实测/文档核验)。
"""
from __future__ import annotations

import contextlib
import difflib
import itertools
import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from .asr_providers import (
    AsrChunkResult,
    AsrRequest,
    ProviderAdapter,
    SegmentTiming,
    TranscriptionError,
    WordTiming,
    adapter_for,
    error_message,
    friendly_http_error,
    is_repeated_char_text,
    kind_for_status,
    unmask_asr_token,
)
from .config import AiSubsConfig

LOG = logging.getLogger("uvicorn.error.aisubs.asr")

# 兼容导出: 历史上这些名字都从本模块导入(tests/service.py 消费方不动)。
__all__ = [
    "AsrChunkResult", "AsrRequest", "ProviderAdapter", "SegmentTiming",
    "TranscriptionClient", "TranscriptionError", "WordTiming",
    "adapter_for", "chunk_plan", "is_repeated_char_text", "merge_chunk_results",
    "speakers_differ", "unmask_asr_token",
]

_RETRY_DELAYS_SECONDS = (2.0, 5.0, 12.0, 30.0)
# 作业型平台轮询: 间隔 3s, 总预算取 max(120, request_timeout)(默认 420s)。
_JOB_POLL_INTERVAL_SECONDS = 3.0
_JOB_POLL_MIN_BUDGET_SECONDS = 120.0


class _Opener(Protocol):
    def open(self, request: urllib.request.Request, timeout: float = ...) -> Any: ...


def chunk_plan(total_duration: float, *, segment_seconds: int, overlap_seconds: float) -> list[tuple[float, float]]:
    """把整条音轨切成 (offset, duration) 列表; 相邻段保留重叠区防边界丢词。

    剩余尾巴不足 1.15 个分段时直接并入当前段, 避免为几秒音频多付一次请求。
    """
    if total_duration <= 0:
        return []
    step = max(30.0, float(segment_seconds) - max(0.0, overlap_seconds))
    plan: list[tuple[float, float]] = []
    offset = 0.0
    while offset < total_duration - 0.5:
        remaining = total_duration - offset
        duration = remaining if remaining <= float(segment_seconds) * 1.15 else float(segment_seconds)
        plan.append((round(offset, 3), round(duration, 3)))
        if offset + duration >= total_duration - 0.5:
            break
        offset += step
    return plan or [(0.0, round(total_duration, 3))]


def _norm_token(text: str) -> str:
    return "".join(ch for ch in str(text or "") if ch.isalnum()).casefold()


def speakers_differ(left: str, right: str) -> bool:
    """双方都带非空 speaker 且不同; 空串(未知)与任何 speaker 兼容。"""
    return bool(left) and bool(right) and left != right


_STRONG_SPLICE_PUNCT = "。？！!?…"
_SOFT_SPLICE_PUNCT = "、，,；;：:"


def _find_overlap_pause_splice(
    prev_overlap: list[WordTiming],
    curr_overlap: list[WordTiming],
    overlap_lo: float,
    overlap_hi: float,
) -> float | None:
    """在相邻分段的真实音频重叠窗 [overlap_lo, overlap_hi] 内寻找最干净的停顿拼接点。"""
    mid = (overlap_lo + overlap_hi) * 0.5
    candidates: list[tuple[float, float]] = []  # (score, splice_t)

    def _collect_gaps(seq: list[WordTiming]) -> None:
        if not seq:
            return
        # 句前空白(如整句从 overlap_lo + 0.4s 才开始): 切在前段空白里, 把整句交给后一段完整保留。
        first_start = float(seq[0].start)
        if first_start - overlap_lo >= 0.20:
            gap = first_start - overlap_lo
            splice_t = (overlap_lo + first_start) * 0.5
            candidates.append((gap - 0.10 * abs(splice_t - mid), splice_t))
        # 句间停顿: 优先选标点后且接近重叠窗中点的真实停顿。
        for left, right in itertools.pairwise(seq):
            gap_start = float(left.end)
            gap_end = float(right.start)
            if gap_end <= overlap_lo + 0.03 or gap_start >= overlap_hi - 0.03:
                continue
            gap = gap_end - gap_start
            left_text = str(left.text or "").strip()
            punct_bonus = (
                0.60 if left_text[-1:] in _STRONG_SPLICE_PUNCT
                else (0.30 if left_text[-1:] in _SOFT_SPLICE_PUNCT else 0.0)
            )
            if gap >= 0.16 or (punct_bonus > 0.0 and gap >= 0.06):
                splice_t = max(overlap_lo + 0.02, min(overlap_hi - 0.02, (gap_start + gap_end) * 0.5))
                score = gap + punct_bonus - 0.12 * abs(splice_t - mid)
                candidates.append((score, splice_t))
        # 句后空白(前段已在强标点处完整收句): 切在尾段空白里, 把完整前句留给前一段。
        last_end = float(seq[-1].end)
        last_text = str(seq[-1].text or "").strip()
        if overlap_hi - last_end >= 0.12 and last_text[-1:] in (_STRONG_SPLICE_PUNCT + _SOFT_SPLICE_PUNCT):
            gap = overlap_hi - last_end
            punct_bonus = 0.45 if last_text[-1:] in _STRONG_SPLICE_PUNCT else 0.20
            splice_t = (last_end + overlap_hi) * 0.5
            candidates.append((gap + punct_bonus - 0.12 * abs(splice_t - mid), splice_t))

    _collect_gaps(prev_overlap)
    _collect_gaps(curr_overlap)
    if not candidates:
        return None
    candidates.sort(key=lambda item: -item[0])
    return candidates[0][1]


def _harmonize_boundary_speaker(
    tail_words: list[WordTiming],
    *,
    prev_speaker: str,
    curr_speaker: str,
    prev_end: float,
) -> list[WordTiming]:
    """跨分段连续语句拼接时, 将后段紧接的同一未完句临时统一到前段说话人, 避免因分块重置 speaker ID 把一句劈成两句。"""
    if not prev_speaker or not curr_speaker or prev_speaker == curr_speaker or not tail_words:
        return tail_words
    if float(tail_words[0].start) - prev_end > 0.30 or tail_words[0].speaker != curr_speaker:
        return tail_words
    updated = list(tail_words)
    cursor_end = prev_end
    for idx, word in enumerate(updated):
        if word.speaker != curr_speaker:
            break
        if float(word.start) - cursor_end > 0.42:
            break
        updated[idx] = WordTiming(word.start, word.end, word.text, prev_speaker)
        cursor_end = max(cursor_end, float(word.end))
        if str(word.text or "").strip()[-1:] in _STRONG_SPLICE_PUNCT:
            break
    return updated


def _splice_sequential_overlap_words(
    prev_overlap: list[WordTiming],
    curr_overlap: list[WordTiming],
    curr_after: list[WordTiming],
    *,
    overlap_lo: float,
    overlap_hi: float,
) -> tuple[list[WordTiming], list[WordTiming]]:
    """把相邻主分段重叠窗 [overlap_lo, overlap_hi] 内的两套重复转录 cleanly 拼接为单一无重复词流。

    背景: ElevenLabs 等 diarization 按分段独立编号(chunk0 的 speaker_3 在 chunk1 重编为 speaker_0),
    若仅按"同 speaker 精确词去重", 重叠窗内两段词流会全量并存并被误判为多人同时说话(JP_ALT/CN_ALT),
    且 chunk0 尾端被截断的残词(如「きっとこの子-」)会与 chunk1 完整句互相叠压。
    通过停顿点/序列对齐单点拼接, 保证重叠窗内每个音频时刻只保留单一分段输出。
    """
    overlap_span = max(0.5, overlap_hi - overlap_lo)
    mid = (overlap_lo + overlap_hi) * 0.5

    # 1. 优先在重叠窗内的自然停顿/标点处单点切割。
    pause_t = _find_overlap_pause_splice(prev_overlap, curr_overlap, overlap_lo, overlap_hi)
    if pause_t is not None:
        kept_prev = [w for w in prev_overlap if float(w.start) < pause_t]
        kept_curr = [w for w in curr_overlap if float(w.start) >= pause_t]
        return kept_prev, [*kept_curr, *curr_after]

    # 2. 连续快速语流无明显停顿: 用词序列对齐在重叠中段附近找最佳锚点 (i, j) 拼接。
    prev_norms = [_norm_token(w.text) for w in prev_overlap]
    curr_norms = [_norm_token(w.text) for w in curr_overlap]
    matcher = difflib.SequenceMatcher(None, prev_norms, curr_norms, autojunk=False)
    best_pair: tuple[int, int] | None = None
    best_cost = float("inf")
    time_tol = max(1.0, overlap_span)
    for block in matcher.get_matching_blocks():
        for offset in range(block.size):
            pi = block.a + offset
            cj = block.b + offset
            if not prev_norms[pi]:
                continue
            p_start = float(prev_overlap[pi].start)
            c_start = float(curr_overlap[cj].start)
            if abs(p_start - c_start) > time_tol:
                continue
            # 优先靠近重叠中点、避开前段最尾端被截断的 0.15s 与后段最开头的 0.15s。
            edge_penalty = 0.0
            if p_start > overlap_hi - 0.15 or c_start < overlap_lo + 0.15:
                edge_penalty += 0.5
            cost = abs(((p_start + c_start) * 0.5) - mid) + 0.25 * abs(p_start - c_start) + edge_penalty
            if cost < best_cost:
                best_cost = cost
                best_pair = (pi, cj)

    if best_pair is not None:
        pi, cj = best_pair
        kept_prev = prev_overlap[: pi + 1]
        tail = [*curr_overlap[cj + 1 :], *curr_after]
        tail = _harmonize_boundary_speaker(
            tail,
            prev_speaker=prev_overlap[pi].speaker,
            curr_speaker=curr_overlap[cj].speaker,
            prev_end=float(prev_overlap[pi].end),
        )
        return kept_prev, tail

    # 3. 兜底: 无可对齐锚点时按重叠中点单点切分, 绝不保留同一时刻的双份词流。
    kept_prev = [w for w in prev_overlap if float(w.start) < mid]
    kept_curr = [w for w in curr_overlap if float(w.start) >= mid]
    return kept_prev, [*kept_curr, *curr_after]


def merge_chunk_results(results: list[AsrChunkResult], *, overlap_seconds: float) -> tuple[list[WordTiming], list[SegmentTiming]]:
    """合并分段结果: 保留绝对时间, 顺序分段重叠区单点拼接去重, 内部补捞段保留并发声部。

    - 相邻主分段(如 0..602s 与 600.5..1202.5s)在共享重叠窗内转录的是同一段音频,
      采用停顿优先 + 序列对齐单点拼接, 避免跨段 speaker_id 重编导致重复叠词与假双人重叠;
    - 内部补捞段(如歌曲/轻声空窗补捞, 整段落在已有覆盖范围内)或无重叠窗交集时,
      沿用归一化文本 + 时间接近度 + 说话人兼容去重, 保留真实多说话人同时发声。
    """
    words: list[WordTiming] = []
    segments: list[SegmentTiming] = []
    covered_until = float("-inf")
    word_tolerance = max(1.0, overlap_seconds) + 0.5
    for result in sorted(results, key=lambda item: item.offset):
        curr_start = float(result.offset)
        curr_dur = float(result.planned_duration or result.duration or 0.0)
        curr_end = curr_start + curr_dur
        boundary = covered_until - max(0.0, overlap_seconds) * 0.5 + 0.30
        is_sequential_overlap = (
            covered_until > float("-inf")
            and curr_start < covered_until
            and curr_end > covered_until + 0.5
        )
        if is_sequential_overlap and words and result.words:
            overlap_lo = curr_start
            overlap_hi = covered_until
            prev_before = [w for w in words if float(w.start) < overlap_lo - 0.10]
            prev_in_overlap = [w for w in words if float(w.start) >= overlap_lo - 0.10]
            curr_in_overlap = [w for w in result.words if float(w.start) <= overlap_hi + 0.15]
            curr_after = [w for w in result.words if float(w.start) > overlap_hi + 0.15]
            if prev_in_overlap and curr_in_overlap:
                kept_prev_overlap, stitched_curr = _splice_sequential_overlap_words(
                    prev_in_overlap,
                    curr_in_overlap,
                    curr_after,
                    overlap_lo=overlap_lo,
                    overlap_hi=overlap_hi,
                )
                words = [*prev_before, *kept_prev_overlap]
                kept_trailing = [w for w in words if float(w.start) >= overlap_lo - word_tolerance - 1.0]
                dedup_limit = overlap_hi + 0.35
                for word in stitched_curr:
                    norm_word = _norm_token(word.text)
                    # 单点拼接已完成重叠区切分; 仅对 >=2 字的整词级漂移重复做兜底去重,
                    # 防止单字符日语词流(如 ElevenLabs 逐字切出的「っ」「の」「か」)误删后句正常字。
                    if float(word.start) <= dedup_limit and len(norm_word) >= 2:
                        duplicate = any(
                            norm_word == _norm_token(kept.text)
                            and abs(float(kept.start) - float(word.start)) < word_tolerance
                            and not speakers_differ(word.speaker, kept.speaker)
                            for kept in kept_trailing
                        )
                        if duplicate:
                            continue
                    words.append(word)
            else:
                kept_trailing = [w for w in words if float(w.start) >= boundary - word_tolerance - 1.0]
                for word in result.words:
                    if float(word.start) < boundary and word.text:
                        duplicate = any(
                            _norm_token(word.text) == _norm_token(kept.text)
                            and abs(float(kept.start) - float(word.start)) < word_tolerance
                            and not speakers_differ(word.speaker, kept.speaker)
                            for kept in kept_trailing
                        )
                        if duplicate:
                            continue
                    words.append(word)
        else:
            kept_trailing = [w for w in words if float(w.start) >= boundary - word_tolerance - 1.0]
            for word in result.words:
                if float(word.start) < boundary and word.text:
                    duplicate = any(
                        _norm_token(word.text) == _norm_token(kept.text)
                        and abs(float(kept.start) - float(word.start)) < word_tolerance
                        # 不同说话人同时说同一个词是真实的多声部, 不是跨段重复。
                        and not speakers_differ(word.speaker, kept.speaker)
                        for kept in kept_trailing
                    )
                    if duplicate:
                        continue
                words.append(word)
        kept_seg_trailing = [s for s in segments if s.start >= boundary - word_tolerance - 1.0]
        for segment in result.segments:
            if segment.start < boundary and segment.text:
                duplicate = any(
                    _norm_token(segment.text) == _norm_token(kept.text)
                    and abs(kept.start - segment.start) < max(word_tolerance, 1.5)
                    for kept in kept_seg_trailing
                )
                if duplicate:
                    continue
            segments.append(segment)
        covered_until = max(covered_until, curr_end)
    words.sort(key=lambda item: (item.start, item.end))
    segments.sort(key=lambda item: (item.start, item.end))
    return words, segments


class TranscriptionClient:
    """多平台转录客户端; transport 可注入以便测试与更换 STT 提供商。"""

    def __init__(
        self,
        config: AiSubsConfig,
        *,
        opener: _Opener | None = None,
        checkpoint: Callable[[], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._config = config
        self._opener = opener
        self._checkpoint = checkpoint or (lambda: None)
        self._sleep = sleep
        self._monotonic = monotonic

    # ------------------------------------------------------------------ upload

    def transcribe(self, audio: Path | bytes, *, language: str, prompt: str = "",
                   filename: str = "audio.flac", offset: float = 0.0,
                   diarize: bool = True) -> AsrChunkResult:
        last_error: TranscriptionError | None = None
        attempts = max(1, int(self._config.max_retries) + 1)
        for attempt in range(attempts):
            if attempt:
                delay = _RETRY_DELAYS_SECONDS[min(attempt - 1, len(_RETRY_DELAYS_SECONDS) - 1)]
                deadline = self._monotonic() + delay
                while True:
                    self._checkpoint()
                    remaining = deadline - self._monotonic()
                    if remaining <= 0:
                        break
                    self._sleep(min(0.5, remaining))
            self._checkpoint()
            try:
                return self._transcribe_once(audio, language=language, prompt=prompt,
                                             filename=filename, offset=offset, diarize=diarize)
            except TranscriptionError as error:
                last_error = error
                if not error.retryable or attempt >= attempts - 1:
                    raise
                LOG.warning("aisubs transcription retryable failure kind=%s status=%s attempt=%s",
                            error.kind, error.status, attempt + 1)
        raise last_error or TranscriptionError("语音识别失败", kind="server")

    def _transcribe_once(self, audio: Path | bytes, *, language: str, prompt: str,
                         filename: str, offset: float, diarize: bool = True) -> AsrChunkResult:
        data = audio.read_bytes() if isinstance(audio, Path) else audio
        if not data:
            raise TranscriptionError("音频分段为空", kind="bad_response")
        adapter = adapter_for(self._config.provider)
        request = adapter.build(
            base_url=self._config.base_url, api_key=self._config.api_key, model=self._config.model,
            language=language, prompt=prompt, filename=filename, diarize=diarize, data=data)
        document = self._run_job_flow(adapter, request) if adapter.job_based else self._request_json(request)
        return adapter.parse(document, offset=offset)

    def _run_job_flow(self, adapter: ProviderAdapter, create_request: AsrRequest) -> dict[str, Any]:
        """作业型平台: 提交 -> 轮询状态(可取消/预算封顶) -> 拉取结果。"""
        assert adapter.job_id is not None and adapter.job_status_request is not None
        assert adapter.job_state is not None and adapter.job_result_request is not None
        created = self._request_json(create_request)
        job_id = adapter.job_id(created)
        budget = max(_JOB_POLL_MIN_BUDGET_SECONDS, float(self._config.request_timeout))
        deadline = self._monotonic() + budget
        while True:
            self._checkpoint()
            status = self._request_json(adapter.job_status_request(
                base_url=self._config.base_url, api_key=self._config.api_key, job_id=job_id))
            state = adapter.job_state(status)
            if state == "done":
                break
            if state == "failed":
                detail = adapter.job_error(status) if adapter.job_error else "语音识别作业失败"
                raise TranscriptionError(f"语音识别作业失败：{detail}", kind="server")
            if self._monotonic() >= deadline:
                raise TranscriptionError(f"语音识别作业超时未完成（等待 {int(budget)} 秒）", kind="timeout")
            sleep_until = self._monotonic() + _JOB_POLL_INTERVAL_SECONDS
            while True:
                self._checkpoint()
                remaining = sleep_until - self._monotonic()
                if remaining <= 0:
                    break
                self._sleep(min(0.5, remaining))
        return self._request_json(adapter.job_result_request(
            base_url=self._config.base_url, api_key=self._config.api_key, job_id=job_id))

    def _request_json(self, request: AsrRequest) -> dict[str, Any]:
        headers = {
            **request.headers,
            "Content-Type": request.content_type,
            "User-Agent": "AniPlayer/0.1 (ai-subtitles)",
        }
        urllib_request = urllib.request.Request(request.url, data=request.body or None,
                                                method=request.method)
        for name, value in headers.items():
            if value:
                urllib_request.add_header(name, value)
        opener = self._opener or urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(urllib_request, timeout=self._config.request_timeout) as response:
                status = getattr(response, "status", 200) or 200
                payload = response.read()
        except urllib.error.HTTPError as error:
            payload = b""
            with contextlib.suppress(Exception):  # 错误响应体尽力而为
                payload = error.read()
            raise provider_error(error.code, payload) from None
        except urllib.error.URLError as error:
            reason = getattr(error, "reason", error)
            if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
                raise TranscriptionError(f"语音识别请求超时：{reason}", kind="timeout") from None
            raise TranscriptionError(f"语音识别网络错误：{reason}", kind="network") from None
        except TimeoutError as error:
            raise TranscriptionError("语音识别请求超时", kind="timeout") from error
        if status >= 400:
            raise provider_error(status, payload)
        try:
            document = json.loads(payload.decode("utf-8", "replace"))
        except (UnicodeError, ValueError) as error:
            raise TranscriptionError("语音识别返回了无法解析的内容", kind="bad_response") from error
        if not isinstance(document, dict):
            raise TranscriptionError("语音识别返回结构异常", kind="bad_response")
        return document


def provider_error(status: int, payload: bytes) -> TranscriptionError:
    """Some providers return 401 for credit and policy errors as well as invalid credentials."""
    try:
        body = json.loads(payload)
    except (UnicodeError, ValueError):
        body = {}
    detail = (body.get("detail") or body.get("error")) if isinstance(body, dict) else None
    code = str(detail.get("status") or detail.get("code") or "").lower() if isinstance(detail, dict) else ""
    reasons = {
        "quota_exceeded": ("quota", "语音识别额度不足，请核对剩余字符或时长与分段大小"),
        "insufficient_credits": ("quota", "语音识别账户余额不足"),
        "missing_permissions": ("auth", "API Key 缺少语音转文字权限"),
        "invalid_api_key": ("auth", "语音识别 API Key 无效，请检查服务商与密钥"),
        "detected_unusual_activity": ("auth", "语音识别服务商限制了当前请求，请核对账户状态"),
        "too_many_concurrent_requests": ("rate_limit", "语音识别并发已达上限"),
    }
    if code in reasons:
        kind, message = reasons[code]
        LOG.warning("ASR rejected status=%s reason=%s", status, code)
        return TranscriptionError(f"{message}（HTTP {status}，{code}）", kind=kind, status=status)
    if status in (401, 403):
        LOG.warning("ASR authorization rejected status=%s reason=unspecified", status)
        return TranscriptionError(f"语音识别服务拒绝授权（HTTP {status}），请核对 API Key、权限及额度", kind="auth", status=status)
    return TranscriptionError(friendly_http_error(status, error_message(payload)), kind=kind_for_status(status), status=status)

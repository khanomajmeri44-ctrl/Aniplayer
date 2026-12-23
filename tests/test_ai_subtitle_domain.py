"""AI 自动字幕域测试: ASR 解析/重试, 时间轴校正, 翻译校验, ASS 输出, 设置脱敏,
权限节点, 以及用假 ASR/假小寻走通 submit -> run_job -> 保存字幕的完整链路
(含多段合并、取消、断点复用不重复计费、幂等与限额)。

verbose_json 夹具取自 2026-10-18 对 OpenRouter microsoft/mai-transcribe-2 的
真实转录响应(words/segments/usage.cost 均为实测字段)。
"""
from __future__ import annotations

import contextlib
import itertools
import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from ab_monitor.aisubs import service as service_module
from ab_monitor.aisubs import translation as translation_module
from ab_monitor.aisubs.asr import (
    AsrChunkResult,
    SegmentTiming,
    TranscriptionClient,
    TranscriptionError,
    WordTiming,
    chunk_plan,
    merge_chunk_results,
)
from ab_monitor.aisubs.config import resolve_config
from ab_monitor.aisubs.service import AiSubtitleService, SubmissionRejected
from ab_monitor.aisubs.subtitle_output import (
    build_bilingual_ass,
    build_bilingual_srt,
    format_ass_time,
    parse_ass_duration_seconds,
)
from ab_monitor.aisubs.timeline import build_cues
from ab_monitor.aisubs.timing_quality import chunk_timing_problem, repair_chunk_timing
from ab_monitor.configuration.service import AppSettingsStore
from ab_monitor.identity.policy import ALL_PERMISSIONS, PERMISSION_TREE
from ab_monitor.jobs import BackgroundJobService, JobActor
from ab_monitor.jobs.execution import ExecutionCanceled
from ab_monitor.jobs.store import SqliteJobStore
from ab_monitor.playback.rules import video_cache_key
from ab_monitor.repositories.state import StateRepository

REAL_VERBOSE_JSON = {
    "text": "相川さん、おはよう。\nおはよう、佐藤。",
    "usage": {"seconds": 60, "cost": 0.0016666666666666668},
    "language": "ja",
    "duration": 60,
    "segments": [
        {"id": 0, "start": 0, "end": 3.72, "text": "相川さん、おはよう。"},
        {"id": 1, "start": 4.32, "end": 5.9, "text": "おはよう、佐藤。"},
    ],
    "words": [
        {"word": "相", "start": 2.0, "end": 2.08},
        {"word": "川", "start": 2.24, "end": 2.319},
        {"word": "さん", "start": 2.48, "end": 2.68},
        {"word": "おはよう", "start": 3.16, "end": 3.6},
        {"word": "。", "start": 3.68, "end": 3.72},
        {"word": "おはよう", "start": 4.32, "end": 4.74},
        {"word": "、", "start": 4.8, "end": 4.88},
        {"word": "佐藤", "start": 5.48, "end": 5.679},
        {"word": "。", "start": 5.84, "end": 5.9},
    ],
}


# --------------------------------------------------------------------- config


def test_resolve_config_clamps_out_of_range_values() -> None:
    config = resolve_config({
        "enabled": 1, "segment_seconds": 99999, "overlap_seconds": 100, "per_user_active_limit": 0,
        "max_concurrent": 99, "request_timeout": 1, "max_retries": -4, "translate_batch_size": 1,
        "language": "JPN ", "provider": "weird",
    })
    assert config.enabled is True
    assert config.segment_seconds == 1800
    assert config.overlap_seconds == 5.0
    assert config.per_user_active_limit == 1
    assert config.max_concurrent == 4
    assert config.request_timeout == 30.0
    assert config.max_retries == 0
    assert config.translate_batch_size == 8
    assert config.language == "jpn"
    assert config.provider == "openrouter"


def test_resolve_config_language_fonts_fall_back_to_default() -> None:
    config = resolve_config({
        "font_family": "默认字体",
        "fonts": {"ZH": "中;,文字体", "jpn": "日文字体", "kor": "韩文字体", "fra": "法文字体",
                  "bad!": "忽略", "en": ""},
    })
    assert config.font_for("zh") == "中文字体"
    assert config.font_for("ja-JP") == "日文字体"
    assert config.font_for("ko") == "韩文字体"
    # 空值表示跟随默认字体; 未知语言与 auto 同样回退默认。
    assert config.font_for("en") == "默认字体"
    assert config.font_for("auto") == "默认字体"
    assert "bad!" not in config.fonts


# ------------------------------------------------------------------------ asr


def test_chunk_plan_overlaps_and_covers_tail() -> None:
    plan = chunk_plan(1300.0, segment_seconds=600, overlap_seconds=1.5)
    assert plan[0][0] == 0.0
    for (_offset, length) in plan:
        assert length <= 600.0 and length > 0
    # 相邻步进 = 段长 - 重叠。
    assert plan[1][0] - plan[0][0] == pytest.approx(598.5, abs=0.01)
    # 尾部覆盖到总时长。
    assert plan[-1][0] + plan[-1][1] >= 1299.5


def test_merge_chunk_results_dedupes_overlap_boundary() -> None:
    first = AsrChunkResult(
        offset=0.0, duration=60.0, language="ja", text="a",
        words=[WordTiming(58.0, 58.5, "こんにちは"), WordTiming(59.0, 59.4, "世界")],
        segments=[SegmentTiming(58.0, 59.4, "こんにちは 世界")])
    # 第二段从 58.5 开始(与上段重叠 1.5s), 前两个词是重叠区的重复。
    second = AsrChunkResult(
        offset=58.5, duration=60.0, language="ja", text="a",
        words=[WordTiming(59.05, 59.55, "こんにちは"), WordTiming(59.5, 59.9, "世界"),
               WordTiming(70.0, 70.4, "さようなら")],
        segments=[SegmentTiming(59.0, 59.9, "こんにちは 世界")])
    words, segments = merge_chunk_results([first, second], overlap_seconds=1.5)
    texts = [word.text for word in words]
    assert texts.count("こんにちは") == 1
    assert texts.count("世界") == 1
    assert "さようなら" in texts
    # 段级去重: 第二段与第一段时间重叠、文本相同的 segment 被丢弃。
    assert [segment.text for segment in segments] == ["こんにちは 世界"]


def test_chunk_timing_problem_flags_compressed_words() -> None:
    chunk = AsrChunkResult(
        offset=598.5, duration=600.0, language="ja", text="トモちゃんのバカ",
        words=[
            WordTiming(630.61, 630.65, "トモちゃんの"),
            WordTiming(630.70, 630.74, "バカ！せっか"),
            WordTiming(630.80, 630.84, "くボートを"),
            WordTiming(630.90, 630.94, "借りてきた"),
        ],
        usage_seconds=600.0,
    )
    assert chunk_timing_problem(chunk) is not None


def test_chunk_timing_problem_allows_overlong_segment_for_timeline_repair() -> None:
    """超长 segment 由时间轴收敛处理, 不触发整段重跑(避免重复付费)。"""
    chunk = AsrChunkResult(
        offset=0.0, duration=600.0, language="ja", text="ど。",
        words=[WordTiming(1.0, 1.4, "こんにちは")],
        segments=[SegmentTiming(115.01, 128.96, "ど。")],
        usage_seconds=600.0,
    )
    assert chunk_timing_problem(chunk) is None


def test_chunk_timing_problem_accepts_normal_timing() -> None:
    chunk = AsrChunkResult(
        offset=0.0, duration=60.0, language="ja", text="今日はいい天気ですね",
        words=[
            WordTiming(1.0, 1.4, "今日は"),
            WordTiming(1.5, 1.9, "いい"),
            WordTiming(2.0, 2.5, "天気ですね"),
            WordTiming(6.0, 6.4, "そうだね"),
        ],
        segments=[SegmentTiming(1.0, 2.5, "今日はいい天気ですね")],
        usage_seconds=60.0,
    )
    assert chunk_timing_problem(chunk) is None


def test_repair_chunk_timing_stretches_isolated_compression() -> None:
    """孤立的真实台词压缩(生产 ep2「あんまなかった」7字0.14s, 两次重跑均复现)
    就地拉伸到可读时长, 修复后门禁通过, 不再触发整段重试/拦截。"""
    chunk = AsrChunkResult(
        offset=120.0, duration=600.0, language="ja", text="あんまなかった",
        words=[WordTiming(262.0, 262.14, "あんまなかった")],
        segments=[SegmentTiming(262.0, 262.14, "あんまなかった")],
        usage_seconds=600.0,
    )
    assert chunk_timing_problem(chunk) is not None
    assert repair_chunk_timing(chunk) is True
    assert chunk_timing_problem(chunk) is None
    # segment 与词都被拉伸到 7 字 / 20cps = 0.35s。
    assert chunk.segments[0].end == pytest.approx(262.35)
    assert chunk.words[0].end == pytest.approx(262.35)


def test_repair_chunk_timing_skips_repeated_char_and_systemic() -> None:
    """系统性压缩(>MAX_REPAIR_SEGMENTS 处)不修, 仍交门禁拦截;
    叫声逐字洪流本就被门禁豁免, 修复不计入、不改写。"""
    from ab_monitor.aisubs.timing_quality import MAX_REPAIR_SEGMENTS

    systemic = AsrChunkResult(
        offset=0.0, duration=600.0, language="ja", text="x",
        words=[],
        segments=[SegmentTiming(10.0 + index, 10.0 + index + 0.05, "やめてよ")
                  for index in range(MAX_REPAIR_SEGMENTS + 1)],
        usage_seconds=600.0,
    )
    assert repair_chunk_timing(systemic) is False
    assert chunk_timing_problem(systemic) is not None

    flood = AsrChunkResult(
        offset=0.0, duration=600.0, language="ja", text="x",
        words=[],
        segments=[SegmentTiming(10.0 + index, 10.0 + index + 0.05, "あああああああ")
                  for index in range(MAX_REPAIR_SEGMENTS + 1)],
        usage_seconds=600.0,
    )
    assert repair_chunk_timing(flood) is False
    assert chunk_timing_problem(flood) is None  # 洪流由豁免放行, 时间不被改写


def test_isolated_compressed_chunk_is_repaired_without_retry(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """孤立压缩分段就地修复: 不消耗付费重试, 字幕正常产出且时长可读。"""
    opener = _ScriptedOpener([_verbose_json(
        [(1.00, 1.14, "あんまなかった")],
        segments=[(1.00, 1.14, "あんまなかった")],
    )])
    service, jobs_service, guard, _opener, _model, _video_path = _make_pipeline(
        tmp_path, duration=120.0, segment_seconds=600, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert len(opener.calls) == 1  # 无重试: 修复替代了重新请求
    ass = service.artifacts.read_stage(job["payload"]["cache_key"], "final.ass")
    assert isinstance(ass, str) and "あんまなかった" in ass
    stored = service.artifacts.read_stage(job["payload"]["cache_key"], "asr_raw.json")
    assert isinstance(stored, list) and stored[0]["timing_invalid"] is False


class _Response:
    def __init__(self, payload: bytes, status: int = 200) -> None:
        self._payload = payload
        self.status = status

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class _FakeOpener:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.requests: list[urllib_request_like] = []

    def open(self, request: Any, timeout: float = 0) -> _Response:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class urllib_request_like:
    pass


def _http_error(status: int, message: str = "rate limited") -> Any:
    import urllib.error

    return urllib.error.HTTPError("url", status, "boom", None, __import__("io").BytesIO(  # type: ignore[arg-type]
        json.dumps({"error": {"message": message}}).encode()))


def test_transcribe_parses_real_verbose_json_with_offset() -> None:
    opener = _FakeOpener([_Response(json.dumps(REAL_VERBOSE_JSON).encode())])
    client = TranscriptionClient(resolve_config({"api_key": "k", "model": "m", "base_url": "https://x.example"}),
                                 opener=opener)
    result = client.transcribe(b"fake", language="ja", filename="a.flac", offset=600.0)
    assert result.words[0].start == pytest.approx(602.0)
    assert result.words[-1].end == pytest.approx(605.9)
    assert result.usage_seconds == 60
    assert result.cost_usd == pytest.approx(0.0016667, abs=1e-5)
    assert result.language == "ja"
    # 请求结构: multipart 带 verbose_json + 词/段粒度 + language。
    body = opener.requests[0].data.decode("utf-8", "replace") if isinstance(opener.requests[0].data, bytes) else ""
    assert "name=\"response_format\"\r\n\r\nverbose_json" in body
    assert 'name="timestamp_granularities[]"\r\n\r\nsegment' in body
    assert 'name="timestamp_granularities[]"\r\n\r\nword' in body
    assert 'name="language"\r\n\r\nja' in body


def test_transcribe_retries_429_then_succeeds() -> None:

    def raise_429() -> Any:
        error = _http_error(429, "quota")
        return error

    opener = _FakeOpener([raise_429(), _Response(json.dumps(REAL_VERBOSE_JSON).encode())])
    client = TranscriptionClient(
        resolve_config({"api_key": "k", "model": "m", "base_url": "https://x.example", "max_retries": 2}),
        opener=opener, sleep=lambda _s: None)
    result = client.transcribe(b"x", language="ja")
    assert result.usage_seconds == 60
    assert len(opener.requests) == 2


def test_transcribe_auth_error_is_not_retried() -> None:
    opener = _FakeOpener([_http_error(401, "bad key")])
    client = TranscriptionClient(
        resolve_config({"api_key": "k", "model": "m", "base_url": "https://x.example", "max_retries": 3}),
        opener=opener, sleep=lambda _s: None)
    with pytest.raises(TranscriptionError) as excinfo:
        client.transcribe(b"x", language="ja")
    assert excinfo.value.kind == "auth"
    assert "API Key" in str(excinfo.value)
    assert len(opener.requests) == 1


def test_transcribe_plain_text_without_timestamps_is_rejected() -> None:
    opener = _FakeOpener([_Response(json.dumps({"text": "只有文字"}).encode())])
    client = TranscriptionClient(resolve_config({"api_key": "k", "model": "m", "base_url": "https://x.example"}),
                                 opener=opener)
    with pytest.raises(TranscriptionError) as excinfo:
        client.transcribe(b"x", language="ja")
    assert excinfo.value.kind == "no_timestamps"


# ------------------------------------------------------------------- timeline


def _words(spec: list[tuple[float, float, str]]) -> list[WordTiming]:
    return [WordTiming(start, end, text) for start, end, text in spec]


def test_build_cues_splits_on_pause_and_punctuation() -> None:
    cues = build_cues(_words([
        (0.0, 0.5, "今日"), (0.6, 1.0, "は"), (1.1, 1.4, "いい天気"), (1.5, 1.8, "だね。"),
        (5.0, 5.4, "うん"),  # 3.2s 停顿 -> 新台词
        (5.5, 5.8, "そう"), (5.9, 6.2, "だね。"),
    ]), total_duration=30.0)
    assert len(cues) == 2
    assert cues[0]["start"] == 0.0 and cues[0]["end"] == pytest.approx(1.8)
    assert cues[0]["text"].endswith("だね。")
    assert cues[1]["start"] == pytest.approx(5.0)
    assert cues[0]["end"] < cues[1]["start"]


def test_build_cues_min_duration_and_no_overlap() -> None:
    # 快速连谈: 两条几乎贴着, 第二条极短(0.1s)语气词。
    cues = build_cues(_words([
        (0.0, 2.0, "あ" * 30),
        (2.02, 2.12, "ん？"),
        (2.3, 4.0, "はい"),
    ]), total_duration=10.0)
    for previous, following in itertools.pairwise(cues):
        assert previous["end"] <= following["start"] + 1e-6
        assert following["end"] - following["start"] >= 0.15
    assert all(cue["end"] <= 10.0 for cue in cues)
    assert all(cue["start"] >= 0 for cue in cues)


def test_build_cues_clamps_to_total_duration_and_drops_negative() -> None:
    cues = build_cues(_words([
        (-2.0, -1.0, "過去"),  # 负时间被丢弃/钳制
        (0.0, 0.4, "今"),
        (28.0, 28.5, "終"), (29.9, 40.0, "尾"),  # 超出总时长被钳制
    ]), total_duration=30.0)
    assert cues
    assert all(0 <= cue["start"] <= 30.0 for cue in cues)
    assert all(cue["end"] <= 30.0 for cue in cues)


def test_build_cues_empty_input_returns_empty() -> None:
    assert build_cues([], total_duration=30.0) == []


def test_build_cues_falls_back_to_segments_without_words() -> None:
    cues = build_cues([], segments=[
        SegmentTiming(1.0, 3.0, "セグメント1。"), SegmentTiming(5.0, 7.0, "セグメント2。"),
    ], total_duration=10.0)
    assert [cue["text"] for cue in cues] == ["セグメント1。", "セグメント2。"]
    assert cues[0]["start"] == 1.0


def test_build_cues_fills_segment_gaps_between_word_regions() -> None:
    """部分分段只有 segment 时间戳时, 不能因其他分段有词级结果就整段丢弃。"""
    cues = build_cues(
        _words([(1.0, 1.4, "こんにちは")]),
        segments=[
            SegmentTiming(1.0, 1.4, "こんにちは"),  # 与词级结果重合, 不重复
            SegmentTiming(600.0, 603.0, "ここだけ segment。"),
        ],
        total_duration=1000.0,
    )
    texts = [cue["text"] for cue in cues]
    assert texts.count("こんにちは") == 1
    assert "ここだけ segment。" in texts
    filled = next(cue for cue in cues if cue["text"] == "ここだけ segment。")
    assert filled["start"] == pytest.approx(600.0)
    assert filled["end"] == pytest.approx(603.0)


def test_build_cues_suppresses_long_segment_already_covered_by_words() -> None:
    """provider 合并两句形成 17 秒 segment 时, 词级字幕已覆盖其文字, 不再重复。"""
    cues = build_cues(
        _words([(545.39, 545.59, "え？"), (563.06, 564.22, "ね、いたでしょ？")]),
        segments=[SegmentTiming(545.39, 563.04, "え？ね、いたでしょ？")],
        total_duration=600.0,
    )
    texts = [cue["text"] for cue in cues]
    assert texts.count("え？") == 1
    assert texts.count("ね、いたでしょ？") == 1
    assert all(cue["end"] - cue["start"] <= 6.5 for cue in cues)


def test_build_cues_clamps_overlong_short_segment() -> None:
    """14 秒只显示"ど。"的超长短句应收敛成可读时长, 不长期压住画面。"""
    cues = build_cues(
        _words([(0.0, 0.5, "こんにちは")]),
        segments=[SegmentTiming(115.01, 128.96, "ど。")],
        total_duration=200.0,
    )
    short = next(cue for cue in cues if cue["text"] == "ど。")
    assert short["start"] == pytest.approx(115.01)
    assert short["end"] - short["start"] <= 1.5


def test_build_cues_clamps_long_segment_to_readable_max() -> None:
    """长 segment 最多保留 MAX_CUE_SECONDS, 不长期压住画面。"""
    long_text = "これは長いセリフで、字幕として表示するには長すぎるので時間を短くします。"
    cues = build_cues(
        _words([(0.0, 0.5, "こんにちは")]),
        segments=[SegmentTiming(100.0, 115.0, long_text)],
        total_duration=200.0,
    )
    segment_cues = [cue for cue in cues if cue["start"] >= 100.0]
    assert segment_cues
    assert max(cue["end"] for cue in segment_cues) <= 106.5 + 0.01


def test_build_cues_clamps_long_segment_without_words() -> None:
    """无词级结果、整段回退到 segment 时也要收敛超长段。"""
    cues = build_cues([], segments=[SegmentTiming(115.01, 128.96, "ど。")], total_duration=200.0)
    short = next(cue for cue in cues if cue["text"] == "ど。")
    assert short["start"] == pytest.approx(115.01)
    assert short["end"] - short["start"] <= 1.5


def test_build_cues_splits_oversized_fast_cue() -> None:
    text = "これは本当にとても長い一句であって読み切るのが大変な長さになっています、なんとかしたい。"
    cues = build_cues(_words([(0.0, 0.9, text)]), total_duration=30.0)
    assert len(cues) >= 2
    assert all(len(cue["text"]) < len(text) for cue in cues)


# ---------------------------------------------------------------- translation


class _ScriptedModel:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls = 0

    def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
        self.calls += 1
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _advancing_clock(step: float = 0.25) -> Any:
    state = {"now": 0.0}

    def tick() -> float:
        state["now"] += step
        return state["now"]

    return tick


def test_translate_batch_retries_missing_ids_with_feedback() -> None:
    cues = [{"id": "s0001", "text": "おはよう"}, {"id": "s0002", "text": "さようなら"}]
    model = _ScriptedModel([
        {"lines": [{"id": "s0001", "zh": "早上好"}]},  # 漏译 s0002
        {"lines": [{"id": "s0001", "zh": "早上好"}, {"id": "s0002", "zh": "再见"}]},
    ])
    outcome = translation_module.translate_batch(model, cues, title="测试", sleep=lambda _s: None,
                                                 clock=_advancing_clock())
    assert outcome.failures == []
    assert outcome.lines == {"s0001": "早上好", "s0002": "再见"}
    assert model.calls == 2


def test_translate_batch_retries_model_exception_then_lenient_fallback() -> None:
    cues = [{"id": "s0001", "text": "おはよう"}, {"id": "s0002", "text": "さようなら"}]
    model = _ScriptedModel([
        ValueError("AI HTTP 429"),
        ValueError("AI HTTP 500"),
        ValueError("AI HTTP 500"),
    ])
    outcome = translation_module.translate_batch(model, cues, title="测试", sleep=lambda _s: None,
                                                 clock=_advancing_clock())
    assert outcome.lines == {}
    assert set(outcome.failures) == {"s0001", "s0002"}


def test_translate_batch_aborts_immediately_on_hard_provider_error() -> None:
    cues = [{"id": "s0001", "text": "おはよう"}]
    model = _ScriptedModel([ValueError("AI HTTP 402")])
    with pytest.raises(translation_module.TranslationUnavailable):
        translation_module.translate_batch(model, cues, title="测试", sleep=lambda _s: None,
                                           clock=_advancing_clock())
    assert model.calls == 1


def test_translate_batch_rejects_duplicate_and_oversized() -> None:
    cues = [{"id": "s0001", "text": "はい"}]
    model = _ScriptedModel([
        {"lines": [{"id": "s0001", "zh": "是"}, {"id": "s0001", "zh": "重复"}]},  # 重复 id
        {"lines": [{"id": "s0001", "zh": "是" * 400}]},  # 异常长度
        {"lines": [{"id": "s0001", "zh": "是"}]},
    ])
    outcome = translation_module.translate_batch(model, cues, title="t", sleep=lambda _s: None,
                                                 clock=_advancing_clock())
    assert outcome.lines == {"s0001": "是"}


def test_glossary_build_parses_model_output() -> None:
    model = _ScriptedModel([{"names": [{"ja": "リムル", "zh": "利姆尔"}],
                             "terms": [{"ja": "大賢者", "zh": "大贤者"}], "style": "轻松日常"}])
    glossary = translation_module.build_glossary(model, [{"id": "s0001", "text": "リムル"}], "转生史莱姆",
                                                 sleep=lambda _s: None)
    assert glossary["names"] == [{"ja": "リムル", "zh": "利姆尔"}]
    assert glossary["style"] == "轻松日常"


# ------------------------------------------------------------ subtitle output


def test_ass_output_bilingual_structure_and_sanitization() -> None:
    cues = [
        {"id": "s0001", "start": 0.0, "end": 2.5, "text": "おはよう{\\pos(1,1)}ございます"},
        {"id": "s0002", "start": 3.0, "end": 5.0, "text": "テスト"},
    ]
    ass = build_bilingual_ass(cues, {"s0001": "早上好", "s0002": "早安\n咖啡"}, title="测试番剧")
    assert "PlayResX: 1920" in ass and "PlayResY: 1080" in ass
    # 逐字段复刻 Haruhana 双语样式(字体为合法替代, 其余一致)。
    assert "WrapStyle: 2" in ass and "ScaledBorderAndShadow: yes" in ass
    cn_style = next(line for line in ass.splitlines() if line.startswith("Style: CN,"))
    jp_style = next(line for line in ass.splitlines() if line.startswith("Style: JP,"))
    # 美化后主对白样式: CN 66px 暖炭黑描边+柔和投影, JP 48px 浅珠白形成清晰层级。
    assert cn_style == ("Style: CN,思源黑体 CN Medium,66,&H00FFFFFF,&H000000FF,&H00201C18,&H64141414,"
                        "0,0,0,0,100,100,2,0,1,2.8,1.4,2,60,60,64,1")
    assert jp_style == ("Style: JP,思源黑体 CN Medium,48,&H00F2F4F8,&H000000FF,&H00201C18,&H64141414,"
                        "0,0,0,0,100,100,0.5,0,1,2.2,1.1,2,60,60,14,1")
    # 同步定义多人柔和配色样式与 OP/ED/插入曲/次要声源专属样式。
    assert "Style: CN_ALT," in ass and "Style: OP_CN," in ass and "Style: ED_CN," in ass
    assert int(cn_style.split(",")[-2]) > int(jp_style.split(",")[-2])
    cn_line = next(line for line in ass.splitlines() if ",CN," in line)
    jp_line = next(line for line in ass.splitlines() if ",JP," in line)
    assert cn_line.startswith("Dialogue: 0,0:00:00.00,0:00:02.50,CN,")
    assert jp_line.startswith("Dialogue: 0,0:00:00.00,0:00:02.50,JP,")
    assert "\\pos(960,1002)" in cn_line
    # 自定义字体经参数生效, 未单独指定原文行字体时两行共用。
    custom = build_bilingual_ass(cues, {"s0001": "早上好"}, font_family="森泽UD黎明体 Gb4 B")
    assert "Style: CN,森泽UD黎明体 Gb4 B,66," in custom
    assert "Style: JP,森泽UD黎明体 Gb4 B,48," in custom
    # 按语言分字体: 译文行与原文行可使用不同 family。
    by_language = build_bilingual_ass(cues, {"s0001": "早上好"}, font_family="中文专用",
                                      source_font_family="日文专用")
    assert "Style: CN,中文专用,66," in by_language
    assert "Style: JP,日文专用,48," in by_language
    # 台词文本里的覆盖块被清洗(我们自己的行首 \pos 定位除外), 换行被压平。
    assert "{\\pos(1,1)}" not in ass
    assert "早安 咖啡" in ass
    assert parse_ass_duration_seconds(ass) == pytest.approx(5.0)


def test_srt_output_bilingual_blocks() -> None:
    cues = [{"id": "s0001", "start": 1.0, "end": 3.0, "text": "こんにちは"}]
    srt = build_bilingual_srt(cues, {"s0001": "你好"})
    assert "00:00:01,000 --> 00:00:03,000" in srt
    assert srt.index("你好") < srt.index("こんにちは")  # 中文在上


def test_format_ass_time() -> None:
    assert format_ass_time(0) == "0:00:00.00"
    assert format_ass_time(3661.25) == "1:01:01.25"
    assert format_ass_time(-5) == "0:00:00.00"
    # 秒位四舍五入必须向分钟进位, 不能产出非法的 "60.00"。
    assert format_ass_time(59.996) == "0:01:00.00"
    assert format_ass_time(59.994) == "0:00:59.99"
    assert format_ass_time(3599.999) == "1:00:00.00"


# --------------------------------------------------------------------- policy


def test_permission_node_registered() -> None:
    assert "subtitle.ai_generate" in ALL_PERMISSIONS
    tree_text = json.dumps(PERMISSION_TREE, ensure_ascii=False)
    assert "subtitle.ai_generate" in tree_text
    assert "AI 生成字幕" in tree_text


# ------------------------------------------------------------------- settings


def test_settings_roundtrip_and_api_key_redaction(tmp_path: Path) -> None:
    store = AppSettingsStore(tmp_path / "app-settings.json")
    store.update_from_payload({"aisubs": {
        "enabled": True, "base_url": "https://openrouter.ai/api/v1/", "model": "microsoft/mai-transcribe-2",
        "api_key": "sk-or-v1-test", "segment_seconds": 300, "overlap_seconds": 2.0,
        "per_user_active_limit": 3, "max_concurrent": 2, "request_timeout": 600, "max_retries": 2,
        "translate_batch_size": 20, "language": "ja", "font_family": "思源黑体 CN Medium",
        "fonts": {"zh": "中文专用", "jpn": " 日文字体;{} ", "bad!": "忽略", "en": ""},
    }})
    private = store.private_payload()["aisubs"]
    assert private["enabled"] is True
    assert private["api_key"] == "sk-or-v1-test"
    assert private["base_url"] == "https://openrouter.ai/api/v1"
    assert private["segment_seconds"] == 300
    assert private["overlap_seconds"] == 2.0
    assert private["font_family"] == "思源黑体 CN Medium"
    assert private["fonts"] == {"zh": "中文专用", "ja": "日文字体"}
    public = store.public_payload()["aisubs"]
    assert public["fonts"] == {"zh": "中文专用", "ja": "日文字体"}
    assert "api_key" not in public
    assert public["api_key_set"] is True
    # 留空提交不清空已存密钥; clear 标志才清除。
    store.update_from_payload({"aisubs": {"api_key": ""}})
    assert store.private_payload()["aisubs"]["api_key"] == "sk-or-v1-test"
    store.update_from_payload({"aisubs": {"clear_aisubs_api_key": True}})
    assert store.private_payload()["aisubs"]["api_key"] == ""


def test_settings_reject_invalid_values(tmp_path: Path) -> None:
    store = AppSettingsStore(tmp_path / "app-settings.json")
    with pytest.raises(ValueError):
        store.update_from_payload({"aisubs": {"provider": "unknown-stt"}})
    with pytest.raises(ValueError):
        store.update_from_payload({"aisubs": {"base_url": "ftp://bad"}})
    with pytest.raises(ValueError):
        store.update_from_payload({"aisubs": {"segment_seconds": 5}})
    with pytest.raises(ValueError):
        store.update_from_payload({"aisubs": {"max_concurrent": 99}})
    with pytest.raises(ValueError):
        store.update_from_payload({"aisubs": {"fonts": ["not-a-map"]}})


# ------------------------------------------------------- full pipeline (fake)


class _FakeConfiguration:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload

    def private_payload(self) -> dict[str, Any]:
        return json.loads(json.dumps(self._payload))


class _FakePlaybackSources:
    def __init__(self, video_path: Path, duration: float) -> None:
        self.video_path = video_path
        self.duration = duration

    def video_payload(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str = "tv") -> dict[str, Any]:
        return {
            "ok": True,
            "item": {"title": "测试番剧"},
            "episode": episode,
            "file": {"path": str(self.video_path), "name": self.video_path.name, "duration": self.duration},
        }

    def ensure_media_file_path(self, path: Path) -> Path:
        return path


class _FakeSubtitles:
    def __init__(self, video_path: Path) -> None:
        self.video_path = video_path
        self.saved: list[str] = []

    def subtitle_payload(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        subtitles = [
            {"id": f"local-{index}", "name": name, "deletable": True, "source": "local"}
            for index, name in enumerate(self.saved)
        ]
        return {"ok": True, "subtitles": subtitles}

    def store_generated_subtitle(self, _bangumi_id: int, _episode: float, _file_index: int,
                                 filename: str, data: bytes, episode_kind: str = "tv", **_options: Any) -> dict[str, Any]:
        # sync85 kind 穿透: 生产签名带 episode_kind(SP/正片分组解析)。
        assert filename.startswith("[aniplayer生成]")
        target = self.video_path.with_name(filename)
        target.write_bytes(data)
        if target.name not in self.saved:
            self.saved.append(target.name)
        return {"ok": True, "subtitle": {"id": "new-sub", "name": target.name},
                "subtitles": self.subtitle_payload()["subtitles"]}

    def resolve_subtitle_path(self, _bangumi_id: int, _episode: float, _file_index: int,
                              subtitle_id: str, episode_kind: str = "tv") -> Path:
        index = int(str(subtitle_id).removeprefix("local-"))
        return self.video_path.with_name(self.saved[index])

    def delete_subtitle_payload(self, _bangumi_id: int, _episode: float, _file_index: int,
                                subtitle_id: str, episode_kind: str = "tv") -> dict[str, Any]:
        remaining: list[str] = []
        for index, name in enumerate(self.saved):
            if f"local-{index}" == subtitle_id:
                (self.video_path.with_name(name)).unlink(missing_ok=True)
                continue
            remaining.append(name)
        self.saved = remaining
        return {"ok": True, "subtitles": self.subtitle_payload()["subtitles"]}


class _FakeModelAdapter:
    def __init__(self) -> None:
        self.available = True
        self.calls = 0

    def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
        self.calls += 1
        user = messages[-1]["content"]
        if "整集" in messages[0]["content"] or "术语" in user:
            return {"names": [{"ja": "リムル", "zh": "利姆尔"}], "terms": [], "style": "日常"}
        lines = json.loads(user)["lines"]
        return {"lines": [{"id": row["id"], "zh": f"译{row['text']}"} for row in lines]}


class _FakeResearch:
    def __init__(self, model: _FakeModelAdapter) -> None:
        self._model = model

    @property
    def model(self) -> Any:
        return lambda: self._model


class _FakeWebAuth:
    def is_admin(self, user: dict[str, Any]) -> bool:
        return bool(user.get("role") == "admin")


class _FakeGuard:
    """ffprobe 返回带 jpn 音轨的 json; ffmpeg 命令落一个假 flac。"""

    def __init__(self, duration: float, tracks: list[dict[str, Any]] | None = None) -> None:
        self.duration = duration
        self.tracks = tracks or [{"index": 1, "codec_type": "audio", "codec_name": "aac",
                                  "channels": 2, "tags": {"language": "jpn", "title": "Main"}}]
        self.ffmpeg_calls = 0

    def probe_readable(self, path: Any, timeout: float = 12.0, *, check_matroska: bool = False) -> None:
        # 生产守卫: check_matroska 时对 Matroska 容器做截断预拒; 测试默认直通,
        # 用例把 truncated 设为 True 模拟截断源。
        if getattr(self, "truncated", False) and check_matroska:
            raise ValueError("源文件不完整，请重新取回完整的媒体文件")

    def run_probe(self, cmd: list[str], path: Any, timeout: float | None = None) -> subprocess.CompletedProcess[bytes]:
        if cmd and cmd[0] == "ffmpeg":
            self.ffmpeg_calls += 1
            target = Path(cmd[-1])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"fLaC-fake-audio")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        document = {
            "streams": [dict(track, index=track["index"]) for track in self.tracks],
            "format": {"duration": self.duration},
        }
        return subprocess.CompletedProcess(cmd, 0, json.dumps(document).encode(), b"")


class _RecordingOpener:
    """返回按段构造的 verbose_json(相对时间), 记录调用并可挂钩子。"""

    def __init__(self, words_spec: list[tuple[float, float, str]], *, on_call: Any = None) -> None:
        self.words_spec = words_spec
        self.calls: list[bytes] = []
        self.on_call = on_call
        self.lock = threading.Lock()

    def open(self, request: Any, timeout: float = 0) -> _Response:
        with self.lock:
            self.calls.append(request.data)
        if self.on_call is not None:
            self.on_call(len(self.calls))
        words = [{"word": text, "start": start, "end": end} for start, end, text in self.words_spec]
        payload = {
            "text": " ".join(text for _s, _e, text in self.words_spec),
            "usage": {"seconds": 60, "cost": 0.0016},
            "language": "ja", "duration": 60,
            "segments": [], "words": words,
        }
        return _Response(json.dumps(payload).encode())


def _verbose_json(words: list[tuple[float, float, str]], *, usage_seconds: float = 60.0,
                 segments: list[tuple[float, float, str]] | None = None) -> dict[str, Any]:
    return {
        "text": " ".join(text for _start, _end, text in words),
        "usage": {"seconds": usage_seconds, "cost": 0.0016 if usage_seconds else 0.0},
        "language": "ja", "duration": 60,
        "words": [{"word": text, "start": start, "end": end} for start, end, text in words],
        "segments": [{"start": start, "end": end, "text": text}
                     for start, end, text in (segments or [])],
    }


def _bad_timing_json() -> dict[str, Any]:
    """2026-11-06 第 6 集同形: 多个长 token 被压进不足 0.4 秒。"""
    return _verbose_json([
        (1.00, 1.04, "トモちゃんの"),
        (1.08, 1.12, "バカ！せっか"),
        (1.16, 1.20, "くボートを"),
        (1.24, 1.28, "借りてきた"),
    ])


class _ScriptedOpener(_RecordingOpener):
    """按调用序号或分段文件名(chunk-XXX.flac)返回预设 verbose_json; 支持模拟偶发空响应与并发波次。"""

    _FILENAME_RE = re.compile(rb'filename="([^"]+)"')

    def __init__(
        self,
        payloads: list[dict[str, Any]] | None = None,
        *,
        by_chunk: dict[str, list[dict[str, Any] | BaseException]] | None = None,
    ) -> None:
        super().__init__([])
        self.payloads = payloads or []
        self.by_chunk = by_chunk
        self._chunk_counts: dict[str, int] = {}

    def open(self, request: Any, timeout: float = 0) -> _Response:
        body = request.data if isinstance(request.data, (bytes, bytearray)) else b""
        with self.lock:
            self.calls.append(bytes(body))
            if self.by_chunk is not None:
                match = self._FILENAME_RE.search(body)
                name = match.group(1).decode("utf-8", "replace") if match else ""
                seq = self.by_chunk.get(name) or self.by_chunk.get("*")
                if not seq:
                    raise AssertionError(f"unexpected chunk filename in scripted opener: {name!r}")
                count = self._chunk_counts.get(name, 0)
                self._chunk_counts[name] = count + 1
                item = seq[min(count, len(seq) - 1)]
            else:
                index = min(len(self.calls) - 1, len(self.payloads) - 1)
                item = self.payloads[index]
        if isinstance(item, BaseException):
            raise item
        return _Response(json.dumps(item).encode())


def _make_pipeline(tmp_path: Path, *, duration: float = 120.0, segment_seconds: int = 600,
                   per_user_limit: int = 2, tracks: list[dict[str, Any]] | None = None,
                   opener: _RecordingOpener | None = None, model: _FakeModelAdapter | None = None,
                   sleep: Any = time.sleep, aisubs_extra: dict[str, Any] | None = None):
    video_path = tmp_path / "video dir" / "Test - 01 [1080p].mkv"
    video_path.parent.mkdir(parents=True, exist_ok=True)
    video_path.write_bytes(b"fake-video")
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs_store = SqliteJobStore(repository, tmp_path / "jobs.lock")
    jobs_service = BackgroundJobService(jobs_store)

    class _Runtime:
        pass

    runtime = _Runtime()
    runtime.repository = repository
    aisubs_payload: dict[str, Any] = {
        "enabled": True, "api_key": "sk-test", "model": "test-stt", "base_url": "https://stt.example",
        "language": "ja", "segment_seconds": segment_seconds, "per_user_active_limit": per_user_limit,
    }
    if aisubs_extra:
        aisubs_payload.update(aisubs_extra)
    runtime.configuration = _FakeConfiguration({"aisubs": aisubs_payload})
    runtime.playback_sources = _FakePlaybackSources(video_path, duration)
    runtime.subtitles = _FakeSubtitles(video_path)
    model = model or _FakeModelAdapter()
    runtime.research = _FakeResearch(model)
    runtime.web_auth = _FakeWebAuth()
    runtime.jobs = jobs_service.capabilities()
    opener = opener or _RecordingOpener([(1.0, 1.4, "こんにちは"), (2.0, 2.5, "世界")])
    service = AiSubtitleService(
        runtime,
        ffmpeg_path=lambda: "ffmpeg",
        ffprobe_path=lambda: "ffprobe",
        artifacts_dir=lambda: tmp_path / "transcode-cache",
        opener_factory=lambda: opener,
        sleep=sleep,
    )
    runtime.ai_subtitles = service
    guard = _FakeGuard(duration, tracks)
    return service, jobs_service, guard, opener, model, video_path


USER = {"id": "u1", "username": "viewer", "role": "user"}
ACTOR = JobActor.from_user(USER)


def test_full_pipeline_creates_bilingual_subtitle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(tmp_path, duration=120.0)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert result["created"] is True
    job_id = result["job"]["id"]
    service.run_job(job_id)
    job = jobs_service.get(job_id)
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert job["percent"] == 100
    stages = {stage["key"]: stage["status"] for stage in job["aisubs"]["stages"]}
    assert stages["asr"] == "success" and stages["translate"] == "success" and stages["save"] == "success"
    ass_path = video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass")
    srt_path = video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.srt")
    assert ass_path.exists() and not srt_path.exists()
    ass = ass_path.read_text(encoding="utf-8")
    assert "Style: CN,思源黑体 CN Medium,66," in ass and "\\pos(960,1002)" in ass
    assert "こんにちは" in ass and "译こんにちは" in ass
    assert job["aisubs"]["cost_usd"] == pytest.approx(0.0016)
    usage = service.usage_payload()
    assert usage["total"]["jobs"] == 1 and usage["total"]["cost_usd"] > 0
    # 用量/统计走 repository 缓存。
    assert repository_has_cache(tmp_path, "aisubs_usage", "total")
    # 字幕列表能看到唯一的 AI 字幕(只生成一份 ASS, 不再同时生成 SRT)。
    status = service.status_payload(ACTOR, 7, 1, 0)
    assert [item["name"] for item in status["existing"]] == [ass_path.name]


def test_queued_subtitle_job_rejects_same_size_and_mtime_replacement(tmp_path, monkeypatch):
    import os

    service, jobs, guard, _opener, _model, path = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    job_id = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})["job"]["id"]
    before = path.stat()
    staged = path.with_suffix(".replace")
    staged.write_bytes(b"x" * before.st_size)
    os.utime(staged, ns=(before.st_atime_ns, before.st_mtime_ns))
    staged.replace(path)
    service.run_job(job_id)
    job = jobs.get(job_id)
    assert job["status"] == "failed"
    assert "原始片源已变化" in str(job)
    assert not list(path.parent.glob("*.ass"))


def test_success_closes_queue_stage(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """首个真实阶段开始时 queue 必须收尾, 否则已完成卡片仍显示等待处理。"""
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    queue = next(stage for stage in job["aisubs"]["stages"] if stage["key"] == "queue")
    assert queue["status"] == "success"
    assert queue.get("finished_at")


def test_full_pipeline_uses_language_specific_fonts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, aisubs_extra={"font_family": "默认字体",
                                "fonts": {"zh": "中文专用", "ja": "日文专用"}})
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    assert jobs_service.get(result["job"]["id"])["status"] == "succeeded"
    ass_path = video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass")
    ass = ass_path.read_text(encoding="utf-8")
    assert "Style: CN,中文专用,66," in ass
    assert "Style: JP,日文专用,48," in ass


def repository_has_cache(tmp_path: Path, namespace: str, key: str) -> bool:
    repository = StateRepository(tmp_path / "state.db")
    return repository.get_cache_entry(namespace, key) is not None


def test_status_payload_tracks_and_default_pick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracks = [
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2,
         "tags": {"language": "chi", "title": "普通话"}},
        {"index": 2, "codec_type": "audio", "codec_name": "aac", "channels": 2,
         "tags": {"language": "jpn", "title": "日本語"}},
    ]
    service, _jobs, guard, _opener, _model, _path = _make_pipeline(tmp_path, tracks=tracks)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    status = service.status_payload(ACTOR, 7, 1, 0)
    assert status["default_track_index"] == 2  # 优先日语
    assert status["ambiguous_track"] is False
    assert any("日语" in track["label"] for track in status["tracks"])


def test_submit_requires_track_choice_when_ambiguous(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tracks = [
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2, "tags": {}},
        {"index": 2, "codec_type": "audio", "codec_name": "aac", "channels": 2, "tags": {}},
    ]
    service, _jobs, guard, _opener, _model, _path = _make_pipeline(tmp_path, tracks=tracks)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    with pytest.raises(SubmissionRejected) as excinfo:
        service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert excinfo.value.code == "track_required"
    # 显式选择后可通过。
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0, "track_index": 2})
    assert result["created"] is True


def test_submit_rejects_when_feature_disabled(tmp_path: Path) -> None:
    service, _jobs, _guard, _opener, _model, _path = _make_pipeline(tmp_path)
    object.__setattr__(service._runtime.configuration, "_payload",
                       {"aisubs": {"enabled": False, "api_key": "k"}})
    with pytest.raises(SubmissionRejected) as excinfo:
        service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert excinfo.value.code == "not_configured"


def test_submit_idempotent_while_active_and_user_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=3600.0, segment_seconds=600, per_user_limit=1)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    with pytest.raises(SubmissionRejected) as active:
        service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert active.value.code == "active_exists"
    # 同一用户另一部剧也受 per_user_active_limit=1 限制。
    with pytest.raises(SubmissionRejected) as limited:
        service.submit_payload(ACTOR, {"bangumi_id": 9, "episode": 2, "file": 0})
    assert limited.value.code == "user_limit"


def test_multi_chunk_pipeline_merges_offsets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 180s 音轨, 60s 分段 -> 3 段; 每段相对 1~3s 有词, 合并后绝对时间分布在三段开头。
    def words_for_call() -> list[tuple[float, float, str]]:
        return [(1.0, 1.4, "こんにちは"), (2.0, 2.5, "世界")]

    opener = _RecordingOpener(words_for_call())
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=180.0, segment_seconds=60, opener=opener)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert len(opener.calls) == 3
    ass = service.artifacts.read_stage(job["payload"]["cache_key"], "final.ass")
    assert isinstance(ass, str)
    assert "0:00:01.00" in ass      # 第 1 段 offset 0 + 词 1.0
    assert "0:00:59.50" in ass      # 第 2 段 offset 58.5 + 词 1.0 = 59.5
    assert "0:01:58.00" in ass      # 第 3 段 offset 117 + 词 1.0 = 118


def test_segments_only_chunk_is_not_dropped_from_subtitles(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """中间分段只有 segment 时间戳时, 不能被其他分段的词级结果整段挤掉。"""
    opener = _ScriptedOpener(by_chunk={
        "chunk-000.flac": [_verbose_json([(1.0, 1.4, "最初")])],
        "chunk-058.flac": [_verbose_json([], segments=[(1.0, 3.0, "中段台词")])],
        "chunk-117.flac": [_verbose_json([(1.0, 1.4, "最後")])],
    })
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=180.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    ass = service.artifacts.read_stage(job["payload"]["cache_key"], "final.ass")
    assert isinstance(ass, str)
    assert "中段台词" in ass
    assert "0:00:59.50" in ass  # 第 2 段 offset 58.5 + segment 1.0
    assert "0:01:58.00" in ass  # 第 3 段 offset 117 + 词 1.0


def test_empty_asr_chunk_is_retried_before_saving(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """偶发空 200 响应(未计费)必须重试, 不能当作无对白留下十分钟空洞。"""
    opener = _ScriptedOpener(by_chunk={
        "chunk-000.flac": [_verbose_json([(1.0, 1.4, "最初")])],
        "chunk-058.flac": [
            _verbose_json([], usage_seconds=0.0),
            _verbose_json([], usage_seconds=0.0),
            _verbose_json([(1.0, 1.4, "中段复得")]),
        ],
        "chunk-117.flac": [_verbose_json([(1.0, 1.4, "最後")])],
    })
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=180.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert len(opener.calls) == 5
    ass = service.artifacts.read_stage(job["payload"]["cache_key"], "final.ass")
    assert isinstance(ass, str)
    assert "中段复得" in ass and "0:00:59.50" in ass
    assert "0:01:58.00" in ass
    assert job["aisubs"]["usage_seconds"] == pytest.approx(180.0)


def test_empty_asr_chunk_fails_instead_of_partial_subtitle_and_resumes(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """重试后仍空且未计费: 中止任务而不是保存缺段字幕; 重试只补该段。"""
    opener = _ScriptedOpener(by_chunk={
        "chunk-000.flac": [_verbose_json([(1.0, 1.4, "最初")])],
        "chunk-058.flac": [
            _verbose_json([], usage_seconds=0.0),
            _verbose_json([], usage_seconds=0.0),
            _verbose_json([], usage_seconds=0.0),
        ],
        "chunk-117.flac": [_verbose_json([(1.0, 1.4, "最後")])],
    })
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, duration=180.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "failed"
    assert len(opener.calls) == 5  # 第 1 段 + 第 2 段三次尝试 + 第 3 段
    assert "第 2 段" in str(job.get("error") or "")
    assert "空结果" in str(job.get("error") or "")
    assert not video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass").exists()
    # 已识别分段保留, 空分段记录在工件中, manifest 不标记 done。
    cache_key = job["payload"]["cache_key"]
    stored = service.artifacts.read_stage(cache_key, "asr_raw.json")
    assert isinstance(stored, list) and len(stored) == 3
    assert service.artifacts.load_manifest(cache_key)["asr"]["done"] is False

    retry_opener = _ScriptedOpener([_verbose_json([(1.0, 1.4, "中段复得")])])
    service._opener_factory = lambda: retry_opener  # type: ignore[assignment]
    second = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(second["job"]["id"])
    retried = jobs_service.get(second["job"]["id"])
    assert retried is not None and retried["status"] == "succeeded", retried.get("error")
    # 只补做空掉的第 2 段, 其它分段复用缓存不重复计费。
    assert len(retry_opener.calls) == 1
    ass = service.artifacts.read_stage(cache_key, "final.ass")
    assert isinstance(ass, str)
    assert "最初" in ass and "中段复得" in ass and "最後" in ass
    assert service.usage_payload()["total"]["audio_seconds"] == pytest.approx(180.0)


def test_all_empty_asr_without_billing_is_not_reported_as_no_dialogue(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """整集空结果且零计费是 provider 异常, 不能静默当成"无对白"。"""
    opener = _ScriptedOpener([_verbose_json([], usage_seconds=0.0)])
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, duration=120.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "failed"
    assert "全部分段" in str(job.get("error") or "")
    assert not video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass").exists()


def test_cached_asr_with_unbilled_empty_chunk_is_repaired(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """旧版本把空 200 响应写成 done=True; 新版本应只重跑缺失分段并修复字幕。"""
    opener = _ScriptedOpener([_verbose_json([(1.0, 1.4, "中段复得")])])
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, duration=180.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    cache_key = video_cache_key(video_path)
    service.artifacts.write_stage(cache_key, "asr_raw.json", [
        {"offset": 0.0, "duration": 60.0, "planned_duration": 60.0, "language": "ja",
         "text": "最初", "usage_seconds": 60.0, "cost_usd": 0.0016,
         "words": [{"s": 1.0, "e": 1.4, "t": "最初"}], "segments": []},
        {"offset": 58.5, "duration": 60.0, "planned_duration": 60.0, "language": "ja",
         "text": "", "usage_seconds": 0.0, "cost_usd": 0.0, "words": [], "segments": []},
        {"offset": 117.0, "duration": 63.0, "planned_duration": 63.0, "language": "ja",
         "text": "最後", "usage_seconds": 60.0, "cost_usd": 0.0016,
         "words": [{"s": 1.0, "e": 1.4, "t": "最後"}], "segments": []},
    ])
    service.artifacts.update_manifest(cache_key, asr={
        "signature": service_module.asr_signature("test-stt", "ja", 1), "done": True,
        "segment_seconds": 60, "cost_usd": 0.0032, "usage_seconds": 120.0,
    })
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert len(opener.calls) == 1
    ass = service.artifacts.read_stage(cache_key, "final.ass")
    assert isinstance(ass, str)
    assert "最初" in ass and "中段复得" in ass and "最後" in ass
    assert "0:00:59.50" in ass


def test_bad_timing_chunk_is_retried_before_saving(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """压缩时间戳的分段先重试; 重试正常后不得把坏结果写进字幕。"""
    opener = _ScriptedOpener([_bad_timing_json(), _verbose_json([(1.0, 1.4, "こんにちは")])])
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=120.0, segment_seconds=600, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert len(opener.calls) == 2
    ass = service.artifacts.read_stage(job["payload"]["cache_key"], "final.ass")
    assert isinstance(ass, str)
    assert "こんにちは" in ass
    assert "トモちゃんの" not in ass


def test_bad_timing_chunk_fails_and_resumes_only_that_chunk(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """重试后仍压缩/超长: 中止任务而不是保存重叠闪烁字幕; 重试只补该段。"""
    opener = _ScriptedOpener(by_chunk={
        "chunk-000.flac": [_verbose_json([(1.0, 1.4, "最初")])],
        "chunk-058.flac": [_bad_timing_json(), _bad_timing_json(), _bad_timing_json()],
        "chunk-117.flac": [_verbose_json([(1.0, 1.4, "最後")])],
    })
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, duration=180.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "failed"
    assert len(opener.calls) == 5
    assert "第 2 段" in str(job.get("error") or "")
    assert "时间戳异常" in str(job.get("error") or "")
    assert not video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass").exists()
    cache_key = job["payload"]["cache_key"]
    stored = service.artifacts.read_stage(cache_key, "asr_raw.json")
    assert isinstance(stored, list) and len(stored) == 3
    assert stored[1].get("timing_invalid") is True
    assert service.artifacts.load_manifest(cache_key)["asr"]["done"] is False

    retry_opener = _ScriptedOpener([_verbose_json([(1.0, 1.4, "中段复得")])])
    service._opener_factory = lambda: retry_opener  # type: ignore[assignment]
    second = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(second["job"]["id"])
    retried = jobs_service.get(second["job"]["id"])
    assert retried is not None and retried["status"] == "succeeded", retried.get("error")
    assert len(retry_opener.calls) == 1
    ass = service.artifacts.read_stage(cache_key, "final.ass")
    assert isinstance(ass, str)
    assert "最初" in ass and "中段复得" in ass and "最後" in ass


def test_cached_asr_with_bad_timing_is_repaired(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """旧 done=True 缓存若含压缩时间戳, 重新生成只重跑该分段并修复字幕。"""
    opener = _ScriptedOpener([_verbose_json([(1.0, 1.4, "中段复得")])])
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, duration=180.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    cache_key = video_cache_key(video_path)
    service.artifacts.write_stage(cache_key, "asr_raw.json", [
        {"offset": 0.0, "duration": 60.0, "planned_duration": 60.0, "language": "ja",
         "text": "最初", "usage_seconds": 60.0, "cost_usd": 0.0016,
         "words": [{"s": 1.0, "e": 1.4, "t": "最初"}], "segments": []},
        {"offset": 58.5, "duration": 60.0, "planned_duration": 60.0, "language": "ja",
         "text": "トモちゃんのバカ", "usage_seconds": 60.0, "cost_usd": 0.0016,
         "words": [
             {"s": 59.0, "e": 59.04, "t": "トモちゃんの"},
             {"s": 59.08, "e": 59.12, "t": "バカ！せっか"},
             {"s": 59.16, "e": 59.20, "t": "くボートを"},
         ], "segments": []},
        {"offset": 117.0, "duration": 63.0, "planned_duration": 63.0, "language": "ja",
         "text": "最後", "usage_seconds": 60.0, "cost_usd": 0.0016,
         "words": [{"s": 1.0, "e": 1.4, "t": "最後"}], "segments": []},
    ])
    service.artifacts.update_manifest(cache_key, asr={
        "signature": service_module.asr_signature("test-stt", "ja", 1), "done": True,
        "segment_seconds": 60, "cost_usd": 0.0048, "usage_seconds": 180.0,
    })
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert len(opener.calls) == 1
    ass = service.artifacts.read_stage(cache_key, "final.ass")
    assert isinstance(ass, str)
    assert "中段复得" in ass
    assert "トモちゃんの" not in ass


def test_cancel_between_chunks_stops_billing_and_keeps_artifacts(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(tmp_path, duration=180.0, segment_seconds=60)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)

    def on_call(count: int) -> None:
        if count == 1:  # 第一段识别完成后请求取消。
            jobs_service.job_action({"job_id": job_id_holder["id"], "action": "cancel"}, ACTOR)

    job_id_holder: dict[str, str] = {}
    opener = _RecordingOpener([(1.0, 1.4, "こんにちは")], on_call=on_call)
    service._opener_factory = lambda: opener  # type: ignore[assignment]
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    job_id_holder["id"] = result["job"]["id"]
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "canceled"
    # 取消发生在两次计费调用之间: 只产生了 1 次识别调用。
    assert len(opener.calls) == 1
    # 已完成段落落盘, 重试可复用。
    cache_key = job["payload"]["cache_key"]
    assert isinstance(service.artifacts.read_stage(cache_key, "asr_raw.json"), list)
    assert not (service.artifacts.directory(cache_key) / "tmp").exists()
    # 取消前已发生的 ASR 费用必须入账, 不能因未完成而低报。
    usage = service.usage_payload()
    assert usage["total"]["jobs"] == 1
    assert usage["total"]["cost_usd"] == pytest.approx(0.0016)
    assert usage["total"]["audio_seconds"] == pytest.approx(60.0)


def test_retry_after_success_reuses_asr_without_new_billing(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, jobs_service, guard, opener, _model, _path = _make_pipeline(tmp_path, duration=120.0)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    first = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(first["job"]["id"])
    assert jobs_service.get(first["job"]["id"])["status"] == "succeeded"
    calls_after_first = len(opener.calls)
    # 只重新翻译: ASR 结果复用, 不得新增计费调用。
    usage_after_first = service.usage_payload()["total"]
    second = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0, "mode": "retranslate"})
    service.run_job(second["job"]["id"])
    assert jobs_service.get(second["job"]["id"])["status"] == "succeeded"
    assert len(opener.calls) == calls_after_first
    # 纯复用 ASR 的重翻任务没有新识别费用, 不得把历史费用重复计入用量。
    usage_after_second = service.usage_payload()["total"]
    assert usage_after_second["jobs"] == usage_after_first["jobs"] == 1
    assert usage_after_second["cost_usd"] == pytest.approx(usage_after_first["cost_usd"])
    assert usage_after_second["audio_seconds"] == pytest.approx(usage_after_first["audio_seconds"])


def test_retranslate_without_cache_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _jobs, guard, _opener, _model, _path = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    with pytest.raises(SubmissionRejected) as excinfo:
        service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0, "mode": "retranslate"})
    assert excinfo.value.code == "no_asr_cache"


def test_no_dialogue_completes_without_subtitles(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _RecordingOpener([])  # 无词: 纯音乐/静音
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(tmp_path, opener=opener)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded"
    assert "未识别到对白" in str(job.get("result", {}).get("message", ""))
    assert not video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass").exists()
    # 无对白早退也把已计费的 ASR 用量记入统计。
    usage = service.usage_payload()
    assert usage["total"]["jobs"] == 1


def test_translation_failure_ratio_fails_job_but_keeps_asr(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _BrokenModel:
        available = True

        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            if "整集" in messages[0]["content"]:
                return {"names": [], "terms": [], "style": ""}
            return {"lines": []}  # 永远漏译

    model = _BrokenModel()
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(tmp_path, model=model)  # type: ignore[arg-type]
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "failed"
    assert "翻译失败过多" in str(job.get("error") or "")
    # ASR 工件保留: 重试不会重新计费。
    cache_key = job["payload"]["cache_key"]
    manifest = service.artifacts.load_manifest(cache_key)
    assert manifest["asr"]["done"] is True


def test_retry_endpoint_resubmits_terminal_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _BrokenModel:
        available = True

        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            raise ValueError("AI HTTP 500")

    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(tmp_path, model=_BrokenModel())
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    first = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(first["job"]["id"])
    assert jobs_service.get(first["job"]["id"])["status"] == "failed"
    retried = service.retry_payload(ACTOR, first["job"]["id"])
    assert retried["created"] is True
    # 其他用户不能重试。
    other = JobActor(user_id="u2", display_name="other")
    with pytest.raises(SubmissionRejected):
        service.retry_payload(other, first["job"]["id"])


def test_retry_returns_active_job_instead_of_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _BrokenModel:
        available = True

        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            raise ValueError("AI HTTP 500")

    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, model=_BrokenModel(), sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    first = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(first["job"]["id"])
    assert jobs_service.get(first["job"]["id"])["status"] == "failed"
    active = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert active["created"] is True
    retried = service.retry_payload(ACTOR, first["job"]["id"])
    assert retried["reused"] is True
    assert retried["job"]["id"] == active["job"]["id"]


def test_translation_stops_after_two_empty_batches(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class _EmptyModel:
        available = True

        def __init__(self) -> None:
            self.batch_calls = 0

        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            if "术语" in messages[-1]["content"]:
                return {"names": [], "terms": [], "style": ""}
            self.batch_calls += 1
            return {"lines": []}

    words = [(float(index), float(index) + 0.5, f"w{index}") for index in range(30)]
    model = _EmptyModel()
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, opener=_RecordingOpener(words), model=model, sleep=lambda _s: None,
        aisubs_extra={"translate_batch_size": 8})
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "failed"
    assert "连续 2 批" in str(job.get("error") or "")
    # 30 条字幕按 8 条分批共 4 批; 快速失败只跑了前 2 批(每批 3 次尝试)。
    assert model.batch_calls == 6
    assert service.artifacts.load_manifest(job["payload"]["cache_key"])["asr"]["done"] is True


def test_public_projection_sanitizes_aisubs_paths(tmp_path: Path) -> None:
    repository = StateRepository(tmp_path / "state.db")
    repository.initialize()
    jobs_service = BackgroundJobService(SqliteJobStore(repository, tmp_path / "jobs.lock"))
    submission = service_module.JobSubmission(
        job_type="ai_subtitle", title="t", actor=ACTOR,
        payload={"x": 1},
        extra={"aisubs": {"stages": [{"key": "save", "detail": "已保存 /mnt/nas/video.ass"}],
                          "eta": {"note": None}}})
    jobs_service.submit(submission)
    job = jobs_service.list_for_user(ACTOR)["jobs"][0]
    assert job["aisubs"]["stages"][0]["detail"] == "已保存 [本地路径]"
    # 其他任务类型 aisubs 恒为 None。
    jobs_service.submit(service_module.JobSubmission(job_type="subscribe", title="s", actor=ACTOR))
    listing = [row for row in jobs_service.list_for_user(ACTOR)["jobs"] if row["type"] == "subscribe"]
    assert listing[0]["aisubs"] is None


def test_eta_hint_requires_history(tmp_path: Path) -> None:
    service, _jobs, _guard, _opener, _model, _path = _make_pipeline(tmp_path)
    assert service._submit_eta_hint(1400.0) is None  # 无历史 -> 不伪造
    service._cache_set("aisubs_stats", "rates", {"asr_seconds_per_audio_second": 0.12})
    hint = service._submit_eta_hint(1400.0)
    assert hint is not None
    assert 0 < hint["min_seconds"] < hint["max_seconds"]


# ---- hotfix 2026-10-18: glossary 降级与集数格式, 生产 MiMo 空响应实证 ----


def test_build_glossary_degrades_to_empty_after_persistent_failure() -> None:
    class _EmptyModel:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            raise ValueError("AI response is empty")

    glossary = translation_module.build_glossary(_EmptyModel(),
                                                 [{"id": "s0001", "text": "リムル"}], "测试",
                                                 sleep=lambda _s: None)
    assert glossary == {"names": [], "terms": [], "style": ""}


def test_build_glossary_retries_then_succeeds() -> None:
    model = _ScriptedModel([
        ValueError("AI response is empty"),
        {"names": [{"ja": "リムル", "zh": "利姆尔"}], "terms": [], "style": ""},
    ])
    glossary = translation_module.build_glossary(model, [{"id": "s0001", "text": "リムル"}], "测试",
                                                 sleep=lambda _s: None)
    assert glossary["names"] == [{"ja": "リムル", "zh": "利姆尔"}]
    assert model.calls == 2


def test_pipeline_survives_glossary_model_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """生产实证场景: 术语表模型持续空响应 -> 任务必须继续完成翻译并出字幕。"""

    class _GlossaryBrokenModel(_FakeModelAdapter):
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            if "台词清单" in messages[-1]["content"]:
                raise ValueError("AI response is empty")
            return super().chat_json(messages, max_tokens=max_tokens)

    model = _GlossaryBrokenModel()
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, model=model, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    stages = {stage["key"]: stage for stage in job["aisubs"]["stages"]}
    assert stages["context"]["status"] == "skipped"
    assert "术语表" in stages["context"]["detail"]
    assert stages["translate"]["status"] == "success"
    assert video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass").exists()


def test_job_title_formats_integral_episode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _jobs_service, guard, _opener, _model, _path = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert "第 1 集" in result["job"]["title"]
    assert "1.0" not in result["job"]["title"]


def test_regeneration_replaces_previous_generated_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """重生成时删除本服务旧生成字幕(替换不累积); 字幕组/用户字幕不碰。"""
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(tmp_path, duration=120.0)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    # 预置: 旧生成字幕 + 字幕组字幕(带集数可关联)。
    old_generated = video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass")
    old_generated.write_text("old", encoding="utf-8")
    fansub = video_path.with_name(f"{video_path.stem}.chs.ass")
    fansub.write_text("fansub", encoding="utf-8")
    service._runtime.subtitles.saved.extend([old_generated.name, fansub.name])
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    # 替换而非累积: 同名写入新内容, 不产生 .2 副本; 字幕组字幕保留。
    assert old_generated.read_text(encoding="utf-8") != "old"
    assert not video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.2.ass").exists()
    assert fansub.exists()
    assert not video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.srt").exists()
    marker_entries = [name for name in service._runtime.subtitles.saved if name.startswith("[aniplayer生成]")]
    assert marker_entries == [f"[aniplayer生成]{video_path.stem}.chs&jpn.ass"]


def test_cancel_then_retry_resumes_asr_without_rebilling(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ASR 中途取消后重试: 已完成分段不重新上传计费(修复前 stored_chunks 恒为空)。"""
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=180.0, segment_seconds=60)

    def on_call(count: int) -> None:
        if count == 1:
            jobs_service.job_action({"job_id": holder["id"], "action": "cancel"}, ACTOR)

    holder: dict[str, str] = {}
    opener = _RecordingOpener([(1.0, 1.4, "こんにちは")], on_call=on_call)
    service._opener_factory = lambda: opener  # type: ignore[assignment]
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    first = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    holder["id"] = first["job"]["id"]
    service.run_job(first["job"]["id"])
    assert len(opener.calls) == 1
    assert jobs_service.get(first["job"]["id"])["status"] == "canceled"
    # 取消时已发生的 1 段费用先入账。
    assert service.usage_payload()["total"]["cost_usd"] == pytest.approx(0.0016)

    second = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(second["job"]["id"])
    job = jobs_service.get(second["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    # 首轮 1 段 + 重试只补剩余 2 段 = 3 次计费调用, 而非从头 1+3。
    assert len(opener.calls) == 3
    assert job["aisubs"]["cost_usd"] == pytest.approx(0.0016 * 3)
    # 重试只补记新增 2 段, 不得把已入账的首段再计一次。
    usage = service.usage_payload()
    assert usage["total"]["cost_usd"] == pytest.approx(0.0016 * 3)
    assert usage["total"]["audio_seconds"] == pytest.approx(180.0)
    assert usage["total"]["jobs"] == 2


def test_track_change_reruns_asr_and_rebinds_translation(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """换音轨重生成: 识别结果按音轨隔离, 译文绑定当次文本而非只绑 cue id。"""
    tracks = [
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2,
         "tags": {"language": "jpn", "title": "正片"}},
        {"index": 2, "codec_type": "audio", "codec_name": "aac", "channels": 2,
         "tags": {"language": "jpn", "title": "评论"}},
    ]

    class _TwoVoiceOpener(_RecordingOpener):
        def open(self, request: Any, timeout: float = 0) -> _Response:
            if len(self.calls) == 0:
                self.words_spec = [(1.0, 1.4, "こんにちは")]
            else:
                self.words_spec = [(1.0, 1.4, "こんばんは")]
            return super().open(request, timeout)

    opener = _TwoVoiceOpener([(1.0, 1.4, "こんにちは")])
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, tracks=tracks, opener=opener)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    first = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0, "track_index": 1})
    service.run_job(first["job"]["id"])
    assert jobs_service.get(first["job"]["id"])["status"] == "succeeded"
    assert len(opener.calls) == 1

    second = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0, "track_index": 2})
    service.run_job(second["job"]["id"])
    job = jobs_service.get(second["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    # 换轨后重新识别(计费调用 +1), 且译文对新文本重翻而非复用旧轨译文。
    assert len(opener.calls) == 2
    ass = video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass").read_text(encoding="utf-8")
    assert "こんばんは" in ass and "译こんばんは" in ass
    assert "こんにちは" not in ass


def test_retranslate_mode_reruns_translation_without_asr(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """mode=retranslate: 复用识别结果, 但译文全部重翻(修复前 cue id 相同导致 no-op)。"""
    service, jobs_service, guard, opener, model, _path = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    first = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(first["job"]["id"])
    assert jobs_service.get(first["job"]["id"])["status"] == "succeeded"
    asr_calls = len(opener.calls)
    model_calls = model.calls

    second = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0, "mode": "retranslate"})
    service.run_job(second["job"]["id"])
    job = jobs_service.get(second["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    stages = {stage["key"]: stage["status"] for stage in job["aisubs"]["stages"]}
    assert stages["asr"] == "skipped" and stages["translate"] == "success"
    assert len(opener.calls) == asr_calls
    assert model.calls > model_calls


def test_save_failure_preserves_previous_generated(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """重生成保存失败时保留旧生成字幕。"""
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    first = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(first["job"]["id"])
    assert jobs_service.get(first["job"]["id"])["status"] == "succeeded"

    base = service._runtime.subtitles

    class _FailingStore:
        def __init__(self) -> None:
            self.failed_once = False

        def __getattr__(self, name: str) -> Any:
            return getattr(base, name)

        def store_generated_subtitle(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
            if not self.failed_once:
                self.failed_once = True
                raise OSError("controlled save failure")
            return base.store_generated_subtitle(*args, **kwargs)

    service._runtime.subtitles = _FailingStore()  # type: ignore[assignment]
    second = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(second["job"]["id"])
    job = jobs_service.get(second["job"]["id"])
    assert job is not None and job["status"] == "failed"
    # 新字幕发布失败, 旧内容保持可读。
    ass_path = video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass")
    assert ass_path.exists()
    assert "こんにちは" in ass_path.read_text(encoding="utf-8")


def test_ai_subtitle_jobs_distinguish_specials_from_regular_episodes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service, _jobs, guard, _opener, _model, video = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    special = video.with_name("Test SP01.mkv")
    special.write_bytes(b"different episode")
    sources = service._runtime.playback_sources
    original = sources.video_payload

    def payload(bangumi_id, episode, file_index, episode_kind="tv"):
        data = original(bangumi_id, episode, file_index, episode_kind)
        if episode_kind == "sp":
            data["file"].update(path=str(special), name=special.name)
        return data

    sources.video_payload = payload
    body = {"bangumi_id": 7, "episode": 1, "file": 0}
    tv = service.submit_payload(ACTOR, body)["job"]["id"]
    assert service.status_payload(ACTOR, 7, 1, 0, "sp")["active_job"] is None
    sp = service.submit_payload(ACTOR, {**body, "episode_kind": "sp"})["job"]["id"]
    assert sp != tv
    assert service.status_payload(ACTOR, 7, 1, 0, "sp")["active_job"]["id"] == sp
    assert service.status_payload(ACTOR, 7, 1, 0, "tv")["active_job"]["id"] == tv


def test_regeneration_preserves_other_video_subtitles_and_failed_srt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from ab_monitor.playback.subtitles import SubtitleService

    service, jobs, guard, _opener, _model, video = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    subtitles = SubtitleService(
        configuration=lambda: SimpleNamespace(ffmpeg_path="unused"), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda _key: threading.Lock(),
        timestamp=lambda: "", video=service._runtime.playback_sources.video_payload,
        authorize_write=lambda: None,
    )
    service._runtime.subtitles = subtitles
    others = [video.with_name("Feature without number.mkv"), video.with_name("Test - 01 [alternate].mkv")]
    other_subtitles = []
    old_data = b"1\n00:00:01,000 --> 00:00:02,000\noriginal subtitle\n"
    for path in others:
        path.write_bytes(b"another video")
        subtitle = path.with_name(f"[aniplayer生成]{path.stem}.chs&jpn.srt")
        subtitle.write_bytes(old_data)
        other_subtitles.append(subtitle)
    srt = video.with_name(f"[aniplayer生成]{video.stem}.chs&jpn.srt")
    srt.write_bytes(old_data)
    ass = video.with_name(f"[aniplayer生成]{video.stem}.chs&jpn.ass")
    publish = subtitles.writes.publish_new

    def fail_srt(stage, target, **kwargs):
        if target == srt:
            raise OSError("controlled SRT publication failure")
        return publish(stage, target, **kwargs)

    monkeypatch.setattr(subtitles.writes, "publish_new", fail_srt)
    job_id = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})["job"]["id"]
    service.run_job(job_id)
    assert jobs.get(job_id)["status"] == "succeeded"
    assert ass.is_file()
    assert all(path.is_file() and path.read_bytes() == old_data for path in other_subtitles)
    assert srt.read_bytes() == old_data


def test_same_stem_video_variants_keep_separate_generated_subtitles(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from ab_monitor.playback.subtitles import SubtitleService

    root = tmp_path.resolve()
    variants = [root / "EP01.mkv", root / "EP01.mp4"]
    for path in variants:
        path.write_bytes(b"video")
    owner = SubtitleService(
        configuration=lambda: SimpleNamespace(ffmpeg_path="unused"), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda _key: threading.Lock(), timestamp=lambda: "",
        video=lambda _series, episode, index, _kind: {"episode": episode, "file": {
            "path": variants[index], "name": variants[index].name,
        }},
    )
    legacy = root / "[aniplayer生成]EP01.chs&jpn.srt"
    legacy.write_text("old unattributed subtitle", encoding="utf-8")
    first = owner.store_generated_subtitle(7, 1, 0, legacy.name, b"1\n00:00:01,000 --> 00:00:02,000\nMKV\n")
    second = owner.store_generated_subtitle(7, 1, 1, legacy.name, b"1\n00:00:01,000 --> 00:00:02,000\nMP4\n")
    first_id = first["subtitle"]["id"]
    second_id = second["subtitle"]["id"]
    assert first_id != second_id
    assert [row["id"] for row in owner.subtitle_payload(7, 1, 0)["subtitles"]] == [first_id]
    assert [row["id"] for row in owner.subtitle_payload(7, 1, 1)["subtitles"]] == [second_id]
    with pytest.raises(FileNotFoundError, match="subtitle not found"):
        owner.delete_subtitle_payload(7, 1, 0, second_id)
    assert legacy.read_text(encoding="utf-8") == "old unattributed subtitle"


@pytest.mark.parametrize("changed", ["source", "destination"])
def test_generated_publication_checks_ownership_after_authorization(tmp_path: Path, changed: str) -> None:
    from types import SimpleNamespace

    from ab_monitor.playback.subtitles import SubtitleService

    video = tmp_path.resolve() / "Episode.mkv"
    video.write_bytes(b"original video")
    replacement = video.with_suffix(".replacement")
    replacement.write_bytes(b"concurrent replacement")
    old = video.with_name("[aniplayer生成]Episode.chs&jpn.srt")
    old.write_text("existing subtitle", encoding="utf-8")
    owner = SubtitleService(
        configuration=lambda: SimpleNamespace(ffmpeg_path="unused"), cache=None,
        ensure_media_file_path=lambda path: path, extraction_lock=lambda _key: threading.Lock(), timestamp=lambda: "",
        video=lambda *_args: {"episode": 1, "file": {"path": video, "name": video.name}},
        authorize_write=lambda: replacement.replace(video if changed == "source" else old),
    )

    with pytest.raises(ValueError, match=r"已变化|已改变"):
        owner.store_generated_subtitle(7, 1, 0, old.name, b"1\n00:00:01,000 --> 00:00:02,000\nNEW\n")
    assert old.read_text(encoding="utf-8") == ("existing subtitle" if changed == "source" else "concurrent replacement")
    assert not list(video.parent.glob("*.stage"))


def test_cancel_while_awaiting_slot_does_not_release_running_slot(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """排队等待中被取消的任务不得扣减正在运行任务的并发槽位。"""
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    service._active_count = 1  # 模拟另一任务正在占用唯一槽位。

    def _cancel_during_wait(context: Any) -> None:
        raise ExecutionCanceled("canceled while waiting for a slot")

    monkeypatch.setattr(service, "_await_slot", _cancel_during_wait)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    assert jobs_service.get(result["job"]["id"])["status"] == "canceled"
    assert service._active_count == 1


def test_job_seconds_rate_uses_wall_clock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """job_seconds 速率 = 完成墙钟 - created_at(修复前 monotonic 减纪元恒为 1.0)。"""
    import datetime as dt

    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(tmp_path)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    job_id = result["job"]["id"]
    created = dt.datetime.fromisoformat(jobs_service.get(job_id)["created_at"]).timestamp()

    real_time = service_module.time

    class _ShiftedTime:
        sleep = staticmethod(real_time.sleep)
        monotonic = staticmethod(real_time.monotonic)

        @staticmethod
        def time() -> float:
            return created + 42.0

    monkeypatch.setattr(service_module, "time", _ShiftedTime)
    service.run_job(job_id)
    assert jobs_service.get(job_id)["status"] == "succeeded"
    assert service._rates().get("job_seconds") == pytest.approx(42.0)


# --------------------------------------------- elevenlabs provider + 多人重叠


ELEVENLABS_RESPONSE = {
    "language_code": "ja",
    "text": "おはよう。 やあ。",
    "audio_duration_secs": 60.0,
    "words": [
        {"text": "おはよう", "start": 1.0, "end": 1.6, "type": "word", "speaker_id": "A"},
        {"text": " ", "start": 1.6, "end": 1.7, "type": "spacing"},
        {"text": "。", "start": 1.7, "end": 1.75, "type": "word", "speaker_id": "A"},
        {"text": "[music]", "start": 2.0, "end": 2.4, "type": "audio_event"},
        {"text": "やあ", "start": 2.2, "end": 2.5, "type": "word", "speaker_id": "B"},
    ],
}


def test_resolve_config_accepts_elevenlabs_and_defaults_base_url() -> None:
    config = resolve_config({"provider": "elevenlabs", "model": "scribe_v3", "api_key": "el-k"})
    assert config.provider == "elevenlabs"
    assert config.base_url == "https://api.elevenlabs.io/v1"
    # 空模型按 provider 取默认(elevenlabs 不得回落到 openrouter 的默认模型)。
    default_model = resolve_config({"provider": "elevenlabs", "api_key": "k"})
    assert default_model.model == "scribe_v3"
    # 显式自定义地址保持原样。
    custom = resolve_config({"provider": "elevenlabs", "base_url": "https://proxy.example/v1"})
    assert custom.base_url == "https://proxy.example/v1"
    # openrouter 默认不变(不弃用现有模型/缓存)。
    legacy = resolve_config({"base_url": "https://openrouter.ai/api/v1"})
    assert legacy.provider == "openrouter" and legacy.base_url == "https://openrouter.ai/api/v1"


def test_asr_signature_separates_providers_and_keeps_openrouter_compat() -> None:
    import hashlib

    legacy = service_module.asr_signature("test-stt", "ja", 1)
    expected = hashlib.sha256(f"asr-v2\x00test-stt\x00ja\x00{1}".encode()).hexdigest()[:16]
    assert legacy == expected
    elevenlabs = service_module.asr_signature("scribe_v3", "ja", 1, provider="elevenlabs")
    assert elevenlabs != legacy


def test_connection_probe_uses_defaults_for_draft_provider(tmp_path: Path) -> None:
    opener = _FakeOpener([_Response(json.dumps(ELEVENLABS_RESPONSE).encode())])
    service, *_ = _make_pipeline(tmp_path, opener=opener, aisubs_extra={
        "provider": "openrouter", "base_url": "https://openrouter.ai/api/v1",
        "model": "microsoft/mai-transcribe-2",
    })
    result = service.test_connection({"provider": "elevenlabs"})
    assert result["ok"] is True
    assert result["base_url"] == "https://api.elevenlabs.io/v1"
    assert result["model"] == "scribe_v3"
    assert b'\r\n\r\nscribe_v3\r\n' in opener.requests[0].data


def test_transcribe_elevenlabs_request_and_parse() -> None:
    opener = _FakeOpener([_Response(json.dumps(ELEVENLABS_RESPONSE).encode())])
    client = TranscriptionClient(
        resolve_config({"api_key": "el-key", "model": "scribe_v3", "provider": "elevenlabs"}),
        opener=opener)
    result = client.transcribe(b"fake", language="ja", filename="a.flac", offset=600.0)
    request = opener.requests[0]
    assert request.full_url == "https://api.elevenlabs.io/v1/speech-to-text"
    assert request.get_header("Xi-api-key") == "el-key"
    assert request.get_header("Authorization") is None
    body = request.data.decode("utf-8", "replace")
    assert 'name="model_id"\r\n\r\nscribe_v3' in body
    assert 'name="timestamps_granularity"\r\n\r\nword' in body
    assert 'name="diarize"\r\n\r\ntrue' in body
    assert 'name="language_code"\r\n\r\nja' in body
    assert "response_format" not in body
    # 词级: spacing/audio_event 丢弃, speaker 保留, offset 生效。
    assert [w.text for w in result.words] == ["おはよう", "。", "やあ"]
    assert [w.speaker for w in result.words] == ["A", "A", "B"]
    assert result.words[0].start == pytest.approx(601.0)
    # usage_seconds 由 audio_duration_secs 合成: 空段判"已计费真实静音"依赖它。
    assert result.usage_seconds == pytest.approx(60.0)
    assert result.cost_usd == 0.0
    assert result.language == "ja" and result.segments == []


def test_transcribe_elevenlabs_auto_language_omits_language_code() -> None:
    opener = _FakeOpener([_Response(json.dumps(ELEVENLABS_RESPONSE).encode())])
    client = TranscriptionClient(
        resolve_config({"api_key": "k", "provider": "elevenlabs", "model": "scribe_v3"}), opener=opener)
    client.transcribe(b"x", language="auto")
    assert "language_code" not in opener.requests[0].data.decode("utf-8", "replace")


def test_transcribe_elevenlabs_plain_text_without_words_rejected() -> None:
    opener = _FakeOpener([_Response(json.dumps({"text": "只有文字", "audio_duration_secs": 5.0}).encode())])
    client = TranscriptionClient(resolve_config({"api_key": "k", "provider": "elevenlabs"}), opener=opener)
    with pytest.raises(TranscriptionError) as excinfo:
        client.transcribe(b"x", language="ja")
    assert excinfo.value.kind == "no_timestamps"


def test_transcribe_elevenlabs_silent_chunk_counts_as_billed_silence() -> None:
    opener = _FakeOpener([_Response(json.dumps(
        {"language_code": "ja", "text": "", "audio_duration_secs": 30.0, "words": []}).encode())])
    client = TranscriptionClient(resolve_config({"api_key": "k", "provider": "elevenlabs"}), opener=opener)
    result = client.transcribe(b"x", language="ja", offset=120.0)
    assert result.empty and result.usage_seconds == pytest.approx(30.0)


def test_merge_chunk_results_keeps_same_word_from_different_speakers() -> None:
    first = AsrChunkResult(offset=0.0, duration=60.0, language="ja", text="a",
                           words=[WordTiming(58.0, 58.5, "はい", "A")])
    other_speaker = AsrChunkResult(
        offset=58.5, duration=60.0, language="ja", text="a",
        words=[WordTiming(59.0, 59.4, "はい", "B"), WordTiming(70.0, 70.4, "さようなら")])
    words, _segments = merge_chunk_results([first, other_speaker], overlap_seconds=1.5)
    # 两人同时说同一个词是真实的多声部, 不按重叠重复去重。
    assert [w.text for w in words].count("はい") == 2
    same_speaker = AsrChunkResult(offset=58.5, duration=60.0, language="ja", text="a",
                                  words=[WordTiming(59.0, 59.4, "はい", "A")])
    words_same, _ = merge_chunk_results([first, same_speaker], overlap_seconds=1.5)
    assert [w.text for w in words_same].count("はい") == 1


def test_build_cues_breaks_on_speaker_change() -> None:
    cues = build_cues([
        WordTiming(0.0, 0.5, "今日は"), WordTiming(0.6, 1.0, "いい天気", "A"),
        WordTiming(1.05, 1.5, "そうだね", "B"),
    ], total_duration=10.0)
    assert [cue["speaker"] for cue in cues] == ["A", "B"]
    assert cues[0]["text"] == "今日はいい天気" and cues[1]["text"] == "そうだね"


def test_build_cues_marks_overlapping_speakers_and_keeps_both() -> None:
    cues = build_cues([
        WordTiming(10.0, 11.0, "おまえは", "A"),
        WordTiming(10.4, 11.5, "黙れ", "B"),
    ], total_duration=20.0)
    assert cues[0]["overlap_id"] and cues[0]["overlap_id"] == cues[1]["overlap_id"]
    # 真实同时说话不被钳制: 两条时间窗保持重叠。
    assert cues[0]["end"] > cues[1]["start"]


def test_build_cues_adjacent_cues_without_real_overlap_not_marked() -> None:
    cues = build_cues([
        WordTiming(0.0, 0.4, "えっ", "A"),           # 保底扩展到 0.7
        WordTiming(0.8, 2.0, "うん" * 5, "B"),
    ], total_duration=10.0)
    # A 扩展到 0.7、B 从 0.8 起: 无真实交集, 不标记(0.3s 阈值滤人工邻接)。
    assert all("overlap_id" not in cue for cue in cues)


def test_build_cues_no_speaker_keeps_legacy_clamp() -> None:
    # segments 路径构造两条时间重叠的字幕(无词级输入; 词级输入里负 gap 的
    # 相邻词在 _clean_words 就已按既有行为合并, 造不出重叠 cue)。
    cues = build_cues([], segments=[SegmentTiming(0.0, 2.0, "あ" * 20),
                                    SegmentTiming(1.0, 3.0, "い" * 20)], total_duration=20.0)
    # 无 speaker 数据: 既有钳制行为原样, 单调不重叠, 无 overlap 标记。
    assert cues[0]["end"] <= cues[1]["start"]
    assert all(cue["speaker"] == "" for cue in cues)
    assert all("overlap_id" not in cue for cue in cues)


def test_build_cues_cps_split_keeps_speaker() -> None:
    cues = build_cues([WordTiming(0.0, 1.0, "セリフの埋め合わせ用テキスト" * 3, "A")], total_duration=10.0)
    assert len(cues) > 1 and all(cue["speaker"] == "A" for cue in cues)


def test_translate_batch_carries_overlap_context_and_layout() -> None:
    cues = [
        {"id": "s0001", "text": "おまえは", "overlap_id": "ov001"},
        {"id": "s0002", "text": "黙れ", "overlap_id": "ov001"},
        {"id": "s0003", "text": "ふつうのせりふ"},
    ]
    seen_payloads: list[dict[str, Any]] = []
    seen_messages: list[list[dict[str, str]]] = []

    class _Model:
        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            seen_messages.append(messages)
            payload = json.loads(messages[-1]["content"])
            seen_payloads.append(payload)
            return {"lines": [
                {"id": "s0001", "zh": "你这家伙", "layout": "dialogue"},
                {"id": "s0002", "zh": "闭嘴", "layout": "ambient"},
                {"id": "s0003", "zh": "普通台词"},
            ]}

    outcome = translation_module.translate_batch(_Model(), cues, title="测试")
    assert outcome.lines == {"s0001": "你这家伙", "s0002": "闭嘴", "s0003": "普通台词"}
    assert outcome.layouts == {"s0001": "dialogue", "s0002": "ambient"}
    rows = {row["id"]: row for row in seen_payloads[0]["lines"]}
    assert rows["s0001"]["overlap"] == [{"id": "s0002", "text": "黙れ"}]
    assert rows["s0002"]["overlap"] == [{"id": "s0001", "text": "おまえは"}]
    assert "overlap" not in rows["s0003"]
    # 判定规则写进 system prompt(主要对话 dialogue / 次要声源 ambient)。
    assert "dialogue" in seen_messages[0][0]["content"]
    assert "ambient" in seen_messages[0][0]["content"]


def test_translate_batch_invalid_layout_ignored_without_retry() -> None:
    cues = [{"id": "s0001", "text": "あ", "overlap_id": "ov001"}]

    class _Model:
        calls = 0

        def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
            _Model.calls += 1
            return {"lines": [{"id": "s0001", "zh": "啊", "layout": "maybe-top"}]}

    outcome = translation_module.translate_batch(_Model(), cues, title="t")
    assert outcome.lines == {"s0001": "啊"} and outcome.layouts == {}
    assert _Model.calls == 1  # layout 非法静默忽略, 不触发整批重试


def test_ass_overlap_columns_mode_renders_side_by_side() -> None:
    base = 100.0
    cues = [
        {"id": "s0001", "start": base, "end": base + 1.0, "text": "おはよう",
         "speaker": "A", "overlap_id": "ov001"},
        {"id": "s0002", "start": base + 0.3, "end": base + 1.3, "text": "やあ",
         "speaker": "B", "overlap_id": "ov001"},
    ]
    ass = build_bilingual_ass(cues, {"s0001": "早上好", "s0002": "哟"})
    events = [line for line in ass.splitlines() if line.startswith("Dialogue:")]
    assert len(events) == 4
    assert any(",CN," in line and "\\pos(480,1002)" in line for line in events)    # 左列中文(说话人1)
    assert any(",JP," in line and "\\pos(480,1066)" in line for line in events)    # 左列原文
    assert any(",CN_ALT," in line and "\\pos(1440,1002)" in line for line in events)   # 右列中文(说话人2柔和配色)
    assert any(",JP_ALT," in line and "\\pos(1440,1066)" in line for line in events)   # 右列原文
    assert not any("\\fs" in line for line in events)           # 并排不缩字号


def test_ass_overlap_stack_mode_shrinks_font_and_stacks() -> None:
    base = 100.0
    cues = [
        {"id": "s0001", "start": base, "end": base + 1.2, "text": "おまえはまったくもう何やってるんだ",
         "speaker": "A", "overlap_id": "ov001"},
        {"id": "s0002", "start": base + 0.3, "end": base + 1.5, "text": "黙れ黙れ黙れ",
         "speaker": "B", "overlap_id": "ov001"},
    ]
    ass = build_bilingual_ass(cues, {"s0001": "你这家伙真是的到底在干什么啊太过分了", "s0002": "闭嘴闭嘴闭嘴闭嘴"})
    assert "\\fs50" in ass and "\\fs38" in ass
    # 先开口者(A)双语对在底(CN/JP), 后者(B)叠在上面(CN_ALT/JP_ALT)。
    assert "\\pos(960,1066)" in ass and "\\pos(960,1012)" in ass
    assert "\\pos(960,962)" in ass and "\\pos(960,908)" in ass
    assert ",CN_ALT," in ass and ",JP_ALT," in ass


def test_ass_ambient_layout_renders_top_row() -> None:
    base = 100.0
    cues = [
        {"id": "s0001", "start": base, "end": base + 1.0, "text": "ニュース",
         "speaker": "A", "overlap_id": "ov001", "layout": "ambient"},
        {"id": "s0002", "start": base + 0.3, "end": base + 1.3, "text": "やあ",
         "speaker": "B", "overlap_id": "ov001", "layout": "dialogue"},
    ]
    ass = build_bilingual_ass(cues, {"s0001": "新闻播报", "s0002": "哟"})
    assert ",AMBIENT_CN," in ass and "\\an8\\blur0.5\\pos(960,24)" in ass     # ambient 中文行(顶部)
    assert ",AMBIENT_JP," in ass and "\\an8\\blur0.5\\pos(960,78)" in ass     # ambient 原文行(其下)
    # 组内 dialogue 只剩一人 -> 回退普通单条底部渲染, 不缩字。
    assert "\\pos(960,1002)" in ass
    assert "\\fs" not in ass


class _DiarizedOpener:
    """elevenlabs 风格词级响应(带 speaker_id/type), 记录 URL 与请求体。"""

    def __init__(self) -> None:
        self.calls: list[bytes] = []
        self.urls: list[str] = []
        self.lock = threading.Lock()

    def open(self, request: Any, timeout: float = 0) -> _Response:
        with self.lock:
            self.calls.append(request.data)
            self.urls.append(request.full_url)
        payload = {
            "language_code": "ja", "text": "おまえは 黙れ",
            "audio_duration_secs": 60.0,
            "words": [
                {"text": "おまえは", "start": 1.0, "end": 1.5, "type": "word", "speaker_id": "A"},
                {"text": "黙れ", "start": 1.3, "end": 1.9, "type": "word", "speaker_id": "B"},
            ],
        }
        return _Response(json.dumps(payload).encode())


class _LayoutModelAdapter(_FakeModelAdapter):
    """同 _FakeModelAdapter, 但对重叠行返回 layout=dialogue。"""

    def chat_json(self, messages: list[dict[str, str]], max_tokens: int = 900) -> dict[str, Any]:
        self.calls += 1
        user = messages[-1]["content"]
        if "整集" in messages[0]["content"] or "术语" in user:
            return {"names": [], "terms": [], "style": ""}
        lines = json.loads(user)["lines"]
        rows = []
        for row in lines:
            item: dict[str, Any] = {"id": row["id"], "zh": f"译{row['text']}"}
            if row.get("overlap"):
                item["layout"] = "dialogue"
            rows.append(item)
        return {"lines": rows}


def test_full_pipeline_renders_speaker_overlap_columns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _DiarizedOpener()
    model = _LayoutModelAdapter()
    service, jobs_service, guard, _opener, _model, video_path = _make_pipeline(
        tmp_path, duration=120.0, opener=opener, model=model,
        aisubs_extra={"provider": "elevenlabs", "model": "scribe_v3",
                      "base_url": "https://api.elevenlabs.io/v1"})
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    # 请求走 elevenlabs 端点(provider 配置生效, base_url 自动默认)。
    assert opener.urls[0] == "https://api.elevenlabs.io/v1/speech-to-text"
    ass = video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass").read_text(encoding="utf-8")
    # 两人重叠(译文/原文都短) -> 底部两列并排 + 说话人柔和配色区分。
    assert "\\pos(480,1002)" in ass and "\\pos(1440,1002)" in ass
    assert "\\pos(480,1066)" in ass and "\\pos(1440,1066)" in ass
    assert ",CN_ALT," in ass
    # elevenlabs usage_seconds 由 audio_duration_secs 合成入账(cost 无来源为 0)。
    assert job["aisubs"]["usage_seconds"] == pytest.approx(60.0)
    # 重跑: ASR 与译文/layout 全部复用, 不再新增识别与模型调用。
    calls_after_first = (len(opener.calls), model.calls)
    second = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(second["job"]["id"])
    assert jobs_service.get(second["job"]["id"])["status"] == "succeeded"
    assert (len(opener.calls), model.calls) == calls_after_first
    ass_path = video_path.with_name(f"[aniplayer生成]{video_path.stem}.chs&jpn.ass")
    assert "\\pos(480,1002)" in ass_path.read_text(encoding="utf-8")


def test_asr_progress_messages_carry_full_duration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """分段进度文案必须带全片时长锚点: 用户曾把「第 2/3 段 (10 分 2 秒)」读成
    总时长只有 10:02 (生产 ep8 实证 423 条 cue 覆盖全片 23:43, 纯文案歧义)。"""
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=1423.0, segment_seconds=600)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    messages: list[str] = []
    real_progress = jobs_service.progress

    def recording_progress(*args: object, **kwargs: object) -> object:
        message = kwargs.get("message")
        if message:
            messages.append(str(message))
        return real_progress(*args, **kwargs)

    monkeypatch.setattr(jobs_service, "progress", recording_progress)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    extract = next(stage for stage in job["aisubs"]["stages"] if stage["key"] == "extract")
    assert "全片 23 分 43 秒" in str(extract.get("detail"))
    # 过程 message 在 stages 里会被最终态覆盖, 经 execution.progress 捕获。
    assert any("本段" in message and "全片 23 分 43 秒" in message for message in messages), messages[:6]


def test_submit_rejects_truncated_matroska_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """截断源在提交即拒绝, 不静默产出只覆盖前几分钟的字幕(上一轮 ep8 截断事故的补口)。"""
    service, _jobs, guard, _opener, _model, _path = _make_pipeline(tmp_path)
    guard.truncated = True
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    with pytest.raises(service_module.SubmissionRejected) as exc:
        service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    assert exc.value.code == "truncated_source"


def test_collapse_repeated_char_flood_merges_screaming_cues():
    """叫声/歌声场景 ASR 逐字洪泛(连续单字符重复 cue)折叠为一条长 cue,
    真实台词保留、不互相遮挡(Sora II ep2 4:15-4:35 生产实锤)。"""
    from ab_monitor.aisubs.asr import WordTiming
    from ab_monitor.aisubs.timeline import build_cues

    words = [WordTiming(254.59, 255.31, "排除します。")]
    t = 255.45
    while t < 273.6:
        words.append(WordTiming(round(t, 2), round(t + 0.41, 2), "あああああああ"))
        t += 0.45
    words.append(WordTiming(274.0, 274.94, "ああああ……先生。"))
    words.append(WordTiming(281.62, 282.56, "あっ。"))
    words.append(WordTiming(283.47, 284.88, "その人、弱いとか？"))
    cues = build_cues(words)
    assert len(cues) < 8, f"洪泛未折叠: {len(cues)} 条"
    merged = [c for c in cues if c["text"] == "あああ……"]
    assert len(merged) == 1, f"洪泛未折叠: {[c['text'] for c in cues]}"
    assert any("排除します" in c["text"] for c in cues), "真实台词必须保留"
    # 注: 与洪泛混在同一条的少数真实词(如「……先生。」)会随折叠并入洪泛条,
    # 这是可接受的取舍——40 条 0.4s 刷屏的代价远大于个别语气词的可见性。
    for previous, following in itertools.pairwise(cues):
        assert previous["end"] <= following["start"] + 0.02


def test_unmask_asr_token_replaces_mask_runs():
    """转录模型敏感词遮罩(**)按日文字幕惯例替换为 ○○。"""
    from ab_monitor.aisubs.asr import unmask_asr_token

    assert unmask_asr_token("なぜか妙に**い未確認生物") == "なぜか妙に○○い未確認生物"
    assert unmask_asr_token("**、間に合わん。") == "○○、間に合わん。"
    assert unmask_asr_token("***") == "○○"
    assert unmask_asr_token("末尾单星*") == "末尾单星*"


def test_chunk_from_stored_unmasks_legacy_cache():
    """脱敏上线前落盘的旧缓存载入即脱敏——缓存区段不得向字幕泄漏 `**`。"""
    chunk = service_module._chunk_from_stored({
        "offset": 0.0, "duration": 60.0, "planned_duration": 60.0, "language": "ja",
        "text": "えー、**本。", "usage_seconds": 60.0, "cost_usd": 0.0016,
        "words": [
            {"s": 1.0, "e": 1.4, "t": "えー、**本。"},
            {"s": 2.0, "e": 2.4, "t": "**トレアっていう"},
        ],
        "segments": [{"s": 1.0, "e": 2.4, "t": "えー、**本。 **トレアっていう"}],
    })
    assert [word.text for word in chunk.words] == ["えー、○○本。", "○○トレアっていう"]
    assert chunk.segments[0].text == "えー、○○本。 ○○トレアっていう"


def test_build_cues_unmasks_split_mask_tokens():
    """遮罩星号被模型拆成单字符词 token(生产 ep2 实锤: '*','*','本')时,
    token 级脱敏匹配不到; 拼接成 cue 后必须统一还原为 ○○。"""
    words = [
        WordTiming(10.0, 10.3, "えー、"),
        WordTiming(10.4, 10.5, "*"),
        WordTiming(10.5, 10.6, "*"),
        WordTiming(10.6, 11.0, "本。"),
    ]
    cues = build_cues(words)
    assert cues and "○○本" in cues[0]["text"], cues[0]["text"]
    assert "**" not in cues[0]["text"]


def test_asr_probe_first_then_parallel_waves(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """主 ASR 首段先串行探针, 确认正常后剩余分段并发执行, 落盘按 offset 严格保序。"""
    active = 0
    peak_overall = 0
    peak_during_probe = 0
    probe_done = False
    wave_barrier = threading.Barrier(2, timeout=3.0)
    lock = threading.Lock()
    filename_re = re.compile(rb'filename="([^"]+)"')

    class _ProbeBarrierOpener(_RecordingOpener):
        def open(self, request: Any, timeout: float = 0) -> _Response:
            nonlocal active, peak_overall, peak_during_probe, probe_done
            body = request.data if isinstance(request.data, (bytes, bytearray)) else b""
            match = filename_re.search(body)
            name = match.group(1).decode("utf-8", "replace") if match else ""
            with lock:
                self.calls.append(bytes(body))
                active += 1
                peak_overall = max(peak_overall, active)
                if not probe_done:
                    peak_during_probe = max(peak_during_probe, active)
            try:
                if name != "chunk-000.flac":
                    # 若第 2/3/4 段未并发发射, barrier 将在 3s 超时失败。
                    with contextlib.suppress(threading.BrokenBarrierError):
                        wave_barrier.wait()
                label = name.replace(".flac", "")
                return _Response(json.dumps(_verbose_json([(1.0, 1.4, label)])).encode())
            finally:
                with lock:
                    active -= 1
                    if name == "chunk-000.flac":
                        probe_done = True

    opener = _ProbeBarrierOpener([])
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=240.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert peak_during_probe == 1, f"首段探针必须串行, 实际并发={peak_during_probe}"
    assert peak_overall >= 2, f"探针通过后应并发执行剩余分段, 实际峰值={peak_overall}"
    stored = service.artifacts.read_stage(job["payload"]["cache_key"], "asr_raw.json")
    assert isinstance(stored, list) and len(stored) == 4
    offsets = [float(item["offset"]) for item in stored]
    assert offsets == sorted(offsets), f"asr_raw.json 未按 offset 升序落盘: {offsets}"


def test_asr_too_large_on_first_chunk_shrinks_without_billing_siblings(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """首段触发 413 too_large 时只缩段重探, 不向后续分段发无效请求或重复扣费。"""
    import io
    import urllib.error

    def _http_413() -> urllib.error.HTTPError:
        return urllib.error.HTTPError(
            "https://api.example/v1/audio/transcriptions", 413, "Payload Too Large",
            hdrs={}, fp=io.BytesIO(b'{"error":"file too large"}'),  # type: ignore[arg-type]
        )

    calls_before_shrink: list[str] = []
    called_names: list[str] = []
    shrunk = False
    filename_re = re.compile(rb'filename="([^"]+)"')

    class _TooLargeOnceOpener(_RecordingOpener):
        def open(self, request: Any, timeout: float = 0) -> _Response:
            nonlocal shrunk
            body = request.data if isinstance(request.data, (bytes, bytearray)) else b""
            match = filename_re.search(body)
            name = match.group(1).decode("utf-8", "replace") if match else ""
            with self.lock:
                self.calls.append(bytes(body))
                called_names.append(name)
                if not shrunk:
                    calls_before_shrink.append(name)
                    shrunk = True
                    raise _http_413()
            return _Response(json.dumps(_verbose_json([(1.0, 1.4, name)])).encode())

    opener = _TooLargeOnceOpener([])
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=360.0, segment_seconds=180, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "succeeded", job.get("error")
    assert calls_before_shrink == ["chunk-000.flac"]
    # 180s 缩小为 90s 后主 ASR 为 4 段, 主分段总请求 = 1(413) + 4(成功) = 5, 零多余同波扣费。
    main_calls = [name for name in called_names if name.startswith("chunk-")]
    assert len(main_calls) == 5, f"unexpected main ASR calls: {main_calls}"


def test_asr_auth_error_on_first_chunk_fails_fast_without_launching_siblings(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """首段 401 鉴权失败时立即中止, 绝不并发拉起后续分段。"""
    import io
    import urllib.error

    http_401 = urllib.error.HTTPError(
        "https://api.example/v1/audio/transcriptions", 401, "Unauthorized",
        hdrs={}, fp=io.BytesIO(b'{"error":"invalid api key"}'),  # type: ignore[arg-type]
    )
    opener = _ScriptedOpener(by_chunk={"*": [http_401]})
    service, jobs_service, guard, _opener, _model, _path = _make_pipeline(
        tmp_path, duration=240.0, segment_seconds=60, opener=opener, sleep=lambda _s: None)
    monkeypatch.setattr(service_module, "MEDIA_STORAGE_GUARD", guard)
    result = service.submit_payload(ACTOR, {"bangumi_id": 7, "episode": 1, "file": 0})
    service.run_job(result["job"]["id"])
    job = jobs_service.get(result["job"]["id"])
    assert job is not None and job["status"] == "failed"
    assert len(opener.calls) == 1

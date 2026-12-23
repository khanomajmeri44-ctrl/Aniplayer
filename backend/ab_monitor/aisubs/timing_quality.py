"""ASR 时间戳质量门: 拦截 provider 偶发的压缩时间轴。

2026-11-06 生产第 6 集实证: 同一次 verbose_json 中既有正常的逐句时间戳,
又有 6-12 字 token 被压进 0.1s 的碎片; 直接渲染会快速闪烁。超长 segment
(把相隔十几秒的两句并成 14-17 秒) 由 timeline 的文本覆盖/时长收敛处理,
不在这里触发整段重跑, 避免为了可修复的段级问题重复付费识别。

阈值只拦截明显不可能的压缩时间轴, 正常快语速/歌词不会触发。
"""
from __future__ import annotations

import re

from .asr import AsrChunkResult, SegmentTiming, WordTiming, is_repeated_char_text

MAX_WORD_CPS = 35.0            # 词级每秒字数硬上限
MAX_SEGMENT_CPS = 45.0         # segment 每秒字数硬上限
DENSE_WINDOW_SECONDS = 1.0     # 词级密度窗口
DENSE_WORD_COUNT = 5           # 窗口内至少这么多个词
DENSE_TEXT_CHARS = 30          # 且总字数达到该值
MAX_REPAIR_SEGMENTS = 2        # 孤立压缩修复上限; 更多视为系统性压缩, 仍走门禁
REPAIR_MIN_CPS = 20.0          # 修复目标: 拉伸到至少 20 字/秒的可读时长


def _normalize(text: str) -> str:
    return re.sub(r"[\W_]+", "", str(text or ""), flags=re.UNICODE)


def _chars(text: str) -> int:
    return len(_normalize(text))


def _segment_cps_violation(segment: SegmentTiming) -> bool:
    length = _chars(segment.text)
    duration = float(segment.end) - float(segment.start)
    if length < 4 or duration <= 0 or is_repeated_char_text(segment.text):
        return False
    return length / duration > MAX_SEGMENT_CPS


def _word_cps_violation(word: WordTiming) -> bool:
    length = _chars(word.text)
    duration = float(word.end) - float(word.start)
    if length < 3 or duration <= 0 or is_repeated_char_text(word.text):
        return False
    return length / duration > MAX_WORD_CPS


def chunk_timing_problem(chunk: AsrChunkResult) -> str | None:
    """返回第一处明显异常的时间戳说明; 正常返回 None。"""
    if chunk.empty:
        return None
    for segment in chunk.segments:
        if _segment_cps_violation(segment):
            length = _chars(segment.text)
            duration = float(segment.end) - float(segment.start)
            return f"分段字幕 {length} 字被压进 {duration:.2f} 秒"
    compressed = sum(1 for word in chunk.words if _word_cps_violation(word))
    if compressed >= 3:
        return f"{compressed} 个词级时间戳被压缩到不足正常语速"
    words = sorted(
        (float(word.start), _chars(word.text))
        for word in chunk.words
        if _chars(word.text) > 0 and not is_repeated_char_text(word.text)
    )
    for index, (start, _length) in enumerate(words):
        cursor = index
        total = 0
        while cursor < len(words) and words[cursor][0] - start <= DENSE_WINDOW_SECONDS:
            total += words[cursor][1]
            cursor += 1
        if cursor - index >= DENSE_WORD_COUNT and total >= DENSE_TEXT_CHARS:
            return f"{cursor - index} 个词在 1 秒内共 {total} 字"
    return None


def repair_chunk_timing(chunk: AsrChunkResult) -> bool:
    """把孤立的时间戳压缩拉伸到可读时长; 返回是否修复完成。

    provider 偶发把个别真实台词对齐到远小于语速的时长(2026-12-01 生产 ep2:
    「あんまなかった」7 字 0.14s, 两次重跑均复现, 属确定性对齐毛刺, 重试无益)。
    只修复少量孤立违规; 系统性压缩(超过 MAX_REPAIR_SEGMENTS 处)不修, 交由
    chunk_timing_problem 按原门禁重试/拦截。修复就地改写 segment/词的时长,
    后续 cue 时间轴的单调收敛会吸收与相邻条目的少量重叠。
    """
    bad = [segment for segment in chunk.segments if _segment_cps_violation(segment)]
    if not bad or len(bad) > MAX_REPAIR_SEGMENTS:
        return False
    for segment in bad:
        floor = _chars(segment.text) / REPAIR_MIN_CPS
        if float(segment.end) - float(segment.start) >= floor:
            continue
        # segment 窗口内的压缩词一并拉伸: cue 的显示时长由词级时间驱动。
        for word in chunk.words:
            if (float(word.start) >= float(segment.start) - 0.01
                    and float(word.end) <= float(segment.end) + 0.01
                    and _word_cps_violation(word)):
                word.end = float(word.start) + _chars(word.text) / REPAIR_MIN_CPS
        segment.end = float(segment.start) + floor
    return chunk_timing_problem(chunk) is None

"""OP/ED 与插入曲歌词区间识别与角色归类。

结合三类信号稳定识别动画 OP/ED/插入曲, 避免单凭某一种信号误判或闪烁:
1. 全集上下文信号: build_glossary 通读片头与片尾台词时顺带返回的 op_range / ed_range / lyric_ids;
2. 逐批翻译信号: translate_batch 结合上下文确认的每行 role;
3. 结构与声学节奏兜底/校验: OP 通常位于前 40% 且跨度 35-140s, ED 位于后 40% 且跨度 35-140s,
   特征为单一主唱 speaker、慢语速/长句间停顿或连续歌词句式, 并排除明显「次回予告」下集预告。
"""
from __future__ import annotations

import itertools
import re
from collections.abc import Mapping, Sequence
from typing import Any

from .lrc_align import block_matches_lyrics_ref

ROLE_DIALOGUE = "dialogue"
ROLE_OP = "op"
ROLE_ED = "ed"
ROLE_LYRIC = "lyric"
ROLE_VALUES = (ROLE_DIALOGUE, ROLE_OP, ROLE_ED, ROLE_LYRIC)
SONG_ROLES = frozenset({ROLE_OP, ROLE_ED, ROLE_LYRIC})

_PREVIEW_PATTERN = re.compile(
    r"^(?:次回|じかい|予告|よこく|来週|らいしゅう|次週|お楽しみに|また来週|つづく|おしまい|"
    r"next\s+episode|下一集|下集|预告)",
    re.I,
)
_DIALOGUE_MARKER_PATTERN = re.compile(
    r"(?:だよ[。！!]?$|だね[。！!]?$|です[。！!]?$|ます[。！!]?$|ですか[？?]?$|ません[。！!]?$|"
    r"かしら[？?。]?$|だろう[？?。]?$|なんだ[。！!]?$|なの[？?。]?$|のね[。！!]?$|"
    r"なあ[。！!]?$|ちゃった[。！!]?$|ちゃう[。！!]?$|なくちゃ[。！!]?$|あげる(?:の)?[。！!]?$|"
    r"ってば|おい[、,！!]|こら[、,！!]|ねえ[、,]|そうか[、,。]|"
    r"^(?:あ|えっ|え|うん|いや|ねえ|ちょっと|ごめん|ありがとう)[、,！!？?]|"
    r"マスター|先輩)"
)
_ENGLISH_LYRIC_PATTERN = re.compile(r"[A-Za-z]{3,}(?:\s+[A-Za-z]{2,}){2,}")

# OP/ED 合理时间跨度(标准 TV 动画 85-95s; 剧场版/长片可放宽至 360s/660s)。
MIN_OPED_SPAN_SECONDS = 25.0
MAX_OPED_SPAN_SECONDS = 150.0
MIN_OPED_CUES = 4
# OP/ED 区域内未识别歌词的空白段判定(55-145s 对应标准 90s 片头/片尾曲)。
MIN_SONG_GAP_SECONDS = 55.0
MAX_SONG_GAP_SECONDS = 145.0
# 中段低音量对白(电视采访/耳语/画外音)空白补捞区间(18-55s)。
MIN_QUIET_SPEECH_GAP_SECONDS = 18.0
MAX_QUIET_SPEECH_GAP_SECONDS = 55.0
MAX_QUIET_SPEECH_GAPS = 2
_HIGH_TRUST_ACOUSTIC_SOURCES = frozenset({"cross_episode", "chapter", "ass_style", "onnx_interval"})


def _max_oped_span(kind: str, duration: float) -> float:
    if duration >= 2700.0:
        return 360.0 if kind == ROLE_OP else 660.0
    return 180.0 if kind == ROLE_OP else 240.0


def find_acoustic_song_asr_gaps(
    words: Sequence[Any],
    acoustic_intervals: Sequence[Mapping[str, Any]],
    total_duration: float,
    *,
    max_words_in_song: int = 5,
    max_rescue_span: float = 420.0,
) -> list[tuple[str, float, float]]:
    """根据已确认的高置信声学歌曲区间, 精准找出被主 ASR 漏掉的歌曲空窗。

    支持剧场版全尺寸 ED(最长 420s/段)与正片插入曲, 同时避免对无歌区间盲猜浪费付费 STT 额度。
    """
    if total_duration < 300.0 or not acoustic_intervals:
        return []
    ordered_mids = sorted(
        (
            float(getattr(w, "start", 0.0) if not isinstance(w, Mapping) else w.get("start", 0.0))
            + float(getattr(w, "end", 0.0) if not isinstance(w, Mapping) else w.get("end", 0.0))
        ) * 0.5
        for w in words
    )
    gaps: list[tuple[str, float, float]] = []
    for interval in acoustic_intervals:
        if not isinstance(interval, Mapping):
            continue
        kind = str(interval.get("kind") or "").strip().lower()
        if kind not in SONG_ROLES:
            continue
        source = str(interval.get("source") or "")
        conf = float(interval.get("confidence") or 0.0)
        if source not in _HIGH_TRUST_ACOUSTIC_SOURCES and conf < 0.72:
            continue
        raw_s = max(0.0, float(interval.get("start") or 0.0))
        raw_e = min(float(total_duration), float(interval.get("end") or 0.0))
        span = raw_e - raw_s
        if span < 28.0:
            continue
        inner_s = raw_s + 1.0
        inner_e = raw_e - 1.0
        word_count = sum(1 for mid in ordered_mids if inner_s <= mid <= inner_e)
        if word_count > max_words_in_song:
            continue
        # Cap individual rescue slice length so ultra-long medleys don't exceed STT upload size limits.
        cur = round(min(raw_s + 0.5, raw_e - 1.0), 3)
        end_trim = round(max(cur + 1.0, raw_e - 0.5), 3)
        while cur < end_trim - 25.0:
            nxt = min(end_trim, round(cur + max_rescue_span, 3))
            if nxt - cur >= 25.0:
                gaps.append((kind, cur, nxt))
            cur = nxt
    gaps.sort(key=lambda item: item[1])
    return gaps


def find_oped_asr_gaps(
    words: Sequence[Any],
    total_duration: float,
) -> list[tuple[str, float, float]]:
    """检测 OP(前 38%) 与 ED(后 38%) 窗口内疑似被 ASR 整段吞掉的 55~145 秒空白歌曲区间。

    返回 ``[(kind, start_sec, end_sec), ...]`` (每个区域最多一条)。
    仅在时长 >= 300s 的正片上启用, 避免误伤短测试音频。
    """
    if total_duration < 300.0 or not words:
        return []
    ordered = sorted(
        (float(getattr(w, "start", 0.0) if not isinstance(w, Mapping) else w.get("start", 0.0)),
         float(getattr(w, "end", 0.0) if not isinstance(w, Mapping) else w.get("end", 0.0)))
        for w in words
    )
    if not ordered:
        return []
    boundaries: list[tuple[float, float]] = []
    # 片头开场空白
    if ordered[0][0] >= MIN_SONG_GAP_SECONDS:
        boundaries.append((0.0, ordered[0][0]))
    # 词间空白
    cursor_end = ordered[0][1]
    for start, end in ordered[1:]:
        if start - cursor_end >= MIN_SONG_GAP_SECONDS:
            boundaries.append((cursor_end, start))
        if end > cursor_end:
            cursor_end = end
    # 片尾收尾空白
    if total_duration - cursor_end >= MIN_SONG_GAP_SECONDS:
        boundaries.append((cursor_end, total_duration))

    picked: dict[str, tuple[float, float]] = {}
    for gap_start, gap_end in boundaries:
        length = gap_end - gap_start
        if not (MIN_SONG_GAP_SECONDS <= length <= MAX_SONG_GAP_SECONDS):
            continue
        mid = (gap_start + gap_end) / 2.0
        kind: str | None = None
        if mid <= total_duration * 0.38:
            kind = ROLE_OP
        elif mid >= total_duration * 0.62:
            kind = ROLE_ED
        if kind is None:
            continue
        # 同区域取最长的一段空白(更可能是完整的 90s 主题曲)。
        prev = picked.get(kind)
        if prev is None or length > (prev[1] - prev[0]):
            # 首尾各缩进 0.5s 避开紧邻的剧情对白尾音/起音。
            trimmed_start = round(min(gap_start + 0.5, gap_end - 1.0), 3)
            trimmed_end = round(max(trimmed_start + 1.0, gap_end - 0.5), 3)
            picked[kind] = (trimmed_start, trimmed_end)
    return [(kind, span[0], span[1]) for kind, span in picked.items()]


def find_quiet_speech_gaps(
    words: Sequence[Any],
    total_duration: float,
    *,
    exclude_spans: Sequence[tuple[float, float]] = (),
    max_gaps: int = MAX_QUIET_SPEECH_GAPS,
) -> list[tuple[float, float]]:
    """检测全片中段疑似因音量过轻(如电视采访/耳语/远处对话)被主 ASR 漏掉的 18~55s 空窗。

    仅返回不与 OP/ED 空窗重叠、按空窗时长优先排序的最多 ``max_gaps`` 段 ``(start, end)``。
    """
    if total_duration < 300.0 or not words or max_gaps <= 0:
        return []
    ordered = sorted(
        (
            float(getattr(w, "start", 0.0) if not isinstance(w, Mapping) else w.get("start", 0.0)),
            float(getattr(w, "end", 0.0) if not isinstance(w, Mapping) else w.get("end", 0.0)),
        )
        for w in words
    )
    if not ordered:
        return []

    raw_gaps: list[tuple[float, float]] = []
    cursor_end = ordered[0][1]
    for start, end in ordered[1:]:
        gap_len = start - cursor_end
        if (
            MIN_QUIET_SPEECH_GAP_SECONDS <= gap_len < MAX_QUIET_SPEECH_GAP_SECONDS
            and cursor_end >= 10.0
            and start <= total_duration - 10.0
        ):
            raw_gaps.append((cursor_end, start))
        if end > cursor_end:
            cursor_end = end

    filtered: list[tuple[float, float]] = []
    for g_start, g_end in raw_gaps:
        overlapped = any(
            min(g_end, ex_end) - max(g_start, ex_start) > 2.0
            for ex_start, ex_end in exclude_spans
        )
        if overlapped:
            continue
        trimmed_start = round(min(g_start + 0.5, g_end - 1.0), 3)
        trimmed_end = round(max(trimmed_start + 1.0, g_end - 0.5), 3)
        if trimmed_end - trimmed_start >= MIN_QUIET_SPEECH_GAP_SECONDS - 1.5:
            filtered.append((trimmed_start, trimmed_end))

    filtered.sort(key=lambda item: -(item[1] - item[0]))
    chosen = filtered[:max_gaps]
    chosen.sort(key=lambda item: item[0])
    return chosen


def _is_preview_cue(text: str) -> bool:
    return bool(_PREVIEW_PATTERN.search(str(text or "").strip()))


def _cue_index_map(cues: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    return {str(cue.get("id") or ""): idx for idx, cue in enumerate(cues) if cue.get("id")}


def _effective_duration(cues: Sequence[Mapping[str, Any]], total_duration: float | None) -> float:
    if total_duration and total_duration > 0:
        return float(total_duration)
    if not cues:
        return 0.0
    return max(float(cue.get("end") or 0.0) for cue in cues)


def _validate_range(
    cues: Sequence[Mapping[str, Any]],
    index_map: Mapping[str, int],
    raw_range: Any,
    *,
    kind: str,
    duration: float,
) -> tuple[int, int] | None:
    """校验 LLM 给出的 OP/ED 起止 ID 是否落在合理片头/片尾窗口内。"""
    if not isinstance(raw_range, Mapping) or not cues:
        return None
    start_id = str(raw_range.get("start_id") or "").strip()
    end_id = str(raw_range.get("end_id") or "").strip()
    if start_id not in index_map or end_id not in index_map:
        return None
    lo, hi = index_map[start_id], index_map[end_id]
    if lo > hi:
        lo, hi = hi, lo
    # 去掉尾部误吞的「次回、…」下集预告。
    while hi >= lo and _is_preview_cue(str(cues[hi].get("text") or "")):
        hi -= 1
    if hi - lo + 1 < 2:
        return None
    start_t = float(cues[lo].get("start") or 0.0)
    end_t = float(cues[hi].get("end") or 0.0)
    span = end_t - start_t
    max_span = _max_oped_span(kind, duration)
    if span > max_span or span < 8.0:
        return None
    if duration >= 300.0:
        if kind == ROLE_OP and start_t > duration * 0.42:
            return None
        if kind == ROLE_ED and end_t < duration * 0.58:
            return None
    return (lo, hi)


def _song_block_score(
    block: Sequence[Mapping[str, Any]],
    *,
    kind: str = "",
    duration: float = 0.0,
) -> float:
    """估算一个同主唱/连续区块像歌词的置信度(用于无 LLM 标记时的结构兜底)。"""
    if len(block) < MIN_OPED_CUES:
        return 0.0
    start_t = float(block[0].get("start") or 0.0)
    end_t = float(block[-1].get("end") or 0.0)
    span = end_t - start_t
    max_span = _max_oped_span(kind, duration) if kind else MAX_OPED_SPAN_SECONDS
    if span < MIN_OPED_SPAN_SECONDS or span > max_span:
        return 0.0
    total_chars = sum(len(str(c.get("text") or "").strip()) for c in block)
    cps = total_chars / max(1.0, span)
    # 歌词普遍整体语速偏慢(含乐句间奏), 或无句末对话语气词。
    dialogue_hits = sum(1 for c in block if _DIALOGUE_MARKER_PATTERN.search(str(c.get("text") or "")))
    punct_end_hits = sum(1 for c in block if str(c.get("text") or "").strip()[-1:] in "。？！?!")
    question_hits = sum(1 for c in block if str(c.get("text") or "").strip()[-1:] in "？?")
    english_hits = sum(1 for c in block if _ENGLISH_LYRIC_PATTERN.search(str(c.get("text") or "")))
    speakers = [str(c.get("speaker") or "") for c in block if c.get("speaker")]
    dominant_ratio = 1.0
    if speakers:
        top = max(speakers.count(sp) for sp in set(speakers))
        dominant_ratio = top / len(speakers)
    score = 0.0
    if 55.0 <= span <= 115.0:
        score += 2.5
    elif 45.0 <= span < 55.0:
        score += 1.5
    elif MIN_OPED_SPAN_SECONDS <= span <= MAX_OPED_SPAN_SECONDS:
        score += 0.5
    if cps <= 2.4:
        score += 2.5
    elif cps <= 3.4:
        score += 1.0
    if dominant_ratio >= 0.85 and speakers:
        score += 1.5
    dialogue_ratio = dialogue_hits / len(block)
    if dialogue_hits == 0:
        score += 1.5
    elif dialogue_ratio > 0.20:
        score -= 3.5
    elif dialogue_ratio >= 0.10:
        score -= 1.5
    punct_ratio = punct_end_hits / len(block)
    if punct_ratio <= 0.35:
        score += 0.5
    elif punct_ratio >= 0.70:
        # 绝大部分行都以句号/问号/叹号结尾是典型角色口语独白(如片尾彩蛋), 不是歌词。
        score -= 2.5
    if question_hits >= 2 and (question_hits / len(block)) >= 0.12:
        score -= 2.0
    if english_hits >= 1:
        score += 1.0
    # 位置先验: TV 动画 OP 通常位于前 22%, ED 通常结束于后 15% 内。
    if duration >= 300.0 and (
        (kind == ROLE_OP and start_t <= duration * 0.22)
        or (kind == ROLE_ED and end_t >= duration * 0.85)
    ):
        score += 2.0
    return score


def detect_structural_oped(
    cues: Sequence[Mapping[str, Any]],
    *,
    total_duration: float | None = None,
) -> dict[str, tuple[int, int]]:
    """在缺少 LLM 区间提示时, 基于片头/片尾位置与单一主唱/慢节奏特征识别候选 OP/ED 区间。"""
    duration = _effective_duration(cues, total_duration)
    if duration < 300.0 or len(cues) < MIN_OPED_CUES * 2:
        return {}
    found: dict[str, tuple[int, int]] = {}
    windows = (
        (ROLE_OP, 0.0, duration * 0.38),
        (ROLE_ED, duration * 0.65, duration),
    )
    for kind, win_start, win_end in windows:
        indices = [
            idx for idx, cue in enumerate(cues)
            if win_start <= float(cue.get("start") or 0.0) <= win_end
            and not _is_preview_cue(str(cue.get("text") or ""))
        ]
        if len(indices) < MIN_OPED_CUES:
            continue
        # 按同一 speaker(若可用)与较大空白间隔划分子块, 选得分最高且达到阈值的区块。
        best_range: tuple[int, int] | None = None
        best_score = 6.5
        for pos, start_idx in enumerate(indices):
            # 片尾彩蛋守卫(生产第 9 话 36a7d9af 实锤):
            # 若候选块位于全片最后 10%(start >= 90%) 且紧贴其前方有一段 >=55s 的大空白
            # (说明真正的 ED 就在前方的空白区), 则当前块一定是 ED 之后的片尾彩蛋/C-part 剧情, 绝不是 ED。
            if kind == ROLE_ED and start_idx > 0:
                blk_start = float(cues[start_idx].get("start") or 0.0)
                prev_end = float(cues[start_idx - 1].get("end") or 0.0)
                if blk_start >= duration * 0.90 and (blk_start - prev_end) >= MIN_SONG_GAP_SECONDS:
                    continue
            spk = str(cues[start_idx].get("speaker") or "")
            block_end = start_idx
            for next_idx in indices[pos + 1 :]:
                if next_idx != block_end + 1:
                    break
                cur_t = float(cues[next_idx].get("start") or 0.0)
                if cur_t - float(cues[start_idx].get("start") or 0.0) > _max_oped_span(kind, duration):
                    break
                next_spk = str(cues[next_idx].get("speaker") or "")
                if spk and next_spk and next_spk != spk:
                    break
                block_end = next_idx
            block = cues[start_idx : block_end + 1]
            score = _song_block_score(block, kind=kind, duration=duration)
            if score > best_score:
                best_score = score
                best_range = (start_idx, block_end)
        if best_range is not None:
            found[kind] = best_range
    return found


def resolve_cue_roles(
    cues: Sequence[Mapping[str, Any]],
    *,
    total_duration: float | None = None,
    glossary: Mapping[str, Any] | None = None,
    llm_roles: Mapping[str, str] | None = None,
    layouts: Mapping[str, str] | None = None,
    acoustic_intervals: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, str]:
    """融合全集术语表 OP/ED 区间、逐批 LLM 角色确认与结构兜底, 返回 cue_id -> role。

    平滑规则:
    - OP/ED 区间内未切说话人且无明显预告/对话的连续行统一归属该角色, 杜绝整首歌中途忽上忽下;
    - 明确的「次回、…」下集预告强制归为 dialogue;
    - 仅返回非 dialogue 角色以保持工件精简(缺失键默认 dialogue)。
    """
    if not cues:
        return {}
    duration = _effective_duration(cues, total_duration)
    index_map = _cue_index_map(cues)
    assigned: dict[int, str] = {}

    # 0. 已由 NCM-AFP 时间轴精确对齐注入的 LRC 歌曲行: 权威锁定为顶部歌词轨,
    #    绝不被对白规则误改回 dialogue 或被片尾彩蛋修剪规则误删。
    lrc_locked: set[int] = set()
    has_llm_op = False
    has_llm_ed = False
    for idx, cue in enumerate(cues):
        if str(cue.get("lyric_source") or "") == "ncm_lrc":
            c_role = str(cue.get("role") or "").strip().lower()
            if c_role in SONG_ROLES:
                assigned[idx] = c_role
                lrc_locked.add(idx)
                if c_role == ROLE_OP:
                    has_llm_op = True
                elif c_role == ROLE_ED:
                    has_llm_ed = True

    # 1. 优先采纳 glossary 全集分析给出的 op_range / ed_range / lyric_ids (经时长合理性校验)。
    glossary_map = glossary if isinstance(glossary, Mapping) else {}
    for kind, key in ((ROLE_OP, "op_range"), (ROLE_ED, "ed_range")):
        validated = _validate_range(cues, index_map, glossary_map.get(key), kind=kind, duration=duration)
        if validated is not None:
            lo, hi = validated
            for idx in range(lo, hi + 1):
                if idx in lrc_locked:
                    continue
                if not _is_preview_cue(str(cues[idx].get("text") or "")):
                    assigned[idx] = kind
            if kind == ROLE_OP:
                has_llm_op = True
            else:
                has_llm_ed = True

    raw_lyrics = glossary_map.get("lyric_ids")
    if isinstance(raw_lyrics, list):
        for cid in raw_lyrics:
            lyric_idx = index_map.get(str(cid or "").strip())
            if lyric_idx is not None and lyric_idx not in assigned and not _is_preview_cue(str(cues[lyric_idx].get("text") or "")):
                assigned[lyric_idx] = ROLE_LYRIC

    # 2. 逐批翻译 LLM 逐行确认/修正。
    # 记录 LLM 显式改判为 dialogue 的行(llm_vetoed), 下游声学先验与结构兜底不得再将其翻回歌曲。
    llm_vetoed: set[int] = set()
    llm_ed_idxs: set[int] = set()
    if isinstance(llm_roles, Mapping):
        for cid, raw_role in llm_roles.items():
            role = str(raw_role or "").strip().lower()
            role_idx = index_map.get(str(cid or "").strip())
            if role_idx is None or role not in ROLE_VALUES or role_idx in lrc_locked:
                continue
            if role == ROLE_DIALOGUE:
                assigned.pop(role_idx, None)
                llm_vetoed.add(role_idx)
            elif not _is_preview_cue(str(cues[role_idx].get("text") or "")):
                assigned[role_idx] = role
                if role == ROLE_OP:
                    has_llm_op = True
                elif role == ROLE_ED:
                    has_llm_ed = True
                    llm_ed_idxs.add(role_idx)

    # 2.5 声学识别先验反哺: 后台声学扫描产出的高置信 OP/ED/插入曲区间, 补齐 LLM 漏标行。
    acoustic_ed_end: float | None = None
    if acoustic_intervals:
        for interval in acoustic_intervals:
            if not isinstance(interval, Mapping):
                continue
            kind = str(interval.get("kind") or "").strip().lower()
            if kind not in SONG_ROLES:
                continue
            conf = float(interval.get("confidence") or 0.0)
            source = str(interval.get("source") or "")
            if source != "cross_episode" and conf < 0.72:
                continue
            raw_start = float(interval.get("start") or 0.0)
            raw_end = float(interval.get("end") or 0.0)
            if raw_end <= raw_start:
                continue
            # 紧缩容差至 ±0.6s, 防止片尾曲结束 1~2 秒后立刻开场的彩蛋对白(C-part)被顺带吞入 ED。
            seg_start = raw_start - 0.6
            seg_end = raw_end + 0.6
            covered_idxs: list[int] = []
            for idx, cue in enumerate(cues):
                c_start = float(cue.get("start") or 0.0)
                c_end = float(cue.get("end") or c_start)
                mid = (c_start + c_end) / 2.0
                if seg_start <= mid <= seg_end:
                    covered_idxs.append(idx)
            lrc_in_interval = [i for i in covered_idxs if i in lrc_locked]
            asr_in_interval = [i for i in covered_idxs if i not in lrc_locked]
            asr_cues = [cues[i] for i in asr_in_interval]

            # 若该歌曲区间已由 NCM-AFP 对齐 LRC 注入了完整顶部歌词轨,
            # 区间内同屏出现的 ASR 字幕即为前景人物对白 -> 绝不覆盖为歌曲角色, 让顶部歌词与底部对白同时呈现!
            if len(lrc_in_interval) >= 2:
                if (
                    kind == ROLE_ED
                    and (raw_end - raw_start) >= 34.0
                    and (duration < 300.0 or raw_end >= duration * 0.80)
                ):
                    acoustic_ed_end = raw_end if acoustic_ed_end is None else max(acoustic_ed_end, raw_end)
                continue

            # 对白反误杀检查(适用于所有声学来源): 即使高置信 ONNX/章节确认正在放歌,
            # 若区间内 ASR 转录出来的实际是前景人物对话(如插入曲/剧场版 OP 伴随大段对白),
            # 绝不能把人物台词强行标成顶部歌词!
            lyrics_ref = str(interval.get("lyrics_ref") or "").strip()
            if source not in _HIGH_TRUST_ACOUSTIC_SOURCES:
                is_dialogue_block = _interval_looks_like_dialogue(asr_cues)
            else:
                is_dialogue_block = _high_trust_interval_looks_like_dialogue(asr_cues, lyrics_ref=lyrics_ref)
            if is_dialogue_block:
                continue
            # 只有真正落在片尾区(结束位置 >= 80%)的非对白声学 ED 才作为 ED 硬结束边界,
            # 防止中段(如 14:09 / 64%)误判的声学 ED 把真正的 21:51 片尾曲整段删光。
            if (
                kind == ROLE_ED
                and (raw_end - raw_start) >= 34.0
                and (duration < 300.0 or raw_end >= duration * 0.80)
            ):
                acoustic_ed_end = raw_end if acoustic_ed_end is None else max(acoustic_ed_end, raw_end)
            for idx in asr_in_interval:
                if idx in assigned or idx in llm_vetoed or _is_preview_cue(str(cues[idx].get("text") or "")):
                    continue
                assigned[idx] = kind
                if kind == ROLE_OP:
                    has_llm_op = True
                elif kind == ROLE_ED:
                    has_llm_ed = True

    # 3. 仅当全集术语表未显式完成 OP/ED 分析(如历史旧缓存或术语表调用降级)时启用结构兜底。
    # 若 LLM 已通读全集并显式给出 op_range/ed_range=null(glossary.oped_analyzed=True),
    # 必须尊重 LLM 结论, 不得用纯结构规则把片尾彩蛋/独白强行改判成 ED。
    llm_analyzed_oped = bool(glossary_map.get("oped_analyzed"))
    if not llm_analyzed_oped and (not has_llm_op or not has_llm_ed):
        structural = detect_structural_oped(cues, total_duration=duration)
        for kind, has_llm in ((ROLE_OP, has_llm_op), (ROLE_ED, has_llm_ed)):
            if has_llm or kind not in structural:
                continue
            lo, hi = structural[kind]
            for idx in range(lo, hi + 1):
                if idx not in assigned and idx not in llm_vetoed and not _is_preview_cue(str(cues[idx].get("text") or "")):
                    assigned[idx] = kind

    # 4. 同主唱 OP/ED 区间平滑: 若左右相邻都是同一 OP/ED 角色且中间夹了 1-2 条同 speaker 短句,
    #    填平防歌曲中途跳到底部(复现 b303444a ED 中段 s0501-s0504 误落 dialogue 的问题)。
    del layouts
    for kind in (ROLE_OP, ROLE_ED):
        idxs = sorted(idx for idx, r in assigned.items() if r == kind)
        if len(idxs) < 2:
            continue
        for left, right in itertools.pairwise(idxs):
            if left in lrc_locked or right in lrc_locked:
                continue
            gap_count = right - left - 1
            if not (1 <= gap_count <= 2):
                continue
            left_spk = str(cues[left].get("speaker") or "")
            right_spk = str(cues[right].get("speaker") or "")
            if left_spk and right_spk and left_spk != right_spk:
                continue
            for mid in range(left + 1, right):
                if mid in assigned or mid in llm_vetoed or _is_preview_cue(str(cues[mid].get("text") or "")):
                    continue
                if _DIALOGUE_MARKER_PATTERN.search(str(cues[mid].get("text") or "")):
                    continue
                if kind == ROLE_ED and acoustic_ed_end is not None and float(cues[mid].get("start") or 0.0) >= acoustic_ed_end + 1.2:
                    continue
                mid_spk = str(cues[mid].get("speaker") or "")
                if left_spk and mid_spk and mid_spk != left_spk:
                    continue
                if float(cues[mid].get("start") or 0.0) - float(cues[left].get("end") or 0.0) <= 12.0:
                    assigned[mid] = kind

    # 5. 片尾彩蛋(C-part)修剪守卫: 杜绝 ED 结束后紧跟的角色对白/彩蛋被误留作 ED 歌词。
    _prune_post_ed_cpart(
        cues,
        assigned,
        duration=duration,
        acoustic_ed_end=acoustic_ed_end,
        llm_ed_idxs=llm_ed_idxs,
        protected_idxs=lrc_locked,
    )

    return {
        str(cues[idx].get("id") or ""): role
        for idx, role in sorted(assigned.items())
        if cues[idx].get("id") and role in SONG_ROLES
    }


def _interval_looks_like_dialogue(block: Sequence[Mapping[str, Any]]) -> bool:
    """判断声学候选区间覆盖的字幕是否明显是多人剧情对白(例如配乐/BGM 上的对话)。"""
    if len(block) < 3:
        return False
    speakers = [str(c.get("speaker") or "") for c in block if c.get("speaker")]
    distinct_speakers = set(speakers)
    if len(distinct_speakers) >= 3:
        return True
    if len(distinct_speakers) >= 2 and speakers:
        top = max(speakers.count(sp) for sp in distinct_speakers)
        if (top / len(speakers)) < 0.65:
            return True
    dialogue_hits = sum(1 for c in block if _DIALOGUE_MARKER_PATTERN.search(str(c.get("text") or "")))
    punct_hits = sum(1 for c in block if str(c.get("text") or "").strip()[-1:] in "。？！?!")
    return (dialogue_hits / len(block)) >= 0.30 and (punct_hits / len(block)) >= 0.65


def _high_trust_interval_looks_like_dialogue(
    block: Sequence[Mapping[str, Any]],
    *,
    lyrics_ref: str = "",
) -> bool:
    """判断高置信声学歌曲区间内被 ASR 转录出的字幕是否其实是前景人物对白而非唱词。

    兼顾双重场景:
    - 真正唱词(含双人合唱/男女对唱): 与官方参考歌词有明显文本重合, 或说话人单一且口语句末标点少 -> 返回 False;
    - 插入曲/剧场版 OP 伴随角色喊话对话: 多角色轮流发言、高频感叹/句号/口语助词、且与参考歌词几乎零重合 -> 返回 True。
    """
    if len(block) < 3:
        return False
    has_ref = len(str(lyrics_ref or "").strip()) >= 30
    if has_ref:
        ref_match = block_matches_lyrics_ref(block, lyrics_ref)
        if ref_match >= 0.20:
            return False
    speakers = [str(c.get("speaker") or "") for c in block if c.get("speaker")]
    distinct_speakers = set(speakers)
    dialogue_hits = sum(1 for c in block if _DIALOGUE_MARKER_PATTERN.search(str(c.get("text") or "")))
    punct_hits = sum(1 for c in block if str(c.get("text") or "").strip()[-1:] in "。？！?!")
    dialogue_ratio = dialogue_hits / len(block)
    punct_ratio = punct_hits / len(block)
    if has_ref:
        # 已拿到官方参考歌词但 ASR 字幕与歌词几乎零匹配: 只要具备明显口语对白特征即判定为前景对白。
        ref_match = block_matches_lyrics_ref(block, lyrics_ref)
        if ref_match < 0.12 and (
            len(distinct_speakers) >= 2
            or punct_ratio >= 0.55
            or dialogue_hits >= 2
        ):
            return True
    if len(distinct_speakers) >= 3:
        return True
    if len(distinct_speakers) >= 2 and speakers:
        top = max(speakers.count(sp) for sp in distinct_speakers)
        if (top / len(speakers)) < 0.65 and (dialogue_hits >= 2 or punct_ratio >= 0.55):
            return True
    return dialogue_ratio >= 0.30 and punct_ratio >= 0.65


def _prune_post_ed_cpart(
    cues: Sequence[Mapping[str, Any]],
    assigned: dict[int, str],
    *,
    duration: float,
    acoustic_ed_end: float | None = None,
    llm_ed_idxs: set[int] | None = None,
    protected_idxs: set[int] | None = None,
) -> None:
    """剔除片尾曲之后被误划进 ED 的彩蛋剧情/对话(C-part)。"""
    protected = protected_idxs or set()
    ed_idxs = sorted(idx for idx, r in assigned.items() if r == ROLE_ED and idx not in protected)
    if not ed_idxs:
        return

    # (a) 声学 ED 硬边界: 已确认声学 ED 结束 1.2s 之后的紧随彩蛋行绝不再归属 ED;
    #     若远后方(>60s)另有一整段(>=4句)LLM 明确标记的单一主唱 ED(如片尾双曲或声学误标早段), 不误杀。
    if acoustic_ed_end is not None:
        later_llm_ed = [
            idx for idx in ed_idxs
            if llm_ed_idxs and idx in llm_ed_idxs and float(cues[idx].get("start") or 0.0) >= acoustic_ed_end + 60.0
        ]
        keep_far_llm_ed = len(later_llm_ed) >= 4 and not _interval_looks_like_dialogue([cues[i] for i in later_llm_ed])
        for idx in list(ed_idxs):
            c_start = float(cues[idx].get("start") or 0.0)
            if c_start >= acoustic_ed_end + 1.2:
                if keep_far_llm_ed and idx in later_llm_ed:
                    continue
                assigned.pop(idx, None)
        ed_idxs = sorted(idx for idx, r in assigned.items() if r == ROLE_ED)
        if not ed_idxs:
            return

    if duration < 300.0:
        return

    # (b) 整块孤立片尾彩蛋守卫: 若所有 ED 标行全部落在全片最后 10% 且跨度 < 45s,
    #     且紧贴其前方存在 >= 50s 空窗(真正的 ED 就在前方的空窗内)并呈口语对白特征 -> 整块撤回。
    first_idx = ed_idxs[0]
    first_start = float(cues[first_idx].get("start") or 0.0)
    last_end = float(cues[ed_idxs[-1]].get("end") or first_start)
    if first_start >= duration * 0.90 and (last_end - first_start) < 45.0:
        prev_end = float(cues[first_idx - 1].get("end") or 0.0) if first_idx > 0 else 0.0
        if first_start - prev_end >= 50.0:
            block_cues = [cues[i] for i in ed_idxs]
            speakers = {str(c.get("speaker") or "") for c in block_cues if c.get("speaker")}
            dialogue_hits = sum(1 for c in block_cues if _DIALOGUE_MARKER_PATTERN.search(str(c.get("text") or "")))
            punct_hits = sum(1 for c in block_cues if str(c.get("text") or "").strip()[-1:] in "。？！?!")
            if len(speakers) >= 2 or dialogue_hits >= 1 or (punct_hits / len(block_cues)) >= 0.55:
                for idx in ed_idxs:
                    assigned.pop(idx, None)
                return

    # (c) 尾段接壤 C-part 修剪: 识别 ED 唱完后(>=40s 或 >=78s)经停顿/换人/口语化转入的彩蛋对话。
    if len(ed_idxs) < 4:
        return
    head_cut = max(2, int(len(ed_idxs) * 0.65))
    head_speakers = [str(cues[i].get("speaker") or "") for i in ed_idxs[:head_cut] if cues[i].get("speaker")]
    dominant_spk = ""
    if head_speakers:
        top_spk = max(set(head_speakers), key=head_speakers.count)
        if head_speakers.count(top_spk) / len(head_speakers) >= 0.65:
            dominant_spk = top_spk

    ed_start_t = float(cues[ed_idxs[0]].get("start") or 0.0)
    cut_pos: int | None = None
    for pos in range(2, len(ed_idxs)):
        prev_idx = ed_idxs[pos - 1]
        cur_idx = ed_idxs[pos]
        prev_end = float(cues[prev_idx].get("end") or 0.0)
        cur_start = float(cues[cur_idx].get("start") or 0.0)
        ed_so_far = prev_end - ed_start_t
        gap = cur_start - prev_end
        if ed_so_far < 40.0 or cur_start < duration * 0.85:
            continue
        if gap < 2.2 and ed_so_far < 78.0:
            continue
        # 切分起点本身不能是仍在延续演唱的主唱歌词行(防把最后一句真 ED 连同后续彩蛋一起误删)。
        cur_text = str(cues[cur_idx].get("text") or "").strip()
        cur_spk = str(cues[cur_idx].get("speaker") or "")
        cur_is_dialogue = bool(_DIALOGUE_MARKER_PATTERN.search(cur_text))
        cur_has_punct = cur_text[-1:] in "。？！?!"
        if dominant_spk and cur_spk == dominant_spk and not cur_is_dialogue and not cur_has_punct:
            continue
        tail_cues = [cues[i] for i in ed_idxs[pos:]]
        tail_speakers = [str(c.get("speaker") or "") for c in tail_cues if c.get("speaker")]
        speaker_switched = bool(dominant_spk and tail_speakers and all(s != dominant_spk for s in tail_speakers))
        non_singer_speakers = {s for s in tail_speakers if not dominant_spk or s != dominant_spk}
        multi_speaker = len(non_singer_speakers) >= 2 and (not dominant_spk or cur_spk != dominant_spk)
        dialogue_hits = sum(1 for c in tail_cues if _DIALOGUE_MARKER_PATTERN.search(str(c.get("text") or "")))
        punct_hits = sum(1 for c in tail_cues if str(c.get("text") or "").strip()[-1:] in "。？！?!")
        dialogue_ratio = dialogue_hits / len(tail_cues)
        punct_ratio = punct_hits / len(tail_cues)
        if (
            speaker_switched
            or multi_speaker
            or (cur_is_dialogue and (dialogue_ratio >= 0.35 or punct_ratio >= 0.50))
            or (gap >= 4.0 and cur_has_punct and punct_ratio >= 0.60)
        ):
            cut_pos = pos
            break

    if cut_pos is not None:
        for idx in ed_idxs[cut_pos:]:
            assigned.pop(idx, None)

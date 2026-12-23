"""字幕分段与时间轴校正: 词级时间戳 -> 可读字幕条。

独立于 ASR 与翻译的程序化规则模块(纯函数, 不做 IO):
- 开始/结束对齐真实发音(词级时间), 停顿/标点/长度切分台词;
- 极短语气词保底时长, 快速连谈不倒序、不互相遮挡;
- 时间戳钳制: 非负、单调、不超媒体总时长;
- 长句按标点/间隙二分, 控制阅读速度; 无对白输入返回空清单(不造台词);
- 说话人感知: provider diarization 提供词级 speaker 时, 说话人变化断行,
  不同说话人的真实同时说话(时间交集足够)不互相钳制, 聚类标记 overlap_id
  供翻译判定与分排渲染; 无 speaker 数据时行为与既往完全一致。
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from .asr import SegmentTiming, WordTiming, is_repeated_char_text, speakers_differ, unmask_asr_token

STRONG_PUNCT = "。？！!?…"
SOFT_PUNCT = "、，,；;：:"
_ASCII_ALNUM = re.compile(r"^[A-Za-z0-9]+$")

# 可调参数: 面向 1920x1080 双语 ASS(上方中文 ~66px, 下方原文 ~48px)。
MAX_CUE_CHARS = 40          # 单条字幕(原文行)最大字符数, 超出则拆分
MAX_CUE_SECONDS = 6.5       # 普通对白单条字幕最长展示时间
MAX_SLOW_CUE_SECONDS = 9.0  # 慢语速/歌词单条字幕允许展示时间(避免拖音把一句歌词拆碎)
GAP_BREAK_SECONDS = 0.45    # 普通完整句词间静默断行阈值
SOFT_GAP_BREAK_SECONDS = 1.15  # 未完结短语/助词悬空/慢语速词间容忍静默
LYRIC_GAP_BREAK_SECONDS = 1.90  # 极短拖音歌词碎片(1-3 字无标点)词间容忍静默
SLOW_SPEECH_MAX_CPS = 5.5   # 慢语速/歌唱节奏判定阈值(字/秒)
MIN_CUE_SECONDS = 0.70      # 极短语气词的保底展示时长
CPS_HARD_LIMIT = 22.0       # 原文每秒字符数硬上限, 超出强制二分
MAX_SPLIT_DEPTH = 3
# 真实同时说话判定阈值: 两 cue 时间交集不小于该值才标记 overlap。
OVERLAP_MIN_SECONDS = 0.3

# 日语未完结尾词(助词/接续助词/促音/拨音)与续接后缀: 用于识别被 ASR 停顿切在词中或句中的碎片。
_DANGLING_SUFFIX_RE = re.compile(
    r"(?:を|が|は|の|に|で|と|へ|も|や|て|ば|から|けど|けれど|ので|って|より|まで|なら|ながら|つつ|ような|ように|みたい|みたいな|そうに|そう|っ)$"
)
_CONTINUATION_HEAD_RE = re.compile(
    r"^(?:の|を|が|は|に|も|で|と|へ|て|で|た|だ|な|ね|よ|さ|わ|ぞ|ぜ|か|き|め|れ|ら|る|い|"
    r"ない|なかった|ます|ました|ません|です|でした|ですね|ですよ|だろう|でしょう|"
    r"れる|られる|れない|られない|てる|ている|てた|てく|ていく|めた|めて|って|から|けど|けれど|ので|なんて|みたいに|ような)"
)
_HIRAGANA_ONLY_RE = re.compile(r"^[ぁ-んーっ]+$")
_HAS_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff]")
_HAS_MEANINGFUL_CHAR_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fffA-Za-z0-9]")


def _ends_strong_punct(text: str) -> bool:
    stripped = str(text or "").strip()
    return bool(stripped) and stripped[-1] in STRONG_PUNCT


def _ends_soft_punct(text: str) -> bool:
    stripped = str(text or "").strip()
    return bool(stripped) and stripped[-1] in SOFT_PUNCT


def _is_fragment_boundary(left_text: str, right_text: str) -> bool:
    """判断左右两段文本是否明显属于同一句被拖音/慢语速切开的碎片。"""
    left = str(left_text or "").strip()
    right = str(right_text or "").strip()
    if not left or not right or _ends_strong_punct(left):
        return False
    # 仅对中日文语流启用碎片缝合, 不影响纯 ASCII/数字短标记的普通静默断行。
    if not (_HAS_CJK_RE.search(left) and _HAS_CJK_RE.search(right)):
        return False
    # 末尾是软标点时, 只有左侧极短(<=3字)且右侧是短续尾才合并。
    if _ends_soft_punct(left):
        return len(left) <= 3 and len(right) <= 8
    # 极短碎片(如「諦」「め」「愛」「が」「地」「球を」)或以悬空助词结尾。
    if len(left) <= 3:
        return True
    if _DANGLING_SUFFIX_RE.search(left):
        return True
    # 右侧是极短平假名/语法收尾(如「き」「い。」「さ。」「ですね。」「れない。」「めた未来」)。
    right_bare = right.rstrip(STRONG_PUNCT + SOFT_PUNCT)
    if len(right_bare) <= 2 and _HIRAGANA_ONLY_RE.match(right_bare):
        return True
    if len(right_bare) <= 5 and _CONTINUATION_HEAD_RE.match(right_bare):
        return True
    # 左侧结尾汉字 + 右侧开头平假名(常见汉字词干被歌腔拖长切开: 「決」+「めた」「出」+「会ってく」),
    # 或片假名外来语/人名被短停顿截断(生产 2fe207cf: 「開けなさい、ニン」+「フ。」)。
    if "\u4e00" <= left[-1] <= "\u9fff" and "\u3040" <= right[0] <= "\u309f":
        return True
    return "\u30a0" <= left[-1] <= "\u30ff" and "\u30a0" <= right[0] <= "\u30ff"


def _adaptive_gap_limit(current: list[WordTiming], next_word: WordTiming, current_length: int) -> float:
    """根据当前缓冲区的完整度与语速节奏动态决定断行静默阈值。"""
    left_text = "".join(item.text for item in current)
    if _ends_strong_punct(left_text):
        return 0.0
    if _ends_soft_punct(left_text):
        return GAP_BREAK_SECONDS
    next_text = str(next_word.text or "").strip()
    if _is_fragment_boundary(left_text, next_text):
        # 极短 1-3 字碎片(如慢抒情 ED 逐字拉音)放宽至 LYRIC_GAP_BREAK_SECONDS;
        # 较长未完结短语放宽至 SOFT_GAP_BREAK_SECONDS。
        if current_length <= 3 or len(next_text.rstrip(STRONG_PUNCT + SOFT_PUNCT)) <= 2:
            return LYRIC_GAP_BREAK_SECONDS
        return SOFT_GAP_BREAK_SECONDS
    return GAP_BREAK_SECONDS


def _adaptive_duration_limit(current: list[WordTiming], current_length: int) -> float:
    """慢语速/歌词(每秒字数低)允许最长 9s, 避免整句慢歌词被 6.5s 硬切。"""
    span = max(0.2, current[-1].end - current[0].start)
    if current_length / span <= SLOW_SPEECH_MAX_CPS:
        return MAX_SLOW_CUE_SECONDS
    return MAX_CUE_SECONDS


def build_cues(
    words: Sequence[WordTiming],
    *,
    segments: Sequence[SegmentTiming] = (),
    total_duration: float | None = None,
) -> list[dict[str, Any]]:
    """词级时间戳 -> [{"id","start","end","text","speaker"[, "overlap_id"]}]。

    无可用时间戳时回落到 segment。同一集的不同 ASR 分段可能一部分返回
    词级时间戳、另一部分只返回 segment 时间戳。词级与段级必须按时间区域
    融合, 不能因为存在任意词级结果就整集丢弃 segment——否则缺失词级
    时间戳的分段会整段从字幕里消失。
    """
    cleaned_words = _clean_words(words, total_duration=total_duration)
    cleaned_segments = _clean_segments(segments, total_duration=total_duration)
    if cleaned_words:
        cues = _finalize_groups(_group_words(cleaned_words))
        if cleaned_segments:
            cues = _fill_segment_gaps(cues, cleaned_segments)
    else:
        cues = _finalize_groups(_groups_from_segments(cleaned_segments))
    cues = _heal_slow_fragments(cues)
    cues = _post_process(cues, total_duration=total_duration)
    cues = _collapse_repeated_char_flood(cues)
    _mark_overlaps(cues)
    return [{"id": f"s{index + 1:04d}", "start": cue["start"], "end": cue["end"],
             # 星号遮罩可能被模型拆成单字符词 token(如 '*','*','本'), 拼接后才
             # 形成 '**'; cue 文本是拼接完成的最终形态, 在这里统一还原为 ○○。
             "text": unmask_asr_token(cue["text"]),
             "speaker": str(cue.get("speaker") or ""),
             **({"overlap_id": cue["overlap_id"]} if cue.get("overlap_id") else {})}
            for index, cue in enumerate(cues)]


# --------------------------------------------------------------------- cleaning

def _clamp_time(value: float, total_duration: float | None) -> float:
    upper = total_duration if total_duration and total_duration > 0 else 86_400.0
    return round(max(0.0, min(float(value), upper)), 3)


def _clean_words(words: Sequence[WordTiming], *, total_duration: float | None) -> list[WordTiming]:
    cleaned: list[WordTiming] = []
    for word in sorted(words, key=lambda item: (item.start, item.end)):
        token = str(word.text or "").strip()
        if not token:
            continue
        start = _clamp_time(word.start, total_duration)
        end = _clamp_time(word.end, total_duration)
        if end < start:
            end = start
        if not token.strip(STRONG_PUNCT + SOFT_PUNCT + " 　"):
            # 纯标点 token: 并入同说话人的前一词(避免多人同时讲话时把 A 的句号挂到 B 头上)。
            target_idx = next(
                (idx for idx in range(len(cleaned) - 1, -1, -1)
                 if not speakers_differ(cleaned[idx].speaker, word.speaker)),
                len(cleaned) - 1 if cleaned else -1,
            )
            if target_idx >= 0:
                previous = cleaned[target_idx]
                cleaned[target_idx] = WordTiming(previous.start, max(previous.end, end),
                                                 previous.text + token, previous.speaker)
            continue
        if (
            cleaned
            and start - cleaned[-1].end <= 0.02
            and not speakers_differ(cleaned[-1].speaker, word.speaker)
            and not _ends_strong_punct(cleaned[-1].text)
        ):
            # 同一瞬间的连续 token(模型把一个词拆成多段)直接拼接;
            # 不同说话人的同时 token、以及已以强标点(。?!)结句的 token 绝不跨句拼接,
            # 防止两个角色紧邻台词(如「新郎は、前へ。」+「え?」)或压缩时间戳多句被粘成一句。
            previous = cleaned[-1]
            cleaned[-1] = WordTiming(previous.start, max(previous.end, end),
                                     _join_tokens(previous.text, token),
                                     previous.speaker or word.speaker)
            continue
        cleaned.append(WordTiming(start, end, token, word.speaker))
    return cleaned


def _clean_segments(segments: Sequence[SegmentTiming], *, total_duration: float | None) -> list[SegmentTiming]:
    cleaned: list[SegmentTiming] = []
    for segment in sorted(segments, key=lambda item: (item.start, item.end)):
        text = re.sub(r"\s+", " ", str(segment.text or "")).strip()
        if not text:
            continue
        start = _clamp_time(segment.start, total_duration)
        end = _clamp_time(segment.end, total_duration)
        if end <= start:
            end = start + 0.8
        cleaned.append(SegmentTiming(start, end, text))
    return cleaned


def _join_tokens(left: str, right: str) -> str:
    if _ASCII_ALNUM.match(left[-1:] or " ") and _ASCII_ALNUM.match(right[:1] or " "):
        return f"{left} {right}"
    return left + right


# --------------------------------------------------------------------- grouping

def _append_word_to_buffer(
    groups: list[list[WordTiming]],
    current: list[WordTiming],
    word: WordTiming,
) -> list[WordTiming]:
    """把一个词并入当前说话人缓冲区, 达边界时切出已完成的组并返回新缓冲区。"""
    if current:
        length = sum(len(item.text) for item in current)
        gap = word.start - current[-1].end
        text_length = length + len(word.text)
        duration = word.end - current[0].start
        gap_limit = _adaptive_gap_limit(current, word, length)
        duration_limit = _adaptive_duration_limit(current, length)
        if (gap > gap_limit
                or _ends_strong_punct(current[-1].text)
                or duration >= duration_limit
                or text_length >= MAX_CUE_CHARS):
            boundary = _soft_split_index(current, length) if text_length >= MAX_CUE_CHARS else None
            if boundary is not None and boundary > 0:
                groups.append(current[:boundary])
                current = current[boundary:]
            else:
                groups.append(current)
                current = []
    current.append(word)
    return current


def _smooth_diarization_flickers(words: Sequence[WordTiming]) -> list[WordTiming]:
    """抚平单句内部的短时 diarization 说话人抖动 (A -> 短暂非重叠 B 孤岛 -> A)。

    当同一角色一句话说到一半时, diarization 偶尔会把中间 1~4 个词短暂误标成另一说话人,
    导致一句完整台词被劈开甚至在后续被误判成两人同时说话。
    仅在严格顺序无声学重叠、前后空隙紧凑(<=0.40s)、前后均未以强标点结句、且孤岛极短
    (<=4 词 / <=12 字 / <=1.8s) 时归回外围说话人, 绝不吞并真实插话或同时说话。
    """
    items = list(words)
    n = len(items)
    if n < 3 or not any(w.speaker for w in items):
        return items

    i = 0
    while i < n:
        spk = items[i].speaker
        if not spk:
            i += 1
            continue
        # 找当前连续同 speaker 段的末尾
        j = i + 1
        while j < n and items[j].speaker == spk:
            j += 1
        # 检查紧随其后的短暂 B 孤岛
        if j < n and items[j].speaker and items[j].speaker != spk:
            island_spk = items[j].speaker
            k = j + 1
            while k < n and items[k].speaker == island_spk:
                k += 1
            # 孤岛后面必须紧跟回原说话人 spk
            if k < n and items[k].speaker == spk:
                prev_word = items[j - 1]
                island = items[j:k]
                next_word = items[k]
                island_chars = sum(len(w.text) for w in island)
                island_dur = island[-1].end - island[0].start
                gap_before = island[0].start - prev_word.end
                gap_after = next_word.start - island[-1].end
                sequential_no_overlap = gap_before >= -0.05 and gap_after >= -0.05
                tight_gaps = gap_before <= 0.40 and gap_after <= 0.40
                mid_sentence = (
                    not _ends_strong_punct(prev_word.text)
                    and not _ends_strong_punct(island[-1].text)
                )
                if (
                    sequential_no_overlap
                    and tight_gaps
                    and mid_sentence
                    and len(island) <= 4
                    and island_chars <= 12
                    and island_dur <= 1.8
                ):
                    for idx in range(j, k):
                        w = items[idx]
                        items[idx] = WordTiming(w.start, w.end, w.text, spk)
                    # 继续从 i 重新扫描以处理同一句内的多次短抖动
                    continue
        i = j
    return items


def _group_words(words: Sequence[WordTiming]) -> list[list[WordTiming]]:
    """把词流按说话人轨道 + 自适应停顿/节奏聚合成自然台词句。

    有 diarization 说话人标签时按说话人维护独立缓冲区: 两人同时讲话词流
    交错(A1, B1, A2, B2)时各归各轨, 不再因说话人交替把两句台词切碎成单词碎片;
    但若另一说话人在 A 结束之后、A 下一词开始之前纯顺序发言(无声学重叠),
    则先落盘 A 的前一段, 防止 A 跨越 B 合并成一条包裹 B 的假同时说话字幕。
    无说话人标签的词沿用单轨逻辑(兼容无 diarization provider)。
    """
    smoothed = _smooth_diarization_flickers(words)
    has_speakers = any(word.speaker for word in smoothed)
    if not has_speakers:
        groups: list[list[WordTiming]] = []
        current: list[WordTiming] = []
        for word in smoothed:
            current = _append_word_to_buffer(groups, current, word)
        if current:
            groups.append(current)
        return groups

    groups = []
    active: dict[str, list[WordTiming]] = {}
    # 记录在某说话人轨道尚未落盘期间, 其他说话人按顺序插进来的词时间窗 (start, end)。
    intervening: dict[str, list[tuple[float, float]]] = {}
    for word in smoothed:
        spk = word.speaker
        # 先把静默已久的非当前说话人缓冲区落盘, 保持顺序并避免跨很久合并。
        stale_keys = [
            key for key, buf in active.items()
            if key != spk and buf and (word.start - buf[-1].end) > LYRIC_GAP_BREAK_SECONDS + 0.5
        ]
        for key in stale_keys:
            groups.append(active.pop(key))
            intervening.pop(key, None)

        if spk:
            if spk not in active and "" in active:
                # 无标签词紧接着带标签词(同句前缀): 若时间接近则归入该说话人轨道。
                unnamed = active[""]
                if unnamed and (word.start - unnamed[-1].end) <= _adaptive_gap_limit(
                    unnamed, word, sum(len(item.text) for item in unnamed),
                ):
                    active[spk] = active.pop("")
                    intervening[spk] = intervening.pop("", [])
            buf = active.get(spk, [])
            # 顺序轮流防假重叠守卫: 若在 buf[-1] 结束后、当前 word 开始前, 有其他说话人
            # 完整地、无声学重叠地说了话(A 结束 -> B 发言结束 -> A 再开口), 先落盘 buf。
            spans = intervening.get(spk, [])
            if buf and spans:
                has_sequential_other = any(
                    o_start >= buf[-1].end - 0.05 and o_end <= word.start + 0.05
                    for o_start, o_end in spans
                )
                if has_sequential_other:
                    groups.append(buf)
                    buf = []
                intervening[spk] = []
            active[spk] = _append_word_to_buffer(groups, buf, word)
            # 通知其他活跃说话人轨道: 当前词可能位于它们的停顿空隙中。
            for other_key in active:
                if other_key != spk:
                    intervening.setdefault(other_key, []).append((word.start, word.end))
        else:
            # 无标签词: 若当前仅有一条活跃且时间邻近的轨道则挂入, 否则入 "" 轨道。
            target_key = ""
            if len(active) == 1:
                only_key, only_buf = next(iter(active.items()))
                if only_buf and (word.start - only_buf[-1].end) <= SOFT_GAP_BREAK_SECONDS:
                    target_key = only_key
            buf = active.get(target_key, [])
            active[target_key] = _append_word_to_buffer(groups, buf, word)

    for buf in active.values():
        if buf:
            groups.append(buf)
    groups.sort(key=lambda item: (item[0].start, item[-1].end))
    return groups


def _soft_split_index(group: list[WordTiming], total_length: int) -> int | None:
    """长度超限时优先在软标点处断句; 否则返回 None(整组作为一条)。"""
    if total_length < MAX_CUE_CHARS:
        return None
    half = total_length // 2
    best: int | None = None
    best_distance = total_length
    running = 0
    for index, word in enumerate(group[:-1]):
        running += len(word.text)
        if word.text[-1] in SOFT_PUNCT:
            distance = abs(running - half)
            if distance < best_distance:
                best, best_distance = index + 1, distance
    return best


def _normalized_text(value: Any) -> str:
    return "".join(ch for ch in str(value or "") if ch.isalnum())


def _segment_text_covered(segment_text: str, cues: list[dict[str, Any]], start: float, end: float) -> bool:
    """segment 文本是否已由附近的词级字幕覆盖(忽略时间长度差异)。

    provider 有时把相隔十几秒的两句合并成一个长 segment, 词级字幕其实
    已经覆盖了同样的文字; 只按时间重叠比例判断会把整段重复加进去。
    """
    if not segment_text:
        return False
    nearby = sorted(
        ((float(cue["start"]), _normalized_text(cue["text"])) for cue in cues
         if float(cue["end"]) >= start - 2.0 and float(cue["start"]) <= end + 2.0),
        key=lambda item: item[0],
    )
    cursor = 0
    covered = 0
    for _cue_start, text in nearby:
        if not text:
            continue
        index = segment_text.find(text, cursor)
        if index < 0:
            continue
        covered += len(text)
        cursor = index + len(text)
    return covered >= len(segment_text) * 0.7


def _segment_cue_parts(segment: SegmentTiming) -> list[tuple[float, float, str]]:
    """把 segment 转成可读时长的字幕片段; 超长段按文字量收敛。"""
    start, end = float(segment.start), float(segment.end)
    if end <= start:
        return []
    normalized = _normalized_text(segment.text)
    if not normalized:
        return []
    # provider 可能把相隔十几秒的两句并成 14-17 秒的长 segment;
    # 按文字量收敛到可读时长, 不长期压在画面上。
    if end - start > MAX_CUE_SECONDS * 1.5:
        end = start + max(MIN_CUE_SECONDS, min(MAX_CUE_SECONDS, len(normalized) / 3.0 + 0.5))
    else:
        end = min(end, start + MAX_CUE_SECONDS)
    parts = _split_long_text(segment.text)
    if len(parts) == 1:
        return [(start, end, parts[0])]
    total = sum(len(part) for part in parts) or 1
    result: list[tuple[float, float, str]] = []
    cursor = start
    for part in parts:
        share = max(0.4, (end - start) * len(part) / total)
        part_end = min(end, cursor + share)
        result.append((cursor, part_end, part))
        cursor = part_end
    return result


def _fill_segment_gaps(cues: list[dict[str, Any]], segments: Sequence[SegmentTiming]) -> list[dict[str, Any]]:
    """用 segment 补上词级时间戳未覆盖的区域, 已有词级台词不重复添加。"""
    filled = [dict(cue) for cue in cues]
    covered: list[tuple[float, float]] = [(float(cue["start"]), float(cue["end"])) for cue in cues]
    for segment in segments:
        start, end = float(segment.start), float(segment.end)
        duration = end - start
        if duration <= 0:
            continue
        segment_text = _normalized_text(segment.text)
        if not segment_text:
            continue
        overlap = sum(max(0.0, min(end, right) - max(start, left)) for left, right in covered)
        if overlap >= duration * 0.3:
            continue
        if _segment_text_covered(segment_text, filled, start, end):
            continue
        parts = _segment_cue_parts(segment)
        for part_start, part_end, text in parts:
            filled.append({"start": part_start, "end": part_end, "text": text})
        if parts:
            covered.append((start, max(part_end for _start, part_end, _text in parts)))
    filled.sort(key=lambda item: item["start"])
    return filled


def _groups_from_segments(segments: Sequence[SegmentTiming]) -> list[list[WordTiming]]:
    groups: list[list[WordTiming]] = []
    for segment in segments:
        for start, end, text in _segment_cue_parts(segment):
            groups.append([WordTiming(start, end, text)])
    return groups


def _split_long_text(text: str) -> list[str]:
    if len(text) <= MAX_CUE_CHARS * 2:
        return [text]
    parts = re.split(r"(?<=[。？！!?…])", text)
    chunks: list[str] = []
    buffer = ""
    for part in parts:
        if not part:
            continue
        if len(buffer) + len(part) > MAX_CUE_CHARS * 2 and buffer:
            chunks.append(buffer)
            buffer = part
        else:
            buffer += part
    if buffer:
        chunks.append(buffer)
    return chunks


# -------------------------------------------------------------------- finalize

def _finalize_groups(groups: list[list[WordTiming]]) -> list[dict[str, Any]]:
    cues: list[dict[str, Any]] = []
    for group in groups:
        if not group:
            continue
        text = ""
        for word in group:
            text = _join_tokens(text, word.text) if text else word.text
        text = text.strip()
        if not text:
            continue
        # 组内说话人唯一时才携带; 混入无标签词或多个标签时退化为无 speaker。
        speakers = {word.speaker for word in group if word.speaker}
        speaker = next(iter(speakers)) if len(speakers) == 1 else ""
        cues.append({
            "start": group[0].start,
            "end": max(group[-1].end, group[0].start + 0.2),
            "text": re.sub(r"\s+", " ", text),
            "speaker": speaker,
        })
    cues.sort(key=lambda item: item["start"])
    return cues


def _is_repeated_char_flood(text: str) -> bool:
    return is_repeated_char_text(text)


_FLOOD_GROUP_MIN = 3


def _collapse_repeated_char_flood(
    cues: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """把连续的单字符重复洪泛 cue 折叠成一条长 cue。

    叫声/歌声场景下 ASR 会逐 0.3-0.5s 连续产出同字符重复 cue(如 ああああ),
    几十条连发既刷屏又会把后续台词的展示窗口挤没。折叠为一条跨越整段
    时长的 cue, 文本取重复字符的短形式加省略号, 保留真实听感不伪造台词。
    """
    if not cues:
        return cues
    result: list[dict[str, Any]] = []
    group: list[dict[str, Any]] = []
    # 只折叠成片洪泛(连续 >= 3 条): 孤立的一两条重复字符 cue 可能是 segment
    # 级输入的真实长叫啸, 折叠反而吞掉时间线(与 legacy clamp 测试冲突)。
    for cue in cues:
        if _is_repeated_char_flood(str(cue.get("text") or "")):
            group.append(cue)
            continue
        if len(group) >= _FLOOD_GROUP_MIN:
            result.append(_merged_flood_cue(group))
        else:
            result.extend(group)
        group = []
        result.append(cue)
    if len(group) >= _FLOOD_GROUP_MIN:
        result.append(_merged_flood_cue(group))
    else:
        result.extend(group)
    # 折叠产生的新长 cue 与保留的真实台词之间做单调钳制, 不互相遮挡。
    # 不同说话人的真实同时说话不钳制(与 _post_process 同规)。
    for index in range(len(result) - 1):
        current, following = result[index], result[index + 1]
        if speakers_differ(str(current.get("speaker") or ""), str(following.get("speaker") or "")):
            continue
        if current["end"] > following["start"] - 0.02:
            clamped = round(following["start"] - 0.02, 3)
            current["end"] = clamped if clamped > current["start"] + 0.05 else round(following["start"], 3)
    return [cue for cue in result if cue["end"] > cue["start"] + 0.05]


def _merged_flood_cue(group: list[dict[str, Any]]) -> dict[str, Any]:
    first, last = group[0], group[-1]
    merged = dict(first)
    merged["end"] = round(float(last["end"]), 3)
    stripped = re.sub(r"[、，,。．？！?!…\s・~〜-]", "", str(first.get("text") or ""))
    top = max(set(stripped), key=stripped.count)
    merged["text"] = f"{top * 3}……"
    return merged


def _heal_slow_fragments(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """合并同说话人连续的慢语速/歌词碎片(如「諦」+「め」+「はしな」+「い。」)。"""
    if len(cues) < 2:
        return cues
    merged: list[dict[str, Any]] = [dict(cues[0])]
    for raw_cue in cues[1:]:
        cue = dict(raw_cue)
        prev = merged[-1]
        prev_text = str(prev.get("text") or "").strip()
        cur_text = str(cue.get("text") or "").strip()
        gap = float(cue["start"]) - float(prev["end"])
        same_stream = not speakers_differ(str(prev.get("speaker") or ""), str(cue.get("speaker") or ""))
        combined_text = _join_tokens(prev_text, cur_text)
        combined_duration = float(cue["end"]) - float(prev["start"])
        if (
            same_stream
            and -0.05 <= gap <= LYRIC_GAP_BREAK_SECONDS
            and _is_repeated_char_flood(prev_text) == _is_repeated_char_flood(cur_text)
            and not _is_repeated_char_flood(prev_text)
            and len(combined_text) <= MAX_CUE_CHARS
            and combined_duration <= MAX_SLOW_CUE_SECONDS + 0.5
            and _is_fragment_boundary(prev_text, cur_text)
        ):
            prev["end"] = max(float(prev["end"]), float(cue["end"]))
            prev["text"] = combined_text
            if not prev.get("speaker") and cue.get("speaker"):
                prev["speaker"] = cue["speaker"]
            continue
        merged.append(cue)
    return merged


def _merge_same_speaker_tight_cues(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """合并同一说话人(或无标签)时间紧贴的极短前导句(如「命令。」+「ニンフ。」、「はっ。」+「行ってくるね。」)。

    生产实证(d27a1a8f 363.94s / 2fe207cf 314.00s): 同一角色极短感叹词(0.05-0.18s)
    后立刻接下一句时, 若保留为两条独立 cue 并施加最小展示时长, 会导致同一角色的两句话
    同时出现在画面上。将起止间隔极短(<0.26s)且合并后可读的同说话人相邻 cue 合为一句,
    既符合字幕阅读习惯, 又从源头消除同角色重叠。
    """
    if len(cues) < 2:
        return cues
    merged: list[dict[str, Any]] = []
    for raw_cue in cues:
        cue = dict(raw_cue)
        cur_speaker = str(cue.get("speaker") or "")
        # 找到同一说话人轨道的上一条 cue(允许中间夹着另一说话人的同时台词)。
        prev_idx: int | None = None
        if cur_speaker:
            for idx in range(len(merged) - 1, -1, -1):
                if str(merged[idx].get("speaker") or "") == cur_speaker:
                    prev_idx = idx
                    break
        elif merged and not str(merged[-1].get("speaker") or ""):
            prev_idx = len(merged) - 1

        if prev_idx is not None:
            prev = merged[prev_idx]
            prev_text = str(prev.get("text") or "").strip()
            cur_text = str(cue.get("text") or "").strip()
            start_delta = float(cue["start"]) - float(prev["start"])
            combined_text = _join_tokens(prev_text, cur_text)
            combined_duration = max(float(prev["end"]), float(cue["end"])) - float(prev["start"])
            prev_duration = float(prev["end"]) - float(prev["start"])
            # 同一角色前一句极短(<=0.26s 即开说下一句, 且前句本身极短 <=0.26s / <=6字),
            # 且合并后不超长 -> 合为一条; 绝不把完整前句(如「新郎は、前へ。」)与紧随的短问句「え?」粘在一起。
            if (
                (start_delta < 0.26 or (prev_duration < 0.26 and float(cue["start"]) < float(prev["end"]) - 0.02))
                and prev_duration < 0.26
                and not _is_repeated_char_flood(prev_text)
                and not _is_repeated_char_flood(cur_text)
                and len(prev_text) <= 6
                and len(combined_text) <= MAX_CUE_CHARS
                and combined_duration <= MAX_CUE_SECONDS
            ):
                prev["end"] = max(float(prev["end"]), float(cue["end"]))
                prev["text"] = combined_text
                continue
        merged.append(cue)
    return merged


def _clamp_same_speaker_non_overlap(cues: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """严格保证同一说话人的任意两条字幕永不同时显示(即使中间夹有其他说话人)。"""
    last_by_speaker: dict[str, dict[str, Any]] = {}
    for cue in cues:
        spk = str(cue.get("speaker") or "")
        if not spk:
            continue
        prev = last_by_speaker.get(spk)
        if prev is not None and float(prev["end"]) > float(cue["start"]) - 0.02:
            target_end = round(float(cue["start"]) - 0.02, 3)
            if target_end > float(prev["start"]) + 0.05:
                prev["end"] = target_end
            else:
                # 极端情况下同说话人两条起点几乎重合: 将当前句起点轻微后推或把前句截到起点前, 绝不留重叠。
                prev["end"] = round(float(cue["start"]), 3)
        last_by_speaker[spk] = cue
    return [cue for cue in cues if float(cue["end"]) > float(cue["start"]) + 0.05]


def _expand_compressed_bursts(
    cues: list[dict[str, Any]],
    *,
    total_duration: float | None,
) -> list[dict[str, Any]]:
    """展开局部 ASR 对齐压缩毛刺(如生产 ep12 07:09: 25 字被压进 0.76s, 后方空余 2.2s)。

    当同一说话人的连续 1~6 条字幕被异常压缩(整体语速 > 16 字/秒或含极短压缩句)且后方
    存在空闲静默空间时, 按字数比例顺延展开至可读时长, 杜绝下游按 CPS 强行切出 0.15s
    闪烁残片或把词从中间劈断。绝不侵入下一条字幕的起点。
    """
    n = len(cues)
    if n == 0:
        return cues
    upper_limit = float(total_duration) if total_duration and total_duration > 0 else None
    i = 0
    while i < n:
        cue = cues[i]
        text = str(cue.get("text") or "").strip()
        dur = max(0.0, float(cue["end"]) - float(cue["start"]))
        # 仅在明显亚秒级 ASR 对齐压缩毛刺(时长 < 0.65s 且非超长整段 >= MAX_CUE_CHARS)时展开,
        # 保留正常长度(~1s)超长句交由下游 _split_by_cps 按阅读速度拆分。
        is_compressed = (
            dur < 0.65
            and len(text) < MAX_CUE_CHARS
            and ((len(text) >= 4 and dur < len(text) / 16.0) or dur <= 0.15)
        )
        if not is_compressed or _is_repeated_char_flood(text):
            i += 1
            continue
        spk = str(cue.get("speaker") or "")
        # 向前收集同说话人、紧邻(<= 0.15s)的突发块(最多 6 条):
        # 只要紧邻后继本身也偏紧, 或将其纳入可解锁后方空余时间窗供前句顺延, 一并纳入整体按字数重排。
        j = i + 1
        while j < n and (j - i) < 6:
            nxt = cues[j]
            nxt_spk = str(nxt.get("speaker") or "")
            if speakers_differ(spk, nxt_spk):
                break
            gap = float(nxt["start"]) - float(cues[j - 1]["end"])
            nxt_text = str(nxt.get("text") or "").strip()
            nxt_dur = max(0.0, float(nxt["end"]) - float(nxt["start"]))
            nxt_compressed = (len(nxt_text) >= 4 and nxt_dur < len(nxt_text) / 16.0) or nxt_dur <= 0.25
            # 紧邻后继(<=0.15s)即使自身刚好达到 0.4s, 若卡死在压缩句正后方且后面留有大段空白,
            # 一并轻推即可避免前句被卡死在 0.3s。
            next_after_gap = (
                float(cues[j + 1]["start"]) - float(nxt["end"])
                if j + 1 < n
                else 2.0
            )
            unlocks_headroom = gap <= 0.15 and nxt_dur <= 0.80 and next_after_gap >= 0.45
            if gap > 0.15 or (not nxt_compressed and not unlocks_headroom) or _is_repeated_char_flood(nxt_text):
                break
            j += 1
            if unlocks_headroom and not nxt_compressed:
                break

        burst = cues[i:j]
        burst_start = float(burst[0]["start"])
        burst_end = max(float(item["end"]) for item in burst)
        total_chars = sum(len(str(item.get("text") or "").strip()) for item in burst)
        # 理想可读总时长(~8.5 字/秒 + 每条小余量, 上限 5.5s)。
        desired_span = min(5.5, max(0.70 * len(burst), total_chars / 8.5 + 0.15 * len(burst)))
        next_start = float(cues[j]["start"]) - 0.04 if j < n else (burst_start + desired_span)
        if upper_limit is not None:
            next_start = min(next_start, upper_limit)
        target_end = min(next_start, burst_start + desired_span)
        if target_end > burst_end + 0.15 and target_end > burst_start + 0.35:
            gap_pad = 0.03
            usable = max(0.20, (target_end - burst_start) - gap_pad * (len(burst) - 1))
            weights = [max(3, len(str(item.get("text") or "").strip())) for item in burst]
            weight_sum = sum(weights) or 1
            cursor = burst_start
            for idx_b, item in enumerate(burst):
                share = usable * weights[idx_b] / weight_sum
                item_end = target_end if idx_b == len(burst) - 1 else min(target_end, cursor + share)
                item["start"] = round(cursor, 3)
                item["end"] = round(max(cursor + 0.12, item_end), 3)
                cursor = item["end"] + gap_pad
        i = j
    return cues


def _post_process(cues: list[dict[str, Any]], *, total_duration: float | None) -> list[dict[str, Any]]:
    # 过滤纯符号/纯标点噪音条(如生产 2fe207cf 的孤立 "-" 造成伪重叠与无效翻译)。
    cues = [
        cue for cue in cues
        if str(cue.get("text") or "").strip() and _HAS_MEANINGFUL_CHAR_RE.search(str(cue.get("text") or ""))
    ]
    cues = _merge_same_speaker_tight_cues(cues)
    cues = _expand_compressed_bursts(cues, total_duration=total_duration)
    raw_ends = [float(cue["end"]) for cue in cues]
    # 极短语气词: 保底时长。仅当原始声学时间已真实重叠(>= OVERLAP_MIN_SECONDS)时才允许
    # 跨说话人无封顶延长; 同说话人或顺序接话的极短语气词严格封顶在下一句起点之前,
    # 杜绝人工保底拉伸造出同角色双句同显或假同时说话分栏。
    for index, cue in enumerate(cues):
        cur_speaker = str(cue.get("speaker") or "")
        following = cues[index + 1] if index + 1 < len(cues) else None
        # 同说话人轨道上的下一句起点(可能跨过中间插入的另一说话人)。
        next_same_start: float | None = None
        if cur_speaker:
            for later in cues[index + 1 :]:
                if str(later.get("speaker") or "") == cur_speaker:
                    next_same_start = float(later["start"])
                    break
        cross_speaker = following is not None and speakers_differ(
            cur_speaker, str(following.get("speaker") or ""))
        # 只要第二人确实在前一人尚未说完时(>0.05s)就已开口, 即视为真实同时说话, 允许短词保底;
        # 若后续钳制阶段交集仍不足 OVERLAP_MIN_SECONDS(例如 0.1s 轻微毛刺), 则统一钳制为不重叠。
        true_raw_overlap = (
            cross_speaker
            and following is not None
            and raw_ends[index] > float(following["start"]) + 0.05
        )
        upper = total_duration if total_duration and total_duration > 0 else (float(cue["end"]) + 2.0)
        if true_raw_overlap:
            limit = upper
        elif following is not None:
            limit = min(upper, float(following["start"]) - 0.02)
        else:
            limit = upper
        if next_same_start is not None:
            limit = min(limit, next_same_start - 0.02)
        if float(cue["end"]) - float(cue["start"]) < MIN_CUE_SECONDS:
            stretched = min(float(cue["start"]) + MIN_CUE_SECONDS, limit)
            if stretched > float(cue["end"]):
                cue["end"] = round(stretched, 3)

    # 全局重叠钳制(检查所有时间可能交叠的后续 cue, 而不只检查相邻 index+1):
    # 只有「不同说话人 + 原始声学交集 >= OVERLAP_MIN_SECONDS」的真实同时说话才保留重叠;
    # 其余所有情况(同说话人、无说话人、跨说话人边界轻微毛刺 < 0.3s)一律严格钳制到对方起点前 0.02s,
    # 彻底杜绝「既未标记 overlap_id 又互相重叠」导致的字幕叠字。
    for index in range(len(cues)):
        current = cues[index]
        cur_speaker = str(current.get("speaker") or "")
        for other_idx in range(index + 1, len(cues)):
            following = cues[other_idx]
            if float(following["start"]) >= float(current["end"]):
                break
            if speakers_differ(cur_speaker, str(following.get("speaker") or "")):
                raw_overlap = raw_ends[index] > float(following["start"]) + 0.05
                cur_inter = min(float(current["end"]), float(following["end"])) - max(
                    float(current["start"]), float(following["start"])
                )
                if raw_overlap and cur_inter >= OVERLAP_MIN_SECONDS:
                    continue
            clamped_end = round(float(following["start"]) - 0.02, 3)
            if clamped_end < float(current["end"]):
                if clamped_end > float(current["start"]) + 0.05:
                    current["end"] = clamped_end
                else:
                    # 两条起点几乎相同且不允许重叠: 优先保住当前句最小可读时长并把后续句起点后移(若空间够),
                    # 否则截断到 following.start 保证严格不重叠。
                    if float(following["end"]) - (float(current["start"]) + 0.22) >= 0.15:
                        current["end"] = round(float(current["start"]) + 0.20, 3)
                        following["start"] = round(float(current["start"]) + 0.22, 3)
                    else:
                        current["end"] = round(float(following["start"]), 3)

    # 阅读速度: 超硬上限的二分(优先软标点, 其次最近间隙)。
    result: list[dict[str, Any]] = []
    for cue in cues:
        result.extend(_split_by_cps(cue, depth=0))
    # 总时长钳制 + 最终单调性 + 同说话人最终零重叠防线。
    duration_limit = total_duration if total_duration and total_duration > 0 else None
    for cue in result:
        if duration_limit is not None:
            cue["start"] = min(cue["start"], duration_limit)
            cue["end"] = min(cue["end"], duration_limit)
    result.sort(key=lambda item: (float(item["start"]), float(item["end"])))
    result = _clamp_same_speaker_non_overlap(result)
    return [cue for cue in result if float(cue["end"]) > float(cue["start"]) + 0.05]


def _mark_overlaps(cues: list[dict[str, Any]]) -> None:
    """真实同时说话(时间交集足够、说话人互异)的 cue 聚类标记同一 overlap_id。

    供翻译层携带上下文供 LLM 判定 layout, 渲染层据此分排(底部并排/堆叠、
    顶部)。0.3s 阈值滤掉保底时长扩展造成的人工邻接重叠; 无 speaker 数据
    的 cue 永不参与——所有既有无 diarization 输入零变化。
    """
    count = len(cues)
    parent = list(range(count))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for index in range(count):
        for other in range(index + 1, count):
            # cues 已按 start 排序: 一旦起点越过当前 cue 的终点即可停止。
            if float(cues[other]["start"]) >= float(cues[index]["end"]):
                break
            if not speakers_differ(str(cues[index].get("speaker") or ""),
                                   str(cues[other].get("speaker") or "")):
                continue
            intersection = min(float(cues[index]["end"]), float(cues[other]["end"])) \
                - max(float(cues[index]["start"]), float(cues[other]["start"]))
            if intersection < OVERLAP_MIN_SECONDS:
                continue
            root_index, root_other = find(index), find(other)
            if root_index != root_other:
                parent[root_other] = root_index
    cluster_sizes: dict[int, int] = {}
    for index in range(count):
        root = find(index)
        cluster_sizes[root] = cluster_sizes.get(root, 0) + 1
    assigned: dict[int, str] = {}
    for index in range(count):
        root = find(index)
        if cluster_sizes[root] < 2:
            continue
        if root not in assigned:
            assigned[root] = f"ov{len(assigned) + 1:03d}"
        cues[index]["overlap_id"] = assigned[root]


def _split_by_cps(cue: Mapping[str, Any], *, depth: int) -> list[dict[str, Any]]:
    text = str(cue["text"])
    duration = float(cue["end"]) - float(cue["start"])
    if depth >= MAX_SPLIT_DEPTH or duration <= 0 or len(text) <= 4:
        return [dict(cue)]
    cps = len(text) / duration
    if cps <= CPS_HARD_LIMIT or len(text) < 12:
        return [dict(cue)]
    # 优先软标点, 其次空格, 最后正中。
    cut = _best_cut(text)
    if cut is None or cut <= 2 or cut >= len(text) - 2:
        return [dict(cue)]
    ratio = cut / len(text)
    midpoint = float(cue["start"]) + duration * ratio
    # 保留 speaker 等附加键: 二分不改变说话人归属。
    left = {**cue, "start": cue["start"], "end": round(midpoint - 0.02, 3), "text": text[:cut].strip()}
    right = {**cue, "start": round(midpoint + 0.02, 3), "end": cue["end"], "text": text[cut:].strip()}
    # 避免把短时间压缩条切成极速闪烁残片(如 0.15s 一闪而过); 超长句(>= MAX_CUE_CHARS)仍允许按标点拆分。
    min_child = 0.12 if len(text) >= MAX_CUE_CHARS else 0.35
    if (
        left["end"] <= left["start"]
        or right["end"] <= right["start"]
        or (float(left["end"]) - float(left["start"])) < min_child
        or (float(right["end"]) - float(right["start"])) < min_child
    ):
        return [dict(cue)]
    return _split_by_cps(left, depth=depth + 1) + _split_by_cps(right, depth=depth + 1)


_NO_LEAD_AFTER_CUT = frozenset("ーっッ。？！!?、，,；;：:」』）】")


def _best_cut(text: str) -> int | None:
    half = len(text) // 2
    # 1. 最高优先: 强句末标点(。?!…), 保证不把完整句子从词中劈断。
    strong: list[tuple[int, int]] = []
    soft: list[tuple[int, int]] = []
    for index, char in enumerate(text[2:-2], start=2):
        cut_pos = index + 1
        if cut_pos < len(text) and text[cut_pos] in _NO_LEAD_AFTER_CUT:
            continue
        if char in STRONG_PUNCT:
            strong.append((abs(cut_pos - half), cut_pos))
        elif char in SOFT_PUNCT or char == " ":
            soft.append((abs(cut_pos - half), cut_pos))
    if strong:
        strong.sort()
        return strong[0][1]
    if soft:
        soft.sort()
        return soft[0][1]
    # 无标点时从正中附近避开长音符/促音/标点。
    for delta in range(0, max(1, len(text) // 4)):
        for cand in (half + delta, half - delta):
            if 2 < cand < len(text) - 2 and text[cand] not in _NO_LEAD_AFTER_CUT:
                return cand
    return half

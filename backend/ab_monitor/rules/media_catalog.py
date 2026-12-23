from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from typing import Any

MEDIA_ID_OFFSET = 1_000_000_000
FRANCHISE_CANDIDATE_MIN_CHARS = 5


SCAN_PROVIDER_HINTS = "scan_provider_hints"


def effective_provider_hints(metadata: object) -> dict[str, Any]:
    """Resolve current scan evidence underneath explicit and legacy values."""
    if not isinstance(metadata, dict):
        return {}
    discovered = metadata.get(SCAN_PROVIDER_HINTS)
    pins = metadata.get("provider_hints")
    hints = dict(discovered) if isinstance(discovered, dict) else {}
    if isinstance(pins, dict):
        if "tmdb_id" in pins and hints.get("tmdb_id") != pins["tmdb_id"]:
            hints.pop("tmdb_media_type", None)
        hints.update(pins)
    return hints


def normalize_title(value: str) -> str:
    # RSS/种子/网盘来源会把撇号等写成 HTML 实体 (Heaven&#39;s); 不先解码会
    # 归一化成 heaven39s, 正确标题是 heavens, 刮削必不中。
    text = unicodedata.normalize("NFKC", html.unescape(str(value or ""))).lower()
    text = re.sub(r"\b(?:season|s)\s*0*\d{1,2}\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"第\s*[0-9一二三四五六七八九十两]+\s*[季期]", " ", text)
    text = re.sub(r"\((?:19|20)\d{2}\)", " ", text)
    return re.sub(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", "", text)

def franchise_pair_key(left: str, right: str) -> str:
    """Stable cache key for a franchise decision between two normalized titles."""
    ordered = sorted({str(left or ""), str(right or "")})
    return hashlib.sha256(json.dumps(ordered, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]

def common_prefix_length(left: str, right: str) -> int:
    shared = 0
    limit = min(len(left), len(right))
    while shared < limit and left[shared] == right[shared]:
        shared += 1
    return shared

def _readable_franchise_title(prefix: str, member_titles: list[str]) -> str:
    """Turn a raw common prefix into a readable franchise name.

    "凉宫春日的" (prefix of 忧郁/忧郁2009/消失) must display as 凉宫春日,
    not as a phrase that reads cut off mid-sentence.
    """
    trimmed = prefix.rstrip("的之与和・·×－-〜～:：―—及或!")
    if len(trimmed) >= 2:
        return trimmed
    shortest = min(member_titles, key=len) if member_titles else prefix
    return shortest or prefix

def repair_dangling_year_paren(value: str) -> str:
    """Close a truncated "(2010" style year suffix left by older scrapes."""
    return re.sub(r"\s*[(（]\s*((?:19|20)\d{2})\s*$", r" (\1)", str(value or "").rstrip())

def legacy_series_digest(name: str) -> str:
    """Mirror ab_bangumi_monitor.installment_identity's key formula so media
    items can share a series key with subscription items of the same franchise."""
    normalized = re.sub(r"\s+", "", str(name or "").lower().replace("：", ":").replace("　", " "))
    return hashlib.sha256(normalized.encode("utf-8", "ignore")).hexdigest()[:20]

def franchise_folder_name(relative_path: str) -> str:
    """Top-level folder of a media item with season/year/subtitle markers
    removed, e.g. "约会大作战 第二季/Season 1" -> "约会大作战",
    "无职转生(副标题)/Season 3" -> "无职转生"."""
    segment = str(relative_path or "").strip().strip("/")
    if not segment or segment == ".":
        return ""
    name = segment.split("/", 1)[0].strip()
    name = re.sub(r"第\s*[0-9一二三四五六七八九十两〇零]{1,3}\s*[季期]", " ", name)
    name = re.sub(r"\b(?:season\s*0*\d{1,2}|s0*\d{1,2}|\d{1,2}(?:st|nd|rd|th)\s+season)\b", " ", name, flags=re.IGNORECASE)
    # 同一部作品的目录名变体不是作品身份: 年份后缀 "(2026)"、全文标记
    # "【…】"(年份/集数/字幕组/来源)、全角波浪号副标题与 "剧场版/电影" 版本
    # 词都剥掉, franchise 归一化后同一番剧的不同文件夹才会落到同一个
    # series digest(生产实测: 恶魔高校四季四个文件夹名、无职转生副标题、
    # (2026) 年份变体都曾因此一剧多卡)。
    name = re.sub(r"[(（]\s*(?:19|20)\d{2}\s*[)）]", " ", name)
    name = re.sub(r"[【\[][^】\]]*[】\]]", " ", name)
    name = re.sub(r"[~〜～][^~〜～]*[~〜～]", " ", name)
    name = re.sub(r"^\s*(?:剧场版|総集篇|总集篇)\s+", " ", name)
    name = re.sub(r"\s+(?:剧场版|电影)$", " ", name)
    if len(name) >= 5:
        name = re.sub(r"电影$", " ", name)
    return re.sub(r"\s+", " ", name).strip(" \t\r\n-_:：·")


def bounded_edit_distance(left: str, right: str, limit: int = 1) -> int:
    """Levenshtein distance with an early exit once it exceeds ``limit``."""
    if abs(len(left) - len(right)) > limit:
        return limit + 1
    previous = list(range(len(right) + 1))
    for row_index, left_char in enumerate(left, start=1):
        current = [row_index]
        best = row_index
        for column_index, right_char in enumerate(right, start=1):
            substitute = previous[column_index - 1] + (left_char != right_char)
            current.append(min(current[-1] + 1, previous[column_index] + 1, substitute))
            best = min(best, current[-1])
        if best > limit:
            return limit + 1
        previous = current
    return previous[-1]


def title_variants_same_series(left: str, right: str) -> bool:
    """Deterministic same-franchise test for two normalized group titles.

    覆盖两类不需要 LLM 裁决的情形(生产实例):
    - 子串变体: 较长标题剥掉 "剧场版/电影" 前缀后以较短标题开头, 且余下
      部分是 CJK 副标题("约会大作战" vs "剧场版 约会大作战 万由里裁决")。
      余段含拉丁词的拒绝(LoveLive! vs LoveLive! Sunshine!! 是不同作品线)。
    - 近形变体: 公共前缀 ≥6 且编辑距离 ≤1("欢迎来到实力至上主义教室" vs
      "欢迎来到实力至上主义的教室" 只差一个"的")。
    """
    a, b = sorted({str(left or ""), str(right or "")}, key=len)
    if not a or not b or a == b:
        return False
    b_stripped = re.sub(r"^(?:剧场版|劇場版|电影|movie)\s*", "", b, flags=re.IGNORECASE)
    if len(a) >= 4 and b_stripped.startswith(a):
        remainder = b_stripped[len(a):]
        if remainder and not re.search(r"[A-Za-z]", remainder):
            return True
    return (
        common_prefix_length(a, b) >= 6
        and abs(len(a) - len(b)) <= 1
        and bounded_edit_distance(a, b, 1) <= 1
    )


def franchise_candidate_title_pair(left: str, right: str) -> bool:
    """Obvious base + sequel/subtitle pair worth a series-review decision.

    The 5-char common-prefix candidate threshold misses short CJK franchises
    such as 天降之物 / 天降之物f. This only proposes a review pair; the
    LLM/user still confirms, so Latin-only variants like LoveLive! /
    LoveLive! Sunshine!! stay separate.
    """
    shorter, longer = sorted({str(left or ""), str(right or "")}, key=len)
    if len(shorter) < 4 or not longer.startswith(shorter):
        return False
    remainder = longer[len(shorter):].strip(" \t\r\n:：·・-—_")
    if not remainder:
        return False
    if re.fullmatch(r"[A-Za-z0-9ⅠⅡⅢⅣⅤ]{1,3}", remainder):
        return True
    return bool(re.search(r"[\u4e00-\u9fff]", remainder)) and not re.search(r"[A-Za-z]", remainder)


SERIES_RELATION_LABELS = frozenset({"续集", "前传", "剧场版", "番外篇", "总集篇", "衍生"})


def series_relation_matches(row: dict[str, object]) -> bool:
    """Bangumi relation that is explicit same-franchise evidence for anime."""
    try:
        kind = int(str(row.get("type") or 0))
    except (TypeError, ValueError):
        return False
    return kind == 2 and str(row.get("relation") or "").strip() in SERIES_RELATION_LABELS


# 假名→罗马音小表: 发行组目录用罗马音名([VCB-Studio] Nisekoi II), bangumi
# 官方名是假名(ニセコイ:)。相似度直接比较两边永远 0 分; 转写后即可精确对上。
_KATAKANA_ROMAJI: dict[str, str] = {
    "ア": "a", "イ": "i", "ウ": "u", "エ": "e", "オ": "o",
    "カ": "ka", "キ": "ki", "ク": "ku", "ケ": "ke", "コ": "ko",
    "サ": "sa", "シ": "shi", "ス": "su", "セ": "se", "ソ": "so",
    "タ": "ta", "チ": "chi", "ツ": "tsu", "テ": "te", "ト": "to",
    "ナ": "na", "ニ": "ni", "ヌ": "nu", "ネ": "ne", "ノ": "no",
    "ハ": "ha", "ヒ": "hi", "フ": "fu", "ヘ": "he", "ホ": "ho",
    "マ": "ma", "ミ": "mi", "ム": "mu", "メ": "me", "モ": "mo",
    "ヤ": "ya", "ユ": "yu", "ヨ": "yo", "ラ": "ra", "リ": "ri",
    "ル": "ru", "レ": "re", "ロ": "ro", "ワ": "wa", "ヲ": "wo", "ン": "n",
    "ガ": "ga", "ギ": "gi", "グ": "gu", "ゲ": "ge", "ゴ": "go",
    "ザ": "za", "ジ": "ji", "ズ": "zu", "ゼ": "ze", "ゾ": "zo",
    "ダ": "da", "ヂ": "di", "ヅ": "du", "デ": "de", "ド": "do",
    "バ": "ba", "ビ": "bi", "ブ": "bu", "ベ": "be", "ボ": "bo",
    "パ": "pa", "ピ": "pi", "プ": "pu", "ペ": "pe", "ポ": "po",
    "ヴ": "vu",
    "ァ": "a", "ィ": "i", "ゥ": "u", "ェ": "e", "ォ": "o",
    "ャ": "ya", "ュ": "yu", "ョ": "yo",
}
_KATAKANA_DIGRAPHS: tuple[tuple[str, str], ...] = (
    ("キャ", "kya"), ("キュ", "kyu"), ("キョ", "kyo"),
    ("シャ", "sha"), ("シュ", "shu"), ("ショ", "sho"),
    ("チャ", "cha"), ("チュ", "chu"), ("チョ", "cho"),
    ("ニャ", "nya"), ("ニュ", "nyu"), ("ニョ", "nyo"),
    ("ヒャ", "hya"), ("ヒュ", "hyu"), ("ヒョ", "hyo"),
    ("ミャ", "mya"), ("ミュ", "myu"), ("ミョ", "myo"),
    ("リャ", "rya"), ("リュ", "ryu"), ("リョ", "ryo"),
    ("ギャ", "gya"), ("ギュ", "gyu"), ("ギョ", "gyo"),
    ("ジャ", "ja"), ("ジュ", "ju"), ("ジョ", "jo"),
    ("ビャ", "bya"), ("ビュ", "byu"), ("ビョ", "byo"),
    ("ピャ", "pya"), ("ピュ", "pyu"), ("ピョ", "pyo"),
    ("ファ", "fa"), ("フィ", "fi"), ("フェ", "fe"), ("フォ", "fo"),
    ("ティ", "ti"), ("ディ", "di"), "デュdyu",
) if False else (
    ("キャ", "kya"), ("キュ", "kyu"), ("キョ", "kyo"),
    ("シャ", "sha"), ("シュ", "shu"), ("ショ", "sho"),
    ("チャ", "cha"), ("チュ", "chu"), ("チョ", "cho"),
    ("ニャ", "nya"), ("ニュ", "nyu"), ("ニョ", "nyo"),
    ("ヒャ", "hya"), ("ヒュ", "hyu"), ("ヒョ", "hyo"),
    ("ミャ", "mya"), ("ミュ", "myu"), ("ミョ", "myo"),
    ("リャ", "rya"), ("リュ", "ryu"), ("リョ", "ryo"),
    ("ギャ", "gya"), ("ギュ", "gyu"), ("ギョ", "gyo"),
    ("ジャ", "ja"), ("ジュ", "ju"), ("ジョ", "jo"),
    ("ビャ", "bya"), ("ビュ", "byu"), ("ビョ", "byo"),
    ("ピャ", "pya"), ("ピュ", "pyu"), ("ピョ", "pyo"),
    ("ファ", "fa"), ("フィ", "fi"), ("フェ", "fe"), ("フォ", "fo"),
    ("ティ", "ti"), ("ディ", "di"), ("デュ", "dyu"),
)


def _katakana_to_romaji(text: str) -> str:
    source = "".join(
        chr(ord(char) + 0x60) if "ぁ" <= char <= "ゖ" else char
        for char in unicodedata.normalize("NFKC", text)
    )
    pieces: list[str] = []
    index = 0
    while index < len(source):
        pair = source[index : index + 2]
        matched = next((sound for kana, sound in _KATAKANA_DIGRAPHS if pair == kana), None)
        if matched:
            pieces.append(matched)
            index += 2
            continue
        char = source[index]
        if char == "ッ" and index + 1 < len(source):
            # 促音: 双写下一个音的首个辅音(ペット -> petto)。
            nxt = source[index + 1 : index + 3]
            next_sound = next(
                (sound for kana, sound in _KATAKANA_DIGRAPHS if nxt.startswith(kana)), None,
            ) or _KATAKANA_ROMAJI.get(source[index + 1], "")
            if next_sound:
                pieces.append(next_sound[0])
            index += 1
        elif char == "ー" and pieces:
            pieces[-1] = pieces[-1] + pieces[-1][-1]
        elif "ァ" <= char <= "ヶ":
            pieces.append(_KATAKANA_ROMAJI.get(char, char))
        else:
            pieces.append(char)
        index += 1
    return "".join(pieces)


def romaji_normalized_form(value: str) -> str:
    """Normalized title with kana transliterated to romaji ("" when no kana)."""
    text = str(value or "")
    if not re.search(r"[\u3040-\u30ff]", text):
        return ""
    return normalize_title(_katakana_to_romaji(text))

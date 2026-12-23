"""Folder/title identity rules for media scanning and scrape matching.

Extracted from services.media_library (2026-10-16) so the scanner keeps its
file-size budget; the service module re-exports every symbol it needs for
backward compatibility with existing importers and tests.
"""
from __future__ import annotations

import html
import re
import unicodedata
from pathlib import Path
from typing import Any

from .combined_video import combined_span
from .episodes import (
    TITLED_EPISODE_FIELD,
    annotated_pair,
    extract_rss_episode_span,
    extract_special_episode_number,
    is_technical_episode_candidate,
    normalize_episode_text,
)
from .media_catalog import normalize_title
from .release_titles import language_field, strip_language_fields

_MOVIE_SHORTHAND_PATTERN = re.compile(
    r"(?<=\S)[\s._#:\-\[\]【】(（]*(?<![a-z0-9])m0*[1-9]\d{0,2}(?![a-z0-9])",
    re.IGNORECASE,
)
_MOVIE_ORDINAL_PREFIX = re.compile(
    r"(?i)(?:剧场版|劇場版|电影版?|電影版?|(?<![a-z0-9])(?:the[ ._-]+)?movie(?![a-z])|(?<![a-z0-9])m)"
    r"[\s._#:\-\[\]【】(（]*(?:第\s*)?$"
)

# 真人影视标题特征: 这类目录在 bangumi 是 type 6(实拍)条目, 默认的
# type 2(动画)过滤永远搜不到(生产: 我推的孩子电视剧版/高木同学真人版
# 常年 review)。
REAL_PERSON_TITLE_PATTERN = re.compile(r"真人版|真人剧集|真人电影|电视剧版|電視劇版|电影版|実写|实写", re.IGNORECASE)


def chinese_ordinal_number(value: str) -> int | None:
    raw = unicodedata.normalize("NFKC", str(value or "")).strip()
    if raw.isdigit():
        return int(raw)
    if raw.casefold() in {"f", "forte"}:
        return 2
    digits = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9}
    if raw == "十":
        return 10
    if "十" in raw:
        left, right = raw.split("十", 1)
        if left and left not in digits:
            return None
        if right and right not in digits:
            return None
        return (digits.get(left, 1) * 10) + digits.get(right, 0)
    if len(raw) == 1 and raw in digits:
        return digits[raw]
    return None


_MIXED_TV = re.compile(
    r"(?:^|[\s\[(【-])TV(?:\s*[+&＋]\s*(?:SPs?|SPECIALS?|OVA|OAD|特别篇|特別篇))+(?=$|[\s\])】\[(【])", re.I,
)


PERFORMANCE_MARKER = re.compile(r"concert|演唱会|演唱會|音乐会|音樂會|演奏会|コンサート", re.I)


def performance_date(filename: str) -> str:
    if PERFORMANCE_MARKER.search(filename):
        date = re.search(r"(?<!\d)((?:19|20)\d{2})[-.](\d\d)[-.](\d\d)(?!\d)", filename)
        if date:
            return "-".join(date.groups())
    return ""


def mixed_tv_pack(value: str) -> bool:
    return bool(_MIXED_TV.search(value))


def clean_media_folder_title(value: str) -> str:
    # 下载器/RSS 的 HTML 实体会原样进目录名 (Heaven&#39;s); 先解码再清洗。
    text = unicodedata.normalize("NFKC", html.unescape(str(value or ""))).strip()
    text = _MIXED_TV.sub(" ", text).strip(" -")
    tag = r"(?:(?:TV|ONA|OVA|OAD|SP|SPECIAL|MOVIE)(?![A-Za-z])|剧场版|劇場版|特别篇|特別篇|总集篇|總集篇|総集編)"
    text = re.sub(rf"^\s*[\[【(]\s*{tag}\s*[\]】)]\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(rf"^\s*{tag}\s*[:：·._-]*\s*", "", text, flags=re.IGNORECASE)
    # 网盘搬运/转存资源常带来源标签 "[搬运]"/"[转载]"; 它不是作品名。
    text = re.sub(
        r"^\s*[\[【(]\s*(?:搬运|搬運|转载|轉載|转贴|轉貼)\s*[\]】)]\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"^\s*[\[【][^\]】]{0,80}(?:raws?|sub|house|team|group|字幕|压制|壓制)[^\]】]{0,80}[\]】]\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # Release folders often place the language in its own final tag.  Strip it
    # before the technical tag so names such as
    # ``[Airota][Title][BDRip 1080p AVC AAC][CHT]`` can be reduced in layers.
    text = strip_language_fields(text)
    technical_marker = (
        r"(?:BD|WEB[- ]?DL|WEBRIP|HEVC|AVC|H26[45]|10BIT|OPUS|AAC|"
        r"\d{3,4}[PX]|\d{3,4}\s*[X×]\s*\d{3,4})"
    )
    technical_group = re.compile(
        rf"\s*(?:[\[【][^\[\]【】]{{0,120}}{technical_marker}[^\[\]【】]{{0,120}}[\]】]"
        rf"|\([^()]{{0,120}}{technical_marker}[^()]{{0,120}}\))\s*$",
        re.IGNORECASE,
    )
    had_technical_group = bool(technical_group.search(text))
    while technical_group.search(text):
        text = strip_language_fields(technical_group.sub("", text))
    # 目录名/标题被截断时尾部技术标签可能没有闭合括号 (生产:
    # "Heaven's Lost Property Final Eternal My Master [BDRip").
    # 从最后一个未闭合的 "[技术词" 起整段剥掉, 否则搜索词会带上 "[BDRip".
    truncated_technical = re.compile(
        r"\s*[\[【(]\s*(?:BD|BDRip|BluRay|WEB[- ]?DL|WEBRip|HEVC|AVC|H\.?26[45]|"
        r"x26[45]|REMUX|\d{3,4}\s*[pP×x]|4K|UHD|AAC|FLAC|OPUS|10BIT)[^\]】)]*$",
        re.IGNORECASE,
    )
    # A truncated final field can include a source name before its codec/resolution.
    text = re.sub(rf"\s*[\[【][^\[\]【】]{{0,80}}{technical_marker}[^\[\]【】]*$", "", text, flags=re.I)
    text = truncated_technical.sub("", text)
    # A bare release-group prefix is unambiguous when paired with a stripped
    # technical suffix, including suffixes containing Sub(Cht,Chs,Jap).
    if had_technical_group:
        text = re.sub(r"^\s*\[[A-Za-z0-9][A-Za-z0-9&+_. -]{0,47}\]\s+(?=\S)", "", text)
    # Generic ASCII release-group names are safe to remove when followed by a
    # second bracketed segment containing the actual title.  This covers group
    # names such as Airota without maintaining a brittle allow-list.
    text = re.sub(
        r"^\s*[\[【][A-Za-z0-9][A-Za-z0-9&+_. -]{0,47}[\]】]\s*(?=[\[【])",
        "",
        text,
    )
    # 兜底: 开头仍是一个成对的 [组名/格式] 标签、且剥掉后剩下的是不含任何
    # 方括号的纯标题时, 剥掉它。上面各规则依赖技术后缀或第二个括号段才剥
    # 组名, 而网盘取回的目录常是 "[VCB-Studio] Title" 这种裸前缀(生产实锤:
    # 残留成 "VCB-Studio] Title", 刮削搜索 0 命中)。要求剩余不含括号, 是
    # 避免把 "[组名][真标题][集数]" 里剥错层(那类多层标签仍交给原有规则)。
    stripped_tag = re.sub(r"^\s*\[[^\[\]]{1,80}\]\s*", "", text, count=1)
    if stripped_tag != text and stripped_tag.strip() and "[" not in stripped_tag and "]" not in stripped_tag:
        text = stripped_tag
    # 抓流工具(TinyMediaManager 等)把来源 ID 写进花括号标签 "{tmdbid-61407}",
    # 质量标签写进 "[4K]"; 两者都不是标题的一部分, 残留会直接打空刮削搜索
    # (生产实锤: 电器街的漫画店标题带 "{tmdbid-61407} [4K" 搜不到)。
    text = re.sub(r"\s*\{[^{}]{1,60}\}\s*", " ", text)
    text = re.sub(r"\s*[\[【]\s*(?:(?:4|8)K|UHD|HDR|REMASTERED?)\s*[\]】]\s*$", "", text, flags=re.IGNORECASE)
    # 尾部年份标签 "[2025]"/"(2024)" 常是合集打包年份而非作品年份, 剥掉
    # 让标题回到纯名(年份本身仍由 parse_folder_identity 从原始名提取)。
    text = re.sub(r"\s*[\[【(（]\s*(?:19|20)\d{2}\s*[\]】)）]\s*$", "", text)
    # 前导年份 "(2015)标题"/"2014.标题": 年份既污染搜索词也被当成副标题。
    text = re.sub(r"^[（(]\s*(?:19|20)\d{2}\s*[)）]\s*", "", text)
    text = re.sub(r"^(?:19|20)\d{2}[.。\s_-]+(?=[^\d])", "", text)
    # 无括号的技术尾巴: "标题 - 1080p BluRay REMUX AVC FLAC 2.0" 这类目录名
    # 把整段发行信息挂在破折号后(生产实锤: 甘城光辉游乐园 第 0 季 - 1080p…)。
    # 要求破折号后出现强技术词(分辨率/碟片/编码), 避免误吃带破折号的副标题。
    text = re.sub(
        r"\s+[-–—]\s+\S*(?:\d{3,4}\s*[pP×x]|BluRay|BDRip|BDMV|WEB-?DL|WEBRip|REMUX|x26[45]|H\.?26[45]|HEVC)\b.*$",
        "",
        text,
        flags=re.IGNORECASE,
    )
    # 合集标记: "标题:全系列" 只是打包说明, 不是作品名。
    text = re.sub(r"\s*[：:]\s*全系列\s*$", "", text)
    text = re.sub(r"\s+全(?:系列|集)\s*$", "", text)
    # 集数标记的「第」前缀必须随后缀一起剥掉, 否则 "作品 第12话END" 会残留
    # 孤儿「第」(生产标题 "作品 第" 同样降低刮削命中)。"24集全" 的「全」
    # 跟在集数后, 与 END/FIN 同位处理。
    text = re.sub(r"\s*(?:第\s*)?(?:全\s*)?\d{1,4}(?:\.\d+)?\s*(?:话|話|集)\s*(?:END|FIN|完|全)?\s*$", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*[\[【(]\s*(?:第\s*)?(?:全\s*)?\d{1,4}\s*(?:话|話|集)\s*[\]】)]\s*$", "", text, flags=re.IGNORECASE)
    # 兜底: 清洗后仍是多层括号残渣(常见于发行组整包目录 [组名][标题][集数]
    # [规格]…被部分剥层), 取内容 CJK 最多的括号段当标题(出包王女Darkness
    # DBD 整包 → "出包王女Darkness")。
    if "[" in text or "【" in text:
        segments = re.findall(r"[\[【]([^\]】]{1,80})[\]】]", text)
        cjk_segments = [
            segment for segment in segments
            if not language_field(segment) and len(re.findall(r"[\u3040-\u30ff\u3400-\u9fff]", segment)) >= 2
        ]
        if cjk_segments:
            text = cjk_segments[0]
    # 音乐会/演唱会类现场活动的描述词不是作品名的一部分(凉宫春日Concert
    # 音乐会 → 凉宫春日Concert), 否则搜索直接空结果。
    text = re.sub(r"\s+(?:音乐会|演唱會|演唱会|演奏会|Live版?)\s*$", "", text, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", text).strip(" ._-[]【】")


def _folder_provider_tag_hints(name: str) -> dict[str, Any]:
    """Extract provider IDs from curly release tags like ``{tmdbid-61407}``.

    抓流工具写在目录名里的来源 ID 与 NFO 提示同等可信, 且比标题搜索更准。
    """
    text = str(name or "")
    hints: dict[str, Any] = {}
    bangumi = re.search(r"\{\s*bangumi(?:tv)?(?:id)?\s*[-:：]?\s*(\d{2,9})\s*\}", text, re.IGNORECASE)
    tmdb = re.search(r"\{\s*tmdb(?:id)?\s*[-:：]?\s*(\d{1,10})\s*\}", text, re.IGNORECASE)
    imdb = re.search(r"\{\s*imdb(?:id)?\s*[-:：]?\s*(tt\d{5,12})\s*\}", text, re.IGNORECASE)
    if bangumi:
        hints["bangumi_subject_id"] = int(bangumi.group(1))
    if tmdb:
        hints["tmdb_id"] = int(tmdb.group(1))
    if imdb:
        hints["imdb_id"] = imdb.group(1).lower()
    return hints


# 文件名里的续作季号证据: "Title 3 S01E12"(季号在标题与集数标记之间)与
# "Title S3 - 13"(裸 S 季号后跟集数)。要求强分隔, 避开 "S01E12" 集数
# 标记本身与分辨率数字。
_FILENAME_SEASON_PATTERNS = (
    re.compile(r"(?<=[A-Za-z!！?？])\s+([1-9])\s+S\s*0*\d{1,2}\s*E\d", re.IGNORECASE),
    re.compile(r"(?<![A-Za-z0-9])S\s*0*([1-9]\d?)\s*[-–]\s*\d", re.IGNORECASE),
    re.compile(r"\b([1-9]\d?)(?:st|nd|rd|th)\s+(?:-\s*)?\d{2,3}(?:v\d+)?(?=\W|$)", re.I),
)


def _filename_season_evidence(filenames: list[str]) -> int | None:
    """Unanimous sequel season number hidden in file names, if any."""
    votes: set[int] = set()
    for name in filenames:
        stem = Path(name).stem
        found: int | None = None
        for pattern in _FILENAME_SEASON_PATTERNS:
            match = pattern.search(stem)
            if match:
                found = int(match.group(1))
                break
        if found is None:
            return None
        votes.add(found)
    if len(votes) == 1:
        value = votes.pop()
        return value if value > 1 else None
    return None


def _refine_item_identity(identity: dict[str, Any], filenames: list[str]) -> dict[str, Any]:
    """Post-itemization corrections based on the item's actual file names.

    - 单文件、文件名无集数标记的 tv 条目按剧场版处理: 整部剧场版通常一个
      视频文件且名字不带 第N话/EP 标记, 而连载动画首集文件几乎总带集号。
    - 合集目录名写的季号可能是错的: 文件名里全体一致的续作季号
      ("…wo! 3 S01E12"/"…S3 - 13")与目录季号冲突时采信文件名。
    """
    refined = dict(identity)
    if len(filenames) == 1 and language_field(str(identity.get("title") or "")):
        stem = Path(filenames[0]).stem
        if not is_credit_release(filenames[0]) and not is_extra_release(filenames[0], allow_numbered_specials=True):
            recovered = parse_folder_identity(stem)
            if recovered["title"] and not language_field(recovered["title"]):
                refined.update(recovered)
    if str(refined.get("installment_kind") or "tv") == "tv":
        non_extras = [
            name for name in filenames
            if not is_credit_release(name) and not is_extra_release(name, allow_numbered_specials=True)
        ]
        if len(non_extras) == 1:
            episode, _, kind = parse_media_episode(non_extras[0], int(refined.get("season") or 1))
            # 单个 NCOP/NCED 文件夹不是剧场版: credit/extra 文件已被过滤, 不触发
            # 单正片无集数→电影的推断; 但 1 正片 + PV/CM/Menu 特典的剧场版目录应识别为 movie。
            non_feature = re.search(
                r"(?i)全集|合集|全套|(?<![a-z0-9])(?:OVA|OAD|SP|TV|collection|batch)(?![a-z])"
                r"|[【\[]\d{1,4}[】\]]", non_extras[0],
            )
            if episode is None and kind != "sp" and not combined_span(non_extras[0]) and not non_feature:
                refined["installment_kind"] = "movie"
    if str(refined.get("installment_kind") or "tv") == "tv":
        evidence = _filename_season_evidence(filenames)
        if evidence is not None:
            refined["season"] = evidence
            # A package index can follow an ordinal in the actual series name.
            title = str(refined.get("title") or "")
            base = re.sub(rf"\s+{evidence}(?:st|nd|rd|th)$", "", title, flags=re.I)
            if base and base != title:
                refined.update(title=base, normalized_title=normalize_title(base))
    return refined


_FRANCHISE_TAIL_MARKERS = re.compile(
    r"\s*(?:f|II|III|IV|2nd|Second|Final|Forte|Ⅲ|The\s+Movie|劇場版|剧场版|OVA|OAD|SP|TV|－?時計.*|～[^～]*|〜[^〜]*)$",
    re.IGNORECASE,
)
_FRANCHISE_HEAD_MARKERS = re.compile(r"^\s*(?:Gekijouban|劇場版|剧场版)\s+", re.IGNORECASE)


def strip_franchise_markers(official_name: str) -> str:
    """官方条目名剥续作/剧场版标记取 franchise 基名(别名阶梯用)。

    「そらのおとしものf」→「そらのおとしもの」; 尾部带副标题的剧场版名
    (時計じかけの哀女神 等)剥不出基名则原样返回空串由调用方跳过。
    """
    text = str(official_name or "").strip()
    text = _FRANCHISE_HEAD_MARKERS.sub("", text)
    stripped = _FRANCHISE_TAIL_MARKERS.sub("", text).strip()
    return stripped if stripped and stripped != text else ""


# BD credit/menu/preview tracks are not episodes; keep them out of numbering.
_NON_EPISODE_FILE_TOKENS = re.compile(
    r"[\[【]\s*(?:menu|menus|pv|ncop|nced|ncop&nced|op|ed|logo|logos|credits?|creditless|spot|cm|preview|trailer|promo|kineto)\s*[\]】]",
    re.IGNORECASE,
)


def parse_folder_identity(name: str) -> dict[str, Any]:
    raw = str(name or "").strip()
    year_match = re.search(r"(?<!\d)((?:19|20)\d{2})(?![\dpx×])", raw, re.IGNORECASE)
    year = int(year_match.group(1)) if year_match else None
    lower = raw.lower()
    kind = "tv"
    if (
        re.search(r"(?<![a-z])movie(?![a-z])", lower)
        or any(token in lower for token in ("剧场版", "劇場版", "电影", "電影", "真人电影"))
        or _MOVIE_SHORTHAND_PATTERN.search(raw)
    ):
        kind = "movie"
    elif mixed_tv_pack(raw):
        kind = "tv"
    elif re.search(r"(?<![A-Za-z0-9])(?:ONA|OVA|OAD)(?![A-Za-z0-9])", raw, re.I) or re.search(r"[【\[]\s*(?:ONA|OVA|OAD)\s*[】\]]", raw, re.I):
        kind = "ova"
    elif any(token in lower for token in ("新编集", "新編集", "re-edit", "reedit")):
        kind = "reedit"
    elif any(token in lower for token in ("总集篇", "總集篇", "総集編", "recap", "compilation")):
        kind = "recap"
    elif _SP_KIND_MARKER.search(raw) or any(
        token in raw for token in ("特别篇", "特別篇", "番外篇")
    ):
        # 目录尾缀/独立 SP、特别篇是独立特别篇, 不能当 TV 正片刮削;
        # 发布标签里的 "01-25TV全集+SP" 不是条目类型证据。
        kind = "sp"
    season = 1
    # 拉丁/全角罗马数字续作序号(Nisekoi II / 无职转生Ⅱ)是正式季号写法,
    # 与 installments.season_identity_from_title 保持一致。
    roman = re.search(
        r"(?<![A-Za-z0-9])(Ⅱ|Ⅲ|Ⅳ|Ⅵ|Ⅶ|Ⅷ|Ⅸ|Ⅺ|Ⅻ|II|III|IV|VI|VII|VIII|IX|XI|XII)(?=\s*(?:[\[【(]|$))",
        raw,
        re.IGNORECASE,
    )
    if roman:
        season = {
            "II": 2, "III": 3, "IV": 4, "VI": 6, "VII": 7, "VIII": 8,
            "IX": 9, "XI": 11, "XII": 12,
            "Ⅱ": 2, "Ⅲ": 3, "Ⅳ": 4, "Ⅵ": 6, "Ⅶ": 7, "Ⅷ": 8, "Ⅸ": 9, "Ⅺ": 11, "Ⅻ": 12,
        }[roman.group(1).upper()]
    season_patterns: list[str] = [
        r"第\s*([0-9一二三四五六七八九十两〇零]{1,3})\s*[季期]", r"\bseason\s*0*(\d{1,2})\b",
        r"\bs0*(\d{1,2})\b", r"\b(\d{1,2})(?:st|nd|rd|th)\s+season\b",
    ]
    if kind != "movie":
        # 空格+1~2位数字结尾是拉丁标题的续作季号惯例(To LOVE-Ru 1 /
        # Motto To LOVE-Ru 2 / To LOVE-Ru Darkness 3), 四位数字(年份)不认;
        # 剧场版尾缀数字(如「作品 剧场版 29」)是电影部序号, 不是季号。
        season_patterns.append(r"(?<![-–—])\s(\d{1,2})$")
    # 「f」= Forte(二期)官方缩写(そらのおとしものf)。
    season_patterns.append(r"(?<![A-Za-z0-9])([fF])$")
    for pattern in season_patterns:
        match = re.search(pattern, raw, re.IGNORECASE)
        if match:
            raw_value = match.group(1)
            # 「f」= Forte(二期)不是数字, 必须显式映射; chinese_ordinal_number 返回 None。
            parsed = 2 if str(raw_value).strip().lower() == "f" else chinese_ordinal_number(raw_value)
            if parsed is not None:
                season = max(1, parsed)
                break
    cleaned = clean_media_folder_title(raw)
    if kind == "movie" and len(re.findall(r"[\[【][^\]】]+[\]】]", raw)) >= 2 and cleaned:
        from .movie_release import movie as is_movie_release
        from .movie_release import movie_folder

        if not is_movie_release(cleaned):
            cleaned = movie_folder(raw, cleaned)
    title = cleaned or raw
    title = re.sub(r"\(?(?<!\d)(?:19|20)\d{2}(?![\dpx×])\)?", " ", title, flags=re.IGNORECASE)
    title = re.sub(r"第\s*[0-9一二三四五六七八九十两〇零]{1,3}\s*[季期]", " ", title)
    title = re.sub(r"\b(?:season\s*0*\d{1,2}|s0*\d{1,2}|\d{1,2}(?:st|nd|rd|th)\s+season)\b", " ", title, flags=re.IGNORECASE)
    if kind != "movie":
        # 尾缀续作季号(To LOVE-Ru 1)已进 season, 从搜索标题里剥掉; 剧场版保留部序号。
        title = re.sub(r"(\S{3,})\s+\d{1,2}$", r"\1", title)
    title = re.sub(r"\s+", " ", title).strip(" ._-[]()") or raw
    return {"title": title, "normalized_title": normalize_title(title), "year": year, "season": season, "installment_kind": kind}


_CREDIT_RELEASE_PATTERN = re.compile(
    r"(?:^|[\[【\s._-])(?:NC(?:OP|ED)+|NON[- ]?CREDIT(?:\s+(?:OP|ED))?|CREDITLESS)"
    r"\s*0*\d{0,3}(?:v\d+)?(?=[\]】\s._-]|$)"
    r"|(?:^|[\[【\s._-])(?:OP|ED)\s*0*\d{1,3}(?:v\d+)?(?=[\]】\s._-]|$)"
    r"|^(?:OP|ED)$"
    r"|[\[【]\s*(?:OP|ED)\s*[\]】]",
    re.IGNORECASE,
)


def is_credit_release(filename: str) -> bool:
    """True for creditless OP/ED/NCOP/NCED clips; they are extras, not episodes."""
    return bool(_CREDIT_RELEASE_PATTERN.search(Path(str(filename or "")).stem))


# 非剧集映像: credit(OP/ED/NC) + 菜单/CM/PV/预告/特典等。播放候选和单集条目
# 识别都必须跳过这些文件——BD 合集里 1080p 的 NCED 曾按分辨率排在 1072p 正片
# 前面, 点开第 N 集实际播的是片尾(生产 2026-10-28 天降之物)。
_EXTRA_RELEASE_PATTERN = re.compile(
    r"(?:^|[\[【\s._-])(?:NC(?:OP|ED)+|NON[- ]?CREDIT(?:\s+(?:OP|ED))?|CREDITLESS)\s*0*\d{0,3}(?:v\d+)?(?=[\]】\s._-]|$)"
    r"|(?:^|[\[【\s._-])(?:OP|ED)\s*0*\d{1,3}(?:v\d+)?(?=[\]】\s._-]|$)"
    r"|^(?:OP|ED)$"
    r"|[\[【]\s*(?:OP|ED)\s*[\]】]"
    r"|(?:^|[\[【\s._-])(?:CM|(?:BD|DVD)?MENUS?|VOICE[ ._-]?SAMPLES?|映像特典|特典映像|TOKUTEN|BONUS[ ._-]+FEATURES?|声优样本|語音樣本|预告片|予告編|菜单画面|PV|SPOT|PREVIEW|TRAILER|PROMO|LOGO|LOGOS|CREDITS?(?!\s*ver(?:sion)?\b)|KINETO)"
    r"(?:[\s._-]*(?:VOL[\s._-]?\d+|\d{1,4}(?:_\d{1,4})?(?:v\d+)?))?(?=[\]】\s._-]|$)",
    re.IGNORECASE,
)
_NUMBERED_SPECIAL_PATTERN = re.compile(
    r"(?:^|[\[【\s._-])(?:SP|SPECIAL)[\s._-]*0*\d{1,4}(?=[\]】\s._-]|$)",
    re.IGNORECASE,
)


def is_extra_release(filename: str, *, allow_numbered_specials: bool = False) -> bool:
    """Recognize bonus clips; explicitly selected SP releases can be episodes."""
    stem = Path(str(filename or "")).stem
    stem = stem.translate(str.maketrans("()（）", "[][]"))
    return bool(_EXTRA_RELEASE_PATTERN.search(stem) or (
        not allow_numbered_specials and _NUMBERED_SPECIAL_PATTERN.search(stem)
    ))


# 画面文字翻译(hardsub)产物文件名标记。播放候选排序把它排为该集默认源,
# 原片保留为第二候选(不重命名、不删除); 删除翻译文件即完成回退。
HARDSUB_VIDEO_MARKER = "[aniplayer硬翻]"


def is_hardsub_video(filename: str) -> bool:
    return HARDSUB_VIDEO_MARKER in Path(str(filename or "")).name


def is_hardsub_staging(filename: str) -> bool:
    """Recognize partial files left by older hardsub publishers."""
    name = Path(filename).name
    return name.startswith(HARDSUB_VIDEO_MARKER) and name.rstrip(" ").endswith(".mkv.part.mkv")


def _parse_numeric_or_chinese_episode(raw: str) -> float | None:
    try:
        return float(raw)
    except ValueError:
        parsed = chinese_ordinal_number(raw)
        return float(parsed) if parsed is not None else None


def parse_media_episode(filename: str, inherited_season: int = 1) -> tuple[float | None, int, str]:
    stem = normalize_episode_text(Path(filename).stem)
    # OP/ED/NC/Menu/PV/CM 等非剧集映像既不是正片, 也不是带序号的特别篇:
    # 文件仍归入 sp(episode=None) 保留记录, 不会进入剧集/特别篇列表, 也不会触发
    # 单文件无集号→movie 的误判。
    if is_credit_release(filename):
        return None, inherited_season, "sp"
    if _NON_EPISODE_FILE_TOKENS.search(stem) or is_extra_release(filename, allow_numbered_specials=True):
        return None, inherited_season, "sp"
    # Season 0 (S00Exx) is the universal media-server convention for specials.
    season_zero = re.search(r"\bS00E0*(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?\b", stem, re.IGNORECASE)
    if season_zero:
        number = float(season_zero.group(1))
        return (number if 0 < number <= 999 else None), inherited_season, "sp"
    # Explicit TVSP combined with SxxEyy (e.g. "Show TVSP S01E01.mp4").
    tvsp_se = re.search(
        r"(?:^|[^A-Za-z0-9])TVSP(?=$|[^A-Za-z0-9]).*?\bS0*(\d{1,2})E0*(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?\b",
        stem,
        re.IGNORECASE,
    )
    if tvsp_se:
        number = float(tvsp_se.group(2))
        parsed_season = int(tvsp_se.group(1)) or inherited_season
        return (number if 0 < number <= 999 else None), parsed_season, "sp"
    if (special := extract_special_episode_number(stem)) is not None:
        return float(special), inherited_season, "sp"
    if re.search(r"第\s*[零〇]\s*[集话話]", stem):
        return 0.0, inherited_season, "tv"
    if pair := annotated_pair(stem):
        return float(pair[1]), inherited_season, "tv"
    for season_episode in re.finditer(r"\bS0*([1-9]\d?)E(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?\b", stem, re.IGNORECASE):
        value = float(season_episode.group(2))
        parsed_season = int(season_episode.group(1))
        if value <= 0:
            return 0.0, parsed_season, "tv"
        if value <= 999:
            return value, parsed_season, "tv"
    # Bare filename containing only an episode number (e.g. "01.mp4", "05.5.mp4").
    bare = re.fullmatch(r"(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?", stem.strip(), re.IGNORECASE)
    if bare:
        value = float(bare.group(1))
        if value == 0:
            return 0.0, inherited_season, "tv"
        if value not in {480, 720, 1080, 2160} and value <= 500:
            return value, inherited_season, "tv"
    patterns = (
        (r"\b(?:EPISODE|EP|E)[ ._-]*(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?\b", True),
        (r"第\s*([0-9一二两三四五六七八九十]{1,3}(?:\.\d{1,2})?)\s*[话話集]", True),
        (r"(?:^|[^\dA-Za-z.])-\s*(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?(?=\s*(?:\[|【|\(|$))", False),
        (r"[\[【(]\s*(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?(?:\s*\([^)]*\))?\s*(?:END|FIN(?:AL)?|完(?:结)?)?\s*[\]】)]", False),
        # Space-separated episode right before release brackets/end (e.g.
        # "[搬运] Show 05.5 [1080p].mp4" or "Show 07 [1080p].mkv"): require
        # >=2 digits, a decimal, or an explicit release suffix so bare sequel
        # numerals like "Show 2 [1080p]" are not mistaken for episode 2.
        (r"(?<![\dA-Za-z.])((?:\d{2,3}(?:\.\d{1,2})?|\d{1,3}\.\d{1,2}))(?:v\d+)?(?=\s*(?:END|FIN(?:AL)?|完(?:结)?|GB|BIG5|CHS|CHT|JPSC|JPTC)?\s*(?:[\[【(]|$))", False),
        (r"(?<![\dA-Za-z.])(\d{1,3}(?:\.\d{1,2})?)(?:v\d+)?(?=\s*(?:END|FIN(?:AL)?|完(?:结)?|GB|BIG5|CHS|CHT|JPSC|JPTC)(?:\b|[^\w]))", False),
    )
    for index, (pattern, explicit) in enumerate((*patterns, (TITLED_EPISODE_FIELD, False))):
        for match in re.finditer(pattern, stem, re.IGNORECASE):
            raw = match.group(1)
            parsed_value = _parse_numeric_or_chinese_episode(raw)
            if parsed_value is None:
                continue
            if parsed_value == 0:
                if explicit or (index in (2, 3) and len(raw) <= 2):
                    return 0.0, inherited_season, "tv"
                continue
            if raw[0].isdigit() and not explicit and _MOVIE_ORDINAL_PREFIX.search(stem[: match.start(1)]):
                continue
            if raw[0].isdigit() and is_technical_episode_candidate(
                stem, match.start(1), match.end(1), parsed_value, explicit_marker=explicit
            ):
                continue
            if parsed_value <= 500 or explicit:
                return parsed_value, inherited_season, "tv"
    return None, inherited_season, "tv"


_SEASON_DIRECTORY_PATTERN = re.compile(
    r"(?:Season|S)\s*0*(\d{1,2})(?:\s*[（(]\s*((?:19|20)\d{2})\s*[)）])?$",
    re.IGNORECASE,
)
_CHINESE_SEASON_DIRECTORY_PATTERN = re.compile(
    r"第\s*([0-9一二三四五六七八九十两〇零]{1,3})\s*[季期集]$"
)
# 独立 SP 标记: 行首/分隔符后的 SP 且其后是结尾或分隔符, 或整段 [SP]。
_SP_KIND_MARKER = re.compile(
    r"(?:^|[\s\-_~～])(?:SP|SPECIAL)(?:\s*$|[\s\-_~～])|^[\[【(]\s*(?:SP|SPECIAL)\s*[\]】)]",
    re.IGNORECASE,
)

# 番剧合集下常见的"衍生短片/四格/小剧场"目录: 名字是类型不是作品名,
# 条目标题应取父目录、类型记为特别篇挂在同一张系列卡上。
_GENERIC_SUBWORK_DIRECTORY_PREFIXES = (
    "四格漫", "短篇动画", "短篇集", "小剧场", "剧中剧", "番外篇", "mini",
)


def directory_installment_identity(name: str) -> dict[str, Any] | None:
    raw = str(name or "").strip()
    season = _SEASON_DIRECTORY_PATTERN.fullmatch(raw)
    if season and int(season.group(1)) == 0:
        return {"season": 1, "installment_kind": "sp"}
    if season:
        identity: dict[str, Any] = {"season": max(1, int(season.group(1))), "installment_kind": "tv"}
        if season.group(2):
            identity["year"] = int(season.group(2))
        return identity
    chinese_season = _CHINESE_SEASON_DIRECTORY_PATTERN.fullmatch(raw)
    if chinese_season:
        parsed = chinese_ordinal_number(chinese_season.group(1))
        if parsed is not None:
            # 「第四集」目录是多季合集里常见的「第四季」笔误(生产: 租借女友
            # 第四集 12 文件 = 完整 S4), 与「第N季」同等对待。
            return {"season": max(1, parsed), "installment_kind": "tv"}
    lowered = raw.casefold()
    exact_labels = {
        "movie": {"movie", "movies", "the movie", "剧场版", "劇場版", "电影"},
        "ova": {"ova", "oad"},
        "sp": {"sp", "special", "specials", "特别篇", "特別篇", "sps"},
        "reedit": {"re-edit", "reedit", "新编集", "新編集"},
        "recap": {"recap", "compilation", "总集篇", "總集篇", "総集編"},
    }
    qualified = re.fullmatch(r"(.+?)\s+season\s+([1-9]\d?)", lowered)
    label = qualified.group(1) if qualified else lowered
    kind = next((value for value, labels in exact_labels.items() if label in labels), None)
    if kind and qualified:
        return {"season": int(qualified.group(2)), "installment_kind": kind}
    if kind is None and lowered.startswith(_GENERIC_SUBWORK_DIRECTORY_PREFIXES):
        kind = "sp"
        # 「小剧场 第二季」这类衍生子系列仍带季号, 不能一律折成 season 1。
        trailing = re.search(
            r"第\s*([0-9一二三四五六七八九十两〇零]{1,3})\s*[季期]"
            r"|(?:season|s)\s*0*(\d{1,2})(?=\s*$)",
            raw,
            re.IGNORECASE,
        )
        if trailing:
            parsed = (
                chinese_ordinal_number(trailing.group(1))
                if trailing.group(1)
                else int(trailing.group(2))
            )
            if parsed is not None:
                return {"season": max(1, parsed), "installment_kind": kind}
    if kind:
        return {"season": 1, "installment_kind": kind}
    return None


# 衍生短片/特典子目录里的文件不是正片: 归入特别篇, 避免同名集号覆盖正片。
_SPINOFF_SUBDIR = re.compile(
    r"(?:^|/)(?:迷你动画|短篇动画|短篇集|小剧场|剧中剧|四格漫?|break ?time|puchi|"
    r"specials?|sps?|bonus|特典|映像特典)(?:/|$)",
    re.IGNORECASE,
)


def is_spinoff_subdir(relative_dir: str) -> bool:
    return bool(relative_dir and _SPINOFF_SUBDIR.search(relative_dir.replace("\\", "/")))


def classify_scanned_media_episode(
    filename: str,
    relative_dir: str,
    installment_kind: str,
    inherited_season: int,
) -> tuple[float | None, int, str]:
    """Derive persisted (episode, season, episode_kind) for a scanned media file."""
    episode, season, episode_kind = parse_media_episode(filename, inherited_season)
    if is_credit_release(filename) or is_extra_release(filename, allow_numbered_specials=True):
        return None, season, "sp"
    if is_spinoff_subdir(relative_dir) and episode_kind == "tv":
        return episode, season, "sp"
    if episode_kind == "tv" and installment_kind != "movie" and (span := combined_span(filename)):
        return float(span[0]), season, episode_kind
    if str(installment_kind or "tv") in {"movie", "ova", "sp", "recap"}:
        stem = Path(filename).stem.strip()
        is_range_stem = bool(
            extract_rss_episode_span(stem)
            or re.fullmatch(r"\d{1,3}\s*[-_~～–—至到]\s*\d{1,3}", stem)
        )
        if episode is None and not is_range_stem:
            episode = 1.0
        if episode_kind != "tv" or episode == 1.0:
            episode_kind = "sp"
    return episode, season, episode_kind

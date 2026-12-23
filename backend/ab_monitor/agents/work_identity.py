"""Extract work constraints and match catalog candidates across localized titles."""

from __future__ import annotations

import re
from typing import Any

from .presentation import _clean_text
from .season_markers import non_tv, season_numbers, without_season


def _normalized(value: Any) -> str:
    return re.sub(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", "", str(value or "").lower())


def _search_terms(query: str) -> list[str]:
    compact = _clean_text(query, 400)
    explicit_title, _season = _explicit_work_constraint(compact)
    quoted = [item.strip() for item in re.findall(r"[《「『\"]([^》」』\"]{2,80})[》」』\"]", compact)]
    # Parenthetical aliases often carry the original/romaji title, e.g.
    # 《游戏3人娘》(Asobi Asobase / あそびあそばせ); they identify the work far
    # better than the localized title, so surface them as first-class terms.
    aliases: list[str] = []
    for bracket in re.findall(r"[（(]([^)（）]{2,120})[)）]", compact):
        for piece in re.split(r"[/／|,，]", bracket):
            piece = piece.strip()
            if 2 <= len(piece) <= 80 and not re.fullmatch(
                r"(?:19|20)\d{2}\s*年?|第?[0-9一二三四五六七八九十两]+季?", piece
            ):
                aliases.append(piece)
    pieces = re.split(r"[,，。；;、]|(?:想看|找一部|推荐|不要|排除|类似|关于)", compact)
    terms = quoted + aliases + [piece.strip() for piece in pieces if 2 <= len(piece.strip()) <= 80]
    result: list[str] = []
    for value in [explicit_title, *terms, compact]:
        value = value.strip()
        if value and value not in result:
            result.append(value)
    return result[:6]


NOT_IN_LIBRARY_TOKENS = (
    "本地没有",
    "没有在本地",
    "不在本地",
    "本地未收录",
    "本地以外",
    "不在片库",
    "不要片库",
    "片库以外",
    "没在片库",
    "不在我的片库",
    "没收藏",
    "没添加过",
    "片库里没有",
    "片库没有",
    "没入库",
    "未入库",
)
_NOT_IN_LIBRARY_PATTERN = re.compile(
    r"(?:不要|排除|除去|去掉|跳过|没有|不在|没在|未)[^，,。；;\s]{0,8}片库|片库[^，,。；;\s]{0,6}(?:已有|有的|除外|之外)"
)


def _score_text(terms: list[str], *values: Any) -> float:
    haystack = _normalized(" ".join(_clean_text(value, 2000) for value in values if value))
    if not haystack:
        return 0.0
    best = 0.0
    for term in terms:
        needle = _normalized(term)
        if not needle:
            continue
        if needle in haystack:
            best = max(best, 1.0 if haystack.startswith(needle) else 0.88)
            continue
        if len(needle) > 20:
            # Sentence-length terms are conversational context, not titles;
            # character overlap against summaries produced persistent noise
            # candidates (e.g. domestic cartoons matching 恋爱喜剧 requests).
            continue
        chars = set(needle)
        if chars:
            best = max(best, min(0.72, len(chars & set(haystack)) / len(chars) * 0.72))
    return best


def _parse_min_rating(query: str) -> float | None:
    """Extract an explicit rating floor from phrasing like 评分不要太低."""
    text = _clean_text(query, 2_000)
    explicit = re.search(r"(\d(?:\.\d+)?)\s*分(?:以上|之上|起步)|不低于\s*(\d(?:\.\d+)?)\s*分", text)
    if explicit:
        value = float(explicit.group(1) or explicit.group(2))
    elif re.search(r"评分(?:不要|别|不太)?太?低|评分别太低", text):
        value = 6.5
    elif re.search(r"(?:评分|口碑)(?:很|超|比较)?高|高分|口碑好|评价好", text):
        value = 7.5
    else:
        return None
    return max(4.0, min(9.5, value))


def _all_seasons_requested(query: str) -> bool:
    return bool(re.search(r"(?:全部|所有)?全?季度|(?:全部|所有|全)季(?:都|也)?", query, re.I))


def _unquoted_work_title(query: str) -> str:
    """Extract a title only from strong season/download wording.

    Broad recommendation prompts must not become strict title constraints.  A
    request for all seasons or an explicit numbered season is sufficiently
    unambiguous to support the natural one-line download flow.
    """
    marker = re.search(
        r"(?:的\s*)?(?:(?:全部|所有)?全?季度|(?:全部|所有|全)季(?:都|也)?|"
        r"第\s*[零〇一二两三四五六七八九十\d]{1,3}\s*[季期])",
        query,
        re.I,
    )
    if not marker:
        return ""
    title = query[: marker.start()]
    title = re.sub(
        r"^(?:请(?:你)?|麻烦你)?\s*(?:帮我)?\s*(?:我想要|我想看|我要|想要|想看|给我|"
        r"查找|搜索|找到|找|下载|追番)?\s*",
        "",
        title,
        flags=re.I,
    )
    title = re.sub(r"(?:的|[，,。！!？?])+$", "", title.strip())
    title = _clean_text(title, 120)
    return title if 2 <= len(title) <= 120 else ""


def _explicit_work_constraint(query: str) -> tuple[str, int | None]:
    """Return a strict title/season only when the user clearly names a work."""
    title_match = re.search(r"[《「『]([^》」』]{2,120})[》」』]", query)
    title = _clean_text(title_match.group(1), 120) if title_match else _unquoted_work_title(query)
    if not title:
        return "", None
    numbers = season_numbers(query)
    return title, (next(iter(numbers)) or None) if len(numbers) == 1 else None


# 口味参照与资源定位的措辞差异决定路由: 带书名号的请求未必是在找那一部,
# 更常见的是拿它当口味种子(如"喜欢《日常》《City》, 想找氛围相近的")。
# 这类请求必须走自主检索循环, 否则会退化成关键词排名并推荐种子本身。
# 只有表达"与该作的关系"的措辞才改变路由, 单纯的偏好词(好看/治愈)不影响。
_SEED_RELATION_MARKERS = re.compile(
    r"(类似|相似|相近|氛围|气质|同类型|同款|同风格|风格像|口味|喜欢|看过|补过|追过|安利)"
)
_FRANCHISE_SEASON_MARKER = re.compile(r"(第\s*[一二两三四五六七八九十\d]+\s*季|全部季|全季度)")


def _quoted_work_titles(query: str) -> list[str]:
    """All explicitly quoted titles; a similarity request may name several seeds."""
    titles: list[str] = []
    for match in re.finditer(r"[《「『]([^》」』]{2,120})[》」』]", query):
        title = _clean_text(match.group(1), 120)
        if title and title not in titles:
            titles.append(title)
    return titles[:4]


def _locates_explicit_work(query: str, season: int | None) -> bool:
    """True when a named work is the download target, not a taste reference.

    Season/all-seasons wording always means locate; wording that relates the
    named work to a desired vibe (类似/喜欢/氛围) means the autonomous loop;
    without either signal the historical exact-match behaviour is preserved.
    """
    if season is not None or _FRANCHISE_SEASON_MARKER.search(query):
        return True
    return not _SEED_RELATION_MARKERS.search(query)


def _candidate_season(*values: Any) -> int | None:
    seasons = season_numbers(*(_clean_text(value, 240) for value in values if value))
    return (next(iter(seasons)) or None) if len(seasons) == 1 else None


def _variant_title_close(candidate: str, wanted: str) -> bool:
    """Tolerate CJK variant/translation drift between user title and result title.

    同一作品跨来源的标题常有异体字或译名差(拉/菈、全半角已被 _normalized 处理)。
    判定: 规整后共享 >=2 字符前缀且长度接近, 视为同一作品的宽松匹配;
    只在显式点名找片时使用, 避免把无关候选放进精确管线。
    """
    if len(wanted) < 3 or len(candidate) < 3:
        return False
    shared = 0
    while shared < min(len(candidate), len(wanted)) and candidate[shared] == wanted[shared]:
        shared += 1
    return shared >= 2 and abs(len(candidate) - len(wanted)) <= 2


def _title_matches(candidate_titles: list[str], wanted: str) -> bool:
    value = _normalized(wanted)
    if not value:
        return False
    return any(
        title == value or title.startswith(value) or _variant_title_close(title, value)
        for title in candidate_titles
        if title
    )


def _explicit_work_aliases(query: str) -> list[str]:
    """Quoted work title plus romanized/original aliases in adjacent parentheses.

    《游戏3人娘》(Asobi Asobase / あそびあそばせ) 这类写法里, 括号别名往往比
    中文译名更接近检索结果的标题, 显式匹配必须把它们一并当作合法目标。
    """
    primary, _season = _explicit_work_constraint(query)
    if not primary:
        return []
    aliases = [primary]
    for match in re.finditer(r"[（(]([^（）()]{3,80})[）)]", query):
        for part in re.split(r"[/、|]", match.group(1)):
            part = _clean_text(part, 80)
            if len(part) >= 3 and part not in aliases:
                aliases.append(part)
    return aliases


def _year_in_bounds(year: Any, bound: int, *, lower: bool) -> bool:
    """年份区间判定: 年份未知视为通过(不因元数据缺失误杀已核验候选)。"""
    if not year:
        return True
    try:
        return int(year) >= bound if lower else int(year) <= bound
    except (TypeError, ValueError):
        return True


def _base_work_title(value: str) -> str:
    """Title with season markers removed, for matching library/qB entries.

    本地订阅条目与 qB 任务名常不带季号: AB 把第二季录成带冒号的「伪恋:」
    (全角冒号结尾), 任务名只有「伪恋」。与「伪恋 第二季」这类显式请求匹配
    时, 必须先剥掉季号再比对基础名, 否则会把已订阅/已在下载的作品误判为
    不在片库。
    """
    return without_season(_clean_text(value, 120))


def _matches_explicit_work(item: dict[str, Any], title: str, season: int | None) -> bool:
    wanted = _normalized(title)
    titles = [_normalized(item.get("title")), _normalized(item.get("original_title"))]
    base = _normalized(_base_work_title(title))
    base_match = bool(
        base and base != wanted and len(base) >= 2 and any(t == base or t.startswith(base) for t in titles if t)
    )
    if wanted and not _title_matches(titles, wanted) and not base_match:
        # 标题整体不中时, 再试剥离季号后的基础名: 本地条目/任务名常不带
        # 「第二季」这类后缀(AB 把续作录成带冒号的形式)。
        return False
    if season is None:
        return True
    raw = [_clean_text(item.get(key), 240) for key in ("title", "original_title")]
    if any(non_tv(value) for value in raw):
        return False
    markers = season_numbers(*raw)
    if markers:
        return markers == {season}
    # Unnumbered subscriptions may have a trailing separator. Require the
    # actual work name, rather than a longer side story that shares its prefix.
    return bool(base and base in titles)


def _main_series_season(item: dict[str, Any], title: str) -> int | None:
    """Return one unambiguous TV installment, including an unnumbered original."""
    raw = [_clean_text(item.get(key), 240) for key in ("title", "original_title")]
    if any(non_tv(value) for value in raw):
        return None
    wanted = _normalized(title)
    titles = [_normalized(value) for value in raw]
    if not wanted or not any(value.startswith(wanted) for value in titles):
        return None
    markers = season_numbers(*raw)
    if markers:
        return (next(iter(markers)) or None) if len(markers) == 1 else None
    return 1 if wanted in titles else None

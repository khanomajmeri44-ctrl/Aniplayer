"""Provider title similarity and chronological fallbacks for unnumbered TV seasons."""
from __future__ import annotations

import re
from typing import Any

from .folder_identity import PERFORMANCE_MARKER
from .installments import SPLIT_PART_PATTERN, season_identity_from_title
from .media_catalog import normalize_title, romaji_normalized_form
from .movie_release import names
from .scrape_evidence import unrelated_subtitle_suffix

MIN_REVIEW_TITLE_SIMILARITY = 0.40


def _normalized_pair_score(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.88 * min(len(a), len(b)) / max(len(a), len(b)) + 0.1
    common = len(set(a) & set(b))
    return round((2 * common / max(1, len(set(a)) + len(set(b)))) * 0.72, 4)


def title_similarity(left: str, right: str) -> float:
    a, b = normalize_title(left), normalize_title(right)
    score = _normalized_pair_score(a, b)
    if score >= 0.99:
        return score
    # 罗马音桥: 发行组目录的拉丁罗马音名与 bangumi 假名官方名转写后比较
    # (Nisekoi <-> ニセコイ:, Sora no Otoshimono <-> そらのおとしもの)。
    left_romaji = romaji_normalized_form(left)
    right_romaji = romaji_normalized_form(right)
    if left_romaji:
        score = max(score, _normalized_pair_score(left_romaji, b))
    if right_romaji:
        score = max(score, _normalized_pair_score(a, right_romaji))
    return score


def explicit_alias_season(subject: dict[str, Any], query: str) -> int | None:
    """Only a numbered alias of the *same* series can settle the season."""
    info = season_identity_from_title(query)
    base = normalize_title((info or {}).get("series_title") or query)
    seasons = set()
    for alias in names(subject):
        marker = season_identity_from_title(alias)
        if (marker and marker["season_raw"].casefold() != "f" and base
                and normalize_title(marker["series_title"]) == base and not SPLIT_PART_PATTERN.search(alias)):
            seasons.add(int(marker["season"]))
    return seasons.pop() if len(seasons) == 1 else None


def live_action_candidates(rows: list[dict[str, Any]], query: str, item: dict[str, Any],
                           complete_count: int, dates: set[str]) -> list[dict[str, Any]]:
    """A fallback query may offer review results. Only a unique exact series can win."""
    season = int(item.get("season") or 1)
    candidates = []
    exact = []
    performance = PERFORMANCE_MARKER.sub("", query).strip() if dates else ""
    for rank, row in enumerate(rows):
        if row.get("type") != 6 or (dates and row.get("date") not in dates):
            continue
        title = str(row.get("name_cn") or row.get("name") or "")
        similarity = max((title_similarity(performance or query, name) for name in names(row)), default=0)
        if similarity < MIN_REVIEW_TITLE_SIMILARITY:
            continue
        year = str(row.get("date") or "")[:4]
        marker = season_identity_from_title(title)
        entry = dict(provider="bangumi", provider_id=str(row["id"]), title=title, payload=row,
                     year=int(year) if year.isdigit() else None, score=round(min(0.86, similarity), 4),
                     candidate_kind="tv", search_rank=rank, structural_conflict=True)
        candidates.append(entry)
        if (not dates and similarity == 1 and complete_count >= 2 and str(row.get("eps")) == str(complete_count)
                and int((marker or {}).get("season") or 1) == season
                and (not item.get("year") or entry["year"] == item["year"])
                and not re.search(r"电影|映画|movie|剧场版", str(row.get("platform") or ""), re.I)):
            exact.append(entry)
    if len(exact) == 1:
        exact[0].update(score=0.95, structural_conflict=False)
    return candidates


def review_chapters(candidates: list[dict[str, Any]], base: str, count: int) -> None:
    """A numbered collection may span several short works under one series title."""
    if len(base) < 3 or count < 4 or any(c["score"] >= 0.88 for c in candidates):
        return
    chapters = [c for c in candidates if c["payload"].get("platform") == "OVA" and c["year"]
                and any(normalize_title(n).startswith(base) for n in names(c["payload"]))]
    run = []
    total = 0
    for row in sorted(chapters, key=lambda r: str(r["payload"]["date"])):
        size = row["payload"].get("eps")
        if type(size) is not int or size < 1:
            return
        run.append(row)
        total += size
        if total >= count:
            break
    if len(run) < 2 or total != count:
        return
    for c in candidates:
        c.update(score=min(c["score"], 0.75), structural_conflict=True)
    for c in run:
        c.update(score=0.86)


def rank_tv_by_air_date(
    candidates: list[dict[str, Any]],
    *,
    season: int,
    year: int | None,
    base_query: str,
    scan_base: str,
    season_counts: dict[int, int] | None = None,
) -> None:
    """Adjust scores in place when the release order can identify a season."""
    base_normalized = normalize_title(base_query)

    def _platform_of(row: dict[str, Any]) -> str:
        raw_payload = row.get("payload")
        return str((raw_payload if isinstance(raw_payload, dict) else {}).get("platform") or "").casefold()

    def _base_inside(candidate_normalized: str) -> bool:
        # 基名是候选名的子串(或至多跳过 2 个插入字符的子序列): 候选是
        # 基名所在系列的作品。候选名开头的冠名前缀(Love Live!、剧场版)
        # 不计入跳字预算; 反向(候选名是基名的子串)说明候选丢了区分信息
        # (BanG Dream! 之于 Bang Dream!5周年纪念动画), 不能抬。
        if not candidate_normalized or not base_normalized:
            return False
        if base_normalized in candidate_normalized:
            return True
        it = iter(candidate_normalized)
        skipped = 0
        for index, char in enumerate(base_normalized):
            while True:
                nxt = next(it, None)
                if nxt is None:
                    return False
                if nxt == char:
                    break
                if index > 0:
                    skipped += 1
                    if skipped > 2:
                        return False
        return True

    def _unrelated_suffix(row: dict[str, Any]) -> bool:
        raw_payload = row.get("payload")
        raw = raw_payload if isinstance(raw_payload, dict) else {}
        return unrelated_subtitle_suffix(scan_base, (row.get("title"), raw.get("name_cn"), raw.get("name")))

    chronological = sorted(
        (
            row for row in candidates
            if row.get("candidate_kind") == "tv" and row.get("year") and not row.get("split_part")
            and _platform_of(row) not in {"其他", "剧场版", "劇場版", "movie", "ova"}
            and not _unrelated_suffix(row)
        ),
        # 目录自带年份时, 年份吻合的候选优先于纯时间顺序
        # (凉宫春日的忧郁2009 必须落在 2009 版而不是更早的 2006 版)。
        # 同一年的多部作品(灰色的迷宫/乐园同为 2015)按词面相似度
        # 排先 —— 目录名更接近的那部才是目录季号所指。
        key=lambda row: (
            int(row["year"]) != year if year else False,
            int(row["year"]),
            # 基名完整落在候选名里的(凉宫春日的忧郁 2009)排在只差
            # 两三个字符的近形变体(小凉宫春日的忧郁)前面。
            # 用前缀而非子串: 「小凉宫春日的忧郁」以子串方式包含基名,
            # 但它只是衍生短片, 时间序列里必须排在「凉宫春日的忧郁 2009」
            # 这种真·续作后面。
            0 if normalize_title(str(row.get("title") or "")).startswith(base_normalized) else 1,
            -title_similarity(base_query, str(row.get("title") or "")),
            int(row["search_rank"]),
        ),
    )
    if season < 1 or len(chronological) < season:
        return

    expected = chronological[season - 1]
    # Chronology is weaker than a reciprocal swap of two complete numbered
    # sibling runs. A single partial season matching a shorter sequel is not proof.
    if season_counts and season > 1 and not year and not any(row.get("explicit_season") for row in chronological):
        counts = [str((row.get("payload") or {}).get("eps") or "") for row in chronological]
        wanted = str(season_counts.get(season) or "")
        current = counts[season - 1]
        if wanted and current and wanted != current and counts.count(wanted) == counts.count(current) == 1:
            other = counts.index(wanted) + 1
            if (other > 1 and str(season_counts.get(other)) == current and len(base_normalized) >= 3
                    and all(normalize_title(r["title"]).startswith(base_normalized)
                            for r in (expected, chronological[other - 1]))):
                expected = chronological[other - 1]
                expected["reciprocal_seasons"] = True
    # The presentation label may fall back to the query itself. Only provider
    # names are independent evidence, even if the title is missing upstream.
    raw = expected.get("payload")
    if not isinstance(raw, dict):
        return
    expected_names = [str(raw.get(k) or "").strip() for k in ("name_cn", "name")]
    if not any(normalize_title(name) for name in expected_names):
        return
    expected_similarity = max(title_similarity(base_query, name) for name in expected_names)
    expected_inside = any(
        _base_inside(normalize_title(name)) or _base_inside(romaji_normalized_form(name))
        for name in expected_names
    )
    expected_prefix = bool(
        len(base_normalized) >= 3
        and any(
            normalize_title(name).startswith(base_normalized)
            or (romaji_normalized_form(name) and romaji_normalized_form(name) == base_normalized)
            for name in expected_names
        )
    )
    # 搜索头名是 rank 0: 0 是合法名次, 用 None 判缺位而不是真值。
    expected_rank = expected.get("search_rank")
    expected_rank_value = int(expected_rank) if expected_rank is not None else 999
    # A top hit can survive the review filter on rank alone. Never turn
    # uniqueness after filtering into confirmation of an unrelated series.
    same_year = year is not None and year == int(expected["year"])
    sole_first_season = season == 1 and len(chronological) == 1
    # Without a folder year, require actual name evidence. A Japanese name can
    # mix kana and kanji, so check complete romanized words as well.
    romanized_words = set(re.findall(r"[a-z]{2,}", base_query.casefold()))
    shared_reading = any(
        romaji_normalized_form(kana) in romanized_words
        for name in expected_names
        for kana in re.findall(r"[\u3040-\u30ff]+", name)
    )
    corroborated = same_year or (
        year is None and (expected_similarity >= MIN_REVIEW_TITLE_SIMILARITY or shared_reading)
    )
    similarity_promotable = (
        (season > 1 and expected_similarity >= 0.55)
        or (season == 1 and expected_similarity >= 0.50 and expected_inside)
    )
    promotable = (
        bool(expected.get("reciprocal_seasons")) or similarity_promotable
        or (expected_prefix and expected_similarity >= 0.45)
        or (expected_rank_value <= 1 and expected_prefix)
        or (sole_first_season and corroborated)
    )
    if not promotable:
        return

    for row in candidates:
        if row is expected:
            row["score"] = max(float(row["score"]), 0.955 if same_year else 0.90)
        else:
            # 平局压制: 时间序列选中的作品与其它候选同分时排前。
            # 地板分 0.90/0.955 低于精确同分的 1.0-0.05=0.95,
            # 词面精确匹配的其它候选(そらのおとしものf 的 f 篇)
            # 仍能胜出, 而年份不符的同名旧作(凉宫春日的忧郁 2006)
            # 会被年份地板压过。
            row["score"] = max(0.0, round(float(row["score"]) - 0.05, 4))
        row["score"] = round(float(row["score"]), 4)

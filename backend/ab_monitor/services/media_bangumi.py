"""Bangumi catalog searches, independent of scanning and persistence."""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..rules.folder_identity import (
    REAL_PERSON_TITLE_PATTERN,
    _refine_item_identity,
    clean_media_folder_title,
    directory_installment_identity,
    mixed_tv_pack,
    parse_folder_identity,
    parse_media_episode,
    performance_date,
    strip_franchise_markers,
)
from ..rules.installments import SPLIT_PART_PATTERN, season_identity_from_title
from ..rules.media_catalog import effective_provider_hints, franchise_folder_name, normalize_title
from ..rules.movie_release import movie
from ..rules.movie_release import names as subject_names
from ..rules.provider_ranking import (
    MIN_REVIEW_TITLE_SIMILARITY,
    explicit_alias_season,
    live_action_candidates,
    rank_tv_by_air_date,
    review_chapters,
    title_similarity,
)
from ..rules.release_titles import localized_title
from ..rules.scrape_evidence import (
    incompatible_candidate,
    movie_marker_free_title,
    movie_search_queries,
    unrelated_subtitle_suffix,
)
from ..subscriptions.title_parser import parse_release_title

if TYPE_CHECKING:
    from .media_library import MediaLibraryService

Row = dict[str, Any]

# 多季/全集目录不能自动采用单一 subject, 必须人工确认(避免把合集挂到某一季)。
_COLLECTION_FOLDER = re.compile(
    r"全系列|全集|合集|合辑|全\d{1,3}[话話集]|"
    r"\d\s*[-~～]\s*\d\s*季|\d\s*[-~～]\s*\d\s*season|"
    r"\b(?:complete|collection|batch)\b",
    re.IGNORECASE,
)


def _complete_count(files: list[Row]) -> int:
    """Count a dense run of independently numbered episodes, not file variants or bonus tracks."""
    numbers = {f["episode"] for f in files if f.get("episode_kind") == "tv" and f.get("episode") is not None}
    return len(numbers) if numbers == set(range(1, len(numbers) + 1)) else 0


def _siblings(service: MediaLibraryService, item: Row) -> list[Row]:
    folder = Path(str(item.get("relative_path") or ""))
    if not item.get("id") or not item.get("root_id") or folder.parent == Path(".") or not directory_installment_identity(folder.name):
        return []
    return [r for r in service.repository.tv_siblings(item["root_id"], str(folder.parent))
            if (directory_installment_identity(r["folder_name"]) or {}).get("installment_kind") == "tv"]


def _season_counts(service: MediaLibraryService, item: Row) -> dict[int, int]:
    siblings = _siblings(service, item)
    if len(siblings) < 2 or len({r["season"] for r in siblings}) != len(siblings):
        return {}
    files = service.repository.files_for_items([r["id"] for r in siblings])
    return {r["season"]: count for r in siblings if (count := _complete_count(files.get(r["id"], []))) >= 4}


def _short_series(service: MediaLibraryService, item: Row, force: bool) -> list[Row]:
    # Generic subdirectories name a format, not the work. Require independent
    # numbers and one season, then verify the file title against provider aliases.
    groups: dict[str, set[float]] = defaultdict(set)
    seasons = set()
    for file in service.repository.files_for_item(item["id"]):
        release = parse_release_title(Path(file["filename"]).stem)
        if release.episode_kind == "tv" and release.episode and len(normalize_title(release.series_title)) >= 4:
            groups[release.series_title].add(release.episode)
            seasons.add(release.season or 1)
    if len(seasons) != 1:
        return []
    season = seasons.pop()
    if item.get("season") not in (1, season):
        return []
    titles = {name for name, episodes in groups.items() if len(episodes) >= 3}
    if not titles:
        return []
    query = min(titles, key=lambda s: (len(s), s))
    probe = {**item, "title": query, "season": season, "year": None, "bangumi_subject_id": None,
             "installment_kind": "tv", "_subseries": True}
    rows = _search(service, probe, force)
    exact = [r for r in rows if r.get("release_alias") and r["score"] >= 0.88 and r.get("candidate_kind") == "tv"
             and not r.get("structural_conflict") and not r.get("split_part")
             and (r.get("explicit_season_number") or 1) == season]
    if len(exact) != 1:
        return []
    aliases = {normalize_title(alias) for alias in subject_names(exact[0]["payload"])}
    if any(not aliases.intersection({normalize_title(title), normalize_title(title) + str(season)})
           for title in titles):
        return []
    exact[0].update(scan_kind="sp", scan_season=season, score=0.97)
    return exact


def _nested_edition(service: MediaLibraryService, item: Row, files: list[Row], force: bool) -> list[Row]:
    """A root scan can fold a separately titled edition into the franchise folder."""
    dirs = {Path(f["relative_path"]).parent for f in files}
    if len(dirs) != 1:
        return []
    directory = dirs.pop()
    if len(directory.parts) != 1:
        return []
    label = directory.name
    probe = {**item, "year": None, "season": 1, "bangumi_subject_id": None, "installment_kind": "tv"}
    exact = []
    if len(files) == 1:
        marker = Path(files[0]["filename"]).stem.strip().casefold()
        if marker not in {"ova", "oad", "电影", "剧场版", "劇場版", "全集", "movie"} or len(normalize_title(label)) < 3:
            return []
        kind = "ova" if marker in {"ova", "oad"} else "movie"
        probe["title"] = parse_folder_identity(Path(item["relative_path"]).name)["title"]
        if len(normalize_title(probe["title"])) < 3:
            return []
        for row in _search(service, probe, force):
            subject = row["payload"]
            platform = str(subject.get("platform") or "")
            proper_kind = movie(platform) if kind == "movie" else platform.casefold() in {"ova", "oad"}
            if (proper_kind and str(subject.get("eps")) == "1" and any(
                    normalize_title(n).endswith(normalize_title(label))
                    and (normalize_title(n).startswith(normalize_title(probe["title"]))
                         or title_similarity(probe["title"], n) >= MIN_REVIEW_TITLE_SIMILARITY)
                    for n in subject_names(subject))):
                exact.append(row)
    else:
        quoted = re.search(r"《([^《》]+)》", label)
        if not quoted or len(files) < 3:
            return []
        title = quoted[1]
        releases = [parse_release_title(Path(f["filename"]).stem) for f in files]
        if (any(r.episode_kind != "tv" or normalize_title(r.series_title) != normalize_title(title) for r in releases)
                or {r.episode for r in releases} != set(range(1, len(files) + 1))):
            return []
        kind = "tv"
        for row in _search(service, {**probe, "title": title}, force):
            subject = row["payload"]
            if (row["candidate_kind"] == kind and not row.get("structural_conflict")
                    and str(subject.get("eps")) == str(len(files))
                    and any(normalize_title(n) == normalize_title(title) for n in subject_names(subject))):
                exact.append(row)
    if len(exact) != 1:
        return []
    exact[0].update(score=0.97, scan_kind=kind, scan_season=1, structural_conflict=False)
    return exact


def _matching_child(service: MediaLibraryService, item: Row, candidates: list[Row]) -> list[Row]:
    """Require both an independently bound child and overlapping numbered releases."""
    base = normalize_title(item["title"])
    possible = [r for r in candidates if r.get("candidate_kind") == "tv" and not r.get("split_part")
                and (r.get("explicit_season_number") or 1) > 1 and normalize_title(r["title"]) == base]
    if len(possible) != 1 or not item.get("root_id") or not item.get("id"):
        return []
    best = possible[0]
    season = best["explicit_season_number"]
    children = [r for r in service.repository.tv_siblings(item["root_id"], item["relative_path"])
                if r["season"] == season]
    if len(children) != 1 or str(children[0]["bangumi_subject_id"]) != best["provider_id"]:
        return []
    child_id = children[0]["id"]
    files = service.repository.files_for_items([item["id"], child_id])
    parent_numbers, named = set(), set()
    for f in files.get(item["id"], []):
        n, label, kind = parse_media_episode(f["filename"], 0)
        if n is not None and kind == "tv":
            parent_numbers.add(n)
            label = label or int((season_identity_from_title(f["filename"]) or {}).get("season") or 0)
            if label:
                named.add(label)
    sibling = {f["episode"] for f in files.get(child_id, []) if f.get("episode_kind") == "tv"}
    if named != {season} or len(parent_numbers & sibling) < 3:
        return []
    best.update(score=0.97, scan_season=season, scan_kind="tv", structural_conflict=False)
    return [best]


def bangumi_candidates(service: MediaLibraryService, item: Row, force: bool) -> list[Row]:
    """Recover the scan identity before letting a previous automatic result vote for itself."""
    meta = item.get("metadata") or {}
    path = Path(str(item.get("relative_path") or ""))
    if (not path.name or effective_provider_hints(meta) or meta.get("binding_confirmed") or meta.get("manual")
            or item.get("tmdb_id") or not meta.get("scan_file_count")):
        return _search(service, item, force)
    files = None
    if (item.get("id") and item.get("installment_kind") in {"tv", "movie"}
            and (meta.get("scan_file_count") == 1 or item.get("installment_kind") == "movie"
                 or item.get("scrape_state") != "matched")):
        files = service.repository.files_for_item(item["id"])
        if rows := _nested_edition(service, item, files, force):
            return rows
    if (item.get("installment_kind") == "sp" and item.get("id")
            and (directory_installment_identity(path.name) or {}).get("installment_kind") == "sp"
            and (rows := _short_series(service, item, force))):
        return rows
    if mixed_tv_pack(path.name) and not item.get("bangumi_subject_id"):
        local = {**item, **parse_folder_identity(path.name)}
        rows = _search(service, local, force)
        for row in rows:
            row["scan_kind"] = "tv"
        return rows
    if (item.get("installment_kind") == "sp" and item.get("id") and not item.get("bangumi_subject_id")
            and int(meta.get("scan_episode_count") or 0) >= 3):
        base_title = re.sub(r"[\s._-]+(?:TVSP|SP|SPECIAL|特别篇|特別篇)$", "", item["title"], flags=re.I)
        if base_title and base_title != item["title"]:
            # A parent folder may carry the special's label while the regular
            # episodes live at its root. Do not move a partial run or actual SPs.
            parsed = [parse_media_episode(f["filename"]) for f in service.repository.files_for_item(item["id"])]
            numbers = {n for n, _, kind in parsed if kind == "tv" and n is not None}
            if (len(numbers) >= 4 and numbers == set(range(1, len(numbers) + 1))
                    and not any(n is not None and k == "sp" for n, _, k in parsed)):
                matches = [r for r in _search(service, item, force) if r["candidate_kind"] == "tv"
                           and r["payload"].get("platform") == "TV" and r["payload"].get("eps") == len(numbers)
                           and normalize_title(r["title"]) == normalize_title(base_title)
                           and (r["explicit_season_number"] or 1) == item["season"]]
                if len(matches) == 1:
                    matches[0].update(score=0.97, scan_kind="tv", structural_conflict=False)
                    return matches
    if (item.get("installment_kind") != "tv" or item.get("scrape_state") != "matched"
            or not item.get("bangumi_subject_id")):
        return _search(service, item, force)

    folder = service._item_identity(Path("/"), Path("/") / path)
    if (folder["installment_kind"] == "tv" and item.get("id")
            and (meta.get("scan_file_count") == 1 or folder["season"] != item.get("season"))):
        names = [f["filename"] for f in (files if files is not None else service.repository.files_for_item(item["id"]))]
        folder = _refine_item_identity(folder, names)
    if folder["installment_kind"] not in {"tv", "sp", "ova"}:
        return _search(service, item, force)
    special = folder["installment_kind"] != "tv"
    season = folder["season"]
    base = normalize_title(folder["title"])
    old = normalize_title(item.get("title") or "")
    if not base or (special and meta.get("scan_episode_count")):
        return _search(service, item, force)
    if not special and season == 1 and base == old and item.get("season") == 1:
        return _search(service, item, force)

    # Only independent local evidence may replace the old ID. Missing search
    # results, translations and close alternatives keep the previous binding.
    local = {**item, **folder, "bangumi_subject_id": None}
    rows = _search(service, local, force)
    if season == 1 and not special and (matched := _matching_child(service, local, rows)):
        return matched
    if rows and rows[0]["score"] >= 0.88 and not any(r["score"] >= 0.88 for r in rows[1:]):
        best = rows[0]
        actual = normalize_title(best["title"])
        same_id = best["provider_id"] == str(item["bangumi_subject_id"])
        unrelated = title_similarity(folder["title"], item["title"]) < MIN_REVIEW_TITLE_SIMILARITY
        if (same_id or best.get("confirmed_alias") or best.get("reciprocal_seasons")
                or (actual == base and (unrelated or special))
                or (season > 1 and actual.startswith(base) and len(base) >= 3 and any(
                    r["season"] != season and r["bangumi_subject_id"] == item["bangumi_subject_id"]
                    for r in _siblings(service, item)))):
            if not same_id:
                best.update(scan_season=season, scan_kind=folder["installment_kind"])
            return rows
    return _search(service, item, force)


def _search(service: MediaLibraryService, item: Row, force: bool) -> list[Row]:
    base_query = clean_media_folder_title(str(item.get("title") or item.get("folder_name") or ""))
    # 「标题 2/Season 1」: 扫描身份把尾部数字当季号并从标题剥掉, 但搜索必须
    # 带回序号, 否则会命中同名前作(生产: 赛博朋克 边缘行者 2 被 1.0 置信度
    # 自动匹配成 2022 第一季, 片库因此把续作合并隐藏)。
    relative = str(item.get("relative_path") or "").strip("/")
    raw_parent = clean_media_folder_title(Path(relative).parent.name if "/" in relative else relative)
    if (raw_parent and re.search(r"\s\d{1,2}$", raw_parent)
            and parse_folder_identity(raw_parent)["season"] == int(item.get("season") or 1)):
        base_query = raw_parent
    scan_base = normalize_title(clean_media_folder_title(
        str(item.get("title") or item.get("folder_name") or "")
    ))
    if not base_query:
        # 目录名清洗后只剩类型词(生产实锤: 「剧场版」目录, sync55 遗留
        # 「Bangumi 名空不命中」)时搜索词为空, 刮削直接死路: 0 候选 →
        # unmatched, 且不产生确认卡、AI 自动核对也永远轮不到。系列顶层
        # 基名("天降之物/剧场版" → "天降之物")是仅存的可靠上下文;
        # 剧场版类型词交给下方 kind 后缀机制作为独立查询补上, 词面打分
        # 仍按基名计算(前缀豁免才可用: 官方中文名多以基名开头)。
        franchise = franchise_folder_name(relative)
        if not franchise:
            return []
        base_query = franchise
    season = int(item.get("season") or 1)
    kind = str(item.get("installment_kind") or "tv")
    collection_folder = bool(
        _COLLECTION_FOLDER.search(str(item.get("title") or item.get("folder_name") or ""))
        or _COLLECTION_FOLDER.search(str(item.get("relative_path") or ""))
    )
    live_source = bool(
        REAL_PERSON_TITLE_PATTERN.search(f"{item.get('title') or ''} {item.get('folder_name') or ''}")
    )
    # 真人条目只在 type 6 里搜: 混搜时同名动画会抢走词面分与时间序列,
    # 而真人版标记本身("电视剧版/真人版")从查询词剥掉后才能对上
    # 官方名(擅长捉弄的高木同学电视剧版 -> 実写版条目"擅长捉弄的高木同学")。
    if live_source:
        base_query = REAL_PERSON_TITLE_PATTERN.sub(" ", base_query).strip()
    search_types: list[int] | None = [6] if live_source and base_query else None
    queries: list[str] = []
    if kind == "movie":
        queries = movie_search_queries(base_query)
    else:
        suffixes: list[str] = []
        if kind == "tv" and season > 1:
            suffixes = [f" 第{season}季", f" Season {season}"]
        elif kind in {"ova", "sp", "reedit", "recap"}:
            suffixes = ["", f" {kind.upper()}"]
        else:
            suffixes = [""]
        for suffix in suffixes + ([""] if suffixes and suffixes[0] else []):
            query = f"{base_query}{suffix}".strip()
            if query and query not in queries:
                queries.append(query)
    # 特殊斜杠变体: 偶像团体 "22/7" 的全角除号写法在条目名里是
    # 半角 "/", 不替换的话搜索直接空结果。
    expanded: list[str] = []
    for query in queries:
        expanded.append(query)
        variant = re.sub(r"[╱／∕]", "/", query)
        if variant != query and variant not in expanded:
            expanded.append(variant)
    queries = expanded
    # A mixed TV pack may have the local-language title only in its parent.
    # Search this spelling too, but still score against the release title.
    if mixed_tv_pack(Path(relative).name) and raw_parent and raw_parent not in queries:
        queries.append(raw_parent)

    rows_by_id: dict[str, dict[str, Any]] = {}
    search_rank: dict[str, int] = {}
    search_error: Exception | None = None
    alias_query_index: int | None = None

    def _search_one(query: str, query_index: int) -> None:
        nonlocal search_error
        cache_key = hashlib.sha256(
            json.dumps([query.casefold(), search_types], ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        payload = None if force else service._scan_external(service.capabilities.cache.get, "media_bangumi_search", cache_key, 7 * 24 * 60 * 60)
        if payload is None:
            try:
                search_call = (
                    service.capabilities.bangumi.search_subject
                    if search_types is None
                    else lambda query_value, **call_kwargs: service.capabilities.bangumi.search_subject(
                        query_value, types=search_types, **call_kwargs
                    )
                )
                payload = service._scan_external(search_call, query, force_refresh=force) or {}
            except InterruptedError:
                raise
            except Exception as exc:
                stale = service._scan_external(service.capabilities.cache.get_any, "media_bangumi_search", cache_key)
                if stale is None:
                    search_error = exc
                    return
                payload = stale
            else:
                service._scan_commit(service.capabilities.cache.set, "media_bangumi_search", cache_key, payload)
        rows = payload.get("data") if isinstance(payload, dict) else []
        for rank, row in enumerate((rows or [])[:16]):
            if not isinstance(row, dict) or not row.get("id"):
                continue
            provider_id = str(row["id"])
            rows_by_id.setdefault(provider_id, row)
            search_rank[provider_id] = min(search_rank.get(provider_id, 999), query_index * 20 + rank)

    localized = localized_title(base_query) if kind == "movie" else ""
    if localized and localized not in queries:
        queries.insert(1, localized)
    for query_index, query in enumerate(queries[:3]):
        _search_one(query, query_index)
    if not rows_by_id and search_error is not None:
        raise search_error
    # 别名阶梯(防线 A): 罗马音/译名搜索常不返回正作(2026-14-14 生产实锤:
    # "Sora no Otoshimono" 只回剧场版与 f, 一期仅日文搜索可见)。从已返回
    # 候选的官方名剥掉续作/剧场版标记取 franchise 基名, 与原查询不同则
    # 追加一轮搜索把正作带回来; 命中的追加第一名在打分处保底进 review
    # (不自动采用, 由刮削确认/agent 自动处理裁决)。
    if rows_by_id and len(queries) < 4:
        ranked_providers = sorted(rows_by_id, key=lambda pid: search_rank.get(pid, 999))
        alias_base = ""
        for pid in ranked_providers[:3]:
            official = str(rows_by_id[pid].get("name") or "")
            stripped = strip_franchise_markers(official)
            if stripped and stripped.casefold() != base_query.casefold() and len(stripped) >= 2:
                alias_base = stripped
                break
        if alias_base and alias_base not in queries:
            alias_query_index = len(queries)
            queries.append(alias_base)
            _search_one(alias_base, alias_query_index)
    # 双语标题回退(防线 B): 中文+日文双名的合集目录("为美好的世界献上祝福!
    # この素晴らしい世界に祝福を!:全系列")整串搜索常空结果; 按空格拆段
    # 分别搜索, 哪段命中用哪段。
    if not rows_by_id:
        for segment in re.split(r"[\s！!：:·]+", base_query):
            if len(segment) < 4 or len(queries) >= 6:
                continue
            if segment in queries:
                continue
            queries.append(segment)
            _search_one(segment, len(queries) - 1)
            if rows_by_id:
                # 命中的语段才是条目的真名, 后续词面打分以它为基名
                # (整串双语名与官方名的相似度永远上不去)。
                base_query = segment
                break

    candidates: list[dict[str, Any]] = []
    base_normalized = normalize_title(base_query)
    movie_query_stripped = movie_marker_free_title(base_query) if kind == "movie" else ""
    movie_base_normalized = normalize_title(movie_query_stripped) if movie_query_stripped else ""
    try:
        bound_subject_id = int(item.get("bangumi_subject_id") or 0)
    except (TypeError, ValueError):
        bound_subject_id = 0
    # 已绑定 subject 兜底注入: 搜索命中不了绑定条目(长日文名/别名差异,
    # 生产: 天降之物Final 恒 review)时, 从只读缓存取绑定 subject 作保底
    # 候选——绑定本身是既有决定性证据, 重刮必须能让它更新 title/中文名。
    fetched_subject = None
    if bound_subject_id and str(bound_subject_id) not in rows_by_id:
        cached_subject = service._scan_external(service.capabilities.cache.get_any, "subjects", str(bound_subject_id))
        if not cached_subject and item.get("scrape_state") == "matched":
            # Cold caches and type-filtered searches can omit an established
            # edition. Confirm it by ID before falling back to fuzzy results.
            fetched_subject = service._scan_external(
                service.capabilities.bangumi.subject, bound_subject_id, force_refresh=force,
            )
            if not fetched_subject or str(fetched_subject.get("id")) != str(bound_subject_id):
                raise ValueError("无法核实已有条目的来源 ID")
            cached_subject = fetched_subject
        if isinstance(cached_subject, dict) and str(cached_subject.get("id")) == str(bound_subject_id):
            rows_by_id[str(bound_subject_id)] = cached_subject
            search_rank[str(bound_subject_id)] = 999
    for provider_id, row in rows_by_id.items():
        date = str(row.get("date") or "")
        year = int(date[:4]) if re.match(r"^\d{4}", date) else None
        names = [str(row.get("name_cn") or ""), str(row.get("name") or "")]
        lexical_score = max(title_similarity(base_query, name) for name in names)
        alias_season = explicit_alias_season(row, base_query) if kind == "tv" else None
        confirmed_alias = bool(alias_season and alias_season == season)
        release_alias = bool(item.get("_subseries") and any(
            normalize_title(alias) in {base_normalized, base_normalized + str(season)}
            for alias in subject_names(row)
        ))
        if confirmed_alias or release_alias:
            lexical_score = 1.0
        localized_match = bool(
            localized and re.search(r"\S[\s:：·-]+\S", localized)
            and normalize_title(localized) in {normalize_title(n) for n in names}
        )
        if localized_match:
            lexical_score = max(lexical_score, 0.98)
        if movie_query_stripped:
            lexical_score = max(lexical_score, *(title_similarity(movie_query_stripped, name) for name in names))
        rank = search_rank.get(provider_id, 999)
        # 已绑定 subject 满分: 条目 bangumi_subject_id 与候选一致就是同一部
        # 作品(与系列归组「同 subject=同作品」同铁律)。否则存量外文原名
        # 条目与中文名候选词面分不足, 恒进 review 且 title 永不更新(生产:
        # 天降之物Final 卡在日文名, 中文名永远进不来)。
        if bound_subject_id and str(provider_id) == str(bound_subject_id):
            lexical_score = 1.0
        # 前缀豁免: 目录名常只有系列基名(无职转生), 官方条目名却是带
        # 副标题的全名(无职转生~到了异世界就拿出真本事~)。长度比打分
        # 会把正确候选压到阈值下全部过滤掉(生产: 无职转生 0 候选)。基名
        # 是候选名前缀时给相似度兜底。
        name_normalized = normalize_title(next((name for name in names if name), ""))
        effective_base_norm = movie_base_normalized or base_normalized
        base_is_prefix = bool(
            (len(base_normalized) >= 3 and any(normalize_title(n).startswith(base_normalized) for n in names))
            or (len(movie_base_normalized) >= 3 and name_normalized.startswith(movie_base_normalized))
        )
        latin_top_result = bool(
            rank == 0
            and re.search(r"[a-z]", base_query, re.IGNORECASE)
            and not re.search(r"[\u3040-\u30ff\u3400-\u9fff]", base_query)
        )
        alias_top_result = bool(
            alias_query_index is not None
            and rank // 20 == alias_query_index
            and rank % 20 == 0
        )
        year_top_result = bool(
            item.get("year") and year == int(item["year"]) and rank <= 2
        )
        if (
            lexical_score < MIN_REVIEW_TITLE_SIMILARITY
            and not latin_top_result
            and not alias_top_result
            and not base_is_prefix
            and not year_top_result
        ):
            continue
        if base_is_prefix:
            lexical_score = max(lexical_score, 0.55)
        if year_top_result:
            # 目录年份与候选年份完全一致且搜索排名靠前: 官方条目没有
            # 中文译名时(猫娘乐园 -> NEKOPARA)词面分恒为 0, 年份+排名
            # 是仅存的可用证据。
            lexical_score = max(lexical_score, MIN_REVIEW_TITLE_SIMILARITY)
        if latin_top_result or alias_top_result:
            lexical_score = max(lexical_score, MIN_REVIEW_TITLE_SIMILARITY)
        score = lexical_score
        if item.get("year") and year:
            score += 0.08 if int(item["year"]) == year else -min(0.16, abs(int(item["year"]) - year) * 0.04)
        candidate_identity = parse_folder_identity(next((name for name in names if name), ""))
        candidate_season = int(candidate_identity.get("season") or 1)
        candidate_kind = str(candidate_identity.get("installment_kind") or "tv")
        platform = str(row.get("platform") or "").casefold()
        if "剧场版" in platform or "劇場版" in platform or "movie" in platform:
            candidate_kind = "movie"
        joined_names = " ".join(names)
        marker = season_identity_from_title(joined_names)
        explicit_number = alias_season or (int(marker["season"]) if marker else None)
        split_part = bool(SPLIT_PART_PATTERN.search(joined_names))
        explicit_match = explicit_number == season and not split_part
        exact_title = lexical_score >= 0.99
        # 整部剧场版通常只有一个无集号文件: 词面完全一致且条目文件数
        # ≤2 时, 标题身份就是证据, 不因类型扣分(哆啦A梦剧场版文件常带
        # S01E05 集数标记被当 TV 扫描)。文件多时 exact 同名反而常是
        # 同名短片/电影混进 TV 目录(小魔女学园 25 文件的 Season 1 不该
        # 被同名剧场版短编抢走)。
        small_exact_item = exact_title and int((item.get("metadata") or {}).get("scan_file_count") or 0) <= 2
        if kind == "tv":
            if candidate_kind != "tv":
                score -= 0.0 if small_exact_item else 0.25
            else:
                # 续作序号(含罗马数字 Ⅱ/Ⅲ 与 Nth Season)是季匹配的一级
                # 证据; 分割放送(第2部分/第2クール)是同一季的后半, 轻微
                # 降权避免抢走真正的整季条目。官方名明写第 N 季且词面
                # 够像(或基名前缀)时, 这是可直接采用的强证据, 抬到自动线。
                number = explicit_number if explicit_number is not None else candidate_season
                if explicit_match:
                    score += 0.12
                    if lexical_score >= 0.6 or base_is_prefix:
                        score = max(score, 0.90)
                else:
                    score += -0.22 if number != season else 0.12
            if split_part:
                score -= 0.08
        elif candidate_kind == kind:
            score += 0.10
            # 剧场版/OVA 目录名是官方条目名的前缀子串(路人女主的养成方法
            # -> 剧场版 路人女主的养成方法 Fine)时, 类型一致本身就是证据。
            if kind in {"movie", "ova"} and effective_base_norm and effective_base_norm in name_normalized:
                score += 0.15
        elif kind in {"sp", "ova"} and candidate_kind == "tv":
            # OVA/SP 目录的词面分常被同名 TV 正作拿满(出包王女Darkness
            # OVA 整包 vs TV 版), 轻度降权让类型一致的 OAD 胜出。
            score -= 0.10
        elif kind not in {"sp", "ova"}:
            score -= 0.18
        # 目录名是「候选名 + 剧情弧/剧场版副标题/M序号」时不是同一部作品:
        # 只有季号后缀允许直接自动采用, 其余压到自动线以下交人工。
        if unrelated_subtitle_suffix(scan_base, names) and not (localized_match and candidate_kind == "movie"):
            score = min(score, 0.86)
        if collection_folder:
            score = min(score, 0.86)
        # 绑定命中在全部启发式(kind/类型/年份/压制)之后强制下限: 同一
        # Bangumi subject 是决定性证据, 任何词面/类型扣分都不该把它压出
        # 自动线(存量外文原名条目的中文名永远进不来)。
        if bound_subject_id and str(provider_id) == str(bound_subject_id):
            score = max(float(score), 0.98)
        candidates.append({
            "provider": "bangumi", "provider_id": provider_id,
            "title": str(row.get("name_cn") or row.get("name") or base_query), "year": year,
            "score": round(max(0, min(1, score)), 4), "payload": row,
            "search_rank": rank,
            **({"detail_loaded": True} if row is fetched_subject else {}),
            "candidate_kind": candidate_kind,
            "explicit_season": explicit_number is not None,
            "explicit_season_number": explicit_number,
            "split_part": split_part, "confirmed_alias": confirmed_alias, "release_alias": release_alias,
        })
    if (not candidates and not search_error and kind == "tv" and not search_types and not bound_subject_id
            and not collection_folder and item.get("id") and not item.get("_subseries")
            and item.get("scrape_state") != "matched" and not effective_provider_hints(item.get("metadata"))
            and int((item.get("metadata") or {}).get("scan_episode_count") or 0) >= 2):
        search_types = [6]
        rows_by_id.clear()
        _search_one(base_query, 0)
        if search_error:
            raise search_error
        files = service.repository.files_for_item(item["id"])
        dates = {day for f in files if (day := performance_date(f["filename"]))}
        candidates = live_action_candidates(list(rows_by_id.values()), base_query, item, _complete_count(files), dates)
    if (
        kind == "tv"
        and search_types is None
        and not collection_folder
        and not any(
            row.get("explicit_season_number") == season and not row.get("split_part")
            for row in candidates
        )
    ):
        rank_tv_by_air_date(
            candidates, season=season, year=int(item["year"]) if item.get("year") else None,
            base_query=base_query, scan_base=scan_base,
            season_counts=_season_counts(service, item) if season > 1 and len(candidates) >= 3 else None,
        )
    if not bound_subject_id and not effective_provider_hints(item.get("metadata")):
        matching = [r for r in candidates if r.get("confirmed_alias") and r["candidate_kind"] == "tv"
                    and not r.get("split_part")]
        if matching:
            for row in candidates:
                if len(matching) != 1 or row is not matching[0]:
                    row.update(score=min(0.86, row["score"]), structural_conflict=True)
    for candidate in candidates:
        if incompatible_candidate(item, candidate) and not effective_provider_hints(item.get("metadata")):
            candidate["score"] = min(0.86, candidate["score"])
            candidate["structural_conflict"] = True
    if kind == "tv" and not search_types and not bound_subject_id:
        review_chapters(candidates, base_normalized, int((item.get("metadata") or {}).get("scan_episode_count") or 0))
    return sorted(candidates, key=lambda row: (-float(row["score"]), int(row["search_rank"])))[:12]

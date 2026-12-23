"""Search and merge candidates from the library, providers and public pages."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..capabilities.agent import AgentRuntime
from ..rules.xml import parse_untrusted_xml
from .execution_scope import FetchPage, _check_source_execution, _source_commit
from .limits import AGENT_RECOMMENDATION_LIMIT, AGENT_SERIES_INSTALLMENT_LIMIT, PUBLIC_PAGE_MAX_BYTES
from .presentation import _as_dict, _clean_text, _urls_from_text
from .release_links import ListingParser
from .work_identity import (
    _all_seasons_requested,
    _explicit_work_aliases,
    _explicit_work_constraint,
    _locates_explicit_work,
    _main_series_season,
    _matches_explicit_work,
    _normalized,
    _score_text,
    _search_terms,
    _title_matches,
)

if TYPE_CHECKING:
    from ..services.agent import AgentService

LOG = logging.getLogger("ab_monitor.agent")


def research(
    service: AgentService,
    intent: dict[str, Any],
    original_query: str,
    *,
    progress: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Legacy deterministic discovery helper (diagnostics/tests only).

        run_job never calls this on an AI failure; that path returns an
        AgentAIError user code instead.
        """
    terms = [str(item) for item in intent.get("search_terms") or _search_terms(original_query)][:4]
    candidates: dict[str, dict[str, Any]] = {}
    web_stats: dict[str, Any] = {"candidates": 0, "urls": []}
    if not intent.get("local_only"):
        for term in terms[:3]:
            service._bangumi_candidates(candidates, term)
            service._mikan_candidates(candidates, term)
        # Web-enabled model research helps identify a small, relevant set of works.
        # Torrent discovery remains a separate, confirm-only phase.
        web_stats = service._model_web_candidates(candidates, terms, original_query)
    # Recommendation research and BT source discovery are deliberately separate.
    # Only URLs explicitly supplied by the user are inspected at this stage.
    external_stats = service._external_candidates(candidates, terms, original_query)
    cloud_count = sum(
        1
        for item in candidates.values()
        if any(source in {"bangumi", "mikan", "tmdb", "web", "external"} for source in item.get("sources") or [])
    )
    if progress:
        progress(
            "cloud",
            f"已查询 {len(terms[:3])} 组关键词，并通过联网模型补充 {int(web_stats.get('candidates') or 0)} 个候选；共获得 {cloud_count} 个云端候选。",
        )
        progress(
            "external",
            f"已安全检查 {external_stats['pages']} 个指定页面，发现 {external_stats['sources']} 个可确认资源入口。",
        )
    service._local_candidates(candidates, terms, intent)
    local_count = sum(1 for item in candidates.values() if item.get("locally_available"))
    if progress:
        progress("local", f"已核对本地片库，{local_count} 个候选可直接播放。")
    values = list(candidates.values())
    if intent.get("exclude_local"):
        values = [item for item in values if not item.get("locally_available")]
    excluded = [_normalized(item) for item in intent.get("exclude") or [] if _normalized(item)]

    def _hit_excluded(item: dict[str, Any]) -> bool:
        normalized = _normalized(item.get("title"))
        if not normalized:
            return False
        for value in excluded:
            if value in normalized:
                return True
            # "换一批" excludes whole franchises: different subtitle
            # installments share a long title prefix.
            shared = 0
            while shared < min(len(value), len(normalized)) and value[shared] == normalized[shared]:
                shared += 1
            if shared >= 6:
                return True
        return False

    if excluded:
        values = [item for item in values if not _hit_excluded(item)]
    year_from = intent.get("year_from")
    year_to = intent.get("year_to")
    if year_from:
        values = [item for item in values if not item.get("year") or int(item["year"]) >= int(year_from)]
    if year_to:
        values = [item for item in values if not item.get("year") or int(item["year"]) <= int(year_to)]
    min_rating = intent.get("min_rating")
    if isinstance(min_rating, (int, float)) and float(min_rating) > 0:
        floor = float(min_rating)

        def _rating_ok(item: dict[str, Any]) -> bool:
            rating = float(item.get("rating_score") or 0)
            if rating:
                return rating >= floor - 0.05
            return False

        kept = [item for item in values if _rating_ok(item)]
        values = kept

    explicit_title, explicit_season = _explicit_work_constraint(original_query)
    all_seasons = bool(explicit_title and _all_seasons_requested(original_query))
    if explicit_title and _locates_explicit_work(original_query, explicit_season):
        # 仅定位类请求(想看/下载/指定季)做显式收窄; 相似/口味请求里的书名号
        # 作品是种子, 由排除清单负责, 不在此收窄。
        # 显式点名匹配接受书名号标题或紧邻括号别名(罗马音/原名)中的任一个;
        # 主标题保留季数/OVA 判定语义。
        work_aliases = _explicit_work_aliases(original_query)
        exact_values = [
            item
            for item in values
            if _matches_explicit_work(item, work_aliases[0], explicit_season)
            or any(
                _title_matches([_normalized(item.get("title")), _normalized(item.get("original_title"))], alias)
                for alias in work_aliases[1:]
            )
        ]
        # 全都不中时候选只是模糊搜索噪声(生产实测曾把迷糊餐厅挂在"查无此番"
        # 的回答下), 诚实清空而不是保留垃圾。
        values = exact_values
    if all_seasons:
        main_installments = [item for item in values if _main_series_season(item, explicit_title) is not None]
        if main_installments:
            values = main_installments

    # A broad secondary term (for example "搞笑") must not displace the
    # primary requested genre (for example "恋爱"). Only narrow when at
    # least two candidates carry direct primary-genre evidence, so sparse
    # metadata does not turn a useful result into an empty list.
    primary_genre = _normalized(next(iter(intent.get("genres") or []), ""))
    if primary_genre:
        primary_matches = [
            item
            for item in values
            if primary_genre
            in _normalized(
                " ".join(
                    [
                        _clean_text(item.get("title"), 240),
                        _clean_text(item.get("original_title"), 240),
                        _clean_text(item.get("summary"), 800),
                        *[_clean_text(term, 80) for term in item.get("_matched_terms") or []],
                    ]
                )
            )
        ]
        if len(primary_matches) >= 2:
            values = primary_matches

    def ranking(item: dict[str, Any]) -> tuple[float, float, int]:
        sources = set(item.get("sources") or [])
        cloud_bonus = 0.12 if "bangumi" in sources else 0.0
        cloud_bonus += 0.10 if "mikan" in sources else 0.0
        cloud_bonus += 0.04 if "tmdb" in sources else 0.0
        local_bonus = 0.015 if item.get("locally_available") else 0.0
        rating_bonus = min(0.06, max(0.0, float(item.get("rating_score") or 0) / 10 * 0.06))
        return (
            float(item.get("confidence") or 0) + cloud_bonus + local_bonus + rating_bonus,
            float(item.get("rating_score") or 0),
            int(item.get("rating_total") or 0),
        )

    values.sort(
        key=ranking,
        reverse=True,
    )
    if not all_seasons and len(values) > 1:
        # Do not pad the card grid with weak matches: keep the head of the
        # ranking and drop everything far below the top candidate.
        # Model-curated web finds stay exempt: their relevance comes from
        # the web search itself, not from deterministic title scoring.
        top_score = ranking(values[0])[0]
        if top_score > 0:
            trimmed = [
                item
                for item in values
                if "web" in set(item.get("sources") or []) or ranking(item)[0] >= top_score * 0.7
            ]
            if trimmed:
                values = trimmed
    if all_seasons:
        installments: dict[int, dict[str, Any]] = {}
        for item in values:
            season = _main_series_season(item, explicit_title)
            if season is not None and season not in installments:
                installments[season] = item
        selected = [dict(installments[season]) for season in sorted(installments)[:AGENT_SERIES_INSTALLMENT_LIMIT]]
    else:
        selected = [dict(item) for item in values[:AGENT_RECOMMENDATION_LIMIT]]
    for item in selected:
        item.pop("_matched_terms", None)
        if all_seasons:
            item["_target_season"] = _main_series_season(item, explicit_title)
        elif explicit_title and explicit_season is not None:
            item["_target_season"] = explicit_season
    if progress:
        progress("rank", f"已从 {len(values)} 个有效候选中整理出 {len(selected)} 个推荐。")
    stats = {
        "query_terms": len(terms[:3]),
        "cloud_candidates": cloud_count,
        "local_matches": local_count,
        "recommended": len(selected),
    }
    return {
        "query": original_query,
        "intent": intent,
        "items": selected,
        "series_request": all_seasons,
        "retrieval_stats": stats,
        "generated_at": time.time(),
    }


def model_web_candidates(
    service: AgentService,
    target: dict[str, dict[str, Any]],
    terms: list[str],
    query: str,
    *,
    public_url: Callable[[str], str],
) -> dict[str, Any]:
    _check_source_execution()
    client = service.runtime.research.model()
    if not client.available():
        return {"candidates": 0, "urls": []}
    cache_key = hashlib.sha256(
        json.dumps({"query": query, "terms": terms}, ensure_ascii=False, sort_keys=True).encode()
    ).hexdigest()
    cached = service.runtime.cache.get("agent_web_search", cache_key, 7 * 24 * 60 * 60)
    value: dict[str, Any]
    if isinstance(cached, dict):
        value = cached
    else:
        prompt = [
            {
                "role": "system",
                "content": (
                    "你是 AniPlayer 的联网找番研究器。使用联网搜索核对候选，只输出 JSON："
                    '{"items":[{"title":"","original_title":"","year":2026,'
                    '"summary":"","source_url":"https://...","bangumi_id":null,'
                    '"mikan_id":null}]}。最多 4 项。source_url 必须是你实际检索到的公开来源页，'
                    "不要输出内网地址、磁力、服务器路径或未经搜索确认的 URL。"
                    "优先动画正作、官方元数据页和合法公开发布索引；排除真人、MV、广告和无关同名项。"
                ),
            },
            {
                "role": "user",
                "content": f"对话请求：{_clean_text(query, 800)}\n检索词：{json.dumps(terms, ensure_ascii=False)}",
            },
        ]
        try:
            _check_source_execution()
            value = client.chat_json(prompt, max_tokens=1_200, enable_search=True)
            _check_source_execution()
        except InterruptedError:
            raise
        except TypeError:
            _check_source_execution()
            LOG.info("agent model does not expose opt-in web search")
            return {"candidates": 0, "urls": []}
        except Exception as exc:
            _check_source_execution()
            LOG.info("agent model web search unavailable type=%s", type(exc).__name__)
            return {"candidates": 0, "urls": []}
        _source_commit(lambda: service.runtime.cache.set("agent_web_search", cache_key, value))
    urls: list[str] = []
    added = 0
    for raw in value.get("items") or []:
        if not isinstance(raw, dict):
            continue
        title = _clean_text(raw.get("title"), 240)
        if not title:
            continue
        source_url = str(raw.get("source_url") or "").strip()
        try:
            source_url = public_url(source_url)
        except ValueError:
            continue
        score = _score_text(terms, title, raw.get("original_title"), raw.get("summary"))
        if score < 0.12:
            continue
        try:
            subject_id = int(raw.get("bangumi_id") or 0)
        except (TypeError, ValueError):
            subject_id = 0
        try:
            mikan_id = int(raw.get("mikan_id") or 0)
        except (TypeError, ValueError):
            mikan_id = 0
        normalized_title = _normalized(title)
        key = (
            f"bangumi:{subject_id}"
            if subject_id
            else f"web:{hashlib.sha256(normalized_title.encode()).hexdigest()[:20]}"
        )
        if not subject_id:
            matching_key = next(
                (
                    candidate_key
                    for candidate_key, candidate in target.items()
                    if normalized_title
                    and normalized_title
                    in {_normalized(candidate.get("title")), _normalized(candidate.get("original_title"))}
                ),
                "",
            )
            if matching_key:
                key = matching_key
        existing = target.get(key, {})
        citation = {"label": urllib.parse.urlsplit(source_url).hostname or "公开网页", "url": source_url}
        citations = list(existing.get("citations") or [])
        if citation not in citations:
            citations.append(citation)
        target[key] = {
            **existing,
            "key": key,
            "title": existing.get("title") or title,
            "original_title": existing.get("original_title") or _clean_text(raw.get("original_title"), 240),
            "summary": existing.get("summary") or _clean_text(raw.get("summary"), 600),
            "cover": existing.get("cover") or "/static/monitor-hero.png",
            "year": existing.get("year") or service._optional_year(raw.get("year")),
            "rating_score": existing.get("rating_score"),
            "rating_total": existing.get("rating_total"),
            "confidence": round(max(float(existing.get("confidence") or 0), min(0.78, 0.3 + score * 0.42)), 3),
            "reason": existing.get("reason") or "联网搜索发现了与当前对话条件相符的公开候选。",
            "sources": list(dict.fromkeys([*(existing.get("sources") or []), "web"])),
            "locally_available": bool(existing.get("locally_available")),
            "local_bangumi_id": existing.get("local_bangumi_id"),
            "bangumi_subject_id": existing.get("bangumi_subject_id") or subject_id or None,
            "mikan_id": existing.get("mikan_id") or mikan_id or None,
            "citations": citations,
            "_matched_terms": list(dict.fromkeys([*(existing.get("_matched_terms") or []), *terms])),
        }
        urls.append(source_url)
        added += 1
        if added >= AGENT_RECOMMENDATION_LIMIT:
            break
    return {"candidates": added, "urls": list(dict.fromkeys(urls))}


def external_candidates(
    service: AgentService,
    target: dict[str, dict[str, Any]],
    terms: list[str],
    query: str,
    *,
    additional_urls: list[str] | None = None,
    proxy: str | None = None,
    public_url: Callable[[str], str],
    fetch: FetchPage,
) -> dict[str, int]:
    page_count = 0
    source_count = 0
    supplied_urls = list(dict.fromkeys([*_urls_from_text(query), *(additional_urls or [])]))[:10]
    for supplied_url in supplied_urls:
        _check_source_execution()
        try:
            page_url, content_type, content = fetch(
                supplied_url,
                max_bytes=PUBLIC_PAGE_MAX_BYTES,
                accepted_types=(
                    "text/",
                    "application/xhtml+xml",
                    "application/xml",
                    "application/rss+xml",
                    "application/atom+xml",
                    "application/x-bittorrent",
                    "application/octet-stream",
                ),
                proxy=proxy,
            )
        except InterruptedError:
            raise
        except Exception as exc:
            LOG.info("agent external page unavailable type=%s", type(exc).__name__)
            continue
        page_count += 1
        parsed_page = urllib.parse.urlsplit(page_url)
        page_label = parsed_page.hostname or "外部页面"
        sources: list[dict[str, str]] = []
        if page_url.lower().split("?", 1)[0].endswith(".torrent") or content_type == "application/x-bittorrent":
            sources.append({"kind": "torrent", "url": page_url, "label": Path(parsed_page.path).name or page_label})
            page_title = Path(parsed_page.path).stem
        else:
            charset_match = re.search(rb"charset\s*=\s*['\"]?([A-Za-z0-9._-]+)", content[:4096], re.I)
            charset = charset_match.group(1).decode("ascii", "ignore") if charset_match else "utf-8"
            try:
                text = content.decode(charset, "replace")
            except LookupError:
                text = content.decode("utf-8", "replace")
            parser = ListingParser(page_url)
            with suppress(Exception):
                parser.feed(text)
            page_title = _clean_text(parser.title, 240) or page_label
            raw_links = list(parser.links)
            if "xml" in content_type or text.lstrip().startswith(("<?xml", "<rss", "<feed")):
                # 外网页面是攻击者可控输入: DTD/内部实体扩展(billion laughs)
                # 必须整体拒绝, 走统一加固解析器而不是裸 fromstring
                # (安全扫描 2026-10-26 SEC-03; RSS/字幕路径早已同款)。
                with suppress(ET.ParseError, ValueError):
                    root = parse_untrusted_xml(text)
                    for entry in root.iter():
                        _check_source_execution()
                        local_name = entry.tag.rsplit("}", 1)[-1].lower()
                        if local_name not in {"item", "entry"}:
                            continue
                        entry_title = next(
                            (
                                _clean_text(child.text, 240)
                                for child in entry
                                if child.tag.rsplit("}", 1)[-1].lower() == "title" and child.text
                            ),
                            "",
                        )
                        for child in entry.iter():
                            _check_source_execution()
                            child_name = child.tag.rsplit("}", 1)[-1].lower()
                            href = str(child.attrib.get("url") or child.attrib.get("href") or "").strip()
                            if not href and child_name in {"link", "guid"}:
                                href = str(child.text or "").strip()
                            if href:
                                raw_links.append((href, entry_title or "RSS 资源"))
            raw_links.extend((value, "磁力资源") for value in re.findall(r"magnet:\?[^\s<>\"']+", text, re.I))
            seen: set[str] = set()
            for href, label in raw_links[:200]:
                _check_source_execution()
                absolute = urllib.parse.urljoin(page_url, href.strip())
                lower = absolute.lower()
                if lower.startswith("magnet:?"):
                    if absolute in seen or not service._valid_magnet(absolute):
                        continue
                    seen.add(absolute)
                    sources.append({"kind": "magnet", "url": absolute, "label": label or "磁力资源"})
                elif lower.split("?", 1)[0].endswith(".torrent"):
                    try:
                        absolute = public_url(absolute)
                    except ValueError:
                        continue
                    if absolute in seen:
                        continue
                    seen.add(absolute)
                    sources.append(
                        {
                            "kind": "torrent",
                            "url": absolute,
                            "label": label or Path(urllib.parse.urlsplit(absolute).path).name,
                        }
                    )
                if len(sources) >= 24:
                    break
        for source in sources:
            _check_source_execution()
            source_count += 1
            source_text = _clean_text(f"{page_title} {source.get('label')}", 500)
            ranked = sorted(
                (
                    (
                        max(
                            _score_text(terms, source_text),
                            _score_text(
                                [
                                    _clean_text(item.get("title"), 160),
                                    _clean_text(item.get("original_title"), 160),
                                ],
                                source_text,
                            ),
                        ),
                        key,
                    )
                    for key, item in target.items()
                ),
                reverse=True,
            )
            score, key = ranked[0] if ranked else (0.0, "")
            if score < 0.18 or not key:
                key = "external:" + hashlib.sha256(f"{page_url}|{page_title}".encode()).hexdigest()[:20]
                target.setdefault(
                    key,
                    {
                        "key": key,
                        "title": _clean_text(page_title or (terms[0] if terms else "外部资源"), 240),
                        "original_title": "",
                        "summary": "",
                        "cover": "/static/monitor-hero.png",
                        "year": None,
                        "rating_score": None,
                        "rating_total": None,
                        "confidence": 0.42,
                        "reason": f"在你指定的 {page_label} 页面发现了可确认资源。",
                        "sources": ["external"],
                        "locally_available": False,
                        "local_bangumi_id": None,
                        "bangumi_subject_id": None,
                        "mikan_id": None,
                        "citations": [{"label": page_label, "url": page_url}],
                    },
                )
            item = target[key]
            item["sources"] = list(dict.fromkeys([*(item.get("sources") or []), "external"]))
            item.setdefault("_external_sources", []).append(source)
            citation = {"label": page_label, "url": page_url}
            if citation not in item.setdefault("citations", []):
                item["citations"].append(citation)
            item["confidence"] = round(max(float(item.get("confidence") or 0), min(0.9, 0.4 + score * 0.48)), 3)
    return {"pages": page_count, "sources": source_count}


def local_candidates(
    service: AgentService,
    target: dict[str, dict[str, Any]],
    terms: list[str],
    intent: dict[str, Any],
) -> None:
    payload = service.runtime.research.catalog.snapshot(False, False)
    media_index = service._media_items_by_subject()
    year_from = intent.get("year_from")
    year_to = intent.get("year_to")
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        bangumi = _as_dict(item.get("bangumi_tv"))
        subject = _as_dict(bangumi.get("subject"))
        title = _clean_text(item.get("series_title") or item.get("title") or item.get("raw_title"), 240)
        # v0 subject 的字段是 date; air_date 只存在于旧版/legacy 形态, 双取兜底
        year = service._optional_year(str(subject.get("date") or subject.get("air_date") or "")[:4])
        if year_from and year and year < year_from:
            continue
        if year_to and year and year > year_to:
            continue
        if (
            isinstance(intent.get("completed"), bool)
            and bool(item.get("official_completed")) != intent["completed"]
        ):
            continue
        score = _score_text(
            terms,
            title,
            item.get("raw_title"),
            subject.get("name"),
            subject.get("name_cn"),
            subject.get("summary"),
        )
        if score < 0.16:
            continue
        subject_id = int(subject.get("id") or 0)
        key = f"bangumi:{subject_id}" if subject_id else f"local:{item.get('id')}"
        playable, play_note = service._local_playability(item, subject_id, media_index)
        locally_available = playable > 0
        rating = _as_dict(subject.get("rating"))
        existing = target.get(key, {})
        sources = list(
            dict.fromkeys([*(existing.get("sources") or []), "local", *(("bangumi",) if subject_id else ())])
        )
        citations = list(existing.get("citations") or [])
        citation = {"label": "Bangumi", "url": f"https://bangumi.tv/subject/{subject_id}"}
        if subject_id and citation not in citations:
            citations.append(citation)
        target[key] = {
            **existing,
            "key": key,
            "title": existing.get("title") or title,
            "original_title": existing.get("original_title")
            or _clean_text(subject.get("name") or item.get("raw_title"), 240),
            "summary": existing.get("summary") or _clean_text(subject.get("summary"), 600),
            "cover": existing.get("cover") or service._cover(item, subject),
            "year": existing.get("year") or year,
            "rating_score": existing.get("rating_score") or rating.get("score"),
            "rating_total": existing.get("rating_total") or rating.get("total"),
            "confidence": round(max(float(existing.get("confidence") or 0), min(0.99, 0.42 + score * 0.55)), 3),
            "reason": existing.get("reason")
            or (
                f"本地片库可直接播放（{play_note}）。"
                if locally_available
                else "已在片库订阅，但还没有可播放的集数。"
            ),
            "sources": sources,
            "locally_available": bool(existing.get("locally_available")) or locally_available,
            "local_note": existing.get("local_note") or play_note,
            "local_bangumi_id": int(item.get("id") or 0),
            "bangumi_subject_id": existing.get("bangumi_subject_id") or subject_id or None,
            "mikan_id": existing.get("mikan_id"),
            "citations": citations,
            "_matched_terms": list(
                dict.fromkeys(
                    [
                        *(existing.get("_matched_terms") or []),
                        *[
                            term
                            for term in terms
                            if _score_text(
                                [term],
                                title,
                                item.get("raw_title"),
                                subject.get("name"),
                                subject.get("name_cn"),
                                subject.get("summary"),
                            )
                            >= 0.16
                        ],
                    ]
                )
            ),
        }


def mikan_candidates(service: AgentService, target: dict[str, dict[str, Any]], term: str) -> None:
    try:
        payload = service.runtime.research.metadata.search_mikan(term)
    except Exception as exc:
        LOG.info("agent Mikan search unavailable term=%s type=%s", term[:40], type(exc).__name__)
        return
    for item in payload.get("items") or []:
        if not isinstance(item, dict):
            continue
        mikan_id = int(item.get("id") or 0)
        title = _clean_text(item.get("title"), 240)
        bangumi = _as_dict(item.get("bangumi"))
        subject_id = int(bangumi.get("id") or 0)
        key = f"bangumi:{subject_id}" if subject_id else f"mikan:{mikan_id}"
        if not subject_id:
            normalized_title = _normalized(title)
            matching_key = next(
                (
                    candidate_key
                    for candidate_key, candidate in target.items()
                    if normalized_title
                    and normalized_title
                    in {
                        _normalized(candidate.get("title")),
                        _normalized(candidate.get("original_title")),
                    }
                ),
                "",
            )
            if matching_key:
                key = matching_key
        score = _score_text([term], title, bangumi.get("name"), bangumi.get("name_cn"))
        existing = target.get(key, {})
        citation = {"label": "Mikan", "url": f"https://mikanani.me/Home/Bangumi/{mikan_id}"}
        sources = list(dict.fromkeys([*(existing.get("sources") or []), "mikan"]))
        citations = list(existing.get("citations") or [])
        if citation not in citations:
            citations.append(citation)
        target[key] = {
            **existing,
            "key": key,
            "title": existing.get("title") or title,
            "original_title": existing.get("original_title") or "",
            "summary": existing.get("summary") or "",
            "cover": existing.get("cover") or service._mikan_cover(item),
            "year": existing.get("year"),
            "rating_score": existing.get("rating_score") or bangumi.get("score") or bangumi.get("rating_score"),
            "rating_total": existing.get("rating_total") or bangumi.get("total") or bangumi.get("rating_total"),
            "confidence": round(max(float(existing.get("confidence") or 0), 0.45 + score * 0.45), 3),
            "reason": existing.get("reason") or "Mikan 有可继续查看字幕组的作品条目。",
            "sources": sources,
            "locally_available": bool(existing.get("locally_available")),
            "local_bangumi_id": existing.get("local_bangumi_id"),
            "bangumi_subject_id": existing.get("bangumi_subject_id") or subject_id or None,
            "mikan_id": mikan_id,
            "citations": citations,
            "_matched_terms": list(dict.fromkeys([*(existing.get("_matched_terms") or []), term])),
        }


def bangumi_candidates(service: AgentService, target: dict[str, dict[str, Any]], term: str) -> None:
    try:
        payload = service.runtime.research.metadata.search_subject(term)
    except Exception as exc:
        LOG.info("agent Bangumi search unavailable term=%s type=%s", term[:40], type(exc).__name__)
        return
    rows = payload.get("data") if isinstance(payload, dict) else []
    for item in (rows or [])[:12]:
        if not isinstance(item, dict):
            continue
        subject_id = int(item.get("id") or 0)
        if not subject_id:
            continue
        key = f"bangumi:{subject_id}"
        title = _clean_text(item.get("name_cn") or item.get("name"), 240)
        rating = _as_dict(item.get("rating"))
        images = _as_dict(item.get("images"))
        score = _score_text([term], title, item.get("name"), item.get("summary"))
        existing = target.get(key, {})
        citation = {"label": "Bangumi", "url": f"https://bangumi.tv/subject/{subject_id}"}
        citations = list(existing.get("citations") or [])
        if citation not in citations:
            citations.append(citation)
        target[key] = {
            **existing,
            "key": key,
            "title": existing.get("title") or title,
            "original_title": existing.get("original_title") or _clean_text(item.get("name"), 240),
            "summary": existing.get("summary") or _clean_text(item.get("summary"), 600),
            "cover": existing.get("cover")
            or service._cached_cover(images.get("large") or images.get("common") or images.get("medium")),
            "year": existing.get("year") or service._optional_year(str(item.get("date") or "")[:4]),
            "rating_score": existing.get("rating_score") or rating.get("score"),
            "rating_total": existing.get("rating_total") or rating.get("total"),
            "confidence": round(max(float(existing.get("confidence") or 0), 0.38 + score * 0.5), 3),
            "reason": existing.get("reason") or "Bangumi 元数据与检索条件相符。",
            "sources": list(dict.fromkeys([*(existing.get("sources") or []), "bangumi"])),
            "locally_available": bool(existing.get("locally_available")),
            "local_bangumi_id": existing.get("local_bangumi_id"),
            "bangumi_subject_id": subject_id,
            "mikan_id": existing.get("mikan_id"),
            "citations": citations,
            "_matched_terms": list(dict.fromkeys([*(existing.get("_matched_terms") or []), term])),
        }


def cover(service: AgentService, item: dict[str, Any], subject: dict[str, Any]) -> str:
    images = _as_dict(subject.get("images"))
    return service._cached_cover(
        item.get("cover")
        or item.get("cover_remote")
        or subject.get("image")
        or images.get("large")
        or images.get("common")
        or images.get("medium")
    )


def mikan_cover(service: AgentService, item: dict[str, Any]) -> str:
    return service._cached_cover(
        item.get("cover") or item.get("image_local") or item.get("image") or item.get("cover_remote")
    )


def cached_cover(runtime: AgentRuntime, value: Any) -> str:
    remote = str(value or "")
    if not remote:
        return "/static/monitor-hero.png"
    return str(runtime.research.covers.cached_url(remote) or remote)

"""Find, filter and rank releases while preserving execution checkpoints."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import urllib.parse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from contextvars import copy_context
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..capabilities.agent import AgentRuntime
from . import download_target as targets
from .builtin_tools import extract_subject_aliases
from .execution_scope import _SOURCE_CHECK, FetchPage, _check_source_execution, _source_commit
from .limits import PUBLIC_PAGE_MAX_BYTES
from .network import SafeLinkParser as _LinkParser
from .presentation import _as_dict, _as_dict_list, _clean_text
from .recommendations import positive_id
from .release_selection import rank_fallback_magnets
from .work_identity import _score_text

if TYPE_CHECKING:
    from ..services.agent import AgentService

LOG = logging.getLogger("ab_monitor.agent")


def resource_sites(runtime: AgentRuntime) -> list[str]:
    defaults = ["https://bangumi.moe/", "https://acg.rip/", "https://share.dmhy.org/"]
    store = runtime.configuration
    try:
        value = _as_dict(store.private_payload().get("ai")).get("resource_sites")
    except Exception:
        return defaults
    sites = [_clean_text(item, 320) for item in value or [] if _clean_text(item, 320)]
    return sites[:12] or defaults


def discover_sources(
    service: AgentService,
    proposal: dict[str, Any],
    job_id: str,
    *,
    token: str = '',
) -> dict[str, Any]:
    check = service.jobs.execution.execution_context(job_id, token).checkpoint if token else None
    marker = _SOURCE_CHECK.set(check)
    try:
        _check_source_execution()
        result = service._discover_sources_impl(proposal, job_id, token=token)
        _check_source_execution()
        return result
    finally:
        _SOURCE_CHECK.reset(marker)


def discover_sources_impl(
    service: AgentService,
    proposal: dict[str, Any],
    job_id: str,
    *,
    token: str = '',
) -> dict[str, Any]:
    title = _clean_text(proposal.get("title"), 240)
    original_title = _clean_text(proposal.get("original_title"), 240)
    terms = list(dict.fromkeys(item for item in (title, original_title) if item))
    # 冷门番强化: 发布名常与中文译名完全不同(日文原名/罗马音/简称)。
    # 有 bangumi 关联时取条目别名并入查询词(去重封顶), 各资源站都会尝试。
    subject_id = proposal.get("bangumi_subject_id")
    if subject_id:
        try:
            _check_source_execution()
            subject = service.runtime.research.metadata.subject(int(subject_id), False) or {}
            if proposal.get("target_scope") and positive_id(subject.get("eps")):
                proposal["target_scope"]["total"] = positive_id(subject["eps"])
            aliases = extract_subject_aliases(subject)
            foreign = subject.get("name") if isinstance(subject.get("name"), str) else ""
            for variant in (foreign, *aliases):
                _check_source_execution()
                variant = _clean_text(variant, 120)
                if variant and variant not in terms:
                    terms.append(variant)
        except InterruptedError:
            raise
        except Exception as exc:
            LOG.info("alias enrichment unavailable subject=%s type=%s", subject_id, type(exc).__name__)
        terms = terms[:4]
    sites = service._resource_sites()
    candidates: list[dict[str, str]] = []
    audit: list[dict[str, Any]] = []
    for index, site in enumerate(sites):
        _check_source_execution()
        label = urllib.parse.urlsplit(site.replace("{query}", "search")).hostname or "资源站"
        service.jobs.execution.progress(
            job_id,
            token=token,
            percent=min(64, 20 + index * max(1, 42 // max(1, len(sites)))),
            message=f"正在查询 {label}...",
        )
        try:
            _check_source_execution()
            found = service._search_resource_site(site, terms)
            candidates.extend(
                {
                    **source,
                    "site": source.get("site") or label,
                    "site_priority": str(index),
                }
                for source in found
            )
            audit.append(
                {
                    "source": label,
                    "status": "checked",
                    "candidates": len(found),
                    "detail": "已按标题、清晰度与中文字幕要求筛选。",
                }
            )
        except InterruptedError:
            raise
        except Exception as exc:
            LOG.info("agent resource site unavailable host=%s type=%s", label, type(exc).__name__)
            # 详情带真实原因(ValueError 承载的是业务文案, 其余异常截取
            # 消息): 「站点暂时不可用(页面返回 HTTP 404)」才可诊断,
            # 只给类型名等于把每次排障都逼成生产取证。
            audit.append(
                {
                    "source": label,
                    "status": "unavailable",
                    "candidates": 0,
                    "detail": f"站点暂时不可用（{_clean_text(exc, 160)}），已继续下一站。",
                }
            )
        service.jobs.execution.progress(job_id, token=token, extra={"result": {"source_audit": audit}})
    target_season = service._optional_season(proposal.get("target_season"))
    selected, relaxed_720p = targets.select_card(service, proposal, candidates, terms, target_season)
    if selected:
        selected_hosts = {str(source.get("site") or "") for source in selected}
        for row in audit:
            _check_source_execution()
            if row["source"] in selected_hosts:
                row["status"] = "selected"
                row["detail"] = (
                    "严格 1080p+中文门槛无合格资源，已回退接受 720p 简中发布。"
                    if relaxed_720p
                    else "已选用该站点中符合目标范围的候选资源。"
                )
        return {"sources": selected, "_audit": audit, "relaxed_720p": relaxed_720p}
    service.jobs.execution.progress(
        job_id, token=token, percent=70, message="已配置资源站未找到合格资源，正在进行一次通用联网补查..."
    )
    _check_source_execution()
    generic = [
        {**source, "site": source.get("site") or "通用联网补查", "site_priority": str(len(sites))}
        for source in service._generic_source_search(terms)
    ]
    candidates.extend(generic)
    audit.append(
        {
            "source": "通用联网补查",
            "status": "checked",
            "candidates": len(generic),
            "detail": "仅检查模型返回的公网索引页，仍使用相同的资源硬性门槛。",
        }
    )
    service.jobs.execution.progress(job_id, token=token, extra={"result": {"source_audit": audit}})
    selected, relaxed_720p = targets.select_card(service, proposal, candidates, terms, target_season)
    if not selected:
        raise ValueError(
            "已查询所有配置资源站和通用联网来源，没有找到符合标题与中文字幕要求的可靠资源"
            "（含 720p 简中回退）"
        )
    audit[-1]["status"] = "selected"
    audit[-1]["detail"] = (
        "配置站点均未命中，通用联网补查找到了符合硬性门槛的资源。"
        if not relaxed_720p
        else "配置站点与通用联网补查均无 1080p+中文资源，回退接受 720p 简中发布。"
    )
    return {"sources": selected, "_audit": audit, "relaxed_720p": relaxed_720p}


def discover_source(service: AgentService, proposal: dict[str, Any], job_id: str) -> dict[str, Any]:
    """Backward-compatible single-source view used by older callers/tests."""
    value = service._discover_sources(proposal, job_id)
    sources = _as_dict_list(value.get("sources"))
    return {**(sources[0] if sources else {}), "_audit": value.get("_audit") or []}


def web_resource_search(
    service: AgentService,
    query: str,
    *,
    pool_factory: Callable[..., ThreadPoolExecutor],
) -> list[dict[str, str]]:
    """Parallel validated search across every configured resource site.

        Agent 的"任意网站找种"主通道: 复用与后台追踪任务完全相同的站点
        适配器与校验(bangumi.moe API, dmhy RSS, acg.rip 页面及其它管理员
        配置站点), 返回归一化的 magnet/torrent 候选。
        """
    _check_source_execution()
    terms = [term for term in (query.strip(),) if term]
    if not terms:
        return []
    sites = service._resource_sites()
    results: dict[str, list[dict[str, str]]] = {}

    def run(site: str) -> None:
        try:
            _check_source_execution()
            found = service._search_resource_site(site, terms)
            _check_source_execution()
        except InterruptedError:
            raise
        except Exception as exc:
            _check_source_execution()
            LOG.info("agent web resource site unavailable host=%s type=%s", site, type(exc).__name__)
            return
        label = urllib.parse.urlsplit(site.replace("{query}", "search")).hostname or site
        results[site] = [{**source, "site": source.get("site") or label, "site_priority": str(sites.index(site))} for source in found]

    with pool_factory(max_workers=min(4, max(1, len(sites)))) as pool:
        futures = [pool.submit(copy_context().run, run, site) for site in sites]
        for future in futures:
            future.result()
    _check_source_execution()
    return targets.merge_sites([results.get(site, []) for site in sites])[:24]


def search_resource_site(
    service: AgentService,
    site: str,
    terms: list[str],
    *,
    fetch: FetchPage,
) -> list[dict[str, str]]:
    title = terms[0] if terms else ""
    parsed = urllib.parse.urlsplit(site.replace("{query}", "search"))
    host = (parsed.hostname or "").lower()
    proxy = service.runtime.research.public_proxy()
    queries = list(dict.fromkeys(term for term in terms[:3] if term)) or [title]
    cache_key = hashlib.sha256(f"v2|{site}|{'|'.join(queries)}".encode()).hexdigest()
    cached = service.runtime.cache.get("agent_resource_search", cache_key, 30 * 60)
    if isinstance(cached, list):
        return [dict(item) for item in cached if isinstance(item, dict)]
    sources: list[dict[str, str]] = []
    if host == "animetosho.org" or host.endswith(".animetosho.org"):
        # AnimeTosho: Nyaa/TokyoTosho 的镜像与聚合, 冷门与生肉资源覆盖广;
        # 需要代理时走 agent_web 路由。旧 JSON API(/search.json)已于
        # 2026-10 前后下线(恒 404), 改走 HTML 搜索页: 每行「带标题的
        # /view/ 链接 + 无文字的 nyaa .torrent / magnet 链接」, 按行
        # 配对把发布标题赋给同行的下载链接。
        for query in queries:
            _check_source_execution()
            if "{query}" in site:
                # 尊重管理员配置的站点模板(存量配置形如 /search?q={query})。
                search_url = site.replace("{query}", urllib.parse.quote_plus(query))
            else:
                search_url = "https://animetosho.org/search/?" + urllib.parse.urlencode({"q": query})
            sources.extend(service._sources_from_animetosho_page(search_url, proxy=proxy, site=host))
    elif host == "bangumi.moe" or host.endswith(".bangumi.moe"):
        endpoint = urllib.parse.urljoin(site, "/api/v2/torrent/search")
        for query in queries:
            _check_source_execution()
            body = json.dumps({"query": query, "p": 1}, ensure_ascii=False).encode("utf-8")
            _url, _kind, content = fetch(
                endpoint,
                max_bytes=PUBLIC_PAGE_MAX_BYTES,
                accepted_types=("application/json", "text/json", "text/plain"),
                method="POST",
                data=body,
                headers={"Content-Type": "application/json"},
                proxy=proxy,
            )
            try:
                payload = json.loads(content.decode("utf-8", "replace"))
            except json.JSONDecodeError as exc:
                # 拦截页/错误页是 HTML: 裸 JSONDecodeError 对管理员毫无
                # 信息量, 转成可读的业务错误(audit 会带上这段文案)。
                raise ValueError("站点返回了非 JSON 内容（可能被拦截页或错误页替换）") from exc
            for row in _as_dict_list(_as_dict(payload).get("torrents"))[:80]:
                _check_source_execution()
                magnet = str(row.get("magnet") or "")
                if service._valid_magnet(magnet):
                    sources.append(
                        {
                            "kind": "magnet",
                            "url": magnet,
                            "label": _clean_text(row.get("title"), 500),
                            "site": host,
                        }
                    )
    else:
        search_urls: list[str] = []
        for query in queries:
            _check_source_execution()
            if "{query}" in site:
                search_urls.append(site.replace("{query}", urllib.parse.quote_plus(query)))
            elif host == "share.dmhy.org" or host.endswith(".share.dmhy.org"):
                search_urls.append(
                    urllib.parse.urljoin(site, "/topics/rss/rss.xml") + "?" + urllib.parse.urlencode({"keyword": query})
                )
            elif host == "acg.rip" or host.endswith(".acg.rip"):
                search_urls.append(urllib.parse.urljoin(site, "/") + "?" + urllib.parse.urlencode({"term": query}))
            else:
                search_urls.append(site)
                break
        for search_url in dict.fromkeys(search_urls):
            _check_source_execution()
            sources.extend(
                service._sources_from_search_url(
                    search_url,
                    terms,
                    proxy=proxy,
                    follow_details=host.endswith("acg.rip"),
                )
            )
    normalized = [source for source in sources if source.get("kind") in {"magnet", "torrent"} and source.get("url")]
    _check_source_execution()
    _source_commit(lambda: service.runtime.cache.set("agent_resource_search", cache_key, normalized[:80]))
    return normalized[:80]


def sources_from_animetosho_page(
    service: AgentService,
    url: str,
    *,
    proxy: str | None,
    site: str,
    fetch: FetchPage,
) -> list[dict[str, str]]:
    """解析 AnimeTosho HTML 搜索页, 按行把发布标题配给下载链接。

        页面每行的结构固定: 带标题文字的 animetosho/view 链接 → (nyaa view)
        → 无文字的 nyaa .torrent 下载链接 → 无文字的 magnet 链接。HTMLParser
        保序, 因此「最近一个带文字的 view 链接标题」就是同行下载链接的发布名;
        该标题会继续进入 _resource_matches_title 的标题门禁, 丢标题等于整行
        候选作废。磁力 href 经 HTMLParser 已实体解码(&amp; → &)。
        """
    _page_url, _content_type, content = fetch(
        url,
        max_bytes=PUBLIC_PAGE_MAX_BYTES,
        accepted_types=("text/",),
        proxy=proxy,
    )
    text = content.decode("utf-8", "replace")
    parser = _LinkParser()
    with suppress(Exception):
        parser.feed(text)
    sources: list[dict[str, str]] = []
    seen: set[str] = set()
    current_title = ""
    for href, label in parser.links:
        _check_source_execution()
        absolute = urllib.parse.urljoin(url, href.strip())
        lowered = absolute.lower()
        if "animetosho.org/view/" in lowered:
            if label:
                current_title = _clean_text(label, 500)
            continue
        if lowered.startswith("magnet:?"):
            if not service._valid_magnet(absolute) or absolute in seen:
                continue
            seen.add(absolute)
            sources.append(
                {"kind": "magnet", "url": absolute, "label": current_title or "磁力资源", "site": site}
            )
        elif lowered.split("?", 1)[0].endswith(".torrent"):
            if absolute in seen:
                continue
            seen.add(absolute)
            sources.append(
                {
                    "kind": "torrent",
                    "url": absolute,
                    "label": current_title or Path(urllib.parse.urlsplit(absolute).path).name,
                    "site": site,
                }
            )
        if len(sources) >= 80:
            break
    return sources


def sources_from_search_url(
    service: AgentService,
    url: str,
    terms: list[str],
    *,
    proxy: str | None,
    follow_details: bool = False,
    fetch: FetchPage,
) -> list[dict[str, str]]:
    target: dict[str, dict[str, Any]] = {
        "candidate": {
            "key": "candidate",
            "title": terms[0] if terms else "",
            "original_title": terms[1] if len(terms) > 1 else "",
            "sources": [],
            "citations": [],
            "confidence": 0.8,
        }
    }
    _check_source_execution()
    service._external_candidates(target, terms, "", additional_urls=[url], proxy=proxy)
    sources = [dict(item) for item in _as_dict_list(target["candidate"].get("_external_sources"))]
    if not follow_details:
        return sources
    try:
        page_url, _content_type, content = fetch(
            url,
            max_bytes=PUBLIC_PAGE_MAX_BYTES,
            accepted_types=("text/", "application/xhtml+xml"),
            proxy=proxy,
        )
        text = content.decode("utf-8", "replace")
        parser = _LinkParser()
        parser.feed(text)
        # ACG.RIP renders the release title and torrent download as two
        # adjacent links. The download link only contains an icon, so the
        # generic page parser cannot associate it with the anime title.
        # A numeric detail route has a stable same-origin ``.torrent``
        # counterpart; preserve the visible release title while deriving
        # that constrained download URL.
        search_host = (urllib.parse.urlsplit(page_url).hostname or "").lower()
        if search_host == "acg.rip" or search_host.endswith(".acg.rip"):
            for href, label in parser.links:
                _check_source_execution()
                absolute = urllib.parse.urljoin(page_url, href)
                parsed_link = urllib.parse.urlsplit(absolute)
                detail_match = re.fullmatch(r"/t/(\d+)", parsed_link.path)
                if (
                    detail_match
                    and (parsed_link.hostname or "").lower() == search_host
                    and _score_text(terms, label) >= 0.18
                ):
                    sources.append(
                        {
                            "kind": "torrent",
                            "url": urllib.parse.urljoin(
                                page_url,
                                f"/t/{detail_match.group(1)}.torrent",
                            ),
                            "label": _clean_text(label, 500),
                            "site": search_host,
                        }
                    )
            if sources:
                deduplicated: dict[str, dict[str, str]] = {}
                for source in sources:
                    # The generic parser may have seen the icon-only
                    # ``.torrent`` link first. Prefer the later ACG.RIP
                    # detail-route result because it carries the actual
                    # release title used by quality and season filters.
                    _check_source_execution()
                    deduplicated[str(source.get("url") or "")] = source
                return list(deduplicated.values())
        details = []
        for href, label in parser.links:
            _check_source_execution()
            absolute = urllib.parse.urljoin(page_url, href)
            if re.search(r"/t/\d+", urllib.parse.urlsplit(absolute).path) and _score_text(terms, label) >= 0.18:
                details.append(absolute)
            if len(details) >= 6:
                break
        if details:
            _check_source_execution()
            service._external_candidates(target, terms, "", additional_urls=details, proxy=proxy)
            sources = [dict(item) for item in _as_dict_list(target["candidate"].get("_external_sources"))]
    except InterruptedError:
        raise
    except Exception as exc:
        LOG.info("agent resource detail scan unavailable type=%s", type(exc).__name__)
    return sources


def generic_source_search(
    service: AgentService,
    terms: list[str],
    *,
    public_url: Callable[[str], str],
) -> list[dict[str, str]]:
    client = service.runtime.research.model()
    if not client.available() or not terms:
        return []
    prompt = [
        {
            "role": "system",
            "content": (
                "使用联网搜索查找指定动画的公开 BT 发布索引页。只输出 JSON："
                '{"urls":["https://..."]}，最多 6 个页面。优先包含 1080p 及以上和中文'
                "字幕的可靠发布页，不输出磁力、内网地址、网盘或猜测网址。"
            ),
        },
        {"role": "user", "content": "作品标题：" + " / ".join(terms)},
    ]
    try:
        _check_source_execution()
        value = client.chat_json(prompt, max_tokens=700, enable_search=True)
    except InterruptedError:
        raise
    except Exception as exc:
        LOG.info("agent generic source search unavailable type=%s", type(exc).__name__)
        return []
    urls: list[str] = []
    for raw in value.get("urls") or []:
        _check_source_execution()
        try:
            urls.append(public_url(str(raw)))
        except ValueError:
            continue
    if not urls:
        return []
    target: dict[str, dict[str, Any]] = {
        "candidate": {
            "key": "candidate",
            "title": terms[0],
            "original_title": terms[1] if len(terms) > 1 else "",
            "sources": [],
            "citations": [],
            "confidence": 0.8,
        }
    }
    proxy = service.runtime.research.public_proxy()
    _check_source_execution()
    service._external_candidates(target, terms, "", additional_urls=urls[:6], proxy=proxy)
    return [dict(item) for item in _as_dict_list(target["candidate"].get("_external_sources"))]


def optional_season(value: Any) -> int | None:
    try:
        season = int(value)
    except (TypeError, ValueError):
        return None
    return season if 1 <= season <= 99 else None


def collection_fallback_filters(filters: list[str]) -> list[str]:
    collection_patterns = {
        r"\d+-\d+",
        r"\d+[-~]\d+",
        r"\d+\s*[-~\uff5e]\s*\d+",
    }
    return [item for item in filters if re.sub(r"\s+", "", item) not in collection_patterns]


def select_source(
    service: AgentService,
    candidates: list[dict[str, str]],
    terms: list[str],
    *,
    target_season: int | None = None,
    allow_collections: bool = False,
) -> dict[str, str]:
    selected = service._select_sources(
        candidates,
        terms,
        target_season=target_season,
        allow_collections=allow_collections,
    )
    if not selected:
        # 无 1080p+中文合格资源时回退接受 720p 简中(用户指定)。
        selected = service._select_sources(
            candidates,
            terms,
            target_season=target_season,
            allow_collections=allow_collections,
            relax_720p=True,
        )
    return dict(selected[0]) if selected else {}


def select_sources(
    service: AgentService,
    candidates: list[dict[str, str]],
    terms: list[str],
    *,
    target_season: int | None = None,
    allow_collections: bool = False,
    relax_720p: bool = False,
    trial_alternatives: bool = False,
) -> list[dict[str, str]]:
    ranked: list[tuple[float, str, dict[str, str]]] = []
    requirements = service.runtime.subscriptions.requirements()
    filters = service.runtime.subscriptions.filters()
    reject = service.runtime.source_rules.rejections
    quality_score = service.runtime.source_rules.quality
    for source in candidates:
        label = _clean_text(source.get("label"), 500)
        if not service._resource_matches_title(label, terms):
            continue
        title_score = _score_text(terms, label)
        if title_score < 0.18:
            continue
        if not service._resource_matches_season(label, target_season):
            continue
        episode_key = service._source_episode_key(source)
        is_collection = episode_key.startswith("batch:")
        if is_collection and not allow_collections:
            continue
        raw_episode = episode_key.split(":", 1)[-1] if ":" in episode_key else "1"
        try:
            parsed_value = float(raw_episode)
            parsed_episode: float | int = int(parsed_value) if parsed_value.is_integer() else parsed_value
        except (TypeError, ValueError):
            parsed_episode = 1
        if callable(reject):
            effective_requirements = requirements
            effective_filters = filters
            if is_collection and allow_collections:
                effective_requirements = f"{requirements}\n\u5408\u96c6\u53ef\u63a5\u53d7"
                effective_filters = service._collection_fallback_filters(filters)
            if relax_720p:
                # 回退轮: 接受 720p 简中(字幕要求不放宽), 并放开管理员排除
                # 词中的分辨率项(默认含「720」, 不放开会拦死全部回退候选)。
                effective_requirements = f"{effective_requirements}\n无 1080p 时 720p 可接受"
                effective_filters = [
                    item for item in effective_filters if not re.search(r"(?:480|720)\s*p?", item, re.I)
                ]
            if reject(
                {
                    "name": label,
                    "episode": parsed_episode,
                    "episode_label": raw_episode,
                    "is_collection": False if allow_collections else is_collection,
                },
                effective_requirements,
                effective_filters,
            ):
                continue
        normalized = label.lower()
        score = title_score
        if callable(quality_score):
            score += max(-0.5, min(0.5, float(quality_score({"name": label})) / 100))
        score += 0.22 if re.search(r"(?:2160|4k|1080)[pi]?", normalized) else 0.0
        score += 0.18 if re.search(r"(?:简|chs|gb|sc|简中|简繁)", normalized, re.I) else 0.0
        score += 0.08 if re.search(r"(?:繁|cht|big5|tc)", normalized, re.I) else 0.0
        score -= 0.45 if re.search(r"(?:raw|无字幕|720p|480p)", normalized, re.I) else 0.0
        if is_collection and allow_collections:
            score += 0.28
        else:
            score -= 0.18 if re.search(r"(?:合集|batch|01[-~]12)", normalized, re.I) else 0.0
        try:
            site_priority = max(0, int(source.get("site_priority") or 0))
        except (TypeError, ValueError):
            site_priority = len(service._resource_sites())
        score += max(0.0, 0.18 - 0.06 * site_priority)
        ranked.append((score, episode_key, source))
    ranked.sort(key=lambda item: item[0], reverse=True)
    selected: dict[str, dict[str, str]] = {}
    for score, episode_key, source in ranked:
        dedup_key = f"{episode_key}#{service._source_identity(source)}" if trial_alternatives or (allow_collections and episode_key.startswith("batch:")) else episode_key
        if score < 0.42 or dedup_key in selected:
            continue
        selected[dedup_key] = dict(source)
    return list(selected.values())[:64]


def fallback_magnet_candidates(query: str, candidates: list[dict[str, str]], limit: int = 2) -> list[dict[str, Any]]:
    """兜底磁力: 委托 release_selection 优先全季合集并显式标注覆盖范围。"""
    return rank_fallback_magnets(
        query, candidates, score_text=_score_text, clean_text=_clean_text, limit=limit,
    )


def source_episode_key(runtime: AgentRuntime, source: dict[str, Any]) -> str:
    label = _clean_text(source.get("label"), 500)
    span_parser = runtime.source_rules.span
    if callable(span_parser):
        span = span_parser(label)
        if span:
            return f"batch:{int(span[0])}-{int(span[1])}"
    bracketed_span = re.search(
        r"[\[\(\u3010]\s*0*(\d{1,3})\s*[-~\uff5e]\s*0*(\d{1,3})(?=\s*(?:tv|\u5168\u96c6|\u5408\u96c6|\]|\)|\u3011))",
        label,
        re.I,
    )
    if bracketed_span:
        first, last = (int(bracketed_span.group(1)), int(bracketed_span.group(2)))
        if 1 <= first <= last <= 999:
            return f"batch:{first}-{last}"
    special_parser = runtime.source_rules.special
    if callable(special_parser):
        special = special_parser(label)
        if special is not None:
            return f"sp:{float(special):g}"
    label_parser = runtime.source_rules.label
    if callable(label_parser):
        episode = label_parser(label)
        if episode:
            return f"tv:{episode}"
    number_parser = runtime.source_rules.episode
    if callable(number_parser):
        numeric_episode = number_parser(label)
        if numeric_episode is not None:
            return f"tv:{float(numeric_episode):g}"
    # Some public indexes omit the usual dash/brackets and use
    # "Title 02 1080p". Keep this fallback anchored to a quality marker so
    # years, codec bit depth and resolutions cannot become episode numbers.
    compact_match = re.search(
        r"(?:^|\s|[-_])(?P<episode>\d{1,3}(?:\.\d+)?)\s*"
        r"(?=\[?(?:(?:2160|1080|720|480)[pi]?|4k|hevc|avc|chs|cht|gb|sc|tc)\b)",
        label,
        re.I,
    )
    if compact_match:
        return f"tv:{float(compact_match.group('episode')):g}"
    return "single"


def source_identity(source: dict[str, Any]) -> str:
    url = str(source.get("url") or "").strip()
    if not url:
        return ""
    if url.lower().startswith("magnet:?"):
        parsed = urllib.parse.urlsplit(url)
        xt_values = urllib.parse.parse_qs(parsed.query).get("xt") or []
        btih = next((item.rsplit(":", 1)[-1].lower() for item in xt_values if "urn:btih:" in item.lower()), "")
        if btih:
            return f"btih:{btih}"
    normalized_url = urllib.parse.urlunsplit(urllib.parse.urlsplit(url)._replace(fragment=""))
    return "url:" + hashlib.sha256(normalized_url.encode("utf-8")).hexdigest()

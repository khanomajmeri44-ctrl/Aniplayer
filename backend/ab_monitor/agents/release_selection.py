"""General release-scope classification and full-season-aware candidate ranking.

Extracted from ``services/agent.py`` and ``agents/builtin_tools.py`` so both
``search_resources`` and ``download_best_release`` share one mechanism for:
- distinguishing full-season batch packs from single-episode releases;
- detecting whether the user asked for a specific episode vs a whole season;
- ranking fallback magnets so full-season packs are preferred over stray single
  episodes and single-episode fallbacks are explicitly labeled with warnings.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

_BATCH_RANGE_RE = re.compile(
    r"(?:[\[\(\u3010\s_-]|^)(?:EP?)?0*(\d{1,3})\s*[-~\uff5e\u2013\u2014]\s*(?:EP?)?0*(\d{1,3})"
    r"(?=\s*(?:END|FIN|TV|\u8bdd|\u8a71|\u96c6|\u5168\u96c6|\u5408\u96c6|\u5b8c\u7ed3|\u5b8c\u7d50|\]|\)|\u3011|$|\s))",
    re.I,
)
_BATCH_KEYWORD_RE = re.compile(
    r"(?:\u5168\s*\d{1,3}\s*[\u96c6\u8bdd\u8a71]|\u5168\u96c6|\u5408\u96c6|\u5168\u5b63|"
    r"\u6574\u5b63|\u5b8c\u6574\u7248|\u603b\u96c6\u5305|\b(?:batch|complete|full[\s._-]*season|all[\s._-]*episodes?)\b)",
    re.I,
)
_BDRIP_PACK_RE = re.compile(r"\b(?:bdrip|bd[\s._-]*box|blu[\s._-]*ray[\s._-]*box|dvd[\s._-]*box)\b", re.I)
_SINGLE_EPISODE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<!season)(?:^|\s)0*(\d{1,3}(?:\.\d+)?)\s*(?=\[?(?:2160|1080|720|480)[pi]\b)", re.I),
    re.compile(r"(?<![a-z0-9])S0*\d{1,2}E0*(\d{1,3}(?:\.\d+)?)(?!\s*[-~\uff5e]\s*E?\d)\b", re.I),
    re.compile(r"(?:^|[\s._\-\[\(\u3010])(?:EP?|#)\s*0*(\d{1,3}(?:\.\d+)?)(?:v\d+)?(?=$|[\s._\-\]\)\u3011])", re.I),
    re.compile(r"\u7b2c\s*0*(\d{1,3}(?:\.\d+)?)\s*[\u96c6\u8bdd\u8a71](?!\s*[-~\uff5e])", re.I),
    re.compile(
        r"\s-\s+0*(\d{1,3}(?:\.\d+)?)(?:v\d+)?(?=\s*(?:[\[\(\u3010]|(?:2160|1080|720|480)[pi]?|4k|end|fin|完整版|$))",
        re.I,
    ),
    re.compile(r"[\[\(\u3010]\s*0*(\d{1,3}(?:\.\d+)?)(?:v\d+)?\s*(?:END|FIN)?\s*[\]\)\u3011]", re.I),
)
_QUERY_SINGLE_EPISODE_RE = re.compile(
    r"(?:\u7b2c\s*\d{1,3}(?:\.5)?\s*[\u96c6\u8bdd\u8a71]|\bS0*\d{1,2}E0*\d{1,3}\b|\bEP?0*\d{1,3}\b)",
    re.I,
)
_ZH_SUB_RE = re.compile(
    r"(?:\u7b80\u4f53|\u7b80\u4e2d|\u7b80\u7e41|\u7e41\u4f53|\u7e41\u4e2d|\u4e2d\u6587|\u4e2d\u5b57|\u53cc\u8bed|\u96d9\u8a9e|"
    r"\u7b80\u65e5|\u7e41\u65e5|\b(?:chs|cht|gb|big5|sc|tc|zh|zh-cn|zh-tw|cn)\b)",
    re.I,
)
_RAW_RE = re.compile(
    r"(?:\braws?\b|\u751f\u8089|\u65e0\u5b57\u5e55|\u7121\u5b57\u5e55|\u88f8\u6e90|nc-raws|ohys-raws|leopard-raws|erai-raws)",
    re.I,
)
_RES_RE = re.compile(r"\b(2160p|4k|1080p|720p|480p)\b|(2160|1080|720|480)[pi]", re.I)


def query_requests_single_episode(query: str, release_hint: str = "") -> bool:
    """Return True when the user explicitly asked for one episode rather than a whole season."""
    combined = f"{query or ''} {release_hint or ''}".strip()
    if not combined:
        return False
    if _BATCH_RANGE_RE.search(combined) or _BATCH_KEYWORD_RE.search(combined):
        return False
    return bool(_QUERY_SINGLE_EPISODE_RE.search(combined))


def _resolution_of(label: str) -> str:
    match = _RES_RE.search(label)
    if not match:
        return ""
    raw = (match.group(1) or match.group(2) or "").lower()
    if raw == "4k" or raw.startswith("2160"):
        return "2160p"
    if raw.startswith("1080"):
        return "1080p"
    if raw.startswith("720"):
        return "720p"
    if raw.startswith("480"):
        return "480p"
    return raw


def classify_release(label: str, *, episode_key: str = "", total: int | None = None) -> dict[str, Any]:
    """Classify a torrent/magnet title into batch vs single-episode with quality metadata."""
    text = " ".join(str(label or "").split()).strip()
    lowered = text.lower()
    has_zh_sub = bool(_ZH_SUB_RE.search(text))
    is_raw = bool(_RAW_RE.search(text)) and not has_zh_sub
    resolution = _resolution_of(text)

    text = re.sub(r"(?i)(?<![a-z0-9])S\d+E(\d+)\s*[-~～]\s*E?(\d+)\b", r"[\1-\2]", text)
    if episode_key.startswith("batch:"):
        text = f"[{episode_key[6:]}] " + text
    spans = [(int(m[1]), int(m[2])) for m in _BATCH_RANGE_RE.finditer(text) if int(m[1]) < int(m[2])]
    common = {"has_zh_sub": has_zh_sub, "is_raw": is_raw, "resolution": resolution}
    declared = {int(n) for n in re.findall(r"全\s*(\d{1,3})\s*[集话話]", text)}
    consistent = len(declared) <= 1 and (not total or not declared or declared == {total})
    total = total or next(iter(declared), None)
    if spans:
        first, last = spans[0]
        return {
            **common,
            "scope": "batch",
            "episode": None,
            "episode_span": f"{first}-{last}",
            "is_full_season": consistent
            and len(set(spans)) == 1
            and first == 1
            and (
                last == total
                if total
                else bool(_BATCH_KEYWORD_RE.search(text) or re.search(r"完结|完結|\bEND\b", text, re.I))
            ),
        }

    single_ep: float | None = None
    if episode_key.startswith("tv:"):
        try:
            parsed = float(episode_key.split(":", 1)[1])
            single_ep = parsed
        except (TypeError, ValueError):
            single_ep = None
    if single_ep is None:
        for pattern in _SINGLE_EPISODE_PATTERNS:
            ep_match = pattern.search(text)
            if not ep_match:
                continue
            num = float(ep_match.group(1))
            if num in {480, 720, 1080, 2160} or 1900 <= num <= 2100:
                continue
            single_ep = num
            break

    if single_ep is not None:
        return {
            "scope": "episode",
            "is_full_season": False,
            "episode_span": "",
            "episode": single_ep,
            "has_zh_sub": has_zh_sub,
            "is_raw": is_raw,
            "resolution": resolution,
        }

    if _BATCH_KEYWORD_RE.search(text) or _BDRIP_PACK_RE.search(lowered):
        return {
            "scope": "batch",
            "is_full_season": consistent and bool(_BATCH_KEYWORD_RE.search(text)),
            "episode_span": "",
            "episode": None,
            "has_zh_sub": has_zh_sub,
            "is_raw": is_raw,
            "resolution": resolution,
        }

    return {
        "scope": "unknown",
        "is_full_season": False,
        "episode_span": "",
        "episode": None,
        "has_zh_sub": has_zh_sub,
        "is_raw": is_raw,
        "resolution": resolution,
    }


def annotate_resource_row(source: Mapping[str, Any], *, clean_text: Callable[[Any, int], str]) -> dict[str, Any]:
    """Attach scope/subtitle/resolution annotations to a search_resources candidate."""
    title = clean_text(source.get("label") or source.get("title"), 200)
    info = classify_release(title)
    row: dict[str, Any] = {
        "kind": source.get("kind"),
        "url": source.get("url"),
        "title": title,
        "site": source.get("site") or "",
        "scope": info["scope"],
        "is_full_season": info["is_full_season"],
        "has_zh_sub": info["has_zh_sub"],
        "resolution": info["resolution"],
    }
    if info["episode_span"]:
        row["episode_span"] = info["episode_span"]
    if info["episode"] is not None:
        row["episode"] = info["episode"]
    if info["is_raw"]:
        row["is_raw"] = True
    return row


def rank_fallback_magnets(
    query: str,
    candidates: Sequence[Mapping[str, Any]],
    *,
    score_text: Callable[[list[str], str], float],
    clean_text: Callable[[Any, int], str],
    prefer_batch: bool | None = None,
    limit: int = 3,
) -> list[dict[str, Any]]:
    """Rank fallback magnets with full-season preference and explicit scope metadata.

    When the request is for a whole series/season (``prefer_batch=True``), full-season
    packs strongly outrank stray single episodes, and any single-episode fallback carries
    an explicit ``warning`` so the model never mistakes ``- 12`` for a 12-episode batch.
    """
    if not candidates:
        return []
    want_batch = (not query_requests_single_episode(query)) if prefer_batch is None else bool(prefer_batch)
    ranked: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    seen_urls: set[str] = set()
    for source in candidates:
        if not isinstance(source, Mapping):
            continue
        url = str(source.get("url") or "").strip()
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        label = clean_text(source.get("label") or source.get("title"), 500)
        info = classify_release(label)
        score = score_text([query], label) if query else 0.0
        if info["resolution"] in {"1080p", "2160p"}:
            score += 0.15
        if info["has_zh_sub"]:
            score += 0.14
        elif info["is_raw"]:
            score -= 0.05
        if want_batch:
            if info["is_full_season"]:
                score += 0.45
            elif info["scope"] == "episode":
                score -= 0.25
        ranked.append((score, dict(source), info))
    ranked.sort(key=lambda item: item[0], reverse=True)
    rows: list[dict[str, Any]] = []
    for _score, source, info in ranked[:limit]:
        entry: dict[str, Any] = {
            "kind": str(source.get("kind") or "magnet"),
            "url": str(source.get("url") or ""),
            "title": clean_text(source.get("label") or source.get("title"), 200),
            "scope": info["scope"],
            "is_full_season": info["is_full_season"],
            "has_zh_sub": info["has_zh_sub"],
            "resolution": info["resolution"],
        }
        if info["episode_span"]:
            entry["episode_span"] = info["episode_span"]
        if info["episode"] is not None:
            entry["episode"] = info["episode"]
        if want_batch and info["scope"] == "episode":
            ep = info["episode"]
            entry["warning"] = f"注意：这是第 {ep} 集单集资源，不是全季合集，请勿当作全季发给用户。"
        rows.append(entry)
    return rows


def select_download_candidates(
    service: Any,
    candidates: list[dict[str, Any]],
    terms: list[str],
    *,
    season: int,
    want_batch: bool,
) -> tuple[list[dict[str, Any]], bool]:
    """Select ranked sources with whole-season batch preference when not targeting one episode."""

    from ..rules.movie_release import movie

    # Only scoped movie candidates reach ranking. The generic season filter rejects all films.
    film_only = bool(terms and movie(terms[0]) and candidates and all(movie(str(row.get("label") or "")) for row in candidates))

    def _call_select(*, allow_collections: bool, relax_720p: bool = False) -> list[dict[str, Any]]:
        kwargs: dict[str, Any] = {"target_season": None if film_only else season}
        if allow_collections:
            kwargs["allow_collections"] = True
        if relax_720p:
            kwargs["relax_720p"] = True
        # Older adapters implement a subset of the ranking switches.
        from inspect import Parameter, signature

        select = service._select_sources
        params = signature(select).parameters
        kwargs["trial_alternatives"] = True
        if not any(p.kind == Parameter.VAR_KEYWORD for p in params.values()):
            kwargs = {key: value for key, value in kwargs.items() if key in params}
        return list(select(candidates, terms, **kwargs))

    chosen = _call_select(allow_collections=want_batch)
    relaxed_720p = False
    if not chosen:
        chosen = _call_select(allow_collections=want_batch, relax_720p=True)
        relaxed_720p = bool(chosen)
    if want_batch and len(chosen) > 1:

        def _tier(source: Mapping[str, Any]) -> int:
            scope = classify_release(str(source.get("label") or source.get("title") or ""))["scope"]
            return 0 if scope == "batch" else (1 if scope == "unknown" else 2)

        chosen.sort(key=_tier)
    return chosen, relaxed_720p


def fallback_guidance(fallback: Sequence[Mapping[str, Any]], *, want_batch: bool) -> str:
    """Guidance that encourages multi-source trial before falling back to Quark offline download."""
    has_batch = any(bool(item.get("is_full_season")) for item in fallback if isinstance(item, Mapping))
    scope_note = (
        "注意：当前候选均不是全季合集（多为单集），请先用日文原名/英文名/别名+合集或 Batch 通过 "
        "search_resources / search_mikan / search_web 继续寻找全季合集并试种，切勿把单集磁力当成全季发给用户。"
        if (want_batch and not has_batch)
        else "建议先尝试换别名/字幕组/其他候选在 qB 试种；"
    )
    return (
        f"{scope_note}若多源多候选试种均无法本地拉动，再把已核实覆盖范围（优先全季合集）的磁力发给用户，"
        "让用户用夸克网盘的「离线下载」转存；转存成功后用户会把夸克分享链接发回来，届时调用 quark_fetch_download 取回到片库。"
    )

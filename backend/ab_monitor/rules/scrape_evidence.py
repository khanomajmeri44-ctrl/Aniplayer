"""Independent scan evidence for automatic provider selection."""
from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Any

from .folder_identity import (
    REAL_PERSON_TITLE_PATTERN,
    clean_media_folder_title,
    directory_installment_identity,
    parse_folder_identity,
)
from .media_catalog import effective_provider_hints, normalize_title
from .movie_release import _MARKER as _MOVIE_MARKER
from .movie_release import expand_shorthand
from .movie_release import movie as is_movie_release
from .movie_release import ordinals as movie_ordinals

_SEASON_ONLY_SUFFIX = re.compile(
    r"(?:第?[0-9一二三四五六七八九十]{1,3}[季期]|season0*\d{1,2}|s0*\d{1,2}|\d{1,2}(?:st|nd|rd|th)season)",
    re.IGNORECASE,
)
_DUP_MOVIE_SHORTHAND = re.compile(
    r"(?i)(?:剧场版|劇場版|电影版?|電影版?)\s*m0*([1-9]\d{0,2})(?![a-z0-9])"
)
_STALE_PROVIDER_METADATA_KEYS = (
    "summary",
    "images",
    "rating",
    "eps",
    "air_date",
    "platform",
    "source",
    "episodes",
    "official_completed",
    "external_ids",
)


def _folder_from_item(item: dict[str, Any]) -> str:
    path = PurePosixPath(str(item.get("relative_path") or ""))
    if path.name and path.name != ".":
        return path.parent.name if directory_installment_identity(path.name) else path.name
    return str(item.get("folder_name") or "").strip()


def _stored_is_tv(item: dict[str, Any]) -> bool:
    if str(item.get("installment_kind") or "tv") != "tv":
        return False
    meta = item.get("metadata") or {}
    platform = str(meta.get("platform") or "").strip().casefold()
    tmdb_type = str(item.get("tmdb_media_type") or "").strip().casefold()
    return platform in {"", "tv", "web"} or tmdb_type == "tv"


def source_identity(item: dict[str, Any]) -> dict[str, Any]:
    """Recover local folder identity when an unconfirmed match contradicts it."""
    meta = item.get("metadata") or {}
    if effective_provider_hints(meta) or meta.get("manual") or meta.get("binding_confirmed"):
        return item
    if not item.get("bangumi_subject_id") and not item.get("tmdb_id"):
        return item
    folder = _folder_from_item(item)
    if not folder:
        return item
    identity = parse_folder_identity(folder)
    is_live = bool(REAL_PERSON_TITLE_PATTERN.search(folder))
    is_movie_folder = identity["installment_kind"] == "movie" or is_movie_release(folder)
    stored_tv = _stored_is_tv(item)
    # File counts alone cannot distinguish unnumbered TV, specials and films.
    feature_title = str(meta.get("scan_movie_title") or "")
    if not is_movie_folder and identity["installment_kind"] == "tv" and is_movie_release(feature_title):
        folder = feature_title
        identity = parse_folder_identity(folder)
        is_movie_folder = True
    folder_ords = movie_ordinals(folder)
    stored_ords = movie_ordinals(f"{item.get('title') or ''} {item.get('original_title') or ''}")
    ordinal_conflict = bool(folder_ords and stored_ords and folder_ords != stored_ords)
    if not (
        ((is_live or is_movie_folder) and stored_tv)
        or ordinal_conflict
    ):
        return item
    recovered_kind = "movie" if (is_movie_folder or ordinal_conflict) else identity["installment_kind"]
    return {
        **item,
        "title": folder,
        "season": 1 if recovered_kind == "movie" else int(identity.get("season") or 1),
        "installment_kind": recovered_kind,
        "year": identity.get("year"),
        "bangumi_subject_id": None,
        "tmdb_id": None,
        "tmdb_media_type": "",
        "imdb_id": "",
    }


def stale_binding_reset_payload(recovered: dict[str, Any], metadata: dict[str, Any]) -> dict[str, Any]:
    """Build an apply_item_metadata payload that strips a contradicted provider binding."""
    identity = parse_folder_identity(str(recovered.get("title") or recovered.get("folder_name") or ""))
    title = str(identity.get("title") or clean_media_folder_title(str(recovered.get("title") or "")) or recovered.get("folder_name") or "")
    cleaned_meta = {k: v for k, v in metadata.items() if k not in _STALE_PROVIDER_METADATA_KEYS}
    return {
        "title": title,
        "original_title": "",
        "normalized_title": normalize_title(title),
        "year": recovered.get("year"),
        "season": int(recovered.get("season") or 1),
        "installment_kind": str(recovered.get("installment_kind") or "tv"),
        "bangumi_subject_id": None,
        "tmdb_id": None,
        "tmdb_media_type": "",
        "imdb_id": "",
        "metadata": cleaned_meta,
    }


def movie_marker_free_title(value: str) -> str:
    """Strip movie markers/ordinals (剧场版/Movie/M29) to expose work + subtitle."""
    if not is_movie_release(value):
        return ""
    return re.sub(r"\s+", " ", _MOVIE_MARKER.sub(" ", value)).strip(" \t\r\n-_:：·")


def movie_search_queries(base_query: str) -> list[str]:
    """Generate clean Bangumi search queries for movie folders, including M-shorthand."""
    normalized = _DUP_MOVIE_SHORTHAND.sub(r" 剧场版 \1", base_query)
    expanded = re.sub(r"\s+", " ", expand_shorthand(normalized)).strip()
    stripped = movie_marker_free_title(base_query)
    has_marker = is_movie_release(base_query)
    queries: list[str] = []

    def add(value: str) -> None:
        text = re.sub(r"\s+", " ", value).strip()
        if text and text not in queries:
            queries.append(text)

    if has_marker and stripped and stripped != expanded:
        # When a subtitle exists (e.g. "名侦探柯南 M29 副标题" -> "名侦探柯南 副标题"),
        # the marker-free form matches official Bangumi movie titles directly; when only
        # the franchise + ordinal exists, keep the expanded ordinal query first and add
        # "<franchise> 剧场版" so Bangumi returns the franchise's film entries.
        if movie_ordinals(base_query):
            add(expanded)
            add(stripped)
            add(f"{stripped} 剧场版")
        else:
            add(stripped)
            add(expanded)
            add(f"{stripped} 剧场版")
    else:
        add(expanded or base_query)
        if not is_movie_release(expanded or base_query):
            add(f"{expanded or base_query} 剧场版")
    return queries


def unrelated_subtitle_suffix(scan_base: str, candidate_names: Iterable[object]) -> bool:
    """True when the folder title adds a non-season subtitle/installment suffix to a candidate."""
    if not scan_base:
        return False
    norms = [normalize_title(str(name or "")) for name in candidate_names]
    norms = [n for n in norms if n]
    for name_norm in norms:
        if scan_base == name_norm or not scan_base.startswith(name_norm):
            continue
        rest = scan_base[len(name_norm):]
        if not rest or _SEASON_ONLY_SUFFIX.fullmatch(rest):
            continue
        # Bilingual folder ("中文名 日文名") contains both name_cn and name of the same work.
        if any(other != name_norm and (rest == other or other in rest) for other in norms):
            continue
        if len(rest) <= 24 and (
            is_movie_release(rest)
            or re.fullmatch(r"[\u4e00-\u9fff0-9a-z]+", rest)
        ):
            return True
    return False


def incompatible_candidate(item: dict[str, Any], row: dict[str, Any]) -> bool:
    """Keep structural conflicts in review, including high lexical scores."""
    if row.get("hinted"):
        return False
    provider = str(row.get("provider") or "")
    payload = row.get("payload") or {}
    item_kind = str(item.get("installment_kind") or "tv")
    candidate_kind = str(row.get("candidate_kind") or payload.get("media_type") or "tv")
    platform = str(payload.get("platform") or "").strip().casefold()
    meta = item.get("metadata") or {}
    try:
        scan_files = int(meta.get("scan_file_count") or 0)
        count = int(meta.get("scan_episode_count") or 0)
        declared = int(payload.get("eps") or payload.get("total_episodes") or 0)
    except (TypeError, ValueError):
        scan_files, count, declared = 0, 0, 0

    # Movie folder must never auto-match a TV series (especially multi-ep or ongoing 0-ep TV).
    if item_kind == "movie" and candidate_kind == "tv" and (provider == "tmdb" or platform == "tv" or declared != 1):
        return True
    # Multi-episode TV folder must never auto-match a movie.
    if item_kind == "tv" and candidate_kind == "movie" and count >= 2:
        return True
    # Single episodeless file must never auto-match a multi-episode / ongoing TV series.
    if (
        scan_files == 1
        and count == 0
        and not (item_kind == "tv" and item.get("scrape_state") == "matched")
        and candidate_kind == "tv"
        and (provider == "tmdb" or declared >= 2 or (platform == "tv" and declared == 0))
    ):
        return True
    # Explicit movie ordinal conflict (e.g. folder M29 vs candidate M28).
    item_text = f"{item.get('title') or ''} {item.get('folder_name') or ''}"
    cand_text = f"{row.get('title') or ''} {payload.get('name_cn') or ''} {payload.get('name') or ''}"
    item_ords = movie_ordinals(item_text)
    cand_ords = movie_ordinals(cand_text)
    if item_ords and cand_ords and item_ords != cand_ords:
        return True
    # Explicit movie ordinal present in folder but unconfirmed in candidate title/year:
    # if the folder has no distinctive subtitle beyond the franchise name, do not guess.
    if item_kind == "movie" and item_ords and not cand_ords:
        item_year = item.get("year")
        cand_year = row.get("year")
        year_confirmed = bool(item_year and cand_year and int(item_year) == int(cand_year))
        if not year_confirmed:
            stripped = normalize_title(_MOVIE_MARKER.sub(" ", clean_media_folder_title(str(item.get("title") or ""))))
            cand_norms = [
                normalize_title(str(n or ""))
                for n in (row.get("title"), payload.get("name_cn"), payload.get("name"))
                if n
            ]
            # If every candidate title is strictly longer than the stripped franchise query
            # (meaning the folder lacked the movie's distinctive subtitle), keep in review.
            if stripped and cand_norms and all(n.startswith(stripped) and len(n) > len(stripped) for n in cand_norms):
                return True

    if provider != "bangumi":
        return False
    if candidate_kind != "tv" or item_kind != "tv":
        return False
    if row.get("explicit_season_number") and row["explicit_season_number"] != int(item.get("season") or 1):
        return True
    return bool(declared and count >= max(4, declared * 2))

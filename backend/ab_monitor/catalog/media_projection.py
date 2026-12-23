"""Media catalog presentation and grouping, independent of scan/job ownership."""
from __future__ import annotations

import copy
import os
import re
import threading
import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import suppress
from datetime import date as calendar_date
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any

from ..playback.request_timing import playback_stage
from ..repositories.media import MediaRepository
from ..rules.combined_video import combined_cards, combined_span
from ..rules.episode_evidence import directory_number, directory_numbers
from ..rules.episodes import episode_numbering_plan
from ..rules.folder_identity import (
    clean_media_folder_title,
    is_credit_release,
    is_extra_release,
    is_spinoff_subdir,
    parse_media_episode,
)
from ..rules.installments import installment_airdate_sort_value, season_identity_from_title
from ..rules.media_catalog import (
    FRANCHISE_CANDIDATE_MIN_CHARS,
    MEDIA_ID_OFFSET,
    _readable_franchise_title,
    common_prefix_length,
    effective_provider_hints,
    franchise_candidate_title_pair,
    franchise_folder_name,
    franchise_pair_key,
    legacy_series_digest,
    normalize_title,
    repair_dangling_year_paren,
    series_relation_matches,
    title_variants_same_series,
)
from ..rules.movie_bundle import movie_bundle
from ..services.fansub_forecast import (
    collect_delay_samples,
    fansub_distribution,
    forecast_fansub_update,
    task_fansub_group,
)
from ..subscriptions.store import ENGINE_ID_BASE
from .library_file_visibility import (
    BLOCKED_LIBRARY_DIRECTORY_KEYS,
    BLOCKED_LIBRARY_VIDEO_KEYS,
    BLOCKED_VIDEO_VERSIONS,
    QB_INDEX_EVIDENCE,
    LibraryVideoVisibility,
    blocked_library_videos,
)
from .local_materialization import LocalMaterialization, materialize_local_catalog
from .local_ownership import catalog_local_paths
from .projection import ACTIVE_QB_STATES, episode_matches_season
from .provider_merge_reuse import ProviderMergePlan, ProviderMergePublication, provider_merge_plan
from .source_fingerprint import source_items_fingerprint

# installment_identity 生成的类型泛称按钮词; 与 installments.py 的
# _INSTALLMENT_TITLE_PATTERNS 标签列保持一致。
_GENERIC_KIND_LABELS = frozenset({"剧场版", "OVA", "新编集", "总集篇"})

# 条目自身就是特别篇/剧场版: 其文件全部是本条目自己的内容。
_STANDALONE_INSTALLMENT_KINDS = frozenset({"movie", "ova", "sp", "recap"})


def _is_virtual_media_row(row: dict[str, Any]) -> bool:
    """True for local-media virtual catalog items (1e9..2e9-1 or media_item_id set).

    Subscription-engine rows use IDs >= ENGINE_ID_BASE (2e9) and must never be
    treated as virtual media duplicates.
    """
    if row.get("media_item_id") is not None:
        return True
    try:
        row_id = int(row.get("id") or 0)
    except (TypeError, ValueError):
        return False
    return MEDIA_ID_OFFSET <= row_id < ENGINE_ID_BASE


def _file_episode_evidence(row: dict[str, Any], season: int) -> tuple[float | None, str]:
    """(episode, kind) a file's own name and subdirectory support.

    扫描写入的 episode/episode_kind 来自当轮的目录身份推断, 而条目的
    installment_kind 对已匹配条目是冻结的: 两者可以互相矛盾(单文件无集号目录被
    临时判成剧场版, 文件就被盖成 sp 并补上集号)。文件名与子目录是稳定证据, 展示
    层可以随时重新判定, 不必等重扫。
    """
    episode, _parsed_season, kind = parse_media_episode(str(row.get("filename") or ""), season)
    relative = str(row.get("relative_path") or "").replace("\\", "/")
    directory = relative.rsplit("/", 1)[0] if "/" in relative else ""
    if kind == "tv" and is_spinoff_subdir(directory):
        kind = "sp"
    return episode, kind


def _count_landed_episodes(
    episodes: list[float] | set[float],
    official_episodes: set[float],
    expected: int,
) -> int:
    """Count landed mainline episodes against declared/official episode slots.

    Prevents extra bonus episodes (e.g. BDrip OVA ep 10 on a 9-ep OAD),
    fractional recaps (5.5 / 14.5), or stray out-of-range files from inflating
    ``landed_count`` above ``expected_count``.
    """
    valid = sorted({float(ep) for ep in episodes if ep is not None and float(ep) >= 0})
    if not valid:
        return 0
    if expected <= 0:
        return len(valid)
    slots = {ep for ep in official_episodes if ep >= 0} or {float(n) for n in range(1, expected + 1)}
    # Some providers publish a contiguous prefix of the episode details
    # but include the additional releases in their declared total.
    if (0 < len(slots) < expected <= len(valid) and slots == set(range(1, len(slots) + 1))
            and set(range(1, expected + 1)).issubset(valid)):
        return expected
    matched = [ep for ep in valid if ep in slots]
    return min(len(matched), expected)


def _duration_seconds(row: dict[str, Any]) -> float:
    info = row.get("media_info")
    value = (info if isinstance(info, dict) else {}).get("duration")
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip()
    try:
        return float(text)
    except ValueError:
        pass
    parts = text.split(":")
    try:
        numbers = [float(part) for part in parts]
    except ValueError:
        return 0.0
    seconds = 0.0
    for number in numbers:
        seconds = seconds * 60 + number
    return seconds


def _movie_release_key(row: dict[str, Any]) -> str:
    stem = Path(row["filename"]).stem
    clean = re.sub(r"[\[【](?:movie|正片|v\d+)[\]】]", "", stem, flags=re.I)
    return normalize_title(clean_media_folder_title(clean))


class MediaCatalogProjection:
    def __init__(self, repository: MediaRepository, provider_identity: Callable[[dict[str, Any]], dict[str, Any]],
                 review_unknown_pairs: Callable[[list[dict[str, Any]]], None],
                 related_subjects: Callable[[int], list[dict[str, Any]] | None] | None = None, *,
                 qb_index_source: Callable[[], str | None] = lambda: None):
        self.repository = repository
        self.provider_identity = provider_identity
        self.review_unknown_pairs = review_unknown_pairs
        self.related_subjects = related_subjects or (lambda _subject_id: None)
        self.qb_index_source = qb_index_source
        self._build_lock = threading.RLock()
        self._cached_revision: Any = None
        self._cached_qb_source: str | None = None
        self._cached_payload: dict[str, Any] | None = None
        self._expires = 0.0
        self._root_visibility_revision: str | None = None
        self._content_revision: tuple[str, str] | None = None
        self._source_items_revision: str | None = None
        self._local_materialization: LocalMaterialization | None = None
        self._provider_merge: ProviderMergePublication | None = None
        self._pending_review_pairs: list[dict[str, Any]] = []

    def cached(self, payload: dict[str, Any], revision: Any) -> dict[str, Any]:
        return copy.deepcopy(self._cached(lambda: payload, revision))

    def cached_item(self, payload: Callable[[], dict[str, Any]], revision: Any, identifier: int) -> dict[str, Any] | None:
        with playback_stage("catalog_lookup"):
            catalog = self._cached(payload, revision)
        item = next((row for row in catalog.get("items") or []
                     if isinstance(row, dict) and int(row.get("id") or 0) == int(identifier)), None)
        return copy.deepcopy(item)

    def _cached(self, payload: Callable[[], dict[str, Any]], revision: Any) -> dict[str, Any]:
        # Persisted HTTP reads retain fractional timestamp precision, while
        # snapshot reads pin it to milliseconds. Both identify one publication;
        # normalize at the shared owner so mixed startup reads share one build.
        if isinstance(revision, tuple) and len(revision) == 2 and isinstance(revision[0], float):
            revision = round(revision[0], 3), revision[1]
        # Startup APIs share the same miss; publish only a fully built catalog.
        # Recheck non-file metadata every five seconds. An unchanged library
        # must not make a Range request deep-copy and merge the whole catalog.
        with self._build_lock:
            root_visibility = self.repository.root_visibility_revision()
            qb_source = self.qb_index_source()
            same_qb_source = self._cached_qb_source == qb_source
            if (self._cached_payload is None or self._cached_revision != revision
                    or self._root_visibility_revision != root_visibility or not same_qb_source
                    or time.monotonic() >= self._expires):
                with playback_stage("projection_content"):
                    content_revision = self.repository.projection_content_revision(), calendar_date.today().isoformat()
                source_payload = payload()
                same_publication = self._cached_payload is not None and self._cached_revision == revision
                video_visibility = (
                    self._local_materialization.video_visibility
                    if same_publication and self._local_materialization is not None
                    else blocked_library_videos(source_payload)
                )
                # One immutable publication retains its source identity. Only
                # new publications need the full source walk/encoding; ordinary
                # five-second DB revalidation must not pay that cost again.
                source_revision = self._source_items_revision if same_publication else source_items_fingerprint(source_payload)
                # Legacy non-JSON sources retain the existing same-publication
                # TTL behavior, but can never be reused across a new publication.
                same_source = (self._source_items_revision == source_revision
                               and (source_revision is not None or self._cached_revision == revision))
                if (self._cached_payload is not None and same_source and same_qb_source
                        and self._content_revision == content_revision
                        and self._local_materialization is not None
                        and self._local_materialization.video_visibility == video_visibility):
                    # Refresh volatile snapshot fields while borrowing the
                    # immutable published projection; callers still get copies.
                    enriched = dict(source_payload)
                    enriched.pop(BLOCKED_LIBRARY_VIDEO_KEYS, None)
                    enriched.pop(BLOCKED_LIBRARY_DIRECTORY_KEYS, None)
                    enriched.pop(BLOCKED_VIDEO_VERSIONS, None)
                    enriched.pop(QB_INDEX_EVIDENCE, None)
                    enriched["items"] = self._cached_payload["items"]
                    enriched["media_roots"] = self._cached_payload["media_roots"]
                    with playback_stage("projection_reuse"):
                        self._review_pairs(copy.deepcopy(self._pending_review_pairs))
                else:
                    pending_pairs: list[dict[str, Any]] = []
                    with playback_stage("projection_build"):
                        local = self._local_materialization
                        if (local is None or not same_qb_source or local.revision != content_revision
                                or local.video_visibility != video_visibility):
                            local = materialize_local_catalog(
                                self.repository, self._virtual_item, self.provider_identity, content_revision, video_visibility)
                        plan = provider_merge_plan(source_payload, local, self._provider_merge, self.provider_identity)
                        enriched = self.enrich_catalog(source_payload, pending_pairs=pending_pairs, local=local, provider_plan=plan)
                    # Failed enrichment cannot publish partially rebuilt inputs.
                    self._local_materialization = local
                    self._provider_merge = plan.publication if plan is not None else None
                    self._pending_review_pairs = pending_pairs
                self._cached_payload = enriched
                self._cached_revision = revision
                self._cached_qb_source = qb_source
                self._root_visibility_revision = root_visibility
                self._content_revision = content_revision
                self._source_items_revision = source_revision
                self._expires = time.monotonic() + 5.0
            # Published entries are never mutated. Copy only after releasing
            # the build lock; item reads must not wait for whole-page copies.
            return self._cached_payload

    def _review_pairs(self, pairs: list[dict[str, Any]]) -> None:
        with playback_stage("series_review"):
            self.review_unknown_pairs(pairs)

    def _virtual_item(self, item: dict[str, Any], *, files: list[dict[str, Any]] | None = None,
                      root: dict[str, Any] | None = None,
                      video_visibility: LibraryVideoVisibility = LibraryVideoVisibility()) -> dict[str, Any]:
        if files is None:
            files = self.repository.files_for_item(int(item["id"]))
        if root is None:
            root = self.repository.get_root(int(item["root_id"])) or {}
        item_base, files, verify_scanned_version = video_visibility.select_indexed(
            root, item, files, self.qb_index_source(),
        )
        standalone_special = str(item.get("installment_kind") or "tv") in _STANDALONE_INSTALLMENT_KINDS
        season = int(item.get("season") or 1)
        metadata = item.get("metadata") or {}
        # Generic subseries folders (shorts, OVAs) carry no season themselves.
        # Use explicit, unanimous file labels only. Keep manual decisions intact.
        folder = Path(str(item.get("relative_path") or "")).name
        if (season == 1 and item.get("installment_kind") in {"sp", "ova"}
                and not season_identity_from_title(folder) and not metadata.get("binding_confirmed")
                and not effective_provider_hints(metadata) and not metadata.get("manual")):
            named = {(season_identity_from_title(f["filename"]) or {}).get("season") for f in files
                     if not is_extra_release(f["filename"], allow_numbered_specials=True)}
            if len(named) == 1:
                season = named.pop() or season
        declared_episodes = int(metadata.get("eps") or 0)
        official = [dict(sort=e["episode"]) for e in metadata.get("episodes") or []
                    if isinstance(e, dict) and e.get("episode") is not None]
        aliases, projected = episode_numbering_plan(official, [row["filename"] for row in files])
        # Keep provider keys for local-only items. Only translate to known slots.
        slots = {float(e["official_episode"]) for e in projected}
        aliases = {n: target for n, target in aliases.items() if target in slots}
        batch = directory_numbers([row["relative_path"] for row in files])
        # qBittorrent preallocates still-downloading files to full size; only a
        # real probe result (codec/duration) proves the file is playable.
        def _playable(row: dict[str, Any]) -> bool:
            info = row.get("media_info")
            if not isinstance(info, dict):
                info = {}
            # 扫描期截断标记(与播放守卫同源): 头部齐全但段长大于实际文件的
            # 残缺件不能按可播计数, 由下方 incomplete 状态如实呈现。
            if info.get("truncated"):
                return False
            return bool(info.get("codec_name") or info.get("duration"))

        # 行上的 episode/episode_kind 是扫描当轮的推断, 可能与条目冻结的
        # installment_kind 矛盾; 展示与播放必须用同一分类, 所以按文件名/子目录
        # 证据重新判定每一行, 再由它派生剧集、特别篇与播放候选。
        bundle = movie_bundle([row["relative_path"] for row in files]) if item.get("installment_kind") == "movie" else None
        classified: list[tuple[dict[str, Any], float | None, str, tuple[float | None, str]]] = []
        for row in files:
            if bundle and row["relative_path"] == bundle.companion:
                classified.append((row, None, "sp", (None, "sp")))
                continue
            if bundle and row["relative_path"] == bundle.feature:
                classified.append((row, 1.0, "tv", (1.0, "tv")))
                continue
            stamped_episode = row.get("episode")
            if stamped_episode is not None and float(stamped_episode) <= 0:
                stamped_episode = None
            stamped_kind = str(row.get("episode_kind") or "tv")
            filename = str(row.get("filename") or "")
            relative = str(row.get("relative_path") or "").replace("\\", "/")
            directory = relative.rsplit("/", 1)[0] if "/" in relative else ""
            is_extra_file = is_credit_release(filename) or is_extra_release(filename, allow_numbered_specials=True)
            evidence = _file_episode_evidence(row, season)
            evidence_episode, evidence_kind = evidence
            evidence_episode = directory_number(relative, evidence_episode, evidence_kind, batch)
            if evidence_kind == "tv":
                span = combined_span(filename) if item.get("installment_kind") != "movie" else None
                evidence_episode = float(span[0]) if span else evidence_episode
                if evidence_episode is not None:
                    evidence_episode = aliases.get(evidence_episode, evidence_episode)
            if is_extra_file:
                # Credit/Menu/PV/CM 等非剧集映像既不是正片也不是带号 SP, 即使旧扫描
                # 曾给它们盖了 episode=1.0 也必须剥离。
                classified.append((row, None, "sp", (None, "sp")))
            elif item.get("installment_kind") != "movie" and not episode_matches_season(
                {"name": filename}, season, declared_episodes
            ):
                # A foreign season needs a unique destination before offering playback.
                classified.append((row, None, evidence_kind, (None, "sp")))
            elif standalone_special:
                # 条目本身就是剧场版/OVA/SP: 非衍生特典子目录里的文件都是本条目自己的
                # 内容, 详情页按剧集网格呈现(状态行 kind 恒为 tv), 播放也按 tv 取到。
                if is_spinoff_subdir(directory) or (
                    item.get("installment_kind") == "movie" and (
                        evidence_kind == "sp" or re.search(r"(?i)\[SP\]", filename)
                    )
                ):
                    classified.append((row, None, "sp", (None, "sp")))
                else:
                    resolved_episode = evidence_episode if evidence_episode is not None else stamped_episode
                    if (item.get("installment_kind") == "movie" and declared_episodes == 1
                            and resolved_episode is not None and len(files) == 1):
                        resolved_episode = 1.0
                    classified.append((row, resolved_episode, "tv", evidence))
            elif evidence_kind == "sp":
                # 只有文件名或子目录携带明确特别篇证据(SP/OVA/OAD/S00E/Specials)
                # 时才进入 SP 列表。
                classified.append((row, evidence_episode, "sp", evidence))
            elif stamped_kind != "sp":
                resolved_episode = evidence_episode if evidence_episode is not None else stamped_episode
                classified.append((row, resolved_episode, "tv", evidence))
            elif evidence_episode is not None:
                # 文件名声明的是 tv 集号而非 SP: 本条目范围内的归回正片; 越界/跨季的
                # 旧 sp 盖章行(如被误刮为 13 集 TV 的电影 S01E24)不再伪装成「SP 24」。
                if not declared_episodes or 0 <= evidence_episode <= declared_episodes:
                    classified.append((row, evidence_episode, "tv", evidence))
                else:
                    classified.append((row, None, "sp", evidence))
            else:
                # 无集号且无特别篇证据的旧 sp 行(单文件 movie/全集): 若条目是单集,
                # 下面 promoted_file 会提成第 1 集; 多集条目不凭空造「SP 1」。
                classified.append((row, None, "sp", evidence))

        if item.get("installment_kind") == "movie" and declared_episodes in {0, 1}:
            movie_tv_indices = [
                idx for idx, (_row, _ep, kind, _ev) in enumerate(classified)
                if kind == "tv"
            ]
            if len(movie_tv_indices) == 1:
                idx = movie_tv_indices[0]
                row, resolved_episode, kind, evidence = classified[idx]
                if resolved_episode is not None and resolved_episode != 1.0:
                    classified[idx] = (row, 1.0, kind, evidence)

        episodes = sorted({
            float(episode)
            for row, episode, kind, _evidence in classified
            if episode is not None and float(episode) >= 0 and kind == "tv" and _playable(row)
        })
        expected = declared_episodes or len([n for n in episodes if n > 0])
        # 单集条目(剧场版/OVA 被扫成 tv, 或未刮削/Bangumi eps=0 的剧场版)的文件常
        # 没有集号: 用最长且非特典的正片文件补成第 1 集, 否则详情页显示「缺失」
        # 或空剧集列表而文件其实在本地
        # (生产 2026-10-28 天降之物 Final: 3028s 正片 + CM/PV/Menu 全部无集号)。
        # 扫描临时盖成 sp 的行同样适用: 它既没有集号证据也没有特别篇证据。
        promoted_file: dict[str, Any] | None = None
        if (expected == 1 or (item.get("installment_kind") == "movie" and expected == 0)) and not episodes:
            features = [
                row for row, episode, kind, (evidence_episode, evidence_kind) in classified
                if evidence_kind != "sp" and evidence_episode is None
                and (episode is None or kind == "sp")
                and _playable(row) and not is_extra_release(str(row.get("filename") or ""))
            ]
            if features:
                promoted_file = max(
                    features, key=lambda row: (_duration_seconds(row), int(row.get("size") or 0))
                )
                # Language and revision variants of the same full-length film
                # are selectable sources, without promoting unrelated extras.
                if item.get("installment_kind") == "movie" and len(features) > 1:
                    key = _movie_release_key(promoted_file)
                    duration = _duration_seconds(promoted_file)
                    if len(key) >= 4 and duration > 0:
                        for idx, (row, _number, _kind, evidence) in enumerate(classified):
                            if (row in features and _movie_release_key(row) == key
                                    and abs(_duration_seconds(row) - duration) <= 1):
                                classified[idx] = (row, 1.0, "tv", evidence)
                episodes = [1.0]
                if expected == 0:
                    expected = 1
        # Creditless OP/ED(NCOP/NCED)与 Menu/PV/CM 即使存量行还带着旧编号, 也不能
        # 冒充特别篇; 只有带真实特别篇证据的正整数/小数集号才进入 SP 标签页。
        specials = [] if standalone_special else sorted({
            float(episode)
            for row, episode, kind, _evidence in classified
            if row is not promoted_file and episode is not None and float(episode) > 0
            and kind == "sp" and _playable(row)
            and not is_credit_release(str(row.get("filename") or ""))
            and not is_extra_release(str(row.get("filename") or ""), allow_numbered_specials=True)
        })
        # Episodes with a present but unplayable file (qB preallocation) stay
        # visible as download placeholders instead of disappearing.
        present_unplayable = {
            float(episode)
            for row, episode, kind, _evidence in classified
            if row is not promoted_file and episode is not None and float(episode) >= 0
            and kind == "tv" and not _playable(row)
        }
        # 残缺件(截断标记)单独成状态: 与 qB 预分配的「下载中」区分, 卡片如实
        # 显示不完整; 补全后随重新探测转回 complete。standalone(剧场版等)条目
        # 同样适用——残缺主片不能因为在放送级建模里没有占位桶就从卡片消失;
        # 特典(CM/PV/Menu)不冒充正片状态。
        incomplete = {
            float(episode)
            for row, episode, kind, _evidence in classified
            if row is not promoted_file and episode is not None and float(episode) >= 0
            and kind == "tv" and not _playable(row)
            and (row.get("media_info") or {}).get("truncated")
            and not is_extra_release(str(row.get("filename") or ""))
        }
        downloading = present_unplayable - incomplete
        raw_files = []
        for row, episode, kind, _evidence in classified:
            promoted = row is promoted_file
            raw_files.append({
                "name": row["filename"], "relative": row["relative_path"], "path_relative": row["relative_path"],
                "scan_path_index": 0, "size": row["size"], "mtime_ns": int(row.get("mtime_ns") or 0),
                # 播放按 kind 取候选: 呈现成 tv 的文件必须带 tv, 否则详情页显示
                # 已落盘而点开报「没有找到已完成落盘的视频文件」。
                **({"movie_companion": True} if bundle and row["relative_path"] == bundle.companion else {}),
                "episode": 1.0 if promoted else episode,
                "episode_kind": "tv" if promoted else kind,
                "kind": "video", "completed": _playable(row), "manual_upload": False,
                "source_id": f"media-file-{row['id']}", "source_label": root.get("name") or "本地媒体",
                # B2 目录码: source_label 为兜底「本地媒体」时前端按码渲染, 有根名(专有名词)则原样。
                "source_label_kind": None if root.get("name") else "local_media",
                "media_info": row.get("media_info") or {},
                **({"_scanned_fingerprint": row["fingerprint"]} if verify_scanned_version else {}),
            })
        subject_id = item.get("bangumi_subject_id")
        manual = metadata.get("manual") or {}
        subject = {
            "id": subject_id,
            "name": str(manual.get("original_title") or item.get("original_title") or item["title"]),
            "name_cn": str(manual.get("title") or item["title"]),
            "summary": metadata.get("summary") or "", "images": metadata.get("images") or {},
            "rating": metadata.get("rating") or {}, "date": metadata.get("air_date") or "",
        }
        virtual_id = MEDIA_ID_OFFSET + int(item["id"])
        title = repair_dangling_year_paren(str(manual.get("title") or item["title"]))
        local = {
            "path": str(item_base), "paths": [str(item_base)], "path_exists": True,
            "video_count": len(raw_files), "completed_video_count": sum(1 for row in raw_files if row["completed"]),
            "completed_episode_count": len(episodes), "episodes": episodes, "files": raw_files,
            **({"_smb_root_id": int(item["root_id"])} if root.get("mount_type") == "smb" else {}),
        }
        episode_metadata: dict[float, dict[str, Any]] = {}
        for episode_row in metadata.get("episodes") or []:
            if not isinstance(episode_row, dict):
                continue
            try:
                episode_metadata[float(episode_row["episode"])] = episode_row
            except (KeyError, TypeError, ValueError):
                continue
        # Like subscription items, un-landed episodes render as placeholders:
        # downloading when a file exists, otherwise missing/upcoming from the
        # broadcast schedule (falling back to a plain 1..N grid).
        placeholders = set(episode_metadata)
        display_numbers = {e["official_episode"]: e["display_episode"] for e in projected}
        if not standalone_special and not placeholders and expected:
            placeholders = {float(number) for number in range(1, expected + 1)}
        today = calendar_date.today().isoformat()
        statuses = []
        for number in sorted(set(episodes) | downloading | incomplete | (set() if standalone_special else placeholders)):
            if number in episodes:
                state = "complete"
            elif number in incomplete:
                state = "incomplete"
            elif number in downloading:
                state = "downloading"
            else:
                airdate = str((episode_metadata.get(number) or {}).get("airdate") or "")
                state = "missing" if airdate and airdate <= today else "upcoming"
            detail = episode_metadata.get(number) or {}
            statuses.append({
                "episode": number,
                "episode_kind": "tv",
                "status": state,
                "playable": state == "complete",
                "video_files": [],
                **({"display_episode": display_numbers[number], "official_episode": number}
                   if number in display_numbers and display_numbers[number] != number else {}),
                "title": str(detail.get("title") or ""),
                "original_title": str(detail.get("original_title") or ""),
                "airdate": str(detail.get("airdate") or ""),
                "image": str(detail.get("image") or ""),
            })
        if not standalone_special and slots and len(episode_metadata) == declared_episodes:
            overflow = [s for s in statuses if s["playable"] and s["episode"] > max(slots)
                        and float(s["episode"]).is_integer()]
            if len(overflow) >= 3:
                for entry in overflow:
                    entry["outside_season"] = True
        special_statuses = [
            {"episode": number, "episode_kind": "sp", "status": "complete", "playable": True, "video_files": []}
            for number in specials
        ]
        kind = str(item.get("installment_kind") or "tv")
        franchise = franchise_folder_name(str(item.get("relative_path") or ""))
        # franchise 目录归属不再限于 tv: 同一文件夹下的 OVA/剧场版/Specials
        # 与主系列是同一部作品, 应当并到同一张卡(灰色的果实 Specials、
        # 路人女主剧场版此前各自成卡)。
        series_key = (
            f"series-{legacy_series_digest(franchise)}"
            if franchise
            else (f"provider:bgm:{subject_id}" if subject_id else f"media:{item['id']}")
        )
        covered = combined_cards(statuses, raw_files) if kind != "movie" else set()
        coverage = set(episodes) | covered
        if covered and not declared_episodes:
            expected = len({n for n in coverage if n > 0})
        landed_count = _count_landed_episodes(coverage, set(episode_metadata), expected) if declared_episodes else expected
        # Compare only within one scanned installment, before merging editions.
        # Keep untitled shorts separate from episodes and full-length variants.
        if (kind == "tv" and item.get("scrape_state") == "matched" and declared_episodes >= 2
                and landed_count == declared_episodes):
            main_lengths = {f["episode"]: length for f in raw_files
                            if f["completed"] and f["episode_kind"] == "tv" and f["episode"] in coverage
                            and 0 < (length := _duration_seconds(f)) < float("inf")}
            if len(main_lengths) >= 2:
                limit = median(main_lengths.values()) / 2
                for f in raw_files:
                    if (f["completed"] and f["episode"] is None and f["episode_kind"] == "tv"
                            and 0 < _duration_seconds(f) <= limit):
                        f["_short_companion"] = True
        return {
            "id": virtual_id, "library_key": item["library_key"], "media_item_id": item["id"],
            "title": title, "raw_title": item.get("original_title") or item.get("folder_name"),
            "group_name": "本地媒体", "group_kind": "local_media", "season": season,
            "installment_kind": kind,
            "installment_label": "剧场版" if kind == "movie" else f"第 {season} 季",
            "installment_arc": "",
            "series_key": series_key,
            "series_title": title, "series_entry_count": 1,
            "series_entries": [{"id": virtual_id, "title": title, "season": season, "kind": kind, "arc": "", "label": ("剧场版" if kind == "movie" else f"第 {season} 季"), "landed_count": landed_count, "expected_count": expected}],
            "scrape_state": item.get("scrape_state"), "status": "ok" if episodes else "unknown",
            "official_completed": bool(metadata.get("official_completed")), "followed": False, "user_followed": False,
            "cover": str(manual.get("cover") or "") or (metadata.get("images") or {}).get("large") or (metadata.get("images") or {}).get("medium") or "",
            "year": item.get("year"),
            "episode_statuses": statuses, "special_episode_statuses": special_statuses,
            "summary": {"expected_count": expected, "landed_count": landed_count, "missing_count_estimate": max(0, expected - landed_count)},
            "qb": {"active_count": 0, "download_speed": 0, "progress_ratio": min(1.0, landed_count / expected) if expected else (1 if episodes else 0)},
            "bangumi_tv": {"subject_id": subject_id, "expected_count": expected, "aired_count": expected, "subject": subject},
            "local": local,
        }


    def _apply_franchise_decisions(
        self, groups: dict[str, list[dict[str, Any]]]
    ) -> tuple[dict[str, list[dict[str, Any]]], dict[str, str], list[dict[str, Any]]]:
        """Merge groups only when an approved decision says they share a franchise.

        Sequel movies with distinct subtitles (e.g. 青春猪头少年不会梦到X)
        carry no season marker, so each lands on its own key. A shared
        normalized prefix of FRANCHISE_CANDIDATE_MIN_CHARS marks a pair as
        worth deciding; the merge itself needs an LLM or user decision stored
        under the ``series_franchise`` cache namespace. Returns the regrouped
        dict, franchise display titles, and undecided pairs.
        """

        def group_title(rows: list[dict[str, Any]]) -> str:
            best = ""
            for row in rows:
                candidate = normalize_title(str(row.get("series_title") or row.get("title") or ""))
                if candidate and (not best or len(candidate) < len(best)):
                    best = candidate
            return best

        titles = {key: group_title(rows) for key, rows in groups.items()}
        keys = [key for key in groups if titles[key]]
        pairs: list[dict[str, Any]] = []
        for index, left in enumerate(keys):
            for right in keys[index + 1 :]:
                left_title, right_title = titles[left], titles[right]
                if left_title == right_title:
                    continue
                if (
                    common_prefix_length(left_title, right_title) < FRANCHISE_CANDIDATE_MIN_CHARS
                    and not franchise_candidate_title_pair(left_title, right_title)
                ):
                    continue
                pairs.append({
                    "key": franchise_pair_key(left_title, right_title),
                    "left_title": left_title,
                    "right_title": right_title,
                })
        decisions: dict[str, bool | None] = {}
        for key, entry in self.repository.state.cache_entries(
            "series_franchise", [pair["key"] for pair in pairs]
        ).items():
            value = entry.get("value") if isinstance(entry.get("value"), dict) else None
            decisions[key] = bool(value.get("same_series")) if value else None
        parent = {key: key for key in groups}

        def find(key: str) -> str:
            while parent[key] != key:
                parent[key] = parent[parent[key]]
                key = parent[key]
            return key

        # 决定性证据(不需要 LLM): 两个条目指向同一个 bangumi subject 就是
        # 同一部作品——不同刮削名(银之匙 vs Gin no Saji)、不同文件夹变体
        # (带年份/不带年份) 都只是同一部资料的多次扫描。
        def row_subject_ids(row: dict[str, Any]) -> set[int]:
            ids: set[int] = set()
            bangumi = row.get("bangumi_tv")
            if isinstance(bangumi, dict):
                subject = bangumi.get("subject")
                if isinstance(subject, dict) and subject.get("id"):
                    with suppress(TypeError, ValueError):
                        ids.add(int(subject["id"]))
                if bangumi.get("subject_id"):
                    with suppress(TypeError, ValueError):
                        ids.add(int(bangumi["subject_id"]))
            return ids

        subject_owner: dict[int, str] = {}
        for key in keys:
            subjects: set[int] = set()
            for row in groups[key]:
                subjects.update(row_subject_ids(row))
            for subject in sorted(subjects):
                owner = subject_owner.get(subject)
                if owner is None:
                    subject_owner[subject] = key
                elif find(owner) != find(key):
                    parent[find(key)] = find(owner)

        # Bangumi 关联条目是明确的作品关系(续集/前传/剧场版/番外篇等), 不需要
        # 标题猜测。缓存未命中时 related_subjects 返回 None, 由后台关系补齐任务
        # 预热; 这里绝不发起网络请求, 避免阻断目录构建。
        group_subjects = {
            key: {subject for row in groups[key] for subject in row_subject_ids(row)}
            for key in keys
        }
        subject_keys: dict[int, set[str]] = defaultdict(set)
        for key, subjects in group_subjects.items():
            for subject in subjects:
                subject_keys[subject].add(key)
        for key, subjects in group_subjects.items():
            for subject in sorted(subjects):
                for relation in self.related_subjects(subject) or []:
                    if not isinstance(relation, dict) or not series_relation_matches(relation):
                        continue
                    try:
                        related_id = int(relation.get("id") or 0)
                    except (TypeError, ValueError):
                        continue
                    for other_key in subject_keys.get(related_id, set()):
                        if find(key) != find(other_key):
                            parent[find(other_key)] = find(key)

        # A Season N save directory can give two installments different raw
        # series keys even when their parsed series titles are identical. The
        # Re:Zero split-cour folders, for example, carry a year on one parent
        # and an arc name on the other. An explicit numbered installment is
        # strong enough evidence to reunite those exact-title groups, while
        # plain same-name folders remain independent.
        same_title_keys: dict[str, list[str]] = defaultdict(list)
        for key in keys:
            same_title_keys[titles[key]].append(key)

        def sequel_named(rows: list[dict[str, Any]]) -> bool:
            # 冒号结尾(如「伪恋」续篇的命名惯例)是续篇证据: 正常作品名不以冒号结尾,
            # 同名组里出现它即可作为同一番剧续篇的决定性证据(无需 LLM)。
            return any(
                str(row.get("series_title") or row.get("title") or "").rstrip().endswith(("：", ":"))
                for row in rows
            )

        for matching_keys in same_title_keys.values():
            if len(matching_keys) < 2:
                continue
            numbered_evidence = any(
                int(row.get("season") or 1) > 1
                and str(row.get("title") or "").strip() != str(row.get("series_title") or "").strip()
                for key in matching_keys
                for row in groups[key]
            )
            sequel_evidence = any(sequel_named(groups[key]) for key in matching_keys)
            # 同名不同年份是同一系列不同期(凉宫春日的忧郁 2006/2009 两个
            # 目录树): 年份差异与季号一样是 installment 证据。
            title_years = {
                int(row.get("year") or 0)
                for key in matching_keys
                for row in groups[key]
                if int(row.get("year") or 0)
            }
            if not numbered_evidence and not sequel_evidence and len(title_years) < 2:
                continue
            anchor = matching_keys[0]
            for key in matching_keys[1:]:
                parent[find(key)] = find(anchor)

        # 标题变体决定性归并(无需 LLM): 目录树名不同但标题是彼此的子串/近形
        # 变体(剧场版 前缀、一字之差的译名), 且联合组里存在显式季号 ≥2 的
        # installment —— "约会大作战" vs "剧场版 约会大作战 万由里裁决"、
        # "欢迎来到实力至上主义教室" vs "…主义的教室" 都是同一番剧的散落树。
        # 近形/子串判定见 rules.media_catalog.title_variants_same_series。
        def group_has_numbered_installment(group_keys: list[str]) -> bool:
            return any(
                int(row.get("season") or 1) > 1
                for key in group_keys
                for row in groups[key]
            )

        for left_index, left in enumerate(keys):
            for right in keys[left_index + 1 :]:
                left_title, right_title = titles[left], titles[right]
                if not left_title or not right_title or left_title == right_title:
                    continue
                if not title_variants_same_series(left_title, right_title):
                    continue
                if not group_has_numbered_installment([left, right]):
                    continue
                if find(left) == find(right):
                    continue
                parent[find(right)] = find(left)

        for pair in pairs:
            if decisions.get(pair["key"]) is not True:
                continue
            left = next((key for key in keys if titles[key] == pair["left_title"]), "")
            right = next((key for key in keys if titles[key] == pair["right_title"]), "")
            if not left or not right or find(left) == find(right):
                continue
            parent[find(right)] = find(left)

        merged_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        display_titles: dict[str, str] = {}
        root_titles: dict[str, list[str]] = defaultdict(list)
        for key in groups:
            root_titles[find(key)].append(titles[key])
        for key, rows in groups.items():
            root = find(key)
            root_prefix_titles = root_titles.get(root) or [titles[key]]
            prefix = root_prefix_titles[0]
            for candidate in root_prefix_titles[1:]:
                width = common_prefix_length(prefix, candidate)
                prefix = prefix[:width]
            distinct_titles = set(root_prefix_titles)
            if len(distinct_titles) > 1 and prefix:
                target_key = f"series-{legacy_series_digest(prefix)}"
                display_titles[target_key] = _readable_franchise_title(prefix, root_prefix_titles)
            else:
                # Relation-merged groups can have no shared prefix at all
                # (Japanese Final movie + Chinese TV titles). Reusing one root
                # key keeps distinct franchises separate; a shared empty-prefix
                # hash would collide across unrelated groups.
                target_key = root
            merged_groups[target_key].extend(rows)
        unknown: list[dict[str, Any]] = []
        for pair in pairs:
            if pair["key"] in decisions:
                continue
            left = next((key for key in keys if titles[key] == pair["left_title"]), "")
            right = next((key for key in keys if titles[key] == pair["right_title"]), "")
            if left and right and find(left) == find(right):
                # Relation/same-subject evidence already merged this pair; do
                # not create a redundant review job for it.
                continue
            unknown.append(pair)
        return dict(merged_groups), display_titles, unknown


    def _merge_series_groups(self, items: list[dict[str, Any]], *,
                             pending_pairs: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        """Give every item sharing a series_key the union of installment entries.

        The frontend collapses a card from the primary item's series_entries
        whitelist, so a group formed across subscription and local-media items
        must carry the same complete entry list on every member. Duplicate
        same-season local-media entries (folder + Season subfolder scans) keep
        only the entry with the most landed episodes.
        """
        raw_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in items:
            raw_groups[str(row.get("series_key") or f"item-{row.get('id')}")].append(row)
        groups, franchise_titles, unknown_pairs = self._apply_franchise_decisions(raw_groups)
        if pending_pairs is not None:
            pending_pairs.extend(copy.deepcopy(unknown_pairs))
        self._review_pairs(unknown_pairs)
        kind_order = {"tv": 0, "movie": 1, "ova": 2, "sp": 3, "reedit": 4, "recap": 5}

        def row_sort_key(row: dict[str, Any]) -> tuple[Any, ...]:
            return (
                *installment_airdate_sort_value(row),
                kind_order.get(str(row.get("installment_kind") or "tv"), 9),
                int(row.get("season") or 1),
                int(row.get("id") or 0),
            )

        for merged_key, group in groups.items():
            if len(group) < 2:
                continue
            entries: dict[int, dict[str, Any]] = {}
            entry_airdates: dict[int, tuple[int, str]] = {}
            for row in group:
                summary = row.get("summary")
                if not isinstance(summary, dict):
                    summary = {}
                row_id = int(row.get("id") or 0)
                row_airdate = installment_airdate_sort_value(row)
                bangumi_tv = row.get("bangumi_tv")
                bangumi_tv = bangumi_tv if isinstance(bangumi_tv, dict) else {}
                subject = bangumi_tv.get("subject")
                subject = subject if isinstance(subject, dict) else {}
                try:
                    subject_id = int(bangumi_tv.get("subject_id") or subject.get("id") or 0)
                except (TypeError, ValueError):
                    subject_id = 0
                own = {
                    "id": row_id,
                    # 条目标题用原始标题(series_title 是剥掉季号/类型词后的系列
                    # 基名, 全组一致): 系列卡按钮与泛称让位逻辑都需要能区分
                    # 「天降之物 计时的悲伤女神」和基名「天降之物」。
                    "title": str(row.get("title") or row.get("series_title") or ""),
                    "season": int(row.get("season") or 1),
                    "kind": str(row.get("installment_kind") or "tv"),
                    "label": str(row.get("installment_label") or f"第 {int(row.get('season') or 1)} 季"),
                    "arc": str(row.get("installment_arc") or ""),
                    "landed_count": int(summary.get("landed_count") or 0),
                    "expected_count": int(summary.get("expected_count") or 0),
                    "subject_id": subject_id,
                }
                if row_id:
                    entries[row_id] = own
                    entry_airdates[row_id] = row_airdate
                for entry in row.get("series_entries") or []:
                    if not isinstance(entry, dict):
                        continue
                    try:
                        entry_id = int(entry.get("id") or 0)
                    except (TypeError, ValueError):
                        continue
                    if entry_id and entry_id not in entries:
                        entries[entry_id] = {**own, **{key: value for key, value in entry.items() if value not in (None, "", [])}}
                        entry_airdates.setdefault(entry_id, installment_airdate_sort_value(entry))
            media_ids = {int(row.get("id") or 0) for row in group if _is_virtual_media_row(row)}
            # 订阅条目已占据的 (kind, season, subject_id) 槽位不再保留同槽位
            # 虚拟媒体副本(常见于多季共享同一 save_path 时, 母目录因跨季归属
            # 隔离未并入单条订阅而以虚拟条目留存, 导致系列卡出现两个「第 1 季」)。
            subscription_slots = {
                (
                    str(entry.get("kind") or "tv"),
                    int(entry.get("season") or 1),
                    int(entry.get("subject_id") or 0),
                )
                for entry_id, entry in entries.items()
                if entry_id not in media_ids and int(entry.get("subject_id") or 0) != 0
            }
            # (kind, season) 槽位去重只针对同一作品(subject)的重复扫描目录
            # (folder + Season 子目录): Bangumi 关系归组会把不同作品(第一季与
            # 第二季、剧场版与续作剧场版)并进同一系列, 它们可能共享 season=1
            # 的目录口径——绝不能互顶, 否则 f 的 12 集会从系列卡里消失。
            best_by_slot: dict[tuple[str, int, int], int] = {}
            for entry_id in sorted(entries):
                entry = entries[entry_id]
                if entry_id not in media_ids:
                    continue
                slot = (
                    str(entry.get("kind") or "tv"),
                    int(entry.get("season") or 1),
                    int(entry.get("subject_id") or 0),
                )
                current = best_by_slot.get(slot)
                if current is None or int(entries[entry_id].get("landed_count") or 0) > int(entries[current].get("landed_count") or 0):
                    best_by_slot[slot] = entry_id
            dropped_media_ids = {
                entry_id
                for entry_id in media_ids
                if entry_id in entries
                and (
                    (
                        str(entries[entry_id].get("kind") or "tv"),
                        int(entries[entry_id].get("season") or 1),
                        int(entries[entry_id].get("subject_id") or 0),
                    ) in subscription_slots
                    or best_by_slot.get(
                        (
                            str(entries[entry_id].get("kind") or "tv"),
                            int(entries[entry_id].get("season") or 1),
                            int(entries[entry_id].get("subject_id") or 0),
                        )
                    ) != entry_id
                )
            }
            # 同一 Bangumi 条目下的重复媒体目录(正片目录 + 只有 CM/Menu/PV
            # 的特典目录)会生成多个 installment; 零集副本不应把系列完成度
            # 拉成 12/24 或标成缺失。只丢弃同条目下零集的媒体副本, 有集的
            # 分卷/多目录仍全部保留。
            best_by_subject: dict[tuple[int, str], int] = {}
            for entry_id in sorted(entries):
                entry = entries[entry_id]
                if entry_id not in media_ids:
                    continue
                subject_id = int(entry.get("subject_id") or 0)
                if not subject_id:
                    continue
                subject_slot = (subject_id, str(entry.get("kind") or "tv"))
                current = best_by_subject.get(subject_slot)
                if current is None or int(entry.get("landed_count") or 0) > int(entries[current].get("landed_count") or 0):
                    best_by_subject[subject_slot] = entry_id
            dropped_media_ids |= {
                entry_id
                for entry_id in media_ids
                if entry_id in entries
                and int(entries[entry_id].get("landed_count") or 0) == 0
                and int(entries[entry_id].get("subject_id") or 0) != 0
                and best_by_subject.get(
                    (int(entries[entry_id].get("subject_id") or 0), str(entries[entry_id].get("kind") or "tv"))
                ) not in (None, entry_id)
            }
            final_entries = sorted(
                (entry for entry_id, entry in entries.items() if entry_id not in dropped_media_ids),
                key=lambda entry: (
                    *entry_airdates.get(int(entry.get("id") or 0), (1, "")),
                    kind_order.get(str(entry.get("kind") or "tv"), 9),
                    int(entry.get("season") or 1),
                    int(entry.get("id") or 0),
                ),
            )
            # Distinct installments that share a slot (season-less movie
            # subtitles all land on tv/season 1) need distinct button labels;
            # use the part of the title that differs across the collision.
            slot_entries: dict[tuple[str, int], list[dict[str, Any]]] = defaultdict(list)
            for entry in final_entries:
                slot_entries[(str(entry.get("kind") or "tv"), int(entry.get("season") or 1))].append(entry)
            for collided in (rows for rows in slot_entries.values() if len(rows) > 1):
                raw_titles = [str(entry.get("title") or "") for entry in collided]
                shared = 0
                while shared < min(map(len, raw_titles)) and len({title[shared] for title in raw_titles}) == 1:
                    shared += 1
                if shared >= 4:
                    for entry in collided:
                        suffix = str(entry.get("title") or "")[shared:].strip()
                        if suffix:
                            entry["label"] = suffix
                else:
                    for entry in collided:
                        if entry.get("title"):
                            entry["label"] = str(entry["title"])
            active_group = [row for row in group if int(row.get("id") or 0) not in dropped_media_ids] or group
            primary = sorted(active_group, key=row_sort_key)[0]
            series_title = franchise_titles.get(merged_key) or str(primary.get("series_title") or primary.get("title") or "")
            # 类型泛称按钮(剧场版/OVA 等)在有区分度的真实标题时让位: 单一 movie
            # 条目不构成 slot 冲突, label 会停留在 installment_label 泛称上, 用户
            # 看不到「天降之物 计时的悲伤女神」这样的真实名字。title 与系列基名
            # 相同(单movie系列)时保留泛称, 按钮不会因此丢失类型信息。
            base_title = normalize_title(series_title)
            for entry in final_entries:
                label = str(entry.get("label") or "")
                title = str(entry.get("title") or "")
                if label in _GENERIC_KIND_LABELS and title and normalize_title(title) != base_title:
                    entry["label"] = title
            for row in group:
                row["series_key"] = merged_key
                row["series_entries"] = copy.deepcopy(final_entries)
                row["series_entry_count"] = len(final_entries)
                row["series_title"] = series_title
        return items


    def _attach_download_cards(self, items: list[dict[str, Any]]) -> None:
        """给每集 episode_statuses 注入结构化 download_card。

        数据全部来自本轮投影(无网络): 每集 qB 任务提供字幕组标签与加入时间,
        官方放送日提供基准点; 全库延迟样本一次收集后按字幕组建模, 预测该组
        「下一集大概何时出」(本番样本权重 80%, 全组 20%)。
        """
        now_dt = datetime.now()
        samples = collect_delay_samples(items)
        for item in items:
            statuses = item.get("episode_statuses")
            if not isinstance(statuses, list):
                continue
            series_title = str(item.get("series_title") or item.get("title") or "")
            # 该番历史任务的字幕组(按出现次数)——未更新集还没有任务时用它兜底;
            # 整部番无任何任务(纯缺失)时再退到订阅组名(补源来源也来自它)。
            group_counter: dict[str, int] = defaultdict(int)
            for episode in statuses:
                if not isinstance(episode, dict):
                    continue
                for task in episode.get("qb_tasks") or []:
                    if not isinstance(task, dict):
                        continue
                    group = task_fansub_group(task)
                    if group:
                        group_counter[group] += 1
            fallback_group = max(group_counter, key=lambda name: group_counter[name]) if group_counter else ""
            if not fallback_group:
                fallback_group = str(item.get("group_name") or "").strip() or ""
                # Mikan 伪桶(「生肉/不明字幕」等占位桶名, 不随换源更新)不是真实
                # 字幕组, 拿它当预计来源会误导——宁可不预测。
                if fallback_group and ("不明" in fallback_group or fallback_group in {"生肉", "raw", "RAW"}):
                    fallback_group = ""
            item["fansub_distribution"] = fansub_distribution(statuses, fallback_group)
            for episode in statuses:
                if not isinstance(episode, dict):
                    continue
                tasks = [row for row in episode.get("qb_tasks") or [] if isinstance(row, dict)]
                active = [row for row in tasks if row.get("state") in ACTIVE_QB_STATES and float(row.get("progress") or 0) < 0.999]
                completed = [row for row in tasks if float(row.get("progress") or 0) >= 0.999]
                card: dict[str, Any] = {"group": "", "downloading": False, "forecast": None}
                if active or completed:
                    # Historical groups predict missing episodes only. A replacement
                    # may have no identifiable publisher at all.
                    card["group"] = next(filter(None, map(task_fansub_group, active or completed)), "")
                    card["downloading"] = bool(active)
                elif episode.get("status") in {"missing", "upcoming"}:
                    airdate = episode.get("official_airdate")
                    group = fallback_group
                    card["group"] = group
                    if group and airdate:
                        card["forecast"] = forecast_fansub_update(
                            group, series_title, airdate, samples, now=now_dt
                        )
                episode["download_card"] = card

    def enrich_catalog(self, payload: dict[str, Any], *,
                       pending_pairs: list[dict[str, Any]] | None = None,
                       local: LocalMaterialization | None = None,
                       provider_plan: ProviderMergePlan | None = None) -> dict[str, Any]:
        # Cached publications are immutable. Borrow only their envelope and
        # unchanged pre-series rows; public/legacy calls retain the full copy.
        result = dict(payload) if provider_plan is not None else copy.deepcopy(payload)
        result.pop(BLOCKED_LIBRARY_VIDEO_KEYS, None)
        result.pop(BLOCKED_LIBRARY_DIRECTORY_KEYS, None)
        result.pop(BLOCKED_VIDEO_VERSIONS, None)
        result.pop(QB_INDEX_EVIDENCE, None)
        items = provider_plan.rows.copy() if provider_plan is not None else [row for row in result.get("items") or [] if isinstance(row, dict)]
        # Apply provider corrections to stale catalog snapshots as well as fresh
        # builds, without requiring a qB refresh for a library read.
        provider_identity = self.provider_identity
        if provider_plan is None:
            for row in items:
                row.update(provider_identity(row))
        local = local or materialize_local_catalog(
            self.repository, self._virtual_item, provider_identity, video_visibility=blocked_library_videos(payload))
        borrowed_virtual_targets: set[int] = set()
        # 同一目录就是同一部作品: 订阅项与它的扫描目录 path 相同时直接绑定, 不再
        # 依赖 subject/season/kind 全等。生产事故(2026-10-24): 冷淡的佐藤同学
        # 出现两张一模一样的卡片(订阅项 + 同一 save_path 的本地媒体项)。
        path_targets: dict[str, dict[str, Any]] = {}
        path_scope_owners: dict[str, set[int]] = {}
        source_paths = provider_plan.source_paths if provider_plan is not None else tuple(
            catalog_local_paths(row) for row in items
        )
        for row, paths in zip(items, source_paths, strict=True):
            for value in paths:
                path_targets.setdefault(value, row)
                for scope in (Path(value), *Path(value).parents):
                    path_scope_owners.setdefault(str(scope), set()).add(id(row))
        for scanned, published_virtual in local.rows:
            # Series assembly mutates row fields, never the published input.
            virtual = dict(published_virtual)
            subject_id = scanned.get("bangumi_subject_id")
            virtual_local_raw = virtual.get("local")
            virtual_local: dict[str, Any] = virtual_local_raw if isinstance(virtual_local_raw, dict) else {}
            virtual_paths = catalog_local_paths(virtual)[:1]  # Secondary season paths only carry file provenance.
            if any(len(path_scope_owners.get(value, ())) > 1 for value in virtual_paths):
                # A folder-level index can contain releases from several subscriptions.
                if provider_plan is None or provider_plan.reused_virtuals is None:
                    items.append(virtual)
                    borrowed_virtual_targets.add(id(virtual))
                continue
            target = next((path_targets[value] for value in virtual_paths if value in path_targets), None)
            if target is None and subject_id:
                for row in items:
                    raw_bangumi = row.get("bangumi_tv")
                    bangumi: dict[str, Any] = raw_bangumi if isinstance(raw_bangumi, dict) else {}
                    raw_subject = bangumi.get("subject")
                    subject: dict[str, Any] = raw_subject if isinstance(raw_subject, dict) else {}
                    row_subject = subject.get("id") or bangumi.get("subject_id")
                    if int(row_subject or 0) != int(subject_id):
                        continue
                    if int(row.get("season") or 1) == int(virtual.get("season") or 1) and str(row.get("installment_kind") or "tv") == str(virtual.get("installment_kind") or "tv"):
                        target = row
                        break
            if target is None and not subject_id:
                # Unmatched local media with the same normalized title/season/
                # kind is the same release as the subscription item (same qB
                # folder scanned twice); merge instead of duplicating entries.
                normalized = normalize_title(str(scanned.get("title") or ""))
                if normalized:
                    for row in items:
                        if (
                            int(row.get("season") or 1) == int(scanned.get("season") or 1)
                            and str(row.get("installment_kind") or "tv") == str(scanned.get("installment_kind") or "tv")
                            and normalize_title(str(row.get("title") or "")) == normalized
                        ):
                            target = row
                            break
            if target is None:
                if provider_plan is not None and provider_plan.reused_virtuals is not None:
                    continue  # Same ordered matching identities leave this local group unclaimed.
                items.append(virtual)
                borrowed_virtual_targets.add(id(virtual))
                continue
            if provider_plan is not None and id(target) in provider_plan.skip_targets:
                continue  # This row already owns the same complete local contribution.
            raw_target_local = target.get("local")
            target_local: dict[str, Any] = dict(raw_target_local) if isinstance(raw_target_local, dict) else {}
            raw_virtual_local = virtual["local"]
            virtual_local_src: dict[str, Any] = raw_virtual_local if isinstance(raw_virtual_local, dict) else {}
            target_paths = [str(value) for value in target_local.get("paths") or [] if str(value or "").strip()]
            if not target_paths and target_local.get("path"):
                target_paths.append(str(target_local["path"]))
            path_keys = {os.path.normcase(os.path.normpath(value)): index for index, value in enumerate(target_paths)}
            path_map: dict[int, int] = {}
            for virtual_index, value in enumerate(virtual_local_src.get("paths") or []):
                raw_path = str(value or "").strip()
                if not raw_path:
                    continue
                path_key = os.path.normcase(os.path.normpath(raw_path))
                target_index = path_keys.get(path_key)
                if target_index is None:
                    target_index = len(target_paths)
                    target_paths.append(raw_path)
                    path_keys[path_key] = target_index
                path_map[virtual_index] = target_index
            target_local["paths"] = target_paths
            extra_files = copy.deepcopy(virtual_local_src.get("files") or [])
            existing_files = list(target_local.get("files") or [])
            existing_keys = {
                (int(row.get("scan_path_index") or 0), str(row.get("path_relative") or row.get("relative") or ""))
                for row in existing_files
                if isinstance(row, dict)
            }
            additions = []
            for row in extra_files:
                virtual_index = int(row.get("scan_path_index") or 0)
                row["scan_path_index"] = path_map.get(virtual_index, virtual_index)
                file_key = (int(row["scan_path_index"]), str(row.get("path_relative") or row.get("relative") or ""))
                if file_key in existing_keys:
                    continue
                additions.append(row)
                existing_keys.add(file_key)
            target_local["files"] = existing_files + additions
            target_local["path_exists"] = bool(target_local.get("path_exists") or virtual_local.get("path_exists"))
            target_local["video_count"] = len(target_local["files"])
            completed_episodes: set[float] = set()
            for file_row in target_local["files"]:
                if (
                    not isinstance(file_row, dict)
                    or not file_row.get("completed")
                    or file_row.get("episode_kind") == "sp"
                ):
                    continue
                try:
                    ep_value = float(file_row["episode"])
                except (KeyError, TypeError, ValueError):
                    continue
                if ep_value >= 0:
                    completed_episodes.add(ep_value)
            target_local["completed_episode_count"] = len(completed_episodes)
            target_local["episodes"] = sorted(completed_episodes)
            target["local"] = target_local
            official_before_merge = {
                float(status["episode"]) for status in target.get("episode_statuses") or []
                if status.get("episode") is not None and (
                    status.get("official_episode") is not None or status.get("airdate")
                )
            }
            for status_key in ("episode_statuses", "special_episode_statuses"):
                # Only appended virtual inputs borrow published nested rows.
                # Owned provider rows retain legacy alias semantics inside the
                # complete input copy (including aliases to envelope fields).
                target_statuses = (copy.deepcopy(target.get(status_key) or [])
                                   if id(target) in borrowed_virtual_targets else list(target.get(status_key) or []))
                by_episode: dict[float, dict[str, Any]] = {}
                for status_row in target_statuses:
                    if not isinstance(status_row, dict):
                        continue
                    try:
                        by_episode[float(status_row["episode"])] = status_row
                    except (KeyError, TypeError, ValueError):
                        continue
                # Reuse the subscription's evidence-based map. Legacy snapshots
                # can fall back to a complete contiguous official range, never
                # the ordinal position in a sparse/global download list.
                target_numbers = sorted(n for n in by_episode if n > 0)
                alias_map: dict[float, float] = {}
                if status_key == "episode_statuses":
                    alias_map = {
                        float(key): float(value)
                        for key, value in (target.get("numbering", {}).get("episode_aliases") or {}).items()
                        if float(value) in by_episode
                    }
                    if (target_numbers and not target.get("numbering", {}).get("global")
                            and all(n.is_integer() for n in target_numbers)
                            and target_numbers == list(range(int(target_numbers[0]), int(target_numbers[-1]) + 1))):
                        for number in target_numbers:
                            local_number = number - target_numbers[0] + 1
                            if local_number not in by_episode:
                                alias_map.setdefault(local_number, number)
                    for file_row in additions:
                        if file_row.get("episode_kind") != "tv":
                            continue
                        number = file_row.get("episode")
                        if number in alias_map:
                            file_row["episode_alias"] = number
                            file_row["episode"] = alias_map[number]
                for local_status in virtual.get(status_key) or []:
                    try:
                        number = float(local_status["episode"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if local_status.get("status") not in {"complete", "downloading"}:
                        continue
                    number = alias_map.get(number, number)
                    current = by_episode.get(number)
                    if current is None:
                        target_statuses.append({**copy.deepcopy(local_status), "episode": number})
                        by_episode[number] = target_statuses[-1]
                    else:
                        # 集号是目标行的身份, 绝不能被本地编号覆盖; playable 仅在本地
                        # 已落盘可播时升级, 避免未完成占位行把已可播集降回不可播。
                        current.update({
                            key: value for key, value in local_status.items()
                            if key not in {"status", "playable", "episode", "display_episode", "official_episode"}
                            and value not in (None, "", [])
                        })
                        # Only a landed local file upgrades the row; placeholder
                        # rows must not mark a subscription episode complete.
                        if local_status.get("status") == "complete":
                            current["status"] = "complete"
                            current["playable"] = True
                            current["status_code"] = "downloaded"
                            current["status_text"] = "已下载"
                target[status_key] = target_statuses
            completed_episodes = {
                float(row["episode"]) for row in target_local["files"]
                if row.get("completed") and row.get("episode") is not None
                and float(row["episode"]) >= 0 and row.get("episode_kind") != "sp"
            }
            target_local["episodes"] = sorted(completed_episodes)
            target_local["completed_episode_count"] = len(completed_episodes)
            summary = dict(target.get("summary") or {})
            expected = int(summary.get("expected_count") or 0)
            target_official = {
                float(row["episode"])
                for row in target.get("episode_statuses") or []
                if isinstance(row, dict)
                and row.get("episode") is not None
                and float(row["episode"]) >= 0
                and (not expected or float(row["episode"]).is_integer())
            }
            if expected and len(official_before_merge) == expected:
                target_official = official_before_merge
            elif expected and len(target_official) > expected:
                target_official = {float(n) for n in range(1, expected + 1)}
            covered = combined_cards(target.setdefault("episode_statuses", []), target_local["files"])
            landed_count = _count_landed_episodes(completed_episodes | covered, target_official, expected)
            summary["landed_count"] = landed_count
            summary["local_completed_episode_count"] = len(completed_episodes)
            summary["local_completed_video_count"] = sum(bool(row.get("completed")) for row in target_local["files"])
            summary["local_video_count"] = target_local["video_count"]
            if expected:
                summary["missing_count_estimate"] = max(0, expected - landed_count)
            target["summary"] = summary
            states = [row.get("status") for row in target.get("episode_statuses") or [] if isinstance(row, dict)]
            if expected and landed_count >= expected:
                target["status"] = "ok"
            elif "missing" in states:
                target["status"] = "missing"
            elif "downloading" in states:
                target["status"] = "downloading"
            elif landed_count or completed_episodes:
                target["status"] = "partial"
            target["library_key"] = target.get("library_key") or f"ab-{target.get('id')}"
            target["scan_sources"] = [*(target.get("scan_sources") or []), scanned["library_key"]]
        if provider_plan is not None and provider_plan.reused_virtuals is not None:
            items.extend(dict(row) for row in provider_plan.reused_virtuals)
        # 内容更新时间: 本地最新一集文件的 mtime(秒)。继续观看排序据此把
        # 「看完已有集数后来了新集」的番剧顶到前面, 与观看进度时间取较大者。
        for row in items:
            files = ((row.get("local") or {}).get("files") or []) if isinstance(row.get("local"), dict) else []
            latest_ns = 0
            for file_row in files:
                if isinstance(file_row, dict):
                    latest_ns = max(latest_ns, int(file_row.get("mtime_ns") or 0))
            row["latest_episode_at"] = round(latest_ns / 1e9, 3) if latest_ns > 0 else 0.0
        if provider_plan is not None:
            provider_plan.capture(items)
        items = self._merge_series_groups(items, pending_pairs=pending_pairs)
        self._attach_download_cards(items)
        result["items"] = items
        result["media_roots"] = {"count": local.roots_count, "scanned_items": len(local.rows)}
        return result


"""Acoustic OP/ED/insert-song background scanner + on-demand NCM-AFP recognition service."""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from sqlalchemy import select

from ..jobs.contracts import DeleteOp, JobActor, JobOp, JobSubmission
from ..jobs.execution import StopSignal
from ..repositories.models import UserPreference
from .analyzer import AcousticSegment, analyze_episode_audio
from .inventory import LocalEpisodeCandidate, accept_local_path, download_publication, local_inventory
from .ncm_afp import (
    NcmTransientError,
    RecognizedSong,
    check_netease_song_has_lyrics,
    get_cached_netease_song_lrc,
    get_cached_netease_song_lyrics,
    infer_song_oped_hint,
    is_explicit_instrumental_title,
    is_instrumental_bgm_metadata,
    recognize_interval_song,
)
from .on_demand import OnDemandQueue
from .onnx_detector import onnx_models_available
from .song_boundaries import refine_song_interval_boundaries
from .store import AcousticStore, file_fingerprint_key

LOG = logging.getLogger("ab_monitor.acoustic.service")

CLOUD_SOURCE_MARKERS = frozenset({"quark", "pikpak", "openlist", "cloud", "remote", "webdav", "alist"})
NEW_DOWNLOAD_WINDOW_SECONDS = 72 * 3600
RECENT_WATCH_WINDOW_SECONDS = 14 * 24 * 3600
HEAVY_JOB_TYPES = frozenset({"ai_subtitle", "ai_subtitle_batch", "hardsub", "media_scan"})
ANALYZER_VERSION = 5
HIGH_TRUST_OPED_SOURCES = frozenset({"chapter", "ass_style", "cross_episode"})
TRANSIENT_RETRY_COOLDOWN_SECONDS = 120.0
UNMATCHED_OPED_RETRY_COOLDOWN_SECONDS = 6 * 3600.0
SELF_HEAL_OPED_MIN_CONFIDENCE = 0.70


def _reconcile_segment_roles(segments: list[dict[str, Any]], duration: float) -> None:
    """Re-assign clean OP / ED / lyric roles across valid non-rejected vocal songs.

    Prevents a rejected BGM or misordered cross-episode match from holding 'op'/'ed'
    and demoting the real OP/ED to 'lyric'. Priority:
    1. Explicit NetEase OP/ED metadata (オープニングテーマ / エンディングテーマ)
    2. Explicit Tier 1 chapter/ass_style OP/ED (unless contradicted by NetEase metadata)
    3. Opening-half (<= 45%) -> 'op', closing-half (>= 65%) -> 'ed', others -> 'lyric'
    """
    valid_indices = [
        idx
        for idx, seg in enumerate(segments)
        if isinstance(seg, dict)
        and seg.get("is_bgm_rejected") is not True
        and seg.get("badge_visible") is not False
        and isinstance(seg.get("song"), dict)
        and bool(seg["song"].get("title"))
    ]
    if not valid_indices:
        return

    # Sort valid indices chronologically by start time.
    valid_indices.sort(key=lambda i: float(segments[i].get("start") or 0.0))
    assigned: dict[int, str] = {}
    has_op = False
    has_ed = False

    # Pass 1: Explicit NetEase OP/ED metadata hints (highest authority!).
    for idx in valid_indices:
        hint = infer_song_oped_hint(segments[idx].get("song"))
        if hint == "op" and not has_op:
            assigned[idx] = "op"
            has_op = True
        elif hint == "ed" and not has_ed:
            assigned[idx] = "ed"
            has_ed = True

    # Pass 2: Tier 1 structural chapter / ASS OP/ED labels.
    for idx in valid_indices:
        if idx in assigned:
            continue
        src = str(segments[idx].get("source") or "")
        kind = str(segments[idx].get("kind") or "lyric")
        if src in {"chapter", "ass_style"}:
            if kind == "op" and not has_op:
                assigned[idx] = "op"
                has_op = True
            elif kind == "ed" and not has_ed:
                assigned[idx] = "ed"
                has_ed = True

    # Pass 3: Position-based assignment for remaining unassigned vocal songs.
    eff_dur = float(duration or 0.0)
    if eff_dur <= 0.0:
        eff_dur = max((float(segments[i].get("end") or 0.0) for i in valid_indices), default=0.0)

    if eff_dur >= 300.0:
        is_long_form = eff_dur >= 2700.0
        op_max_span = 360.0 if is_long_form else 180.0
        ed_max_span = 660.0 if is_long_form else 240.0
        if not has_op:
            for idx in valid_indices:
                if idx in assigned:
                    continue
                s = float(segments[idx].get("start") or 0.0)
                e = float(segments[idx].get("end") or 0.0)
                mid = (s + e) * 0.5
                if mid <= eff_dur * 0.45 and 25.0 <= (e - s) <= op_max_span:
                    assigned[idx] = "op"
                    has_op = True
                    break
        ed_pos_in_valid = -1
        if not has_ed:
            for pos in range(len(valid_indices) - 1, -1, -1):
                idx = valid_indices[pos]
                if idx in assigned:
                    continue
                s = float(segments[idx].get("start") or 0.0)
                e = float(segments[idx].get("end") or 0.0)
                mid = (s + e) * 0.5
                if mid >= eff_dur * 0.65 and 25.0 <= (e - s) <= ed_max_span:
                    assigned[idx] = "ed"
                    has_ed = True
                    ed_pos_in_valid = pos
                    break
        if is_long_form and ed_pos_in_valid > 0:
            anchor_start = float(segments[valid_indices[ed_pos_in_valid]].get("start") or 0.0)
            for pos in range(ed_pos_in_valid - 1, -1, -1):
                idx = valid_indices[pos]
                if idx in assigned:
                    break
                ps = float(segments[idx].get("start") or 0.0)
                pe = float(segments[idx].get("end") or 0.0)
                pmid = (ps + pe) * 0.5
                if pmid >= eff_dur * 0.85 and 0.0 <= (anchor_start - pe) <= 20.0 and (pe - ps) <= ed_max_span:
                    assigned[idx] = "ed"
                    anchor_start = ps
                else:
                    break
    elif not has_op:
        assigned[valid_indices[0]] = "op"
        has_op = True

    for idx in valid_indices:
        segments[idx]["kind"] = assigned.get(idx, "lyric")


def _extract_subject_id_from_item(item: Mapping[str, Any] | None) -> int:
    """Extract canonical Bangumi subject ID from a catalog or media-library item mapping."""
    if not isinstance(item, Mapping):
        return 0
    for key in ("bangumi_subject_id", "subject_id"):
        try:
            val = int(item.get(key) or 0)
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            return val
    for nested_key in ("bangumi_tv", "bangumi", "metadata"):
        nested = item.get(nested_key)
        if isinstance(nested, Mapping):
            keys = ("subject_id", "bangumi_subject_id") if nested_key == "bangumi_tv" else ("subject_id", "bangumi_subject_id", "id")
            for key in keys:
                try:
                    val = int(nested.get(key) or 0)
                except (TypeError, ValueError):
                    val = 0
                if val > 0:
                    return val
            subject = nested.get("subject")
            if isinstance(subject, Mapping):
                for key in ("id", "subject_id"):
                    try:
                        val = int(subject.get(key) or 0)
                    except (TypeError, ValueError):
                        val = 0
                    if val > 0:
                        return val
    return 0


def _is_cross_verified_oped_seg(seg: Mapping[str, Any] | AcousticSegment) -> bool:
    if isinstance(seg, AcousticSegment):
        return seg.kind in {"op", "ed"} and (seg.source == "cross_episode" or seg.cross_verified)
    kind = str(seg.get("kind") or "")
    source = str(seg.get("source") or "")
    return kind in {"op", "ed"} and (source == "cross_episode" or bool(seg.get("cross_verified")))


def _is_retryable_unmatched_oped_seg(seg: Mapping[str, Any]) -> bool:
    """Return True for a high-confidence OP/ED segment with no matched song and no BGM rejection."""
    if not isinstance(seg, Mapping):
        return False
    if str(seg.get("kind") or "") not in {"op", "ed"}:
        return False
    song = seg.get("song")
    if isinstance(song, Mapping) and song.get("title"):
        return False
    if seg.get("is_bgm_rejected") is True or seg.get("lyrics_verified") is False:
        return False
    return (
        _is_cross_verified_oped_seg(seg)
        or str(seg.get("source") or "") in HIGH_TRUST_OPED_SOURCES
        or float(seg.get("confidence") or 0.0) >= SELF_HEAL_OPED_MIN_CONFIDENCE
    )


class AcousticService:
    """Coordinates low-priority background acoustic scanning, on-demand NCM-AFP matching & AI feedback."""

    def __init__(
        self,
        runtime: Any,
        *,
        ffmpeg_path: Callable[[], str],
        transcode_dir: Callable[[], Path],
        opener_factory: Callable[[], Any] | None = None,
        model_dir: Callable[[], Path] | None = None,
    ) -> None:
        self._runtime = runtime
        self._ffmpeg_path = ffmpeg_path
        self._transcode_dir = transcode_dir
        self._opener_factory = opener_factory
        self._model_dir = model_dir
        self.store = AcousticStore(runtime.repository)
        self._on_demand = OnDemandQueue()
        self._manual_scan_requested = threading.Event()
        self._manual_scan_bangumi_id: int | None = None
        self._last_idle_stamp: tuple[object, ...] | None = None
        self._settling_files = False

    def close(self) -> None:
        self._on_demand.close()

    def _resolve_model_dir(self) -> Path | None:
        if self._model_dir is None:
            return None
        try:
            return Path(self._model_dir())
        except Exception:
            return None

    def onnx_detector_available(self) -> bool:
        return onnx_models_available(self._resolve_model_dir())

    def _needs_rescan(self, record: Mapping[str, Any] | None) -> bool:
        if record is None:
            return True
        return self.onnx_detector_available() and int(record.get("analyzer_version") or 1) < ANALYZER_VERSION

    # -------------------------------------------------------------- settings & status

    def get_settings(self) -> dict[str, Any]:
        return self.store.get_settings()

    def update_settings(
        self,
        *,
        enabled: bool | None = None,
        song_recognize_enabled: bool | None = None,
    ) -> dict[str, Any]:
        updated = self.store.update_settings(
            enabled=enabled,
            song_recognize_enabled=song_recognize_enabled,
        )
        if not updated["enabled"]:
            prev = self.store.get_status()
            self.store.save_status({**prev, "state": "disabled", "reason": ""})
        else:
            self._last_idle_stamp = None
            self._manual_scan_requested.set()
            self.store.set_scan_trigger()
        return self.status_payload()

    def request_scan(self, *, bangumi_id: int | None = None) -> dict[str, Any]:
        settings = self.store.get_settings()
        if not settings["enabled"]:
            raise ValueError("请先开启「自动声学识别」总开关")
        self._last_idle_stamp = None
        self._manual_scan_bangumi_id = int(bangumi_id) if bangumi_id else None
        self._manual_scan_requested.set()
        self.store.set_scan_trigger(bangumi_id=self._manual_scan_bangumi_id)
        return self.status_payload()

    def consume_manual_request(self) -> tuple[bool, int | None]:
        triggered, db_bid = self.store.consume_scan_trigger()
        if self._manual_scan_requested.is_set():
            self._manual_scan_requested.clear()
            mem_bid = self._manual_scan_bangumi_id
            self._manual_scan_bangumi_id = None
            bid = mem_bid or db_bid
            self._pending_boost_bid = bid
            return True, bid
        if triggered:
            self._pending_boost_bid = db_bid
        return triggered, db_bid

    def status_payload(self) -> dict[str, Any]:
        settings = self.store.get_settings()
        progress = self.store.get_status()
        if not settings["enabled"]:
            progress = {**progress, "state": "disabled", "reason": ""}
        return {
            "ok": True,
            "settings": settings,
            "progress": progress,
        }

    # -------------------------------------------------------------- yielding & local discovery

    def _active_playback_transcode(self) -> bool:
        root = Path(self._transcode_dir())
        if not root.is_dir():
            return False
        for status_path in root.glob("*/status.json"):
            try:
                status = json.loads(status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            state = str(status.get("status") or "")
            try:
                pid = int(status.get("pid") or 0)
            except (TypeError, ValueError):
                pid = 0
            pid_running = False
            if pid > 1:
                try:
                    os.kill(pid, 0)
                    pid_running = True
                except (OSError, ProcessLookupError):
                    pass
            try:
                recently_queued = state == "queued" and time.time() - status_path.stat().st_mtime < 120
            except OSError:
                recently_queued = False
            if (state in {"running", "stopping"} and pid_running) or recently_queued:
                return True
        return False

    def _active_heavy_jobs(self) -> str | None:
        repo = self._runtime.repository
        try:
            list_jobs = getattr(repo, "list_jobs", None)
            if callable(list_jobs):
                for job in list_jobs(limit=30):
                    if not isinstance(job, dict):
                        continue
                    if str(job.get("status") or "") not in {"running", "queued"}:
                        continue
                    jtype = str(job.get("type") or "")
                    if jtype in HEAVY_JOB_TYPES:
                        return jtype
        except Exception:
            LOG.debug("heavy job probe skipped", exc_info=True)
        return None

    def yield_reason(self) -> str | None:
        if self._active_playback_transcode():
            return "礼让播放转码"
        heavy = self._active_heavy_jobs()
        if heavy:
            label = {
                "ai_subtitle": "AI 字幕任务",
                "ai_subtitle_batch": "AI 批量字幕任务",
                "hardsub": "画面文字翻译任务",
                "media_scan": "片库扫描任务",
            }.get(heavy, heavy)
            return f"礼让{label}"
        seeded = self._runtime.repository.get_cache_entry("post_seed_transcode", "last")
        if isinstance(seeded, dict):
            val = seeded.get("value")
            if (
                isinstance(val, dict)
                and str(val.get("status") or "") == "running"
                and time.time() - float(val.get("updated_at") or 0.0) < 180
            ):
                return "礼让后台预转码"
        return None

    @staticmethod
    def is_local_complete_file(file_entry: Mapping[str, Any]) -> Path | None:
        """Accept strictly local, complete video files; skip cloud/netdisk/partial files."""
        raw_path = str(file_entry.get("path") or "").strip()
        if not raw_path or "://" in raw_path:
            return None
        for field in ("storage_kind", "source_kind", "source", "provider"):
            val = str(file_entry.get(field) or "").strip().lower()
            if val in CLOUD_SOURCE_MARKERS:
                return None
        if bool(file_entry.get("is_remote")) or bool(file_entry.get("is_cloud")):
            return None
        path = Path(raw_path)
        if not accept_local_path(path):
            return None
        return path

    def _canonical_series_id(self, bangumi_id: int, *, item: Mapping[str, Any] | None = None) -> int:
        """Unify catalog item IDs (e.g. 4056) and bangumi_subject_id (e.g. 646154) to one key."""
        raw_id = int(bangumi_id or 0)
        sid = _extract_subject_id_from_item(item)
        if sid > 0:
            return sid
        if raw_id > 0:
            sources = getattr(self._runtime, "playback_sources", None)
            lookup = getattr(sources, "status_item_by_id", None) if sources is not None else None
            if callable(lookup):
                try:
                    resolved_item = lookup(raw_id)
                except Exception:
                    resolved_item = None
                sid = _extract_subject_id_from_item(resolved_item)
                if sid > 0:
                    return sid
        return raw_id

    def _series_id_aliases(self, bangumi_id: int, *, item: Mapping[str, Any] | None = None) -> tuple[int, list[int]]:
        """Return (canonical_id, read_ids_in_priority_order) for transparent cache unification."""
        raw_id = int(bangumi_id or 0)
        canonical = self._canonical_series_id(raw_id, item=item)
        aliases: list[int] = []
        for candidate in (canonical, raw_id):
            if candidate > 0 and candidate not in aliases:
                aliases.append(candidate)
        return canonical, aliases

    def _get_series_song_any(self, aliases: list[int], kind: str) -> dict[str, Any] | None:
        for sid in aliases:
            cached = self.store.get_series_song(sid, kind)
            if cached and isinstance(cached.get("song"), dict):
                return cached
        return None

    def _recent_watch_map(self) -> dict[int, tuple[float, float]]:
        """Map bangumi_id (both raw catalog ID and canonical subject ID) -> (latest_watch_ts, latest_episode)."""
        result: dict[int, tuple[float, float]] = {}
        try:
            with self._runtime.repository.session() as db:
                rows = db.scalars(select(UserPreference)).all()
            for row in rows:
                try:
                    prefs = json.loads(row.value_json or "{}")
                except (TypeError, ValueError):
                    continue
                if not isinstance(prefs, dict):
                    continue
                progress = prefs.get("watch_progress")
                if not isinstance(progress, dict):
                    continue
                for item in progress.values():
                    if not isinstance(item, dict):
                        continue
                    try:
                        bid = int(item.get("bangumi_id") or 0)
                        ts = float(item.get("updated_at") or item.get("received_at") or 0.0)
                        ep = float(item.get("episode") or 0.0)
                    except (TypeError, ValueError):
                        continue
                    if bid <= 0 or ts <= 0:
                        continue
                    _canonical, alias_ids = self._series_id_aliases(bid)
                    for target_id in alias_ids:
                        prev = result.get(target_id)
                        if prev is None or ts > prev[0]:
                            result[target_id] = (ts, ep)
        except Exception:
            LOG.debug("watch_progress priority read skipped", exc_info=True)
        return result

    def discover_local_episodes(self) -> list[LocalEpisodeCandidate]:
        """Read local, published episodes via the media library's root path guard."""
        candidates, self._settling_files = local_inventory(self._runtime)
        return candidates

    def prioritize_candidates(
        self,
        candidates: list[LocalEpisodeCandidate],
        existing_records: Mapping[str, dict[str, Any]],
        *,
        boost_bangumi_id: int | None = None,
    ) -> list[LocalEpisodeCandidate]:
        """Priority: boosted > recently watched > newly downloaded > series pairing > newest mtime."""
        now = time.time()
        watched = self._recent_watch_map()
        scanned_per_series: dict[int, int] = {}
        for rec in existing_records.values():
            bid = int(rec.get("bangumi_id") or 0)
            if bid > 0:
                scanned_per_series[bid] = scanned_per_series.get(bid, 0) + 1

        pending = [c for c in candidates if self._needs_rescan(existing_records.get(c.file_key))]

        boost_aliases = set(self._series_id_aliases(boost_bangumi_id)[1]) if boost_bangumi_id else set()

        def sort_key(c: LocalEpisodeCandidate) -> tuple[int, float, float]:
            is_upgrade = c.file_key in existing_records
            if boost_aliases and c.bangumi_id in boost_aliases:
                return (0 if not is_upgrade else 5, -c.mtime, c.episode)
            if is_upgrade:
                return (5, -c.mtime, c.episode)
            watch_info = watched.get(c.bangumi_id)
            if watch_info and (now - watch_info[0]) <= RECENT_WATCH_WINDOW_SECONDS:
                watch_ts, watched_ep = watch_info
                # Prioritize the next upcoming episode right after the watched episode.
                ep_dist = abs(c.episode - (watched_ep + 1.0)) if watched_ep > 0 else c.episode
                return (1, -watch_ts, ep_dist)
            if (now - c.mtime) <= NEW_DOWNLOAD_WINDOW_SECONDS:
                return (2, -c.mtime, c.episode)
            if scanned_per_series.get(c.bangumi_id, 0) == 1:
                return (3, -c.mtime, c.episode)
            return (4, -c.mtime, c.episode)

        pending.sort(key=sort_key)
        return pending

    # -------------------------------------------------------------- scanning & cross-episode backfill

    def _summarize_counts(
        self,
        total_local: int,
        records: Mapping[str, dict[str, Any]],
    ) -> tuple[int, int, int]:
        scanned = len(records)
        segments_found = 0
        songs_matched = 0
        for rec in records.values():
            segs = rec.get("segments")
            if not isinstance(segs, list):
                continue
            segments_found += len(segs)
            for seg in segs:
                if isinstance(seg, dict) and isinstance(seg.get("song"), dict):
                    songs_matched += 1
        return min(scanned, total_local) if total_local > 0 else scanned, segments_found, songs_matched

    def scan_episode_file(
        self,
        *,
        bangumi_id: int,
        episode: float,
        path: Path,
        low_priority: bool = True,
        stop_event: Any = None,
    ) -> dict[str, Any]:
        """Run acoustic analysis on one local video file, store fingerprint & backfill peers."""
        fk = file_fingerprint_key(path)
        canonical_bid, aliases = self._series_id_aliases(bangumi_id)
        peers = self.store.list_series_fingerprints(
            canonical_bid, aliases=aliases, exclude_file_key=fk,
            exclude_path=str(path.resolve()), exclude_episode=episode,
        )
        resolved_model_dir = self._resolve_model_dir()
        has_onnx = onnx_models_available(resolved_model_dir)
        analysis = analyze_episode_audio(
            self._ffmpeg_path(),
            path,
            peer_fingerprints=peers,
            model_dir=resolved_model_dir,
            low_priority=low_priority,
            stop_event=stop_event,
        )
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("acoustic scan canceled")
        if file_fingerprint_key(path) != fk:
            raise ValueError("声学扫描期间片源已变化，请重新扫描")
        # Skip persisting huge (~280 KB) cross-episode fingerprints for standalone feature films (>= 60 min)
        # that have no series peers to match against.
        is_standalone_long_film = (
            analysis.duration >= 3600.0
            and not peers
            and not any(_is_cross_verified_oped_seg(s) for s in analysis.segments)
        )
        if analysis.fingerprint_b64 and analysis.fingerprint_steps > 0 and not is_standalone_long_film:
            self.store.save_fingerprint(
                canonical_bid,
                fk,
                fp_b64=analysis.fingerprint_b64,
                steps=analysis.fingerprint_steps,
                duration=analysis.duration,
            )

        segments_payload: list[dict[str, Any]] = []
        for seg in analysis.segments:
            seg_dict = seg.to_dict()
            # Pre-attach cross-episode cached song for OP/ED immediately (0 ms, 0 network)
            # only when the cached entry is NOT an unverified instrumental OST!
            if _is_cross_verified_oped_seg(seg):
                cached = self._get_series_song_any(aliases, seg.kind)
                cached_song = cached.get("song") if isinstance(cached, dict) else None
                if (
                    isinstance(cached_song, dict)
                    and cached_song.get("title")
                    and not is_instrumental_bgm_metadata(cached_song)
                ):
                    seg_dict["song"] = cached_song
                    seg_dict["song_source"] = "series_cache"
                    seg_dict["badge_visible"] = True
                    seg_dict["lyrics_verified"] = True
            segments_payload.append(seg_dict)

        all_recognized = bool(segments_payload) and all(
            isinstance(seg.get("song"), dict) for seg in segments_payload
        )
        record = {
            "file_key": fk,
            "bangumi_id": int(canonical_bid),
            "episode": float(episode),
            "path": str(path.resolve()),
            "duration": analysis.duration,
            "segments": segments_payload,
            "scanned_at": time.time(),
            "analyzer_version": ANALYZER_VERSION if has_onnx else 2,
            "detector_backend": "onnx_interval" if has_onnx else "vocal_dsp",
            "songs_recognized": all_recognized or not segments_payload,
        }
        self.store.save_episode(fk, record)
        # If this episode found cross-episode OP/ED matching a peer, refine the peer too if missing.
        self._backfill_peer_oped(canonical_bid, fk, analysis.segments, aliases=aliases)
        return record

    def _backfill_peer_oped(
        self,
        bangumi_id: int,
        new_file_key: str,
        new_segments: list[AcousticSegment],
        *,
        aliases: list[int] | None = None,
    ) -> None:
        read_aliases = aliases or [int(bangumi_id)]
        for seg in new_segments:
            if not _is_cross_verified_oped_seg(seg) or not seg.matched_peer:
                continue
            peer_rec = self.store.get_episode(seg.matched_peer)
            if not peer_rec:
                continue
            peer_segs = [dict(item) for item in (peer_rec.get("segments") or []) if isinstance(item, dict)]
            # Reuse peer's already-recognized non-BGM vocal song into series cache if present.
            peer_existing_song: dict[str, Any] | None = None
            for item in peer_segs:
                if (
                    item.get("kind") == seg.kind
                    and isinstance(item.get("song"), dict)
                    and item.get("is_bgm_rejected") is not True
                    and item.get("badge_visible") is not False
                    and not is_instrumental_bgm_metadata(item["song"])
                ):
                    peer_existing_song = item["song"]
                    self.store.save_series_song(
                        bangumi_id, seg.kind, peer_existing_song, source_file_key=seg.matched_peer
                    )
                    break

            already_high_trust = any(
                item.get("kind") == seg.kind and str(item.get("source") or "") in HIGH_TRUST_OPED_SOURCES
                for item in peer_segs
            )
            if already_high_trust or seg.peer_start is None or seg.peer_end is None or seg.peer_end <= seg.peer_start:
                continue

            peer_start = round(float(seg.peer_start), 2)
            peer_end = round(float(seg.peer_end), 2)
            backfilled_seg: dict[str, Any] = {
                "kind": seg.kind,
                "start": peer_start,
                "end": peer_end,
                "confidence": round(seg.confidence, 3),
                "source": "cross_episode",
                "matched_peer": new_file_key,
                "cross_verified": True,
            }
            cached_song = peer_existing_song
            if cached_song is None:
                series_cached = self._get_series_song_any(read_aliases, seg.kind)
                if series_cached and isinstance(series_cached.get("song"), dict):
                    cached_song = series_cached["song"]
            if cached_song is not None:
                backfilled_seg["song"] = cached_song
                backfilled_seg["song_source"] = "series_cache"
                backfilled_seg["badge_visible"] = True

            # Replace any overlapping vocal_dsp segment of the same kind (or misclassified tail lyric).
            retained: list[dict[str, Any]] = []
            for item in peer_segs:
                it_start = float(item.get("start") or 0.0)
                it_end = float(item.get("end") or 0.0)
                overlap = min(it_end, peer_end) - max(it_start, peer_start)
                if item.get("kind") == seg.kind or (
                    overlap > 10.0 and str(item.get("source") or "") not in HIGH_TRUST_OPED_SOURCES
                ):
                    continue
                retained.append(item)
            retained.append(backfilled_seg)
            retained.sort(key=lambda item: float(item.get("start") or 0.0))
            peer_rec["segments"] = retained
            if cached_song is None:
                peer_rec["songs_recognized"] = False
            self.store.save_episode(seg.matched_peer, peer_rec)

    def run_background_cycle(
        self,
        stop_event: threading.Event,
        *,
        max_episodes_per_cycle: int = 8,
        boost_bangumi_id: int | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        """Single low-priority yielding scan pass invoked by the worker."""
        settings = self.store.get_settings()
        if not settings["enabled"]:
            return self.store.save_status({**self.store.get_status(), "state": "disabled", "reason": ""})

        stamp = self._idle_catalog_stamp()
        candidates = self.discover_local_episodes()
        stored_records = self.store.all_episode_records()
        records = {
            candidate.file_key: stored_records[candidate.file_key]
            for candidate in candidates if candidate.file_key in stored_records
        }
        total = len(candidates)
        scanned, segs_found, songs_matched = self._summarize_counts(total, records)
        pending = self.prioritize_candidates(candidates, records, boost_bangumi_id=boost_bangumi_id)

        if not pending:
            self._last_idle_stamp = None if self._settling_files else stamp
            return self.store.save_status({
                "state": "idle",
                "reason": "",
                "scanned": scanned,
                "total": total,
                "segments_found": segs_found,
                "songs_matched": songs_matched,
                "current_title": "",
            })

        attempted = 0
        has_onnx = self.onnx_detector_available()
        for candidate in pending[:max_episodes_per_cycle]:
            if stop_event.is_set() or (cancel_check is not None and cancel_check()) or not self.store.get_settings()["enabled"]:
                break
            reason = self.yield_reason()
            if reason:
                return self.store.save_status({
                    "state": "yielding",
                    "attempted": attempted,
                    "reason": reason,
                    "scanned": scanned,
                    "total": total,
                    "segments_found": segs_found,
                    "songs_matched": songs_matched,
                    "current_title": "",
                })
            if not candidate.is_current(self._runtime):
                continue
            ep_label = (
                f"第{int(candidate.episode)}集"
                if candidate.episode == int(candidate.episode) and candidate.episode > 0
                else (f"第{candidate.episode}集" if candidate.episode > 0 else "")
            )
            self.store.save_status({
                "state": "scanning",
                "reason": "",
                "scanned": scanned,
                "total": total,
                "segments_found": segs_found,
                "songs_matched": songs_matched,
                "current_title": f"{candidate.title} {ep_label}".strip(),
            })
            try:
                rec = self.scan_episode_file(
                    bangumi_id=candidate.bangumi_id,
                    episode=candidate.episode,
                    path=candidate.path,
                    low_priority=True,
                    stop_event=stop_event,
                )
                records[rec["file_key"]] = rec
                attempted += 1
                scanned, segs_found, songs_matched = self._summarize_counts(total, records)
            except InterruptedError:
                raise
            except Exception as exc:
                if not candidate.is_current(self._runtime):
                    continue
                LOG.warning("acoustic scan skipped %s", candidate.path.name, exc_info=True)
                # Only stable corrupt files get a failure record. Never count a
                # replaced or growing file as scanned, even on a decoder error.
                if not stop_event.is_set():
                    tombstone = {
                        "file_key": candidate.file_key,
                        "bangumi_id": int(candidate.bangumi_id),
                        "episode": float(candidate.episode),
                        "path": str(candidate.path.resolve()),
                        "duration": 0.0,
                        "segments": [],
                        "scanned_at": time.time(),
                        "analyzer_version": ANALYZER_VERSION if has_onnx else 2,
                        "detector_backend": "failed",
                        "scan_error": str(exc)[:200],
                        "songs_recognized": True,
                    }
                    self.store.save_episode(candidate.file_key, tombstone)
                    records[candidate.file_key] = tombstone
                    attempted += 1
                    scanned, segs_found, songs_matched = self._summarize_counts(total, records)
            # Brief cooperative breather between episodes to keep NAS disk/CPU cool.
            if stop_event.wait(0.25):
                break

        next_state = "idle" if attempted >= len(pending) else "scanning"
        return self.store.save_status({
            "attempted": attempted,
            "state": next_state if self.store.get_settings()["enabled"] else "disabled",
            "reason": "",
            "scanned": scanned,
            "total": total,
            "segments_found": segs_found,
            "songs_matched": songs_matched,
            "current_title": "",
        })

    # -------------------------------------------------------------- job-domain integration

    def _idle_catalog_stamp(self) -> tuple[object, ...] | None:
        """Use SQLite revisions, including qB publication changes independent of media scans."""
        library = getattr(self._runtime, "media_library", None)
        if library is None:
            return None
        try:
            return (
                library.repository.projection_content_revision(), download_publication(self._runtime),
                ANALYZER_VERSION, self.onnx_detector_available(),
            )
        except Exception:
            return None

    def has_pending_episodes(self) -> bool:
        """Return True when at least one local complete episode is unscanned or awaits ONNX upgrade."""
        stamp = self._idle_catalog_stamp()
        if stamp is not None and stamp == self._last_idle_stamp:
            return False
        candidates = self.discover_local_episodes()
        records = self.store.all_episode_records() if candidates else {}
        pending = any(self._needs_rescan(records.get(candidate.file_key)) for candidate in candidates)
        self._last_idle_stamp = None if pending or self._settling_files else stamp
        return pending

    def cleanup_stale_scan_jobs(self) -> int:
        """Remove duplicate queued or expired zombie acoustic_scan cards so the task list stays clean.

        Keeps at most 1 active (preferring running/canceling, else newest queued) and at most 1
        non-zombie recent terminal card.
        """
        jobs = getattr(self._runtime, "jobs", None)
        media = getattr(jobs, "media", None) if jobs is not None else None
        coordination = getattr(media, "coordination", None) if media is not None else None
        if coordination is None:
            return 0

        def build_ops(snapshot: Mapping[str, Mapping[str, Any]]) -> list[JobOp]:
            ops: list[JobOp] = []
            running_or_canceling: list[tuple[str, Mapping[str, Any]]] = []
            queued: list[tuple[str, Mapping[str, Any]]] = []
            terminal: list[tuple[str, Mapping[str, Any]]] = []
            for job_id, row in snapshot.items():
                status = str(row.get("status") or "")
                if status in {"running", "canceling"}:
                    running_or_canceling.append((job_id, row))
                elif status == "queued":
                    queued.append((job_id, row))
                else:
                    terminal.append((job_id, row))
            # If any scan is already running/canceling, drop all redundant queued duplicates;
            # otherwise keep only the newest single queued job.
            queued.sort(key=lambda item: str(item[1].get("created_at") or ""), reverse=True)
            redundant_queued = queued if running_or_canceling else queued[1:]
            for job_id, _row in redundant_queued:
                ops.append(DeleteOp(job_id=job_id))
            # Drop expired zombie-queue duplicates and keep at most 1 recent terminal acoustic_scan card.
            non_zombie_terminal: list[tuple[str, Mapping[str, Any]]] = []
            for job_id, row in terminal:
                if str(row.get("error_key") or "") == "jobs.zombie.error":
                    ops.append(DeleteOp(job_id=job_id))
                else:
                    non_zombie_terminal.append((job_id, row))
            non_zombie_terminal.sort(
                key=lambda item: str(item[1].get("completed_at") or item[1].get("updated_at") or item[1].get("created_at") or ""),
                reverse=True,
            )
            for job_id, _row in non_zombie_terminal[1:]:
                ops.append(DeleteOp(job_id=job_id))
            return ops

        try:
            return int(coordination.reconcile("acoustic_scan", JobActor.system(), build_ops))
        except Exception:
            LOG.debug("acoustic_scan job cleanup skipped", exc_info=True)
            return 0

    def ensure_scan_job(self) -> dict[str, Any] | None:
        """Create or reuse a single active acoustic_scan job so the scan never spams the task list."""
        jobs = getattr(self._runtime, "jobs", None)
        media = getattr(jobs, "media", None) if jobs is not None else None
        if media is None:
            return None
        self.cleanup_stale_scan_jobs()

        def plan(snapshot: Mapping[str, Mapping[str, Any]]) -> JobSubmission | dict[str, Any]:
            for job in snapshot.values():
                if isinstance(job, dict) and job.get("status") in {"queued", "running", "canceling"}:
                    return dict(job)
            return JobSubmission(
                job_type="acoustic_scan",
                job_id=f"acoustic-{secrets.token_hex(12)}",
                title="声学识别扫描（OP/ED/插入曲）",
                actor=JobActor.system(),
                message="已加入低优先级声学扫描队列。",
                percent=2,
                extra={"system_task": True, "cancelable": True, "dedupe_key": "acoustic-scan-cycle"},
            )

        result = media.submission.submit_atomic("acoustic_scan", plan)
        return dict(media.queries.public_projection(result.job))

    def run_scan_job(self, job_id: str, stop_event: StopSignal | None = None) -> None:
        """Job-domain entry: run yield-aware scan cycles until idle/yielded/disabled."""
        jobs = getattr(self._runtime, "jobs", None)
        media = getattr(jobs, "media", None) if jobs is not None else None
        if media is None:
            return
        claim = media.execution.claim(job_id, "acoustic_scan", initial={"percent": 4, "message": "正在读取媒体库..."})
        if not claim.ok:
            return
        assert claim.job is not None
        token = claim.token
        attempted = 0
        try:
            while True:
                if (stop_event is not None and stop_event.is_set()) or (
                    media.execution.cancel_requested(job_id)
                ):
                    raise InterruptedError("acoustic scan canceled")
                boost = getattr(self, "_pending_boost_bid", None)
                self._pending_boost_bid = None
                cycle_stop = stop_event if isinstance(stop_event, threading.Event) else threading.Event()
                status = self.run_background_cycle(
                    cycle_stop,
                    boost_bangumi_id=boost,
                    cancel_check=lambda: bool(media.execution.cancel_requested(job_id)),
                )
                if media.execution.cancel_requested(job_id):
                    raise InterruptedError("acoustic scan canceled")
                scanned = int(status.get("scanned") or 0)
                total = int(status.get("total") or 0)
                segs = int(status.get("segments_found") or 0)
                songs = int(status.get("songs_matched") or 0)
                state = str(status.get("state") or "idle")
                percent = 92 if total <= 0 else min(92, 4 + int(88 * scanned / max(1, total)))
                state_label = {
                    "scanning": "扫描中",
                    "yielding": "礼让暂停",
                    "idle": "本轮完成",
                    "disabled": "已停用",
                }.get(state, state)
                attempted += int(status.get("attempted") or 0) if state != "disabled" else 0
                message = f"{state_label} · 本次处理 {attempted} 集 · 片库累计 {scanned}/{total} 集 · 发现 {segs} 段歌曲 · 已识曲 {songs} 首"
                prog = media.execution.progress(job_id, token=token, percent=percent, message=message)
                if prog is not None and getattr(prog, "ok", True) is False:
                    LOG.warning("acoustic scan lost execution ownership job_id=%s reason=%s", job_id, getattr(prog, "reason", ""))
                    return
                if state in {"idle", "disabled", "yielding"}:
                    media.execution.complete(
                        job_id, token=token,
                        message=message,
                        result={"attempted": attempted, "scanned": scanned, "total": total,
                                "segments_found": segs, "songs_matched": songs, "state": state},
                    )
                    return
                if stop_event is not None and stop_event.is_set():
                    media.execution.complete(
                        job_id, token=token, message="已停止；本轮结果已保留。",
                        result={"scanned": scanned, "total": total,
                                "segments_found": segs, "songs_matched": songs, "state": "stopped"},
                    )
                    return
        except InterruptedError:
            media.execution.finish_canceled(job_id, token=token)

    # -------------------------------------------------------------- on-demand NCM-AFP recognition

    def recognize_episode_songs(
        self,
        *,
        bangumi_id: int,
        episode: float,
        path: Path,
        stop_event: StopSignal | None = None,
        expected_key: str | None = None,
    ) -> dict[str, Any]:
        """Ensure episode is acoustically scanned and run NCM-AFP on uncached segments (OP/ED first, incremental save)."""
        fk = file_fingerprint_key(path)
        if expected_key is not None and fk != expected_key:
            raise InterruptedError("acoustic source changed")

        def check_active() -> None:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("recognition canceled")
            if file_fingerprint_key(path) != fk:
                raise ValueError("歌曲识别期间片源已变化，请重新扫描")

        check_active()
        canonical_bid, aliases = self._series_id_aliases(bangumi_id)
        record = self.store.get_episode(fk)
        if record is None:
            record = self.scan_episode_file(
                bangumi_id=canonical_bid, episode=episode, path=path, low_priority=True, stop_event=stop_event,
            )
            check_active()
            fk = str(record["file_key"])
        else:
            rec_bid = int(record.get("bangumi_id") or 0)
            if rec_bid > 0 and rec_bid not in aliases:
                aliases.append(rec_bid)

        updated_segments: list[dict[str, Any]] = [
            dict(raw) for raw in (record.get("segments") or []) if isinstance(raw, dict)
        ]
        changed = False
        already_recognized = bool(record.get("songs_recognized"))
        had_transient_error = False
        if canonical_bid > 0 and int(record.get("bangumi_id") or 0) != canonical_bid:
            record["bangumi_id"] = canonical_bid
            changed = True

        # Process OP/ED wave first (up to 2 concurrent probes), flush incrementally so live player
        # polls surface OP/ED immediately, then process insert lyrics in 2-way parallel waves.
        oped_indices = sorted(
            (idx for idx, s in enumerate(updated_segments) if str(s.get("kind") or "lyric") in {"op", "ed"}),
            key=lambda idx: (
                0 if str(updated_segments[idx].get("kind") or "") == "op" else 1,
                float(updated_segments[idx].get("start") or 0.0),
            ),
        )
        lyric_indices = sorted(
            (idx for idx, s in enumerate(updated_segments) if str(s.get("kind") or "lyric") not in {"op", "ed"}),
            key=lambda idx: float(updated_segments[idx].get("start") or 0.0),
        )

        def _neighbor_bounds(seg_idx: int) -> tuple[float, float | None]:
            cur_s = float(updated_segments[seg_idx].get("start") or 0.0)
            cur_e = float(updated_segments[seg_idx].get("end") or 0.0)
            prev_end = 0.0
            next_start: float | None = None
            for other_idx, other in enumerate(updated_segments):
                if other_idx == seg_idx or other.get("is_bgm_rejected") is True:
                    continue
                os_val = float(other.get("start") or 0.0)
                oe_val = float(other.get("end") or 0.0)
                if oe_val <= cur_s + 1.0:
                    prev_end = max(prev_end, oe_val)
                elif os_val >= cur_e - 1.0:
                    next_start = os_val if next_start is None else min(next_start, os_val)
            return prev_end, next_start

        def _probe_segment_ncm(seg_idx: int) -> tuple[int, Any, bool | None, str, list[dict[str, Any]], bool]:
            check_active()
            seg_ref = updated_segments[seg_idx]
            seg_opener = self._opener_factory() if self._opener_factory is not None else None
            try:
                matched_song = recognize_interval_song(
                    self._ffmpeg_path(),
                    path,
                    float(seg_ref.get("start") or 0.0),
                    float(seg_ref.get("end") or 0.0),
                    opener=seg_opener,
                    low_priority=True, stop_event=stop_event,
                )
            except NcmTransientError as exc:
                LOG.warning(
                    "acoustic ncm-afp transient failure kind=%s start=%.1fs: %s",
                    seg_ref.get("kind"),
                    float(seg_ref.get("start") or 0.0),
                    exc,
                )
                return seg_idx, None, None, "", [], True
            check_active()
            if matched_song is None:
                return seg_idx, None, None, "", [], False
            has_lyr = check_netease_song_has_lyrics(matched_song.song_id, opener=seg_opener)
            check_active()
            lyr_ref = get_cached_netease_song_lyrics(matched_song.song_id) if has_lyr is True else ""
            lyr_lrc = get_cached_netease_song_lrc(matched_song.song_id) if has_lyr is True else []
            return seg_idx, matched_song, has_lyr, lyr_ref, lyr_lrc, False

        def _process_wave(indices: list[int]) -> None:
            nonlocal changed, had_transient_error
            check_active()
            to_probe: list[int] = []
            for idx in indices:
                seg = updated_segments[idx]
                kind = str(seg.get("kind") or "lyric")
                if isinstance(seg.get("song"), dict):
                    seg.setdefault("badge_visible", True)
                    continue
                if seg.get("is_bgm_rejected") is True or seg.get("lyrics_verified") is False:
                    continue
                if already_recognized and not _is_retryable_unmatched_oped_seg(seg):
                    continue
                # 1. Cross-episode OP/ED song cache (0 ms, 0 network calls), skipping any stale OST entries.
                if _is_cross_verified_oped_seg(seg):
                    cached = self._get_series_song_any(aliases, kind)
                    cached_song = cached.get("song") if isinstance(cached, dict) else None
                    if (
                        isinstance(cached_song, dict)
                        and cached_song.get("title")
                        and not is_instrumental_bgm_metadata(cached_song)
                    ):
                        seg["song"] = dict(cached_song)
                        seg["song_source"] = "series_cache"
                        seg["badge_visible"] = True
                        seg["lyrics_verified"] = True
                        changed = True
                        record["segments"] = updated_segments
                        self.store.save_episode(fk, record)
                        continue
                to_probe.append(idx)

            # Run uncached NCM-AFP probes in pairs of 2 (~2x faster on OP+ED and multi-song movies)
            # while flushing after every pair so live WatchPage polls display results immediately.
            for batch_start in range(0, len(to_probe), 2):
                batch_idxs = to_probe[batch_start : batch_start + 2]
                if len(batch_idxs) == 1:
                    probe_outcomes = [_probe_segment_ncm(batch_idxs[0])]
                else:
                    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="acoustic-ncm") as pool:
                        futs = [pool.submit(_probe_segment_ncm, i) for i in batch_idxs]
                        probe_outcomes = [f.result() for f in futs]

                check_active()
                wave_matched_any = False
                for idx, matched, has_lyrics, lyrics_ref, lyrics_lrc, is_transient in probe_outcomes:
                    if is_transient:
                        had_transient_error = True
                        continue
                    seg = updated_segments[idx]
                    kind = str(seg.get("kind") or "lyric")
                    source = str(seg.get("source") or "")
                    if matched is not None:
                        suspect_ost = is_instrumental_bgm_metadata(matched)
                        is_bgm = False
                        lyrics_verified = False
                        if has_lyrics is True and not is_explicit_instrumental_title(matched.title):
                            lyrics_verified = True
                        elif (
                            has_lyrics is False
                            or (has_lyrics is None and suspect_ost)
                            or (has_lyrics is None and kind == "lyric" and source == "vocal_dsp")
                        ):
                            is_bgm = True

                        if is_bgm:
                            LOG.info(
                                "acoustic rejected instrumental/pure-music match kind=%s src=%s title=%r album=%r",
                                kind, source, matched.title, matched.album,
                            )
                            seg["song"] = None
                            seg["badge_visible"] = False
                            seg["is_bgm_rejected"] = True
                            seg["lyrics_verified"] = False
                            changed = True
                        else:
                            song_dict = matched.to_dict()
                            if lyrics_ref:
                                song_dict["lyrics_ref"] = lyrics_ref
                            if lyrics_lrc:
                                song_dict["lyrics_lrc"] = lyrics_lrc
                            if matched.song_origin_sec is not None:
                                prev_bound, next_bound = _neighbor_bounds(idx)
                                ref_s, ref_e, ref_changed = refine_song_interval_boundaries(
                                    self._ffmpeg_path(),
                                    path,
                                    float(seg.get("start") or 0.0),
                                    float(seg.get("end") or 0.0),
                                    float(record.get("duration") or 0.0),
                                    matched,
                                    source=source,
                                    prev_bound=prev_bound,
                                    next_bound=next_bound,
                                    opener=self._opener_factory() if self._opener_factory is not None else None,
                                    low_priority=True, stop_event=stop_event,
                                )
                                check_active()
                                if ref_changed:
                                    seg["start"] = ref_s
                                    seg["end"] = ref_e
                            seg["boundary_refined"] = True
                            seg["song"] = song_dict
                            seg["song_source"] = "ncm_afp"
                            seg["badge_visible"] = True
                            if lyrics_verified:
                                seg["lyrics_verified"] = True
                            changed = True
                            wave_matched_any = True
                            _reconcile_segment_roles(updated_segments, float(record.get("duration") or 0.0))
                            reconciled_kind = str(seg.get("kind") or kind)
                            if reconciled_kind in {"op", "ed"} and _is_cross_verified_oped_seg(seg):
                                self.store.save_series_song(canonical_bid, reconciled_kind, song_dict, source_file_key=fk)
                    else:
                        seg["song"] = None
                        seg["badge_visible"] = False
                        changed = True

                if wave_matched_any:
                    record["segments"] = updated_segments
                    self.store.save_episode(fk, record)

        _process_wave(oped_indices)
        if not already_recognized:
            _process_wave(lyric_indices)

        check_active()
        _reconcile_segment_roles(updated_segments, float(record.get("duration") or 0.0))
        record["segments"] = updated_segments
        # 传输/上游异常不把记录永久锁死为 songs_recognized=True, 仅记短期冷却
        # 避免前端 3s 轮询反复触发重探; 正常完成(含真实 HTTP 200 无匹配)再落库。
        if had_transient_error:
            record["recognition_retry_after"] = time.time() + TRANSIENT_RETRY_COOLDOWN_SECONDS
            self.store.save_episode(fk, record)
            return record
        # 首次识别必须落库(否则无段结果每轮重扫), 稳态轮询缓存命中且无变化
        # 时跳过写库, 消除前端每几秒轮询造成的 SQLite 写放大(2026-12-03 审查 F-09)。
        if changed or not already_recognized:
            record["songs_recognized"] = True
            record["recognized_at"] = time.time()
            record.pop("recognition_retry_after", None)
            self.store.save_episode(fk, record)
        return record

    def _unmatched_oped_recovery_state(
        self,
        record: Mapping[str, Any] | None,
        *,
        aliases: list[int],
        now: float,
    ) -> tuple[bool, bool]:
        """Return (can_fill_from_series_cache, can_reprobe_online) for a recognized episode."""
        if not isinstance(record, Mapping) or not record.get("songs_recognized"):
            return False, False
        can_fill_from_cache = False
        can_reprobe_online = False
        retry_after = float(record.get("recognition_retry_after") or 0.0)
        last_ts = float(record.get("recognized_at") or record.get("scanned_at") or 0.0)
        cooldown_elapsed = now >= retry_after and (now - last_ts) >= UNMATCHED_OPED_RETRY_COOLDOWN_SECONDS
        for seg in record.get("segments") or []:
            if not _is_retryable_unmatched_oped_seg(seg):
                continue
            kind = str(seg.get("kind") or "")
            if _is_cross_verified_oped_seg(seg):
                cached = self._get_series_song_any(aliases, kind)
                cached_song = cached.get("song") if isinstance(cached, dict) else None
                if (
                    isinstance(cached_song, dict)
                    and cached_song.get("title")
                    and not is_instrumental_bgm_metadata(cached_song)
                ):
                    can_fill_from_cache = True
                    continue
            if cooldown_elapsed:
                can_reprobe_online = True
        return can_fill_from_cache, can_reprobe_online

    def _fill_unmatched_oped_from_series_cache(
        self,
        *,
        file_key: str,
        record: dict[str, Any],
        canonical_bid: int,
        aliases: list[int],
        require_all: bool = False,
    ) -> bool:
        """Immediately populate cross-verified unmatched OP/ED segments from series cache (0 network calls)."""
        updated_segments = [dict(raw) for raw in (record.get("segments") or []) if isinstance(raw, dict)]
        changed = False
        for seg in updated_segments:
            if not _is_retryable_unmatched_oped_seg(seg) or not _is_cross_verified_oped_seg(seg):
                continue
            kind = str(seg.get("kind") or "")
            cached = self._get_series_song_any(aliases, kind)
            cached_song = cached.get("song") if isinstance(cached, dict) else None
            if (
                isinstance(cached_song, dict)
                and cached_song.get("title")
                and not is_instrumental_bgm_metadata(cached_song)
            ):
                seg["song"] = dict(cached_song)
                seg["song_source"] = "series_cache"
                seg["badge_visible"] = True
                seg["lyrics_verified"] = True
                changed = True
        if require_all:
            if not updated_segments or len(updated_segments) != len(record["segments"]) or not all(
                isinstance(seg.get("song"), dict) and seg["song"].get("title") for seg in updated_segments
            ):
                return False
            record["songs_recognized"] = True
            record["recognized_at"] = time.time()
            record.pop("recognition_retry_after", None)
            changed = True
        if changed:
            if canonical_bid > 0:
                record["bangumi_id"] = canonical_bid
            _reconcile_segment_roles(updated_segments, float(record.get("duration") or 0.0))
            record["segments"] = updated_segments
            self.store.save_episode(file_key, record)
        return changed

    @staticmethod
    def _record_needs_song_enrichment(record: Mapping[str, Any] | None) -> bool:
        """Return True when a legacy recognized episode has visible NCM songs lacking boundary/LRC enrichment."""
        if not isinstance(record, Mapping) or not record.get("songs_recognized"):
            return False
        if int(record.get("analyzer_version") or 0) < 4:
            return False
        for seg in record.get("segments") or []:
            if not isinstance(seg, Mapping):
                continue
            song = seg.get("song")
            if (
                not isinstance(song, Mapping)
                or not song.get("title")
                or seg.get("badge_visible") is False
                or seg.get("is_bgm_rejected") is True
                or seg.get("lyrics_verified") is False
            ):
                continue
            if seg.get("boundary_refined") is not True and str(seg.get("song_source") or "") == "ncm_afp":
                return True
        return False

    def enrich_episode_song_details(
        self, video_path: Path, *, stop_event: StopSignal | None = None, expected_key: str | None = None,
    ) -> bool:
        """Best-effort upgrade of legacy recognized song segments with NCM-AFP boundary refinement & timed LRC."""
        try:
            if not video_path.is_file():
                return False
            fk = file_fingerprint_key(video_path)
        except OSError:
            return False
        if expected_key is not None and fk != expected_key:
            return False

        def check_active() -> None:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("enrichment canceled")
            if file_fingerprint_key(video_path) != fk:
                raise InterruptedError("acoustic source changed")

        record = self.store.get_episode(fk)
        if not self._record_needs_song_enrichment(record):
            return False
        assert record is not None
        updated_segments: list[dict[str, Any]] = [
            dict(raw) for raw in (record.get("segments") or []) if isinstance(raw, dict)
        ]
        duration = float(record.get("duration") or 0.0)
        changed = False
        for idx, seg in enumerate(updated_segments):
            song = seg.get("song")
            if (
                not isinstance(song, dict)
                or not song.get("title")
                or seg.get("badge_visible") is False
                or seg.get("is_bgm_rejected") is True
                or seg.get("lyrics_verified") is False
                or seg.get("boundary_refined") is True
                or str(seg.get("song_source") or "") != "ncm_afp"
            ):
                continue
            seg_opener = self._opener_factory() if self._opener_factory is not None else None
            check_active()
            song_copy = dict(song)
            matched_song: RecognizedSong | None = None
            raw_origin = song_copy.get("song_origin_sec")
            if raw_origin is None:
                matched_song = recognize_interval_song(
                    self._ffmpeg_path(),
                    video_path,
                    float(seg.get("start") or 0.0),
                    float(seg.get("end") or 0.0),
                    opener=seg_opener, low_priority=True, stop_event=stop_event,
                )
                check_active()
                if matched_song is not None and matched_song.song_origin_sec is not None:
                    song_copy["song_origin_sec"] = round(float(matched_song.song_origin_sec), 3)
                    if matched_song.duration_ms > 0:
                        song_copy["duration_ms"] = int(matched_song.duration_ms)
            else:
                try:
                    matched_song = RecognizedSong(
                        song_id=int(song_copy.get("song_id") or 0),
                        title=str(song_copy.get("title") or ""),
                        artists=str(song_copy.get("artists") or ""),
                        album=str(song_copy.get("album") or ""),
                        cover_url=str(song_copy.get("cover_url") or ""),
                        netease_url=str(song_copy.get("netease_url") or ""),
                        start_offset_ms=int(song_copy.get("start_offset_ms") or 0),
                        duration_ms=int(song_copy.get("duration_ms") or 0),
                        song_origin_sec=float(raw_origin),
                    )
                except (TypeError, ValueError):
                    matched_song = None

            sid = int((matched_song.song_id if matched_song else song_copy.get("song_id")) or 0)
            if sid > 0 and not song_copy.get("lyrics_lrc"):
                has_lyr = check_netease_song_has_lyrics(sid, opener=seg_opener)
                if has_lyr is True:
                    lyr_ref = get_cached_netease_song_lyrics(sid)
                    lyr_lrc = get_cached_netease_song_lrc(sid)
                    if lyr_ref and not song_copy.get("lyrics_ref"):
                        song_copy["lyrics_ref"] = lyr_ref
                    if lyr_lrc:
                        song_copy["lyrics_lrc"] = lyr_lrc

            if matched_song is not None and matched_song.song_origin_sec is not None:
                cur_s = float(seg.get("start") or 0.0)
                cur_e = float(seg.get("end") or 0.0)
                prev_end = 0.0
                next_start: float | None = None
                for other_idx, other in enumerate(updated_segments):
                    if other_idx == idx or other.get("is_bgm_rejected") is True:
                        continue
                    os_val = float(other.get("start") or 0.0)
                    oe_val = float(other.get("end") or 0.0)
                    if oe_val <= cur_s + 1.0:
                        prev_end = max(prev_end, oe_val)
                    elif os_val >= cur_e - 1.0:
                        next_start = os_val if next_start is None else min(next_start, os_val)
                ref_s, ref_e, ref_changed = refine_song_interval_boundaries(
                    self._ffmpeg_path(),
                    video_path,
                    cur_s,
                    cur_e,
                    duration,
                    matched_song,
                    source=str(seg.get("source") or ""),
                    prev_bound=prev_end,
                    next_bound=next_start,
                    opener=seg_opener, low_priority=True, stop_event=stop_event,
                )
                check_active()
                if ref_changed:
                    seg["start"] = ref_s
                    seg["end"] = ref_e
            seg["song"] = song_copy
            seg["boundary_refined"] = True
            changed = True

        if changed:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("enrichment canceled")
            if file_fingerprint_key(video_path) != fk:
                return False
            _reconcile_segment_roles(updated_segments, duration)
            record["segments"] = updated_segments
            self.store.save_episode(fk, record)
        return changed

    def _spawn_on_demand_enrich(
        self, *, path: Path, file_key: str, selection_current: Callable[[], bool],
    ) -> bool:
        def run(stop: threading.Event) -> None:
            if not stop.is_set() and selection_current():
                self.enrich_episode_song_details(path, stop_event=stop, expected_key=file_key)

        return self._on_demand.submit(file_key, run)

    def _spawn_on_demand_recognize(
        self, *, bangumi_id: int, episode: float, path: Path, file_key: str,
        selection_current: Callable[[], bool],
    ) -> bool:
        def run(stop: threading.Event) -> None:
            if not stop.is_set() and selection_current():
                self.recognize_episode_songs(
                    bangumi_id=bangumi_id, episode=episode, path=path, stop_event=stop, expected_key=file_key,
                )

        return self._on_demand.submit(file_key, run)

    def _resolve_episode_target(
        self,
        bangumi_id: int,
        episode: float,
        file_index: int,
        episode_kind: str = "tv",
    ) -> tuple[Path | None, int, list[int]]:
        payload = self._runtime.playback_sources.video_payload(
            int(bangumi_id), float(episode), int(file_index), episode_kind
        )
        item = payload.get("item") if isinstance(payload, dict) and isinstance(payload.get("item"), Mapping) else None
        canonical_bid, aliases = self._series_id_aliases(bangumi_id, item=item)
        if not isinstance(payload, dict) or not isinstance(payload.get("file"), dict):
            return None, canonical_bid, aliases
        file_entry = payload["file"]
        local_path = self.is_local_complete_file(file_entry)
        if local_path is None:
            return None, canonical_bid, aliases
        try:
            resolved: Path = self._runtime.playback_sources.ensure_media_file_path(local_path)
            return resolved, canonical_bid, aliases
        except Exception:
            return None, canonical_bid, aliases

    def _resolve_episode_path(
        self,
        bangumi_id: int,
        episode: float,
        file_index: int,
        episode_kind: str = "tv",
    ) -> Path | None:
        path, _canonical, _aliases = self._resolve_episode_target(
            bangumi_id, episode, file_index, episode_kind
        )
        return path

    def _public_segments(self, record: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        if not isinstance(record, Mapping):
            return []
        raw_list = record.get("segments")
        if not isinstance(raw_list, list):
            return []
        # Work on shallow copies so role reconciliation fixes legacy DB records on read too!
        candidates: list[dict[str, Any]] = []
        for item in raw_list:
            if not isinstance(item, dict):
                continue
            song = item.get("song")
            # STRICT DISPLAY RULE: only show when matched on NetEase AND NOT pure instrumental!
            if not isinstance(song, dict) or not song.get("title"):
                continue
            if (
                item.get("badge_visible") is False
                or item.get("is_bgm_rejected") is True
                or item.get("lyrics_verified") is False
            ):
                continue
            if not item.get("lyrics_verified") and is_instrumental_bgm_metadata(song):
                continue
            candidates.append(dict(item))

        _reconcile_segment_roles(candidates, float(record.get("duration") or 0.0))

        visible: list[dict[str, Any]] = []
        for item in candidates:
            song = item["song"]
            visible.append({
                "kind": str(item.get("kind") or "lyric"),
                "start": float(item.get("start") or 0.0),
                "end": float(item.get("end") or 0.0),
                "confidence": float(item.get("confidence") or 0.0),
                "source": str(item.get("source") or ""),
                "song": {
                    "song_id": int(song.get("song_id") or 0),
                    "title": str(song.get("title") or ""),
                    "artists": str(song.get("artists") or ""),
                    "album": str(song.get("album") or ""),
                    "cover_url": str(song.get("cover_url") or ""),
                    "netease_url": str(song.get("netease_url") or ""),
                },
            })
        visible.sort(key=lambda seg: seg["start"])
        return visible

    def _timeline_segments(self, record: Mapping[str, Any] | None) -> list[dict[str, Any]]:
        """Timeline markers strictly require a matched non-instrumental NetEase vocal song."""
        return self._public_segments(record)

    def episode_payload(
        self,
        bangumi_id: int,
        episode: float,
        file_index: int = 0,
        episode_kind: str = "tv",
        *,
        trigger_if_needed: bool = False,
    ) -> dict[str, Any]:
        settings = self.store.get_settings()
        if not settings["enabled"]:
            return {
                "ok": True,
                "enabled": False,
                "song_recognize_enabled": False,
                "state": "disabled",
                "segments": [],
                "timeline_segments": [],
            }
        path, canonical_bid, aliases = self._resolve_episode_target(
            bangumi_id, episode, file_index, episode_kind
        )
        if path is None:
            return {
                "ok": True,
                "enabled": True,
                "song_recognize_enabled": settings["effective_song_recognize"],
                "state": "unavailable",
                "segments": [],
                "timeline_segments": [],
            }
        fk = file_fingerprint_key(path)
        record = self.store.get_episode(fk)
        in_flight = self._on_demand.contains(fk)

        def selection_current() -> bool:
            if not self.store.get_settings()["effective_song_recognize"]:
                return False
            current, series_id, _ = self._resolve_episode_target(bangumi_id, episode, file_index, episode_kind)
            return current == path and series_id == canonical_bid and file_fingerprint_key(path) == fk

        def request_recognition() -> bool:
            submitted = self._spawn_on_demand_recognize(
                bangumi_id=canonical_bid, episode=episode, path=path, file_key=fk, selection_current=selection_current,
            )
            return submitted or self._on_demand.contains(fk)

        if not settings["effective_song_recognize"]:
            public_segs = self._public_segments(record)
            return {
                "ok": True,
                "enabled": True,
                "song_recognize_enabled": False,
                "state": "ready" if record is not None else "pending",
                "segments": public_segs,
                "timeline_segments": public_segs,
            }

        if record is not None and record.get("songs_recognized"):
            rec_bid = int(record.get("bangumi_id") or 0)
            if rec_bid > 0 and rec_bid not in aliases:
                aliases.append(rec_bid)
            now = time.time()
            can_fill_from_cache, can_reprobe_online = self._unmatched_oped_recovery_state(
                record, aliases=aliases, now=now
            )
            if can_fill_from_cache and not in_flight:
                self._fill_unmatched_oped_from_series_cache(
                    file_key=fk, record=record, canonical_bid=canonical_bid, aliases=aliases
                )
                _, can_reprobe_online = self._unmatched_oped_recovery_state(
                    record, aliases=aliases, now=now
                )
            if trigger_if_needed and not in_flight:
                if can_reprobe_online:
                    in_flight = request_recognition()
                elif self._record_needs_song_enrichment(record):
                    in_flight = self._spawn_on_demand_enrich(
                        path=path, file_key=fk, selection_current=selection_current,
                    ) or self._on_demand.contains(fk)
            public_segs = self._public_segments(record)
            return {
                "ok": True,
                "enabled": True,
                "song_recognize_enabled": True,
                "state": "recognizing" if in_flight else "ready",
                "segments": public_segs,
                "timeline_segments": public_segs,
            }

        # Instant cross-episode cache check before spawning any background work!
        if record is not None:
            rec_bid = int(record.get("bangumi_id") or 0)
            if rec_bid > 0 and rec_bid not in aliases:
                aliases.append(rec_bid)
            # Never delegate a read (including a guest GET) to the online
            # recognizer. Validate and fill usable cached vocals in one pass.
            if not in_flight and self._fill_unmatched_oped_from_series_cache(
                file_key=fk, record=record, canonical_bid=canonical_bid, aliases=aliases, require_all=True,
            ):
                public_segs = self._public_segments(record)
                return {
                    "ok": True,
                    "enabled": True,
                    "song_recognize_enabled": True,
                    "state": "ready",
                    "segments": public_segs,
                    "timeline_segments": public_segs,
                }

        retry_after = float(record.get("recognition_retry_after") or 0.0) if isinstance(record, Mapping) else 0.0
        if trigger_if_needed and not in_flight and time.time() >= retry_after:
            in_flight = request_recognition()

        public_segs = self._public_segments(record)
        return {
            "ok": True,
            "enabled": True,
            "song_recognize_enabled": True,
            "state": "recognizing" if in_flight else ("pending" if record is None else "unrecognized"),
            "segments": public_segs,
            "timeline_segments": public_segs,
        }

    # -------------------------------------------------------------- AI subtitle feedback

    def episode_scan_for_video(self, video_path: Path) -> tuple[bool, list[dict[str, Any]]]:
        """Return (authoritative_onnx_scanned, cleaned_intervals) for AI subtitle gap rescue & role tagging."""
        try:
            if not video_path.is_file():
                return False, []
            fk = file_fingerprint_key(video_path)
        except OSError:
            return False, []
        record = self.store.get_episode(fk)
        if not record:
            return False, []
        authoritative = str(record.get("detector_backend") or "") == "onnx_interval"
        raw_segments = record.get("segments")
        if not isinstance(raw_segments, list):
            return authoritative, []

        songs_recognized = bool(record.get("songs_recognized"))
        candidates: list[dict[str, Any]] = []
        for item in raw_segments:
            if not isinstance(item, dict):
                continue
            kind = str(item.get("kind") or "").strip().lower()
            if kind not in {"op", "ed", "lyric"}:
                continue
            start = float(item.get("start") or 0.0)
            end = float(item.get("end") or 0.0)
            if end - start < 20.0:
                continue
            # Never feed rejected instrumental BGM or failed lyric verification into AI subtitles.
            if item.get("is_bgm_rejected") is True or item.get("lyrics_verified") is False:
                continue
            if kind == "lyric" and item.get("badge_visible") is False:
                continue
            if songs_recognized and item.get("badge_visible") is False:
                continue
            song_obj = item.get("song")
            is_trusted_oped = kind in {"op", "ed"} and str(item.get("source") or "") in HIGH_TRUST_OPED_SOURCES
            if (
                not is_trusted_oped
                and isinstance(song_obj, dict)
                and not item.get("lyrics_verified")
                and is_instrumental_bgm_metadata(song_obj)
            ):
                continue
            candidates.append(dict(item))

        # Reconcile OP/ED roles on copies so legacy v1/v2/v3 records also feed clean roles before rescan.
        _reconcile_segment_roles(candidates, float(record.get("duration") or 0.0))

        intervals: list[dict[str, Any]] = []
        for item in candidates:
            entry: dict[str, Any] = {
                "kind": str(item.get("kind") or "lyric"),
                "start": float(item.get("start") or 0.0),
                "end": float(item.get("end") or 0.0),
                "confidence": float(item.get("confidence") or 0.0),
                "source": str(item.get("source") or ""),
            }
            song_obj = item.get("song")
            if isinstance(song_obj, dict):
                song_title = str(song_obj.get("title") or "").strip()
                lyrics_ref = str(song_obj.get("lyrics_ref") or "").strip()
                if song_title:
                    entry["song_title"] = song_title
                if lyrics_ref:
                    entry["lyrics_ref"] = lyrics_ref
                raw_origin = song_obj.get("song_origin_sec")
                if isinstance(raw_origin, (int, float)):
                    entry["song_origin_sec"] = round(float(raw_origin), 3)
                raw_lrc = song_obj.get("lyrics_lrc")
                if isinstance(raw_lrc, list) and raw_lrc:
                    entry["lyrics_lrc"] = [
                        {"t": float(row["t"]), "text": str(row["text"])}
                        for row in raw_lrc
                        if isinstance(row, Mapping) and isinstance(row.get("t"), (int, float)) and str(row.get("text") or "").strip()
                    ]
            intervals.append(entry)
        intervals.sort(key=lambda seg: seg["start"])
        return authoritative, intervals

    def intervals_for_video(self, video_path: Path) -> list[dict[str, Any]]:
        """Read-only lookup of acoustic OP/ED/lyric intervals to feed into AI subtitle generation."""
        _authoritative, intervals = self.episode_scan_for_video(video_path)
        return intervals

"""Public playback metadata presentation, independent of legacy Monitor and HTTP."""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path
from typing import Any, TypeVar

from ..capabilities.external import ContextExternalExecution, ExecutionControl
from .adaptive_playback import public_recipe
from .files import media_version_token
from .quality_recipes import QualityRecipe
from .request_timing import playback_stage
from .rules import infer_video_height_from_name, video_quality_options
from .transcode_rules import (
    TRANSCODE_ENCODE_POLICY_VERSION,
    probed_source_height_tiers,
    transcode_multi_variant_tiers,
    transcode_profile_ladder,
    video_requires_compat_transcode,
)

_T = TypeVar("_T")


class PlaybackPresentationService:
    def __init__(
        self,
        *,
        video: Callable[[int, int | float, int, str], dict[str, Any]],
        metadata: Callable[[Path], dict[str, Any]],
        duration: Callable[[Path], float | None],
        cached_cover: Callable[[str], str | None],
        multi_variant: Callable[[], bool],
        execution: ExecutionControl | None = None,
        quality_recipe: Callable[[Path], QualityRecipe | None] | None = None,
    ) -> None:
        self._video, self._metadata, self._duration = video, metadata, duration
        self._cached_cover, self._multi_variant = cached_cover, multi_variant
        self.execution = execution if execution is not None else ContextExternalExecution()
        self.quality_recipe = quality_recipe

    def _observe(self, callback: Callable[[], _T]) -> _T:
        self.execution.checkpoint()
        try:
            value = callback()
        except BaseException:
            self.execution.checkpoint()
            raise
        self.execution.checkpoint()
        return value

    def video_meta_payload(
        self, bangumi_id: int, episode: int | float, file_index: int = 0, episode_kind: str = "tv",
        *, selected_video: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with playback_stage("selection"):
            payload = (selected_video if selected_video is not None else
                       self._observe(lambda: self._video(bangumi_id, episode, file_index, episode_kind)))
        item = payload["item"]
        selected = payload["file"]
        version = selected.get("_stream_version")
        with playback_stage("metadata_probe"):
            video_meta = self._observe(lambda: self._metadata(Path(selected["path"])))
        # The real duration provider reads the same metadata again, including
        # guarded NAS stat and cache-key resolution. Keep this response on the
        # already validated observation; retain legacy providers as a fallback.
        try:
            observed_duration = float(video_meta.get("duration") or 0)
        except (TypeError, ValueError):
            observed_duration = 0.0
        duration: float | None = observed_duration
        if not math.isfinite(observed_duration) or observed_duration <= 0:
            with playback_stage("metadata_duration"):
                duration = self._observe(lambda: self._duration(Path(selected["path"])))
        height = int(video_meta.get("height") or infer_video_height_from_name(selected["name"]) or 0) or None
        width = int(video_meta.get("width") or 0) or None
        codec_name = str(video_meta.get("codec_name") or "").strip().lower()
        pixel_format = str(video_meta.get("pix_fmt") or "").strip().lower()
        audio_codec = str(video_meta.get("audio_codec") or "").strip().lower()
        quality_options = video_quality_options(height)
        subject_images = ((item.get("bangumi_tv") or {}).get("subject") or {}).get("images") or {}
        cover_remote = (
            item.get("cover")
            or item.get("poster_link")
            or subject_images.get("large")
            or subject_images.get("common")
            or subject_images.get("medium")
            or ""
        )
        with playback_stage("metadata_cover"):
            cover = self._observe(lambda: self._cached_cover(str(cover_remote))) if cover_remote else None
        source_tiers = probed_source_height_tiers(video_meta)
        native_ceiling = source_tiers[0]['height'] if source_tiers else None
        measured = None
        reader = self.quality_recipe
        if reader is not None:
            with playback_stage("quality_recipe"):
                measured = public_recipe(self._observe(lambda: reader(Path(selected['path']))), native_ceiling=native_ceiling)
        profiles = {
            'ladder': transcode_profile_ladder(height),
            'encode_policy': TRANSCODE_ENCODE_POLICY_VERSION,
            'multi_variant_available': bool(source_tiers)
                or (measured['status'] == 'measured' if measured is not None
                    else bool(self._observe(self._multi_variant)) and bool(transcode_multi_variant_tiers(height))),
        }
        if source_tiers:
            active_tiers = measured['renditions'] if measured is not None and measured['status'] == 'measured' else source_tiers
            profiles['source_height_adaptive'] = [tier['height'] for tier in active_tiers]
        if measured is not None:
            profiles['measured_recipe'] = measured
        return {
            "ok": True,
            "bangumi_id": int(item.get("id") or bangumi_id),
            "title": item.get("title") or item.get("raw_title") or "番剧",
            "raw_title": item.get("raw_title") or "",
            "group_name": item.get("group_name") or "",
            "cover": cover or cover_remote,
            "episode": episode,
            "episode_status": payload.get("episode_status") or {},
            "file": {
                "index": int(selected["index"]),
                "name": selected["name"],
                "relative": selected["relative"],
                "size": int(selected["size"]),
                **({"source_version": media_version_token(version)} if version is not None else {}),
                "manual_upload": bool(selected.get("manual_upload")),
                "duration": duration,
                "width": width,
                "height": height,
                "codec_name": codec_name,
                "pix_fmt": pixel_format,
                "audio_codec": audio_codec,
                **({"audio_tracks": video_meta["audio_tracks"]} if video_meta.get("audio_tracks") else {}),
                "profile": str(video_meta.get("profile") or ""),
                "compatibility_required": video_requires_compat_transcode(codec_name, pixel_format, audio_codec),
                "quality_options": quality_options,
                "source_id": next(
                    (row["source_id"] for row in payload["files"] if int(row["index"]) == int(selected["index"])),
                    f"file-{selected['index']}",
                ),
                "source_label": selected.get("source_label") or "AniPlayer 订阅",
                "media_info": selected.get("media_info") or {},
            },
            "files": payload["files"],
            "duration": duration,
            "width": width,
            "height": height,
            "quality_options": quality_options,
            "playback_profiles": profiles,
        }

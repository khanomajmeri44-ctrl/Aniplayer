"""Metadata HTTP assembly must not repeat successful media storage reads."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from ab_monitor.playback.presentation import PlaybackPresentationService
from ab_monitor.playback.rules import video_cache_key
from ab_monitor.runtime.compatibility import bind_compatibility
from runtime_test_support import graph_for, identity_for
from test_playback_library_resources import library as library


def test_runtime_metadata_response_reuses_guarded_probe_duration(library, monkeypatch):
    runtime, _, video, _ = library
    graph = graph_for(runtime)
    graph.media_probe.cache.set("video_meta", f"{video_cache_key(video)}:inspection-v2", {
        "duration": 120.5, "height": 1080, "width": 1920,
        "codec_name": "h264", "pix_fmt": "yuv420p", "audio_codec": "aac", "audio_tracks": [],
    })
    original_stat = graph.media_probe.files.stat
    reads = []

    def stat(path):
        reads.append(path)
        return original_stat(path)

    monkeypatch.setattr(graph.media_probe.files, "stat", stat)
    capabilities = bind_compatibility(graph, runtime.web_auth, identity_for(runtime), runtime.jobs.web)
    result = capabilities.video_meta(7, 1, 0)
    assert result["duration"] == result["file"]["duration"] == 120.5
    assert result["file"]["codec_name"] == "h264"
    assert reads == [video, video]  # capture and verify one generation, no second duration lookup


@pytest.mark.parametrize("observed", [None, 0, -2, "unknown", float("nan"), float("inf")])
def test_missing_or_invalid_metadata_duration_preserves_fallback(observed):
    service = PlaybackPresentationService(
        video=lambda *args: {"item": {"id": 7}, "file": {
            "path": "local.mp4", "index": 0, "name": "local.mp4", "relative": "local.mp4", "size": 1,
        }, "files": [{"index": 0, "source_id": "local"}]},
        metadata=lambda path: {"duration": observed}, duration=lambda path: 93.25,
        cached_cover=lambda url: None, multi_variant=lambda: False,
    )
    result = service.video_meta_payload(7, 1)
    assert result["duration"] == result["file"]["duration"] == 93.25


def test_execution_revoked_during_metadata_still_blocks_response():
    revoked = False

    def checkpoint():
        if revoked:
            raise PermissionError("execution revoked")

    def metadata(path):
        nonlocal revoked
        revoked = True
        return {"duration": 120.5}

    service = PlaybackPresentationService(
        video=lambda *args: {"item": {"id": 7}, "file": {"path": "local.mp4"}},
        metadata=metadata, duration=lambda path: 93.25,
        cached_cover=lambda url: None, multi_variant=lambda: False,
        execution=SimpleNamespace(checkpoint=checkpoint),
    )
    with pytest.raises(PermissionError, match="execution revoked"):
        service.video_meta_payload(7, 1)


def test_cropped_hd_source_advertises_the_two_automatic_heights():
    service = PlaybackPresentationService(
        video=lambda *args: {"item": {"id": 7}, "file": {
            "path": "local.mkv", "index": 0, "name": "local.mkv", "relative": "local.mkv", "size": 1,
        }, "files": [{"index": 0, "source_id": "local"}]},
        metadata=lambda path: {"duration": 93.25, "height": 1072, "width": 1920, "audio_codec": "flac"},
        duration=lambda path: 93.25, cached_cover=lambda url: None, multi_variant=lambda: False,
        quality_recipe=lambda path: None,
    )
    profiles = service.video_meta_payload(7, 1)["playback_profiles"]
    assert profiles["multi_variant_available"] is True
    assert profiles["measured_recipe"]["status"] == "unmeasured"
    assert profiles["source_height_adaptive"] == [1072, 720]

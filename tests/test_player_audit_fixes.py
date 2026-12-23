"""Regression tests for comprehensive player audit fixes."""
from __future__ import annotations

import io
import urllib.parse
from http.client import HTTPMessage
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.api.compatibility_handler import CompatibilityHandler
from ab_monitor.playback.subtitle_rules import adjust_vtt_for_player
from ab_monitor.playback.subtitles import SubtitleService
from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService


def test_video_query_payload_accepts_decimal_episodes_and_preserves_int() -> None:
    handler = CompatibilityHandler.__new__(CompatibilityHandler)
    assert handler.video_query_payload(urllib.parse.urlparse("/api/video?bangumi_id=12&episode=10&file=0")) == (12, 10, 0, "tv")
    assert handler.video_query_payload(urllib.parse.urlparse("/api/video?bangumi_id=12&episode=10&file=0&kind=sp")) == (12, 10, 0, "sp")
    assert isinstance(handler.video_query_payload(urllib.parse.urlparse("/api/video?bangumi_id=12&episode=10&file=0"))[1], int)
    assert handler.video_query_payload(urllib.parse.urlparse("/api/video?bangumi_id=12&episode=10.5&file=0")) == (12, 10.5, 0, "tv")
    with pytest.raises(ValueError):
        handler.video_query_payload(urllib.parse.urlparse("/api/video?bangumi_id=12&episode=nan&file=0"))
    # sync105 起第 0 集为显式合法集号 (第 0 集卡片/可选源), 语义=只拒绝负集号。
    assert handler.video_query_payload(urllib.parse.urlparse("/api/video?bangumi_id=12&episode=0&file=0")) == (12, 0, 0, "tv")
    with pytest.raises(ValueError):
        handler.video_query_payload(urllib.parse.urlparse("/api/video?bangumi_id=12&episode=-1&file=0"))


def test_subtitle_service_matches_decimal_episode_and_does_not_poison_image_subtitles(tmp_path: Path) -> None:
    video = tmp_path / "Show - 10.5.mkv"
    video.write_bytes(b"video")
    sub_decimal = tmp_path / "[SubGroup] Show - 10.5 [1080p].chs.srt"
    sub_decimal.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello 10.5\n", encoding="utf-8")
    sub_ep10 = tmp_path / "[SubGroup] Show - 10 [1080p].chs.srt"
    sub_ep10.write_text("1\n00:00:01,000 --> 00:00:03,000\nHello 10\n", encoding="utf-8")

    cache_store: dict[tuple[str, str], Any] = {}

    class MemCache:
        def get(self, ns: str, key: str, _ttl: float) -> Any:
            return cache_store.get((ns, key))

        def set(self, ns: str, key: str, value: Any) -> None:
            cache_store[(ns, key)] = value

    pgs_id = "a" * 24
    service = SubtitleService(
        configuration=lambda: SimpleNamespace(ffmpeg_path="ffmpeg"),
        cache=MemCache(),
        ensure_media_file_path=lambda path: path,
        extraction_lock=lambda _k: __import__("threading").Lock(),
        timestamp=lambda: "2026-11-24T00:00:00Z",
        video=lambda bid, ep, fi, episode_kind="tv": {"file": {"path": str(video), "name": video.name}, "episode": ep},
        embedded_streams=lambda _p: [
            {
                "id": pgs_id,
                "stream_index": 2,
                "codec": "hdmv_pgs_subtitle",
                "name": "内封字幕 · PGS",
                "format": "hdmv_pgs_subtitle",
                "render_mode": "burn",
                "image": True,
            }
        ],
    )

    payload = service.subtitle_payload(1, 10.5, 0)
    assert payload["episode"] == 10.5
    names = [row["name"] for row in payload["subtitles"]]
    assert sub_decimal.name in names
    assert sub_ep10.name not in names
    assert any(row["id"] == pgs_id for row in payload["subtitles"])

    # Requesting VTT for a PGS image subtitle fails with mode-mismatch error,
    # but MUST NOT poison subtitle_health as "invalid" for 30 days.
    with pytest.raises(ValueError, match="burned-in"):
        service.subtitle_vtt_payload(1, 10.5, 0, pgs_id)
    assert service.subtitle_health_status(video, pgs_id) != "invalid"
    payload_after = service.subtitle_payload(1, 10.5, 0)
    assert any(row["id"] == pgs_id for row in payload_after["subtitles"])


def test_transcode_start_passes_decimal_episode_without_truncation(tmp_path: Path) -> None:
    seen_episodes: list[int | float] = []
    video_path = tmp_path / "ep10.5.mkv"
    video_path.write_bytes(b"video")

    def fake_video(bid: int, ep: int | float, fi: int, episode_kind: str = "tv") -> dict[str, Any]:
        seen_episodes.append(ep)
        raise RuntimeError("stop-after-episode-check")

    service = TranscodeService(
        configuration=lambda: TranscodeConfiguration(
            transcode_dir=tmp_path / "tc",
            static_dir=tmp_path / "static",
            ffmpeg_path="ffmpeg",
        ),
        inputs=TranscodeInputs(
            video=fake_video,
            metadata=lambda _p: {},
            duration=lambda _p: 1400.0,
            resolve_subtitle=lambda *_a: ("file", video_path, "ass"),
            subtitle_streams=lambda _p: [],
            font_bundle=lambda _p: tmp_path,
        ),
    )
    with pytest.raises(RuntimeError, match="stop-after-episode-check"):
        service._start_transcode_payload({"bangumi_id": 1, "episode": 10.5, "file": 0})
    assert seen_episodes == [10.5]

    with pytest.raises(ValueError, match="集数"):
        service._start_transcode_payload({"bangumi_id": 1, "episode": float("nan"), "file": 0})


def test_adjust_vtt_for_player_shifts_short_mm_ss_cues() -> None:
    vtt = "WEBVTT\n\n01:05.500 --> 01:08.000\nShort format cue\n\n00:02:10.000 --> 00:02:12.000\nLong format cue\n"
    shifted = adjust_vtt_for_player(vtt, offset=-60.0, line=88, size=110)
    assert "00:00:05.500 --> 00:00:08.000 line:88% size:110%" in shifted
    assert "00:01:10.000 --> 00:01:12.000 line:88% size:110%" in shifted


def test_serve_transcode_hls_uses_correct_mime_for_m4s_and_mp4(tmp_path: Path) -> None:
    key = "b" * 64
    seg_dir = tmp_path / key
    seg_dir.mkdir()
    (seg_dir / "init.mp4").write_bytes(b"ftypmp42")
    (seg_dir / "seg0.m4s").write_bytes(b"mooftraf")

    def run_serve(name: str) -> dict[str, str]:
        headers: dict[str, str] = {}
        handler = CompatibilityHandler.__new__(CompatibilityHandler)
        handler.headers = HTTPMessage()
        handler.wfile = io.BytesIO()
        handler.send_response = lambda _code: None  # type: ignore[method-assign]
        handler.send_header = lambda k, v: headers.__setitem__(k, v)  # type: ignore[method-assign]
        handler.end_headers = lambda: None  # type: ignore[method-assign]
        handler.current_user = lambda: {"id": "u1"}  # type: ignore[method-assign]
        handler.services = SimpleNamespace(
            transcode_store=SimpleNamespace(
                transcode_paths=lambda _k: (seg_dir, seg_dir / "index.m3u8", seg_dir / "status.json", seg_dir / "ffmpeg.log"),
                read_persisted_status=lambda _k: {},
                check_hls_mount=lambda _status: None,
            ),
            transcodes=SimpleNamespace(touch_transcode_activity=lambda _k: None),
            traffic=SimpleNamespace(remaining=lambda _u: None, record=lambda _u, _n: None),
        )
        handler.serve_transcode_hls(f"/api/transcode/hls/{key}/{name}", include_body=True)
        return headers

    assert run_serve("seg0.m4s")["Content-Type"] == "video/iso.segment"
    assert run_serve("init.mp4")["Content-Type"] == "video/mp4"


def test_serve_subtitle_vtt_handles_nan_and_single_invalid_param_independently() -> None:
    handler = CompatibilityHandler.__new__(CompatibilityHandler)
    handler.wfile = io.BytesIO()
    handler.headers = HTTPMessage()
    handler.current_user = lambda: None  # type: ignore[method-assign]
    handler.send_response = lambda _code: None  # type: ignore[method-assign]
    handler.send_header = lambda _k, _v: None  # type: ignore[method-assign]
    handler.end_headers = lambda: None  # type: ignore[method-assign]
    handler.services = SimpleNamespace(
        subtitles=SimpleNamespace(
            subtitle_vtt_payload=lambda *_a: "WEBVTT\n\n00:02:00.000 --> 00:02:03.000\nLine\n"
        )
    )
    parsed = urllib.parse.urlparse(
        "/api/subtitles/vtt?bangumi_id=1&episode=1&file=0&subtitle=" + ("c" * 24) + "&offset=nan&source_start=60"
    )
    handler.serve_subtitle_vtt(parsed, include_body=True)
    text = handler.wfile.getvalue().decode("utf-8")
    # offset=nan must fall back to 0.0 (not +5.0) while preserving source_start=60.
    assert "00:01:00.000 --> 00:01:03.000" in text

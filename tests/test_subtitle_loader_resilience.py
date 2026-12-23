"""字幕加载器韧性回归: 瞬态探测失败与健康负记录不得长期等价于「本片无字幕」。

背景(2026-12-13 生产取证): bangumi_id=1000000351(少女编号 VCB 原盘)整部无内嵌字幕轨、
目录无外挂字幕, 目录返回 0 条属如实; 但同类链路上存在两类「静默空」缺陷——
1) 内嵌字幕 ffprobe 瞬态失败(挂载抖动/超时)被静默吞成空列表, 与真无字幕不可区分;
2) VTT 提取一次瞬态失败会把该轨标记 invalid 并被 30 天 TTL 记住, 字幕静默消失。
本文件覆盖两类韧性行为: 探测失败重试一次 + 负健康记录超窗自动衰减为 unknown。
"""

from __future__ import annotations

import json
import subprocess
import threading
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from ab_monitor.playback.embedded import EmbeddedMediaService
from ab_monitor.playback.inspection import PlaybackInspection
from ab_monitor.playback.subtitles import _INVALID_HEALTH_RETRY_SECONDS, SubtitleService


def _subtitle_owner(tmp_path: Path, now: dict[str, str]) -> SubtitleService:
    store: dict[tuple[str, str], Any] = {}

    def cache_get(namespace: str, key: str, ttl: int) -> Any:
        return store.get((namespace, key))

    def cache_set(namespace: str, key: str, value: Any) -> None:
        store[(namespace, key)] = value

    return SubtitleService(
        configuration=lambda: SimpleNamespace(ffmpeg_path="unused"),
        cache=SimpleNamespace(get=cache_get, set=cache_set),
        ensure_media_file_path=lambda p: p,
        extraction_lock=lambda key: threading.Lock(),
        timestamp=lambda: now["iso"],
    )


def test_invalid_subtitle_health_survives_inside_retry_window(tmp_path):
    now = {"iso": "2026-12-13T00:00:00+00:00"}
    owner = _subtitle_owner(tmp_path, now)
    source = tmp_path / "video.mkv"
    source.write_bytes(b"health")
    from ab_monitor.playback.rules import video_cache_key
    owner.record_subtitle_health(source, "track", "invalid", "controlled crash", video_key=video_cache_key(source))
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "invalid"


def test_invalid_subtitle_health_decays_to_unknown_after_retry_window(tmp_path):
    now = {"iso": "2026-12-13T00:00:00+00:00"}
    owner = _subtitle_owner(tmp_path, now)
    source = tmp_path / "video.mkv"
    source.write_bytes(b"health")
    from ab_monitor.playback.rules import video_cache_key
    owner.record_subtitle_health(source, "track", "invalid", "controlled crash", video_key=video_cache_key(source))
    later = datetime.fromisoformat(now["iso"]) + timedelta(seconds=_INVALID_HEALTH_RETRY_SECONDS + 1)
    now["iso"] = later.isoformat()
    # 超窗后目录应重新列出该轨(unknown != invalid), 下次 VTT 请求按需重试。
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "unknown"


def test_invalid_subtitle_health_without_parseable_time_is_retried(tmp_path):
    now = {"iso": "2026-12-13T00:00:00+00:00"}
    owner = _subtitle_owner(tmp_path, now)
    source = tmp_path / "video.mkv"
    source.write_bytes(b"health")
    # 直接写入缺少 checked_at 的历史负记录(旧版本存量数据)。
    from ab_monitor.playback.rules import video_cache_key
    key = f"{video_cache_key(source)}:track"
    owner.cache.set("subtitle_health", key, {"status": "invalid", "detail": "legacy", "verified_source": True})
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "unknown"


def test_valid_subtitle_health_outlives_retry_window(tmp_path):
    now = {"iso": "2026-12-13T00:00:00+00:00"}
    owner = _subtitle_owner(tmp_path, now)
    source = tmp_path / "video.mkv"
    source.write_bytes(b"health")
    from ab_monitor.playback.rules import video_cache_key
    owner.record_subtitle_health(source, "track", "valid", video_key=video_cache_key(source))
    later = datetime.fromisoformat(now["iso"]) + timedelta(seconds=_INVALID_HEALTH_RETRY_SECONDS + 1)
    now["iso"] = later.isoformat()
    # 衰减只针对负记录; 已验证可用的字幕轨不被提前遗忘。
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "valid"


def _embedded_owner(tmp_path: Path, inspection: PlaybackInspection) -> EmbeddedMediaService:
    return EmbeddedMediaService(
        configuration=lambda: SimpleNamespace(
            downloads_host=tmp_path / "downloads",
            static_dir=tmp_path / "static",
            transcode_dir=tmp_path / "transcode",
            ffprobe_path="ffprobe",
            ffmpeg_path="ffmpeg",
        ),
        cache=None,
        ensure_media_file_path=lambda p: p,
        timestamp=lambda: "2026-12-13T00:00:00+00:00",
        inspection=inspection,
    )


def _ffprobe_json(streams: list[dict[str, Any]]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.CompletedProcess([], 0, json.dumps({"streams": streams}).encode(), b"")


def test_transient_probe_failure_is_retried_and_recovers(tmp_path):
    source = tmp_path / "video.mkv"
    source.write_bytes(b"retry-media")
    attempts = {"n": 0}

    class FlakyInspection(PlaybackInspection):
        def read(self, ffprobe, path, identity, *, probe, timeout, version=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise TimeoutError("controlled probe timeout")
            return _ffprobe_json([
                {"index": 0, "codec_type": "video", "codec_name": "h264"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac"},
                {"index": 2, "codec_type": "subtitle", "codec_name": "subrip",
                 "tags": {"language": "chi", "title": "简中"}},
            ])

    owner = _embedded_owner(tmp_path, FlakyInspection())
    streams = owner.embedded_subtitle_streams(source)
    assert attempts["n"] == 2
    assert [s["codec"] for s in streams] == ["subrip"]
    assert streams[0]["source"] == "embedded"


def test_deterministic_probe_rejection_is_not_retried(tmp_path):
    source = tmp_path / "video.mkv"
    source.write_bytes(b"broken-media")
    attempts = {"n": 0}

    class RejectingInspection(PlaybackInspection):
        def read(self, ffprobe, path, identity, *, probe, timeout, version=None):
            attempts["n"] += 1
            return subprocess.CompletedProcess([], 1, b"", b"Invalid data found")

    owner = _embedded_owner(tmp_path, RejectingInspection())
    # ffprobe 已明确判定文件不可解析(确定性失败): 不重试, 如实返回空。
    assert owner.embedded_subtitle_streams(source) == []
    assert attempts["n"] == 1


def test_persistent_transient_probe_failure_still_returns_empty(tmp_path):
    source = tmp_path / "video.mkv"
    source.write_bytes(b"down-media")
    attempts = {"n": 0}

    class DownInspection(PlaybackInspection):
        def read(self, ffprobe, path, identity, *, probe, timeout, version=None):
            attempts["n"] += 1
            raise TimeoutError("controlled probe timeout")

    owner = _embedded_owner(tmp_path, DownInspection())
    assert owner.embedded_subtitle_streams(source) == []
    assert attempts["n"] == 2


def test_repeated_extraction_failure_renews_only_expired_health(tmp_path):
    from ab_monitor.playback.rules import video_cache_key

    source = tmp_path / "episode.mkv"
    source.write_bytes(b"first")
    start = datetime.fromisoformat("2026-12-01T23:00:00+00:00")
    clock = {"iso": start.isoformat()}
    owner = _subtitle_owner(tmp_path, clock)
    key = video_cache_key(source)

    def fail_again():
        owner.record_subtitle_health(source, "track", "invalid", "no cues", video_key=key)

    fail_again()
    clock["iso"] = (start + timedelta(seconds=_INVALID_HEALTH_RETRY_SECONDS)).isoformat()
    fail_again()
    clock["iso"] = (start + timedelta(seconds=_INVALID_HEALTH_RETRY_SECONDS + 1)).isoformat()
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "unknown"
    fail_again()
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "invalid"
    clock["iso"] = start.isoformat()
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "unknown"
    fail_again()
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "invalid"
    source.write_bytes(b"replacement")
    assert owner.subtitle_health_status(source, "track", verified_only=True) == "unknown"

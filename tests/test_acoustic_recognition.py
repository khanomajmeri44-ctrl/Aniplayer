"""Tests for acoustic OP/ED/insert-song detection, NCM-AFP matcher, yielding scanner & API routes."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from ab_monitor.acoustic.analyzer import (
    AcousticAnalysisResult,
    AcousticSegment,
    _compute_features,
    detect_vocal_song_segments,
    encode_compact_fingerprint,
    match_cross_episode_oped,
)
from ab_monitor.acoustic.ncm_afp import RecognizedSong, encode_fingerprint, snap_netease_duration
from ab_monitor.acoustic.service import AcousticService, LocalEpisodeCandidate
from ab_monitor.acoustic.store import file_fingerprint_key
from ab_monitor.aisubs.oped import resolve_cue_roles
from ab_monitor.api.guest_policy import guest_request_allowed
from ab_monitor.repositories.state import StateRepository


def test_ncm_afp_fingerprint_and_duration_bucket() -> None:
    assert snap_netease_duration(6.0) == 6
    assert snap_netease_duration(8.0) in {6, 9}
    assert snap_netease_duration(12.2) == 12
    # Pure multi-tone harmonic signal should yield deterministic peaks and valid base64 payload.
    sr = 8000
    t = np.arange(sr * 6, dtype=np.float32) / sr
    pcm = (0.3 * np.sin(2 * np.pi * 440.0 * t) + 0.2 * np.sin(2 * np.pi * 880.0 * t)).astype(np.float32)
    fp_b64, peaks, bucket = encode_fingerprint(pcm)
    assert fp_b64
    assert peaks > 0
    assert bucket == 6


def test_anti_false_positive_rejects_sfx_noise_speech_and_quiet_bgm() -> None:
    sr = 8000
    duration = 120.0
    n = int(sr * duration)
    rng = np.random.default_rng(42)

    # 1. Wideband noise / SFX bursts must yield 0 song segments.
    sfx_pcm = (rng.normal(0.0, 0.25, n)).astype(np.float32)
    _, sfx_feats = _compute_features(sfx_pcm)
    assert detect_vocal_song_segments(sfx_feats, duration) == []

    # 2. Pure smooth ambient instrumental BGM pad (steady chord, no syllabic vocal modulation) -> 0 segments.
    t = np.arange(n, dtype=np.float32) / sr
    ambient_bgm = (
        0.08 * np.sin(2 * np.pi * 130.8 * t)
        + 0.06 * np.sin(2 * np.pi * 261.6 * t)
        + 0.05 * np.sin(2 * np.pi * 392.0 * t)
    ).astype(np.float32)
    _, bgm_feats = _compute_features(ambient_bgm)
    assert detect_vocal_song_segments(bgm_feats, duration) == []

    # 3. Intermittent speech-like bursts with silence gaps (no accompaniment bed) -> 0 segments.
    speech = np.zeros(n, dtype=np.float32)
    for sec in range(0, int(duration), 4):
        s0, s1 = sec * sr, min(n, int((sec + 1.1) * sr))
        tt = t[s0:s1]
        speech[s0:s1] = 0.22 * np.sin(2 * np.pi * 320.0 * tt) * np.sin(2 * np.pi * 4.5 * tt)
    _, speech_feats = _compute_features(speech)
    assert detect_vocal_song_segments(speech_feats, duration) == []


def test_cross_episode_oped_matching_detects_exact_op_and_ed() -> None:
    rng = np.random.default_rng(123)
    steps = 2800  # 1400 s episode at 2 Hz
    duration = 1400.0
    op_theme = rng.integers(-120, 120, size=(180, 16), dtype=np.int8)  # 90 s OP
    ed_theme = rng.integers(-120, 120, size=(170, 16), dtype=np.int8)  # 85 s ED

    ep1 = rng.integers(-120, 120, size=(steps, 16), dtype=np.int8)
    ep1[120:300] = op_theme       # 60s..150s
    ep1[2500:2670] = ed_theme     # 1250s..1335s

    ep2 = rng.integers(-120, 120, size=(steps, 16), dtype=np.int8)
    ep2[180:360] = op_theme       # 90s..180s (cold open shifted by 30s!)
    ep2[2520:2690] = ed_theme     # 1260s..1345s

    fp1 = encode_compact_fingerprint(ep1)
    fp2 = encode_compact_fingerprint(ep2)
    matched = match_cross_episode_oped(fp2, steps, duration, [("ep1-key", fp1, steps, duration)])
    by_kind = {seg.kind: seg for seg in matched}
    assert "op" in by_kind and "ed" in by_kind
    assert abs(by_kind["op"].start - 90.0) <= 2.0
    assert abs(by_kind["op"].end - 180.0) <= 2.0
    assert abs(by_kind["ed"].start - 1260.0) <= 2.0
    assert abs(by_kind["ed"].end - 1345.0) <= 2.0
    assert by_kind["op"].source == "cross_episode"
    assert by_kind["op"].matched_peer == "ep1-key"


def test_acoustic_local_file_filter_and_priority_and_yielding(tmp_path: Path) -> None:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        transcode_dir = tmp_path / "transcode"
        transcode_dir.mkdir()
        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: transcode_dir)

        # Dual-switch semantics
        assert svc.get_settings()["enabled"] is False
        assert svc.get_settings()["effective_song_recognize"] is False
        svc.update_settings(song_recognize_enabled=True)
        assert svc.get_settings()["song_recognize_enabled"] is True
        assert svc.get_settings()["effective_song_recognize"] is False
        svc.update_settings(enabled=True)
        assert svc.get_settings()["effective_song_recognize"] is True

        # Local complete file filtering
        local_ok = tmp_path / "ep01.mkv"
        local_ok.write_bytes(b"\x00" * (16 * 1024 * 1024))
        old_ts = time.time() - 120
        os.utime(local_ok, (old_ts, old_ts))
        assert svc.is_local_complete_file({"path": str(local_ok)}) == local_ok
        assert svc.is_local_complete_file({"path": str(local_ok), "source": "quark"}) is None
        assert svc.is_local_complete_file({"path": str(local_ok), "is_cloud": True}) is None
        assert svc.is_local_complete_file({"path": str(tmp_path / "dl.mkv.!qb")}) is None
        small = tmp_path / "tiny.mkv"
        small.write_bytes(b"tiny")
        assert svc.is_local_complete_file({"path": str(small)}) is None

        # Priority ordering: recently watched > newly downloaded > older library
        now = time.time()
        repo.patch_preferences("u1", {
            "watch_progress": {
                "10:1": {"bangumi_id": 10, "episode": 1, "updated_at": now - 300},
            },
        })
        c_old = LocalEpisodeCandidate(20, "Old", 1, 0, "tv", local_ok, "k-old", now - 20 * 86400, 16_000_000)
        c_new = LocalEpisodeCandidate(30, "NewDL", 1, 0, "tv", local_ok, "k-new", now - 600, 16_000_000)
        c_watched = LocalEpisodeCandidate(10, "Watched", 2, 0, "tv", local_ok, "k-watch", now - 10 * 86400, 16_000_000)
        ordered = svc.prioritize_candidates([c_old, c_new, c_watched], {})
        assert [c.file_key for c in ordered] == ["k-watch", "k-new", "k-old"]

        # Yielding check when active playback transcode exists
        assert svc.yield_reason() is None
        session_dir = transcode_dir / "s1"
        session_dir.mkdir()
        (session_dir / "status.json").write_text(
            json.dumps({"status": "running", "pid": os.getpid()}), encoding="utf-8"
        )
        assert svc.yield_reason() == "礼让播放转码"
    finally:
        repo.engine.dispose()


def test_cross_episode_song_cache_and_ai_subtitle_feedback(tmp_path: Path, monkeypatch: Any) -> None:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        video = tmp_path / "ep02.mkv"
        video.write_bytes(b"\x00" * (16 * 1024 * 1024))
        old_ts = time.time() - 120
        os.utime(video, (old_ts, old_ts))

        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")
        # Seed episode record with 1 cross_episode OP + 1 unconfirmed insert-song candidate
        fk = file_fingerprint_key(video)
        op_song = RecognizedSong(
            song_id=28151022, title="鳥の詩", artists="Lia", album="AIR",
            cover_url="https://example.com/c.jpg", netease_url="https://music.163.com/#/song?id=28151022",
        ).to_dict()
        svc.store.save_series_song(99, "op", op_song, source_file_key="ep01-fk")
        svc.store.save_episode(fk, {
            "file_key": fk,
            "bangumi_id": 99,
            "episode": 2.0,
            "path": str(video),
            "duration": 1400.0,
            "segments": [
                AcousticSegment("op", 60.0, 150.0, 0.96, "cross_episode", "ep01-fk").to_dict(),
                AcousticSegment("lyric", 700.0, 760.0, 0.72, "vocal_dsp").to_dict(),
            ],
            "scanned_at": time.time(),
            "songs_recognized": False,
        })

        # Mock NCM-AFP to return None for the unconfirmed lyric candidate (must suppress false badge!)
        calls: list[tuple[float, float]] = []

        def fake_recognize(_ff: str, _vp: Path, s: float, e: float, **_kw: Any) -> RecognizedSong | None:
            calls.append((s, e))
            return None

        monkeypatch.setattr("ab_monitor.acoustic.service.recognize_interval_song", fake_recognize)
        rec = svc.recognize_episode_songs(bangumi_id=99, episode=2.0, path=video)
        # OP hit cross-episode cache (NOT sent to NCM-AFP), only lyric was probed once.
        assert calls == [(700.0, 760.0)]
        public = svc._public_segments(rec)
        assert len(public) == 1
        assert public[0]["kind"] == "op"
        assert public[0]["song"]["title"] == "鳥の詩"
        assert public[0]["song"]["netease_url"] == "https://music.163.com/#/song?id=28151022"

        # AI subtitle feedback consumes acoustic intervals
        intervals = svc.intervals_for_video(video)
        assert len(intervals) == 1 and intervals[0]["kind"] == "op"
        cues = [
            {"id": "c1", "start": 10.0, "end": 14.0, "text": "おはよう"},
            {"id": "c2", "start": 70.0, "end": 75.0, "text": "消える飛行機雲"},
            {"id": "c3", "start": 80.0, "end": 86.0, "text": "僕たちは見送った"},
        ]
        roles = resolve_cue_roles(cues, total_duration=1400.0, acoustic_intervals=intervals)
        assert roles == {"c2": "op", "c3": "op"}
        assert guest_request_allowed("GET", "/api/v1/acoustic/episode") is True
        assert guest_request_allowed("POST", "/api/v1/acoustic/recognize") is False
    finally:
        repo.engine.dispose()


def test_discover_local_episodes_reads_media_library(tmp_path: Path) -> None:
    """选集必须来自媒体库 DB 行(engine status 只有下载目录), 且走 host_path 解析。"""
    from types import SimpleNamespace as NS

    from ab_monitor.repositories.media import MediaRepository
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    repo = MediaRepository(repo)
    repo.create_root({"name": "媒体根", "host_path": str(tmp_path / "lib"), "downloader_path": "", "enabled": True})
    item = repo.upsert_item(1, "番剧A", {"title": "番剧A", "available": True})
    item = repo.update_item_manual(int(item["id"]), {}, {"bangumi_subject_id": 42})
    repo.upsert_file(int(item["id"]), "S01E01.mkv", {
        "filename": "S01E01.mkv", "episode": 1, "episode_kind": "tv", "size": 16 * 1024 * 1024,
        "fingerprint": "test-fp", "available": True,
    })
    (tmp_path / "lib" / "番剧A").mkdir(parents=True)
    video = tmp_path / "lib" / "番剧A" / "S01E01.mkv"
    video.write_bytes(b"\x00" * (16 * 1024 * 1024))
    old_ts = time.time() - 120
    os.utime(video, (old_ts, old_ts))

    library = NS(
        repository=repo,
        host_path_from_root_file=lambda item, mf: video,
    )
    runtime = NS(repository=repo, playback_sources=None, media_library=library)
    svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")

    candidates = svc.discover_local_episodes()
    assert len(candidates) == 1
    assert candidates[0].bangumi_id == 42
    assert candidates[0].episode == 1.0
    assert candidates[0].path == video

    # 无 media_library 的运行时(旧形态)不产生候选也不抛错。
    assert AcousticService(NS(repository=repo, playback_sources=None),
                           ffmpeg_path=lambda: "ffmpeg",
                           transcode_dir=lambda: tmp_path / "tc").discover_local_episodes() == []


@pytest.fixture
def acoustic_sources(tmp_path: Path):
    source = tmp_path / "ep02.mkv"
    with source.open("wb") as stream:
        stream.truncate(16 * 1024 * 1024)
    old_time = time.time() - 120
    os.utime(source, (old_time, old_time))
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    sources = SimpleNamespace(
        video_payload=lambda *_: {"item": {"bangumi_subject_id": 99}, "file": {"path": str(source)}},
        ensure_media_file_path=lambda path: path,
    )
    service = AcousticService(
        SimpleNamespace(repository=repo, playback_sources=sources),
        ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "transcodes",
    )
    service.store.update_settings(enabled=True)
    try:
        yield service, source
    finally:
        repo.engine.dispose()


def _replace_acoustic_source(source: Path) -> None:
    previous = source.stat()
    replacement = source.with_suffix(".next")
    with replacement.open("wb") as out:
        out.write(b"replacement")
        out.truncate(previous.st_size)
    os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    replacement.replace(source)


def test_stale_acoustic_timeline_is_hidden_after_same_size_and_mtime_replacement(acoustic_sources):
    service, source = acoustic_sources
    key = file_fingerprint_key(source)
    service.store.save_episode(key, {
        "file_key": key, "bangumi_id": 99, "episode": 2.0,
        "path": str(source), "songs_recognized": True, "segments": [
            {"kind": "op", "source": "cross_episode", "cross_verified": True,
             "start": 60.0, "end": 150.0, "song": {"song_id": 1, "title": "Theme"}},
        ],
    })
    assert service.episode_payload(99, 2)["timeline_segments"]
    assert service.intervals_for_video(source)
    _replace_acoustic_source(source)
    playback = service.episode_payload(99, 2)
    assert playback["state"] == "pending" and not playback["timeline_segments"]
    assert not service.intervals_for_video(source)


def test_previous_cut_of_same_episode_is_not_a_cross_episode_peer(acoustic_sources, monkeypatch):
    service, source = acoustic_sources

    def seed(key, number, path, owner=99):
        service.store.save_episode(key, {"file_key": key, "episode": number, "path": str(path)})
        service.store.save_fingerprint(owner, key, fp_b64="fingerprint", steps=20, duration=10.0)

    seed("old-cut", 2.0, source)
    seed("other-release-of-same-episode", 2.0, source.with_suffix(".mp4"))
    seed("older-peer-version", 1.0, source.with_name("older-ep01.mkv"), owner=100)
    seed("unrelated-episode", 1.0, source.with_name("ep01.mkv"))
    seed("old-episode-number-of-same-file", 3.0, source)
    monkeypatch.setattr(service, "_series_id_aliases", lambda *_args, **_kwargs: (99, [99, 100]))
    observed = []

    def analyze(*_args, peer_fingerprints, **_kwargs):
        observed.extend(peer[0] for peer in peer_fingerprints)
        return AcousticAnalysisResult(10.0, "", 0, [])

    monkeypatch.setattr("ab_monitor.acoustic.service.analyze_episode_audio", analyze)
    service.scan_episode_file(bangumi_id=99, episode=2, path=source)
    assert observed == ["unrelated-episode"]


def test_acoustic_scan_discards_output_if_source_is_replaced_mid_analysis(acoustic_sources, monkeypatch):
    service, source = acoustic_sources

    def analyze(*_args, **_kwargs):
        _replace_acoustic_source(source)
        return AcousticAnalysisResult(10.0, "fingerprint", 20, [])

    monkeypatch.setattr("ab_monitor.acoustic.service.analyze_episode_audio", analyze)
    with pytest.raises(ValueError, match="片源已变化"):
        service.scan_episode_file(bangumi_id=99, episode=2, path=source)
    assert not service.store.all_episode_records()
    assert not service.store.list_series_fingerprints(99)


def test_acoustic_scan_progress_counts_only_current_file_versions(acoustic_sources, monkeypatch):
    service, source = acoustic_sources
    previous = file_fingerprint_key(source)
    service.store.save_episode(previous, {
        "file_key": previous, "bangumi_id": 99, "episode": 2.0,
        "path": str(source), "segments": [{"kind": "op", "song": {"title": "Old theme"}}],
    })
    _replace_acoustic_source(source)
    stat = source.stat()
    candidate = LocalEpisodeCandidate(
        99, "Show", 2.0, 0, "tv", source, file_fingerprint_key(source), stat.st_mtime, stat.st_size,
    )
    monkeypatch.setattr(service, "discover_local_episodes", lambda: [candidate])
    # Observe the initial status without starting a real scan.
    status = service.run_background_cycle(threading.Event(), max_episodes_per_cycle=0)
    assert (status["total"], status["scanned"], status["segments_found"], status["songs_matched"]) == (1, 0, 0, 0)


def test_recognition_cannot_publish_cross_episode_song_from_replaced_source(acoustic_sources, monkeypatch):
    service, source = acoustic_sources
    key = file_fingerprint_key(source)
    original = {
        "file_key": key, "bangumi_id": 99, "episode": 2.0, "path": str(source),
        "duration": 1400.0, "segments": [
            AcousticSegment("op", 60.0, 150.0, 0.96, "cross_episode", "peer").to_dict(),
        ],
    }
    service.store.save_episode(key, original)

    def recognize(*_args, **_kwargs):
        _replace_acoustic_source(source)
        return RecognizedSong(song_id=1, title="Theme", artists="Artist", album="", cover_url="", netease_url="")

    monkeypatch.setattr("ab_monitor.acoustic.service.recognize_interval_song", recognize)
    monkeypatch.setattr("ab_monitor.acoustic.service.check_netease_song_has_lyrics", lambda *_args, **_kw: True)
    with pytest.raises(ValueError, match="片源已变化"):
        service.recognize_episode_songs(bangumi_id=99, episode=2, path=source)
    assert service.store.get_episode(key) == original
    assert service.store.get_series_song(99, "op") is None

"""Regression tests for strict NetEase non-instrumental gating, OP/ED reconciliation, and ONNX cross-ep gating."""
from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from backend.ab_monitor.acoustic.analyzer import AcousticSegment, analyze_episode_audio
from backend.ab_monitor.acoustic.ncm_afp import RecognizedSong, infer_song_oped_hint
from backend.ab_monitor.acoustic.service import AcousticService
from backend.ab_monitor.acoustic.store import file_fingerprint_key
from backend.ab_monitor.repositories.state import StateRepository


def test_infer_song_oped_hint_and_reconcile_fixes_tenten_kakumei_oped_chaos(tmp_path: Path) -> None:
    """Reproduces exact Tenten-kakumei Ep 2 production failure:
    - Recurring OST BGM matched via cross_episode MUST be rejected when NetEase lyric check is False;
    - Real OP ('アルカンシェル', album '...オープニングテーマ...') & real ED ('Only for you', album '...エンディングテーマ...')
      MUST reconcile to kind='op' and kind='ed' (never demoted to 'lyric');
    - Untitled segments or pure-instrumental OSTs MUST NOT appear in segments OR timeline_segments!
    """
    op_song = RecognizedSong(
        song_id=201001,
        title="アルカンシェル",
        artists="花たん",
        album="TVアニメ「転生王女と天才令嬢の魔法革命」オープニングテーマ「アルカンシェル」",
        cover_url="",
        netease_url="https://music.163.com/#/song?id=201001",
    )
    ed_song = RecognizedSong(
        song_id=201002,
        title="Only for you",
        artists="千本木彩花 / 石見舞菜香",
        album="TVアニメ「転生王女と天才令嬢の魔法革命」エンディングテーマ「Only for you」",
        cover_url="",
        netease_url="https://music.163.com/#/song?id=201002",
    )
    ost_bgm = RecognizedSong(
        song_id=201003,
        title="自分が求める自分に",
        artists="日向萌",
        album="TVアニメ｢転生王女と天才令嬢の魔法革命｣オリジナルサウンドトラック",
        cover_url="",
        netease_url="https://music.163.com/#/song?id=201003",
    )
    assert infer_song_oped_hint(op_song) == "op"
    assert infer_song_oped_hint(ed_song) == "ed"
    assert infer_song_oped_hint(ost_bgm) is None

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        vid = tmp_path / "tenten_ep02.mp4"
        vid.write_bytes(b"\x00" * (16 * 1024 * 1024))
        old_ts = time.time() - 120
        os.utime(vid, (old_ts, old_ts))
        fk = file_fingerprint_key(vid)

        class FakeSources:
            def video_payload(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str) -> dict:
                return {"ok": True, "item": {"id": 1000000249, "bangumi_subject_id": 395461}, "file": {"path": str(vid)}}

            def ensure_media_file_path(self, path: Path) -> Path:
                return path

        svc = AcousticService(
            SimpleNamespace(repository=repo, playback_sources=FakeSources()),
            ffmpeg_path=lambda: "ffmpeg",
            transcode_dir=lambda: tmp_path / "tc",
        )
        svc.store.update_settings(enabled=True, song_recognize_enabled=True)
        # Seed the exact corrupted v3 record from production Ep 2 (cross_episode BGMs stole op/ed!)
        svc.store.save_episode(
            fk,
            {
                "file_key": fk,
                "bangumi_id": 395461,
                "episode": 2.0,
                "path": str(vid),
                "duration": 1420.13,
                "segments": [
                    {"kind": "lyric", "start": 121.68, "end": 211.44, "confidence": 0.984, "source": "onnx_interval"},
                    {"kind": "ed", "start": 457.33, "end": 511.62, "confidence": 0.756, "source": "cross_episode", "cross_verified": True},
                    {"kind": "op", "start": 734.90, "end": 801.99, "confidence": 0.773, "source": "cross_episode", "cross_verified": True},
                    {"kind": "lyric", "start": 1327.44, "end": 1414.80, "confidence": 0.979, "source": "onnx_interval"},
                ],
                "scanned_at": time.time(),
                "songs_recognized": False,
            },
        )

        def fake_recognize(_ff: str, _vp: Path, s: float, _e: float, **_kw: object) -> RecognizedSong | None:
            if s < 200:
                return op_song
            if 400 <= s <= 550:
                return None  # untitled ghost segment -> must NOT display
            if 700 <= s <= 850:
                return ost_bgm  # recurring OST BGM -> must be rejected by lyric check!
            return ed_song

        def fake_has_lyrics(song_id: int, **_kw: object) -> bool:
            return song_id in {201001, 201002}

        with (
            patch("backend.ab_monitor.acoustic.service.recognize_interval_song", side_effect=fake_recognize),
            patch("backend.ab_monitor.acoustic.service.check_netease_song_has_lyrics", side_effect=fake_has_lyrics),
        ):
            svc.recognize_episode_songs(bangumi_id=1000000249, episode=2.0, path=vid)

        payload = svc.episode_payload(1000000249, 2.0, 0, "tv")
        assert [(s["kind"], s["song"]["title"]) for s in payload["segments"]] == [
            ("op", "アルカンシェル"),
            ("ed", "Only for you"),
        ]
        assert [(s["kind"], s["song"]["title"]) for s in payload["timeline_segments"]] == [
            ("op", "アルカンシェル"),
            ("ed", "Only for you"),
        ]
        # Rejected OST BGM must NEVER pollute series_song cache!
        assert svc.store.get_series_song(395461, "op") is None
    finally:
        repo.engine.dispose()


def test_onnx_gates_out_cross_episode_recurring_bgm_and_tightens_boundaries(tmp_path: Path) -> None:
    """When ONNX probabilities are available:
    - Recurring cross_episode BGM (p_song=0.0) is rejected before it can hijack OP/ED;
    - Loose cross_episode OP (30..150s) overlapping tight ONNX OP (59..149s) adopts ONNX bounds + cross_verified!
    """
    vid = tmp_path / "ep06.mkv"
    vid.write_bytes(b"fake")
    fake_pcm = np.zeros(8000 * 60, dtype=np.float32)

    # 1420s -> ~2958 frames @ 0.48s hop. Only 59..149s has p_song=0.98; 735..802s has p_song=0.00!
    probs = np.zeros((2960, 3), dtype=np.float32)
    probs[int(59.0 / 0.48) : int(149.0 / 0.48), 0] = 0.98

    fake_cross = [
        AcousticSegment(kind="op", start=30.2, end=150.1, confidence=0.83, source="cross_episode", matched_peer="ep5", peer_start=59.0, peer_end=149.0, cross_verified=True),
        AcousticSegment(kind="ed", start=734.9, end=802.0, confidence=0.77, source="cross_episode", matched_peer="ep1", peer_start=283.0, peer_end=350.0, cross_verified=True),
    ]
    fake_onnx_segs = [
        AcousticSegment(kind="op", start=59.5, end=148.5, confidence=0.985, source="onnx_interval"),
    ]

    with (
        patch("backend.ab_monitor.acoustic.analyzer.decode_episode_pcm", return_value=(fake_pcm, 1420.0)),
        patch("backend.ab_monitor.acoustic.metadata_truth.extract_metadata_song_segments", return_value=[]),
        patch("backend.ab_monitor.acoustic.analyzer.match_cross_episode_oped", return_value=fake_cross),
        patch("backend.ab_monitor.acoustic.onnx_detector.run_onnx_song_probabilities", return_value=(probs, 1420.0)),
        patch("backend.ab_monitor.acoustic.onnx_detector.detect_onnx_song_segments", return_value=fake_onnx_segs),
    ):
        res = analyze_episode_audio("ffmpeg", vid, model_dir=tmp_path)

    assert len(res.segments) == 1
    seg = res.segments[0]
    assert seg.kind == "op"
    assert seg.start == 59.5
    assert seg.end == 148.5
    assert seg.cross_verified is True
    assert seg.matched_peer == "ep5"


def test_preference_patch_validates_song_badge_duration_sec() -> None:
    """song_badge_duration_sec accepts 0 (never auto-dismiss) and 5..120, rejecting 1..4 / negative / bool."""
    import pytest
    from pydantic import ValidationError

    from backend.ab_monitor.domain.schemas import PreferencePatch

    assert PreferencePatch(song_badge_duration_sec=0).song_badge_duration_sec == 0
    assert PreferencePatch(song_badge_duration_sec=5).song_badge_duration_sec == 5
    assert PreferencePatch(song_badge_duration_sec=10).song_badge_duration_sec == 10
    assert PreferencePatch(song_badge_duration_sec=60).song_badge_duration_sec == 60
    assert PreferencePatch(song_badge_duration_sec=None).song_badge_duration_sec is None

    for bad in (-1, 1, 4, 121, True):
        with pytest.raises(ValidationError):
            PreferencePatch(song_badge_duration_sec=bad)  # type: ignore[arg-type]


def test_acoustic_capabilities_endpoint_reflects_admin_toggle_for_regular_users(tmp_path: Path) -> None:
    """GET /api/v1/acoustic/capabilities is accessible to regular viewers and mirrors admin switches."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from backend.ab_monitor.api.acoustic import build_acoustic_router

    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        svc = AcousticService(
            SimpleNamespace(repository=repo, playback_sources=SimpleNamespace()),
            ffmpeg_path=lambda: "ffmpeg",
            transcode_dir=lambda: tmp_path / "tc",
        )
        rt = SimpleNamespace(acoustic=svc)
        app = FastAPI()
        app.include_router(
            build_acoustic_router(
                runtime=lambda: rt,
                watch_access=lambda: {"id": "u1", "role": "user"},
                manage_settings=lambda: {"id": "admin", "role": "admin"},
            )
        )
        client = TestClient(app)

        # Default: disabled
        r0 = client.get("/api/v1/acoustic/capabilities")
        assert r0.status_code == 200
        assert r0.json() == {
            "ok": True,
            "enabled": False,
            "song_recognize_enabled": False,
            "effective_song_recognize": False,
        }

        # Admin turns on acoustic recognition only
        svc.store.update_settings(enabled=True, song_recognize_enabled=False)
        r1 = client.get("/api/v1/acoustic/capabilities")
        assert r1.status_code == 200
        assert r1.json() == {
            "ok": True,
            "enabled": True,
            "song_recognize_enabled": False,
            "effective_song_recognize": False,
        }

        # Admin turns on song recognition too
        svc.store.update_settings(enabled=True, song_recognize_enabled=True)
        r2 = client.get("/api/v1/acoustic/capabilities")
        assert r2.status_code == 200
        assert r2.json() == {
            "ok": True,
            "enabled": True,
            "song_recognize_enabled": True,
            "effective_song_recognize": True,
        }
    finally:
        repo.engine.dispose()

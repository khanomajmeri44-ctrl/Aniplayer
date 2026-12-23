"""Regression tests for NCM-AFP direct-first transport, transient failure recovery & subject ID unification."""
from __future__ import annotations

import io
import os
import time
import urllib.error
import urllib.request
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from ab_monitor.acoustic.ncm_afp import (
    NcmTransientError,
    RecognizedSong,
    match_netease_fingerprint,
    recognize_interval_song,
)
from ab_monitor.acoustic.service import (
    UNMATCHED_OPED_RETRY_COOLDOWN_SECONDS,
    AcousticService,
    _extract_subject_id_from_item,
)
from ab_monitor.acoustic.store import file_fingerprint_key
from ab_monitor.outbound_proxy import DirectFirstOpener, build_direct_first_opener
from ab_monitor.repositories.state import StateRepository


class _DummyResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self) -> _DummyResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def _make_video_stub(tmp_path: Path, name: str = "ep01.mp4") -> Path:
    video = tmp_path / name
    video.write_bytes(b"\x00" * (16 * 1024 * 1024))
    old = time.time() - 60.0
    os.utime(video, (old, old))
    return video


def _make_runtime(
    tmp_path: Path,
    video: Path,
    *,
    item: dict[str, Any] | None = None,
) -> tuple[Any, AcousticService]:
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    item_payload = item if item is not None else {"id": 4008, "bangumi_tv": {"subject": {"id": 587109}}}

    class _FakePlaybackSources:
        def video_payload(self, bangumi_id: int, episode: float, file_index: int, episode_kind: str = "tv") -> dict[str, Any]:
            return {"item": item_payload, "file": {"path": str(video)}}

        def ensure_media_file_path(self, path: Path) -> Path:
            return path

        def status_item_by_id(self, bangumi_id: int) -> dict[str, Any] | None:
            return item_payload if int(bangumi_id) == 4008 else None

    runtime = SimpleNamespace(repository=repo, playback_sources=_FakePlaybackSources(), media_library=None)
    svc = AcousticService(
        runtime,
        ffmpeg_path=lambda: "ffmpeg",
        transcode_dir=lambda: tmp_path,
    )
    svc.store.update_settings(enabled=True, song_recognize_enabled=True)
    return runtime, svc


# ---------------------------------------------------------------------------
# 1. DirectFirstOpener (direct first, fallback to purpose proxy on failure)
# ---------------------------------------------------------------------------


def test_direct_first_opener_uses_direct_without_proxy_when_reachable(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | None] = []

    class _FakeTransportOpener:
        def __init__(self, proxy: str | None, **kwargs: Any) -> None:
            self.proxy = proxy

        def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> Any:
            calls.append(self.proxy)
            return _DummyResponse(b'{"code":200}')

    monkeypatch.setattr("ab_monitor.outbound_proxy.TransportOpener", _FakeTransportOpener)
    settings = SimpleNamespace(
        proxy_config={"enabled": True, "protocol": "http", "host": "127.0.0.1", "port": 7890, "username": "", "password": "", "ca_pem": "", "ai_domains": {}},
    )
    opener = build_direct_first_opener(settings, "metadata")
    assert isinstance(opener, DirectFirstOpener)
    with opener.open("https://interface.music.163.com/api/music/audio/match", timeout=5) as resp:
        assert resp.read() == b'{"code":200}'
    assert calls == [None]


@pytest.mark.parametrize(
    "direct_exc",
    [
        urllib.error.URLError("timed out"),
        urllib.error.HTTPError("https://interface.music.163.com/api", 503, "Service Unavailable", Message(), io.BytesIO(b"")),
        urllib.error.HTTPError("https://interface.music.163.com/api", 403, "Forbidden", Message(), io.BytesIO(b"")),
        urllib.error.HTTPError("https://interface.music.163.com/api", 429, "Too Many Requests", Message(), io.BytesIO(b"")),
    ],
)
def test_direct_first_opener_falls_back_to_proxy_on_transport_or_retryable_http(
    monkeypatch: pytest.MonkeyPatch,
    direct_exc: Exception,
) -> None:
    calls: list[str | None] = []

    class _FakeTransportOpener:
        def __init__(self, proxy: str | None, **kwargs: Any) -> None:
            self.proxy = proxy

        def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> Any:
            calls.append(self.proxy)
            if self.proxy is None:
                raise direct_exc
            return _DummyResponse(b'{"code":200}')

    monkeypatch.setattr("ab_monitor.outbound_proxy.TransportOpener", _FakeTransportOpener)
    settings = SimpleNamespace(
        proxy_config={"enabled": True, "protocol": "http", "host": "127.0.0.1", "port": 7890, "username": "", "password": "", "ca_pem": "", "ai_domains": {}},
    )
    opener = build_direct_first_opener(settings, "metadata")
    with opener.open("https://interface.music.163.com/api/music/audio/match", timeout=5) as resp:
        assert resp.read() == b'{"code":200}'
    assert len(calls) == 2
    assert calls[0] is None
    assert calls[1] == "http://127.0.0.1:7890"


def test_direct_first_opener_does_not_fallback_on_404_or_when_proxy_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | None] = []

    class _FakeTransportOpener:
        def __init__(self, proxy: str | None, **kwargs: Any) -> None:
            self.proxy = proxy

        def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> Any:
            calls.append(self.proxy)
            raise urllib.error.HTTPError("https://interface.music.163.com/api", 404, "Not Found", Message(), io.BytesIO(b""))

    monkeypatch.setattr("ab_monitor.outbound_proxy.TransportOpener", _FakeTransportOpener)
    settings = SimpleNamespace(
        proxy_config={"enabled": True, "protocol": "http", "host": "127.0.0.1", "port": 7890, "username": "", "password": "", "ca_pem": "", "ai_domains": {}},
    )
    opener = build_direct_first_opener(settings, "metadata")
    with pytest.raises(urllib.error.HTTPError):
        opener.open("https://interface.music.163.com/api/music/audio/match", timeout=5)
    assert calls == [None]

    # Disabled proxy must not double-attempt on URLError.
    calls.clear()

    class _AlwaysTimeout:
        def __init__(self, proxy: str | None, **kwargs: Any) -> None:
            self.proxy = proxy

        def open(self, request: Any, data: bytes | None = None, timeout: float = 20) -> Any:
            calls.append(self.proxy)
            raise urllib.error.URLError("network down")

    monkeypatch.setattr("ab_monitor.outbound_proxy.TransportOpener", _AlwaysTimeout)
    disabled_settings = SimpleNamespace(proxy_config={"enabled": False})
    opener2 = build_direct_first_opener(disabled_settings, "metadata")
    with pytest.raises(urllib.error.URLError):
        opener2.open("https://interface.music.163.com/api/music/audio/match", timeout=5)
    assert calls == [None]


# ---------------------------------------------------------------------------
# 2. NCM-AFP transient failure vs real HTTP 200 no-match
# ---------------------------------------------------------------------------


def test_match_netease_fingerprint_distinguishes_transient_errors_from_clean_no_match() -> None:
    class _Opener:
        def __init__(self, payload: bytes | Exception) -> None:
            self._payload = payload

        def open(self, req: Any, timeout: float = 12.0) -> Any:
            if isinstance(self._payload, Exception):
                raise self._payload
            return _DummyResponse(self._payload)

    # Clean HTTP 200 empty result -> returns None.
    assert match_netease_fingerprint("abc", 9, opener=_Opener(b'{"code":200,"data":{"result":[]}}')) is None

    # Risk-control / non-200 JSON code -> raises NcmTransientError.
    with pytest.raises(NcmTransientError):
        match_netease_fingerprint("abc", 9, opener=_Opener(b'{"code":-460,"message":"Cheating"}'))

    # Transport timeout / URLError -> raises NcmTransientError.
    with pytest.raises(NcmTransientError):
        match_netease_fingerprint("abc", 9, opener=_Opener(urllib.error.URLError("timed out")))

    # Corrupted / truncated JSON -> raises NcmTransientError.
    with pytest.raises(NcmTransientError):
        match_netease_fingerprint("abc", 9, opener=_Opener(b"not-json"))


def test_recognize_interval_song_raises_on_all_transient_failures_and_returns_none_on_clean_miss(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    video = tmp_path / "ep.mp4"
    video.write_bytes(b"\x00")
    pcm = np.ones(8000 * 9, dtype=np.float32) * 0.2
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.extract_clip_pcm", lambda *a, **kw: pcm)
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.encode_fingerprint", lambda _pcm: ("fp", 48, 9))

    # All probes fail transiently -> must raise NcmTransientError (not silently return None).
    def _always_fail(*a: Any, **kw: Any) -> Any:
        raise NcmTransientError("proxy timeout")

    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.match_netease_fingerprint", _always_fail)
    with pytest.raises(NcmTransientError):
        recognize_interval_song("ffmpeg", video, 70.0, 160.0)

    # All probes return clean HTTP 200 no-match -> returns None.
    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.match_netease_fingerprint", lambda *a, **kw: None)
    assert recognize_interval_song("ffmpeg", video, 70.0, 160.0) is None

    # 1 probe fails transiently, 2 probes agree on a song -> still returns the song!
    song = RecognizedSong(
        song_id=3394828490,
        title="High Maintenance Girl",
        artists="Masayoshi Oishi",
        album="Single",
        cover_url="https://example.com/c.jpg",
        netease_url="https://music.163.com/#/song?id=3394828490",
        start_offset_ms=25000,
    )
    outcomes: list[Any] = [NcmTransientError("blip"), song, song]

    def _flaky_then_hit(*a: Any, **kw: Any) -> Any:
        nxt = outcomes.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    monkeypatch.setattr("ab_monitor.acoustic.ncm_afp.match_netease_fingerprint", _flaky_then_hit)
    matched = recognize_interval_song("ffmpeg", video, 70.0, 160.0)
    assert matched is not None
    assert matched.song_id == 3394828490


def test_transient_failure_does_not_lock_songs_recognized_and_respects_cooldown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    video = _make_video_stub(tmp_path)
    _rt, svc = _make_runtime(tmp_path, video)
    fk = file_fingerprint_key(video)
    svc.store.save_episode(
        fk,
        {
            "file_key": fk,
            "bangumi_id": 4008,
            "episode": 1.0,
            "duration": 1440.0,
            "analyzer_version": 5,
            "detector_backend": "onnx_interval",
            "segments": [
                {"kind": "op", "start": 71.0, "end": 161.0, "confidence": 0.987, "source": "onnx_interval"},
            ],
            "scanned_at": time.time() - 60,
            "songs_recognized": False,
        },
    )

    def _transient(*a: Any, **kw: Any) -> Any:
        raise NcmTransientError("upstream 503")

    monkeypatch.setattr("ab_monitor.acoustic.service.recognize_interval_song", _transient)
    rec = svc.recognize_episode_songs(bangumi_id=4008, episode=1.0, path=video)
    assert rec["songs_recognized"] is False
    assert float(rec.get("recognition_retry_after") or 0.0) > time.time()

    # During cooldown, episode_payload(trigger_if_needed=True) must NOT spawn duplicate probes.
    spawned: list[str] = []
    monkeypatch.setattr(svc, "_spawn_on_demand_recognize", lambda **kw: spawned.append(kw["file_key"]) or True)
    payload = svc.episode_payload(4008, 1.0, 0, trigger_if_needed=True)
    assert payload["state"] == "unrecognized"
    assert spawned == []

    # After cooldown expires, episode_payload triggers retry cleanly.
    rec["recognition_retry_after"] = time.time() - 1.0
    svc.store.save_episode(fk, rec)
    payload2 = svc.episode_payload(4008, 1.0, 0, trigger_if_needed=True)
    assert payload2["state"] == "recognizing"
    assert spawned == [fk]


# ---------------------------------------------------------------------------
# 3. Self-healing retry for legacy locked-out OP/ED + series cache instant fill
# ---------------------------------------------------------------------------


def test_self_healing_reprobes_locked_out_high_confidence_oped_after_cooldown(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    video = _make_video_stub(tmp_path)
    _rt, svc = _make_runtime(tmp_path, video)
    fk = file_fingerprint_key(video)
    old_ts = time.time() - UNMATCHED_OPED_RETRY_COOLDOWN_SECONDS - 60.0
    svc.store.save_episode(
        fk,
        {
            "file_key": fk,
            "bangumi_id": 4008,
            "episode": 1.0,
            "duration": 1440.0,
            "analyzer_version": 5,
            "detector_backend": "onnx_interval",
            "segments": [
                {
                    "kind": "op",
                    "start": 71.28,
                    "end": 161.04,
                    "confidence": 0.987,
                    "source": "onnx_interval",
                    "song": None,
                    "badge_visible": False,
                },
                {
                    "kind": "ed",
                    "start": 1235.28,
                    "end": 1324.08,
                    "confidence": 0.991,
                    "source": "onnx_interval",
                    "song": None,
                    "badge_visible": False,
                    "is_bgm_rejected": True,
                },
            ],
            "scanned_at": old_ts,
            "recognized_at": old_ts,
            "songs_recognized": True,
        },
    )

    spawned: list[int] = []
    monkeypatch.setattr(svc, "_spawn_on_demand_recognize", lambda **kw: spawned.append(kw["bangumi_id"]) or True)
    payload = svc.episode_payload(4008, 1.0, 0, trigger_if_needed=True)
    assert payload["state"] == "recognizing"
    # Canonical subject ID 587109 extracted from bangumi_tv.subject.id!
    assert spawned == [587109]

    # Run recognize_episode_songs: OP recovers, BGM-rejected ED is skipped (not re-probed).
    probed_starts: list[float] = []
    op_song = RecognizedSong(
        song_id=3394828490,
        title="ハイメンテナンスガール",
        artists="オーイシマサヨシ",
        album="Single",
        cover_url="https://example.com/op.jpg",
        netease_url="https://music.163.com/#/song?id=3394828490",
    )

    def _fake_recognize(ffmpeg: str, p: Path, start: float, end: float, **kw: Any) -> RecognizedSong | None:
        probed_starts.append(start)
        return op_song

    monkeypatch.setattr("ab_monitor.acoustic.service.recognize_interval_song", _fake_recognize)
    monkeypatch.setattr("ab_monitor.acoustic.service.check_netease_song_has_lyrics", lambda *a, **kw: True)
    monkeypatch.setattr("ab_monitor.acoustic.service.get_cached_netease_song_lyrics", lambda _sid: "lyrics")
    monkeypatch.setattr("ab_monitor.acoustic.service.get_cached_netease_song_lrc", lambda _sid: [])

    healed = svc.recognize_episode_songs(bangumi_id=4008, episode=1.0, path=video)
    assert probed_starts == [71.28]
    assert healed["bangumi_id"] == 587109
    assert healed["songs_recognized"] is True
    assert healed["segments"][0]["song"]["title"] == "ハイメンテナンスガール"
    assert healed["segments"][0]["badge_visible"] is True
    assert healed["segments"][1]["is_bgm_rejected"] is True
    assert healed["segments"][1]["song"] is None


def test_self_healing_skips_recent_miss_and_fills_cross_verified_from_series_cache_immediately(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    video = _make_video_stub(tmp_path)
    _rt, svc = _make_runtime(tmp_path, video)
    fk = file_fingerprint_key(video)

    # 1. Recently recognized unmatched OP (within 6h cooldown) -> must NOT re-probe.
    svc.store.save_episode(
        fk,
        {
            "file_key": fk,
            "bangumi_id": 587109,
            "episode": 1.0,
            "duration": 1440.0,
            "analyzer_version": 5,
            "detector_backend": "onnx_interval",
            "segments": [
                {"kind": "op", "start": 71.0, "end": 161.0, "confidence": 0.98, "source": "onnx_interval", "song": None, "badge_visible": False},
            ],
            "scanned_at": time.time() - 300,
            "recognized_at": time.time() - 300,
            "songs_recognized": True,
        },
    )
    spawned: list[str] = []
    monkeypatch.setattr(svc, "_spawn_on_demand_recognize", lambda **kw: spawned.append(kw["file_key"]) or True)
    payload = svc.episode_payload(4008, 1.0, 0, trigger_if_needed=True)
    assert payload["state"] == "ready"
    assert spawned == []

    # 2. Cross-verified unmatched OP with populated series cache -> heals in 0 ms even within cooldown!
    svc.store.save_series_song(
        587109,
        "op",
        {
            "song_id": 3394828490,
            "title": "ハイメンテナンスガール",
            "artists": "オーイシマサヨシ",
            "album": "Single",
            "cover_url": "https://example.com/op.jpg",
            "netease_url": "https://music.163.com/#/song?id=3394828490",
        },
        source_file_key="ep02",
    )
    rec = svc.store.get_episode(fk)
    assert rec is not None
    rec["segments"][0]["cross_verified"] = True
    svc.store.save_episode(fk, rec)

    payload2 = svc.episode_payload(4008, 1.0, 0, trigger_if_needed=True)
    assert payload2["state"] == "ready"
    assert spawned == []
    assert len(payload2["segments"]) == 1
    assert payload2["segments"][0]["song"]["title"] == "ハイメンテナンスガール"


# ---------------------------------------------------------------------------
# 4. Canonical Bangumi subject ID extraction across item shapes
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"bangumi_tv": {"subject": {"id": 587109}}}, 587109),
        ({"bangumi_tv": {"subject_id": 587109}}, 587109),
        ({"bangumi_tv": {"subject_id": "587109", "subject": {"id": 999}}}, 587109),
        ({"bangumi_subject_id": 12345}, 12345),
        ({"subject_id": 23456}, 23456),
        ({"bangumi": {"id": 34567}}, 34567),
        ({"metadata": {"subject_id": 45678}}, 45678),
        ({"bangumi_tv": {"id": 99999}}, 0),  # bangumi_tv.id is not a subject id
        ({"bangumi_tv": None}, 0),
        (None, 0),
    ],
)
def test_extract_subject_id_from_item_variants(item: dict[str, Any] | None, expected: int) -> None:
    assert _extract_subject_id_from_item(item) == expected

from __future__ import annotations

import json
import secrets
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from ab_monitor.config import AppConfig
from ab_monitor.integrations.legacy import build_runtime
from ab_monitor.media_storage import MEDIA_STORAGE_GUARD
from runtime_test_support import graph_for

from ab_bangumi_monitor import (
    find_covering_transcode_session,
    video_cache_key,
)

ROOT = Path(__file__).resolve().parents[1]


def _media_file(tmp_path: Path) -> Path:
    media = tmp_path / "media" / "Show S01E01.mkv"
    media.parent.mkdir(parents=True, exist_ok=True)
    media.write_bytes(b"fake-video-bytes")
    return media


def _write_session(
    root: Path,
    *,
    key: str,
    start: float,
    duration: float,
    status: str,
    ready: bool | None = None,
) -> Path:
    directory = root / key
    directory.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "ok": True,
        "key": key,
        "status": status,
        "ready": bool(ready) if ready is not None else status == "ready",
        "source": {"name": "Show S01E01.mkv", "size": 16, "duration": duration, "start_time": start},
    }
    (directory / "status.json").write_text(json.dumps(payload), encoding="utf-8")
    return directory


def test_finished_session_is_reused(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    key = video_cache_key(media, "1080-s344000")
    _write_session(root, key=key, start=344.0, duration=1420.0, status="ready")
    status = find_covering_transcode_session(
        root,
        path=media,
        variant_for=lambda _start: "1080-s344000",
        position=345.0,
        read_status=lambda k: {
            "key": k,
            "status": "ready",
            "ready": True,
            "transcoded_until": 1420.0,
        },
    )
    assert status is not None
    assert status["key"] == key


def test_completed_hls_is_not_reused_after_same_size_and_mtime_replacement(tmp_path):
    import os

    media = _media_file(tmp_path)
    before = media.stat()
    root = tmp_path / "transcode-cache"
    variant = "1080-s0"
    key = video_cache_key(media, variant)
    _write_session(root, key=key, start=0.0, duration=120.0, status="ready")
    staged = media.with_suffix(".new")
    staged.write_bytes(b"x" * before.st_size)
    os.utime(staged, ns=(before.st_atime_ns, before.st_mtime_ns))
    staged.replace(media)
    status = find_covering_transcode_session(
        root,
        path=media,
        variant_for=lambda _start: variant,
        position=10.0,
        read_status=lambda k: {"key": k, "status": "ready", "ready": True, "transcoded_until": 120.0},
    )
    assert status is None


def test_running_session_within_catchup_is_reused(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    key = video_cache_key(media, "1080-s344000")
    _write_session(root, key=key, start=344.0, duration=1420.0, status="running")
    status = find_covering_transcode_session(
        root,
        path=media,
        variant_for=lambda _start: "1080-s344000",
        position=345.0,
        read_status=lambda k: {"key": k, "status": "running", "ready": False, "transcoded_until": 340.0},
    )
    assert status is not None
    assert status["key"] == key


def test_running_session_far_behind_is_skipped(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    key = video_cache_key(media, "1080-s0")
    _write_session(root, key=key, start=0.0, duration=1420.0, status="running")
    status = find_covering_transcode_session(
        root,
        path=media,
        variant_for=lambda start: "1080-s0" if start <= 0.5 else f"1080-s{round(start * 1000)}",
        position=345.0,
        read_status=lambda k: {"key": k, "status": "running", "ready": False, "transcoded_until": 100.0},
    )
    assert status is None


def test_running_session_needing_many_segments_to_reach_seek_is_skipped(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    key = video_cache_key(media, "1080-1300")
    _write_session(root, key=key, start=1300, duration=1423.429, status="running", ready=True)
    status = find_covering_transcode_session(
        root, path=media, variant_for=lambda start: f"1080-{start:.0f}", position=1370,
        read_status=lambda key: {"key": key, "status": "running", "ready": True, "transcoded_until": 1350},
    )
    assert status is None


def test_dead_sessions_are_never_reused(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    for state in ("failed", "stopped"):
        key = video_cache_key(media, f"1080-{state}")
        _write_session(root, key=key, start=344.0, duration=1420.0, status=state)
    status = find_covering_transcode_session(
        root,
        path=media,
        variant_for=lambda _start: "1080-failed",
        position=345.0,
        read_status=lambda k: {"key": k, "status": "failed", "ready": False, "transcoded_until": 1420.0},
    )
    assert status is None


def test_session_starting_after_position_is_skipped(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    key = video_cache_key(media, "1080-s400000")
    _write_session(root, key=key, start=400.0, duration=1420.0, status="running")
    status = find_covering_transcode_session(
        root,
        path=media,
        variant_for=lambda _start: "1080-s400000",
        position=345.0,
        read_status=lambda k: {"key": k, "status": "running", "ready": False, "transcoded_until": 500.0},
    )
    assert status is None


def test_different_variant_is_skipped(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    key = video_cache_key(media, "720-s344000")
    _write_session(root, key=key, start=344.0, duration=1420.0, status="ready")
    status = find_covering_transcode_session(
        root,
        path=media,
        variant_for=lambda _start: "1080-s344000",
        position=345.0,
        read_status=lambda k: {"key": k, "status": "ready", "ready": True, "transcoded_until": 1420.0},
    )
    assert status is None


def test_completed_session_wins_over_running(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    running_key = video_cache_key(media, "1080-s330000")
    done_key = video_cache_key(media, "1080-s342000")
    _write_session(root, key=running_key, start=330.0, duration=1420.0, status="running")
    _write_session(root, key=done_key, start=342.0, duration=1420.0, status="ready")

    def read_status(key: str) -> dict[str, Any]:
        if key == running_key:
            return {"key": key, "status": "running", "ready": False, "transcoded_until": 500.0}
        return {"key": key, "status": "ready", "ready": True, "transcoded_until": 1420.0}

    status = find_covering_transcode_session(
        root,
        path=media,
        variant_for=lambda start: "1080-s330000" if abs(start - 330.0) < 1 else "1080-s342000",
        position=345.0,
        read_status=read_status,
    )
    assert status is not None
    assert status["key"] == done_key


def test_finalized_partial_cache_never_wins_over_compatible_complete_cache(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    duration = 1423.429
    partial_key = video_cache_key(media, "1080-1296")
    complete_key = video_cache_key(media, "1080-1294")
    _write_session(root, key=partial_key, start=1296, duration=duration, status="ready")
    _write_session(root, key=complete_key, start=1294, duration=duration, status="ready")
    status = find_covering_transcode_session(
        root, path=media, variant_for=lambda start: f"1080-{start:.0f}", position=1370.0,
        read_status=lambda key: {"key": key, "status": "ready", "ready": True,
                                 "transcoded_until": 1366.6 if key == partial_key else 1423.44},
    )
    assert status is not None
    assert status["key"] == complete_key


def test_ready_session_with_media_at_position_wins_over_growing_session_that_must_catch_up(tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    root = tmp_path / "transcode-cache"
    older = video_cache_key(media, "1080-1300")
    newer = video_cache_key(media, "1080-1340")
    _write_session(root, key=older, start=1300, duration=1423.429, status="running", ready=True)
    _write_session(root, key=newer, start=1340, duration=1423.429, status="running", ready=True)
    status = find_covering_transcode_session(
        root, path=media, variant_for=lambda start: f"1080-{start:.0f}", position=1370,
        read_status=lambda key: {"key": key, "status": "running", "ready": True,
                                 "transcoded_until": 1380 if key == older else 1368},
    )
    assert status is not None
    assert status["key"] == older


class _FakeProc:
    def __init__(self, command: list[str], **_kwargs: Any) -> None:
        del command
        self.pid = 99998
        self._done = threading.Event()

    def poll(self) -> int | None:
        return 0 if self._done.is_set() else None

    def wait(self, timeout: float | None = None) -> int:
        if not self._done.wait(timeout):
            raise subprocess.TimeoutExpired(cmd="ffmpeg", timeout=1.0)
        return 0

    def terminate(self) -> None:
        self._done.set()

    kill = terminate


class _FakeProcesses:
    """Deterministic process port; no synthetic PID reaches native signals."""

    def __init__(self) -> None:
        self.models: dict[str, tuple[Any, _FakeProc]] = {}

    def spawn(self, key, command, *, authorize):
        from ab_monitor.playback.transcode_process_control import TranscodeProcessHandle

        authorize()
        handle = TranscodeProcessHandle(key, secrets.token_hex(16), 99998)
        self.models[key] = (handle, _FakeProc(command))
        return handle

    def poll(self, handle):
        item = self.models.get(handle.key)
        return item[1].poll() if item and item[0] is handle else 0

    def wait(self, handle, *, timeout):
        return self.models[handle.key][1].wait(timeout)

    def stop(self, handle, *, authorize):
        authorize()
        item = self.models.get(handle.key)
        if item and item[0] is handle:
            item[1].terminate()
        return self.poll(handle) is not None

    def active_handles(self):
        return tuple(h for h, p in self.models.values() if p.poll() is None)


@pytest.fixture()
def runtime(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    config = AppConfig(
        root_dir=tmp_path,
        legacy_module=ROOT / "ab_bangumi_monitor.py",
        state_db=tmp_path / "state.db",
        frontend_dist=ROOT / "frontend-dist",
        upload_dir=tmp_path / "uploads",
        app_releases_dir=tmp_path / "app-releases",
        host="127.0.0.1",
        port=0,
        worker_poll_seconds=0.25,
        worker_concurrency=1,
        public_https=False,
    )
    runtime = build_runtime(config, compatibility=True)
    runtime.transcode_playback.lifecycle.processes = _FakeProcesses()
    yield runtime
    runtime.close()


def _install_video_stubs(runtime: Any, media: Path, duration: float) -> None:
    lifecycle = runtime.transcode_playback.lifecycle
    lifecycle.inputs = replace(
        lifecycle.inputs,
        video=lambda bangumi_id, episode, file_index, episode_kind="tv": {
            "file": {"name": media.name, "size": media.stat().st_size, "path": media}
        },
        metadata=lambda path: {"width": 1920, "height": 1080},
        duration=lambda path: duration,
    )
    lifecycle.sessions.processes = SimpleNamespace(is_running=lambda key, status: False)


def _start(runtime: Any, *, start_time: float, client_id: str = "client-a") -> dict[str, Any]:
    return runtime.transcode_playback.start_transcode_payload(
        {
            "bangumi_id": 7,
            "episode": 1,
            "file": 0,
            "start_time": start_time,
            "quality_height": 1080,
            "client_id": client_id,
        }
    )


def test_playback_start_waits_for_healthy_concurrent_probe(runtime: Any, tmp_path: Path, monkeypatch) -> None:
    media = _media_file(tmp_path)
    _install_video_stubs(runtime, media, 1420.0)
    guard = MEDIA_STORAGE_GUARD
    assert runtime.web_playback.storage is guard
    assert runtime.seeded_media.storage is guard
    entered, release = threading.Event(), threading.Event()
    errors = []
    def probe(command, **kwargs):
        entered.set()
        assert release.wait(3)
        return subprocess.CompletedProcess(command, 0, b"metadata", b"")
    monkeypatch.setattr(subprocess, "run", probe)
    def metadata():
        try:
            guard.run_probe(["ffprobe", str(media)], media, timeout=2)
        except BaseException as error:
            errors.append(error)
    worker = threading.Thread(target=metadata)
    worker.start()
    assert entered.wait(1)
    timer = threading.Timer(0.1, release.set)
    timer.start()
    try:
        result = _start(runtime, start_time=0)
        assert result["status"] == "running"
        assert result["key"]
    finally:
        release.set()
        worker.join(3)
        timer.join()
    assert not errors


def test_playback_distinguishes_busy_probe_from_storage_hang(runtime: Any, tmp_path: Path, monkeypatch) -> None:
    from ab_monitor.media_storage import MediaStorageBusy
    media = _media_file(tmp_path)
    _install_video_stubs(runtime, media, 1420.0)
    def busy(*args, **kwargs):
        raise MediaStorageBusy("file already being prepared")
    monkeypatch.setattr(MEDIA_STORAGE_GUARD, "probe_readable", busy)
    with pytest.raises(ValueError) as error:
        _start(runtime, start_time=0)
    assert "正在准备" in str(error.value)
    assert "存储无响应" not in str(error.value)


@pytest.mark.parametrize("segment", ["complete", "unknown-size", "truncated"])
def test_start_checks_matroska_segment_before_spawning(runtime: Any, tmp_path: Path, segment: str) -> None:
    from test_matroska_text_extraction import element

    media = _media_file(tmp_path)
    header = element(0x1A45DFA3, element(0x4282, b"matroska"))
    payload = element(0xEC, b"\x00" * 4096)
    body = element(0x18538067, payload)
    if segment == "unknown-size":
        body = b"\x18\x53\x80\x67\xff" + payload
    elif segment == "truncated":
        body = body[:-1024]
    media.write_bytes(header + body)
    _install_video_stubs(runtime, media, 1423.05)

    if segment == "truncated":
        with pytest.raises(ValueError, match="源文件不完整"):
            _start(runtime, start_time=101.1)
        assert not runtime.transcode_playback.lifecycle.processes.active_handles()
    else:
        assert _start(runtime, start_time=101.1)["status"] == "running"


def test_start_reuses_covering_session_and_heartbeat_reports_frontier(
    tmp_path: Path, runtime: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    media = _media_file(tmp_path)
    _install_video_stubs(runtime, media, 1420.063)
    monitor = graph_for(runtime)
    popen_calls = []
    processes = runtime.transcode_playback.lifecycle.processes
    original_spawn = processes.spawn

    def counting_spawn(key, command, *, authorize):
        handle = original_spawn(key, command, authorize=authorize)
        popen_calls.append(handle)
        return handle

    monkeypatch.setattr(processes, "spawn", counting_spawn)

    # First start spawns a session from the quantized position (344).
    first = _start(runtime, start_time=345.0)
    key = str(first["key"])
    assert first["status"] == "running"
    assert first["source"]["start_time"] == 344.0
    assert len(popen_calls) == 1
    directory = monitor.settings.transcode_dir / key

    # Turn the session into a completed cache: ENDLIST playlist + all segments.
    stop = runtime.transcode_playback.stop_transcode_payload({"key": key, "client_id": "client-a", "stop_reason": "test"})
    assert stop["stopped"] is True
    playlist = ["#EXTM3U", "#EXT-X-PLAYLIST-TYPE:EVENT", "#EXT-X-TARGETDURATION:2"]
    encoded = 1420.0 - 344.0
    segments = int(encoded // 2)
    for index in range(segments):
        (directory / f"seg_{index:05d}.ts").write_bytes(b"\x00" * 16)
        playlist.extend(["#EXTINF:2.000000,", f"seg_{index:05d}.ts"])
    playlist.extend(["#EXT-X-ENDLIST"])
    (directory / "index.m3u8").write_text("\n".join(playlist) + "\n", encoding="utf-8")
    cached = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    cached.update({"status": "ready", "ready": True, "stopped": False})
    (directory / "status.json").write_text(json.dumps(cached), encoding="utf-8")

    # A fresh request inside the covered range must reuse, not re-encode.
    reused = _start(runtime, start_time=400.0, client_id="client-b")
    assert reused["key"] == key
    assert reused.get("reused_session") is True
    assert len(popen_calls) == 1

    # The restored heartbeat contract carries the encode frontier again.
    beat = runtime.transcode_playback.transcode_heartbeat_payload({"key": key, "client_id": "client-b"})
    assert beat["transcoded_until"] >= 1420.0
    assert beat["client_count"] == 1

    # A request outside the covered start region still spawns its own session.
    other = _start(runtime, start_time=100.0, client_id="client-a")
    assert other["key"] != key
    assert len(popen_calls) == 2


def _publish_partial_cache(root: Path, status: dict[str, Any]) -> Path:
    directory = root / status["key"]
    (directory / "seg_00000.ts").write_bytes(b"published segment")
    playlist = directory / "index.m3u8"
    playlist.write_text("#EXTM3U\n#EXTINF:1.084,\nseg_00000.ts\n#EXT-X-ENDLIST\n")
    status = {**status, "status": "ready", "ready": True}
    (directory / "status.json").write_text(json.dumps(status))
    return playlist


def test_start_recovers_from_exact_partial_cache_once_without_replacing_it(runtime: Any, tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    _install_video_stubs(runtime, media, 1423.429)
    root = graph_for(runtime).settings.transcode_dir

    def finish_early(status: dict[str, Any], client: str) -> Path:
        runtime.transcode_playback.stop_transcode_payload({"key": status["key"], "client_id": client})
        return _publish_partial_cache(root, status)

    initial = _start(runtime, start_time=1370.4)
    old_manifest = finish_early(initial, "client-a")
    original = old_manifest.read_bytes()
    restarted = _start(runtime, start_time=1370.4, client_id="client-b")
    assert restarted["key"] != initial["key"]
    assert restarted["status"] == "running"
    assert restarted["source"]["start_time"] == 1370
    assert _start(runtime, start_time=1370.5, client_id="client-b")["key"] == restarted["key"]
    new_manifest = finish_early(restarted, "client-b")
    result = _start(runtime, start_time=1370.4, client_id="client-c")
    assert result["status"] == "failed"
    assert not runtime.transcode_playback.lifecycle.processes.active_handles()
    assert old_manifest.read_bytes() == new_manifest.read_bytes() == original


def test_repeated_stop_on_truncated_session_never_resurrects_as_ready(runtime: Any, tmp_path: Path) -> None:
    media = _media_file(tmp_path)
    _install_video_stubs(runtime, media, 3028.025)
    root = graph_for(runtime).settings.transcode_dir

    initial = _start(runtime, start_time=0.0, client_id="client-a")
    key = str(initial["key"])
    directory = root / key
    (directory / "seg_00000.ts").write_bytes(b"partial segment")
    (directory / "index.m3u8").write_text("#EXTM3U\n#EXTINF:2.000,\nseg_00000.ts\n#EXT-X-ENDLIST\n")

    first_stop = runtime.transcode_playback.stop_transcode_payload({"key": key, "client_id": "client-a"})
    assert first_stop["status"] == "stopped" and first_stop["ready"] is False

    # Second stop (e.g. delayed pagehide beacon after session already stopped)
    # must NOT downgrade status to "idle", which would let #EXT-X-ENDLIST
    # resurrect the truncated playlist as "ready".
    second_stop = runtime.transcode_playback.stop_transcode_payload({"key": key, "client_id": "client-b"})
    assert second_stop["status"] == "stopped" and second_stop["ready"] is False
    read_back = runtime.transcode_playback.lifecycle.read_transcode_status(key)
    assert read_back["status"] == "stopped" and read_back["ready"] is False

    # Legacy on-disk status already downgraded to "idle" with stopped_at must
    # also self-heal as "stopped" instead of being promoted to "ready".
    persisted = json.loads((directory / "status.json").read_text(encoding="utf-8"))
    persisted["status"] = "idle"
    persisted["stopped"] = False
    (directory / "status.json").write_text(json.dumps(persisted), encoding="utf-8")
    healed = runtime.transcode_playback.lifecycle.read_transcode_status(key)
    assert healed["status"] == "stopped" and healed["ready"] is False

    # Restarting under the same start time reuses the primary key cleanly instead
    # of burning the one-shot -coverage-v1 fallback.
    restarted = _start(runtime, start_time=0.0, client_id="client-c")
    assert restarted["key"] == key
    assert restarted["status"] == "running"

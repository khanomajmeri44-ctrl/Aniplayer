"""Regression tests for stuck acoustic_scan auto-recovery & FFmpeg pipe deadlock:
1. Runtime factory lease_alive must recognize active ``acoustic-scan:{job_id}`` leases
   so ``recover_stale()`` does not falsely revoke running acoustic_scan jobs back to
   ``queued`` (auto-recovery message).
2. ``stream_yamnet_sequence`` must concurrently drain FFmpeg stderr (avoiding 64 KB pipe
   buffer deadlocks on noisy/corrupt media), enforce hard read timeouts when FFmpeg stalls,
   and abort promptly when ``stop_event`` is set.
3. ``AcousticService.run_background_cycle`` must persist a failure tombstone on the
   immutable ``file_key`` when a corrupt/incomplete file fails decode so the scan advances
   past broken files instead of retrying them forever, while automatically rescanning once
   the file changes (new ``file_key``).
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from ab_monitor.acoustic.backbone_features import YAMNET_WIN_SAMPLES, stream_yamnet_sequence
from ab_monitor.acoustic.service import AcousticService, LocalEpisodeCandidate
from ab_monitor.acoustic.store import file_fingerprint_key
from ab_monitor.config import AppConfig
from ab_monitor.jobs.contracts import JobActor, JobSubmission
from ab_monitor.jobs.execution import ExecutionScope, dispatch_scope
from ab_monitor.repositories.state import StateRepository
from ab_monitor.runtime.factory import build_runtime


class _DummyYamnetSession:
    def run(self, _outputs: list[str], inputs: dict[str, Any]) -> tuple[Any, Any]:
        wav = inputs["waveform"]
        n_frames = max(1, (len(wav) - YAMNET_WIN_SAMPLES) // 7680 + 1)
        return (
            np.zeros((n_frames, 521), dtype=np.float32),
            np.zeros((n_frames, 1024), dtype=np.float32),
        )


# ------------------------------------------------------------------ 1. acoustic-scan lease liveness


def test_runtime_factory_lease_alive_protects_running_acoustic_scan_from_recover_stale(
    tmp_path: Path,
) -> None:
    """Running acoustic_scan holding ``acoustic-scan:{job_id}`` must NOT be revoked by recover_stale()."""
    cfg = AppConfig(
        root_dir=tmp_path,
        legacy_module=tmp_path / "ab_bangumi_monitor.py",
        state_db=tmp_path / "state.db",
        frontend_dist=tmp_path / "frontend-dist",
        upload_dir=tmp_path / "uploads",
        app_releases_dir=tmp_path / "app-releases",
        host="127.0.0.1",
        port=7894,
        worker_poll_seconds=1.0,
        worker_concurrency=2,
        public_https=False,
    )
    rt = build_runtime(cfg, compatibility=False, recover_jobs=False)
    try:
        sub = rt.jobs.media.submission.submit(
            JobSubmission(
                job_type="acoustic_scan",
                job_id="acoustic-lease-test-01",
                title="声学识别扫描（OP/ED/插入曲）",
                actor=JobActor.system(),
                message="queued",
                percent=2,
            )
        )
        job_id = str(sub.job["id"])
        assert rt.repository.acquire_lease(f"acoustic-scan:{job_id}", "worker:test", 180)
        with dispatch_scope(ExecutionScope(job_id)):
            claim = rt.jobs.media.execution.claim(job_id, "acoustic_scan", initial={"percent": 4, "message": "running"})
        assert claim.ok
        claimed_job = rt.jobs.maintenance.get(job_id)
        assert claimed_job is not None and claimed_job.get("lease_bound") is True

        # With an active acoustic-scan lease, recover_stale MUST leave the running job intact!
        outcome = rt.jobs.maintenance.recover_stale()
        assert outcome == {"recovered": 0, "canceled": 0, "failed": 0}
        live = rt.jobs.maintenance.get(job_id)
        assert live is not None
        assert live["status"] == "running"
        assert int(live.get("recovery_count") or 0) == 0

        # Once the acoustic-scan lease is released (worker died), recover_stale MUST recover it!
        rt.repository.release_lease(f"acoustic-scan:{job_id}", "worker:test")
        outcome_after = rt.jobs.maintenance.recover_stale()
        assert outcome_after["recovered"] == 1
        requeued = rt.jobs.maintenance.get(job_id)
        assert requeued is not None
        assert requeued["status"] == "queued"
        assert int(requeued.get("recovery_count") or 0) == 1
    finally:
        rt.repository.engine.dispose()


# ------------------------------------------------------------------ 2. FFmpeg stderr drain, timeout, cancel


def _make_python_ffmpeg_stub(tmp_path: Path, name: str, body: str) -> Path:
    script = tmp_path / name
    script.write_text(f"#!{sys.executable}\n{body}\n", encoding="utf-8")
    script.chmod(0o755)
    return script


def test_stream_yamnet_sequence_drains_large_stderr_without_pipe_deadlock(tmp_path: Path) -> None:
    """Writing 256 KB (> 64 KB pipe buffer) to stderr before/during stdout PCM must not deadlock."""
    stub = _make_python_ffmpeg_stub(
        tmp_path,
        "fake_ffmpeg_noisy.py",
        (
            "import sys\n"
            "sys.stderr.buffer.write(b'[aac @ 0x1] decode error\\n' * 12000)\n"
            "sys.stderr.buffer.flush()\n"
            "sys.stdout.buffer.write(b'\\x00\\x00' * 20000)\n"
            "sys.stdout.buffer.flush()\n"
        ),
    )
    media = tmp_path / "noisy.mp4"
    media.write_bytes(b"fake")
    feats, duration = stream_yamnet_sequence(
        str(stub),
        media,
        _DummyYamnetSession(),
        low_priority=False,
        timeout=5.0,
        chunk_frames=16,
    )
    assert duration == pytest.approx(20000 / 16000.0, abs=0.05)
    assert feats.shape[0] >= 1


def test_stream_yamnet_sequence_enforces_hard_read_timeout_when_ffmpeg_stalls(tmp_path: Path) -> None:
    """A stalled FFmpeg child that never writes stdout must time out and be killed promptly."""
    stub = _make_python_ffmpeg_stub(
        tmp_path,
        "fake_ffmpeg_hang.py",
        "import time\ntime.sleep(30)\n",
    )
    media = tmp_path / "hung.mp4"
    media.write_bytes(b"fake")
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        stream_yamnet_sequence(
            str(stub),
            media,
            _DummyYamnetSession(),
            low_priority=False,
            timeout=0.8,
            chunk_frames=16,
        )
    assert time.monotonic() - started < 4.0


def test_stream_yamnet_sequence_aborts_promptly_on_stop_event(tmp_path: Path) -> None:
    """Setting stop_event while FFmpeg is stalled must kill FFmpeg and raise InterruptedError promptly."""
    stub = _make_python_ffmpeg_stub(
        tmp_path,
        "fake_ffmpeg_cancel.py",
        "import time\ntime.sleep(30)\n",
    )
    media = tmp_path / "cancel.mp4"
    media.write_bytes(b"fake")
    stop = threading.Event()
    timer = threading.Timer(0.25, stop.set)
    timer.start()
    started = time.monotonic()
    try:
        with pytest.raises(InterruptedError):
            stream_yamnet_sequence(
                str(stub),
                media,
                _DummyYamnetSession(),
                low_priority=False,
                timeout=15.0,
                chunk_frames=16,
                stop_event=stop,
            )
    finally:
        timer.cancel()
    assert time.monotonic() - started < 3.0


# ------------------------------------------------------------------ 3. Corrupt file tombstone & rescan on change


def test_background_cycle_tombstones_corrupt_file_and_rescans_when_file_completes(
    tmp_path: Path, monkeypatch: Any,
) -> None:
    """Corrupt/incomplete files must not trap pending[:8] in an infinite retry loop,
    yet once the file changes on disk (new file_key) it must be scanned cleanly.
    """
    repo = StateRepository(tmp_path / "state.db")
    repo.initialize()
    try:
        bad_vid = tmp_path / "corrupt.mp4"
        good_vid = tmp_path / "valid.mkv"
        bad_vid.write_bytes(b"\x00" * (16 * 1024 * 1024))
        good_vid.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * (16 * 1024 * 1024))
        old_ts = time.time() - 120
        os.utime(bad_vid, (old_ts, old_ts))
        os.utime(good_vid, (old_ts - 60, old_ts - 60))

        runtime = SimpleNamespace(repository=repo, playback_sources=None)
        svc = AcousticService(runtime, ffmpeg_path=lambda: "ffmpeg", transcode_dir=lambda: tmp_path / "tc")
        svc.store.update_settings(enabled=True, song_recognize_enabled=False)

        def make_candidates() -> list[LocalEpisodeCandidate]:
            out: list[LocalEpisodeCandidate] = []
            for idx, p in enumerate((bad_vid, good_vid), start=1):
                st = p.stat()
                out.append(LocalEpisodeCandidate(
                    bangumi_id=100,
                    title="Test",
                    episode=float(idx),
                    file_index=idx,
                    episode_kind="tv",
                    path=p,
                    file_key=file_fingerprint_key(p, observed=st),
                    mtime=st.st_mtime,
                    size=st.st_size,
                ))
            return out

        monkeypatch.setattr(svc, "discover_local_episodes", make_candidates)
        scan_calls: list[str] = []

        def fake_scan(*, bangumi_id: int, episode: float, path: Path, **_kw: Any) -> dict[str, Any]:
            scan_calls.append(path.name)
            if path.read_bytes()[:4] == b"\x00\x00\x00\x00":
                raise RuntimeError("moov atom not found")
            fk = file_fingerprint_key(path)
            rec = {
                "file_key": fk,
                "bangumi_id": bangumi_id,
                "episode": episode,
                "path": str(path),
                "duration": 1440.0,
                "segments": [],
                "scanned_at": time.time(),
                "analyzer_version": 5,
                "detector_backend": "vocal_dsp",
                "songs_recognized": True,
            }
            svc.store.save_episode(fk, rec)
            return rec

        monkeypatch.setattr(svc, "scan_episode_file", fake_scan)

        # Cycle 1: corrupt.mp4 fails -> tombstone saved; valid.mkv succeeds; cycle finishes idle!
        st1 = svc.run_background_cycle(threading.Event(), max_episodes_per_cycle=8)
        assert st1["state"] == "idle"
        assert scan_calls == ["corrupt.mp4", "valid.mkv"]
        tomb = svc.store.get_episode(file_fingerprint_key(bad_vid))
        assert tomb is not None and tomb["detector_backend"] == "failed"

        # Cycle 2: corrupt.mp4 is NOT retried endlessly!
        st2 = svc.run_background_cycle(threading.Event(), max_episodes_per_cycle=8)
        assert st2["state"] == "idle"
        assert scan_calls == ["corrupt.mp4", "valid.mkv"]

        # Simulate qBittorrent finishing the download (content + size + mtime change -> new file_key)
        bad_vid.write_bytes(b"\x00\x00\x00\x20ftyp" + b"\x01" * (16 * 1024 * 1024 + 128))
        new_ts = time.time() - 30
        os.utime(bad_vid, (new_ts, new_ts))
        st3 = svc.run_background_cycle(threading.Event(), max_episodes_per_cycle=8)
        assert st3["state"] == "idle"
        assert scan_calls == ["corrupt.mp4", "valid.mkv", "corrupt.mp4"]
    finally:
        repo.engine.dispose()

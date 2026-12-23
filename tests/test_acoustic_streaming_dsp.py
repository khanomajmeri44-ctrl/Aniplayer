"""DSP fallback uses bounded FFT blocks and the original episode-wide statistics."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest
from ab_monitor.acoustic import analyzer
from ab_monitor.acoustic.analyzer import FRAMES_PER_STEP, STFT_HOP, STFT_NFFT, decode_episode_pcm


def _stub(tmp_path: Path, code: str) -> str:
    path = tmp_path / "decode"
    path.write_text(f"#!{sys.executable}\n{code}\n")
    path.chmod(0o755)
    return str(path)


def test_failed_model_does_not_retry_a_whole_waveform_or_reuse_partial_pcm(tmp_path, monkeypatch):
    from ab_monitor.acoustic import metadata_truth, onnx_detector

    movie = tmp_path / "movie.mkv"
    movie.touch()
    pcm = np.random.default_rng(10).normal(size=450000).astype(np.float32)
    fp, _ = analyzer._compute_features(pcm)

    def fail(*args, **kwargs):
        kwargs["on_16k_hop"](np.zeros(120000, np.float32))
        return None

    def forbid(*args, **kwargs):
        pytest.fail("A failed streaming model must not retry the full waveform")

    monkeypatch.setattr(onnx_detector, "onnx_models_available", lambda _: True)
    monkeypatch.setattr(onnx_detector, "stream_onnx_song_probabilities", fail)
    monkeypatch.setattr(onnx_detector, "run_onnx_song_probabilities", forbid)
    monkeypatch.setattr(metadata_truth, "extract_metadata_song_segments", lambda *a, **kw: [])
    monkeypatch.setattr(analyzer, "decode_episode_pcm", lambda *a, **kw: (pcm, len(pcm) / 8000))
    result = analyzer.analyze_episode_audio("ffmpeg", movie)
    assert result.fingerprint_b64 == analyzer.encode_compact_fingerprint(fp)
    assert result.duration == len(pcm) / 8000


@pytest.mark.parametrize("size", [0, 1, 32767, 32768, 33023, 33024, 1048576, 1679012])
def test_arbitrary_partitions_have_identical_fingerprints_and_feature_vectors(size):
    from ab_monitor.acoustic.dsp import StreamingSongFeatures

    rng = np.random.default_rng(921)
    samples = rng.normal(size=size).astype(np.float32)
    samples[:size // 4] = 0
    acc = StreamingSongFeatures()
    cuts = sorted(set(rng.integers(0, size + 1, size=85)))
    for part in np.split(samples, cuts):
        acc.feed(part)
    fp, features = acc.finalize()
    whole, expected = analyzer._compute_features(samples)
    np.testing.assert_array_equal(fp, whole)
    np.testing.assert_array_equal(fp, analyzer._compute_compact_fingerprint(samples))
    assert not features if size < 32768 else features["n_steps"] == (size - STFT_NFFT + STFT_HOP) // (FRAMES_PER_STEP * STFT_HOP)
    assert features.keys() == expected.keys()
    for key, arr in expected.items():
        np.testing.assert_array_equal(features[key], arr, err_msg=key)


def test_large_input_has_bounded_fft_and_correct_vocal_and_flux_seams(monkeypatch):
    rng = np.random.default_rng(3731)
    samples = rng.normal(size=8000 * 185 + 61).astype(np.float32)
    original = np.fft.rfft
    shapes = []

    def record(arr, *args, **kwargs):
        if arr.ndim == 2:
            shapes.append(arr.shape)
        return original(arr, *args, **kwargs)

    monkeypatch.setattr(np.fft, "rfft", record)
    fp, features = analyzer._compute_features(samples)
    assert len(shapes) > 2 and max(n for n, _ in shapes) <= 2048
    step = FRAMES_PER_STEP
    frames = np.lib.stride_tricks.sliding_window_view(samples, STFT_NFFT)[::STFT_HOP][:len(fp) * step]
    spec = np.abs(original(frames * np.hanning(STFT_NFFT).astype(np.float32), axis=1)).astype(np.float32)
    norm = spec / np.maximum(np.linalg.norm(spec, axis=1, keepdims=True), 1e-6)
    flux = np.zeros(len(spec), dtype=np.float32)
    flux[1:] = np.sqrt(np.mean(np.diff(norm, axis=0) ** 2, axis=1))
    flux = flux.reshape(-1, step)
    np.testing.assert_array_equal(features["flux_peak_ratio"], flux.max(axis=1) / np.maximum(flux.mean(axis=1), 1e-4))

    def smooth(x, axis):
        pads = [(0, 0), (0, 0)]
        pads[axis] = (4, 4)
        edge = np.pad(x, pads, mode="edge")
        pads[axis] = (1, 0)
        sums = np.cumsum(np.pad(edge, pads), axis=axis)
        return (sums[9:] - sums[:-9] if axis == 0 else sums[:, 9:] - sums[:, :-9]) / 9.0

    temporal = smooth(np.log1p(spec[:, 15:160] * 100.0), 0)
    salience = np.maximum(0.0, temporal - smooth(temporal, 1))
    peaks = np.partition(salience, -6, axis=1)[:, -6:].mean(axis=1)
    np.testing.assert_array_equal(features["vocal_harm"], peaks.reshape(-1, step).mean(axis=1))


@pytest.mark.parametrize("exit_mode", ["hang", "close-and-hang", "cancel", "callback"])
def test_pcm_abort_during_read_or_final_wait_reaps_decoder(tmp_path, exit_mode, monkeypatch):
    processes = []
    spawn = subprocess.Popen

    def observed(*args, **kwargs):
        child = spawn(*args, **kwargs)
        processes.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", observed)
    stop = threading.Event()
    body = {"close-and-hang": "os.close(1)", "callback": "os.write(1, bytes(8*1024*1024))"}.get(exit_mode, "")
    stub = _stub(tmp_path, f"import os,time\n{body}\ntime.sleep(30)")
    expected = {"cancel": InterruptedError, "callback": ValueError}.get(exit_mode, TimeoutError)

    def fail(_samples):
        raise ValueError("stop collecting")

    start = time.monotonic()
    timer = threading.Timer(0.45, stop.set)
    if exit_mode == "cancel":
        timer.start()
    try:
        with pytest.raises(expected):
            decode_episode_pcm(stub, tmp_path / "test", low_priority=False, on_chunk=fail, stop_event=stop,
                               timeout=8 if expected is not TimeoutError else 0.8)
    finally:
        timer.cancel()
    assert time.monotonic() - start < 4
    child, = processes
    assert child.returncode is not None and child.stdout.closed and child.stderr.closed
    with pytest.raises(ChildProcessError):
        os.waitpid(child.pid, os.WNOHANG)


@pytest.mark.parametrize("bad_output", ["b'x'", "b''", "bytes(9)", "bytes(256)"])
def test_bad_or_incomplete_decodes_are_not_published(tmp_path, bad_output):
    status = 1 if bad_output == "bytes(256)" else 0
    stub = _stub(tmp_path, f"import sys\nsys.stdout.buffer.write({bad_output})\nsys.exit({status})")
    with pytest.raises(RuntimeError):
        decode_episode_pcm(stub, tmp_path / "media", low_priority=False, on_chunk=lambda _: None)


def test_decoder_tolerates_verbose_stderr_and_uneven_writes(tmp_path):
    stub = _stub(tmp_path,
                 "import sys\nsys.stderr.buffer.write(bytes(390000))\n"
                 "for n in [1,3,1000001,15]:\n sys.stdout.buffer.write(bytes(n))\n sys.stdout.buffer.flush()")
    parts = []
    tail, duration = decode_episode_pcm(stub, tmp_path / "test", timeout=5, on_chunk=parts.append)
    assert len(parts) > 1 and sum(map(len, parts)) + len(tail) == 250005
    assert duration == 250005 / 8000
    assert not np.any(np.concatenate([*parts, tail]))


def test_real_decoder_streaming_pcm_matches_direct_compact_analysis(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("requires ffmpeg")
    from ab_monitor.acoustic.dsp import StreamingSongFeatures

    source = tmp_path / "audio.flac"
    subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=523:duration=42.31",
                    "-ac", "2", str(source)], check=True, timeout=20)
    pcm, length = decode_episode_pcm(ffmpeg, source)
    acc = StreamingSongFeatures()
    leftover, streamed = decode_episode_pcm(ffmpeg, source, on_chunk=acc.feed)
    acc.feed(leftover)
    assert 42.30 < length == streamed < 42.32
    fp, features = acc.finalize()
    direct, expected = analyzer._compute_features(pcm)
    np.testing.assert_array_equal(fp, direct)
    for name in features:
        np.testing.assert_array_equal(features[name], expected[name])


def test_bounded_clip_seeks_and_caps_output(tmp_path):
    from ab_monitor.acoustic.ncm_afp import FINGERPRINT_RATE, extract_clip_pcm

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("requires ffmpeg")
    source = tmp_path / "clip.flac"
    subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=333:duration=14",
                    str(source)], check=True, timeout=20)
    full = extract_clip_pcm(ffmpeg, source, 2, 6)
    tail = extract_clip_pcm(ffmpeg, source, 12, 6)
    assert len(full) == pytest.approx(6 * FINGERPRINT_RATE, abs=8)
    assert len(tail) == pytest.approx(2 * FINGERPRINT_RATE, abs=8)
    stub = _stub(tmp_path, "import sys\nsys.stdout.buffer.write(bytes(2*1024*1024))")
    with pytest.raises(RuntimeError, match="exceeds"):
        extract_clip_pcm(stub, source, 1, 6, low_priority=False)


@pytest.mark.parametrize("entry", ["recognize", "boundary"])
def test_cancelled_clip_stops_before_external_match(tmp_path, monkeypatch, entry):
    from ab_monitor.acoustic import ncm_afp, song_boundaries

    event = threading.Event()
    media = tmp_path / "video.mkv"
    media.touch()
    module = ncm_afp if entry == "recognize" else song_boundaries

    def fixture(*args, **kwargs):
        assert kwargs["stop_event"] is event
        event.set()
        return np.zeros(10000, np.float32)

    monkeypatch.setattr(module, "extract_clip_pcm", fixture)
    monkeypatch.setattr(module, "encode_fingerprint", lambda pcm: ("synthetic", 100, 6))
    monkeypatch.setattr(module, "match_netease_fingerprint", lambda *a, **kw: pytest.fail("must stop before upload"))
    with pytest.raises(InterruptedError):
        if entry == "recognize":
            ncm_afp.recognize_interval_song("unused", media, 1, 90, stop_event=event)
        else:
            hit = ncm_afp.RecognizedSong(1, "Vocal", "", "", "", "", song_origin_sec=1.0)
            song_boundaries.refine_song_interval_boundaries("unused", media, 1, 74, 210, hit, stop_event=event)

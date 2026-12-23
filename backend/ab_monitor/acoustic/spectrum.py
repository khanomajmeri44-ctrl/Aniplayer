"""Streaming spectra shared by DSP analysis and the ONNX fingerprint path."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

SAMPLE_RATE = 8000
STFT_NFFT = 512
STFT_HOP = 256  # 31.25 frames/sec
FRAME_RATE = SAMPLE_RATE / STFT_HOP
SUMMARY_HZ = 2  # 0.5 s resolution for compact fingerprints & segmentation
FRAMES_PER_STEP = round(FRAME_RATE / SUMMARY_HZ)  # 16 frames (~0.512 s)
FP_BANDS = 16


def _build_band_edges(n_bins: int, n_bands: int) -> list[tuple[int, int]]:
    """Log-spaced frequency bin edges spanning 60 Hz .. 3800 Hz."""
    import numpy as np
    lo_hz, hi_hz = 60.0, 3800.0
    hz_edges = np.geomspace(lo_hz, hi_hz, n_bands + 1)
    bin_hz = SAMPLE_RATE / STFT_NFFT
    edges: list[tuple[int, int]] = []
    for i in range(n_bands):
        b0 = max(1, round(float(hz_edges[i]) / bin_hz))
        b1 = max(b0 + 1, min(n_bins, round(float(hz_edges[i + 1]) / bin_hz)))
        edges.append((b0, b1))
    return edges


_STEP_SAMPLES = FRAMES_PER_STEP * STFT_HOP
_BLOCK_STEPS = 64
_LOOKAHEAD = STFT_NFFT - STFT_HOP


class SpectrumAccumulator:
    """Process whole fingerprint steps, retaining only one partial step and FFT overlap."""

    def __init__(self, observe: Callable[[Any, Any, Any], None] | None = None) -> None:
        import numpy as np

        self._observe = observe
        self._hann = np.hanning(STFT_NFFT).astype(np.float32)
        self._edges = _build_band_edges(STFT_NFFT // 2 + 1, FP_BANDS)
        self._carry = np.empty(0, dtype=np.float32)
        self._bands: list[Any] = []
        self._db: list[Any] = []
        self.samples = 0

    def feed(self, pcm: Any) -> None:
        import numpy as np

        data = np.asarray(pcm, dtype=np.float32).reshape(-1)
        self.samples += len(data)
        block = _BLOCK_STEPS * _STEP_SAMPLES
        for offset in range(0, len(data), block):
            buf = np.concatenate((self._carry, data[offset:offset + block]))
            steps = (len(buf) - _LOOKAHEAD) // _STEP_SAMPLES
            if steps > 0:
                self._consume(buf, steps)
                self._carry = buf[steps * _STEP_SAMPLES:].copy()
            else:
                self._carry = buf

    def _consume(self, buf: Any, n_steps: int) -> None:
        import numpy as np

        n_frames = n_steps * FRAMES_PER_STEP
        frames = np.lib.stride_tricks.sliding_window_view(buf, STFT_NFFT)[::STFT_HOP][:n_frames]
        rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
        spec = np.abs(np.fft.rfft(frames * self._hann, axis=1)).astype(np.float32)
        power = spec * spec + 1e-12
        bands = np.empty((n_frames, FP_BANDS), dtype=np.float32)
        for idx, (b0, b1) in enumerate(self._edges):
            bands[:, idx] = np.log1p(np.mean(power[:, b0:b1], axis=1) * 1e4)
        db = 20.0 * np.log10(np.maximum(rms, 1e-6))
        self._bands.append(bands.reshape(n_steps, FRAMES_PER_STEP, FP_BANDS).mean(axis=1))
        self._db.append(db.reshape(n_steps, FRAMES_PER_STEP).mean(axis=1))
        if self._observe is not None:
            self._observe(spec, power, db)

    def summary(self, *, min_samples: int = STFT_NFFT * FRAMES_PER_STEP * 4) -> tuple[Any, Any, float]:
        import numpy as np

        if not self._bands or self.samples < min_samples:
            return np.zeros((0, FP_BANDS), dtype=np.int8), np.empty(0, dtype=np.float32), -24.0
        band_steps = np.concatenate(self._bands)
        rms_db_steps = np.concatenate(self._db)
        if len(band_steps) < 4:
            return np.zeros((0, FP_BANDS), dtype=np.int8), np.empty(0, dtype=np.float32), -24.0
        # Reference foreground loudness: 75th percentile of active frames (> -48 dB).
        active_mask = rms_db_steps > -48.0
        ref_db = float(np.percentile(rms_db_steps[active_mask], 75)) if np.any(active_mask) else -24.0

        # Zero-mean unit-norm per time step so volume differences across episodes cancel out,
        # while silent / near-silent room-tone steps stay exact zero vectors so cross-episode
        # diagonal correlation can never bleed into pre-OP/post-ED silence.
        band_centered = band_steps - band_steps.mean(axis=1, keepdims=True)
        band_norm = band_centered / np.maximum(np.linalg.norm(band_centered, axis=1, keepdims=True), 1e-6)
        silence_floor_db = max(-52.0, ref_db - 24.0)
        band_norm[rms_db_steps < silence_floor_db] = 0.0
        fp_int8 = np.clip(np.round(band_norm * 120.0), -127, 127).astype(np.int8)

        return fp_int8, rms_db_steps, ref_db

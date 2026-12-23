"""Bounded spectral work for the non-model song detector."""
from __future__ import annotations

from typing import Any

from .spectrum import FRAME_RATE, FRAMES_PER_STEP, SpectrumAccumulator


class _HarmonicPeaks:
    """Compute centered nine-frame harmonic contrast without padding at block seams."""

    def __init__(self) -> None:
        import numpy as np

        self._prefix = np.zeros((1, 145), dtype=np.float32)
        self._last: Any = None
        self._peaks: list[Any] = []

    def _window(self, block: Any) -> tuple[Any, Any]:
        import numpy as np

        # Start the new running sum at the previous total, not zero. Computing
        # independent sums per block changes float32 rounding later in a song.
        new = np.cumsum(np.concatenate((self._prefix[-1:], block)), axis=0)
        sums = np.concatenate((self._prefix[:-1], new))
        harm_t = (sums[9:] - sums[:-9]) / 9.0
        # Local frequency contrast (sharp pitch peaks vs smooth broadband background / strings pad).
        k_f = 9
        pad_f = k_f // 2
        h_pad = np.pad(harm_t, ((0, 0), (pad_f, pad_f)), mode="edge")
        cs_f = np.cumsum(np.pad(h_pad, ((0, 0), (1, 0)), mode="constant"), axis=1)
        local_bg = (cs_f[:, k_f:] - cs_f[:, :-k_f]) / float(k_f)
        harmonic_salience = np.maximum(0.0, harm_t - local_bg)
        # Top-6 harmonic comb peaks per frame capture vocal fundamental + overtones.
        top_peaks = np.partition(harmonic_salience, -6, axis=1)[:, -6:].mean(axis=1)
        return sums[-9:].copy(), top_peaks

    def feed(self, block: Any) -> None:
        import numpy as np

        if self._last is None:
            block = np.pad(block, ((4, 0), (0, 0)), mode="edge")
        self._last = block[-1:].copy()
        self._prefix, peaks = self._window(block)
        self._peaks.append(peaks)

    def finalize(self) -> Any:
        import numpy as np

        _, tail = self._window(np.repeat(self._last, 4, axis=0))
        return np.concatenate([*self._peaks, tail]).reshape(-1, FRAMES_PER_STEP).mean(axis=1)


class StreamingSongFeatures:
    """Keep per-frame scalars for final loudness, modulation and beat windows."""

    def __init__(self) -> None:
        self._spectrum = SpectrumAccumulator(self._observe)
        self._harmonics = _HarmonicPeaks()
        self._last_norm: Any = None
        self._parts: dict[str, list[Any]] = {}

    def feed(self, pcm: Any) -> None:
        self._spectrum.feed(pcm)

    def _observe(self, spec: Any, power: Any, db: Any) -> None:
        import numpy as np

        # 15.625 Hz/bin. Separate sustained accompaniment, speech and noisy transients.
        average = np.mean(power[:, 4:244], axis=1)
        total = np.maximum(average, 1e-12)
        geometric = np.exp(np.mean(np.log(power[:, 4:244]), axis=1))
        flatness = np.clip(geometric / total, 0.0, 1.0)
        bass = np.mean(power[:, 4:17], axis=1)
        norm = spec / np.maximum(np.linalg.norm(spec, axis=1, keepdims=True), 1e-6)
        prior = self._last_norm if self._last_norm is not None else norm[:1]
        flux = np.sqrt(np.mean(np.diff(norm, axis=0, prepend=prior) ** 2, axis=1))
        self._last_norm = norm[-1:].copy()
        self._harmonics.feed(np.log1p(spec[:, 15:160] * 100.0))
        for key, value in {
            "db": db,
            "bass": bass,
            "env": np.log1p(np.mean(power[:, 22:154], axis=1) * 1e4),
            "flux": flux,
            "tonality": 1.0 - flatness,
            "bass_ratio": bass / total,
            "high_ratio": np.mean(power[:, 154:244], axis=1) / total,
            "vocal_ratio": np.mean(power[:, 15:180], axis=1) / total,
        }.items():
            self._parts.setdefault(key, []).append(value)

    def finalize(self) -> tuple[Any, dict[str, Any]]:
        import numpy as np

        fp, db, reference = self._spectrum.summary()
        if not len(fp):
            return fp, {}

        def join(key: str) -> Any:
            return np.concatenate(self._parts[key])

        def per_step(values: Any) -> Any:
            return values.reshape(-1, FRAMES_PER_STEP).mean(axis=1)

        features = {key: per_step(join(key)) for key in ("tonality", "bass_ratio", "high_ratio", "vocal_ratio")}
        flux = join("flux").reshape(-1, FRAMES_PER_STEP)
        features.update({
            "n_steps": len(fp),
            "step_sec": float(FRAMES_PER_STEP) / FRAME_RATE,
            "rel_db": db - reference,
            "fill_ratio": per_step((join("db") > reference - 14.0).astype(np.float32)),
            "vocal_harm": self._harmonics.finalize(),
            "flux_peak_ratio": flux.max(axis=1) / np.maximum(flux.mean(axis=1), 1e-4),
            "syllabic_mod": _syllabic(join("env")),
            "beat": _beat(join("bass")),
        })
        return fp, features


def _syllabic(v_env: Any) -> Any:
    import numpy as np

    trim = len(v_env)
    n_steps = trim // FRAMES_PER_STEP
    # Compute 2-second (64-frame) sliding modulation spectrum at 2 Hz step.
    mod_win = 64
    mod_steps = np.zeros(n_steps, dtype=np.float32)
    if trim >= mod_win:
        # FFT bins for 64 frames at 31.25 Hz -> 0.488 Hz/bin -> bins 5..15 cover ~2.4..7.3 Hz.
        for s_idx in range(n_steps):
            center = s_idx * FRAMES_PER_STEP + FRAMES_PER_STEP // 2
            lo = max(0, min(trim - mod_win, center - mod_win // 2))
            seg = v_env[lo : lo + mod_win]
            seg = seg - float(np.mean(seg))
            m_spec = np.abs(np.fft.rfft(seg))
            tot_m = float(np.sum(m_spec[1:])) + 1e-6
            syllabic = float(np.sum(m_spec[5:16]))
            # Scale by envelope dynamic contrast so silence/flat noise doesn't score high.
            env_std = float(np.std(seg))
            mod_steps[s_idx] = (syllabic / tot_m) * min(1.0, env_std / 0.35)
    return mod_steps


def _beat(bass_e: Any) -> Any:
    import numpy as np

    trim = len(bass_e)
    n_steps = trim // FRAMES_PER_STEP
    # (3d) Beat/rhythm periodicity across 4-second windows (60..200 BPM = 1.0..3.33 Hz).
    beat_steps = np.zeros(n_steps, dtype=np.float32)
    onset_env = np.maximum(0.0, np.diff(np.log1p(bass_e[:trim] * 1e4), prepend=0.0))
    beat_win = 128
    if trim >= beat_win:
        # 128 frames at 31.25 Hz -> 0.244 Hz/bin -> bins 4..14 cover ~1.0..3.4 Hz (60..205 BPM).
        for s_idx in range(n_steps):
            center = s_idx * FRAMES_PER_STEP + FRAMES_PER_STEP // 2
            lo = max(0, min(trim - beat_win, center - beat_win // 2))
            seg = onset_env[lo : lo + beat_win]
            seg = seg - float(np.mean(seg))
            b_spec = np.abs(np.fft.rfft(seg))
            tot_b = float(np.sum(b_spec[1:])) + 1e-6
            peak_b = float(np.max(b_spec[4:15]))
            beat_steps[s_idx] = min(1.0, (peak_b / tot_b) * 8.0)
    return beat_steps

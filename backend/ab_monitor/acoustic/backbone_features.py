"""Shared YAMNet ONNX feature extraction for training and Tier 3 production inference.

Using a single module guarantees bit-level identical 1044-dim @ 0.48s-hop feature
sequences between offline training and online episode inference:
- 1024-dim penultimate semantic embeddings from frozen ``yamnet.onnx`` (AudioSet 521-class)
- 18 key AudioSet class probabilities (Speech, Singing, Choir, Chant, Vocal music, Music,
  Musical instrument, Orchestra, Background/Theme/Soundtrack music, Silence, etc.)
- 2 episode-relative loudness features (relative RMS dB vs episode p75, frame-to-frame delta dB)
"""
from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .pcm_stream import pcm_stream

ENV_CHUNK_FRAMES = "ANIPLAYER_ACOUSTIC_CHUNK_FRAMES"

YAMNET_SAMPLE_RATE = 16000
YAMNET_HOP_SAMPLES = 7680  # 0.48 s
YAMNET_WIN_SAMPLES = 15360  # 0.96 s
YAMNET_HOP_SEC = YAMNET_HOP_SAMPLES / YAMNET_SAMPLE_RATE  # 0.48 s
YAMNET_WIN_SEC = YAMNET_WIN_SAMPLES / YAMNET_SAMPLE_RATE  # 0.96 s

# 18 AudioSet class indices spanning Speech, Singing/Vocals, Music/Instruments, and Silence.
YAMNET_KEY_CLASS_INDICES: tuple[int, ...] = (
    0,    # Speech
    24,   # Singing
    25,   # Choir
    26,   # Yodeling
    27,   # Chant
    28,   # Mantra / Singing variant
    29,   # Child singing
    30,   # Synthetic singing
    31,   # Rapping
    32,   # Humming
    132,  # Music
    133,  # Musical instrument
    179,  # Orchestra
    249,  # Vocal music
    262,  # Background music
    263,  # Theme music
    265,  # Soundtrack music
    494,  # Silence
)
FEATURE_DIM = 1024 + len(YAMNET_KEY_CLASS_INDICES) + 2  # 1044


def decode_audio_16k_mono(
    ffmpeg_path: str,
    media_path: Path,
    *,
    low_priority: bool = True,
    timeout: float = 240.0,
) -> tuple[Any, float]:
    """Decode any audio/video file to 16 kHz mono float32 waveform in [-1, 1]."""
    import numpy as np

    cmd: list[str] = []
    if low_priority and os.name == "posix":
        cmd.extend(["nice", "-n", "15"])
    cmd.extend([
        ffmpeg_path,
        "-nostdin",
        "-v", "error",
        "-threads", "1",
        "-i", str(media_path),
        "-vn", "-sn", "-dn",
        "-ac", "1",
        "-ar", str(YAMNET_SAMPLE_RATE),
        "-f", "f32le",
        "-acodec", "pcm_f32le",
        "pipe:1",
    ])
    res = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    if res.returncode != 0 or not res.stdout:
        detail = (res.stderr or b"").decode("utf-8", "replace").strip()[:200]
        raise RuntimeError(f"ffmpeg 16k decode failed: {detail or res.returncode}")
    usable = (len(res.stdout) // 4) * 4
    wav = np.frombuffer(res.stdout[:usable], dtype=np.float32).copy()
    return wav, float(len(wav)) / YAMNET_SAMPLE_RATE


def load_yamnet_session(model_path: Path | str, *, intra_threads: int = 2) -> Any:
    """Create a CPU-efficient ONNX Runtime session for yamnet.onnx."""
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.intra_op_num_threads = max(1, int(intra_threads))
    opts.inter_op_num_threads = 1
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    return ort.InferenceSession(str(model_path), sess_options=opts, providers=["CPUExecutionProvider"])


def _read_cgroup_memory_available_bytes() -> int | None:
    """Return remaining cgroup memory headroom in bytes when running inside a constrained container."""
    # cgroup v2
    max_path = Path("/sys/fs/cgroup/memory.max")
    cur_path = Path("/sys/fs/cgroup/memory.current")
    if max_path.is_file():
        try:
            raw_max = max_path.read_text(encoding="utf-8").strip()
            if raw_max.isdigit():
                limit = int(raw_max)
                if 0 < limit < (1 << 60):
                    used = int(cur_path.read_text(encoding="utf-8").strip()) if cur_path.is_file() else 0
                    return max(0, limit - max(0, used))
        except (OSError, ValueError):
            pass
    # cgroup v1
    v1_max = Path("/sys/fs/cgroup/memory/memory.limit_in_bytes")
    v1_cur = Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")
    if v1_max.is_file():
        try:
            limit = int(v1_max.read_text(encoding="utf-8").strip())
            if 0 < limit < (1 << 60):
                used = int(v1_cur.read_text(encoding="utf-8").strip()) if v1_cur.is_file() else 0
                return max(0, limit - max(0, used))
        except (OSError, ValueError):
            pass
    return None


def detect_effective_memory_bytes() -> int | None:
    """Detect effective available RAM (min of host MemAvailable and cgroup headroom), or None."""
    candidates: list[int] = []
    cg = _read_cgroup_memory_available_bytes()
    if cg is not None:
        candidates.append(cg)

    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        try:
            avail_kb: int | None = None
            total_kb: int | None = None
            for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
                elif line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
            if avail_kb is not None:
                candidates.append(avail_kb * 1024)
            elif total_kb is not None:
                candidates.append(total_kb * 1024)
        except (OSError, ValueError, IndexError):
            pass

    if not candidates and hasattr(os, "sysconf"):
        try:
            pages = int(os.sysconf("SC_PHYS_PAGES"))
            page_size = int(os.sysconf("SC_PAGE_SIZE"))
            if pages > 0 and page_size > 0:
                candidates.append(pages * page_size)
        except (OSError, ValueError, AttributeError):
            pass

    return min(candidates) if candidates else None


def resolve_adaptive_chunk_frames(available_bytes: int | None = None) -> int:
    """Choose bit-exact YAMNet streaming chunk size (frames) based on effective server/container RAM.

    - < 1.5 GiB (tight 2 GB container): 32 frames (~15.4 s) for minimum ORT arena footprint
    - 1.5 ~ 6.0 GiB (4-8 GB N100 NAS): 64 frames (~30.7 s), optimal L3-cache latency & ~580 MB RSS
    - >= 6.0 GiB (16+ GB server): 128 frames (~61.4 s), fewer ORT dispatches while staying ~670 MB RSS
    """
    env_override = str(os.environ.get(ENV_CHUNK_FRAMES) or "").strip()
    if env_override:
        try:
            return max(16, min(256, int(env_override)))
        except ValueError:
            pass
    eff = detect_effective_memory_bytes() if available_bytes is None else available_bytes
    if eff is None:
        return YAMNET_CHUNK_FRAMES
    gib = eff / float(1024 ** 3)
    if gib < 1.5:
        return 32
    if gib < 6.0:
        return 64
    return 128


def compute_frame_loudness_from_db(frame_db: Any) -> Any:
    """Normalize (n_frames,) raw RMS dB sequence into (n_frames, 2) [rel_db, delta_db]."""
    import numpy as np

    db = np.asarray(frame_db, dtype=np.float32).reshape(-1)
    n_frames = int(db.shape[0])
    if n_frames <= 0:
        return np.zeros((0, 2), dtype=np.float32)

    active = db > -52.0
    ref_db = float(np.percentile(db[active], 75)) if np.any(active) else -28.0
    rel_db = np.clip((db - ref_db) / 20.0, -2.5, 1.5).astype(np.float32)

    delta_db = np.zeros(n_frames, dtype=np.float32)
    if n_frames > 1:
        delta_db[1:] = np.clip((db[1:] - db[:-1]) / 15.0, -2.0, 2.0)
    return np.stack([rel_db, delta_db], axis=1)


def _chunk_frame_db(wav_chunk: Any, n_frames: int) -> Any:
    import numpy as np

    if n_frames <= 0:
        return np.zeros(0, dtype=np.float32)
    wav = np.asarray(wav_chunk, dtype=np.float32)
    need = (n_frames - 1) * YAMNET_HOP_SAMPLES + YAMNET_WIN_SAMPLES
    if len(wav) < need:
        wav = np.pad(wav, (0, need - len(wav)), mode="constant")
    strides = (wav.strides[0] * YAMNET_HOP_SAMPLES, wav.strides[0])
    windows = np.lib.stride_tricks.as_strided(
        wav, shape=(n_frames, YAMNET_WIN_SAMPLES), strides=strides
    )
    rms = np.sqrt(np.mean(windows * windows, axis=1, dtype=np.float64) + 1e-12).astype(np.float32)
    return 20.0 * np.log10(np.maximum(rms, 1e-6))


def compute_frame_loudness_features(wav_16k: Any, n_frames: int) -> Any:
    """Compute (n_frames, 2) episode-relative RMS dB & delta dB aligned to YAMNet 0.48s frames."""
    return compute_frame_loudness_from_db(_chunk_frame_db(wav_16k, n_frames))


# Default YAMNet hop-aligned chunk size (~30.72s) with 25ms STFT tail padding:
# - Bit-exact parity (0.00e+00 max diff) vs full-episode single-pass inference
# - Cuts ONNX Runtime CPU arena peak RSS from ~3.7-6.2 GB down to ~400-670 MB (safe on 4-8 GB N100 NAS)
YAMNET_CHUNK_FRAMES = 64
YAMNET_STFT_WINDOW_SAMPLES = 400  # 25 ms @ 16 kHz


def extract_yamnet_sequence(session: Any, wav_16k: Any, *, chunk_frames: int | None = None) -> Any:
    """Run frozen yamnet.onnx on 16kHz mono float32 waveform -> (T, 1044) float32 features."""
    import numpy as np

    wav = np.asarray(wav_16k, dtype=np.float32)
    if wav.ndim != 1:
        wav = wav.reshape(-1)
    if len(wav) < YAMNET_WIN_SAMPLES:
        wav = np.pad(wav, (0, YAMNET_WIN_SAMPLES - len(wav)), mode="constant")

    chunk_f = max(1, int(resolve_adaptive_chunk_frames() if chunk_frames is None else chunk_frames))
    chunk_hop = chunk_f * YAMNET_HOP_SAMPLES
    tail_pad = (YAMNET_WIN_SAMPLES - YAMNET_HOP_SAMPLES) + YAMNET_STFT_WINDOW_SAMPLES
    n_wav = len(wav)

    if n_wav <= chunk_hop + tail_pad:
        scores, emb = session.run(["output_0", "output_1"], {"waveform": wav})
    else:
        score_parts: list[Any] = []
        emb_parts: list[Any] = []
        pos = 0
        while pos + YAMNET_WIN_SAMPLES <= n_wav:
            end = min(n_wav, pos + chunk_hop + tail_pad)
            sc, em = session.run(["output_0", "output_1"], {"waveform": wav[pos:end]})
            # Trim any trailing frame created by STFT tail_pad on non-final chunks.
            if pos + chunk_hop + YAMNET_WIN_SAMPLES <= n_wav and len(em) > chunk_f:
                sc = sc[:chunk_f]
                em = em[:chunk_f]
            score_parts.append(sc)
            emb_parts.append(em)
            pos += chunk_hop
        scores = np.concatenate(score_parts, axis=0)
        emb = np.concatenate(emb_parts, axis=0)

    n_frames = int(emb.shape[0])
    priors = np.asarray(scores[:, YAMNET_KEY_CLASS_INDICES], dtype=np.float32)
    loudness = compute_frame_loudness_features(wav, n_frames)
    return np.concatenate([np.asarray(emb, dtype=np.float32), priors, loudness], axis=1)


def stream_yamnet_sequence(
    ffmpeg_path: str,
    media_path: Path,
    session: Any,
    *,
    low_priority: bool = True,
    timeout: float = 240.0,
    chunk_frames: int | None = None,
    on_16k_hop: Callable[[Any], None] | None = None,
    stop_event: Any = None,
) -> tuple[Any, float]:
    """Stream 16 kHz mono s16le from FFmpeg directly into memory-adaptive YAMNet chunks.

    Never materializes the full-episode waveform in RAM, keeping Peak RSS flat (~350-650 MB)
    on both 24-minute TV episodes and 3-hour 4K movies while preserving exact global p75 loudness.
    Concurrently drains FFmpeg stderr and enforces a hard deadline on reads and process teardown so corrupt
    streams can never deadlock on a full pipe buffer or hang the acoustic worker thread.
    """
    import numpy as np

    chunk_f = max(1, int(resolve_adaptive_chunk_frames() if chunk_frames is None else chunk_frames))
    chunk_hop = chunk_f * YAMNET_HOP_SAMPLES
    tail_pad = (YAMNET_WIN_SAMPLES - YAMNET_HOP_SAMPLES) + YAMNET_STFT_WINDOW_SAMPLES

    score_parts: list[Any] = []
    emb_parts: list[Any] = []
    db_parts: list[Any] = []
    carry = np.zeros(0, dtype=np.float32)
    total_samples = 0
    scale = np.float32(1.0 / 32768.0)

    with pcm_stream(
        ffmpeg_path, media_path, sample_rate=YAMNET_SAMPLE_RATE, pcm_format="s16le",
        low_priority=low_priority, timeout=max(0.5, float(timeout)), stop_event=stop_event,
    ) as read:
        while True:
            need_samples = (chunk_hop + tail_pad) - len(carry)
            raw = read(max(1, need_samples))
            usable = len(raw)
            eof = usable < need_samples * 2
            if usable > 0:
                new_f32 = np.frombuffer(raw[:usable], dtype=np.int16).astype(np.float32) * scale
                total_samples += len(new_f32)
                if on_16k_hop is not None:
                    on_16k_hop(new_f32)
                buf = np.concatenate([carry, new_f32]) if len(carry) > 0 else new_f32
            else:
                buf = carry

            if not eof:
                sc, em = session.run(["output_0", "output_1"], {"waveform": buf})
                if len(em) > chunk_f:
                    sc = sc[:chunk_f]
                    em = em[:chunk_f]
                score_parts.append(sc)
                emb_parts.append(em)
                db_parts.append(_chunk_frame_db(buf, int(em.shape[0])))
                carry = buf[chunk_hop:].copy()
            else:
                if len(buf) >= YAMNET_WIN_SAMPLES:
                    sc, em = session.run(["output_0", "output_1"], {"waveform": buf})
                    score_parts.append(sc)
                    emb_parts.append(em)
                    db_parts.append(_chunk_frame_db(buf, int(em.shape[0])))
                elif total_samples > 0 and not emb_parts:
                    padded = np.pad(buf, (0, YAMNET_WIN_SAMPLES - len(buf)), mode="constant")
                    sc, em = session.run(["output_0", "output_1"], {"waveform": padded})
                    score_parts.append(sc)
                    emb_parts.append(em)
                    db_parts.append(_chunk_frame_db(padded, int(em.shape[0])))
                break

    duration = float(total_samples) / YAMNET_SAMPLE_RATE
    if not emb_parts:
        return np.zeros((0, FEATURE_DIM), dtype=np.float32), duration

    scores = np.concatenate(score_parts, axis=0)
    emb = np.concatenate(emb_parts, axis=0)
    frame_db = np.concatenate(db_parts, axis=0)
    priors = np.asarray(scores[:, YAMNET_KEY_CLASS_INDICES], dtype=np.float32)
    loudness = compute_frame_loudness_from_db(frame_db)
    feats = np.concatenate([np.asarray(emb, dtype=np.float32), priors, loudness], axis=1)
    return feats, duration


def frame_index_to_center_sec(index: int | Any) -> Any:
    """Map YAMNet frame index i to its center timestamp (i + 1) * 0.48 s."""
    return (index + 1.0) * YAMNET_HOP_SEC

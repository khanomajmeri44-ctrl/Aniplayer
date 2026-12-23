"""Pure-Python + NumPy NetEase Cloud Music audio fingerprint (NCM-AFP) matcher.

Ported from XiaoMengXinX/NeteaseCloudMusic-Audio-Recognize-Reverse (afp.wasm reverse):
- 8 kHz mono float32 PCM -> 2048-pt Hamming STFT (hop=160) -> 999-bin log-magnitude
  local maxima + neighborhood contrast + rival-max NMS -> zlib + AES-128-ECB payload.
- Submitted directly to https://interface.music.163.com/api/music/audio/match with
  NetEase's required duration bucket ({2, 3, 4, 6, 9, 12, 15}).
"""
from __future__ import annotations

import base64
import json
import logging
import re
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .pcm_stream import pcm_stream

LOG = logging.getLogger("ab_monitor.acoustic.ncm_afp")

FFT_LEN = 2048
HOP_LEN = 160
FREQ_LO_BIN = 25
FREQ_HI_BIN = 1024
BAND_BINS = FREQ_HI_BIN - FREQ_LO_BIN  # 999
NMS_FREQ_RAD = 30
NMS_TIME_RAD = 8
FILTER_FREQ = 10
FILTER_TIME = 5
VER_STR = b"hyai_1.2.0_client_1.0.0"
_NCM_FP_KEY_HEX = "34423937323231463237463032393037"  # public afp.wasm protocol key
FINGERPRINT_RATE = 8000
VALID_NETEASE_DURATIONS = (2, 3, 4, 6, 9, 12, 15)
NETEASE_MATCH_URL = "https://interface.music.163.com/api/music/audio/match"
NETEASE_LYRIC_URL = "https://music.163.com/api/song/lyric"

_INSTRUMENTAL_TITLE_RE = re.compile(
    r"(?:off\s*vocal|instrumental|(?<![a-z])inst\.?(?![a-z])|karaoke|カラオケ|纯音乐|純音楽|(?<![a-z])bgm(?![a-z]))",
    re.IGNORECASE,
)
_OST_ALBUM_RE = re.compile(
    r"(?:劇伴|剧伴|オリジナル[・･\s]*サウンドトラック|original\s*soundtrack|サウンドトラック|音楽集|音乐集|soundtrack|(?<![a-z])ost(?![a-z])|(?<![a-z])bgm(?![a-z]))",
    re.IGNORECASE,
)
_VOCAL_TRACK_RE = re.compile(
    r"(?:tv\s*size|tvサイズ|full\s*ver|オープニング|エンディング|主題歌|主题曲|挿入歌|插入曲|ボーカル|vocal|(?<![a-z])op(?:\d|\b)|(?<![a-z])ed(?:\d|\b)|feat\.|メドレー|song\s*collection)",
    re.IGNORECASE,
)
_LRC_TIMESTAMP_RE = re.compile(r"\[[^\]]*\]")
_LRC_TIME_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_LRC_RUBY_RE = re.compile(r"(?<=[\u3040-\u30ff\u3400-\u9fff])[（(]([ぁ-んァ-ヶー・]{1,12})[）)]")
_LRC_PURE_MUSIC_RE = re.compile(r"(?:纯音乐|純音楽|请欣赏|instrumental|no\s*lyrics?)", re.IGNORECASE)
_LRC_CREDIT_LINE_RE = re.compile(
    r"^(?:(?:作词|作詞|作曲|编曲|編曲|演唱|歌|唄|詞|曲|词|制作人|製作人|监制|監製|混音|录音|錄音|吉他|贝斯|鼓|弦乐|和声|合声|vocal|lyrics?|music|arranged?|composed?|singer|artist|by)\s*[:：]|~+\s*end\s*~+$)",
    re.IGNORECASE,
)
_SONG_OP_HINT_RE = re.compile(
    r"(?:オープニング(?:テーマ|主題歌|曲)?|opening\s*(?:theme|song)|片头曲|片頭曲|\bop\d*\s*(?:テーマ|theme))",
    re.IGNORECASE,
)
_SONG_ED_HINT_RE = re.compile(
    r"(?:エンディング(?:テーマ|主題歌|曲)?|ending\s*(?:theme|song)|片尾曲|片尾|\bed\d*\s*(?:テーマ|theme))",
    re.IGNORECASE,
)
_LYRIC_CHECK_CACHE: dict[int, bool] = {}
_LYRIC_TEXT_CACHE: dict[int, str] = {}
_LYRIC_LRC_CACHE: dict[int, list[dict[str, Any]]] = {}
_MAX_LYRIC_REF_CHARS = 1600
_MAX_LYRIC_LRC_LINES = 160


def get_cached_netease_song_lyrics(song_id: int) -> str:
    """Return cached clean lyrics text fetched during check_netease_song_has_lyrics, or ''."""
    return _LYRIC_TEXT_CACHE.get(int(song_id or 0), "")


def get_cached_netease_song_lrc(song_id: int) -> list[dict[str, Any]]:
    """Return cached timestamped LRC lines [{'t': sec, 'text': str}, ...] fetched for song_id."""
    cached = _LYRIC_LRC_CACHE.get(int(song_id or 0))
    return [dict(item) for item in cached] if cached else []


def strip_lyric_ruby(text: str) -> str:
    """Strip inline Japanese furigana annotations like '遠(とお)い空(そら)に' -> '遠い空に'."""
    cleaned = _LRC_RUBY_RE.sub("", str(text or ""))
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_lrc_lines(raw_lyric: str) -> list[dict[str, Any]]:
    """Parse standard LRC timestamps into sorted, credit-free, ruby-stripped [{'t': sec, 'text': str}] entries."""
    if not raw_lyric or not raw_lyric.strip():
        return []
    entries: list[tuple[float, str]] = []
    for raw_line in str(raw_lyric).splitlines():
        tags = list(_LRC_TIME_TAG_RE.finditer(raw_line))
        if not tags:
            continue
        body = _LRC_TIMESTAMP_RE.sub("", raw_line).strip()
        if not body:
            continue
        if _LRC_PURE_MUSIC_RE.search(body) or _LRC_CREDIT_LINE_RE.search(body):
            continue
        if ":" in body[:6] or "：" in body[:6]:
            continue
        body = strip_lyric_ruby(body)
        if not body or _LRC_CREDIT_LINE_RE.search(body):
            continue
        for match in tags:
            mins = int(match.group(1))
            secs = int(match.group(2))
            frac_raw = match.group(3) or "0"
            if len(frac_raw) == 1:
                frac = int(frac_raw) / 10.0
            elif len(frac_raw) == 2:
                frac = int(frac_raw) / 100.0
            else:
                frac = int(frac_raw[:3]) / 1000.0
            ts = round(mins * 60.0 + secs + frac, 3)
            entries.append((ts, body))
    entries.sort(key=lambda item: item[0])
    deduped: list[dict[str, Any]] = []
    for ts, text in entries:
        if deduped and abs(ts - float(deduped[-1]["t"])) < 0.05 and deduped[-1]["text"] == text:
            continue
        deduped.append({"t": ts, "text": text})
        if len(deduped) >= _MAX_LYRIC_LRC_LINES:
            break
    return deduped


class NcmTransientError(RuntimeError):
    """Raised when NetEase NCM-AFP requests fail transiently (network/HTTP/risk-control)."""


@dataclass(frozen=True)
class RecognizedSong:
    song_id: int
    title: str
    artists: str
    album: str
    cover_url: str
    netease_url: str
    start_offset_ms: int = 0
    matched_at: float = 0.0
    duration_ms: int = 0
    song_origin_sec: float | None = None

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "song_id": self.song_id,
            "title": self.title,
            "artists": self.artists,
            "album": self.album,
            "cover_url": self.cover_url,
            "netease_url": self.netease_url,
            "start_offset_ms": self.start_offset_ms,
            "matched_at": self.matched_at,
        }
        if self.duration_ms > 0:
            payload["duration_ms"] = int(self.duration_ms)
        if self.song_origin_sec is not None:
            payload["song_origin_sec"] = round(float(self.song_origin_sec), 3)
        return payload


def snap_netease_duration(seconds: float) -> int:
    """Snap clip duration to the nearest valid NetEase audio/match bucket."""
    best = 6
    best_diff = float("inf")
    for bucket in VALID_NETEASE_DURATIONS:
        diff = abs(float(seconds) - bucket)
        if diff < best_diff:
            best_diff = diff
            best = bucket
    return best


def _load_numpy() -> Any:
    import numpy as np

    return np


def extract_peaks_numpy(pcm: Any) -> list[tuple[int, int, float]]:
    """Extract NCM-AFP spectral peaks from 8 kHz mono float32 PCM."""
    np = _load_numpy()
    arr = np.asarray(pcm, dtype=np.float32)
    n = int(arr.shape[0])
    if n < FFT_LEN:
        raise ValueError("audio clip too short for NCM-AFP")
    frames = 1 + (n - FFT_LEN) // HOP_LEN
    hamming = (
        0.54 - 0.46 * np.cos(2.0 * np.pi * np.arange(FFT_LEN, dtype=np.float64) / (FFT_LEN - 1))
    ).astype(np.float32)
    strides = (arr.strides[0] * HOP_LEN, arr.strides[0])
    win_frames = np.lib.stride_tricks.as_strided(arr, shape=(frames, FFT_LEN), strides=strides) * hamming
    fft_out = np.fft.rfft(win_frames, n=FFT_LEN, axis=1)
    power = (fft_out.real.astype(np.float32) ** 2 + fft_out.imag.astype(np.float32) ** 2)[:, FREQ_LO_BIN:FREQ_HI_BIN]
    mag = np.sqrt(power.astype(np.float64)).astype(np.float32).T
    eps = np.float32(1.119209287026024e-06)
    mat = np.log(np.maximum(mag, eps)).astype(np.float32)
    mean = np.float32(np.mean(mat, dtype=np.float64))
    mat = (mat - mean).astype(np.float32)

    padded = np.pad(mat, ((1, 1), (1, 1)), mode="constant", constant_values=-np.inf)
    max3 = np.maximum.reduce([
        padded[0:BAND_BINS, 0:frames],
        padded[0:BAND_BINS, 1 : frames + 1],
        padded[0:BAND_BINS, 2 : frames + 2],
        padded[1 : BAND_BINS + 1, 0:frames],
        padded[1 : BAND_BINS + 1, 1 : frames + 1],
        padded[1 : BAND_BINS + 1, 2 : frames + 2],
        padded[2 : BAND_BINS + 2, 0:frames],
        padded[2 : BAND_BINS + 2, 1 : frames + 1],
        padded[2 : BAND_BINS + 2, 2 : frames + 2],
    ])
    is_max3 = (mat >= max3) & (mat > 0)

    sat = np.zeros((BAND_BINS + 1, frames + 1), dtype=np.float64)
    sat[1:, 1:] = np.cumsum(np.cumsum(mat.astype(np.float64), axis=0), axis=1)

    cand_b, cand_f = np.nonzero(is_max3)
    filtered: list[tuple[int, int, float]] = []
    last_b = -1
    last_f = -99
    for b_np, f_np in zip(cand_b, cand_f, strict=True):
        b = int(b_np)
        f = int(f_np)
        if b == last_b and f == last_f + 1:
            continue
        last_b, last_f = b, f
        c = float(mat[b, f])
        b0, b1 = max(0, b - FILTER_FREQ), min(BAND_BINS, b + FILTER_FREQ + 1)
        f0, f1 = max(0, f - FILTER_TIME), min(frames, f + FILTER_TIME + 1)
        area = (b1 - b0) * (f1 - f0)
        neigh_sum = sat[b1, f1] - sat[b0, f1] - sat[b1, f0] + sat[b0, f0]
        m = neigh_sum / area
        if m > 2.0 or (c - m) > 1.0:
            filtered.append((b, f, c))

    survived: list[tuple[int, int, float]] = []
    for b, f, c in filtered:
        b0, b1 = max(0, b - NMS_FREQ_RAD), min(BAND_BINS, b + NMS_FREQ_RAD + 1)
        f0, f1 = max(0, f - NMS_TIME_RAD), min(frames, f + NMS_TIME_RAD + 1)
        if float(mat[b0:b1, f0:f1].max()) <= c:
            survived.append((b + FREQ_LO_BIN, f, c))

    survived.sort(key=lambda item: (item[1], item[0]))
    return survived


def encode_fingerprint(pcm: Any) -> tuple[str, int, int]:
    """Encode 8 kHz mono float32 PCM into (base64_payload, peak_count, bucket_duration)."""
    peaks = extract_peaks_numpy(pcm)
    duration = float(len(pcm)) / FINGERPRINT_RATE
    parts = [
        struct.pack("<I", len(VER_STR)),
        VER_STR,
        struct.pack("<Iff", 0, 0.0, duration),
        b"FPVER",
        struct.pack("<I", len(VER_STR)),
        VER_STR,
        b"Peak",
        struct.pack("<I", len(peaks)),
    ]
    for b, f, v in peaks:
        parts.append(struct.pack("<IIf", b, f, v))
    plain = b"".join(parts)
    compressed = zlib.compress(plain, level=6)
    pad = 16 - (len(compressed) % 16)
    padded = compressed + bytes([pad] * pad)
    cipher = Cipher(algorithms.AES(bytes.fromhex(_NCM_FP_KEY_HEX)), modes.ECB())
    enc = cipher.encryptor()
    ciphertext = enc.update(padded) + enc.finalize()
    return base64.b64encode(ciphertext).decode("ascii"), len(peaks), snap_netease_duration(duration)


def extract_clip_pcm(
    ffmpeg_path: str,
    video_path: Path,
    start_sec: float,
    duration_sec: int = 6,
    *,
    low_priority: bool = False,
    timeout: float = 25.0,
    stop_event: Any = None,
) -> Any:
    """Decode a short 8 kHz mono float32 clip from a local video file via FFmpeg."""
    np = _load_numpy()
    bucket = snap_netease_duration(duration_sec)
    with pcm_stream(
        ffmpeg_path, video_path, sample_rate=FINGERPRINT_RATE, pcm_format="f32le",
        low_priority=low_priority, timeout=timeout, stop_event=stop_event, clip=(float(start_sec), bucket),
    ) as read:
        # Ask for one extra second to detect unexpected unbounded output, allowing
        # for a partial final packet and resampling at clip boundaries.
        limit = (bucket + 1) * FINGERPRINT_RATE
        data = read(limit)
        if len(data) == limit * 4:
            raise RuntimeError("ffmpeg clip exceeds duration limit")
    return np.frombuffer(data, dtype="<f4").copy()


def match_netease_fingerprint(
    fp_b64: str,
    duration: int,
    *,
    opener: Any = None,
    timeout: float = 12.0,
) -> RecognizedSong | None:
    """Submit a local NCM-AFP fingerprint to NetEase /api/music/audio/match."""
    bucket = snap_netease_duration(duration)
    form = urllib.parse.urlencode({
        "sessionId": str(uuid.uuid4()),
        "algorithmCode": "shazam_v2",
        "duration": str(bucket),
        "rawdata": fp_b64,
        "times": "2",
        "decrypt": "1",
    }).encode("utf-8")
    req = urllib.request.Request(
        NETEASE_MATCH_URL,
        data=form,
        method="POST",
        headers={
            "accept": "*/*",
            "accept-language": "zh-CN,zh-TW;q=0.9,zh;q=0.8",
            "cache-control": "no-cache",
            "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
            "pragma": "no-cache",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        },
    )
    open_fn: Callable[..., Any] = opener.open if opener is not None and hasattr(opener, "open") else urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read()
        doc = json.loads(raw.decode("utf-8", "replace"))
    except (urllib.error.URLError, OSError, TimeoutError, ValueError) as exc:
        raise NcmTransientError(f"NetEase audio/match request failed: {exc}") from exc
    if not isinstance(doc, dict):
        raise NcmTransientError("NetEase audio/match returned non-object JSON payload")
    try:
        code = int(doc.get("code") or 0)
    except (TypeError, ValueError):
        code = 0
    if code != 200:
        raise NcmTransientError(f"NetEase audio/match returned non-200 code={code}")
    data = doc.get("data")
    results = data.get("result") if isinstance(data, dict) else None
    if not isinstance(results, list) or not results:
        return None
    top = results[0]
    if not isinstance(top, dict):
        return None
    song = top.get("song")
    if not isinstance(song, dict):
        return None
    try:
        song_id = int(song.get("id") or 0)
    except (TypeError, ValueError):
        return None
    title = str(song.get("name") or "").strip()
    if song_id <= 0 or not title:
        return None
    raw_artists = song.get("artists")
    artists = " / ".join(
        str(a.get("name") or "").strip()
        for a in (raw_artists if isinstance(raw_artists, list) else [])
        if isinstance(a, dict) and str(a.get("name") or "").strip()
    )
    raw_album = song.get("album")
    album_obj: dict[str, Any] = raw_album if isinstance(raw_album, dict) else {}
    album = str(album_obj.get("name") or "").strip()
    cover_url = str(album_obj.get("picUrl") or "").strip()
    if cover_url.startswith("http://"):
        cover_url = "https://" + cover_url[len("http://") :]
    try:
        start_offset_ms = int(top.get("startTime") or 0)
    except (TypeError, ValueError):
        start_offset_ms = 0
    try:
        duration_ms = int(song.get("duration") or song.get("dt") or 0)
    except (TypeError, ValueError):
        duration_ms = 0
    return RecognizedSong(
        song_id=song_id,
        title=title,
        artists=artists,
        album=album,
        cover_url=cover_url,
        netease_url=f"https://music.163.com/#/song?id={song_id}",
        start_offset_ms=max(0, start_offset_ms),
        matched_at=time.time(),
        duration_ms=max(0, duration_ms),
    )


_TITLE_PAREN_RE = re.compile(r"[\(（\[【].*?[\)）\]】]")
_TITLE_NON_WORD_RE = re.compile(r"[\s\-_~〜・･·,，.。!！?？'\"`]+")


def _normalize_song_title(title: str) -> str:
    """Normalize NetEase song title so TV-size / album reprints match the same song."""
    cleaned = _TITLE_PAREN_RE.sub("", str(title or ""))
    cleaned = _TITLE_NON_WORD_RE.sub("", cleaned).strip().lower()
    return cleaned


def _same_recognized_song(a: RecognizedSong, b: RecognizedSong) -> bool:
    if a.song_id == b.song_id:
        return True
    na = _normalize_song_title(a.title)
    nb = _normalize_song_title(b.title)
    if not na or not nb:
        return False
    return na == nb or (min(len(na), len(nb)) >= 4 and (na in nb or nb in na))


def is_explicit_instrumental_title(title: str) -> bool:
    """Return True when a track title explicitly indicates Karaoke / Off Vocal / Instrumental."""
    return bool(_INSTRUMENTAL_TITLE_RE.search(str(title or "")))


def is_instrumental_bgm_metadata(song: RecognizedSong | dict[str, Any] | None) -> bool:
    """Return True when a matched NetEase track's title/album clearly points to instrumental OST/BGM."""
    if song is None:
        return False
    title = song.title if isinstance(song, RecognizedSong) else str(song.get("title") or "")
    album = song.album if isinstance(song, RecognizedSong) else str(song.get("album") or "")
    if _INSTRUMENTAL_TITLE_RE.search(title):
        return True
    return bool(_OST_ALBUM_RE.search(album) and not _VOCAL_TRACK_RE.search(title))


def infer_song_oped_hint(song: RecognizedSong | dict[str, Any] | None) -> str | None:
    """Infer explicit 'op' or 'ed' role from NetEase track title/album metadata when unambiguous."""
    if song is None:
        return None
    title = song.title if isinstance(song, RecognizedSong) else str(song.get("title") or "")
    album = song.album if isinstance(song, RecognizedSong) else str(song.get("album") or "")
    combined = f"{title} {album}"
    has_op = bool(_SONG_OP_HINT_RE.search(combined))
    has_ed = bool(_SONG_ED_HINT_RE.search(combined))
    if has_op and not has_ed:
        return "op"
    if has_ed and not has_op:
        return "ed"
    return None


def check_netease_song_has_lyrics(
    song_id: int,
    *,
    opener: Any = None,
    timeout: float = 6.0,
) -> bool | None:
    """Query NetEase's lightweight lyric API to verify a track actually has sung lyrics (not BGM).

    Returns True when real lyrics exist, False when confirmed instrumental/no-lyric, or None on network error.
    """
    sid = int(song_id or 0)
    if sid <= 0:
        return None
    if opener is None and sid in _LYRIC_CHECK_CACHE:
        return _LYRIC_CHECK_CACHE[sid]
    req = urllib.request.Request(
        f"{NETEASE_LYRIC_URL}?id={sid}&lv=1",
        method="GET",
        headers={
            "accept": "*/*",
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        },
    )
    open_fn: Callable[..., Any] = opener.open if opener is not None and hasattr(opener, "open") else urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read()
        doc = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        LOG.debug("ncm lyric check failed song_id=%s", sid, exc_info=True)
        return None
    if int(doc.get("code") or 0) != 200:
        return None
    cleaned_lyrics = ""
    parsed_lrc: list[dict[str, Any]] = []
    if doc.get("nolyric") is True:
        result = False
    else:
        lrc = doc.get("lrc")
        raw_lyric = str(lrc.get("lyric") or "") if isinstance(lrc, dict) else ""
        if not raw_lyric.strip():
            result = False
        else:
            parsed_lrc = parse_lrc_lines(raw_lyric)
            lines = [
                _LRC_TIMESTAMP_RE.sub("", line).strip()
                for line in raw_lyric.splitlines()
            ]
            meaningful = [
                line for line in lines
                if line and not _LRC_PURE_MUSIC_RE.search(line) and ":" not in line[:6] and "：" not in line[:6]
            ]
            total_chars = sum(len(line) for line in meaningful)
            result = bool(meaningful) and (len(meaningful) >= 2 or total_chars >= 18)
            if result:
                cleaned_lyrics = "\n".join(meaningful)[:_MAX_LYRIC_REF_CHARS].strip()
    if result and cleaned_lyrics:
        if len(_LYRIC_TEXT_CACHE) >= 2048:
            _LYRIC_TEXT_CACHE.clear()
        _LYRIC_TEXT_CACHE[sid] = cleaned_lyrics
    if result and parsed_lrc:
        if len(_LYRIC_LRC_CACHE) >= 2048:
            _LYRIC_LRC_CACHE.clear()
        _LYRIC_LRC_CACHE[sid] = parsed_lrc
    if opener is None:
        if len(_LYRIC_CHECK_CACHE) >= 2048:
            _LYRIC_CHECK_CACHE.clear()
        _LYRIC_CHECK_CACHE[sid] = result
    return result


def recognize_interval_song(
    ffmpeg_path: str,
    video_path: Path,
    start_sec: float,
    end_sec: float,
    *,
    opener: Any = None,
    low_priority: bool = False,
    stop_event: Any = None,
) -> RecognizedSong | None:
    """Probe vocal-rich windows inside [start_sec, end_sec] via NCM-AFP with multi-probe consensus.

    - Uses longer 9s/12s buckets on standard OP/ED spans (>= 28s) to suppress spurious 6s hits.
    - Requires 2-probe agreement (same song_id or normalized title); runs a 3rd tie-breaker probe
      when the first two disagree or only one returns a hit.
    - Rejects conflicting single hits (A vs B with no majority), and only accepts an uncontested
      single hit when it came from a long, peak-rich clip (bucket >= 9s and peaks >= 32, or short
      clip < 16s with peaks >= 24).
    """
    span = max(0.0, float(end_sec) - float(start_sec))
    if span < 8.0:
        return None

    if span >= 28.0:
        probes: list[tuple[float, int]] = [
            (start_sec + max(4.0, span * 0.28), 9),
            (start_sec + max(4.0, span * 0.58), 9),
            (start_sec + max(4.0, span * 0.42), 12),
        ]
    elif span >= 16.0:
        probes = [
            (start_sec + max(2.0, span * 0.25), 6),
            (start_sec + max(2.0, span * 0.58), 6),
            (start_sec + max(2.0, span * 0.35), 9),
        ]
    else:
        probes = [
            (start_sec + max(1.0, (span - 6.0) * 0.5), 6),
        ]

    hits: list[tuple[RecognizedSong, int, int, float]] = []  # (song, peaks, bucket, probe_pos)
    transient_errors = 0
    completed_probes = 0

    def _run_probe(probe_start: float, dur: int) -> tuple[RecognizedSong | None, int, int, float, bool]:
        if stop_event is not None and stop_event.is_set():
            raise InterruptedError("recognition canceled")
        pos = probe_start
        if pos + dur > end_sec + 1.0:
            pos = max(start_sec, end_sec - dur)
        try:
            pcm = extract_clip_pcm(
                ffmpeg_path,
                video_path,
                pos,
                dur,
                low_priority=low_priority, stop_event=stop_event,
            )
            if len(pcm) < FFT_LEN * 2:
                return None, 0, dur, pos, False
            fp_b64, peaks, bucket = encode_fingerprint(pcm)
            if peaks < 8:
                return None, peaks, bucket, pos, False
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("recognition canceled")
            matched = match_netease_fingerprint(fp_b64, bucket, opener=opener)
            return matched, peaks, bucket, pos, False
        except (NcmTransientError, urllib.error.URLError, OSError, TimeoutError, json.JSONDecodeError) as exc:
            if stop_event is not None and stop_event.is_set():
                raise InterruptedError("recognition canceled") from exc
            LOG.warning("ncm-afp transient probe failure at %.1fs (%ds): %s", pos, dur, exc)
            return None, 0, dur, pos, True
        except Exception:
            LOG.debug("ncm-afp probe failed at %.1fs (%ds)", pos, dur, exc_info=True)
            return None, 0, dur, pos, False

    def _attach_verified_origin(group: list[tuple[RecognizedSong, int, int, float]], winner: RecognizedSong) -> RecognizedSong:
        if winner.song_origin_sec is not None:
            return winner
        # When >= 2 probes agree on the same song, verify their wall-clock track origin agrees within 2.5s.
        origins = [round(pos - song.start_offset_ms / 1000.0, 3) for song, _pk, _bk, pos in group]
        if len(origins) >= 2:
            for i in range(len(origins)):
                cluster = [o for o in origins if abs(o - origins[i]) <= 2.5]
                if len(cluster) >= 2:
                    avg_origin = round(sum(cluster) / len(cluster), 3)
                    return replace(winner, song_origin_sec=avg_origin)
            return winner
        # Single uncontested hit: only trust origin when NetEase returned a positive start_offset_ms.
        only_song, _pk, _bk, only_pos = group[0]
        if only_song.start_offset_ms > 0:
            return replace(winner, song_origin_sec=round(only_pos - only_song.start_offset_ms / 1000.0, 3))
        return winner

    def _record_outcome(outcome: tuple[RecognizedSong | None, int, int, float, bool]) -> None:
        nonlocal transient_errors, completed_probes
        matched, peaks, bucket, pos, is_transient = outcome
        if is_transient:
            transient_errors += 1
        else:
            completed_probes += 1
        if matched is not None:
            hits.append((matched, peaks, bucket, pos))

    if len(probes) >= 2:
        # Run probes #1 and #2 concurrently (~2x faster) while preserving exact early-exit consensus!
        with ThreadPoolExecutor(max_workers=2, thread_name_prefix="ncm-probe") as pool:
            f0 = pool.submit(_run_probe, probes[0][0], probes[0][1])
            f1 = pool.submit(_run_probe, probes[1][0], probes[1][1])
            first_pair = (f0.result(), f1.result())
        for outcome in first_pair:
            _record_outcome(outcome)
        if len(hits) == 2 and _same_recognized_song(hits[0][0], hits[1][0]):
            return _attach_verified_origin(hits, hits[0][0])
        for probe_start, dur in probes[2:]:
            _record_outcome(_run_probe(probe_start, dur))
    else:
        for probe_start, dur in probes:
            _record_outcome(_run_probe(probe_start, dur))

    if not hits:
        if transient_errors > 0 and (completed_probes == 0 or transient_errors > completed_probes):
            raise NcmTransientError(
                f"ncm-afp probes failed transiently ({transient_errors}/{transient_errors + completed_probes})"
            )
        return None

    # Group hits by song equivalence and look for a >= 2 consensus.
    groups: list[list[tuple[RecognizedSong, int, int, float]]] = []
    for entry in hits:
        placed = False
        for grp in groups:
            if _same_recognized_song(grp[0][0], entry[0]):
                grp.append(entry)
                placed = True
                break
        if not placed:
            groups.append([entry])

    groups.sort(key=lambda grp: (-len(grp), -max(item[1] for item in grp)))
    top_group = groups[0]
    if len(top_group) >= 2:
        # Prefer the hit with the longest bucket / highest peak count in the consensus group.
        top_group.sort(key=lambda item: (-item[2], -item[1]))
        return _attach_verified_origin(top_group, top_group[0][0])

    # Conflicting distinct songs across probes with no majority -> reject spurious matches!
    if len(groups) >= 2:
        LOG.info(
            "ncm-afp rejected conflicting hits at %.1f..%.1fs: %s",
            start_sec,
            end_sec,
            [g[0][0].title for g in groups],
        )
        return None

    # Single uncontested hit: require high-entropy clip so weak 6s flukes don't slip through.
    only_song, only_peaks, only_bucket, _only_pos = top_group[0]
    if (only_bucket >= 9 and only_peaks >= 32) or (span < 16.0 and only_peaks >= 24):
        return _attach_verified_origin(top_group, only_song)
    return None

"""Write timestamped BGR frames to FFmpeg using a small streaming Matroska subset.

FFmpeg's rawvideo demuxer assigns constant-rate timestamps. This pipe uses
one timestamped Cluster per frame and an unknown-length Segment, so it neither
seeks nor buffers frames on disk. Ticks are microseconds to keep e.g. 24000/1001
cadence through the MP4 intermediate before Matroska's final mux.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

TICKS_PER_SECOND = 1_000_000


@dataclass(frozen=True, slots=True)
class FrameStamp:
    pts: int
    duration: int


def _size(value: int) -> bytes:
    length = max(1, (value.bit_length() + 6) // 7)
    if value == (1 << (7 * length)) - 1:
        length += 1  # All one bits are reserved for unknown lengths.
    return (value | (1 << (7 * length))).to_bytes(length, "big")


def _header(identifier: str, length: int) -> bytes:
    return bytes.fromhex(identifier) + _size(length)


def _element(identifier: str, payload: bytes) -> bytes:
    return _header(identifier, len(payload)) + payload


def _uint(identifier: str, value: int) -> bytes:
    return _element(identifier, value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big"))


def stream_header(width: int, height: int, frame_duration: int) -> bytes:
    ebml = _element("1a45dfa3", b"".join((
        _uint("4286", 1), _uint("42f7", 1), _uint("42f2", 4), _uint("42f3", 8),
        _element("4282", b"matroska"), _uint("4287", 4), _uint("4285", 2),
    )))
    segment = bytes.fromhex("1853806701ffffffffffffff")
    info = _element("1549a966", _uint("2ad7b1", 1000) + _element("4d80", b"AniPlayer") + _element("5741", b"AniPlayer"))
    # BITMAPINFOHEADER with negative height describes top-down BGR, the same
    # V_MS/VFW/FOURCC representation FFmpeg's muxer uses for raw BGR frames.
    pixel_format = struct.pack("<IiiHHIIiiII", 40, width, -height, 1, 24, 0, width * height * 3, 0, 0, 0, 0)
    track = b"".join((
        _uint("d7", 1), _uint("73c5", 1), _uint("83", 1), _uint("9c", 0),
        _uint("23e383", frame_duration * 1000), _element("86", b"V_MS/VFW/FOURCC"),
        _element("63a2", pixel_format), _element("e0", _uint("b0", width) + _uint("ba", height)),
    ))
    return ebml + segment + info + _element("1654ae6b", _element("ae", track))


def frame_packet(stamp: FrameStamp, payload_size: int) -> tuple[bytes, bytes]:
    cluster_time = _uint("e7", stamp.pts)
    duration = _uint("9b", stamp.duration) if stamp.duration > 0 else b""
    # Track 1, signed offset 0 relative to the cluster timestamp, no lacing.
    block = _header("a1", payload_size + 4) + b"\x81\x00\x00\x00"
    group = _header("a0", len(block) + payload_size + len(duration))
    cluster = _header("1f43b675", len(cluster_time) + len(group) + len(block) + payload_size + len(duration))
    return cluster + cluster_time + group + block, duration

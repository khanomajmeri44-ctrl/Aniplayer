"""Cancellable FFmpeg frame transport with source-relative video timestamps."""
from __future__ import annotations

import json
import math
import os
import re
import select
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from queue import Empty, Full, Queue
from types import TracebackType

import numpy as np

from .errors import HardsubError
from .frame_packets import TICKS_PER_SECOND, FrameStamp, frame_packet, stream_header

Checkpoint = Callable[[], None]

_WAIT_INTERVAL = 0.25
_CLOSE_TIMEOUT = 5.0
_SHOWINFO_TIME_BASE = re.compile(rb"config in time_base: (\d+/\d+)")
_SHOWINFO_FRAME = re.compile(rb"\bn:\s*(\d+)\s+pts:\s*(-?\d+)\s+pts_time:\S+(?:\s+duration:\s*(\d+))?.*?\bs:(\d+)x(\d+)")
_COLOR_MATRIX = {
    "bt709": "bt709", "fcc": "fcc", "bt470bg": "bt601", "smpte170m": "bt601",
    "smpte240m": "smpte240m", "bt2020nc": "bt2020",
}
_COLOR_PRIMARIES = frozenset({
    "bt709", "bt470m", "bt470bg", "smpte170m", "smpte240m", "film", "bt2020", "smpte428", "smpte431", "smpte432",
})
_COLOR_TRANSFER = frozenset({
    "bt709", "gamma22", "gamma28", "smpte170m", "smpte240m", "linear", "iec61966-2-1", "bt2020-10", "bt2020-12",
})


@dataclass(slots=True)
class VideoMeta:
    width: int
    height: int
    fps: float
    duration: float
    frame_count: int
    start_time: float = 0.0
    sample_aspect: str = "1/1"
    color_space: str = ""
    color_range: str = ""
    color_primaries: str = ""
    color_transfer: str = ""


def build_probe_command(ffprobe_path: str, video_path: Path) -> list[str]:
    entries = (
        "stream=width,height,avg_frame_rate,r_frame_rate,sample_aspect_ratio,nb_frames,"
        "color_space,color_range,color_primaries,color_transfer:stream_side_data=rotation:format=duration,start_time,format_name"
    )
    return [ffprobe_path, "-v", "error", "-select_streams", "V:0", "-show_entries", entries, "-of", "json", str(video_path)]


def _number(value: object) -> float:
    try:
        number = float(str(value))
    except (ValueError, OverflowError):
        return 0.0
    return number if math.isfinite(number) else 0.0


def _ratio(value: object) -> Fraction:
    try:
        return Fraction(str(value).replace(":", "/"))
    except (ValueError, ZeroDivisionError):
        return Fraction()


def parse_probe_output(stdout: bytes, *, filename: str = "") -> VideoMeta:
    try:
        document = json.loads(stdout)
        streams = document.get("streams") or []
        if not streams:
            raise HardsubError(f"未找到视频轨：{filename}", kind="probe")
        stream = streams[0]
        width, height = int(stream.get("width") or 0), int(stream.get("height") or 0)
        if width <= 0 or height <= 0:
            raise HardsubError(f"视频分辨率无效：{filename}", kind="probe")
        format_info = document.get("format") or {}
        rate = _ratio(stream.get("avg_frame_rate")) or _ratio(stream.get("r_frame_rate"))
        fps = float(rate) if rate > 0 else 24.0
        start_time = _number(format_info.get("start_time"))
        duration = _number(format_info.get("duration"))
        # Matroska stores Segment Duration against timestamp zero, while MP4
        # reports the presentation duration without the media start offset.
        if "matroska" in str(format_info.get("format_name") or "").split(",") and 0 < start_time < duration:
            duration -= start_time
        nb_frames = _number(stream.get("nb_frames"))
        sar = _ratio(stream.get("sample_aspect_ratio"))
        sar = sar if sar > 0 else Fraction(1)
        for side_data in stream.get("side_data_list") or []:
            if "rotation" in side_data and _number(side_data["rotation"]) % 180 in {90.0}:
                width, height, sar = height, width, 1 / sar
                break
        color_transfer = str(stream.get("color_transfer") or "")
        if color_transfer in {"smpte2084", "arib-std-b67"}:
            # The BGR8 image pipeline does not preserve HDR. Keep that source
            # playable instead of publishing a mislabeled, washed-out version.
            raise HardsubError("当前画面翻译不支持 HDR 视频，已保留原片。", kind="probe")
        return VideoMeta(
            width, height, fps, duration, int(nb_frames or max(0.0, duration * fps)),
            start_time=start_time,
            sample_aspect=f"{sar.numerator}/{sar.denominator}",
            color_space=str(stream.get("color_space") or ""), color_range=str(stream.get("color_range") or ""),
            color_primaries=str(stream.get("color_primaries") or ""), color_transfer=color_transfer,
        )
    except (AttributeError, IndexError, OverflowError, TypeError, ValueError) as error:
        raise HardsubError(f"视频元信息解析失败：{filename}", kind="probe") from error


@dataclass(frozen=True, slots=True)
class _DecodedTiming:
    index: int
    stamp: FrameStamp
    width: int
    height: int


class _FfmpegProcess:
    """Bound stderr, poll cancellable pipe I/O and always reap own FFmpeg child."""

    def __init__(self, command: list[str], *, checkpoint: Checkpoint, stall_timeout: float, label: str,
                 reader: bool = False) -> None:
        self._checkpoint = checkpoint
        self._stall_timeout = stall_timeout
        self._label = label
        self._finished = threading.Event()
        self._closing = threading.Event()
        self._errors: deque[bytes] = deque(maxlen=16)
        self._timings: Queue[_DecodedTiming] | None = Queue(maxsize=256) if reader else None
        self.stalled = False
        try:
            self.process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL if reader else subprocess.PIPE,
                stdout=subprocess.PIPE if reader else subprocess.DEVNULL, stderr=subprocess.PIPE,
                start_new_session=True, bufsize=0,
            )
        except OSError as exc:
            raise HardsubError(f"无法启动视频{label}进程") from exc
        self._drain = threading.Thread(target=self._drain_stderr, name="hardsub-ffmpeg-stderr", daemon=True)
        self._drain.start()

    def _drain_stderr(self) -> None:
        assert self.process.stderr is not None
        scale = Fraction()
        try:
            while line := self.process.stderr.readline(64 * 1024):
                queue = self._timings
                if queue is None or b"Parsed_showinfo_" not in line:
                    self._errors.append(line.strip()[-300:])
                    continue
                if base := _SHOWINFO_TIME_BASE.search(line):
                    scale = _ratio(base[1].decode("ascii")) * TICKS_PER_SECOND
                if frame := _SHOWINFO_FRAME.search(line):
                    index, pts, duration, width, height = (int(value or 0) for value in frame.groups())
                    if not scale:
                        continue
                    stamp = FrameStamp(round(pts * scale), round(duration * scale))
                    timing = _DecodedTiming(index, stamp, width, height)
                    while not self._closing.is_set():
                        try:
                            queue.put(timing, timeout=_WAIT_INTERVAL)
                            break
                        except Full:
                            continue
        except OSError:
            pass
        finally:
            self._finished.set()

    def _check_deadline(self, deadline: float) -> None:
        self._checkpoint()
        if time.monotonic() >= deadline:
            self.stalled = True
            raise HardsubError(f"视频{self._label}停滞超时")

    def next_timing(self) -> _DecodedTiming | None:
        assert self._timings is not None
        deadline = time.monotonic() + self._stall_timeout
        while True:
            try:
                return self._timings.get(timeout=_WAIT_INTERVAL)
            except Empty:
                if self._finished.is_set():
                    self.wait_success()
                    return None
                self._check_deadline(deadline)

    def read_frame(self, buffer: memoryview) -> None:
        assert self.process.stdout is not None
        fd = self.process.stdout.fileno()
        deadline = time.monotonic() + self._stall_timeout
        while buffer:
            readable, _, _ = select.select([fd], [], [], _WAIT_INTERVAL)
            if not readable:
                self._check_deadline(deadline)
                continue
            count = os.readv(fd, [buffer])
            if not count:
                self.wait_success()
                raise HardsubError("视频解码输出了不完整的帧")
            deadline = time.monotonic() + self._stall_timeout
            buffer = buffer[count:]

    def write(self, data: bytes | memoryview) -> None:
        assert self.process.stdin is not None
        fd = self.process.stdin.fileno()
        os.set_blocking(fd, False)
        buffer = memoryview(data)
        deadline = time.monotonic() + self._stall_timeout
        while buffer:
            _, writable, _ = select.select([], [fd], [], _WAIT_INTERVAL)
            if not writable:
                self._check_deadline(deadline)
                continue
            try:
                count = os.write(fd, buffer)
            except BlockingIOError:
                self._check_deadline(deadline)
                continue
            except BrokenPipeError:
                self.wait_success()
                raise HardsubError("视频编码进程提前结束") from None
            deadline = time.monotonic() + self._stall_timeout
            buffer = buffer[count:]

    def wait_success(self) -> None:
        deadline = time.monotonic() + self._stall_timeout
        while True:
            self._checkpoint()
            try:
                status = self.process.wait(timeout=_WAIT_INTERVAL)
                break
            except subprocess.TimeoutExpired:
                self._check_deadline(deadline)
        self._drain.join(timeout=_WAIT_INTERVAL)
        if status:
            detail = next((line.decode("utf-8", "replace") for line in reversed(self._errors) if line), "")
            raise HardsubError(f"视频{self._label}失败（FFmpeg {status}）" + (f"：{detail}" if detail else ""))

    def close(self) -> None:
        self._closing.set()
        if self.process.poll() is None:
            with suppress(ProcessLookupError, PermissionError):
                os.killpg(self.process.pid, signal.SIGKILL)
        with suppress(subprocess.TimeoutExpired):
            self.process.wait(timeout=_CLOSE_TIMEOUT)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None:
                with suppress(OSError):
                    stream.close()
        self._drain.join(timeout=_WAIT_INTERVAL)


class FrameReader:
    """Read BGR arrays and expose immutable timing until the next yielded frame."""

    def __init__(self, ffmpeg_path: str, video_path: Path, meta: VideoMeta, *,
                 checkpoint: Checkpoint, stall_timeout: float = 120.0, sample_stride: int = 1) -> None:
        self.meta = meta
        self.current_index = -1
        self.current_stamp: FrameStamp | None = None
        self._checkpoint = checkpoint
        self._stride = max(1, int(sample_stride))
        filters = [f"select=not(mod(n\\,{self._stride}))"] if self._stride > 1 else []
        if matrix := _COLOR_MATRIX.get(meta.color_space):
            filters.append(f"scale=in_color_matrix={matrix}")
        filters.extend(("format=bgr24", "showinfo=checksum=0"))
        command = [
            ffmpeg_path, "-hide_banner", "-nostdin", "-loglevel", "info", "-nostats", "-xerror",
            "-copyts", "-start_at_zero", "-i", str(video_path), "-map", "0:V:0", "-vf", ",".join(filters),
            "-fps_mode", "passthrough", "-c:v", "rawvideo", "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1",
        ]
        self._ffmpeg = _FfmpegProcess(command, reader=True, checkpoint=checkpoint, stall_timeout=stall_timeout, label="解码")

    def __enter__(self) -> FrameReader:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def frames(self) -> Iterator[np.ndarray]:
        expected_index = 0
        previous_pts = -1
        while True:
            self._checkpoint()
            decoded = self._ffmpeg.next_timing()
            if decoded is None:
                if expected_index == 0:
                    raise HardsubError("视频解码未读取到任何帧")
                # A format without showinfo timestamps must not look like a
                # shorter but successful source.
                assert self._ffmpeg.process.stdout is not None
                if self._ffmpeg.process.stdout.read(1):
                    raise HardsubError("视频解码帧与时间戳数量不一致")
                return
            if decoded.index != expected_index or decoded.stamp.pts <= previous_pts:
                raise HardsubError("视频解码时间戳不连续或不单调")
            if (decoded.width, decoded.height) != (self.meta.width, self.meta.height):
                raise HardsubError("视频解码尺寸与探测值不同，已中止画面翻译")
            image = np.empty((self.meta.height, self.meta.width, 3), dtype=np.uint8)
            self._ffmpeg.read_frame(memoryview(image).cast("B"))
            self.current_index = expected_index * self._stride
            self.current_stamp = decoded.stamp
            expected_index += 1
            previous_pts = decoded.stamp.pts
            yield image

    def close(self) -> None:
        self._ffmpeg.close()

    @property
    def stalled(self) -> bool:
        return self._ffmpeg.stalled


class FrameWriter:
    """Encode edited video while keeping each provided source frame timestamp."""

    def __init__(self, ffmpeg_path: str, output_path: Path, meta: VideoMeta, *,
                 checkpoint: Checkpoint, stall_timeout: float = 120.0, timing: FrameReader | None = None) -> None:
        self.meta = meta
        self._checkpoint = checkpoint
        self._timing = timing
        self._count = 0
        self._last_pts = -1
        self._frame_duration = max(1, round(TICKS_PER_SECOND / meta.fps))
        self._closed = False
        command = [
            ffmpeg_path, "-hide_banner", "-nostdin", "-loglevel", "error", "-xerror", "-y", "-copyts",
            "-probesize", "32", "-analyzeduration", "1", "-f", "matroska", "-i", "pipe:0", "-map", "0:v:0",
            "-fps_mode", "passthrough", "-enc_time_base", "demux", "-c:v", "libx264", "-preset", "veryfast",
            # Keep PTS and DTS together in the video-only intermediate.
            # With B-frame reordering MP4 can discard per-frame durations, and
            # the final Matroska mux then guesses the last frame's duration.
            "-crf", "20", "-bf", "0", "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        ]
        filters: list[str] = []
        matrix = _COLOR_MATRIX.get(meta.color_space)
        color_range = meta.color_range if meta.color_range in {"pc", "tv"} else ""
        if matrix or color_range:
            params = ([f"out_color_matrix={matrix}"] if matrix else []) + ([f"out_range={color_range}"] if color_range else [])
            filters.append("scale=" + ":".join(params))
        if meta.sample_aspect != "1/1":
            filters.append(f"setsar={meta.sample_aspect}")
        if filters:
            command.extend(("-vf", ",".join(filters)))
        if matrix:
            command.extend(("-colorspace", meta.color_space))
        if color_range:
            command.extend(("-color_range", color_range))
        if meta.color_primaries in _COLOR_PRIMARIES:
            command.extend(("-color_primaries", meta.color_primaries))
        if meta.color_transfer in _COLOR_TRANSFER:
            command.extend(("-color_trc", meta.color_transfer))
        self._ffmpeg = _FfmpegProcess(
            [*command, str(output_path)], checkpoint=checkpoint, stall_timeout=stall_timeout, label="编码",
        )
        try:
            self._ffmpeg.write(stream_header(meta.width, meta.height, self._frame_duration))
        except BaseException:
            self._ffmpeg.close()
            raise

    def __enter__(self) -> FrameWriter:
        return self

    def __exit__(self, exc_type: type[BaseException] | None, _exc: BaseException | None,
                 _traceback: TracebackType | None) -> None:
        if exc_type is None:
            self.close()
        else:
            self._closed = True
            self._ffmpeg.close()

    def write(self, frame: np.ndarray, *, stamp: FrameStamp | None = None) -> None:
        self._checkpoint()
        if frame.shape != (self.meta.height, self.meta.width, 3) or frame.dtype != np.uint8:
            raise HardsubError("视频编码收到无效的 BGR 帧")
        if stamp is None and self._timing is not None:
            stamp = self._timing.current_stamp
        if stamp is None:
            stamp = FrameStamp(round(self._count * TICKS_PER_SECOND / self.meta.fps), self._frame_duration)
        if stamp.pts <= self._last_pts:
            raise HardsubError("视频编码收到非单调时间戳")
        buffer = memoryview(np.ascontiguousarray(frame)).cast("B")
        header, trailer = frame_packet(stamp, buffer.nbytes)
        self._ffmpeg.write(header)
        self._ffmpeg.write(buffer)
        if trailer:
            self._ffmpeg.write(trailer)
        self._last_pts = stamp.pts
        self._count += 1

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._checkpoint()
            assert self._ffmpeg.process.stdin is not None
            self._ffmpeg.process.stdin.close()
            if not self._count:
                raise HardsubError("视频编码未收到任何帧")
            self._ffmpeg.wait_success()
        finally:
            self._ffmpeg.close()

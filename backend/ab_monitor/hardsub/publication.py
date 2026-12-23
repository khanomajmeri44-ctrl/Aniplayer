"""Legacy mux helper for H.264 FrameWriter output. Overlay jobs do not produce videos."""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import tempfile
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING

from ..media_storage import MEDIA_STORAGE_GUARD
from .errors import HardsubError

if TYPE_CHECKING:
    from .frames import VideoMeta

LOG = logging.getLogger("uvicorn.error.hardsub.publication")

StreamInventory = dict[str, tuple[str, ...]]
# FrameWriter produces length-prefixed H.264 in MP4. Normalize access units
# before Matroska stream copy so muxers cannot misread a NAL size as a start code.
FRAME_COPY_OPTIONS = ("-c", "copy", "-bsf:v", "h264_mp4toannexb")
_PRESERVED_STREAMS = ("audio", "subtitle", "attachment")


def mux_probe_command(ffprobe: str, video: Path) -> list[str]:
    return [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,codec_name",
            "-of", "json", str(video)]


def parse_mux_streams(raw: bytes) -> StreamInventory:
    try:
        streams = json.loads(raw).get("streams")
        if not isinstance(streams, list):
            raise ValueError("missing stream list")
        return {
            kind: tuple(str(row.get("codec_name") or "") for row in streams
                        if isinstance(row, dict) and row.get("codec_type") == kind)
            for kind in _PRESERVED_STREAMS
        }
    except (AttributeError, TypeError, ValueError) as error:
        raise HardsubError("无法读取合成所需的原始轨道信息", kind="mux") from error



def _mux(command: list[str], *, checkpoint: Callable[[], None],
         progress: Callable[[], None], timeout: float = 3600.0) -> None:
    deadline = time.monotonic() + timeout
    next_heartbeat = time.monotonic() + 15.0
    checkpoint()
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=errors, start_new_session=True)
        try:
            while True:
                checkpoint()
                try:
                    code = process.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    now = time.monotonic()
                    if now >= deadline:
                        raise HardsubError("合成翻译视频超时", kind="mux") from None
                    if now >= next_heartbeat:
                        progress()
                        next_heartbeat = now + 15.0
                    continue
                if code != 0:
                    errors.seek(max(0, errors.seek(0, os.SEEK_END) - 2048))
                    LOG.warning("hardsub FFmpeg mux failed code=%s: %s", code,
                                errors.read().decode("utf-8", "replace").strip())
                    raise HardsubError("FFmpeg 合成失败", kind="mux")
                return
        finally:
            if process.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=5)


def publish_translation(
    ffmpeg: str, encoded: Path, original: Path, output: Path, source_meta: VideoMeta, *,
    checkpoint: Callable[[], None], probe: Callable[[Path], VideoMeta],
    probe_streams: Callable[[Path], StreamInventory], progress: Callable[[], None],
    commit: Callable[[Path], None],
) -> None:
    """The scanner ignores this extension; only a validated file reaches commit."""
    checkpoint()
    original_streams = probe_streams(original)
    checkpoint()
    fd, name = tempfile.mkstemp(prefix=".aniplayer-translation-", suffix=".tmp", dir=output.parent)
    os.close(fd)
    staging = Path(name)
    try:
        command = [
            ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-copyts",
            "-i", str(encoded), "-itsoffset", f"{-source_meta.start_time:.9f}", "-i", str(original),
            "-map", "0:v:0", "-map", "1:a?", "-map", "1:s?", "-map", "1:t?",
            "-map_metadata", "1", "-map_chapters", "1", *FRAME_COPY_OPTIONS,
            # ASS 字幕轨会诱使 matroska muxer 把音频提前倾泻成巨型前缀簇,
            # 音频簇落在视频索引游标之后 —— 播放器 seek 前两分钟读不到音频
            # (生产帧级实证, remux/重编码音频都无法自愈)。强制按 dts 全量
            # 交错是唯一可靠修复; SRT 转码无效。
            "-max_interleave_delta", "0",
        ]
        expected_subtitles = tuple(
            "subrip" if codec == "mov_text" else codec for codec in original_streams["subtitle"])
        for index, codec in enumerate(original_streams["subtitle"]):
            if codec == "mov_text":
                command.extend((f"-c:s:{index}", "srt"))
        command.extend(("-f", "matroska", str(staging)))
        _mux(command, checkpoint=checkpoint, progress=progress)
        checkpoint()
        staged_meta = probe(staging)
        tolerance = max(0.1, 2 / source_meta.fps)
        if (MEDIA_STORAGE_GUARD.stat_path(staging).st_size <= 0 or staged_meta.duration <= 0 or
                (staged_meta.width, staged_meta.height) != (source_meta.width, source_meta.height) or
                abs(staged_meta.duration - source_meta.duration) > tolerance):
            raise HardsubError("合成视频的分辨率或时长与原片不匹配", kind="mux")
        expected_streams = {**original_streams, "subtitle": expected_subtitles}
        if probe_streams(staging) != expected_streams:
            raise HardsubError("合成视频的音频、字幕或附件轨道与原片不匹配", kind="mux")
        checkpoint()
        commit(staging)
    finally:
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            LOG.warning("could not remove hardsub staging file", exc_info=True)

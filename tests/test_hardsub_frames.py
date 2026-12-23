"""Exercise the real FFmpeg frame pipe independently of OCR and translation."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from ab_monitor.hardsub.errors import HardsubError
from ab_monitor.hardsub.frames import FrameReader, FrameWriter, VideoMeta, build_probe_command, parse_probe_output
from ab_monitor.hardsub.publication import FRAME_COPY_OPTIONS
from ab_monitor.jobs.execution import ExecutionCanceled

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="FFmpeg is not available")


def _ffmpeg(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", *args], capture_output=True, check=True, timeout=30,
    )


def _frame_times(path: Path, *, audio: bool = False) -> list[float]:
    filter_args = ("-map", "0:a:0", "-af", "ashowinfo") if audio else (
        "-map", "0:V:0", "-vf", "showinfo=checksum=0",
    )
    process = _ffmpeg("-copyts", "-i", str(path), *filter_args, "-f", "null", "-")
    return [float(value) for value in re.findall(rb"\bpts_time:(-?[0-9.e+]+)", process.stderr)]


def test_frame_transport_keeps_vfr_timeline_and_mapped_audio_offset(tmp_path: Path) -> None:
    original = tmp_path / "vfr.mkv"
    interim = tmp_path / "edited.mp4"
    final = tmp_path / "final.mkv"
    srt = tmp_path / "source.srt"
    srt.write_text("1\n00:00:00,500 --> 00:00:01,500\nSource caption\n", encoding="utf-8")
    _ffmpeg(
        "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=24:duration=2",
        "-itsoffset", "0.25", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.75",
        "-i", str(srt), "-map", "0:v:0", "-map", "1:a:0", "-map", "2:s:0",
        "-vf", "select='gte(t,1)+not(mod(n,2))'", "-fps_mode", "vfr", "-output_ts_offset", "3",
        "-c:v", "libx264", "-c:a", "pcm_s16le", "-c:s", "srt", str(original),
    )
    meta = VideoMeta(160, 90, 18, 2, 36)
    with FrameReader("ffmpeg", original, meta, checkpoint=lambda: None) as reader, \
            FrameWriter("ffmpeg", interim, meta, checkpoint=lambda: None) as writer:
        for frame in reader.frames():
            writer.write(frame, stamp=reader.current_stamp)
    _ffmpeg(
        "-loglevel", "error", "-copyts", "-i", str(interim), "-itsoffset", "-3", "-i", str(original),
        "-map", "0:v:0", "-map", "1:a:0", "-map", "1:s:0", *FRAME_COPY_OPTIONS, str(final),
    )
    original_video = [value - 3 for value in _frame_times(original)]
    original_audio = [value - 3 for value in _frame_times(original, audio=True)]
    assert len(original_video) == 36
    assert _frame_times(final) == pytest.approx(original_video, abs=0.002)
    # Verify a random-access decode through the actual marked output as well.
    seek = _ffmpeg("-ss", "1", "-copyts", "-i", str(final), "-map", "0:V:0", "-frames:v", "1",
                   "-vf", "showinfo=checksum=0", "-f", "null", "-")
    stamps = re.findall(rb"\bpts_time:(-?[0-9.e+]+)", seek.stderr)
    assert float(stamps[0]) == pytest.approx(1.0, abs=0.002)
    assert _frame_times(final, audio=True) == pytest.approx(original_audio, abs=0.002)
    rendered_srt = _ffmpeg("-loglevel", "error", "-i", str(final), "-map", "0:s:0", "-c", "copy", "-f", "srt", "-").stdout
    assert b"00:00:00,500 --> 00:00:01,500" in rendered_srt
    assert b"Source caption" in rendered_srt


def test_sampled_decode_retains_source_indexes(tmp_path: Path) -> None:
    original = tmp_path / "frames.mp4"
    _ffmpeg("-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=80x60:rate=10:duration=1", str(original))
    meta = VideoMeta(80, 60, 10, 1, 10)
    with FrameReader("ffmpeg", original, meta, checkpoint=lambda: None, sample_stride=3) as reader:
        indexes = [reader.current_index for _frame in reader.frames()]
    assert indexes == [0, 3, 6, 9]


def test_decoder_failure_is_not_clean_eof(tmp_path: Path) -> None:
    meta = VideoMeta(160, 90, 24, 2, 48)
    with (
        FrameReader("ffmpeg", tmp_path / "missing.mp4", meta, checkpoint=lambda: None) as reader,
        pytest.raises(HardsubError, match="解码"),
    ):
        list(reader.frames())


def test_reader_cancellation_interrupts_wait_and_reaps_process(tmp_path: Path) -> None:
    # Fake decoder intentionally blocks without producing output.
    decoder = tmp_path / "blocked-decoder"
    decoder.write_text("#!/bin/sh\nsleep 60\n", encoding="utf-8")
    decoder.chmod(0o700)
    checkpoints = 0

    def cancel() -> None:
        nonlocal checkpoints
        checkpoints += 1
        if checkpoints > 1:
            raise ExecutionCanceled("canceled")

    meta = VideoMeta(80, 60, 10, 1, 10)
    with (
        FrameReader(str(decoder), tmp_path / "unused.mp4", meta, checkpoint=cancel) as reader,
        pytest.raises(ExecutionCanceled, match="canceled"),
    ):
        next(reader.frames())
    assert reader._ffmpeg.process.returncode is not None


def test_writer_cancellation_aborts_encoding_and_reaps_process(tmp_path: Path) -> None:
    import numpy as np

    meta = VideoMeta(80, 60, 10, 1, 10)

    def cancel() -> None:
        raise ExecutionCanceled("canceled")

    with (
        pytest.raises(ExecutionCanceled, match="canceled"),
        FrameWriter("ffmpeg", tmp_path / "encoded.mp4", meta, checkpoint=cancel) as writer,
    ):
        writer.write(np.zeros((60, 80, 3), dtype=np.uint8))
    assert writer._ffmpeg.process.returncode is not None


def test_probe_rotation_and_sdr_presentation_metadata() -> None:
    meta = parse_probe_output(b'''{
        "streams": [{
            "width": 720, "height": 480, "avg_frame_rate": "24000/1001", "nb_frames": "100",
            "sample_aspect_ratio": "8:9", "side_data_list": [{"rotation": -90}],
            "color_space": "smpte170m", "color_range": "tv", "color_primaries": "smpte170m",
            "color_transfer": "smpte170m"
        }],
        "format": {"duration": "5.25", "start_time": "1.25"}
    }''')
    assert (meta.width, meta.height, meta.sample_aspect) == (480, 720, "9/8")
    assert (meta.frame_count, meta.duration, meta.start_time) == (100, 5.25, 1.25)
    assert (meta.color_space, meta.color_range, meta.color_primaries, meta.color_transfer) == ("smpte170m", "tv", "smpte170m", "smpte170m")



def test_probe_normalizes_matroska_nonzero_start() -> None:
    meta = parse_probe_output(b'''{
        "streams": [{"width": 160, "height": 90, "avg_frame_rate": "24/1"}],
        "format": {"format_name": "matroska,webm", "duration": "5", "start_time": "3"}
    }''')
    assert (meta.duration, meta.start_time, meta.frame_count) == (2, 3, 48)


def test_rotated_decode_matches_probed_display_size(tmp_path: Path) -> None:
    source = tmp_path / "landscape.mp4"
    rotated = tmp_path / "rotated.mp4"
    _ffmpeg("-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10:duration=0.5", str(source))
    _ffmpeg("-loglevel", "error", "-display_rotation", "90", "-i", str(source), "-c", "copy", str(rotated))
    meta = parse_probe_output(b'''{
        "streams": [{"width": 160, "height": 90, "avg_frame_rate": "10/1", "side_data_list": [{"rotation": 90}]}],
        "format": {"duration": "0.5"}
    }''')
    output = tmp_path / "portrait.mp4"
    with (
        FrameReader("ffmpeg", rotated, meta, checkpoint=lambda: None) as reader,
        FrameWriter("ffmpeg", output, meta, checkpoint=lambda: None, timing=reader) as writer,
    ):
        for frame in reader.frames():
            assert frame.shape == (160, 90, 3)
            writer.write(frame)
    with FrameReader("ffmpeg", output, meta, checkpoint=lambda: None) as reader:
        assert len(list(reader.frames())) == 5


@pytest.mark.skipif(not shutil.which("ffprobe"), reason="FFprobe is not available")
def test_vfr_last_frame_duration_survives_mp4_intermediate(tmp_path: Path) -> None:
    source = tmp_path / "source.mkv"
    edited = tmp_path / "edited.mp4"
    final = tmp_path / "final.mkv"
    _ffmpeg(
        "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=80x60:rate=24:duration=0.42",
        "-vf", "select='not(mod(n,2))+eq(n,9)'", "-fps_mode", "vfr", "-c:v", "libx264", str(source),
    )

    def probe(path: Path) -> VideoMeta:
        result = subprocess.run(build_probe_command("ffprobe", path), capture_output=True, check=True, timeout=5)
        return parse_probe_output(result.stdout)

    meta = probe(source)
    with (
        FrameReader("ffmpeg", source, meta, checkpoint=lambda: None) as reader,
        FrameWriter("ffmpeg", edited, meta, timing=reader, checkpoint=lambda: None) as writer,
    ):
        for frame in reader.frames():
            writer.write(frame)
    _ffmpeg("-loglevel", "error", "-copyts", "-i", str(edited), *FRAME_COPY_OPTIONS, str(final))

    packets = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "V:0", "-show_entries", "packet=duration_time",
         "-of", "json", str(edited)], capture_output=True, check=True, timeout=5,
    )
    assert float(json.loads(packets.stdout)["packets"][-1]["duration_time"]) == pytest.approx(1 / 24, abs=0.002)
    assert probe(final).duration == pytest.approx(meta.duration, abs=0.002)

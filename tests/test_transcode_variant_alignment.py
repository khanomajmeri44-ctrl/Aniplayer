"""An HLS switch must work at the packet boundary, even with interleaved audio."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from ab_monitor.playback.rules import video_cache_key
from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService


def run(command: list[str]) -> str:
    result = subprocess.run(command, capture_output=True, text=True, timeout=40)
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout


def packets(executable: str, segment: Path) -> tuple[list[tuple[int, int]], list[int], list[str]]:
    # framecrc exposes packet timestamps without requiring a separate ffprobe binary.
    report = run([executable, "-nostdin", "-v", "error", "-copyts", "-i", str(segment),
                  "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-f", "framecrc", "-"])
    rows = [row.split(",") for row in report.splitlines() if row and not row.startswith("#")]
    video = [(int(row[1]), int(row[2])) for row in rows if int(row[0]) == 0]
    audio = [int(row[2]) for row in rows if int(row[0]) == 1]
    layout = [row for row in report.splitlines() if row.startswith(("#channel_layout", "#sample_rate"))]
    assert video
    return video, audio, layout


@pytest.mark.parametrize(("height", "fps", "audio", "probe"), [
    (240, "24", True, True),        # two bitrates at the same resolution
    (720, "30000/1001", True, True),  # different resolutions, fractional fps
    (480, "25", True, False),       # older metadata without audio details
    (288, "30", False, True),       # positively identified silent input
    (480, "24", False, False),      # known silent, incomplete legacy dimensions
])
def test_real_variant_switch_has_one_timeline_and_audio_format(tmp_path: Path, height, fps, audio, probe):
    executable = shutil.which("ffmpeg")
    assert executable, "The isolated playback test runtime requires FFmpeg"
    source = tmp_path / "input.mkv"
    run([executable, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
         f"testsrc2=size={height * 3 // 2}x{height}:rate={fps}:duration=5.25",
         *(["-f", "lavfi", "-i", "sine=sample_rate=44100:duration=5.25", "-c:a", "aac"] if audio else []),
         "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", str(source)])
    metadata = {"height": height, "width": height * 3 // 2}
    if probe:
        metadata.update({"has_audio": audio, "audio_codec": "aac" if audio else ""})
    elif not audio:
        metadata.pop("width")
        metadata["has_audio"] = False
    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static", ffmpeg_path=executable,
        transcode_segment_seconds=2, transcode_threads=1, transcode_multi_variant=True,
    )
    inputs = TranscodeInputs(
        video=lambda *_: {"file": {"path": source, "name": source.name, "size": source.stat().st_size}},
        metadata=lambda _: metadata, duration=lambda _: 5.25, subtitle_streams=lambda _: [],
        resolve_subtitle=lambda *_: ("file", "", ""), font_bundle=lambda _: tmp_path,
    )

    class Encoded(Exception):
        pass

    class Execute(NativeTranscodeProcessControl):
        def spawn(self, key, command, **kwargs):
            run(list(command))
            raise Encoded(key)

    control = Execute(executable=lambda: executable, directory=lambda: settings.transcode_dir)
    service = TranscodeService(configuration=lambda: settings, inputs=inputs, processes=control)
    try:
        with pytest.raises(Encoded) as completed:
            service.start_transcode_payload({"bangumi_id": 1, "episode": 1, "profile_id": "auto"})
    finally:
        service.close()
    key = completed.value.args[0]
    directory = settings.transcode_dir / key
    playlists = sorted(directory.glob("stream_*.m3u8"))
    assert len(playlists) == 2
    tracks = [[directory / entry for entry in file.read_text().splitlines() if entry.endswith(".ts")]
              for file in playlists]
    assert len(tracks[0]) == len(tracks[1]) >= 3
    last_dts = None
    for first, second in zip(*tracks, strict=True):
        video, sound, layout = packets(executable, first)
        alternate, other_sound, other_layout = packets(executable, second)
        assert video == alternate
        assert all(dts == pts for dts, pts in video)
        assert last_dts is None or last_dts < video[0][0]
        last_dts = video[-1][0]
        assert bool(sound) == audio
        assert sound == other_sound
        assert layout == other_layout
        if audio:
            assert any("stereo" in line for line in layout)
            assert any("48000" in line for line in layout)
    # Never reuse the old muxed encoding on a new start or a covering seek.
    second_height = 480 if height == 720 else height if probe else 360
    original = f"auto-t{height}-t{second_height}-encv2" + ("-source-height-v1" if probe else "")
    assert key != video_cache_key(source, original)

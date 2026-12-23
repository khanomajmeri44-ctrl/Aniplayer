"""Exercise decoder policy through the public transcode start entry point."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService


class CapturedLaunch(RuntimeError):
    """Stop at the native launch boundary; this test does not fake playable media."""


@pytest.mark.parametrize("threads", [1, 2, 4])
@pytest.mark.parametrize("mode", ["single", "multi", "subtitle_resume"])
def test_start_uses_configured_decoder_budget_without_changing_output_policy(tmp_path: Path, threads: int, mode: str):
    source = tmp_path / "Demo.mkv"
    source.write_bytes(b"preserved source")
    subtitle = tmp_path / "subtitle.srt"
    subtitle.write_text("1\n00:00:14,000 --> 00:00:18,000\nSubtitle\n")
    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache",
        static_dir=tmp_path / "static",
        ffmpeg_path=sys.executable,
        transcode_threads=threads,
        transcode_segment_seconds=2,
        transcode_preset="superfast",
        transcode_multi_variant=mode == "multi",
    )
    commands: list[list[str]] = []

    class Capture(NativeTranscodeProcessControl):
        def spawn(self, key, command, **kwargs):
            commands.append(list(command))
            raise CapturedLaunch("native launch deliberately not executed")

    control = Capture(executable=lambda: settings.ffmpeg_path, directory=lambda: settings.transcode_dir)
    inputs = TranscodeInputs(
        video=lambda *args: {"file": {"path": source, "name": source.name, "size": source.stat().st_size}},
        metadata=lambda path: {"height": 2160, "width": 3840},
        duration=lambda path: 1200,
        resolve_subtitle=lambda *args: ("file", subtitle, "srt"),
        subtitle_streams=lambda path: [],
        font_bundle=lambda path: tmp_path / "fonts",
    )
    service = TranscodeService(configuration=lambda: settings, inputs=inputs, processes=control)
    payload = {"bangumi_id": 7, "episode": 1, "file": 0, "profile_id": "auto" if mode == "multi" else "p1080"}
    if mode == "subtitle_resume":
        payload.update(subtitle_id="chosen-srt", start_time=15)
    try:
        with pytest.raises(CapturedLaunch):
            service.start_transcode_payload(payload)
        assert len(commands) == 1
        command = commands[0]
        input_index = command.index("-i")
        input_args, output_args = command[:input_index], command[input_index + 2 :]
        assert input_args[input_args.index("-threads") + 1] == str(threads)
        assert command[input_index + 1] == str(source)
        assert input_args[input_args.index("-filter_threads") + 1] == "1"
        assert input_args[input_args.index("-filter_complex_threads") + 1] == "1"
        assert output_args[output_args.index("-hls_time") + 1] == "2"
        assert output_args[output_args.index("-hls_flags") + 1] == "independent_segments+temp_file"
        assert output_args[output_args.index("-hls_playlist_type") + 1] == "event"
        if mode == "multi":
            tiers = output_args[output_args.index("-var_stream_map") + 1].split()
            assert len(tiers) >= 2
            for index in range(len(tiers)):
                assert output_args[output_args.index(f"-x264-params:v:{index}") + 1] == f"threads={threads}"
                assert output_args[output_args.index(f"-preset:v:{index}") + 1] == "superfast"
                assert output_args[output_args.index(f"-tune:v:{index}") + 1] == "zerolatency"
                assert output_args[output_args.index(f"-ac:a:{index}") + 1] == "2"
                assert output_args[output_args.index(f"-ar:a:{index}") + 1] == "48000"
                for option in ("b", "maxrate", "bufsize", "g", "keyint_min", "force_key_frames"):
                    assert output_args.count(f"-{option}:v:{index}") == 1
        else:
            assert output_args[output_args.index("-threads") + 1] == str(threads)
            assert output_args[output_args.index("-x264-params") + 1] == f"threads={threads}"
            assert output_args[output_args.index("-b:v") + 1] == "3000k"
            assert output_args[output_args.index("-preset") + 1] == "superfast"
        if mode == "subtitle_resume":
            assert input_args[input_args.index("-ss") + 1] == "14.000"
            assert "subtitle.srt" in output_args[output_args.index("-vf") + 1]
        else:
            assert "-ss" not in input_args
        assert control.active_handles() == ()
        assert service.active_keys() == set()
        assert source.read_bytes() == b"preserved source"
    finally:
        service.close()

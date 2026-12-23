"""CJK font runtime changes must not serve old missing-glyph burned frames."""
from __future__ import annotations

import sys

import pytest
from ab_monitor.playback import transcoding
from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService


class LaunchCaptured(RuntimeError):
    pass


@pytest.mark.parametrize("codec", ["ass", "ssa", "srt", "subrip", "hdmv_pgs_subtitle", "legacy_image", None])
def test_start_versions_only_text_burn_results_without_deleting_old_cache(tmp_path, monkeypatch, codec):
    source = tmp_path / "source.mkv"
    source.write_bytes(b"source untouched")
    subtitle = tmp_path / "subtitle.ass"
    subtitle.write_text("fixture subtitle")
    settings = TranscodeConfiguration(
        transcode_dir=tmp_path / "cache", static_dir=tmp_path / "static",
        ffmpeg_path=sys.executable, transcode_threads=1,
    )
    old_output = settings.transcode_dir / ("e" * 64) / "seg_00000.ts"
    old_output.parent.mkdir(parents=True)
    old_output.write_bytes(b"old output preserved")
    variants: list[str] = []
    real_key = transcoding.video_cache_key

    def key(path, variant=None):
        if variant is not None:
            variants.append(variant)
        return real_key(path, variant)

    monkeypatch.setattr(transcoding, "video_cache_key", key)
    commands: list[list[str]] = []

    class Capture(NativeTranscodeProcessControl):
        def spawn(self, key, command, **kwargs):
            commands.append(list(command))
            raise LaunchCaptured

    processes = Capture(executable=lambda: settings.ffmpeg_path, directory=lambda: settings.transcode_dir)
    inputs = TranscodeInputs(
        video=lambda *args: {"file": {"path": source, "name": source.name, "size": source.stat().st_size}},
        metadata=lambda path: {"height": 480, "width": 848}, duration=lambda path: 300,
        resolve_subtitle=lambda *args: ("stream", 2, codec) if codec == "hdmv_pgs_subtitle" else ("file", subtitle, codec),
        subtitle_streams=lambda path: [{"stream_index": 2, "codec": "hdmv_pgs_subtitle"}],
        font_bundle=lambda path: tmp_path / "fonts",
    )
    service = TranscodeService(configuration=lambda: settings, inputs=inputs, processes=processes)
    payload = {"bangumi_id": 7, "episode": 1, "quality_height": 480}
    if codec == "legacy_image":
        payload["subtitle_stream"] = 2
    elif codec is not None:
        payload["subtitle_id"] = "chosen"
    try:
        with pytest.raises(LaunchCaptured):
            service.start_transcode_payload(payload)
        assert variants
        text_burn = codec in {"ass", "ssa", "srt", "subrip"}
        assert ("cjk2" in variants[-1].split("-")) is text_burn
        if codec in {"hdmv_pgs_subtitle", "legacy_image"}:
            assert "[0:v:0][0:2]overlay" in commands[0][commands[0].index("-filter_complex") + 1]
        assert old_output.read_bytes() == b"old output preserved"
        assert source.read_bytes() == b"source untouched"
        assert service.active_keys() == set()
    finally:
        service.close()

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest
from ab_monitor.media_input import MediaInputChanged
from ab_monitor.media_storage import MediaStorageGuard
from ab_monitor.playback.embedded import EmbeddedMediaService
from ab_monitor.playback.files import GuardedMediaFiles
from ab_monitor.playback.font_rules import subtitle_font_catalog_stamp
from ab_monitor.playback.inspection import PlaybackInspection
from ab_monitor.playback.probe import MediaProbeService
from ab_monitor.playback.rules import video_cache_key


def _owners(root, ffmpeg, ffprobe, cache=None):
    settings = SimpleNamespace(ffmpeg_path=ffmpeg, ffprobe_path=ffprobe,
                               static_dir=root / "static", transcode_dir=root / "transcodes")
    guard = MediaStorageGuard()
    files = GuardedMediaFiles(guard)
    inspection = PlaybackInspection()
    media = MediaProbeService(configuration=lambda: settings, cache=cache, probe=guard,
                              files=files, inspection=inspection)
    embedded = EmbeddedMediaService(configuration=lambda: settings, cache=cache,
                                    ensure_media_file_path=lambda path: path,
                                    timestamp=lambda: "fixture", files=files, probe=guard,
                                    commands=guard, inspection=inspection)
    return media, embedded


@pytest.mark.parametrize("consumer", ["metadata", "assets", "font-bundle", "font-bundle-moved"])
def test_real_probe_and_font_extraction_keep_the_selected_media(tmp_path, monkeypatch, consumer):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not (ffmpeg and ffprobe and os.name == "posix"):
        pytest.skip("requires FFmpeg, FFprobe and inherited descriptors")
    active, alternate, parked = (tmp_path / key for key in ("active", "alternate", "parked"))
    for directory, size, name, font_data in (
        (active, "160x90", "selected", b"font-A"),
        (alternate, "320x180", "alternative", b"font-B"),
    ):
        directory.mkdir()
        subtitle = directory / "track.srt"
        subtitle.write_text("1\n00:00:00,000 --> 00:00:01,000\nhello\n")
        font = directory / "font.ttf"
        font.write_bytes(font_data)
        subprocess.run([
            ffmpeg, "-v", "error", "-f", "lavfi", "-i", f"color=s={size}:r=1:d=2",
            "-i", str(subtitle), "-map", "0:v", "-map", "1:s", "-c:v", "mpeg4", "-c:s", "srt",
            "-metadata:s:s:0", f"title={name}", "-attach", str(font),
            "-metadata:s:t:0", "mimetype=application/x-truetype-font", str(directory / "episode.mkv"),
        ], capture_output=True, check=True, timeout=12)
    entries = {}
    cache = SimpleNamespace(get=lambda ns, key, _ttl: entries.get((ns, key)),
                            set=lambda ns, key, value: entries.__setitem__((ns, key), value))
    metadata, embedded = _owners(tmp_path, ffmpeg, ffprobe, cache)
    real_run = subprocess.run
    selected = active / "episode.mkv"
    key = video_cache_key(selected)
    entries["video_meta", key] = {"width": 999, "codec_name": "incorrect", "pix_fmt": "wrong", "audio_codec": "", "audio_tracks": []}
    entries["embedded_subtitles", f"{key}:subtitle-assets-v3"] = {"subtitles": [{"title": "incorrect"}], "fonts": []}
    fonts = tmp_path / "static/fonts"
    fonts.mkdir(parents=True)
    stamp = subtitle_font_catalog_stamp(fonts)
    legacy = hashlib.sha256(f"{key}\0{stamp}\0font-bundle-v2".encode()).hexdigest()
    old_marker = tmp_path / "transcodes/subtitle-fonts" / legacy / ".complete.json"
    old_marker.parent.mkdir(parents=True)
    old_marker.write_text("{}")
    binary = ffmpeg if consumer.startswith("font-bundle") else ffprobe
    starts = []

    def replace_during_process(command, **kwargs):
        if command[0] != binary:
            return real_run(command, **kwargs)
        starts.append(command)
        active.rename(parked)
        alternate.rename(active)
        try:
            return real_run(command, **kwargs)
        finally:
            if consumer != "font-bundle-moved":
                active.rename(alternate)
                parked.rename(active)

    monkeypatch.setattr(subprocess, "run", replace_during_process)
    if consumer == "metadata":
        assert metadata.video_metadata(selected)["width"] == 160
        assert metadata.video_metadata(selected)["width"] == 160
    elif consumer == "assets":
        assert embedded.embedded_subtitle_assets(selected)["subtitles"][0]["title"] == "selected"
        assert embedded.embedded_subtitle_assets(selected)["subtitles"][0]["title"] == "selected"
    else:
        bundle = embedded.ensure_subtitle_font_bundle(selected)
        if consumer == "font-bundle-moved":
            assert bundle == tmp_path / "static/fonts"
            assert list((tmp_path / "transcodes/subtitle-fonts").rglob(".complete.json")) == [old_marker]
        else:
            assert next(bundle.glob("att-*-font.ttf")).read_bytes() == b"font-A"
            assert embedded.ensure_subtitle_font_bundle(selected) == bundle
    assert len(starts) == 1
    assert entries["video_meta", key]["width"] == 999 and old_marker.read_text() == "{}"


@pytest.mark.parametrize("consumer", ["metadata", "assets"])
def test_probe_cache_hit_rechecks_media_after_read(tmp_path, consumer):
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"selected")

    def read(_namespace, _key, _ttl):
        newer = tmp_path / "newer.mkv"
        newer.write_bytes(b"different")
        newer.replace(media)
        return {"duration": 29, "width": 120, "height": 90, "codec_name": "h264", "pix_fmt": "yuv420p",
                "audio_codec": "", "audio_tracks": [], "subtitles": [], "fonts": []}

    cache = SimpleNamespace(get=read, set=lambda *_: pytest.fail("changed input cannot publish cache"))
    metadata, embedded = _owners(tmp_path, "ffmpeg", "ffprobe", cache)
    load = metadata.video_metadata if consumer == "metadata" else embedded.embedded_subtitle_assets
    with pytest.raises(MediaInputChanged):
        load(media)

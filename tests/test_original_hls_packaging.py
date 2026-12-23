"""Original packaging crosses the real start owner without pretending to decode."""
import json
import sys
import time

import pytest
from ab_monitor.playback.files import media_file_version
from ab_monitor.playback.rules import video_cache_key
from ab_monitor.playback.transcode_mounts import HLS_MOUNT_SOURCE, TranscodeMounts
from ab_monitor.playback.transcode_process_control import NativeTranscodeProcessControl
from ab_monitor.playback.transcoding import TranscodeConfiguration, TranscodeInputs, TranscodeService


class CapturedLaunch(RuntimeError):
    pass


def original_service(tmp_path, metadata=None, hls_mounts=None):
    source = tmp_path / 'original.mp4'
    source.write_bytes(b'preserved source')
    config = TranscodeConfiguration(transcode_dir=tmp_path/'cache', static_dir=tmp_path/'static',
                                    ffmpeg_path=sys.executable, transcode_segment_seconds=2)
    launches = []
    class Capture(NativeTranscodeProcessControl):
        def spawn(self, key, command, **kwargs):
            launches.append((key, command))
            raise CapturedLaunch()
    control = Capture(executable=lambda: config.ffmpeg_path, directory=lambda: config.transcode_dir)
    def selected_video(*_args):
        observed = source.stat()
        return {'file': {'path': source, 'name': source.name, 'size': observed.st_size,
                         '_stream_version': media_file_version(observed)}}

    inputs = TranscodeInputs(video=selected_video,
                             metadata=lambda path: metadata or {'width': 1920, 'height': 1080, 'codec_name': 'h264', 'pix_fmt': 'yuv420p', 'audio_codec': 'aac'},
                             duration=lambda path: 1200, resolve_subtitle=lambda *args: ('file', tmp_path/'subtitle.srt', 'srt'),
                             subtitle_streams=lambda path: [], font_bundle=lambda path: tmp_path/'fonts')
    service = TranscodeService(configuration=lambda: config, inputs=inputs, processes=control, hls_mounts=hls_mounts)
    return service, launches, source


def test_reopening_unidentified_hls_uses_new_bound_cache_and_preserves_old_files(tmp_path):
    mount_key = "a" * 64
    mounts = TranscodeMounts(
        lambda: [{"id": 7, "host_path": str(tmp_path), "mount_type": "smb"}],
        lambda _root_id, _base: mount_key,
    )
    service, launches, source = original_service(tmp_path, hls_mounts=mounts)
    request = {"bangumi_id": 7, "episode": 1, "packaging": "original-hls"}
    try:
        with pytest.raises(CapturedLaunch):
            service.start_transcode_payload(request)
        old_key = launches[0][0]
        old_dir, playlist, old_status, _ = service.transcode_paths(old_key)
        playlist.write_text("#EXTM3U\n#EXTINF:1200,\nseg_0.ts\n#EXT-X-ENDLIST\n", encoding="utf-8")
        segment = old_dir / "seg_0.ts"
        segment.write_bytes(b"historical bytes")
        old_status.write_text(json.dumps({
            "status": "ready", "ready": True, "source": {"duration": 1200, "start_time": 0},
        }), encoding="utf-8")
        before = old_status.read_bytes()

        with pytest.raises(CapturedLaunch):
            service.start_transcode_payload(request)
        new_key = launches[1][0]
        assert new_key != old_key
        assert segment.read_bytes() == b"historical bytes" and old_status.read_bytes() == before
        bound = service.sessions.read_persisted_status(new_key)
        assert bound[HLS_MOUNT_SOURCE] == {"root_id": 7, "path": str(source), "mount_key": mount_key}
        assert HLS_MOUNT_SOURCE not in service.read_transcode_status(new_key)
    finally:
        service.close()


def test_original_packaging_copies_both_streams_and_keeps_zero_source_origin(tmp_path):
    service, launches, source = original_service(tmp_path)
    try:
        with pytest.raises(CapturedLaunch):
            service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'packaging': 'original-hls', 'start_time': 75})
        _key, command = launches[0]
        assert command[command.index('-c:v')+1] == 'copy'
        assert command[command.index('-c:a')+1] == 'copy'
        assert '-ss' not in command and '-vf' not in command and '-crf' not in command
        assert command[command.index('-hls_playlist_type')+1] == 'event'
        status = service._read_transcode_status(_key)
        assert status['source']['start_time'] == 0
        assert status['quality']['packaging'] == 'original-hls'
        assert status['quality']['height'] == 1080
        assert source.read_bytes() == b'preserved source'
    finally:
        service.close()


@pytest.mark.parametrize('extra', [{'profile_id': 'p720'}, {'quality_height': 720}, {'subtitle_id': 'selected'}, {'subtitle_stream': 2}])
def test_original_packaging_rejects_conflicting_transform_before_launch(tmp_path, extra):
    service, launches, _source = original_service(tmp_path)
    try:
        with pytest.raises(ValueError, match='original'):
            service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'packaging': 'original-hls', **extra})
        assert launches == []
    finally:
        service.close()


@pytest.mark.parametrize('metadata', [{'codec_name': 'hevc', 'pix_fmt': 'yuv420p', 'audio_codec': 'aac'},
                                      {'codec_name': 'h264', 'pix_fmt': 'yuv420p10le', 'audio_codec': 'aac'},
                                      {'codec_name': 'h264', 'pix_fmt': 'yuv420p', 'audio_codec': 'flac'}])
def test_original_packaging_rejects_unsupported_browser_streams(tmp_path, metadata):
    service, launches, _source = original_service(tmp_path, metadata)
    try:
        with pytest.raises(ValueError, match='original'):
            service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'packaging': 'original-hls'})
        assert launches == []
    finally:
        service.close()


def test_original_packaging_uses_a_separate_cache_identity(tmp_path):
    service, launches, _source = original_service(tmp_path)
    try:
        for extra in ({}, {'packaging': 'original-hls'}):
            with pytest.raises(CapturedLaunch):
                service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, **extra})
        assert len(launches) == 2 and launches[0][0] != launches[1][0]
    finally:
        service.close()


def test_fixed_packaging_never_reuses_or_removes_the_old_headerless_cache(tmp_path):
    service, launches, source = original_service(tmp_path)
    old_key = video_cache_key(source, 'original-hls-v1')
    old_directory = service.settings.transcode_dir/old_key
    old_directory.mkdir(parents=True)
    marker = old_directory/'previous-output.ts'
    marker.write_bytes(b'keep previous viewers and cache intact')
    try:
        with pytest.raises(CapturedLaunch):
            service.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'packaging': 'original-hls'})
        assert launches[0][0] != old_key
        assert marker.read_bytes() == b'keep previous viewers and cache intact'
    finally:
        service.close()


def completed_packaging(service, key):
    # ENDLIST makes playback ready before the watcher has verified the input
    # and published its final status. Wait for that separate write as well.
    deadline = time.monotonic() + 15
    while True:
        persisted = service.sessions.read_persisted_status(key)
        if persisted.get("status") in {"ready", "failed", "error", "stopped"}:
            break
        if time.monotonic() >= deadline:
            pytest.fail(f"Packaging did not finish: {persisted.get('status')}")
        time.sleep(0.1)
    assert persisted["status"] == "ready", persisted
    public = service.read_transcode_status(key)
    assert public["status"] == "ready" and public["ready"], public
    return public, persisted


@pytest.mark.parametrize("managed_smb", [False, True])
def test_real_original_hls_preserves_all_video_frames_and_reuses_the_complete_timeline(tmp_path, managed_smb):
    import hashlib
    import shutil
    import subprocess
    from dataclasses import replace

    executable = shutil.which('ffmpeg')
    assert executable, 'real packaging check requires FFmpeg'
    service, _launches, source = original_service(tmp_path)
    service.close()
    generated = subprocess.run([executable, '-v', 'error', '-nostdin', '-y', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=12',
                                '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=48000', '-t', '8', '-c:v', 'libx264',
                                '-threads', '1', '-g', '24', '-c:a', 'aac', str(source)], capture_output=True, timeout=20)
    assert generated.returncode == 0, generated.stderr.decode()
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    config = replace(service.settings, ffmpeg_path=executable)
    inputs = replace(
        service.inputs, duration=lambda path: 8.0,
        metadata=lambda path: {'width': 320, 'height': 180, 'codec_name': 'h264', 'pix_fmt': 'yuv420p', 'audio_codec': 'aac'},
    )
    mount_key = "a" * 64
    mounts = TranscodeMounts(
        lambda: [{"id": 7, "host_path": str(tmp_path), "mount_type": "smb"}],
        lambda _root_id, _base: mount_key,
    ) if managed_smb else None
    actual = TranscodeService(configuration=lambda: config, inputs=inputs, hls_mounts=mounts)
    try:
        started = actual.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'packaging': 'original-hls', 'start_time': 3.4})
        key = started['key']
        final, persisted = completed_packaging(actual, key)
        assert final['source']['start_time'] == 0
        assert final['quality']['height'] == 180
        generation = persisted['_hls_generation']
        assert started['playlist_url'] == final['playlist_url'] == f'/api/transcode/hls/{key}/index.m3u8?generation={generation}'
        assert '_hls_generation' not in final and len(generation) == 32
        if managed_smb:
            assert "_input_source" not in persisted and HLS_MOUNT_SOURCE not in final
            assert persisted[HLS_MOUNT_SOURCE] == {"root_id": 7, "path": str(source), "mount_key": mount_key}
            mount_key = "b" * 64
            changed = actual.read_transcode_status(key)
            assert not changed["ready"] and changed["error_code"] == "source_changed"
            mount_key = "a" * 64
        playlist = config.transcode_dir/key/'index.m3u8'
        assert '#EXT-X-ENDLIST' in playlist.read_text()
        def video_hashes(path):
            result = subprocess.run([executable, '-v', 'error', '-i', str(path), '-map', '0:v:0', '-an', '-f', 'framemd5', '-'],
                                    capture_output=True, text=True, timeout=15)
            assert result.returncode == 0, result.stderr
            return [line.split(',')[-1].strip() for line in result.stdout.splitlines() if not line.startswith('#')]
        original = video_hashes(source)
        assert len(original) == 96
        assert video_hashes(playlist) == original, 'packaging changed, dropped, or reordered real decoded source frames'
        reused = actual.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'packaging': 'original-hls', 'start_time': 5})
        assert reused['key'] == key and reused['source']['start_time'] == 0
        assert reused['playlist_url'] == final['playlist_url']
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
        assert actual.processes.active_handles() == ()
        playlist.replace(tmp_path / 'previous-manifest.m3u8')
        rebuilt = actual.start_transcode_payload({'bangumi_id': 7, 'episode': 1, 'packaging': 'original-hls'})
        assert rebuilt['key'] == key and rebuilt['playlist_url'] != final['playlist_url']
        assert rebuilt['playlist_url'].startswith(f'/api/transcode/hls/{key}/index.m3u8?generation=')
    finally:
        actual.close()


def test_explicit_audio_stream_maps_the_requested_input_and_isolates_cache(tmp_path):
    service, launches, _source = original_service(tmp_path, {
        'width': 1920, 'height': 1080, 'codec_name': 'h264', 'pix_fmt': 'yuv420p',
        'audio_codec': 'flac', 'audio_tracks': [
            {'stream_index': 1, 'codec': 'flac'}, {'stream_index': 3, 'codec': 'aac'},
        ],
    })
    base = {'bangumi_id': 7, 'episode': 1}
    try:
        for extra in ({}, {'audio_stream': 1}, {'audio_stream': 3}, {'audio_stream': 3, 'packaging': 'original-hls'}):
            with pytest.raises(CapturedLaunch):
                service.start_transcode_payload({**base, **extra})
        assert len({key for key, _ in launches}) == 4
        for (key, command), expected in zip(launches, [None, 1, 3, 3], strict=True):
            assert ('0:a:0?' if expected is None else f'0:{expected}') in command
            assert service.read_transcode_status(key)['source'].get('audio_stream') == expected
        assert launches[-1][1][launches[-1][1].index('-c:v') + 1] == 'copy'
        for invalid in (True, '3', -1, 0, 2):
            with pytest.raises(ValueError, match='音轨'):
                service.start_transcode_payload({**base, 'audio_stream': invalid})
        assert len(launches) == 4
    finally:
        service.close()


def test_real_hls_plays_selected_audio_in_copy_and_adaptive_outputs(tmp_path):
    import shutil
    import subprocess
    from array import array
    from dataclasses import replace
    from itertools import pairwise
    from types import SimpleNamespace

    from ab_monitor.playback.probe import MediaProbeService

    executable, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not executable or not ffprobe:
        pytest.skip("FFmpeg and ffprobe are required to decode and identify the selected track")

    fixture, _launches, source = original_service(tmp_path)
    fixture.close()
    subprocess.run([
        executable, "-v", "error", "-nostdin", "-y",
        "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12",
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000",
        "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000",
        "-map", "0:v", "-map", "1:a", "-map", "2:a", "-t", "6",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "1", "-g", "24",
        "-c:a", "aac", "-metadata:s:a:0", "language=jpn", "-metadata:s:a:1", "language=eng",
        str(source),
    ], check=True, capture_output=True, timeout=20)
    probe = MediaProbeService(configuration=lambda: SimpleNamespace(ffprobe_path=ffprobe), cache=None)
    config = replace(fixture.settings, ffmpeg_path=executable, transcode_threads=1)
    inputs = replace(fixture.inputs, metadata=probe.video_metadata, duration=probe.video_duration_seconds)
    actual = TranscodeService(configuration=lambda: config, inputs=inputs)

    def get_playlists(extra):
        key = actual.start_transcode_payload({"bangumi_id": 7, "episode": 1, **extra})["key"]
        status, _ = completed_packaging(actual, key)
        assert status["source"].get("audio_stream") == extra.get("audio_stream")
        directory = config.transcode_dir / key
        playlist = directory / "index.m3u8"
        variants = [directory / line for line in playlist.read_text().splitlines() if line.endswith(".m3u8")]
        return variants or [playlist]

    def tone_frequency(playlist):
        result = subprocess.run([
            executable, "-v", "error", "-i", str(playlist), "-map", "0:a:0", "-ss", "1", "-t", "1",
            "-ac", "1", "-ar", "48000", "-f", "s16le", "-",
        ], check=True, capture_output=True, timeout=15)
        samples = array("h", result.stdout)
        assert len(samples) == 48000
        return sum(left <= 0 < right for left, right in pairwise(samples))

    try:
        tracks = probe.video_metadata(source)["audio_tracks"]
        assert [(track["stream_index"], track["language"]) for track in tracks] == [(1, "jpn"), (2, "eng")]
        assert abs(tone_frequency(get_playlists({})[0]) - 440) < 5
        assert abs(tone_frequency(get_playlists({"audio_stream": 2, "packaging": "original-hls"})[0]) - 880) < 5
        variants = get_playlists({"audio_stream": 2, "profile_id": "auto"})
        assert len(variants) == 2
        for variant in variants:
            assert abs(tone_frequency(variant) - 880) < 5
        assert actual.processes.active_handles() == ()
    finally:
        actual.close()

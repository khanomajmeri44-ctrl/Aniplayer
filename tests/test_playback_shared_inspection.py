"""The two cold playback reads must share actual guarded subprocess work."""

import json
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from ab_monitor.media_storage import MediaStorageBusy, MediaStorageGuard, MediaStorageHang
from ab_monitor.playback.embedded import EmbeddedMediaService
from ab_monitor.playback.files import GuardedMediaFiles
from ab_monitor.playback.inspection import PlaybackInspection
from ab_monitor.playback.probe import MediaProbeService
from ab_monitor.playback.sources import PlaybackSourcesService


@pytest.mark.parametrize("returncode", [0, 1])
def test_cold_metadata_and_subtitle_catalog_share_one_guarded_process(tmp_path, monkeypatch, returncode):
    media = (tmp_path / "video.mkv").resolve()
    media.write_bytes(b"owned test media")
    entered, second, release = threading.Event(), threading.Event(), threading.Event()
    commands = []
    raw = {
        "format": {"duration": "60.5"},
        "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le",
             "profile": "Main 10", "width": 3840, "height": 2160},
            {"index": 1, "codec_type": "audio", "codec_name": "flac"},
            {"index": 2, "codec_type": "subtitle", "codec_name": "ass",
             "tags": {"title": "简体", "language": "zh-cn"}, "disposition": {"default": 1}},
            {"index": 3, "codec_type": "attachment", "codec_name": "ttf", "extradata_size": 4,
             "tags": {"filename": "font.ttf", "mimetype": "font/ttf"}},
        ],
    }

    def process(command, **kwargs):
        commands.append(command)
        entered.set()
        assert release.wait(3)
        return subprocess.CompletedProcess(command, returncode, json.dumps(raw).encode(), b"")

    class Guard(MediaStorageGuard):
        def resolve_path(self, *args, **kwargs):
            if threading.current_thread().name == "catalog-reader":
                second.set()
            return super().resolve_path(*args, **kwargs)

    monkeypatch.setattr(subprocess, "run", process)  # Only the slow external process is doubled.
    guard = Guard()
    files = GuardedMediaFiles(guard)
    settings = SimpleNamespace(ffprobe_path="ffprobe", downloads_host=tmp_path, path_aliases={})
    sources = PlaybackSourcesService(configuration=lambda: settings, status=lambda _: None,
        refresh=lambda **_: None, validator=lambda _: False, files=files)
    inspection = PlaybackInspection()
    metadata = MediaProbeService(configuration=lambda: settings, cache=None, probe=guard, files=files, inspection=inspection)
    embedded = EmbeddedMediaService(configuration=lambda: settings, cache=None, probe=guard,
                                    ensure_media_file_path=sources.ensure_media_file_path,
                                    timestamp=lambda: "fixed", files=files, inspection=inspection)
    with ThreadPoolExecutor(max_workers=1) as executor:
        first = executor.submit(metadata.video_metadata, media)
        assert entered.wait(2)
        result = []
        worker = threading.Thread(name="catalog-reader", target=lambda: result.append(embedded.embedded_subtitle_assets(media)))
        worker.start()
        try:
            assert second.wait(2)
        finally:
            release.set()
        worker.join(3)
        assert not worker.is_alive()
        meta = first.result(timeout=3)
    if not returncode:
        assert len(commands) == 1, "Cold parallel requests must not serialize two FFprobe processes"
    fields = commands[0][commands[0].index("-show_entries") + 1]
    assert "format=duration" in fields
    for field in ("index", "codec_type", "codec_name", "pix_fmt", "profile", "width", "height", "extradata_size"):
        assert field in fields.split("stream=")[1].split(":")[0].split(",")
    assert "stream_tags=language,title,filename,mimetype" in fields
    assert "stream_disposition=default,forced,hearing_impaired,visual_impaired,comment,descriptions" in fields
    if returncode:
        assert meta == {} and result == [{"subtitles": [], "fonts": []}]
    else:
        assert (meta["duration"], meta["height"], meta["audio_codec"], meta["pix_fmt"]) == (60.5, 2160, "flac", "yuv420p10le")
        assets = result[0]
        assert assets["subtitles"][0]["stream_index"] == 2
        assert assets["subtitles"][0]["language_code"] == "zh-cn"
        assert assets["subtitles"][0]["disposition"] == {"default": True}
        assert assets["fonts"][0]["name"] == "font.ttf"
        assert media.read_bytes() == b"owned test media"


@pytest.mark.parametrize("bad", [b"not json", b"[]", None,
                               b'{"raw":' + b'[' * 20000 + b'0' + b']' * 20000 + b'}'])
def test_malformed_success_is_not_kept_for_a_later_reader(tmp_path, bad):
    calls = []
    def probe(command, path, timeout):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, bad, b"")
    port = SimpleNamespace(run_probe=probe)
    inspection = PlaybackInspection()
    for _ in range(2):
        inspection.read("ffprobe", tmp_path / "file", "stat-key", probe=port, timeout=1)
    assert len(calls) == 2


def test_handoff_does_not_outlive_stat_identity_binary_or_short_lifetime(tmp_path):
    now = [0.0]
    calls = []
    def probe(command, path, timeout):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, b'{"streams":[]}', b"")
    port = SimpleNamespace(run_probe=probe)
    inspection = PlaybackInspection(clock=lambda: now[0])
    def read(binary="ffprobe", identity="initial"):
        return inspection.read(binary, tmp_path / "file", identity, probe=port, timeout=1)
    read()
    read()
    assert len(calls) == 1
    read(identity="replaced-file-stat")
    read(binary="new-ffprobe")
    assert len(calls) == 3
    now[0] = 31
    read()
    assert len(calls) == 4


def test_runtime_assembles_one_inspection_for_both_playback_consumers(tmp_path):
    from ab_monitor.integrations.legacy import build_runtime
    from test_metadata_callers import config_for
    runtime = build_runtime(config_for(tmp_path), compatibility=False)
    try:
        assert runtime.media_probe.inspection is runtime.embedded_media.inspection
        assert runtime.media_probe.probe is runtime.embedded_media.probe
        assert runtime.playback_sources.files.guard is runtime.media_probe.probe
        assert runtime.embedded_media.files.guard is runtime.media_probe.probe
    finally:
        runtime.close()


def test_large_probe_output_is_returned_but_not_retained(tmp_path):
    output = json.dumps({"streams": [], "tag": "x" * (512 * 1024)}).encode()
    calls = []
    def probe(command, path, timeout):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, output, b"")
    port = SimpleNamespace(run_probe=probe)
    inspection = PlaybackInspection()
    for _ in range(2):
        assert inspection.read("ffprobe", tmp_path / "file", "key", probe=port, timeout=1).stdout == output
    assert len(calls) == 2


def test_old_raw_observations_are_evicted_while_recent_readers_reuse_them(tmp_path):
    calls = []
    def probe(command, path, timeout):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0, b'{"streams":[]}', b"")
    port = SimpleNamespace(run_probe=probe)
    inspection = PlaybackInspection()
    for index in range(65):
        inspection.read("ffprobe", tmp_path / str(index), str(index), probe=port, timeout=1)
    inspection.read("ffprobe", tmp_path / "64", "64", probe=port, timeout=1)
    assert len(calls) == 65
    inspection.read("ffprobe", tmp_path / "0", "0", probe=port, timeout=1)
    assert len(calls) == 66


def test_authenticated_cold_http_entry_points_share_probe_after_real_path_checks(tmp_path, monkeypatch):
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from runtime_test_support import graph_for, publish_catalog_snapshot
    from test_metadata_callers import config_for
    media = tmp_path / "episode.mkv"
    media.write_bytes(b"owned local HTTP regression media")
    entered, validating, release = threading.Event(), threading.Event(), threading.Event()
    commands = []
    raw = {"format": {"duration": "60"}, "streams": [
        {"index": 0, "codec_type": "video", "codec_name": "hevc", "pix_fmt": "yuv420p10le", "height": 2160, "width": 3840},
        {"index": 1, "codec_type": "audio", "codec_name": "flac"},
        {"index": 2, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "zh-cn"}},
    ]}
    def process(command, **kwargs):
        commands.append(command)
        entered.set()
        assert release.wait(5)
        return subprocess.CompletedProcess(command, 0, json.dumps(raw).encode(), b"")
    with TestClient(create_app(config_for(tmp_path)), base_url="http://testserver") as client:
        runtime = client.app.state.runtime
        graph_for(runtime).settings.downloads_host = tmp_path
        publish_catalog_snapshot(runtime, {"items": [{"id": 7, "title": "Controlled",
            "local": {"paths": [str(tmp_path)], "files": [{"kind": "video", "completed": True,
                "episode": 1, "relative": media.name}]}}]})
        guard = runtime.media_probe.probe
        resolve = guard.resolve_path
        def observing_resolve(*args, **kwargs):
            if entered.is_set():
                validating.set()
            return resolve(*args, **kwargs)
        monkeypatch.setattr(guard, "resolve_path", observing_resolve)
        query = "?bangumi_id=7&episode=1&file=0"
        assert client.get("/api/video/meta" + query).status_code == 401
        assert client.get("/api/subtitles" + query).status_code == 401
        assert commands == []
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "test-password"}).status_code == 200
        monkeypatch.setattr(subprocess, "run", process)
        with ThreadPoolExecutor(max_workers=2) as executor:
            metadata = executor.submit(client.get, "/api/video/meta" + query)
            assert entered.wait(3)
            subtitles = executor.submit(client.get, "/api/subtitles" + query)
            try:
                assert validating.wait(3)
            finally:
                release.set()
            meta, catalog = metadata.result(timeout=5), subtitles.result(timeout=5)
        assert meta.status_code == catalog.status_code == 200
        assert meta.json()["file"]["height"] == 2160
        assert meta.json()["file"]["audio_codec"] == "flac"
        assert catalog.json()["subtitles"][0]["codec"] == "ass"
        assert len(commands) == 1
        assert media.read_bytes() == b"owned local HTTP regression media"


def test_bad_deep_output_wakes_the_actual_joined_reader(tmp_path, monkeypatch):
    entered, joined, release = threading.Event(), threading.Event(), threading.Event()
    output = b'{"raw":' + b'[' * 20000 + b'0' + b']' * 20000 + b'}'
    def probe(command, path, timeout):
        entered.set()
        assert release.wait(3)
        return subprocess.CompletedProcess(command, 0, output, b"")
    port = SimpleNamespace(run_probe=probe)
    inspection = PlaybackInspection()
    def read():
        return inspection.read("ffprobe", tmp_path / "file", "key", probe=port, timeout=2)
    with ThreadPoolExecutor(max_workers=2) as executor:
        owner = executor.submit(read)
        assert entered.wait(1)
        flight = next(iter(inspection._active.values()))
        wait = flight.done.wait
        def observed_wait(timeout):
            joined.set()
            return wait(timeout)
        monkeypatch.setattr(flight.done, "wait", observed_wait)
        follower = executor.submit(read)
        try:
            assert joined.wait(1)
        finally:
            release.set()
        assert owner.result(timeout=1).stdout == output
        assert follower.result(timeout=1).stdout == output
        assert flight.done.is_set()
        assert not inspection._active and not inspection._completed


@pytest.mark.parametrize('probe_error', [False, True])
def test_inspection_evidence_is_visible_with_production_uvicorn_logging(probe_error):
    """The deployed CLI must expose probe vs handoff without changing root logging."""
    import os
    import sys
    from pathlib import Path

    script = r'''
import logging.config
import subprocess
import sys
import sys
from pathlib import Path
from types import SimpleNamespace
from uvicorn.config import LOGGING_CONFIG
from ab_monitor.playback.inspection import PlaybackInspection
logging.config.dictConfig(LOGGING_CONFIG)
assert logging.getLogger().getEffectiveLevel() == logging.WARNING
calls = []
failed = sys.argv[1] == 'error'
def read(command, path, timeout):
    calls.append(command)
    if failed:
        raise RuntimeError('private-token-and-media-failure')
    return subprocess.CompletedProcess(command, 0, b'{"streams":[]}', b'')
owner = PlaybackInspection()
port = SimpleNamespace(run_probe=read)
for _ in range(2):
    try:
        owner.read('ffprobe', Path('/private/nas/secret-source.mkv'), 'safe-stat-key', probe=port, timeout=1)
    except RuntimeError:
        assert failed
assert len(calls) == (2 if failed else 1)
'''
    environment = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / 'backend'))
    run = subprocess.run([sys.executable, '-c', script, 'error' if probe_error else 'success'], capture_output=True, text=True,
                         env=environment, timeout=5, check=True)
    assert run.stderr.count('Playback inspection probe key=safe-stat-key') == (2 if probe_error else 1)
    assert run.stderr.count('Playback inspection handoff hit key=safe-stat-key') == (0 if probe_error else 1)
    assert '/private/nas' not in run.stderr + run.stdout
    assert 'secret-source' not in run.stderr + run.stdout
    assert 'private-token' not in run.stderr + run.stdout



def test_stalled_inspector_does_not_block_readable_sibling(tmp_path, monkeypatch):
    media = tmp_path / "episode-1.mkv"
    next_media = tmp_path / "episode-2.mkv"
    media.write_bytes(b"test")
    next_media.write_bytes(b"next episode")
    monkeypatch.setattr(
        "ab_monitor.playback.inspection.playback_inspection_command",
        lambda *_: [sys.executable, "-c", "import time; time.sleep(30)"],
    )
    guard = MediaStorageGuard(root_cooldown=10)
    inspection = PlaybackInspection()

    with pytest.raises(MediaStorageBusy, match="媒体信息探测超时"):
        inspection.read("ffprobe", media, "first", probe=guard, timeout=0.8)

    assert not guard.check_blocked(next_media)
    guard.probe_readable(next_media)



def test_stalled_inspector_with_hung_read_still_opens_circuit(tmp_path, monkeypatch):
    media = tmp_path / "episode-1.mkv"
    media.write_bytes(b"test")
    entered, release = threading.Event(), threading.Event()
    guard = MediaStorageGuard(root_cooldown=10)

    def timed_out(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    def blocked_read(_path):
        entered.set()
        release.wait(3)

    monkeypatch.setattr(subprocess, "run", timed_out)
    monkeypatch.setattr(guard, "_read_first_byte", blocked_read)
    try:
        with pytest.raises(MediaStorageHang):
            PlaybackInspection().read("ffprobe", media, "first", probe=guard, timeout=0.8)
        assert entered.is_set()
        assert guard.check_blocked(media)
    finally:
        release.set()

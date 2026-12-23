from __future__ import annotations

import http.client
import http.server
import os
import shutil
import subprocess
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest
from ab_monitor.api.compatibility_handler import CompatibilityHandler
from ab_monitor.media_storage import MediaStorageGuard
from ab_monitor.playback.rules import video_cache_key
from ab_monitor.playback.subtitle_mutations import subtitle_file_version, subtitle_version_id
from ab_monitor.playback.subtitle_rules import subtitle_public_id
from ab_monitor.playback.subtitles import SubtitleService

_ORIGINAL = b"1\n00:00:01,000 --> 00:00:03,000\noriginal\n"
_REVISED = _ORIGINAL.replace(b"original", b"revised!")
_EMBEDDED = {"id": "2" * 24, "stream_index": 1, "codec": "subrip", "source": "embedded"}


@pytest.fixture
def subtitles(tmp_path):
    video = tmp_path / "episode.mkv"
    subtitle = tmp_path / "episode.srt"
    video.write_bytes(b"original video")
    subtitle.write_bytes(_ORIGINAL)
    writes = {}

    def set_cache(namespace, key, data):
        writes[namespace, key] = data

    cache = SimpleNamespace(get=lambda namespace, key, _ttl: writes.get((namespace, key)), set=set_cache)
    owner = SubtitleService(
        configuration=lambda: SimpleNamespace(ffmpeg_path="unused"), cache=cache,
        ensure_media_file_path=lambda p: p, extraction_lock=lambda _: threading.Lock(),
        timestamp=lambda: "2026-10-10T12:00:00+00:00", video=lambda *_: {"file": {"path": video, "name": video.name}},
        embedded_streams=lambda _: [],
    )
    return owner, video, subtitle, writes


def _rewrite(path, data):
    before = path.stat()
    path.write_bytes(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))


def test_embedded_vtt_does_not_extract_after_catalog_source_is_replaced(subtitles, monkeypatch):
    from ab_monitor.media_storage import SubtitleSnapshotChanged

    owner, video, _, writes = subtitles
    extracted = []
    replacement = video.with_name("new.mkv")
    replacement.write_bytes(b"replacement video")

    def discover(_path):
        replacement.replace(video)
        return [_EMBEDDED]

    def extract(*_args, **_kwargs):
        extracted.append(video.read_bytes())
        return subprocess.CompletedProcess([], 0, _REVISED, b"")

    monkeypatch.setattr(owner, "embedded_streams", discover)
    monkeypatch.setattr(owner.commands, "run_subtitle", extract)
    with pytest.raises(SubtitleSnapshotChanged):
        owner.subtitle_vtt_payload(1, 1, 0, _EMBEDDED["id"])
    assert not extracted and not writes


def test_probe_version_conflict_is_not_an_invalid_subtitle(subtitles, monkeypatch):
    from ab_monitor.media_input import MediaInputChanged
    from ab_monitor.media_storage import SubtitleSnapshotChanged

    owner, _, _, writes = subtitles

    def discover(_path):
        raise MediaInputChanged

    monkeypatch.setattr(owner, "embedded_streams", discover)
    with pytest.raises(SubtitleSnapshotChanged):
        owner.subtitle_vtt_payload(1, 1, 0, _EMBEDDED["id"])
    assert not writes


def test_embedded_vtt_ignores_pre_binding_cache_and_health(subtitles, monkeypatch):
    owner, video, _, writes = subtitles
    key = video_cache_key(video)
    stale = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nother file\n"
    writes["embedded_subtitle_vtt", f"{key}:1:subrip:vtt-v3"] = stale
    writes["subtitle_health", f"{key}:{_EMBEDDED['id']}"] = {"status": "invalid"}
    monkeypatch.setattr(owner, "embedded_streams", lambda _path: [_EMBEDDED])
    monkeypatch.setattr(owner, "commands", SimpleNamespace(
        run_subtitle=lambda *_, **__: subprocess.CompletedProcess([], 0, _ORIGINAL, b"")))
    tracks = owner.subtitle_payload(1, 1)["subtitles"]
    assert any(track["id"] == _EMBEDDED["id"] for track in tracks)
    assert "original" in owner.subtitle_vtt_payload(1, 1, 0, _EMBEDDED["id"])
    assert writes["embedded_subtitle_vtt", f"{key}:1:subrip:vtt-v3"] == stale


def test_embedded_vtt_revalidates_a_cache_hit_after_read(tmp_path, subtitles, monkeypatch):
    from ab_monitor.media_storage import SubtitleSnapshotChanged

    owner, video, _, writes = subtitles
    stale = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nold subtitle\n"

    def get(namespace, key, _ttl):
        assert namespace == "embedded_subtitle_vtt"
        replacement = tmp_path / "changed.mkv"
        replacement.write_bytes(b"new media")
        replacement.replace(video)
        return stale

    monkeypatch.setattr(owner.cache, "get", get)
    with pytest.raises(SubtitleSnapshotChanged):
        owner.embedded_subtitle_vtt(video, _EMBEDDED)
    assert not writes


def test_embedded_vtt_marks_invalid_track_only_after_verified_extraction(subtitles, monkeypatch):
    owner, video, _, writes = subtitles
    monkeypatch.setattr(owner, "embedded_streams", lambda _path: [_EMBEDDED])
    monkeypatch.setattr(owner, "commands", SimpleNamespace(
        run_subtitle=lambda *_, **__: subprocess.CompletedProcess([], 0, b"not a subtitle", b"")))
    with pytest.raises(ValueError, match="没有可显示的有效时间轴"):
        owner.subtitle_vtt_payload(1, 1, 0, _EMBEDDED["id"])
    key = video_cache_key(video)
    health = writes["subtitle_health", f"{key}:{_EMBEDDED['id']}"]
    assert health["verified_source"] is True and health["status"] == "invalid"
    assert all(track["id"] != _EMBEDDED["id"] for track in owner.subtitle_payload(1, 1)["subtitles"])


@pytest.mark.parametrize(("container", "codec"), [("matroska", "subrip"), ("mp4", "mov_text")])
def test_embedded_ffmpeg_fallback_reads_verified_input_during_directory_replacement(
    tmp_path, subtitles, monkeypatch, container, codec,
):
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None or os.name != "posix":
        pytest.skip("requires FFmpeg and descriptor paths")
    owner, _, _, writes = subtitles
    active, alternate, parked = (tmp_path / name for name in ("active", "alternate", "parked"))
    for location, text in ((active, _ORIGINAL), (alternate, _REVISED)):
        location.mkdir()
        subtitle = location / "input.srt"
        subtitle.write_bytes(text)
        sample = location / "episode.media"
        subprocess.run([
            ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=128x72:r=10:d=3",
            "-i", str(subtitle), "-map", "0:v", "-map", "1:s", "-c:v", "mpeg4",
            "-c:s", "srt" if container == "matroska" else codec, "-f", container, str(sample),
        ], check=True, capture_output=True, timeout=15)
        if container == "mp4":
            content = sample.read_bytes()
            assert content.index(b"mdat") < content.index(b"moov")
    monkeypatch.setattr(owner, "_configuration", lambda: SimpleNamespace(ffmpeg_path=ffmpeg))
    native_popen = subprocess.Popen
    starts = []

    def start(command, **kwargs):
        starts.append(command)
        active.rename(parked)
        alternate.rename(active)
        try:
            process = native_popen(command, **kwargs)
            process.wait(timeout=10)  # The test subtitle is smaller than the pipe buffer.
            return process
        finally:
            active.rename(alternate)
            parked.rename(active)

    monkeypatch.setattr(subprocess, "Popen", start)
    vtt = owner.embedded_subtitle_vtt(active / "episode.media", {**_EMBEDDED, "codec": codec})
    assert len(starts) == 1
    assert "original" in vtt and "revised!" not in vtt
    assert len(writes) == 1 and next(iter(writes.values())) == vtt


def test_matroska_parser_rejects_replaced_input_before_fallback(tmp_path, monkeypatch):
    from ab_monitor.file_identity import media_file_version
    from ab_monitor.media_storage import SubtitleSnapshotChanged
    from test_matroska_text_extraction import fixture

    source = tmp_path / "episode.mkv"
    source.write_bytes(fixture(video_bytes=0))
    version = media_file_version(source.stat())
    replacement = source.with_name("replacement.mkv")
    replacement.write_bytes(fixture(video_bytes=0))
    replacement.replace(source)

    def forbidden(*_args, **_kwargs):
        raise AssertionError("changed native input must not fall back to FFmpeg")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    with pytest.raises(SubtitleSnapshotChanged):
        MediaStorageGuard().run_subtitle(source, index=1, format="srt", ffmpeg="unused", timeout=2, version=version)


def test_subtitle_descriptor_rejects_same_inode_edit_during_read(tmp_path, monkeypatch):
    subtitle = tmp_path / "episode.srt"
    subtitle.write_bytes(_ORIGINAL)
    native_open = os.fdopen

    class RewriteOnRead:
        def __init__(self, fd, mode):
            self.handle = native_open(fd, mode)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            self.handle.close()

        def fileno(self):
            return self.handle.fileno()

        def read(self, *args):
            _rewrite(subtitle, _REVISED)
            return self.handle.read(*args)

    monkeypatch.setattr(os, "fdopen", RewriteOnRead)
    with pytest.raises(ValueError, match=r"字幕.*变化"):
        MediaStorageGuard().read_subtitle_bytes(subtitle, tmp_path)


@pytest.mark.parametrize("versioned", [False, True])
def test_replacement_after_subtitle_selection_does_not_validate_new_bytes(subtitles, monkeypatch, versioned):
    owner, _, subtitle, writes = subtitles
    selected = subtitle_version_id(subtitle, subtitle_file_version(subtitle.stat())) if versioned else subtitle_public_id(subtitle)
    native = owner.local_files.content

    def replace_before_read(*args, **kwargs):
        replacement = subtitle.with_suffix(".tmp")
        replacement.write_bytes(_REVISED)
        current = subtitle.stat()
        os.utime(replacement, ns=(current.st_atime_ns, current.st_mtime_ns))
        replacement.replace(subtitle)
        return native(*args, **kwargs)

    monkeypatch.setattr(owner.local_files, "content", replace_before_read)
    with pytest.raises(ValueError, match=r"字幕.*变化"):
        owner.subtitle_vtt_payload(1, 1, 0, selected)
    assert not writes


def test_vtt_uses_one_selected_video_and_does_not_record_health_for_a_replacement(subtitles, monkeypatch):
    owner, video, subtitle, writes = subtitles
    calls = []
    native_read, native_video = owner.local_files.content, owner.video

    def select(*args):
        calls.append(args)
        return native_video(*args)

    def replace_video_after_read(*args, **kwargs):
        result = native_read(*args, **kwargs)
        video.with_suffix(".replacement").write_bytes(b"replacement video")
        video.with_suffix(".replacement").replace(video)
        return result

    owner.video = select
    monkeypatch.setattr(owner.local_files, "content", replace_video_after_read)
    with pytest.raises(ValueError, match=r"片源.*变化"):
        owner.subtitle_vtt_payload(1, 1, 0, subtitle_public_id(subtitle))
    assert len(calls) == 1
    assert not writes


@pytest.fixture
def request_vtt(subtitles):
    owner, _, _, _ = subtitles
    auth = SimpleNamespace(
        COOKIE_NAME="session",
        verify_session=lambda value: {"id": "viewer"} if value == "allowed" else None,
        has_permission=lambda user, permission: True,
        has_users=lambda: True,
    )

    class Handler(CompatibilityHandler):
        services = SimpleNamespace(web_auth=auth, subtitles=owner, private_paths=lambda: ())

        def log_message(self, *_):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever)
    worker.start()

    def request(identifier, *, method="GET", etag=None, offset=None, authenticated=True):
        headers = {"Cookie": "session=allowed"} if authenticated else {}
        if etag:
            headers["If-None-Match"] = etag
        resource = f"/api/subtitles/vtt?bangumi_id=1&episode=1&subtitle={identifier}"
        if offset is not None:
            resource += f"&offset={offset}"
        with closing(http.client.HTTPConnection(*server.server_address, timeout=4)) as connection:
            connection.request(method, resource, headers=headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    try:
        yield request
    finally:
        server.shutdown()
        server.server_close()
        worker.join(3)
        assert not worker.is_alive()


def test_private_vtt_revalidates_current_rendering_before_returning_304(subtitles, request_vtt):
    _, _, subtitle, _ = subtitles
    identifier = subtitle_public_id(subtitle)
    first, headers, original = request_vtt(identifier)
    assert first == 200 and b"original" in original
    assert headers["Cache-Control"] == "private, no-cache"
    tag = headers["ETag"]
    for method in ("GET", "HEAD"):
        status, cached, body = request_vtt(identifier, method=method, etag=f'W/{tag}')
        assert status == 304 and body == b""
        assert cached["ETag"] == tag
    assert request_vtt(identifier, etag=tag, authenticated=False)[0] == 401
    changed = request_vtt(identifier, etag=tag, offset=2)
    assert changed[0] == 200 and changed[1]["ETag"] != tag and b"00:00:03.000" in changed[2]
    _rewrite(subtitle, _REVISED)
    revised = request_vtt(identifier, etag=tag)
    assert revised[0] == 200 and revised[1]["ETag"] != tag and b"revised!" in revised[2]


def test_alias_id_follows_target_version_and_its_old_id_cannot_delete_the_alias(subtitles):
    owner, _, subtitle, writes = subtitles
    alias = subtitle.with_name("episode.alias.srt")
    alias.symlink_to(subtitle)

    def list_alias_id():
        return next(item["id"] for item in owner.subtitle_payload(1, 1)["subtitles"] if item["name"] == alias.name)

    selected = list_alias_id()
    assert "original" in owner.subtitle_vtt_payload(1, 1, 0, selected)
    writes.clear()
    _rewrite(subtitle, _REVISED)
    current = list_alias_id()
    assert current != selected
    with pytest.raises(FileNotFoundError):
        owner.subtitle_vtt_payload(1, 1, 0, selected)
    with pytest.raises(FileNotFoundError):
        owner.delete_subtitle_payload(1, 1, 0, selected)
    assert not writes and alias.is_symlink()
    assert "revised!" in owner.subtitle_vtt_payload(1, 1, 0, current)


def test_alias_retargeted_after_selection_does_not_change_subtitle_health(subtitles, monkeypatch):
    from ab_monitor.media_storage import SubtitleSnapshotChanged

    owner, _, subtitle, writes = subtitles
    video_directory = subtitle.parent / "playback"
    video_directory.mkdir()
    local = video_directory / "episode.alias.srt"
    target = video_directory / subtitle.name
    target.write_bytes(_ORIGINAL)
    local.symlink_to(target.name)
    media = video_directory / "episode.mkv"
    media.write_bytes(b"video")
    monkeypatch.setattr(owner, "video", lambda *_: {"file": {"path": media, "name": media.name}})
    identifier = next(item["id"] for item in owner.subtitle_payload(1, 1)["subtitles"] if item["name"] == local.name)
    read = owner._local_vtt

    def retarget(*args, **kwargs):
        local.unlink()
        local.symlink_to(subtitle)
        return read(*args, **kwargs)

    monkeypatch.setattr(owner, "_local_vtt", retarget)
    with pytest.raises(SubtitleSnapshotChanged):
        owner.subtitle_vtt_payload(1, 1, 0, identifier)
    assert not writes


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_vtt_version_conflict_cannot_return_304_for_the_old_entity(subtitles, request_vtt, monkeypatch, method):
    owner, _, subtitle, writes = subtitles
    identifier = subtitle_public_id(subtitle)
    prior = request_vtt(identifier)
    assert prior[0] == 200
    writes.clear()
    read = owner.local_files.content

    def edit_before_open(*args, **kwargs):
        _rewrite(subtitle, _REVISED)
        return read(*args, **kwargs)

    monkeypatch.setattr(owner.local_files, "content", edit_before_open)
    status, headers, body = request_vtt(identifier, method=method, etag=prior[1]["ETag"])
    assert status == 409
    assert headers["X-AB-Error"] == "subtitle-changed"
    assert headers["Cache-Control"] == "no-store"
    assert not writes and str(subtitle).encode() not in body
    assert (b"revised!" not in body) if method == "GET" else (body == b"")


def test_fastapi_proxy_revalidates_the_authorized_vtt_representation(tmp_path):
    from dataclasses import replace

    from ab_monitor.config import AppConfig
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient

    config = replace(AppConfig.from_env(), root_dir=tmp_path, state_db=tmp_path / "state.db",
                     legacy_module=tmp_path / "absent.py", require_worker=False,
                     upload_dir=tmp_path / "uploads", app_releases_dir=tmp_path / "releases")
    source, subtitle = tmp_path / "episode.mkv", tmp_path / "episode.srt"
    source.write_bytes(b"fixture video")
    subtitle.write_bytes(_ORIGINAL)
    url = "/api/subtitles/vtt?bangumi_id=1&episode=1&subtitle=" + subtitle_public_id(subtitle)
    app = create_app(config)
    with TestClient(app, base_url="https://fixture") as client:
        service = app.state.runtime.subtitles
        service.video = lambda *_: {"file": {"path": source, "name": source.name}}
        service.ensure_media_file_path = lambda path: path
        service.embedded_streams = lambda _: []
        assert client.get(url, headers={"If-None-Match": "*"}).status_code == 401
        setup = client.post("/api/auth/setup", json={"username": "fixture-admin", "password": "fixture-long-password"})
        assert setup.status_code == 200, setup.text
        first = client.get(url)
        assert first.status_code == 200 and b"original" in first.content
        etag = first.headers["etag"]
        for method in ("GET", "HEAD"):
            cached = client.request(method, url, headers={"If-None-Match": etag})
            assert cached.status_code == 304 and cached.content == b""
            assert cached.headers["cache-control"] == "private, no-cache"
        _rewrite(subtitle, _REVISED)
        changed = client.get(url, headers={"If-None-Match": etag})
        assert changed.status_code == 200 and b"revised!" in changed.content
        assert changed.headers["etag"] != etag

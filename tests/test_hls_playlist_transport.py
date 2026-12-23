"""Growing manifests must be fresh, complete HTTP snapshots, including HEAD."""
from __future__ import annotations

import http.client
import http.server
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from ab_monitor.api.compatibility_handler import CompatibilityHandler
from ab_monitor.api.compatibility_ports import TrafficAccounting


@pytest.fixture
def before_quota():
    return []


@pytest.fixture
def transcode_status():
    return {}


@pytest.fixture
def transport(tmp_path, before_quota, transcode_status):
    records = []
    handled = threading.Event()
    auth = SimpleNamespace(
        COOKIE_NAME="session",
        verify_session=lambda value: {"id": value} if value in {"normal", "denied", "quota"} else None,
        has_permission=lambda user, permission: user["id"] != "denied",
        has_users=lambda: True,
    )

    def remaining(user):
        if before_quota:
            before_quota.pop()()
        return 0 if user["id"] == "quota" else None

    class Bound(CompatibilityHandler):
        services = SimpleNamespace(
            web_auth=auth,
            private_paths=lambda: (),
            transcode_store=SimpleNamespace(
                transcode_paths=lambda key: (tmp_path, None, None, None),
                read_persisted_status=lambda key: dict(transcode_status),
                check_hls_mount=lambda _status: None,
            ),
            transcodes=SimpleNamespace(touch_transcode_activity=lambda key: None),
            traffic=TrafficAccounting(
                remaining,
                lambda user, size: records.append(size),
            ),
        )

        def log_message(self, *args):
            pass

        def handle_one_request(self):
            try:
                super().handle_one_request()
            finally:
                handled.set()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Bound)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()

    def request(method="GET", name="index.m3u8", user="normal", *, validator=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=3)
        try:
            handled.clear()
            headers = {"Cookie": "session=" + user}
            if validator is not None:
                headers["If-None-Match"] = validator
            connection.request(method, "/api/transcode/hls/fixed/" + name, headers=headers)
            response = connection.getresponse()
            result = response.status, dict(response.getheaders()), response.read()
            assert handled.wait(3)
            return result
        finally:
            connection.close()

    try:
        yield request, records
    finally:
        server.shutdown()
        server.server_close()
        thread.join(3)
        assert not thread.is_alive()


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_playlist_reload_is_not_cacheable_and_keeps_head_contract(tmp_path, transport, method):
    request, records = transport
    playlist = tmp_path / "index.m3u8"
    for body in [b"#EXTM3U\n#EXTINF:2.002,\nseg_0.ts\n", b"#EXTM3U\n#EXTINF:2.002,\nseg_0.ts\n#EXTINF:2.002,\nseg_1.ts\n"]:
        playlist.write_bytes(body)
        status, headers, data = request(method)
        assert status == 200
        assert headers["Cache-Control"] == "private, no-store"
        assert int(headers["Content-Length"]) == len(body)
        assert data == (body if method == "GET" else b"")
    assert records == []


def test_manifest_pins_variant_initialization_and_segment_to_one_generation(tmp_path, transport, transcode_status):
    request, records = transport
    first, second = "1" * 32, "2" * 32
    transcode_status.update(status="running", _hls_generation=first)
    (tmp_path / "index.m3u8").write_text("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=90000\nstream_0.m3u8\n")
    (tmp_path / "stream_0.m3u8").write_text('#EXTM3U\n#EXT-X-MAP:URI="init.mp4"\n#EXTINF:2.0,\nseg_0.m4s\n')
    (tmp_path / "init.mp4").write_bytes(b"init")
    (tmp_path / "seg_0.m4s").write_bytes(b"first")

    root_name = f"index.m3u8?generation={first}"
    status, _, master = request(name=root_name)
    assert status == 200
    variant = master.decode().splitlines()[-1]
    assert variant == f"stream_0.m3u8?generation={first}"
    status, headers, playlist = request(name=variant)
    assert status == 200 and int(headers["Content-Length"]) == len(playlist)
    assert f'URI="init.mp4?generation={first}"'.encode() in playlist
    assert request("HEAD", name=variant)[1]["Content-Length"] == headers["Content-Length"]
    segment = playlist.decode().splitlines()[-1]
    assert segment == f"seg_0.m4s?generation={first}"
    old_status, old_headers, old_body = request(name=segment)
    assert old_status == 200 and old_body == b"first"

    transcode_status["_hls_generation"] = second
    (tmp_path / "seg_0.m4s").write_bytes(b"later")
    for name in (root_name, variant, segment, f"init.mp4?generation={first}"):
        rejected, rejected_headers, body = request("HEAD", name=name, validator=old_headers["ETag"])
        assert rejected == 409 and rejected_headers["X-AB-Error"] == "source-changed" and not body
    assert records == [5]
    assert request(name=f"seg_0.m4s?generation={second}")[2] == b"later"


def test_generation_change_during_transfer_discards_the_bound_segment(tmp_path, transport, transcode_status, before_quota):
    request, records = transport
    first, second = "1" * 32, "2" * 32
    transcode_status.update(status="running", _hls_generation=first)
    path = tmp_path / "seg_0.ts"
    path.write_bytes(b"old")

    def rebuild():
        replacement = path.with_suffix(".next")
        replacement.write_bytes(b"new")
        replacement.replace(path)
        transcode_status["_hls_generation"] = second

    before_quota.append(rebuild)
    status, headers, _ = request(name=f"seg_0.ts?generation={first}")
    assert status == 409 and headers["X-AB-Error"] == "source-changed"
    assert records == []


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_atomic_manifest_replacement_cannot_mismatch_length(tmp_path, transport, before_quota, method):
    request, _ = transport
    playlist = tmp_path / "index.m3u8"
    original = b"#EXTM3U\n"
    playlist.write_bytes(original)
    replacement = b"#EXTM3U\n#EXTINF:2.002,\nseg_0.ts\n"
    next_file = tmp_path / "index.m3u8.tmp"
    next_file.write_bytes(replacement)
    before_quota.append(lambda: next_file.replace(playlist))
    status, headers, data = request(method)
    assert status == 200
    assert int(headers["Content-Length"]) == len(original)
    assert data == (original if method == "GET" else b"")
    assert request()[2] == replacement


def test_segment_replacement_serves_one_snapshot(tmp_path, transport, before_quota):
    request, records = transport
    segment = tmp_path / "seg_0.ts"
    segment.write_bytes(b"old")
    pending = tmp_path / "seg_0.ts.tmp"
    pending.write_bytes(b"new-longer-segment")
    before_quota.append(lambda: pending.replace(segment))

    status, headers, data = request(name=segment.name)

    assert status == 200
    assert int(headers["Content-Length"]) == len(data) == 3
    assert data == b"old"
    assert request(name=segment.name)[2] == b"new-longer-segment"
    assert records == [3, len(b"new-longer-segment")]


def test_segment_rewrite_retries_before_sending_bytes(tmp_path, transport, before_quota):
    request, records = transport
    segment = tmp_path / "seg_0.ts"
    segment.write_bytes(b"old")
    before_quota.append(lambda: segment.write_bytes(b"new-longer-segment"))

    status, headers, _ = request(name=segment.name)

    assert status == 503
    assert headers["Retry-After"] == "1"
    assert not records


def test_unreadable_segment_retries_without_exposing_its_storage_path(tmp_path, transport, monkeypatch):
    from ab_monitor.api import hls_stream

    request, records = transport
    segment = tmp_path / "seg_0.ts"
    segment.write_bytes(b"segment")

    def unreadable(path, _flags):
        raise PermissionError(13, "permission denied", path)

    monkeypatch.setattr(hls_stream, "_open_regular", unreadable)
    status, headers, data = request(name=segment.name)
    assert status == 503
    assert headers["Retry-After"] == "1"
    assert str(segment).encode() not in data
    assert not records


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_segment_validator_tracks_atomic_rebuild_with_same_size_and_mtime(tmp_path, transport, method):
    request, records = transport
    segment = tmp_path / "seg_0.ts"
    segment.write_bytes(b"old")
    status, headers, _ = request(name=segment.name)
    assert status == 200
    tag = headers["ETag"]
    assert request(method, segment.name, validator=f'"another", W/{tag}')[0] == 304
    assert request(method, segment.name, "denied", validator=tag)[0] == 403
    assert request(method, segment.name, "quota", validator=tag)[0] == 429

    replacement = tmp_path / "seg_0.ts.tmp"
    replacement.write_bytes(b"new")
    old_stat = segment.stat()
    os.utime(replacement, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    replacement.replace(segment)
    status, headers, data = request(method, segment.name, validator=tag)
    assert status == 200
    assert headers["ETag"] != tag
    assert data == (b"new" if method == "GET" else b"")
    assert records == ([3, 3] if method == "GET" else [3])


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_segments_require_revalidation_and_remain_quota_protected(tmp_path, transport, method):
    request, records = transport
    (tmp_path / "seg_0.ts").write_bytes(b"segment")
    status, headers, data = request(method, "seg_0.ts")
    assert status == 200
    assert headers["Cache-Control"] == "private, no-cache"
    assert headers["ETag"]
    assert data == (b"segment" if method == "GET" else b"")
    assert records == ([7] if method == "GET" else [])
    status, headers, _ = request(method, "seg_0.ts", "quota")
    assert status == 429
    assert headers["X-AB-Error"] == "quota-exhausted"


@pytest.mark.parametrize(("user", "status"), [("anonymous", 401), ("denied", 403), ("quota", 200)])
@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_playlist_access_still_requires_permission_but_not_media_quota(tmp_path, transport, user, status, method):
    request, _ = transport
    (tmp_path / "index.m3u8").write_bytes(b"#EXTM3U\n")
    assert request(method, user=user)[0] == status


def test_manifest_path_boundary_and_missing_file_stay_terminal(transport):
    request, _ = transport
    assert request(name="../outside.m3u8")[0] == 400
    assert request(name="missing.m3u8")[0] == 404


def test_modern_web_proxy_preserves_manifest_snapshot_and_auth(tmp_path):
    root = Path(__file__).resolve().parents[1]
    program = '''
import json
import sys
from dataclasses import replace
from pathlib import Path
from fastapi.testclient import TestClient
from ab_monitor.config import AppConfig
from ab_monitor.main import create_app
root = Path(sys.argv[1])
config = replace(AppConfig.from_env(), root_dir=root, state_db=root/'state.db',
                 legacy_module=root/'absent.py', require_worker=False,
                 upload_dir=root/'uploads', app_releases_dir=root/'releases')
key = 'a' * 64
directory = root/'transcode-cache'/key
directory.mkdir(parents=True)
body = b'#EXTM3U\\n#EXTINF:2.002,\\nseg_0.ts\\n'
(directory/'index.m3u8').write_bytes(body)
segment = directory/'seg_0.ts'
segment.write_bytes(b'old-segment')
with TestClient(create_app(config), base_url='https://fixture') as client:
    url = '/api/transcode/hls/' + key + '/index.m3u8'
    assert client.get(url).status_code == 401
    setup = client.post('/api/auth/setup', json={'username':'fixture-admin', 'password':'fixture-long-password'})
    assert setup.status_code == 200, setup.text
    for method in ['GET', 'HEAD']:
        response = client.request(method, url)
        assert response.status_code == 200, response.text
        assert response.headers['cache-control'] == 'private, no-store'
        # The modern proxy streams its upstream response and intentionally
        # drops Content-Length; the upstream GET/HEAD size is covered above.
        assert response.content == (body if method == 'GET' else b'')
    segment_url = '/api/transcode/hls/' + key + '/seg_0.ts'
    original = client.get(segment_url)
    assert original.status_code == 200 and original.content == b'old-segment'
    assert original.headers['cache-control'] == 'private, no-cache'
    tag = original.headers['etag']
    for method in ['GET', 'HEAD']:
        cached = client.request(method, segment_url, headers={'If-None-Match': tag})
        assert cached.status_code == 304 and not cached.content
        assert cached.headers['etag'] == tag
    successor = segment.with_suffix('.tmp')
    successor.write_bytes(b'new-segment-with-different-bytes')
    successor.replace(segment)
    rebuilt = client.get(segment_url, headers={'If-None-Match': tag})
    assert rebuilt.status_code == 200 and rebuilt.content == b'new-segment-with-different-bytes'
    assert rebuilt.headers['etag'] != tag
    old_generation, new_generation = 'b' * 32, 'c' * 32
    def set_generation(value):
        (directory/'status.json').write_text(json.dumps({'status': 'running', '_hls_generation': value}))
    set_generation(old_generation)
    bound_url = url + '?generation=' + old_generation
    response = client.get(bound_url)
    assert response.status_code == 200 and response.text.splitlines()[-1] == 'seg_0.ts?generation=' + old_generation
    set_generation(new_generation)
    for old_url in [bound_url, segment_url + '?generation=' + old_generation]:
        stale = client.head(old_url)
        assert stale.status_code == 409 and stale.headers['x-ab-error'] == 'source-changed' and not stale.content
    assert client.get(segment_url + '?generation=' + new_generation).content == b'new-segment-with-different-bytes'
'''
    result = subprocess.run([sys.executable, "-c", program, str(tmp_path)], cwd=root,
                            env=dict(os.environ, PYTHONPATH=str(root / "backend")),
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr + result.stdout


@pytest.mark.parametrize("method", ["GET", "HEAD"])
@pytest.mark.parametrize("sidecar", [False, True])
def test_hls_bytes_and_conditional_hits_are_withheld_after_input_changes(
    tmp_path, transport, transcode_status, before_quota, method, sidecar,
):
    from ab_monitor.playback.files import media_file_version

    request, records = transport
    source = tmp_path / "original.mkv"
    source.write_bytes(b"original")
    segment = tmp_path / "seg_0.ts"
    segment.write_bytes(b"segment")
    binding = {"path": str(source), "version": list(media_file_version(source.stat()))}
    if sidecar:
        transcode_status["_input_subtitles"] = [binding]
    else:
        transcode_status["_input_source"] = binding

    status, headers, _ = request(method, segment.name)
    assert status == 200
    before_quota.append(lambda: source.write_bytes(b"rewritten source"))
    status, headers, data = request(method, segment.name, validator=headers["ETag"])
    assert status == 409
    assert headers["X-AB-Error"] == "source-changed"
    assert str(source).encode() not in data
    assert records == ([7] if method == "GET" else [])

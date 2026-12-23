"""The real Range transport retains foreground ownership while a socket writes."""
import os
import urllib.parse
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace

import pytest
from ab_monitor.api.compatibility_handler import CompatibilityHandler
from ab_monitor.playback.files import media_file_version
from ab_monitor.playback.quality_activity import ForegroundPlaybackActivity
from ab_monitor.playback.sources import PlaybackSourcesService


@pytest.mark.parametrize('filename', ['episode.mp4', 'episode.mp4 '])
@pytest.mark.parametrize('head,disconnect,replace', [
    (False, False, False), (False, True, False), (True, False, False), (False, False, True),
])
def test_real_range_handler_keeps_stream_busy_and_releases_on_finish(tmp_path, head, disconnect, replace, filename):
    now = [100.0]
    activity_path = tmp_path / 'foreground.activity'
    writer = ForegroundPlaybackActivity(activity_path, monotonic=lambda: now[0])
    reader = ForegroundPlaybackActivity(activity_path, monotonic=lambda: now[0])
    path = tmp_path / filename
    path.write_bytes(b'0123456789')
    sources = PlaybackSourcesService(configuration=lambda: None, status=lambda _: None,
        refresh=lambda: None, validator=lambda _: True,
        foreground_activity=writer.touch, foreground_stream=writer.streaming)
    def selected(bangumi_id, episode, file_index, episode_kind="tv"):
        assert (bangumi_id, episode, file_index) == (4054, 1, 0)
        return {'file': {'path': path, 'size': 10}}
    sources.video_payload = selected
    sent, recorded, status, headers = bytearray(), [], [], {}
    class Socket:
        def write(self, data):
            # A slow read/write exceeds the old timestamp-only signal lifetime.
            if activity_path.exists():
                os.utime(activity_path, (1, 1))
            now[0] += 31
            assert reader.active(), 'actual streaming response lost foreground ownership'
            if disconnect:
                raise BrokenPipeError('client disconnected')
            sent.extend(data)
    def finish_headers():
        if replace:
            staged = path.with_suffix(".new")
            staged.write_bytes(b"abcdefghijklm")
            staged.replace(path)

    handler = SimpleNamespace(
        headers={'Range': 'bytes=2-7'}, current_user=lambda: {'id': 'viewer'},
        video_query_payload=lambda parsed: CompatibilityHandler.video_query_payload(handler, parsed),
        # 小数集批(d6423574)起 handler 契约含 _parse_episode_param(episode 可为小数):
        # 绑真身保持与生产同一解析语义。
        _parse_episode_param=CompatibilityHandler._parse_episode_param,
        services=SimpleNamespace(sources=sources, traffic=SimpleNamespace(
            remaining=lambda user: None, record=lambda user, size: recorded.append(size))),
        web_auth=SimpleNamespace(is_admin=lambda user: False),
        send_response=status.append, send_header=lambda key, value: headers.__setitem__(key, value),
        end_headers=finish_headers, wfile=Socket())
    CompatibilityHandler._serve_video(handler, urllib.parse.urlparse(
        '/api/video?bangumi_id=4054&episode=1&file=0'), include_body=not head)
    assert status == [206]
    assert headers['Content-Range'] == 'bytes 2-7/10'
    assert headers['Content-Type'] == 'video/mp4'
    assert headers['Content-Disposition'].endswith('episode-1.mp4')
    assert bytes(sent) == (b'' if head or disconnect else b'234567')
    assert recorded == ([] if head else [0 if disconnect else 6])
    if activity_path.exists():
        os.utime(activity_path, (1, 1))
    now[0] += 31
    assert not reader.active(), 'closed response retained a foreground lease'


def test_range_refuses_a_file_replaced_after_server_source_selection(tmp_path):
    import io

    path = tmp_path / "episode.mp4"
    path.write_bytes(b"first")
    original = media_file_version(path.stat())
    stage = path.with_suffix(".new")
    stage.write_bytes(b"other")
    stage.replace(path)
    responses = []
    handler = SimpleNamespace(
        headers={"Range": "bytes=0-1"}, current_user=lambda: {"id": "viewer"},
        video_query_payload=lambda _parsed: (1, 1, 0, "tv"),
        services=SimpleNamespace(sources=SimpleNamespace(video_payload=lambda *_args: {
            "file": {"path": path, "size": 5, "_stream_version": original},
        })),
        send_response=responses.append, send_header=lambda *args: None, end_headers=lambda: None, wfile=io.BytesIO(),
    )
    CompatibilityHandler._serve_video(handler, urllib.parse.urlparse("/api/video"))
    assert responses == [409]
    assert "片源已变化" in handler.wfile.getvalue().decode()
    assert b"other" not in handler.wfile.getvalue()


@pytest.mark.parametrize("change", ["before-body", "between-chunks", "during-read", "atomic-replace"])
def test_range_checks_the_open_file_as_body_is_read(tmp_path, monkeypatch, change):
    from ab_monitor.api import video_stream

    block = 1024 * 1024
    original = b"a" * block + b"b" * block
    replacement = b"z" * len(original)
    path = tmp_path / "video.mkv"
    path.write_bytes(original)
    file_state = path.stat()
    sent = bytearray()
    responses, recorded = [], []

    def rewrite():
        path.write_bytes(replacement)
        os.utime(path, ns=(file_state.st_atime_ns, file_state.st_mtime_ns))

    def write(data):
        sent.extend(data)
        if len(sent) != block:
            return
        if change == "between-chunks":
            rewrite()
        if change == "atomic-replace":
            stage = path.with_suffix(".new")
            stage.write_bytes(replacement)
            stage.replace(path)

    if change == "during-read":
        @contextmanager
        def open_with_change(*args, **kwargs):
            with open(*args, **kwargs) as media:
                def read(size):
                    if media.tell() == block:
                        rewrite()
                    return media.read(size)
                yield SimpleNamespace(read=read, seek=media.seek, fileno=media.fileno)

        monkeypatch.setattr(video_stream, "open", open_with_change, raising=False)

    handler = SimpleNamespace(
        headers={"Range": f"bytes=0-{len(original) - 1}"}, current_user=lambda: {"id": "viewer"},
        video_query_payload=lambda _parsed: (1, 1, 0, "tv"),
        services=SimpleNamespace(
            sources=SimpleNamespace(video_payload=lambda *_: {"file": {"path": path}},
                                    streaming_activity=nullcontext),
            traffic=SimpleNamespace(remaining=lambda _: None, record=lambda _, size: recorded.append(size)),
        ),
        web_auth=SimpleNamespace(is_admin=lambda _: False),
        send_response=responses.append, send_header=lambda *_: None,
        end_headers=rewrite if change == "before-body" else lambda: None,
        wfile=SimpleNamespace(write=write), close_connection=False,
    )
    CompatibilityHandler._serve_video(handler, urllib.parse.urlparse("/api/video"))
    assert responses == [206]
    expected = {"before-body": 0, "between-chunks": block, "during-read": block, "atomic-replace": len(original)}[change]
    assert bytes(sent) == original[:expected]
    assert recorded == [expected]
    assert handler.close_connection is (change != "atomic-replace")


@pytest.mark.parametrize("through_gateway", [False, True])
def test_interrupted_range_reports_a_truncated_body_over_http(tmp_path, monkeypatch, through_gateway):
    import http.client

    import httpx
    from ab_monitor.api import video_stream
    from ab_monitor.main import create_app
    from fastapi.testclient import TestClient
    from runtime_test_support import graph_for
    from test_metadata_callers import config_for

    block = 1024 * 1024
    path = tmp_path / "episode.mkv"
    path.write_bytes(b"a" * block + b"b" * block)
    original = path.stat()
    real_transfer = video_stream._transfer
    changed = False

    def interrupted_transfer(handler, *args):
        sink = handler.wfile
        sent = 0

        def write(data):
            nonlocal sent, changed
            count = sink.write(data)
            sent += count
            if sent == block and not changed:
                changed = True
                with path.open("r+b") as media:
                    media.seek(block)
                    media.write(b"z" * block)
                os.utime(path, ns=(original.st_atime_ns, original.st_mtime_ns))
            return count

        handler.wfile = SimpleNamespace(write=write)
        try:
            real_transfer(handler, *args)
        finally:
            handler.wfile = sink

    monkeypatch.setattr(video_stream, "_transfer", interrupted_transfer)
    with TestClient(create_app(config_for(tmp_path / "web"))) as client:
        assert client.post("/api/auth/setup", json={"username": "owner", "password": "controlled-password"}).status_code == 200
        runtime = client.app.state.runtime
        graph = graph_for(runtime)
        monkeypatch.setattr(graph.playback_sources, "video_payload", lambda *_args: {
            "file": {"path": path, "_stream_version": media_file_version(path.stat())},
        })
        route = "/api/video?bangumi_id=1&episode=1&file=0"
        headers = {"Range": f"bytes=0-{2 * block - 1}"}
        if through_gateway:
            with pytest.raises(httpx.RemoteProtocolError):
                client.get(route, headers=headers)
        else:
            address = urllib.parse.urlparse(runtime.compatibility_url)
            cookie = "; ".join(f"{key}={value}" for key, value in client.cookies.items())
            connection = http.client.HTTPConnection(address.hostname, address.port, timeout=2)
            try:
                connection.request("GET", route, headers={**headers, "Cookie": cookie})
                with connection.getresponse() as response:
                    assert response.status == 206
                    assert response.getheader("Content-Length") == str(2 * block)
                    with pytest.raises(http.client.IncompleteRead) as error:
                        response.read()
                assert error.value.partial == b"a" * block
            finally:
                connection.close()
        resumed = client.get(route, headers={"Range": f"bytes={block}-{2 * block - 1}"})
        assert resumed.status_code == 206
        assert resumed.content == b"z" * block

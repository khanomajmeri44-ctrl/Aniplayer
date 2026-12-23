"""A real interrupted stream through the runtime's guarded transport and the guarded media mount."""
from __future__ import annotations

import hashlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from ab_monitor.main import create_app
from ab_monitor.services.pikpak import PikPakService
from fastapi.testclient import TestClient
from test_pikpak_rescue_api import config_for

MIB = 1024 * 1024
PAYLOAD = bytes(range(256)) * 4997 + b"last"
ETAG = '"first-version"'


@pytest.fixture
def full_runtime(tmp_path, monkeypatch):
    media = (tmp_path / "media").resolve()
    media.mkdir()
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(media))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    with TestClient(create_app(config_for(tmp_path))) as client:
        yield PikPakService(client.app.state.runtime), media


@pytest.mark.parametrize("variant", ["etag", "checksum", "both", "wrong-range", "wrong-etag", "unverified"])
def test_runtime_reconnects_after_actual_stream_interruption(full_runtime, variant):
    app, root = full_runtime
    requests = []
    use_etag = variant not in {"checksum", "unverified"}
    use_digest = variant in {"checksum", "both", "wrong-etag", "wrong-range"}

    class CDN(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append((self.headers.get("Range"), self.headers.get("If-Range")))
            resumed = len(requests) > 1
            content = PAYLOAD[MIB:] if resumed else PAYLOAD[:MIB]
            self.send_response(206 if resumed else 200)
            self.send_header("content-length", str(len(content) if resumed else len(PAYLOAD)))
            if use_etag:
                self.send_header("eTag", '"different"' if resumed and variant == "wrong-etag" else ETAG)
            if resumed:
                offset = MIB - 9 if variant == "wrong-range" else MIB
                self.send_header("content-range", f"bytes {offset}-{len(PAYLOAD)-1}/{len(PAYLOAD)}")
            self.end_headers()
            self.wfile.write(content)

    block = 256 * 1024
    digest = hashlib.sha1(b"".join(hashlib.sha1(PAYLOAD[n:n + block]).digest()
                                   for n in range(0, len(PAYLOAD), block))).hexdigest()
    with ThreadingHTTPServer(("127.0.0.1", 0), CDN) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            target = root / "one" / "episode.mkv"

            def download():
                return app._download_to_file(
                    f"http://127.0.0.1:{server.server_port}/file", target, expected_size=len(PAYLOAD),
                    source_key="pikpak:source", digest=digest if use_digest else "",
                )

            if variant == "unverified":
                with pytest.raises(OSError):
                    download()
                assert len(requests) == 1 and not target.exists()
                return
            if variant.startswith("wrong"):
                with pytest.raises(ValueError, match="续传"):
                    download()
                assert not target.exists()
            else:
                assert download() == len(PAYLOAD)
                assert target.read_bytes() == PAYLOAD
            assert requests == [(None, None), (f"bytes={MIB}-", ETAG if use_etag else None)]
        finally:
            server.shutdown()
            thread.join(timeout=5)


@pytest.mark.parametrize("duplicate", ["", "etag", "content-range", "content-length"])
def test_transport_exposes_only_unambiguous_transfer_headers(duplicate):
    import io
    from email.message import Message
    from urllib.request import Request

    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.runtime.netdisk import GuardedNetdiskTransport

    response = io.BytesIO(PAYLOAD)
    response.headers = Message()
    response.headers["cOntent-LengTh"] = "25"
    response.headers["ETAG"] = ETAG
    response.headers["content-range"] = "bytes 1-25/26"
    response.headers["Set-Cookie"] = "private"
    response.headers["Location"] = "https://example.invalid/hidden"
    if duplicate:
        response.headers[duplicate] = "other"
    transport = GuardedNetdiskTransport(lambda *_: response, ContextExternalExecution())
    with transport.open(Request("https://example.invalid/asset"), 3) as stream:
        if duplicate:
            with pytest.raises(ValueError, match="重复"):
                _ = stream.headers
        else:
            assert stream.headers == {"Content-Length": "25", "ETag": ETAG, "Content-Range": "bytes 1-25/26"}
            assert response.tell() == 0
    assert response.closed


@pytest.mark.parametrize("change", ["unchanged", "toggle", "modified", "account"])
def test_restart_between_transfer_and_release_uses_persistent_evidence(tmp_path, monkeypatch, change):
    import shutil
    import subprocess
    from dataclasses import replace

    from ab_monitor.capabilities.external import ContextExternalExecution
    from ab_monitor.runtime.netdisk import GuardedNetdiskTransport
    from job_domain_test_support import read_job_rows
    from test_pikpak import NOW
    from test_pikpak_rolling import Drive

    if not shutil.which("ffmpeg"):
        pytest.skip("real video decoding needs FFmpeg")
    root = (tmp_path / "library").resolve()
    root.mkdir()
    source = tmp_path / "short.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=80x64:r=5:d=1",
                    "-c:v", "mpeg2video", str(source)], check=True)
    monkeypatch.setenv("AB_MONITOR_DOWNLOADS_HOST", str(root))
    monkeypatch.setenv("AB_MONITOR_DOWNLOADER_PATH", "/downloads")
    monkeypatch.setattr("ab_monitor.agents.network.pinned_public_target", lambda url: ("cdn.example", "93.184.216.34"))
    drive = Drive(root, media=source.read_bytes())

    def attach(client):
        app = PikPakService(client.app.state.runtime, clock=lambda: NOW)
        transport = GuardedNetdiskTransport(drive.open, ContextExternalExecution())
        app.capabilities = replace(app.capabilities, open_response=transport.open,
                                   proxy_ready=lambda: True, torrents=drive.qb.torrents)
        assert app._fetch_directory is not None
        assert app._fetch_root() == str(root)
        drive.service = app
        return app

    config = config_for(tmp_path)
    with TestClient(create_app(config)) as client:
        app = attach(client)
        app.capabilities.configuration.patch_services(
            {"pikpak_enabled": True, "pikpak_refresh_token": "fixture", "pikpak_stalled_hours": 2})
        assert drive.retrieve()["status"] == "succeeded"
        assert drive.item["cleanup"] == "pending"
        path = root / "Show" / "episode.mkv"
        assert path.read_bytes() == drive.payloads["video"]
        app.run_offload_cycle()
        queued = drive.job("pikpak_cleanup")
        epoch = app.settings().rolling_epoch

    with TestClient(create_app(config)) as client:
        app = attach(client)
        assert drive.item["cleanup_job_id"] == queued and app.settings().rolling_epoch == epoch
        if change == "toggle":
            for enabled in (False, True):
                app.capabilities.configuration.patch_services({"pikpak_rolling_enabled": enabled})
            assert app.settings().rolling_epoch != epoch
        elif change == "modified":
            path.write_bytes(b"X" * path.stat().st_size)
        elif change == "account":
            drive.subject = "other"
        app.run_cleanup_job(queued)
        job = read_job_rows(app.jobs)[queued]
        if change == "unchanged":
            assert job["status"] == "succeeded"
            assert drive.item["cleanup"] == "done" and drive.released == ["video"]
        else:
            assert job["status"] == "failed" and not drive.released
        assert path.is_file() and "private" in drive.entries

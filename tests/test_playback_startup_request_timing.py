"""Startup HTTP timings preserve transport contracts and expose no private data."""
from __future__ import annotations

import hashlib
import io
import json
import logging
from types import SimpleNamespace

import pytest
from ab_monitor.api.compatibility_handler import CompatibilityHandler
from ab_monitor.playback.presentation import PlaybackPresentationService


class Request(CompatibilityHandler):
    def __init__(self, path, *, role="admin", failure=None, duration=120):
        self.path, self.role = path, role
        self.calls = []
        self.status, self.response_headers = None, {}
        self.headers = {"X-Request-ID": "private-token-" + path, "Host": "player.example",
                        "Origin": "http://player.example", "Content-Length": "2"}
        self.rfile, self.wfile = io.BytesIO(b"{}"), io.BytesIO()

        def observe(kind, value):
            self.calls.append(kind)
            if failure == kind:
                raise FileNotFoundError("/private/media/secret.mkv")
            return value

        presentation = PlaybackPresentationService(
            video=lambda *_: observe("selection", {"item": {"id": 7, "cover": "https://image.example/cover"},
                "file": {"path": "/private/media/secret.mkv", "index": 0, "name": "secret.mkv",
                         "relative": "secret.mkv", "size": 100}, "files": []}),
            metadata=lambda _: observe("metadata", {"duration": duration, "height": 1080}),
            duration=lambda _: observe("duration", 120),
            cached_cover=lambda _: observe("cover", "/image"), multi_variant=lambda: False,
            quality_recipe=lambda _: observe("recipe", None))
        self.services = SimpleNamespace(video_meta=presentation.video_meta_payload,
            private_paths=lambda: ("/private/media",),
            web_auth=SimpleNamespace(has_users=lambda: True, is_admin=lambda user: user["id"] == "admin",
                has_permission=lambda user, _: user["id"] != "denied"),
            transcodes=SimpleNamespace(start_transcode_payload=lambda _: observe("start",
                {"ok": True, "ready": False, "status": "running", "key": "a" * 64})))

    def current_user(self):
        return None if self.role == "anonymous" else {"id": self.role}

    def handle_auth_get(self, _):
        return False

    handle_user_get = handle_auth_get
    handle_settings_get = handle_auth_get
    handle_auth_post = handle_auth_get
    handle_user_post = handle_auth_get
    handle_settings_post = handle_auth_get

    def send_response(self, code, message=None):
        self.status = code

    def send_header(self, name, value):
        self.response_headers[name] = value

    def end_headers(self):
        pass


def run(request):
    if request.path.startswith("/api/transcode/start"):
        request.do_POST()
    else:
        request.do_GET()
    return json.loads(request.wfile.getvalue())


def records(caplog):
    return [json.loads(r.message) for r in caplog.records if r.name == "uvicorn.error.playback_timing"]


@pytest.mark.parametrize("path,status,stage", [
    ("/api/video/meta?bangumi_id=7&episode=1", 200, "metadata_probe"),
    ("/api/transcode/start", 202, "transcode_start"),
])
def test_actual_startup_entry_publishes_one_private_header_trace(caplog, path, status, stage):
    request = Request(path)
    with caplog.at_level(logging.INFO, logger="uvicorn.error.playback_timing"):
        result = run(request)
    assert request.status == status and result["ok"] is True
    row, = records(caplog)
    assert row["outcome"] == "headers-ready" and row["status_code"] == status
    assert row["request_id_hash"] == hashlib.sha256(request.headers["X-Request-ID"].encode()).hexdigest()
    assert stage in [s["stage"] for s in row["stages"]]
    assert "private-token" not in caplog.text and "secret.mkv" not in caplog.text
    if status == 200:
        assert request.calls == ["selection", "metadata", "cover", "recipe"]
        assert [s["stage"] for s in row["stages"]] == ["auth", "selection", "metadata_probe", "metadata_cover", "quality_recipe"]


@pytest.mark.parametrize("path", ["/api/video/meta?bangumi_id=7&episode=1", "/api/transcode/start"])
@pytest.mark.parametrize("role,status", [("anonymous", 401), ("denied", 403)])
def test_rejected_startup_never_runs_business_calls(caplog, path, role, status):
    request = Request(path, role=role)
    with caplog.at_level(logging.INFO, logger="uvicorn.error.playback_timing"):
        run(request)
    assert request.status == status and request.calls == []
    row, = records(caplog)
    assert row["status_code"] == status
    assert [s["stage"] for s in row["stages"]] in ([], ["auth"])


@pytest.mark.parametrize("path,failure,status,stage", [
    ("/api/video/meta?bangumi_id=7&episode=1", "metadata", 404, "metadata_probe"),
    ("/api/transcode/start", "start", 400, "transcode_start"),
])
def test_error_keeps_status_redaction_and_next_request_context(caplog, path, failure, status, stage):
    with caplog.at_level(logging.INFO, logger="uvicorn.error.playback_timing"):
        bad = Request(path, failure=failure)
        result = run(bad)
        good = Request("/api/video/meta?bangumi_id=7&episode=1", duration=0)
        assert run(good)["duration"] == 120
    assert bad.status == status and "/private/media" not in json.dumps(result)
    first, second = records(caplog)
    assert {"stage": stage, "outcome": "error"}.items() <= next(s for s in first["stages"] if s["stage"] == stage).items()
    assert "metadata_duration" in [s["stage"] for s in second["stages"]]
    assert "transcode_start" not in [s["stage"] for s in second["stages"]]
    assert "secret.mkv" not in caplog.text

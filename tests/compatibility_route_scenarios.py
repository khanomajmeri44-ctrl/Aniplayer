"""Controlled HTTP replay; no legacy import or network beyond the owned loopback server."""

from __future__ import annotations

import base64
import http.client
import http.server
import json
import re
import tempfile
import threading
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

from ab_monitor.api.compatibility_ports import CompatibilityCapabilities, TrafficAccounting

METHOD_BINDINGS = {
    "configuration": ["app_settings_payload", "test_ai_settings_payload", "update_app_settings_payload"],
    "catalog": ["start_background_refresh", "status_snapshot"],
    "follows": ["annotate_user_follows", "user_follow_payload"],
    "browse": ["mikan_calendar_payload", "mikan_detail_payload", "mikan_search_payload", "refresh_mikan_payload"],
    "subscriptions": ["subscribe_mikan_payload"],
    "downloads": ["replacement_download_payload", "replacement_options_payload", "retry_download_payload"],
    "planning": ["bulk_upload_plan_payload", "upload_filename_check_payload", "upload_preflight_payload"],
    "uploads": ["upload_for_episode_file", "upload_for_source", "upload_for_torrent"],
    "sources": ["video_payload"],
    "subtitles": ["delete_subtitle_payload", "subtitle_payload", "subtitle_vtt_payload", "upload_subtitle_payload"],
    "opensubtitles": ["download_opensubtitles_payload", "test_opensubtitles_settings_payload"],
    "fonts": ["resolve_system_font_path", "upload_subtitle_font_payload"],
    "transcodes": [
        "touch_transcode_activity",
        "start_transcode_payload",
        "stop_transcode_payload",
        "transcode_heartbeat_payload",
        "transcode_status_payload",
    ],
    "transcode_store": ["collect_active_transcode_keys_locked", "read_transcode_status", "transcode_paths"],
    "jobs": ["enqueue_subscribe_job", "enqueue_upload_finalize_job", "job_action_payload", "jobs_payload"],
}

PATHS = [
    "/api/ab/subscribe",
    "/api/auth/login",
    "/api/auth/logout",
    "/api/auth/setup",
    "/api/auth/state",
    "/api/bulk-upload-plan",
    "/api/jobs",
    "/api/mikan/calendar",
    "/api/mikan/refresh",
    "/api/mikan/search",
    "/api/replacement/download",
    "/api/replacement/options",
    "/api/retry-download",
    "/api/settings",
    "/api/settings/subtitle-fonts/upload",
    "/api/settings/test-ai",
    "/api/settings/test-opensubtitles",
    "/api/status",
    "/api/subtitle-fonts/system",
    "/api/subtitles",
    "/api/subtitles/delete",
    "/api/subtitles/opensubtitles",
    "/api/subtitles/upload",
    "/api/subtitles/vtt",
    "/api/transcode/active",
    "/api/transcode/heartbeat",
    "/api/transcode/start",
    "/api/transcode/status",
    "/api/transcode/stop",
    "/api/upload",
    "/api/upload-episode",
    "/api/upload-filename-check",
    "/api/upload-preflight",
    "/api/upload-source",
    "/api/user-follow",
    "/api/users",
    "/api/users/update",
    "/api/video",
    "/api/video/meta",
    "/api/mikan/bangumi/3",
    "/api/transcode/hls/fixed/index.m3u8",
    "/api/transcode/hls/fixed/segment.ts",
    "/api/unknown",
    "/static/test.txt",
    "/static/../outside.txt",
    "/static/episode-thumbnails/test.txt",
    "/api/subtitle-fonts/system?id=fixed",
]


def capture(handler_type):
    methods = [name for names in METHOD_BINDINGS.values() for name in names] + ["video_meta_payload"]
    paths = PATHS

    class Auth:
        COOKIE_NAME = "fixed-session"

        def verify_session(self, value):
            return None if value in {None, "anonymous"} else {"id": value, "username": value}

        def has_permission(self, user, permission):
            return bool(user and user["id"] != "denied")

        def has_users(self):
            return True

        def is_admin(self, user):
            return user["id"] == "admin"

        def public_state(self, user):
            return {"ok": True, "initialized": True, "authenticated": bool(user), "user": user}

        def list_users(self):
            return [{"id": "normal", "username": "normal"}]

        def create_user(self, *a, **k):
            return {"id": "created", "username": "created"}

        def update_user(self, *a, **k):
            return {"id": "updated", "username": "updated"}

        def safe_user(self, user):
            return user

        def create_first_user(self, *a):
            return {"id": "created", "username": "created"}

        def authenticate(self, *a):
            return {"id": "normal", "username": "normal"}

        def make_session(self, user):
            return "fixed-token"

        def session_cookie(self, token):
            return "fixed-session=" + token + "; Path=/; HttpOnly; SameSite=Lax"

        def clear_cookie(self):
            return "fixed-session=; Path=/; Max-Age=0"

        def traffic_remaining_bytes(self, user):
            return 3 if user["id"] == "quota" else None

        def record_traffic(self, user, size):
            calls.append(["traffic", size])

    calls = []

    def normalize(value):
        if isinstance(value, Path):
            return "<fixture>/" + value.name
        if hasattr(value, "read"):
            return "<stream>"
        if isinstance(value, dict):
            return {k: normalize(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [normalize(v) for v in value]
        return value

    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        static = root / "static"
        static.mkdir()
        (static / "test.txt").write_text("static-contract")
        (static / "episode-thumbnails").mkdir()
        (static / "episode-thumbnails/test.txt").write_text("private-frame")
        video = root / "episode.mp4"
        video.write_bytes(b"0123456789")
        (root / "index.m3u8").write_text("#EXTM3U\n#EXT-X-ENDLIST\n")
        (root / "segment.ts").write_bytes(b"segment")

        def operation(name):
            def invoke(*args, **kwargs):
                calls.append([name, normalize(args), normalize(kwargs)])
                if name == "video_payload":
                    return {"file": {"path": video, "size": 10, "name": "episode.mp4"}, "files": []}
                if name == "video_meta_payload":
                    return {
                        "ok": True,
                        "file": {"size": 10, "name": "episode.mp4", "relative": "episode.mp4"},
                        "files": [],
                        "duration": 120,
                    }
                if name == "subtitle_vtt_payload":
                    return "WEBVTT\n\n00:00:01.000 --> 00:00:02.000\nhello\n"
                if name == "resolve_system_font_path":
                    return static / "test.txt"
                if name == "transcode_paths":
                    return (root, root / "index.m3u8", root / "status.json", root / "log.txt")
                if name == "collect_active_transcode_keys_locked":
                    return ["fixed"]
                if name == "annotate_user_follows":
                    return args[0]
                if name == "app_settings_payload":
                    return {"ok": True, "services": {"downloads_host": "private"}, "ui": {"theme": "fixed"}}
                return {"ok": True, "marker": name, "status": "running", "ready": False}

            return invoke

        monitor = SimpleNamespace(**{name: operation(name) for name in methods if name != "settings"})
        monitor.settings = SimpleNamespace(static_dir=static)
        monitor.touch_transcode_activity = operation("touch_transcode_activity")
        handled = threading.Event()

        class Bound(handler_type):
            def log_message(self, *args):
                pass

            def handle_one_request(self):
                try:
                    super().handle_one_request()
                finally:
                    # Reading Content-Length bytes can finish on the client
                    # before server-side traffic accounting after the write.
                    handled.set()

        auth = Auth()
        groups = {
            name: SimpleNamespace(**{method: getattr(monitor, method) for method in names})
            for name, names in METHOD_BINDINGS.items()
        }
        groups["sources"].streaming_activity = nullcontext
        groups["transcode_store"].read_persisted_status = lambda _key: {}
        groups["transcode_store"].check_hls_mount = lambda _status: None
        groups["jobs"] = SimpleNamespace(
            list_owned=operation("jobs_payload"),
            apply_action=operation("job_action_payload"),
            submit_subscription=operation("enqueue_subscribe_job"),
            submit_finalization=operation("enqueue_upload_finalize_job"),
        )
        Bound.services = CompatibilityCapabilities(
            web_auth=auth,
            update_user=auth.update_user,
            traffic=TrafficAccounting(auth.traffic_remaining_bytes, auth.record_traffic),
            video_meta=monitor.video_meta_payload,
            static_root=lambda: static,
            private_paths=lambda: (),
            **groups,
        )

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Bound)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        scenarios = []
        try:
            for role in ["anonymous", "denied", "normal", "admin", "quota"]:
                for path in paths:
                    for method in ["GET", "POST", "HEAD"]:
                        target = (
                            path
                            + ("&" if "?" in path else "?")
                            + "bangumi_id=3&episode=1&file=0&key=fixed&filename=fixed.mp4"
                        )
                        headers = {"Cookie": "fixed-session=" + role, "Content-Type": "application/json"}
                        body = (
                            json.dumps(
                                {
                                    "username": "fixed",
                                    "password": "fixed",
                                    "bangumi_id": 3,
                                    "episode": 1,
                                    "file": 0,
                                    "user_id": "normal",
                                    "enabled": True,
                                    "filename": "fixed.mp4",
                                }
                            ).encode()
                            if method == "POST"
                            else None
                        )
                        connection = http.client.HTTPConnection(*server.server_address, timeout=5)
                        calls.clear()
                        handled.clear()
                        connection.request(method, target, body=body, headers=headers)
                        response = connection.getresponse()
                        data = response.read()
                        assert handled.wait(5), "HTTP replay handler did not complete"
                        response_headers = {
                            k.lower(): v for k, v in response.getheaders() if k.lower() not in {"date", "server"}
                        }
                        if path in {"/api/video", "/api/transcode/hls/fixed/segment.ts"} and "etag" in response_headers:
                            assert re.fullmatch(r'"[0-9a-f]{64}"', response_headers["etag"])
                            response_headers["etag"] = "$MEDIA_VERSION"
                        scenarios.append(
                            {
                                "role": role,
                                "path": path,
                                "method": method,
                                "status": response.status,
                                "headers": response_headers,
                                "body": base64.b64encode(data).decode(),
                                "calls": list(calls),
                            }
                        )
                        connection.close()
            for method, body, extra in [
                ("POST", b"{}", {"Origin": "https://other.example"}),
                ("POST", b"[]", {}),
                ("POST", b"{", {}),
                ("PUT", b"{}", {}),
                ("PATCH", b"{}", {}),
                ("DELETE", b"{}", {}),
            ]:
                connection = http.client.HTTPConnection(*server.server_address, timeout=5)
                calls.clear()
                handled.clear()
                connection.request(
                    method, "/api/settings", body=body, headers={"Cookie": "fixed-session=admin", **extra}
                )
                r = connection.getresponse()
                data = r.read()
                assert handled.wait(5), "HTTP replay handler did not complete"
                scenarios.append(
                    {
                        "case": method + "-" + body.decode() + "-" + str(extra),
                        "status": r.status,
                        "headers": {k.lower(): v for k, v in r.getheaders() if k.lower() not in {"date", "server"}},
                        "body": base64.b64encode(data).decode(),
                        "calls": list(calls),
                    }
                )
                connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join()
        return scenarios

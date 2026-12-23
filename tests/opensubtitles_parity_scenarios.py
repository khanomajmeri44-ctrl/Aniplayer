"""Replay 32 actual original OpenSubtitles observations against only new owners."""

import contextlib
import gzip
import hashlib
import io
import json
import tempfile
import threading
import urllib.error
import zipfile
from pathlib import Path
from types import SimpleNamespace

from ab_monitor.playback.opensubtitles import OpenSubtitlesService
from ab_monitor.playback.subtitle_mutations import subtitle_file_version, subtitle_version_id
from ab_monitor.playback.subtitle_providers import OpenSubtitlesProvider
from ab_monitor.playback.subtitle_rules import subtitle_public_id
from ab_monitor.playback.subtitles import SubtitleService


def _observation(label, tmp_path, SRT, valid):
    with tempfile.TemporaryDirectory(dir=tmp_path) as folder:
        root = Path(folder).resolve()
        video = root / "Demo S01E01.mkv"
        video.write_bytes(b"preserve-media")
        subtitle = SubtitleService(
            configuration=lambda: SimpleNamespace(ffmpeg_path="unused"),
            cache=None,
            ensure_media_file_path=lambda p: p,
            extraction_lock=lambda key: threading.Lock(),
            timestamp=lambda: "",
            video=lambda *a: owner.video_payload(*a),
            embedded_streams=lambda p: [],
        )
        subtitle.subtitle_payload = lambda *a: {"subtitles": [{"id": "controlled-local"}]}
        # 假域名(controlled.invalid)回放: 下载公网门注入直通——fake-ip DNS
        # 环境下真实门禁必拒; 真实门语义由 test_security_review_20261105 覆盖。
        provider = OpenSubtitlesProvider(transport=lambda: opener(None, "opensubtitles"),
                                         target_gate=lambda _host: False)
        owner = OpenSubtitlesService(
            configuration=lambda: credentials,
            timeout=lambda: 3,
            validate_base_url=lambda url: url,
            provider=provider,
            video=lambda *a: owner.video_payload(*a),
            save_subtitle=subtitle.store_external_subtitle,
            clock=lambda: next(times),
        )
        credentials = {
            "opensubtitles_enabled": label != "settings-disabled",
            "opensubtitles_api_key": "" if label in ["settings-empty", "test-empty"] else "controlled-test-key",
            "opensubtitles_base_url": "https://controlled.invalid/api/v1/",
        }
        owner.settings = SimpleNamespace(downloads_host=root, bgm_timeout_seconds=3)
        owner.app_settings = SimpleNamespace(
            private_payload=lambda: {"subtitles": credentials}, validate_opensubtitles_base_url=lambda url: url
        )
        owner.video_payload = lambda *a: {
            "episode": 1,
            "file": {"path": video, "name": video.name},
            "item": {"title": "Demo [group] (TV)"},
        }
        owner.ensure_media_file_path = lambda p: p
        owner.subtitle_payload = lambda *a: {"subtitles": [{"id": "controlled-local"}]}
        trace = []
        attempts = [0]

        def opened(req, timeout):
            attempts[0] += 1
            trace.append(
                {
                    "url": req.full_url,
                    "method": req.get_method(),
                    "headers": sorted(req.header_items()),
                    "body": req.data.decode() if req.data is not None else None,
                    "timeout": timeout,
                }
            )
            if label in ["request-http-error", "test-http-error"] or (
                label == "download-http-retry" and attempts[0] == 1
            ):
                raise urllib.error.HTTPError(req.full_url, 429, "controlled", {}, None)
            if label in ["request-url-retry", "test-url-retry", "download-url-retry"] and attempts[0] == 1:
                raise urllib.error.URLError("controlled")
            if label == "request-empty":
                raw = b""
            elif label == "request-bad-json":
                raw = b"invalid"
            elif label.startswith("download-"):
                raw = SRT
            elif label == "test-unrecognized":
                raw = b"{}"
            elif label == "test-entries-only":
                raw = b'{"data":[]}'
            elif label.startswith("test-"):
                raw = b'{"data":[],"total":3}'
            else:
                raw = json.dumps(valid).encode()
            return io.BytesIO(raw)

        def opener(settings, purpose):
            trace.append({"purpose": purpose})
            return SimpleNamespace(open=opened)

        search_attempts = [0]

        def request(path, **kwargs):
            search_attempts[0] += 1
            trace.append({"path": path, **kwargs})
            if label == "search-all-fail" or (label == "search-language-fallback" and search_attempts[0] < 3):
                raise ValueError("controlled language rejection")
            if label == "search-malformed":
                return {
                    "data": [
                        None,
                        {"attributes": None},
                        {"attributes": {"files": [None]}},
                        {"attributes": {"files": [{"file_id": 0}]}},
                        {"attributes": {"files": [{"file_id": 5}], "language": "en", "download_count": 8}},
                        {
                            "attributes": {
                                "files": [{"file_id": 6, "file_name": "zh.srt"}],
                                "language": "chi",
                                "download_count": 2,
                            }
                        },
                    ]
                }
            if path == "/download":
                return (
                    []
                    if label == "download-bad-ticket"
                    else {}
                    if label == "download-no-link"
                    else {"link": "https://controlled.invalid/file", "file_name": "remote.srt"}
                )
            return valid

        if label.startswith("search-") or label in [
            "download-good",
            "download-gzip",
            "download-zip",
            "download-no-results",
            "download-bad-ticket",
            "download-no-link",
        ]:
            owner.opensubtitles_request = request
        if label in [
            "download-good",
            "download-gzip",
            "download-zip",
            "download-no-results",
            "download-bad-ticket",
            "download-no-link",
        ]:
            owner._search_for_video = lambda *a: {
                "ok": True,
                "results": []
                if label == "download-no-results"
                else [
                    {
                        "file_id": 23,
                        "name": "controlled.zh.srt",
                        "language": "zh-cn",
                        "downloads": 4,
                        "ratings": "",
                        "source": "opensubtitles",
                    }
                ],
                "query": "controlled-query",
            }
            data = SRT
            if label == "download-gzip":
                data = gzip.compress(SRT, mtime=0)
            if label == "download-zip":
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as z:
                    z.writestr("inside.zh.srt", SRT)
                data = buf.getvalue()

            def download(url):
                trace.append({"download": url})
                return data

            owner.opensubtitles_download_bytes = download
        row = {"label": label}
        times = iter([10000, 10000.025])
        with contextlib.nullcontext():
            try:
                if label.startswith("settings-"):
                    value = owner.opensubtitles_settings()
                elif label.startswith("search-"):
                    value = owner.search_opensubtitles_payload(8, 1, 0)
                elif label in [
                    "download-good",
                    "download-gzip",
                    "download-zip",
                    "download-no-results",
                    "download-bad-ticket",
                    "download-no-link",
                ]:
                    value = owner.download_opensubtitles_payload(8, 1, 0)
                elif label.startswith("download-"):
                    value = owner.opensubtitles_download_bytes(
                        "http://controlled.invalid/file"
                        if label == "download-invalid-scheme"
                        else "https:///file"
                        if label == "download-missing-host"
                        else "https://controlled.invalid/file"
                    )
                elif label.startswith("test-"):
                    value = owner.test_opensubtitles_settings_payload(
                        {
                            "subtitles": {"clear_opensubtitles_api_key": True}
                            if label == "test-clear"
                            else {"opensubtitles_api_key": "x" * 4097}
                            if label == "test-long-key"
                            else {}
                        }
                    )
                else:
                    value = (
                        owner.opensubtitles_request("/download", data={"file_id": 23})
                        if label == "post-download-ticket"
                        else owner.opensubtitles_request(
                            "/subtitles", query={"query": "Demo", "languages": "", "episode_number": 0, "missing": None}
                        )
                    )
                if isinstance(value, bytes):
                    value = {"bytes_hex": value.hex()}
                row["result"] = value
            except Exception as e:
                row["error"] = {"type": type(e).__name__, "message": str(e)}
        ids = {subtitle_public_id(p): "<ID:" + p.name + ">" for p in root.iterdir()}
        ids.update({
            subtitle_version_id(root.resolve() / p.name, subtitle_file_version(p.lstat())): "<ID:" + p.name + ">"
            for p in root.iterdir()
        })

        def normalize(v):
            if isinstance(v, str):
                return ids.get(v, v.replace(str(root), "<ROOT>"))
            if isinstance(v, (list, tuple)):
                return [normalize(x) for x in v]
            if isinstance(v, dict):
                return {k: normalize(x) for k, x in v.items()}
            return v

        row.update(
            trace=trace,
            source_unchanged=video.read_bytes() == b"preserve-media",
            files={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in root.iterdir() if p.is_file()},
        )
        return normalize(row)


def observations(tmp_path):
    SRT = b"1\n00:00:01,000 --> 00:00:02,000\ncontrolled\n"
    valid = {
        "data": [
            {
                "attributes": {
                    "files": [{"file_id": 23, "file_name": "controlled.zh.srt"}],
                    "language": "zh-cn",
                    "download_count": 4,
                }
            }
        ]
    }
    labels = [
        "settings-enabled",
        "settings-disabled",
        "settings-empty",
        "get-clean-query",
        "post-download-ticket",
        "request-empty",
        "request-bad-json",
        "request-http-error",
        "request-url-retry",
        "download-https",
        "download-http-retry",
        "download-url-retry",
        "download-invalid-scheme",
        "download-missing-host",
        "search-normal",
        "search-language-fallback",
        "search-all-fail",
        "search-malformed",
        "download-good",
        "download-gzip",
        "download-zip",
        "download-no-results",
        "download-bad-ticket",
        "download-no-link",
        "test-good",
        "test-entries-only",
        "test-unrecognized",
        "test-http-error",
        "test-url-retry",
        "test-clear",
        "test-empty",
        "test-long-key",
    ]
    rows = []
    for label in labels:
        rows.append(_observation(label, tmp_path, SRT, valid))
    return rows

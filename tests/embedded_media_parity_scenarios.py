from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import secrets
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from ab_monitor.media_storage import MediaStorageGuard, MediaStorageHang


def make_owner(settings, cache):
    from ab_monitor.playback.embedded import EmbeddedMediaService

    return EmbeddedMediaService(
        configuration=lambda: settings,
        cache=cache,
        ensure_media_file_path=lambda p: p,
        probe=SimpleNamespace(run_probe=None),
        commands=MediaStorageGuard(),
        timestamp=lambda: "2000-01-01T00:00:00",
        process_locks=lambda key: contextlib.nullcontext(),
    )


def observations(base, owner_factory=None, rules=None, probe_context=None, clock_context=None):
    if rules is None:
        from ab_monitor.playback import embedded_rules as rules
    def fixture_video_key(media):
        stat = media.stat()
        if owner_factory is make_owner:
            from ab_monitor.playback.rules import media_cache_key

            return media_cache_key(media.resolve(), stat)
        return hashlib.sha256(f"{media.resolve()}\x00{stat.st_size}\x00{stat.st_mtime_ns}".encode()).hexdigest()

    owner_factory = owner_factory or make_owner
    probe_context = probe_context or (lambda owner, callback: mock.patch.object(owner.probe, "run_probe", callback))
    clock_context = clock_context or (lambda owner: contextlib.nullcontext())
    base = Path(base).resolve()
    result = {}

    def subtitle(index, codec="subrip", **kw):
        return dict(index=index, codec_type="subtitle", codec_name=codec, **kw)

    def font(index, size=4, codec="ttf", **kw):
        return dict(index=index, codec_type="attachment", codec_name=codec, extradata_size=size, **kw)

    cases = [
        ("empty", {}),
        (
            "mixed",
            {
                "streams": [
                    subtitle(
                        2, tags={"title": "简体 注释", "language": "zh-cn"}, disposition={"default": 1, "forced": 0}
                    ),
                    subtitle(3, "ass", tags={"language": "zh-Hant"}),
                    subtitle(4, "hdmv_pgs_subtitle"),
                    font(5, tags={"filename": "../字体 demo.ttf", "mimetype": "font/ttf"}),
                ]
            },
        ),
        ("unknown-text", {"streams": [subtitle(0, "webvtt", tags={"title": "English", "language": "en"})]}),
        (
            "subtitle-invalid-codecs",
            {"streams": [subtitle(i, c) for i, c in enumerate(["", "bin_data", "none", "unknown"])]},
        ),
        ("subtitle-invalid-index", {"streams": [subtitle("invalid"), subtitle(None), subtitle(-1)]}),
        (
            "subtitle-commentary",
            {"streams": [subtitle(1, "ass", disposition={"comment": 1, "forced": 1, "default": 0})]},
        ),
        ("subtitle-invalid-tags", {"streams": [subtitle(1, tags=["not-dict"], disposition=["bad"])]}),
        (
            "font-invalid-types",
            {
                "streams": [
                    font(1, codec="bin_data"),
                    font("bad"),
                    font(3, 0),
                    font(4, -1),
                    font(5, 64 * 1024 * 1024 + 1),
                    font(6, "bad"),
                ]
            },
        ),
        (
            "font-safe-fallback",
            {
                "streams": [
                    font(1, tags={"filename": "../../malware.exe"}),
                    font(2, codec="otf"),
                    font(3, tags={"filename": "a%00b.ttf"}),
                ]
            },
        ),
        ("font-count-limit", {"streams": [font(i) for i in range(65)] + [subtitle(70, "ass")]}),
        ("font-total-limit", {"streams": [font(i, 64 * 1024 * 1024) for i in range(5)] + [subtitle(7, "ssa")]}),
        ("font-invalid-tags", {"streams": [font(1, tags="bad")]}),
        ("non-subtitle-streams", {"streams": [dict(index=0, codec_type="video", codec_name="h264")]}),
        ("cached", None),
        ("cached-invalid-rows", None),
        ("failed-process", None),
        ("timeout", None),
        ("storage-hang", None),
        ("invalid-json", None),
        ("invalid-root", []),
        ("invalid-stream", [None]),
        ("without-cache", {"streams": [subtitle(1)]}),
    ]
    for name, raw in cases:
        folder = base / name
        media_dir = folder / "media"
        media_dir.mkdir(parents=True)
        media = media_dir / "video.mkv"
        media.write_bytes(b"controlled-media")
        os.utime(media, ns=(1000000000000, 1000000000000))
        settings = SimpleNamespace(
            downloads_host=media_dir,
            static_dir=folder / "static",
            transcode_dir=folder / "transcodes",
            ffprobe_path="controlled-ffprobe",
            ffmpeg_path="controlled-ffmpeg",
        )
        key = fixture_video_key(media)
        trace = []
        saved = []
        historical = {
            "subtitles": [
                {
                    "id": "historical",
                    "codec": "ass",
                    "title": "繁体 commentary",
                    "language_code": "zh-hant",
                    "unknown_extension": {"keep": True},
                }
            ],
            "fonts": [{"stream_index": 4, "name": "historical.ttf", "unknown": True}],
        }
        if name == "cached-invalid-rows":
            historical = {
                "subtitles": [None, 3, {"codec": "subrip", "name": "简体"}],
                "fonts": [None, {"name": "keep.ttf"}],
            }

        def read(ns, k, ttl, *, historical=historical, name=name, trace=trace):
            trace.append(["read", ns, k, ttl])
            return copy.deepcopy(historical) if name.startswith("cached") else None

        def save(ns, k, value, *, saved=saved):
            saved.append([ns, k, copy.deepcopy(value)])

        owner = owner_factory(settings, None if name == "without-cache" else SimpleNamespace(get=read, set=save))

        def probe(command, path, timeout, *, name=name, raw=raw, trace=trace):
            trace.append(["probe", command, str(path), timeout])
            if name == "timeout":
                raise subprocess.TimeoutExpired(command, timeout)
            if name == "storage-hang":
                raise MediaStorageHang("controlled")
            data = raw if name != "invalid-stream" else {"streams": raw}
            return subprocess.CompletedProcess(
                command,
                1 if name == "failed-process" else 0,
                b"{" if name == "invalid-json" else json.dumps(data).encode(),
                b"error",
            )

        def norm(value, *, folder=folder, key=key, media=media):
            if isinstance(value, str):
                value = value.replace(str(folder), "<ROOT>").replace(key, "<VIDEO_KEY>")
                for index in range(-1, 71):
                    public = hashlib.sha256(f"{media.resolve()}::subtitle-stream::{index}".encode()).hexdigest()[:24]
                    value = value.replace(public, f"<STREAM_{index}>")
                return value
            if isinstance(value, list):
                return [norm(x) for x in value]
            if isinstance(value, dict):
                return {norm(k): norm(v) for k, v in value.items()}
            return value

        with probe_context(owner, probe):
            try:
                value = owner.embedded_subtitle_assets(media)
                error = None
            except Exception as e:
                value = None
                error = [type(e).__name__, str(e)]
        result["assets-" + name] = norm(
            {
                "value": value,
                "error": error,
                "trace": trace,
                "saved": saved,
                "source_unchanged": media.read_bytes() == b"controlled-media",
                "historical_input": historical if name.startswith("cached") else None,
            }
        )
    for name in [
        "no-attachments",
        "successful",
        "warm-marker",
        "existing-incomplete",
        "process-failed",
        "process-timeout",
        "missing-output",
        "size-mismatch",
        "hardlink-fallback",
        "zero-output",
        "oversized-output",
    ]:
        folder = base / ("bundle-" + name)
        media_dir = folder / "media"
        media_dir.mkdir(parents=True)
        media = media_dir / "video.mkv"
        media.write_bytes(b"controlled-media")
        os.utime(media, ns=(1000000000000, 1000000000000))
        fonts = folder / "static/fonts"
        fonts.mkdir(parents=True)
        for fname, data in [("z.ttf", b"uploaded-z"), ("A.otf", b"uploaded-a"), ("ignored.txt", b"ignored")]:
            p = fonts / fname
            p.write_bytes(data)
            os.utime(p, ns=(1000000000000, 1000000000000))
        uploaded_stamp = hashlib.sha256(
            "\n".join(
                f"{p.name}\x00{p.stat().st_size}\x00{p.stat().st_mtime_ns}"
                for p in sorted(fonts.iterdir(), key=lambda p: p.name.lower())
                if p.suffix in {".ttf", ".otf", ".woff", ".woff2"}
            ).encode()
        ).hexdigest()[:16]
        video_key = fixture_video_key(media)
        bundle_epoch = "font-bundle-v3" if owner_factory is make_owner else "font-bundle-v2"
        bundle_key = hashlib.sha256(f"{video_key}\x00{uploaded_stamp}\x00{bundle_epoch}".encode()).hexdigest()
        root = folder / "transcodes/subtitle-fonts"
        target = root / bundle_key
        if name in ["warm-marker", "existing-incomplete"]:
            target.mkdir(parents=True)
            (target / (".complete.json" if name == "warm-marker" else "stale")).write_bytes(b'{"historical":true}')
        settings = SimpleNamespace(
            downloads_host=media_dir,
            static_dir=folder / "static",
            transcode_dir=folder / "transcodes",
            ffprobe_path="controlled-ffprobe",
            ffmpeg_path="controlled-ffmpeg",
        )
        owner = owner_factory(settings, None)
        trace = []
        owner.ensure_media_file_path = lambda p: p
        attachments = [] if name == "no-attachments" else [{"stream_index": 2, "name": "embedded.ttf", "size": 4}]

        def attached(p, *, attachments=attachments, trace=trace, bound=None):
            trace.append(["attachments", str(p)])
            return attachments

        owner.embedded_font_attachments = attached

        def render(command, *, name=name, trace=trace, media=media, **kwargs):
            descriptors = kwargs.pop("pass_fds", ())
            if descriptors:
                assert command[-6].rsplit("/", 1)[-1] == str(descriptors[0])
                assert os.fstat(descriptors[0]).st_ino == media.stat().st_ino
                command = command.copy()
                command[-6] = str(media)
            trace.append(["command", command, kwargs])
            if name == "process-timeout":
                raise subprocess.TimeoutExpired(command, kwargs["timeout"])
            if name not in ["missing-output", "process-failed"]:
                p = Path(command[command.index("-dump_attachment:2") + 1])
                p.write_bytes(b"" if name == "zero-output" else b"wrong-size" if name == "size-mismatch" else b"font")
                if name == "oversized-output":
                    with p.open("wb") as handle:
                        handle.truncate(64 * 1024 * 1024 + 1)
            return subprocess.CompletedProcess(
                command, 1 if name == "process-failed" else 0, b"", b"controlled-extraction-failure"
            )

        original_link = os.link

        def link(left, right, *, name=name, original_link=original_link, trace=trace):
            trace.append(["link", str(left), str(right)])
            if name == "hardlink-fallback":
                raise OSError("controlled hardlink failure")
            return original_link(left, right)

        def norm(value, *, bundle_key=bundle_key, folder=folder):
            if isinstance(value, str):
                return (
                    value.replace(str(folder), "<ROOT>")
                    .replace(bundle_key, "<BUNDLE_KEY>")
                    .replace(f".{os.getpid()}.{threading.get_ident()}.controlled-nonce.tmp", ".PID.THREAD.tmp")
                    .replace(f".{os.getpid()}.{threading.get_ident()}.tmp", ".PID.THREAD.tmp")
                )
            if isinstance(value, Path):
                return norm(str(value))
            if isinstance(value, (list, tuple)):
                return [norm(x) for x in value]
            if isinstance(value, dict):
                return {norm(k): norm(v) for k, v in value.items()}
            return value

        with (
            mock.patch.object(subprocess, "run", render),
            clock_context(owner),
            # This transcript observes an immediate launch at a fixed instant.
            # Queue delay and expiration use a separate real-clock test.
            mock.patch("ab_monitor.media_storage.time.monotonic", return_value=1000.0),
            mock.patch.object(os, "link", link),
            mock.patch.object(secrets, "token_hex", lambda size: "controlled-nonce"),
        ):
            try:
                value = owner.ensure_subtitle_font_bundle(media)
                error = None
            except Exception as e:
                value = None
                error = [type(e).__name__, str(e)]
        files = {
            str(p.relative_to(folder)): (
                p.read_bytes().replace(str(folder).encode(), b"<ROOT>")
                if p.name == ".complete.json"
                else p.read_bytes()
            ).hex()
            for p in folder.rglob("*")
            if p.is_file() and p != media
        }
        result["bundle-" + name] = norm(
            {
                "value": value,
                "error": error,
                "trace": trace,
                "files": files,
                "source_unchanged": media.read_bytes() == b"controlled-media",
                "locks": sorted(getattr(owner, "_locks", getattr(owner, "subtitle_extract_locks", {}))),
            }
        )
    for value in [
        None,
        "",
        "ass",
        ".SSA",
        "SRT",
        "hdmv_pgs_subtitle",
        "DVD_SUBTITLE",
        "webvtt",
        "zh-cn",
        "zh-Hant",
        "中文",
        "jpSC signs & songs",
        "English commentary",
        "简体 评论",
        "繁体",
        "japanese",
        "unknown",
    ]:
        result["rules-" + str(value)] = {
            "render": rules.subtitle_render_mode_for_codec(value),
            "language": rules.subtitle_language_label(value),
            "role": rules.subtitle_track_role(value),
            "image": rules.is_image_subtitle_codec(value),
        }
    return result

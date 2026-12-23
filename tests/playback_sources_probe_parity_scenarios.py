"""Controlled inputs and genuine original observations; no legacy imports or copied domain rules."""

import copy
import json
import os
import subprocess
from types import SimpleNamespace


def cache_key(path):
    from ab_monitor.playback.rules import video_cache_key

    return video_cache_key(path)


def make_probe(settings, cache, probe):
    from ab_monitor.playback.probe import MediaProbeService

    return MediaProbeService(configuration=lambda: settings, cache=cache, probe=SimpleNamespace(run_probe=probe))


def make_source(settings, validator, status, refresh):
    from ab_monitor.playback.sources import PlaybackSourcesService

    return PlaybackSourcesService(configuration=lambda: settings, validator=validator, status=status, refresh=refresh)


def normalize(value, root, key=None):
    # The separate source-selection suite checks version tokens against the
    # actual filesystem. The historical transcript pins the remaining fields.
    def without_file_version(row):
        if isinstance(row, dict):
            return {key: without_file_version(entry) for key, entry in row.items()
                    if key not in {"_stream_version", "source_version"}}
        if isinstance(row, list):
            return [without_file_version(entry) for entry in row]
        return row

    raw = json.dumps(without_file_version(value), ensure_ascii=False, default=str).replace(str(root), "$ROOT")
    if key:
        raw = raw.replace(key, "$FILEKEY")
    return json.loads(raw)


def observations(root, source_factory=None, probe_factory=None, key_factory=None):
    source_factory = source_factory or make_source
    probe_factory = probe_factory or make_probe
    key_factory = key_factory or cache_key
    value = {}
    complete = {
        "duration": 1234.5,
        "width": 1920,
        "height": 1080,
        "codec_name": "h264",
        "pix_fmt": "yuv420p",
        "profile": "High",
        "audio_codec": "aac",
        "name": "1080p.mkv",
        "size": 7,
        "mtime": 1000.0,
    }
    cases = [
        (
            "normal",
            {},
            {
                "format": {"duration": "1234.5"},
                "streams": [
                    {"codec_type": "audio", "codec_name": "AAC"},
                    {
                        "codec_type": "video",
                        "codec_name": "H264",
                        "pix_fmt": "yuv420p",
                        "profile": "High",
                        "width": 1920,
                        "height": 1080,
                    },
                ],
            },
        ),
        ("cached", dict(complete, audio_tracks=None), None),
        ("legacy-audio", {k: v for k, v in complete.items() if k != "audio_codec"}, "error"),
        (
            "legacy-success",
            {k: v for k, v in complete.items() if k != "audio_codec"},
            {
                "format": {"duration": "1234.5"},
                "streams": [
                    {"codec_type": "audio", "codec_name": "mp3"},
                    {
                        "codec_type": "video",
                        "codec_name": "hevc",
                        "pix_fmt": "yuv420p10le",
                        "height": 720,
                        "width": 1280,
                    },
                ],
            },
        ),
        ("probe-error", {}, "error"),
        ("probe-return-error", {}, "return-error"),
        ("bad-json", {}, "bad-json"),
        (
            "invalid-duration",
            {},
            {
                "format": {"duration": "unknown"},
                "streams": [{"codec_type": "video", "codec_name": "h264", "height": 0}],
            },
        ),
        ("missing-format", {}, {"streams": []}),
        (
            "missing-audio",
            {},
            {"format": {"duration": "42"}, "streams": [{"codec_type": "video", "height": 720, "width": 1280}]},
        ),
        (
            "bad-dimensions",
            {},
            {"format": {"duration": "2"}, "streams": [{"codec_type": "video", "height": "bad", "width": 1920}]},
        ),
        ("empty", {}, {}),
        (
            "cached-inferred",
            {
                "duration": 30,
                "width": 1920,
                "height": None,
                "codec_name": "h264",
                "pix_fmt": "yuv420p",
                "audio_codec": "aac",
                "audio_tracks": None,
            },
            None,
        ),
    ]
    for name, cached, response in cases:
        directory = (root / ("probe-" + name)).resolve()
        directory.mkdir()
        path = directory / "1080p.mkv"
        path.write_bytes(b"fixture")
        os.utime(path, (1000, 1000))
        key = key_factory(path)
        trace = []
        stored = copy.deepcopy(cached)

        def get(ns, k, ttl, trace=trace, stored=stored, key=key):
            trace.append(["get", ns, k, ttl])
            return copy.deepcopy(stored) if k == key else None

        def set_(ns, k, item, trace=trace):
            trace.append(["set", ns, k, copy.deepcopy(item)])

        def probe(command, path, timeout, trace=trace, response=response):
            trace.append(["probe", command, str(path), timeout])
            if response == "error":
                raise OSError("fixture probe failed")
            if response == "return-error":
                return subprocess.CompletedProcess(command, 1, b"", b"error")
            body = b"not-json" if response == "bad-json" else json.dumps(response).encode()
            return subprocess.CompletedProcess(command, 0, body, b"")

        owner = probe_factory(
            SimpleNamespace(ffprobe_path="fixture-ffprobe"), SimpleNamespace(get=get, set=set_), probe
        )
        try:
            result = {"return": owner.video_metadata(path), "duration": owner.video_duration_seconds(path)}
        except Exception as error:
            result = {"exception": type(error).__name__, "message": str(error)}
        result["trace"] = trace
        value["probe-" + name] = normalize(result, directory, key)
    cases = [
        ("normal", {}),
        ("two-roots", {"two_roots": True}),
        ("not-completed", {"incomplete": True}),
        ("wrong-kind", {"kind": "subtitle"}),
        ("missing-file", {"missing_file": True}),
        ("escape", {"relative": "../outside.mkv"}),
        ("invalid-index", {"scan_path_index": 10}),
        ("bad-index", {"scan_path_index": "bad"}),
        ("path-relative", {"path_relative": "normal.mkv"}),
        ("alias", {"episode": 11, "requested": 1, "aliases": {"11": 1}}),
        ("legacy-alias", {"episode": 11.0, "requested": 1, "aliases": {"11.0": 1}}),
        ("decimal", {"episode": 11.5, "requested": 11.5}),
        ("missing-item", {"missing_item": True}),
        ("refresh-item", {"refresh_item": True}),
        ("refresh-candidate", {"refresh_candidate": True}),
        ("bad-file-index", {"file_index": 10}),
        ("negative-index", {"file_index": -1}),
        ("outside-root", {"outside_root": True}),
        ("secondary-root", {"outside_root": True, "allow_root": True}),
        ("symlink-parent", {"symlink_parent": True}),
    ]
    for name, opts in cases:
        directory = (root / ("source-" + name)).resolve()
        directory.mkdir()
        media = directory / "media"
        media.mkdir()
        primary = directory / "primary"
        primary.mkdir()
        path = media / "normal.mkv"
        path.write_bytes(b"fixture")
        os.utime(path, (1000, 1000))
        outside = directory / "outside.mkv"
        outside.write_bytes(b"outside")
        os.utime(outside, (1000, 1000))
        if opts.get("missing_file"):
            path.unlink()
        if opts.get("symlink_parent"):
            (media / "escape").symlink_to(directory, target_is_directory=True)
            opts = {**opts, "relative": "escape/outside.mkv"}
        trace = []
        raw = {
            "kind": opts.get("kind", "video"),
            "completed": not (opts.get("incomplete") or opts.get("refresh_candidate")),
            "episode": opts.get("episode", 1),
            "name": "normal.mkv",
            "relative": opts.get("relative", "normal.mkv"),
            "scan_path_index": opts.get("scan_path_index", 0),
        }
        if opts.get("path_relative"):
            raw["path_relative"] = opts["path_relative"]
        item = {
            "id": 7,
            "title": "Show",
            "local": {"paths": [str(media), str(primary)] if opts.get("two_roots") else [str(media)], "files": [raw]},
            "numbering": {"episode_aliases": opts.get("aliases", {})},
            "episode_statuses": [{"episode": opts.get("requested", 1), "status": "landed"}],
        }
        settings = SimpleNamespace(downloads_host=primary if opts.get("outside_root") else directory, path_aliases={})
        refreshed = [False]

        def status(identifier, trace=trace, opts=opts, refreshed=refreshed, item=item):
            trace.append(["status", identifier])
            return (
                None
                if opts.get("missing_item") or (opts.get("refresh_item") and not refreshed[0])
                else copy.deepcopy(item)
            )

        def refresh(*, trace=trace, refreshed=refreshed, raw=raw, opts=opts, item=item, **kwargs):
            trace.append(["refresh", kwargs])
            refreshed[0] = True
            raw["completed"] = not opts.get("incomplete")
            return {"items": [item]}

        owner = source_factory(settings, lambda path, opts=opts: bool(opts.get("allow_root")), status, refresh)
        try:
            result = {
                "candidates": owner.video_candidates_for_item(item, opts.get("requested", 1)),
                "payload": owner.video_payload(7, opts.get("requested", 1), opts.get("file_index", 0)),
            }
        except Exception as error:
            result = {"exception": type(error).__name__, "message": str(error)}
        result["trace"] = trace
        value["source-" + name] = normalize(result, directory)
    return value

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def playlist_observations(reader: Any, root: Path) -> list[dict[str, Any]]:
    rows = []
    text = "#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.000,\nseg0.ts\n#EXTINF:3.125,\nseg1.ts\n"
    cases = [
        ("absent", None, []), ("short", "#EXTM3U", []),
        ("empty", "#EXTM3U\n#EXT-X-TARGETDURATION:4\n", []),
        ("missing", text, []), ("partial", text, ["seg0.ts"]),
        ("live", text, ["seg0.ts", "seg1.ts"]),
        ("done", text + "#EXT-X-ENDLIST\n", ["seg0.ts", "seg1.ts"]),
        ("badheader", text.replace("#EXTM3U", "not-valid"), ["seg0.ts", "seg1.ts"]),
    ]
    for name, body, segments in cases:
        directory = root / name
        directory.mkdir()
        playlist = directory / "index.m3u8"
        if body is not None:
            playlist.write_text(body)
        for segment in segments:
            (directory / segment).write_bytes(b"controlled segment")
        rows.append({"case": "playlist-" + name, "value": reader.read_transcode_playlist_state(playlist, directory)})
    master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1200\nhigh.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=400\nlow.m3u8\n"
    for name, high, low in [
        ("master-live", text, text.replace("3.125", "1.125")),
        ("master-done", text + "#EXT-X-ENDLIST\n", text + "#EXT-X-ENDLIST\n"),
        ("master-mixed", text + "#EXT-X-ENDLIST\n", text),
        ("master-missing", text, None), ("master-empty", None, None),
    ]:
        directory = root / name
        directory.mkdir()
        playlist = directory / "index.m3u8"
        playlist.write_text(master if name != "master-empty" else "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1200\n")
        for filename, body in [("high.m3u8", high), ("low.m3u8", low)]:
            if body is not None:
                (directory / filename).write_text(body)
        for segment in ["seg0.ts", "seg1.ts"]:
            (directory / segment).write_bytes(b"controlled segment")
        rows.append({"case": "playlist-" + name, "value": reader.read_transcode_playlist_state(playlist, directory)})
    return rows


def covering_observations(selector: Any, root: Path) -> list[dict[str, Any]]:
    from ab_monitor.playback.rules import video_cache_key

    media = root / "media.mkv"
    media.write_bytes(b"controlled immutable source")
    rows = []
    cases = [
        ("finished", "ready", True, 1440, 120, 125),
        ("catchup", "running", False, 120, 120, 125),
        ("farbehind", "running", False, 120, 120, 200),
        ("stopped", "stopped", False, 1440, 120, 125),
        ("failed", "failed", False, 1440, 120, 125),
        ("queued", "queued", False, 1440, 120, 125),
        ("future", "running", False, 300, 180, 125),
        ("missing-duration", "ready", True, 130, 120, 125),
        ("missing-frontier", "running", False, 0, 120, 125),
    ]
    for case, status, ready, frontier, start, position in cases:
        directory = root / ("selection-" + case)
        directory.mkdir()
        duration = 0 if case == "missing-duration" else 1440
        key = video_cache_key(media, "h720-s" + str(start))
        session = directory / key
        session.mkdir()
        (session / "status.json").write_text(json.dumps({"source": {"duration": duration, "start_time": start}}))
        current = {"key": key, "status": status, "ready": ready, "transcoded_until": frontier}
        def read_status(identifier, result=current):
            assert identifier == result["key"]
            return dict(result)
        result = selector.find_covering_transcode_session(
            directory, path=media, variant_for=lambda value: "h720-s" + str(int(value)),
            position=position, read_status=read_status)
        if result:
            result["key"] = "KEY-" + str(start)
        rows.append({"case": "cover-" + case, "value": result})
    assert media.read_bytes() == b"controlled immutable source"
    return rows


def status_and_path_observations(store_type: Any, root: Path) -> list[dict[str, Any]]:
    cache = root / 'cache'
    cache.mkdir()
    key = 'a' * 64
    rows = []
    text = '#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXTINF:4.000,\nseg0.ts\n#EXTINF:3.125,\nseg1.ts\n'
    cases = [
        ('idle', None, None, False, None, None), ('badjson', 'bad', None, False, None, None),
        ('array', [], None, False, None, None), ('dead-running', 'running', text, False, None, None),
        ('live-running', 'running', text, True, None, None),
        ('dead-complete', 'running', text + '#EXT-X-ENDLIST\n', False, None, None),
        ('ready-missing', 'ready', None, False, None, None),
        ('ready-complete', 'ready', text + '#EXT-X-ENDLIST\n', False, None, None),
        ('failed-complete', 'failed', text + '#EXT-X-ENDLIST\n', False, 'controlled failure', None),
        ('stopped-complete', 'stopped', text + '#EXT-X-ENDLIST\n', False, None, 'closed'),
        ('ready-error', 'ready', text + '#EXT-X-ENDLIST\n', False, 'bad', None),
        ('ready-error-stopped', 'ready', text + '#EXT-X-ENDLIST\n', False, 'bad', 'closed'),
    ]
    def canon(value):
        if isinstance(value, Path):
            return str(value).replace(str(root), 'ROOT')
        if isinstance(value, dict):
            return {k: canon(v) for k, v in value.items()}
        if isinstance(value, (tuple, list)):
            return [canon(v) for v in value]
        return value
    for case, state, body, live, error, reason in cases:
        directory = cache / key
        directory.mkdir(exist_ok=True)
        for item in directory.iterdir():
            item.unlink()
        if state is not None:
            value = ({'status': state, 'ready': True, 'transcoded_seconds': 999, 'transcoded_until': 999,
                      'source': {'start_time': 120, 'duration': 1440}, 'extra': 'retained'}
                     if isinstance(state, str) else state)
            if isinstance(value, dict):
                if error:
                    value['error'] = error
                if reason:
                    value['stop_reason'] = reason
            (directory / 'status.json').write_text('not-json' if state == 'bad' else json.dumps(value))
        if body:
            (directory / 'index.m3u8').write_text(body)
            for segment in ['seg0.ts', 'seg1.ts']:
                (directory / segment).write_bytes(b'controlled segment')
        (directory / 'ffmpeg.log').write_text('controlled log\n')
        class Processes:
            def is_running(self, current_key, status, alive=live):
                return alive
        store = store_type(directory=lambda: cache, processes=Processes())
        store.collect_active_transcode_keys_locked = lambda alive=live: {'busy'} if alive else set()
        rows.append({'case': 'status-' + case, 'value': store.read_transcode_status(key)})
    for candidate in [key, '../bad', 'a' * 63, 'g' * 64, '']:
        row = {'case': 'paths-' + candidate}
        try:
            row['value'] = canon(store.transcode_paths(candidate))
        except Exception as error:
            row['error'] = {'type': type(error).__name__, 'message': str(error).replace(str(root), 'ROOT')}
        rows.append(row)
    other = root / 'elsewhere'
    other.mkdir()
    (cache / ('b' * 64)).symlink_to(other, target_is_directory=True)
    row = {'case': 'paths-outside-alias'}
    try:
        row['value'] = canon(store.transcode_paths('b' * 64))
    except Exception as error:
        row['error'] = {'type': type(error).__name__, 'message': str(error).replace(str(root), 'ROOT')}
    rows.append(row)
    return rows

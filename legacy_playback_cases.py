"""Playback, subtitle and transcode contracts collected through CoreSafetyTests."""

import io
import sys
import tempfile
import threading
import types
from pathlib import Path
from unittest import mock

from legacy_test_runtime import bind_playback_services, bind_transcode_reads, mod


class LegacyPlaybackCases:
    def test_subtitle_permissions_and_daily_traffic_limit(self):
        permission_ids = set(mod.ALL_PERMISSIONS)
        self.assertIn("subtitle.upload", permission_ids)
        self.assertIn("subtitle.search", permission_ids)
        with tempfile.TemporaryDirectory() as td:
            auth = mod.AuthStore(Path(td) / "auth.json")
            user = auth.create_user("viewer", "password123", ["monitor.view"], daily_traffic_limit_gb=1.5)
            self.assertEqual(auth.safe_user(user)["daily_traffic_limit_gb"], 1.5)
            self.assertEqual(auth.traffic_remaining_bytes(user), int(1.5 * 1024**3))
            auth.record_traffic(user, 4096)
            self.assertEqual(auth.safe_user(user)["daily_traffic_used_bytes"], 4096)
            user["daily_traffic_date"] = "2000-01-01"
            self.assertEqual(auth.safe_user(user)["daily_traffic_used_bytes"], 0)

    def test_player_vtt_adjustments_shift_and_override_layout(self):
        source = "WEBVTT\n\n00:00:10.000 --> 00:00:12.000 line:90% size:80%\nHello\n"
        adjusted = mod.adjust_vtt_for_player(source, offset=1.5, line=20, size=130)
        self.assertIn("00:00:11.500 --> 00:00:13.500", adjusted)
        self.assertIn("line:20%", adjusted)
        self.assertIn("size:130%", adjusted)
        self.assertNotIn("line:90%", adjusted)

    def test_scan_files_records_safe_video_path_index_for_player(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target = root / "Show - 01.mp4"
            target.write_bytes(b"x" * (3 * 1024 * 1024))

            result = mod.scan_files(root, {}, {})

            entry = result["files"][0]
            self.assertEqual(entry["scan_path_index"], 0)
            self.assertEqual(entry["path_relative"], "Show - 01.mp4")
            self.assertTrue(entry["completed"])

    def test_parse_http_byte_range_supports_seek_and_suffix(self):
        self.assertEqual(mod.parse_http_byte_range("bytes=10-19", 100), (10, 19))
        self.assertEqual(mod.parse_http_byte_range("bytes=90-", 100), (90, 99))
        self.assertEqual(mod.parse_http_byte_range("bytes=-10", 100), (90, 99))
        with self.assertRaises(ValueError):
            mod.parse_http_byte_range("bytes=120-130", 100)

    def test_hls_helpers_reject_unsafe_names_and_make_stable_key(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "demo.mkv"
            path.write_bytes(b"abc")
            key = mod.video_cache_key(path)
            h720_key = mod.video_cache_key(path, "h720")
            h1080_key = mod.video_cache_key(path, "h1080")

            self.assertRegex(key, r"^[a-f0-9]{64}$")
            self.assertRegex(h720_key, r"^[a-f0-9]{64}$")
            self.assertNotEqual(h720_key, h1080_key)
            self.assertNotEqual(key, h720_key)
            self.assertEqual(mod.safe_hls_name("seg_00001.ts"), "seg_00001.ts")
            self.assertEqual(mod.safe_hls_name("index.m3u8"), "index.m3u8")
            with self.assertRaises(ValueError):
                mod.safe_hls_name("../secret.ts")
            with self.assertRaises(ValueError):
                mod.safe_hls_name("evil.php")

    def test_quality_options_follow_source_height(self):
        self.assertEqual([item["label"] for item in mod.video_quality_options(720)], ["720P", "480P"])
        self.assertEqual([item["label"] for item in mod.video_quality_options(960)], ["960P", "720P", "480P"])
        self.assertEqual([item["label"] for item in mod.video_quality_options(1440)], ["2K", "1080P", "720P", "480P"])
        self.assertEqual(mod.normalize_transcode_height("4K", 1080), 1080)
        self.assertEqual(mod.infer_video_height_from_name("[Group] Demo - 05 [1080P][HEVC-10bit].mkv"), 1080)
        self.assertEqual(mod.normalize_transcode_start("15.2349", 120), 15.235)
        self.assertEqual(mod.normalize_transcode_start("-5", 120), 0)
        self.assertEqual(mod.normalize_transcode_start("999", 120), 116)
        self.assertTrue(mod.video_requires_compat_transcode("hevc", "yuv420p10le"))
        self.assertTrue(mod.video_requires_compat_transcode("h264", "yuv420p10le"))
        self.assertFalse(mod.video_requires_compat_transcode("h264", "yuv420p"))

    def test_video_candidates_for_item_resolves_only_completed_scan_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Demo S01E01.mp4"
            partial = root / "Demo S01E02.mp4"
            video.write_bytes(b"x" * (3 * 1024 * 1024))
            partial.write_bytes(b"x" * (3 * 1024 * 1024))
            local = mod.scan_files(root, {}, {})
            for entry in local["files"]:
                if entry["episode"] == 2:
                    entry["completed"] = False

            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            item = {"id": 1, "local": local}

            bind_playback_services(monitor)
            candidates = monitor.video_candidates_for_item(item, 1)
            missing = monitor.video_candidates_for_item(item, 2)

            self.assertEqual(len(candidates), 1)
            self.assertEqual(candidates[0]["name"], "Demo S01E01.mp4")
            self.assertEqual(missing, [])

    def test_subtitle_conversion_supports_srt_and_ass(self):
        srt = "1\n00:00:01,000 --> 00:00:02,500\n你好\n\n"
        self.assertIn("00:00:01.000 --> 00:00:02.500", mod.srt_to_vtt(srt))
        self.assertIn("你好", mod.srt_to_vtt(srt))

        ass = "\n".join(
            [
                "[Script Info]",
                "PlayResX: 1920",
                "PlayResY: 576",
                "[V4+ Styles]",
                "Format: Name, Fontname, Fontsize, PrimaryColour, Bold, Italic, Alignment",
                "Style: Top,Arial,48,&H0000FFFF,-1,0,8",
                "[Events]",
                "Format: Layer, Start, End, Style, Text",
                "Dialogue: 0,0:00:03.00,0:00:04.50,Top,{\\an8\\pos(960,57.6)\\fs36\\fnNoto Sans CJK\\c&H00FF00&}字幕\\N第二行",
            ]
        )
        vtt = mod.ass_to_vtt(ass)
        self.assertIn("00:00:03.000 --> 00:00:04.500 line:5% position:50% align:center", vtt)
        self.assertIn("x-region:top", vtt)
        self.assertIn("size:150%", vtt)
        self.assertIn("x-color:%2300ff00", vtt.lower())
        self.assertIn("x-font:Noto%20Sans%20CJK", vtt)
        self.assertIn("x-bold:1", vtt)
        self.assertIn("字幕\n第二行", vtt)

    def test_subtitle_conversion_preserves_vertical_ass_hints(self):
        ass = "\n".join(
            [
                "[Script Info]",
                "PlayResX: 1920",
                "PlayResY: 1080",
                "[V4+ Styles]",
                "Format: Name, Fontname, Fontsize, PrimaryColour, Bold, Italic, Alignment",
                "Style: Vertical,@Yu Mincho,42,&H00FFFFFF,0,0,9",
                "[Events]",
                "Format: Layer, Start, End, Style, Text",
                r"Dialogue: 0,0:00:01.00,0:00:03.00,Vertical,{\fn@Yu Mincho\tate}縦書き\N字幕",
            ]
        )
        vtt = mod.ass_to_vtt(ass)
        self.assertIn("x-writing:vertical-rl", vtt)
        self.assertIn("x-font:Yu%20Mincho", vtt)
        self.assertIn("縦書き\n字幕", vtt)

    def test_image_subtitle_codecs_are_marked_for_burn_in(self):
        self.assertTrue(mod.is_image_subtitle_codec("hdmv_pgs_subtitle"))
        self.assertTrue(mod.is_image_subtitle_codec("dvd_subtitle"))
        self.assertFalse(mod.is_image_subtitle_codec("ass"))

    def test_subtitle_roles_and_vtt_health_validation(self):
        self.assertEqual(mod.subtitle_track_role("Traditional Chinese (Annotation)"), "supplemental")
        self.assertEqual(mod.subtitle_track_role("简体中文"), "primary")
        self.assertTrue(mod.subtitle_vtt_is_usable("WEBVTT\n\n00:00:01.000 --> 00:00:02.000\n字幕\n"))
        self.assertFalse(mod.subtitle_vtt_is_usable("WEBVTT\n\nNOTE empty subtitle\n"))

    def test_subtitle_conversion_supports_special_formats(self):
        self.assertIn("00:00:01.000 --> 00:00:02.000", mod.sbv_to_vtt("0:00:01.000,0:00:02.000\nSBV\n"))
        self.assertIn("00:00:01.000 --> 00:00:02.000", mod.mpl2_to_vtt("[10][20]MPL2"))
        self.assertIn("00:00:01.001 --> 00:00:02.002", mod.microdvd_to_vtt("{24}{48}Micro|DVD", fps=23.976))
        self.assertIn("00:00:01.000 --> 00:00:05.000", mod.lrc_to_vtt("[00:01.00]LRC"))
        sami = "<SAMI><BODY><SYNC Start=1000><P Class=ZH>第一行<br>第二行<SYNC Start=3000><P>&nbsp;</BODY></SAMI>"
        self.assertIn("第一行\n第二行", mod.sami_to_vtt(sami))
        ttml = '<tt xmlns="http://www.w3.org/ns/ttml"><body><div><p begin="00:00:01.000" end="00:00:02.000">TTML</p></div></body></tt>'
        self.assertIn("TTML", mod.ttml_to_vtt(ttml))

    def test_embedded_subtitle_entries_are_listed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Demo S01E01.mkv"
            video.write_bytes(b"x" * (3 * 1024 * 1024))
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            monitor.embedded_subtitle_streams = types.MethodType(
                lambda self, _path: [
                    {
                        "id": mod.subtitle_stream_public_id(video, 2),
                        "stream_index": 2,
                        "codec": "ass",
                        "title": "简日双语",
                        "name": "内封字幕 · 简日双语",
                        "format": "ass",
                        "language": "中文",
                        "source": "embedded",
                        "deletable": False,
                    }
                ],
                monitor,
            )
            payload = {"episode": 1, "file": {"path": video}}

            bind_playback_services(monitor)
            entries = monitor.subtitle_entries_for_video_payload(payload)

            self.assertEqual(entries[0]["source"], "embedded")
            self.assertFalse(entries[0]["deletable"])
            self.assertIn("简日双语", entries[0]["name"])
            self.assertEqual(entries[0]["render_mode"], "burn")

    def test_known_invalid_embedded_subtitle_is_not_listed_again(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Demo S01E01.mkv"
            video.write_bytes(b"x" * 4096)
            invalid_id = mod.subtitle_stream_public_id(video, 3)
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            monitor.cache = mod.JsonCache(root / "cache.json")
            monitor.embedded_subtitle_streams = types.MethodType(
                lambda self, _path: [
                    {"id": mod.subtitle_stream_public_id(video, 2), "stream_index": 2, "codec": "subrip", "name": "简体中文"},
                    {"id": invalid_id, "stream_index": 3, "codec": "subrip", "name": "空字幕"},
                ],
                monitor,
            )
            bind_playback_services(monitor)
            monitor.subtitles.record_subtitle_health(video, invalid_id, "invalid", "empty", video_key=mod.video_cache_key(video))

            entries = monitor.subtitle_entries_for_video_payload({"episode": 1, "file": {"path": video}})

            self.assertEqual([entry["stream_index"] for entry in entries], [2])

    def test_embedded_text_subtitle_conversion_is_cached(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Demo S01E01.mkv"
            video.write_bytes(b"video" * 1024)
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            monitor.cache = mod.JsonCache(root / "cache.json")
            stream = {"stream_index": 2, "codec": "subrip"}
            calls = []

            def run(command, **kwargs):
                calls.append((command, kwargs))
                mod.time.sleep(0.03)
                return types.SimpleNamespace(
                    returncode=0,
                    stdout=b"1\n00:00:01,000 --> 00:00:02,000\nhello\n\n",
                    stderr=b"",
                )

            with mock.patch.object(mod.subprocess, "run", side_effect=run):
                values = []
                bind_playback_services(monitor)
                barrier = threading.Barrier(6)

                def load():
                    barrier.wait()
                    values.append(monitor.embedded_subtitle_vtt(video, stream))

                threads = [threading.Thread(target=load) for _ in range(6)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(timeout=2)
                second = monitor.embedded_subtitle_vtt(video, stream)

            self.assertEqual(len(values), 6)
            self.assertTrue(all(value == second for value in values))
            self.assertIn("hello", second)
            self.assertEqual(len(calls), 1)
            self.assertIn("-nostdin", calls[0][0])
            self.assertGreaterEqual(calls[0][1]["timeout"], 45)

    def test_complex_ass_files_use_high_fidelity_rendering(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Demo S01E01.mkv"
            subtitle = root / "Demo S01E01.ass"
            video.write_bytes(b"x" * (3 * 1024 * 1024))
            subtitle.write_text("[Events]\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\move(0,0,100,100)}Demo", encoding="utf-8")
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            monitor.embedded_subtitle_streams = types.MethodType(lambda self, _path: [], monitor)
            monitor.video_payload = types.MethodType(
                lambda self, _bangumi_id, _episode, _file_index=0, episode_kind="tv": {"episode": 1, "file": {"path": video}},
                monitor,
            )

            bind_playback_services(monitor)
            entries = monitor.subtitle_entries_for_video_payload({"episode": 1, "file": {"path": video}})

            self.assertEqual(entries[0]["format"], "ass")
            self.assertEqual(entries[0]["render_mode"], "burn")
            kind, resolved, subtitle_format = monitor.resolve_subtitle_for_transcode(1, 1, 0, entries[0]["id"])
            self.assertEqual(kind, "file")
            self.assertEqual(resolved, subtitle.resolve())
            self.assertEqual(subtitle_format, "ass")

    def test_ffmpeg_filter_path_escapes_filter_metacharacters(self):
        escaped = mod.ffmpeg_filter_path(Path("/tmp/A,B[1]'s.ass"))
        self.assertIn(r"A\,B\[1\]\'s.ass", escaped)

    def test_upload_subtitle_saves_next_to_selected_video(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Demo S01E01.mkv"
            video.write_bytes(b"x" * (3 * 1024 * 1024))
            local = mod.scan_files(root, {}, {})
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            monitor.app_settings = mod.AppSettingsStore(root / "settings.json")
            item = {"id": 1, "title": "Demo", "local": local}
            monitor.status_item_by_id = types.MethodType(lambda self, _id: item, monitor)
            monitor.status_snapshot = types.MethodType(lambda self, **_kwargs: {"items": [item]}, monitor)

            content = b"1\n00:00:01,000 --> 00:00:02,000\nhello\n"
            bind_playback_services(monitor)
            payload = monitor.upload_subtitle_payload(1, 1, 0, "zh.srt", len(content), io.BytesIO(content))

            self.assertTrue(payload["ok"])
            saved = root / payload["subtitle"]["name"]
            self.assertTrue(saved.exists())
            self.assertIn("hello", monitor.subtitle_vtt_payload(1, 1, 0, payload["subtitle"]["id"]))

    def test_opensubtitles_download_saves_best_result(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            video = root / "Demo S01E01.mkv"
            video.write_bytes(b"x" * (3 * 1024 * 1024))
            local = mod.scan_files(root, {}, {})
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.downloads_host = root
            monitor.app_settings = mod.AppSettingsStore(root / "settings.json")
            item = {"id": 1, "title": "Demo", "raw_title": "Demo", "local": local}
            monitor.status_item_by_id = types.MethodType(lambda self, _id: item, monitor)
            monitor.status_snapshot = types.MethodType(lambda self, **_kwargs: {"items": [item]}, monitor)

            def fake_request(self, path, *, data=None, query=None):
                if path == "/subtitles":
                    return {
                        "data": [
                            {
                                "attributes": {
                                    "language": "zh-cn",
                                    "download_count": 5,
                                    "files": [{"file_id": 99, "file_name": "demo.zh.srt"}],
                                }
                            }
                        ]
                    }
                if path == "/download":
                    assert data["file_id"] == 99
                    return {"link": "https://dl.opensubtitles.example/demo.srt", "file_name": "demo.zh.srt"}
                raise AssertionError(path)

            bind_playback_services(monitor)
            monitor.opensubtitles_service = mod._OpenSubtitlesService(
                configuration=lambda: {"opensubtitles_enabled": True, "opensubtitles_api_key": "controlled-test-key"},
                timeout=lambda: monitor.settings.bgm_timeout_seconds,
                validate_base_url=monitor.app_settings.validate_opensubtitles_base_url,
                provider=types.SimpleNamespace(
                    api_request=lambda _cfg, path, **kwargs: fake_request(monitor, path, **kwargs),
                    download_bytes=lambda _cfg, _url: b"1\n00:00:01,000 --> 00:00:02,000\nnihao\n"),
                video=monitor.playback_sources.video_payload,
                save_subtitle=monitor.subtitles.store_external_subtitle)
            payload = monitor.download_opensubtitles_payload(1, 1, 0)

            self.assertTrue(payload["ok"])
            self.assertTrue((root / payload["subtitle"]["name"]).exists())
            self.assertIn("nihao", monitor.subtitle_vtt_payload(1, 1, 0, payload["subtitle"]["id"]))

    def test_transcode_paths_stay_under_cache_root(self):
        with tempfile.TemporaryDirectory() as td:
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.transcode_dir = Path(td) / "transcode"
            bind_transcode_reads(monitor)
            key = "a" * 64

            directory, playlist, status, log = monitor.transcode_paths(key)

            self.assertEqual(directory, monitor.settings.transcode_dir.resolve() / key)
            self.assertEqual(playlist.name, "index.m3u8")
            self.assertEqual(status.name, "status.json")
            self.assertEqual(log.name, "ffmpeg.log")
            with self.assertRaises(ValueError):
                monitor.transcode_paths("../bad")

    def test_transcode_start_returns_queued_when_realtime_slots_are_full(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "Demo S01E01.mkv"
            source.write_bytes(b"not a real video")
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.transcode_dir = root / "transcode"
            monitor.settings.transcode_max_active = 1
            bind_transcode_reads(monitor)
            monitor.video_payload = types.MethodType(
                lambda self, bangumi_id, episode, file_index=0, episode_kind="tv": {
                    "file": {
                        "index": 0,
                        "name": source.name,
                        "relative": source.name,
                        "size": source.stat().st_size,
                        "path": source,
                    },
                    "files": [],
                },
                monitor,
            )
            monitor.transcode_service.sessions.active_keys = lambda: {"busy"}

            bind_playback_services(monitor)
            result = monitor.start_transcode_payload({"bangumi_id": 1, "episode": 1, "file": 0})

            self.assertTrue(result["ok"])
            self.assertEqual(result["status"], "queued")
            self.assertFalse(result["ready"])
            self.assertEqual(result["active_count"], 1)
            self.assertEqual(result["max_active"], 1)
            self.assertIn("自动等待", result["queue_reason"])

    def test_stop_transcode_terminates_running_process_and_marks_stopped(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.ffmpeg_path = sys.executable
            monitor.settings.transcode_dir = root / "transcode"
            monitor.settings.transcode_dir.mkdir()
            bind_transcode_reads(monitor)
            key = "b" * 64
            directory, _playlist, _status, _log = monitor.transcode_paths(key)
            directory.mkdir(parents=True)
            control = monitor.transcode_service.processes
            handle = control.spawn(key, [sys.executable, "-c", "import time; time.sleep(30)",
                                         "-hls_segment_filename", str(directory / "seg_%05d.ts"), str(directory / "index.m3u8")])
            monitor.transcode_service.register_owned(handle)
            try:
                result = monitor.stop_transcode_payload({"key": key})

                self.assertTrue(result["ok"])
                self.assertTrue(result["stopped"])
                self.assertEqual(result["status"], "stopped")
                self.assertIsNotNone(control.poll(handle))
                self.assertNotIn(key, monitor.transcode_service.active_keys())
                self.assertTrue(control.log_closed(handle))
            finally:
                control.stop(handle)

    def test_transcode_status_does_not_promote_stopped_or_failed_cache(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.transcode_dir = root / "transcode"
            monitor.settings.transcode_dir.mkdir()
            bind_transcode_reads(monitor)
            key = "c" * 64
            directory, playlist, status_path, _log = monitor.transcode_paths(key)
            directory.mkdir(parents=True)
            playlist.write_text("#EXTM3U\n#EXTINF:1.0,\nseg_00000.ts\n#EXT-X-ENDLIST\n", encoding="utf-8")

            # A persisted ready flag cannot substitute for a missing segment.
            mod.atomic_write_json(status_path, {
                "ok": True, "key": key, "status": "ready", "ready": True,
                "source": {"start_time": 600},
                "transcoded_seconds": 99, "transcoded_until": 699,
            })
            missing = monitor.read_transcode_status(key)
            self.assertFalse(missing["ready"])
            self.assertEqual(missing["transcoded_seconds"], 0.0)
            self.assertEqual(missing["transcoded_until"], 600.0)

            # Terminal states must stay terminal even with a complete cache.
            (directory / "seg_00000.ts").write_bytes(b"segment fixture")

            for terminal_status in ("stopped", "failed", "stopping"):
                mod.atomic_write_json(status_path, {"ok": True, "key": key, "status": terminal_status, "ready": False})
                result = monitor.read_transcode_status(key)

                self.assertEqual(result["status"], terminal_status)
                self.assertFalse(result["ready"])
                self.assertAlmostEqual(result["transcoded_seconds"], 1.0)

            mod.atomic_write_json(
                status_path,
                {
                    "ok": True,
                    "key": key,
                    "status": "ready",
                    "ready": True,
                    "error": "ffmpeg exited with code 255",
                    "stop_reason": "player closed",
                },
            )
            result = monitor.read_transcode_status(key)

            self.assertEqual(result["status"], "stopped")
            self.assertFalse(result["ready"])
            self.assertNotIn("error", result)

    def test_video_meta_payload_includes_cached_duration(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / "Demo S01E01.mkv"
            source.write_bytes(b"fake video bytes")
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.cache = mod.JsonCache(root / "cache.json")
            monitor.cache.set("video_meta", f"{mod.video_cache_key(source)}:inspection-v2", {
                "duration": 1456.25, "height": 720, "codec_name": "h264", "pix_fmt": "yuv420p",
                "audio_codec": "aac", "audio_tracks": [],
            })
            monitor.video_payload = types.MethodType(
                lambda self, bangumi_id, episode, file_index=0, episode_kind="tv": {
                    "item": {"id": bangumi_id, "title": "Demo", "raw_title": "Demo Raw", "group_name": "Group", "cover": "/cover.jpg"},
                    "episode_status": {"episode": episode, "status": "completed"},
                    "episode": episode,
                    "file": {
                        "index": 0,
                        "name": source.name,
                        "relative": source.name,
                        "size": source.stat().st_size,
                        "path": source,
                    },
                    "files": [],
                },
                monitor,
            )

            bind_playback_services(monitor)
            payload = monitor.video_meta_payload(7, 1, 0)

            self.assertEqual(payload["duration"], 1456.25)
            self.assertEqual(payload["file"]["duration"], 1456.25)

    def test_transcode_seek_start_reuses_nearby_hls_variant(self):
        self.assertEqual(mod.quantize_transcode_start(0.4, 2), 0.0)
        self.assertEqual(mod.quantize_transcode_start(140.9, 2), 140.0)
        self.assertEqual(mod.quantize_transcode_start(141.8, 2), 140.0)
        self.assertEqual(mod.quantize_transcode_start(142.1, 2), 142.0)

    def test_subtitle_seek_drops_expired_cues_and_clamps_overlap(self):
        source = """WEBVTT

00:00:10.000 --> 00:00:12.000
expired

00:01:59.000 --> 00:02:02.000
overlap

00:02:05.000 --> 00:02:07.000
visible
"""
        adjusted = mod.adjust_vtt_for_player(source, offset=-120)
        self.assertNotIn("expired", adjusted)
        self.assertIn("00:00:00.000 --> 00:00:02.000", adjusted)
        self.assertIn("00:00:05.000 --> 00:00:07.000", adjusted)

    def test_upload_subtitle_font_conflict_replace_or_keep(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.static_dir = root / "static"
            monitor.app_settings = mod.AppSettingsStore(root / "settings.json")
            monitor.font_catalog = mod._FontCatalogService(configuration=lambda: monitor.settings, cache=None,
                select_family=monitor.app_settings.select_subtitle_font_family, system_roots=lambda: [])

            first = monitor.upload_subtitle_font_payload("Demo.ttf", 5, io.BytesIO(b"first"))
            self.assertEqual(first["imported"], 1)
            target = monitor.settings.static_dir / "fonts" / "Demo.ttf"
            self.assertEqual(target.read_bytes(), b"first")

            with self.assertRaises(mod.FontConflictError):
                monitor.upload_subtitle_font_payload("Demo.ttf", 6, io.BytesIO(b"second"))

            kept = monitor.upload_subtitle_font_payload("Demo.ttf", 6, io.BytesIO(b"second"), conflict="keep")
            self.assertEqual(kept["skipped"], 1)
            self.assertEqual(target.read_bytes(), b"first")

            replaced = monitor.upload_subtitle_font_payload("Demo.ttf", 6, io.BytesIO(b"second"), conflict="replace")
            self.assertEqual(replaced["replaced"], 1)
            self.assertEqual(target.read_bytes(), b"second")

    def test_upload_subtitle_font_zip_reports_conflicts_and_imports_non_duplicates(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            monitor = mod.Monitor.__new__(mod.Monitor)
            monitor.settings = mod.Settings.from_env()
            monitor.settings.static_dir = root / "static"
            monitor.app_settings = mod.AppSettingsStore(root / "settings.json")
            monitor.font_catalog = mod._FontCatalogService(configuration=lambda: monitor.settings, cache=None,
                select_family=monitor.app_settings.select_subtitle_font_family, system_roots=lambda: [])

            monitor.upload_subtitle_font_payload("A.ttf", 1, io.BytesIO(b"a"))
            data = io.BytesIO()
            with mod.zipfile.ZipFile(data, "w") as archive:
                archive.writestr("nested/A.ttf", b"new-a")
                archive.writestr("nested/B.otf", b"b")
                archive.writestr("ignore.txt", b"x")
            raw = data.getvalue()

            with self.assertRaises(mod.FontConflictError) as ctx:
                monitor.upload_subtitle_font_payload("fonts.zip", len(raw), io.BytesIO(raw))
            self.assertIn("A.ttf", ctx.exception.duplicates)

            payload = monitor.upload_subtitle_font_payload("fonts.zip", len(raw), io.BytesIO(raw), conflict="keep")
            self.assertEqual(payload["imported"], 1)
            self.assertEqual(payload["skipped"], 1)
            self.assertEqual((monitor.settings.static_dir / "fonts" / "A.ttf").read_bytes(), b"a")
            self.assertEqual((monitor.settings.static_dir / "fonts" / "B.otf").read_bytes(), b"b")
